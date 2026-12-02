"""Stockwise local inventory and demand management application."""
from __future__ import annotations

import csv
import gzip
import io
import math
import os
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import (Flask, abort, flash, jsonify, make_response, redirect,
                   render_template, request, session, url_for)

BASE = Path(__file__).resolve().parent
ON_VERCEL = os.environ.get("VERCEL") == "1"
DEFAULT_DB = Path("/tmp/inventory.db") if ON_VERCEL else BASE / "inventory.db"
DB = Path(os.environ.get("STOCKWISE_DB") or DEFAULT_DB)
app = Flask(__name__)
app.config.update(SECRET_KEY=os.environ.get("STOCKWISE_SECRET_KEY") or secrets.token_hex(32),
                  MAX_CONTENT_LENGTH=2 * 1024 * 1024,
                  STOCKWISE_PASSWORD=os.environ.get("STOCKWISE_PASSWORD", ""),
                  SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=(ON_VERCEL or os.environ.get("STOCKWISE_COOKIE_SECURE", "").lower() == "true"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS suppliers(id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT, email TEXT, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS products(
 id INTEGER PRIMARY KEY, sku TEXT UNIQUE NOT NULL, name TEXT NOT NULL, category_id INTEGER, supplier_id INTEGER,
 unit_price REAL NOT NULL DEFAULT 0, stock INTEGER NOT NULL DEFAULT 0, reorder_level INTEGER NOT NULL DEFAULT 5,
 lead_time_days INTEGER NOT NULL DEFAULT 7, unit_cost REAL NOT NULL DEFAULT 0, sale_price REAL NOT NULL DEFAULT 0,
 active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT '', stock_known INTEGER NOT NULL DEFAULT 1,
 FOREIGN KEY(category_id) REFERENCES categories(id), FOREIGN KEY(supplier_id) REFERENCES suppliers(id));
CREATE TABLE IF NOT EXISTS sales(id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, quantity INTEGER NOT NULL,
 unit_price REAL NOT NULL, sold_at TEXT NOT NULL, reference TEXT NOT NULL DEFAULT '',
 FOREIGN KEY(product_id) REFERENCES products(id));
CREATE TABLE IF NOT EXISTS stock_movements(id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
 quantity INTEGER NOT NULL, note TEXT, created_at TEXT NOT NULL, FOREIGN KEY(product_id) REFERENCES products(id));
CREATE TABLE IF NOT EXISTS purchase_orders(id INTEGER PRIMARY KEY, order_no TEXT UNIQUE NOT NULL, supplier_id INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'Ordered', notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, received_at TEXT,
 FOREIGN KEY(supplier_id) REFERENCES suppliers(id));
CREATE TABLE IF NOT EXISTS purchase_order_items(id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
 quantity INTEGER NOT NULL, unit_cost REAL NOT NULL, FOREIGN KEY(order_id) REFERENCES purchase_orders(id),
 FOREIGN KEY(product_id) REFERENCES products(id));
CREATE TABLE IF NOT EXISTS app_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_sales_date ON sales(sold_at);
CREATE INDEX IF NOT EXISTS idx_sales_product ON sales(product_id, sold_at);
CREATE INDEX IF NOT EXISTS idx_movements_product ON stock_movements(product_id, id);
"""


def connect():
    con = sqlite3.connect(DB, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA journal_mode=WAL")
    return con


def init_db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = connect()
    con.executescript(SCHEMA)
    # Upgrade the original ChatGPT-generated database in place.
    cols = {r["name"] for r in con.execute("PRAGMA table_info(products)")}
    for name, declaration in (("unit_cost", "REAL NOT NULL DEFAULT 0"),
                              ("sale_price", "REAL NOT NULL DEFAULT 0"),
                              ("active", "INTEGER NOT NULL DEFAULT 1"),
                              ("created_at", "TEXT NOT NULL DEFAULT ''"),
                              ("stock_known", "INTEGER NOT NULL DEFAULT 1")):
        if name not in cols:
            con.execute(f"ALTER TABLE products ADD COLUMN {name} {declaration}")
    supplier_cols = {r["name"] for r in con.execute("PRAGMA table_info(suppliers)")}
    if "active" not in supplier_cols:
        con.execute("ALTER TABLE suppliers ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
    sales_cols = {r["name"] for r in con.execute("PRAGMA table_info(sales)")}
    if "reference" not in sales_cols:
        con.execute("ALTER TABLE sales ADD COLUMN reference TEXT NOT NULL DEFAULT ''")
    con.execute("UPDATE products SET unit_cost=ROUND(unit_price*0.6,2) WHERE unit_cost=0 AND unit_price>0")
    con.execute("UPDATE products SET sale_price=unit_price WHERE sale_price=0 AND unit_price>0")
    con.execute("UPDATE products SET created_at=? WHERE created_at=''", (datetime.now().isoformat(timespec="seconds"),))
    # Replace the untouched starter catalog shipped by the earlier version.
    legacy_skus = {"ST-001", "ST-002", "EL-001", "EL-002", "HK-001", "PC-001", "ST-003", "EL-003"}
    existing_skus = {r[0] for r in con.execute("SELECT sku FROM products")}
    supplier_names = {r[0] for r in con.execute("SELECT name FROM suppliers")}
    known_suppliers = {"Metro Wholesale", "North Star Traders", "City Distributors"}
    is_old_seed = existing_skus == legacy_skus and supplier_names == known_suppliers
    clean_sales = con.execute("SELECT COUNT(*) FROM sales WHERE reference NOT IN ('','DEMO')").fetchone()[0] == 0
    clean_movements = con.execute("SELECT COUNT(*) FROM stock_movements WHERE note NOT IN ('Illustrative opening stock','Opening stock')").fetchone()[0] == 0
    no_orders = con.execute("SELECT COUNT(*) FROM purchase_orders").fetchone()[0] == 0
    if is_old_seed and clean_sales and clean_movements and no_orders:
        con.execute("DELETE FROM sales"); con.execute("DELETE FROM stock_movements"); con.execute("DELETE FROM products")
        con.execute("DELETE FROM categories"); con.execute("DELETE FROM suppliers"); con.execute("DELETE FROM app_meta WHERE key='demo_seeded'")
    if con.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0 and not con.execute("SELECT 1 FROM app_meta WHERE key='real_data_seeded'").fetchone():
        import_real_demo(con)
    con.commit()
    con.close()


def import_real_demo(con):
    """Load the bundled, attributed real transaction subset; no network access is used."""
    compressed_file = BASE / "data" / "uci_online_retail_sample.csv.gz"
    csv_file = BASE / "data" / "uci_online_retail_sample.csv"
    data_file = compressed_file if compressed_file.exists() else csv_file
    if not data_file.exists():
        return
    def open_data():
        if data_file.suffix == ".gz":
            return gzip.open(data_file, "rt", encoding="utf-8-sig", newline="")
        return data_file.open(encoding="utf-8-sig", newline="")
    products = {}
    with open_data() as handle:
        for row in csv.DictReader(handle):
            sku = row["sku"].strip()
            if sku:
                item = products.setdefault(sku, {"name": row["description"].strip(), "price": 0.0, "units": 0})
                item["price"] = float(row["unit_price_gbp"])
                item["units"] += int(row["quantity"])
    stamp = datetime.now().isoformat(timespec="seconds")
    ids = {}
    for index, (sku, item) in enumerate(sorted(products.items())):
        # Illustrative opening balances are scaled down from the source retailer's sales volume.
        stock = max(10, min(300, round(item["units"] * 0.002)))
        reorder = max(4, round(stock * 0.3))
        lead = 5 + sum(ord(char) for char in sku) % 8
        if index % 9 == 0:
            stock = max(2, reorder // 2)  # Seed a few low-stock examples for the dashboard.
        cur = con.execute("INSERT INTO products(sku,name,unit_price,unit_cost,sale_price,stock,reorder_level,lead_time_days,created_at,stock_known) VALUES(?,?,?,?,?,?,?,?,?,1)",
                          (sku, item["name"][:120], item["price"], round(item["price"] * 0.6, 2), item["price"], stock, reorder, lead, stamp))
        ids[sku] = cur.lastrowid
        con.execute("INSERT INTO stock_movements(product_id,movement_type,quantity,note,created_at) VALUES(?,?,?,?,?)",
                    (cur.lastrowid, "IN", stock, "Illustrative opening stock", stamp))
    batch = []
    with open_data() as handle:
        for row in csv.DictReader(handle):
            sku = row["sku"].strip()
            if sku not in ids:
                continue
            batch.append((ids[sku], int(row["quantity"]), float(row["unit_price_gbp"]), row["sold_at"], row["invoice_no"]))
            if len(batch) >= 2000:
                con.executemany("INSERT INTO sales(product_id,quantity,unit_price,sold_at,reference) VALUES(?,?,?,?,?)", batch)
                batch.clear()
    if batch:
        con.executemany("INSERT INTO sales(product_id,quantity,unit_price,sold_at,reference) VALUES(?,?,?,?,?)", batch)
    con.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES('real_data_seeded','1')")
    con.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES('data_source','UCI Online Retail')")


@app.context_processor
def csrf_context():
    token = session.get("csrf_token")
    if not token:
        token = session["csrf_token"] = secrets.token_urlsafe(32)
    con = connect()
    source = con.execute("SELECT value FROM app_meta WHERE key='data_source'").fetchone()
    date_range = con.execute("SELECT MIN(sold_at),MAX(sold_at) FROM sales").fetchone()
    con.close()
    return {"csrf_token": token, "data_source": source[0] if source else None,
            "data_start": date_range[0] if date_range and date_range[0] else None,
            "data_end": date_range[1] if date_range and date_range[1] else None,
            "currency_symbol": "£"}


@app.before_request
def protect_forms():
    if ON_VERCEL:
        missing = [name for name in ("STOCKWISE_PASSWORD", "STOCKWISE_SECRET_KEY") if not os.environ.get(name)]
        if missing:
            message = "Set the following Vercel environment variables and redeploy: " + ", ".join(missing)
            if request.endpoint == "health":
                return jsonify(status="configuration_error", message=message), 503
            return make_response(message, 503)
    if app.config["STOCKWISE_PASSWORD"] and request.endpoint not in ("login", "health", "static") and not session.get("authenticated"):
        if request.path.startswith("/api/"):
            return jsonify(error="authentication_required"), 401
        return redirect(url_for("login"))
    if request.method == "POST":
        supplied = request.form.get("csrf_token", "")
        expected = session.get("csrf_token", "")
        if not supplied or not secrets.compare_digest(supplied, expected):
            abort(400, "Form expired. Reload the page and try again.")


@app.route("/login", methods=["GET", "POST"])
def login():
    if not app.config["STOCKWISE_PASSWORD"]:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        supplied = request.form.get("password", "")
        if secrets.compare_digest(supplied, app.config["STOCKWISE_PASSWORD"]):
            session.clear()
            session["authenticated"] = True
            return redirect(url_for("dashboard"))
        flash("Incorrect password.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


def form_int(key, label, minimum=0, default=None):
    raw = request.form.get(key, "")
    if raw == "" and default is not None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a whole number.")
    if value < minimum:
        raise ValueError(f"{label} must be at least {minimum}.")
    return value


def form_money(key, label, minimum=0):
    try:
        value = round(float(request.form.get(key, "")), 2)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a valid amount.")
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"{label} must be at least {minimum:.2f}.")
    return value


def form_text(key, label, required=True, limit=120):
    value = request.form.get(key, "").strip()
    if required and not value:
        raise ValueError(f"{label} is required.")
    if len(value) > limit:
        raise ValueError(f"{label} must be {limit} characters or fewer.")
    return value


def valid_fk(con, table, raw, label):
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"Select a valid {label.lower()}.")
    if not con.execute(f"SELECT 1 FROM {table} WHERE id=?", (value,)).fetchone():
        raise ValueError(f"Select a valid {label.lower()}.")
    return value


def record_movement(con, product_id, movement_type, quantity, note):
    delta = quantity if movement_type == "IN" else -quantity
    cur = con.execute("UPDATE products SET stock=stock+?,stock_known=1 WHERE id=? AND (?='IN' OR stock_known=1 AND stock>=?)",
                      (delta, product_id, movement_type, quantity))
    if cur.rowcount != 1:
        raise ValueError("Insufficient stock for this movement.")
    con.execute("INSERT INTO stock_movements(product_id,movement_type,quantity,note,created_at) VALUES(?,?,?,?,?)",
                (product_id, movement_type, quantity, note, datetime.now().isoformat(timespec="seconds")))


def data_anchor(con):
    latest = con.execute("SELECT MAX(sold_at) FROM sales").fetchone()[0]
    try:
        return date.fromisoformat(latest[:10]) if latest else date.today()
    except ValueError:
        return date.today()


def _ml_features(history, next_day, scale):
    """Features for a per-SKU, one-step-ahead demand regression."""
    norm = lambda x: x / scale
    features = [1.0, norm(history[-1]), norm(history[-7]), norm(history[-14]),
                norm(history[-28]), norm(sum(history[-7:]) / 7), norm(sum(history[-28:]) / 28)]
    features.extend(1.0 if next_day.weekday() == weekday else 0.0 for weekday in range(6))
    day_of_year = next_day.timetuple().tm_yday
    angle = 2 * math.pi * day_of_year / 365.25
    features.extend((math.sin(angle), math.cos(angle)))
    return features


def _ridge_fit(rows, targets, alpha=2.0):
    """Solve a small ridge regression system using Gaussian elimination."""
    width = len(rows[0])
    matrix = [[sum(row[i] * row[j] for row in rows) + (alpha if i == j and i else 0.0)
               for j in range(width)] + [sum(row[i] * y for row, y in zip(rows, targets))]
              for i in range(width)]
    for col in range(width):
        pivot = max(range(col, width), key=lambda r: abs(matrix[r][col]))
        if abs(matrix[pivot][col]) < 1e-12:
            return None
        matrix[col], matrix[pivot] = matrix[pivot], matrix[col]
        divisor = matrix[col][col]
        matrix[col] = [value / divisor for value in matrix[col]]
        for row in range(width):
            if row == col:
                continue
            factor = matrix[row][col]
            if factor:
                matrix[row] = [a - factor * b for a, b in zip(matrix[row], matrix[col])]
    return [matrix[i][-1] for i in range(width)]


def _ridge_predict(weights, features):
    return sum(weight * feature for weight, feature in zip(weights, features))


def _ml_forecast(series, start_day, horizon):
    """Fit a demand model and choose it only when a chronological holdout beats the baseline."""
    if len(series) < 120:
        return None
    scale = sum(series) / max(1, len(series))
    if scale <= 0:
        return (0.0, 0.0, "ML ridge regression", None)
    first_target = 28
    holdout = min(28, max(14, len(series) // 5))
    split = len(series) - holdout
    if split - first_target < 45:
        return None
    rows, targets = [], []
    for target_index in range(first_target, split):
        next_day = start_day + timedelta(days=target_index)
        rows.append(_ml_features(series[:target_index], next_day, scale))
        targets.append(series[target_index] / scale)
    weights = _ridge_fit(rows, targets)
    if weights is None:
        return None
    model_errors, baseline_errors = [], []
    for index in range(split, len(series)):
        history = series[:index]
        actual = series[index]
        prediction = max(0.0, _ridge_predict(weights, _ml_features(history, start_day + timedelta(days=index), scale)) * scale)
        baseline = sum(history[-28:]) / min(28, len(history))
        model_errors.append(abs(actual - prediction))
        baseline_errors.append(abs(actual - baseline))
    model_mae = sum(model_errors) / len(model_errors)
    baseline_mae = sum(baseline_errors) / len(baseline_errors)
    if model_mae > baseline_mae * 1.05:
        return None
    # Refit with the full observed series before recursively producing future daily demand.
    rows, targets = [], []
    for target_index in range(first_target, len(series)):
        rows.append(_ml_features(series[:target_index], start_day + timedelta(days=target_index), scale))
        targets.append(series[target_index] / scale)
    weights = _ridge_fit(rows, targets)
    if weights is None:
        return None
    history = list(series)
    total = 0.0
    for offset in range(1, horizon + 1):
        day = start_day + timedelta(days=len(history))
        prediction = max(0.0, _ridge_predict(weights, _ml_features(history, day, scale)) * scale)
        history.append(prediction)
        total += prediction
    return total, total / horizon, "ML ridge regression", model_mae


def forecast_for(con, product_id, horizon=30):
    anchor = data_anchor(con)
    row = con.execute("SELECT MIN(sold_at) FROM sales WHERE product_id=?", (product_id,)).fetchone()
    if not row or not row[0]:
        return 0.0, 0.0, "Insufficient history", None
    first_day = date.fromisoformat(row[0][:10])
    span = (anchor - first_day).days + 1
    rows = con.execute("SELECT sold_at,SUM(quantity) qty FROM sales WHERE product_id=? AND sold_at>=? AND sold_at<=? GROUP BY sold_at",
                       (product_id, first_day.isoformat(), anchor.isoformat())).fetchall()
    daily = {r["sold_at"]: float(r["qty"]) for r in rows}
    series = [daily.get((first_day + timedelta(days=i)).isoformat(), 0.0) for i in range(span)]
    ml_result = _ml_forecast(series, first_day, horizon)
    if ml_result:
        predicted, rate, model, mae = ml_result
        return round(predicted, 1), round(rate, 2), model, round(mae, 2) if mae is not None else None
    recent = [0.0] * max(0, 30-len(series)) + series[-30:]
    avg30 = sum(recent) / 30
    last7 = recent[-7:]
    weighted = sum(v * (i+1) for i, v in enumerate(last7)) / 28
    rate = max(0, .6 * avg30 + .4 * weighted)
    return round(rate*horizon, 1), round(rate, 2), "Weighted moving average", None


@app.route("/")
def dashboard():
    con = connect()
    products = con.execute("SELECT p.*,c.name category,s.name supplier FROM products p LEFT JOIN categories c ON c.id=p.category_id LEFT JOIN suppliers s ON s.id=p.supplier_id WHERE p.active=1 ORDER BY p.name").fetchall()
    anchor = data_anchor(con)
    revenue = con.execute("SELECT COALESCE(SUM(quantity*unit_price),0) FROM sales WHERE sold_at=?", (anchor.isoformat(),)).fetchone()[0]
    top = con.execute("SELECT p.name,SUM(s.quantity) qty FROM sales s JOIN products p ON p.id=s.product_id WHERE s.sold_at>=? AND s.sold_at<=? GROUP BY p.id ORDER BY qty DESC LIMIT 5", ((anchor-timedelta(days=29)).isoformat(), anchor.isoformat())).fetchall()
    alerts = [p for p in products if p["stock_known"] and p["stock"] <= p["reorder_level"]]
    con.close()
    return render_template("dashboard.html", products=products, total=len(products), low=len(alerts), value=sum(p["stock"]*p["unit_cost"] for p in products if p["stock_known"]), revenue=revenue, top=top, alerts=alerts, sales_date=anchor.isoformat())


def catalog_data(con):
    return con.execute("SELECT p.*,c.name category,s.name supplier FROM products p LEFT JOIN categories c ON c.id=p.category_id LEFT JOIN suppliers s ON s.id=p.supplier_id WHERE p.active=1 ORDER BY p.name").fetchall()


@app.route("/products")
def products():
    q = request.args.get("q", "").strip()
    con = connect()
    rows = con.execute("SELECT p.*,c.name category,s.name supplier FROM products p LEFT JOIN categories c ON c.id=p.category_id LEFT JOIN suppliers s ON s.id=p.supplier_id WHERE p.active=1 AND (p.name LIKE ? OR p.sku LIKE ?) ORDER BY p.name", (f"%{q}%", f"%{q}%")).fetchall()
    cats = con.execute("SELECT * FROM categories ORDER BY name").fetchall()
    sups = con.execute("SELECT * FROM suppliers WHERE active=1 ORDER BY name").fetchall()
    con.close()
    return render_template("products.html", products=rows, categories=cats, suppliers=sups, q=q)


def product_values(con):
    sku = form_text("sku", "SKU", limit=40).upper()
    name = form_text("name", "Product name", limit=120)
    category = valid_fk(con, "categories", request.form.get("category_id"), "Category")
    supplier = valid_fk(con, "suppliers", request.form.get("supplier_id"), "Supplier")
    cost = form_money("unit_cost", "Unit cost")
    price = form_money("sale_price", "Sale price")
    stock = form_int("stock", "Stock")
    reorder = form_int("reorder_level", "Reorder level", default=5)
    lead = form_int("lead_time_days", "Lead time", minimum=1, default=7)
    return sku, name, category, supplier, cost, price, stock, reorder, lead


@app.route("/products/add", methods=["POST"])
def add_product():
    con = connect()
    try:
        values = product_values(con)
        sku, name, category, supplier, cost, price, stock, reorder, lead = values
        cur = con.execute("INSERT INTO products(sku,name,category_id,supplier_id,unit_price,unit_cost,sale_price,stock,reorder_level,lead_time_days,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                          (sku, name, category, supplier, price, cost, price, stock, reorder, lead, datetime.now().isoformat(timespec="seconds")))
        if stock:
            con.execute("INSERT INTO stock_movements(product_id,movement_type,quantity,note,created_at) VALUES(?,?,?,?,?)", (cur.lastrowid, "IN", stock, "Opening stock", datetime.now().isoformat(timespec="seconds")))
        con.commit()
        flash("Product added.", "success")
    except (ValueError, sqlite3.IntegrityError) as exc:
        con.rollback()
        flash("Could not add product: " + ("SKU already exists." if isinstance(exc, sqlite3.IntegrityError) else str(exc)), "error")
    finally:
        con.close()
    return redirect(url_for("products"))


@app.route("/products/<int:product_id>/edit", methods=["POST"])
def edit_product(product_id):
    con = connect()
    try:
        p = con.execute("SELECT * FROM products WHERE id=? AND active=1", (product_id,)).fetchone()
        if not p:
            abort(404)
        sku, name, category, supplier, cost, price, _stock, reorder, lead = product_values(con)
        con.execute("UPDATE products SET sku=?,name=?,category_id=?,supplier_id=?,unit_price=?,unit_cost=?,sale_price=?,reorder_level=?,lead_time_days=? WHERE id=?",
                    (sku, name, category, supplier, price, cost, price, reorder, lead, product_id))
        con.commit()
        flash("Product details updated.", "success")
    except (ValueError, sqlite3.IntegrityError) as exc:
        con.rollback()
        flash("Could not update product: " + ("SKU already exists." if isinstance(exc, sqlite3.IntegrityError) else str(exc)), "error")
    finally:
        con.close()
    return redirect(url_for("products"))


@app.route("/products/<int:product_id>/archive", methods=["POST"])
def archive_product(product_id):
    con = connect()
    cur = con.execute("UPDATE products SET active=0 WHERE id=? AND active=1", (product_id,))
    con.commit(); con.close()
    flash("Product archived." if cur.rowcount else "Product not found.", "success" if cur.rowcount else "error")
    return redirect(url_for("products"))


@app.route("/products/export.csv")
def export_products():
    con = connect(); rows = catalog_data(con); con.close()
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["SKU", "Product", "Category", "Supplier", "Unit cost", "Sale price", "Stock", "Reorder level", "Lead time days"])
    for p in rows:
        writer.writerow([p["sku"], p["name"], p["category"] or "", p["supplier"] or "", p["unit_cost"], p["sale_price"], p["stock"], p["reorder_level"], p["lead_time_days"]])
    response = make_response("\ufeff" + stream.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=stockwise-products.csv"
    return response


@app.route("/stock", methods=["GET", "POST"])
def stock():
    con = connect()
    if request.method == "POST":
        try:
            pid = form_int("product_id", "Product", minimum=1)
            qty = form_int("quantity", "Quantity", minimum=1)
            typ = request.form.get("movement_type")
            if typ not in ("IN", "OUT"):
                raise ValueError("Choose IN or OUT for the movement type.")
            if not con.execute("SELECT 1 FROM products WHERE id=? AND active=1", (pid,)).fetchone():
                raise ValueError("Choose an active product.")
            record_movement(con, pid, typ, qty, form_text("note", "Note", required=False, limit=250))
            con.commit(); flash("Stock movement recorded.", "success")
        except ValueError as exc:
            con.rollback(); flash(str(exc), "error")
    prods = con.execute("SELECT id,name,sku,stock,stock_known FROM products WHERE active=1 ORDER BY name").fetchall()
    moves = con.execute("SELECT m.*,p.name product,p.sku FROM stock_movements m JOIN products p ON p.id=m.product_id ORDER BY m.id DESC LIMIT 100").fetchall()
    con.close()
    return render_template("stock.html", products=prods, movements=moves)


@app.route("/sales", methods=["GET", "POST"])
def sales():
    con = connect()
    if request.method == "POST":
        try:
            pid = form_int("product_id", "Product", minimum=1)
            qty = form_int("quantity", "Quantity", minimum=1)
            p = con.execute("SELECT * FROM products WHERE id=? AND active=1", (pid,)).fetchone()
            if not p:
                raise ValueError("Choose an active product.")
            price = form_money("unit_price", "Unit sale price", minimum=0) if request.form.get("unit_price", "") else p["sale_price"]
            if not p["stock_known"]:
                raise ValueError("Set this product's opening stock with a stock receipt before recording a sale.")
            cur = con.execute("UPDATE products SET stock=stock-? WHERE id=? AND stock_known=1 AND stock>=?", (qty, pid, qty))
            if cur.rowcount != 1:
                raise ValueError("Sale rejected: available stock is lower than the quantity entered.")
            ref = "S-" + datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2).upper()
            con.execute("INSERT INTO sales(product_id,quantity,unit_price,sold_at,reference) VALUES(?,?,?,?,?)", (pid, qty, price, date.today().isoformat(), ref))
            con.execute("INSERT INTO stock_movements(product_id,movement_type,quantity,note,created_at) VALUES(?,?,?,?,?)", (pid, "OUT", qty, "Sale " + ref, datetime.now().isoformat(timespec="seconds")))
            con.commit(); flash(f"Sale {ref} recorded.", "success")
        except ValueError as exc:
            con.rollback(); flash(str(exc), "error")
    prods = con.execute("SELECT id,name,sku,stock,stock_known,sale_price FROM products WHERE active=1 ORDER BY name").fetchall()
    rows = con.execute("SELECT s.*,p.name product,p.sku FROM sales s JOIN products p ON p.id=s.product_id ORDER BY s.id DESC LIMIT 100").fetchall()
    con.close()
    return render_template("sales.html", products=prods, sales=rows)


@app.route("/suppliers", methods=["GET", "POST"])
def suppliers():
    con = connect()
    if request.method == "POST":
        try:
            name = form_text("name", "Supplier name", limit=120)
            phone = form_text("phone", "Phone", required=False, limit=40)
            email = form_text("email", "Email", required=False, limit=120)
            if email and ("@" not in email or "." not in email.rsplit("@", 1)[-1]):
                raise ValueError("Enter a valid supplier email address.")
            con.execute("INSERT INTO suppliers(name,phone,email) VALUES(?,?,?)", (name, phone, email))
            con.commit(); flash("Supplier added.", "success")
        except (ValueError, sqlite3.IntegrityError) as exc:
            con.rollback(); flash("Could not add supplier: " + str(exc), "error")
    rows = con.execute("SELECT s.*,COUNT(DISTINCT p.id) product_count FROM suppliers s LEFT JOIN products p ON p.supplier_id=s.id AND p.active=1 WHERE s.active=1 GROUP BY s.id ORDER BY s.name").fetchall()
    con.close()
    return render_template("suppliers.html", suppliers=rows)


@app.route("/suppliers/<int:supplier_id>/archive", methods=["POST"])
def archive_supplier(supplier_id):
    con = connect(); con.execute("UPDATE suppliers SET active=0 WHERE id=?", (supplier_id,)); con.commit(); con.close()
    flash("Supplier archived. Existing products and orders retain their supplier history.", "success")
    return redirect(url_for("suppliers"))


@app.route("/purchase-orders", methods=["GET", "POST"])
def purchase_orders():
    con = connect()
    if request.method == "POST":
        try:
            supplier_id = form_int("supplier_id", "Supplier", minimum=1)
            product_id = form_int("product_id", "Product", minimum=1)
            qty = form_int("quantity", "Quantity", minimum=1)
            supplier = con.execute("SELECT id FROM suppliers WHERE id=? AND active=1", (supplier_id,)).fetchone()
            product = con.execute("SELECT * FROM products WHERE id=? AND active=1", (product_id,)).fetchone()
            if not supplier or not product:
                raise ValueError("Choose an active supplier and product.")
            raw_cost = request.form.get("unit_cost", "")
            cost = form_money("unit_cost", "Unit cost") if raw_cost else product["unit_cost"]
            notes = form_text("notes", "Notes", required=False, limit=250)
            order_no = "PO-" + datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2).upper()
            cur = con.execute("INSERT INTO purchase_orders(order_no,supplier_id,status,notes,created_at) VALUES(?,?, 'Ordered',?,?)", (order_no, supplier_id, notes, datetime.now().isoformat(timespec="seconds")))
            con.execute("INSERT INTO purchase_order_items(order_id,product_id,quantity,unit_cost) VALUES(?,?,?,?)", (cur.lastrowid, product_id, qty, cost))
            con.commit(); flash(f"Purchase order {order_no} created.", "success")
        except (ValueError, sqlite3.IntegrityError) as exc:
            con.rollback(); flash(str(exc), "error")
    orders = con.execute("SELECT o.*,s.name supplier,(SELECT COUNT(*) FROM purchase_order_items i WHERE i.order_id=o.id) lines,(SELECT SUM(i.quantity*i.unit_cost) FROM purchase_order_items i WHERE i.order_id=o.id) total FROM purchase_orders o JOIN suppliers s ON s.id=o.supplier_id ORDER BY o.id DESC LIMIT 100").fetchall()
    suppliers_list = con.execute("SELECT id,name FROM suppliers WHERE active=1 ORDER BY name").fetchall()
    products_list = con.execute("SELECT id,name,sku,unit_cost FROM products WHERE active=1 ORDER BY name").fetchall()
    con.close()
    return render_template("purchase_orders.html", orders=orders, suppliers=suppliers_list, products=products_list)


@app.route("/purchase-orders/<int:order_id>/receive", methods=["POST"])
def receive_purchase_order(order_id):
    con = connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        order = con.execute("SELECT * FROM purchase_orders WHERE id=?", (order_id,)).fetchone()
        if not order or order["status"] != "Ordered":
            raise ValueError("Only an ordered purchase order can be received.")
        for item in con.execute("SELECT * FROM purchase_order_items WHERE order_id=?", (order_id,)).fetchall():
            record_movement(con, item["product_id"], "IN", item["quantity"], "Received " + order["order_no"])
            con.execute("UPDATE products SET unit_cost=? WHERE id=?", (item["unit_cost"], item["product_id"]))
        con.execute("UPDATE purchase_orders SET status='Received',received_at=? WHERE id=?", (datetime.now().isoformat(timespec="seconds"), order_id))
        con.commit(); flash("Purchase order received and stock updated.", "success")
    except ValueError as exc:
        con.rollback(); flash(str(exc), "error")
    finally:
        con.close()
    return redirect(url_for("purchase_orders"))


@app.route("/purchase-orders/<int:order_id>/cancel", methods=["POST"])
def cancel_purchase_order(order_id):
    con = connect(); cur = con.execute("UPDATE purchase_orders SET status='Cancelled' WHERE id=? AND status='Ordered'", (order_id,)); con.commit(); con.close()
    flash("Purchase order cancelled." if cur.rowcount else "This order can no longer be cancelled.", "success" if cur.rowcount else "error")
    return redirect(url_for("purchase_orders"))


@app.route("/forecast")
def forecast():
    con = connect(); products = con.execute("SELECT * FROM products WHERE active=1 ORDER BY name").fetchall(); output = []
    for p in products:
        predicted, daily, model, mae = forecast_for(con, p["id"])
        target = math.ceil(daily*p["lead_time_days"]) + max(2, math.ceil(daily*3))
        output.append(dict(id=p["id"], sku=p["sku"], name=p["name"], stock=p["stock"], stock_known=bool(p["stock_known"]), daily=daily, predicted=predicted, model=model, mae=mae, lead=p["lead_time_days"], target=target, reorder=max(0, target-p["stock"]) if p["stock_known"] else 0, low=bool(p["stock_known"] and p["stock"] <= p["reorder_level"])))
    con.close(); return render_template("forecast.html", items=output)


@app.route("/reports")
def reports():
    con = connect()
    end = data_anchor(con)
    con.close()
    try:
        start = date.fromisoformat(request.args.get("start", (end-timedelta(days=13)).isoformat()))
        finish = date.fromisoformat(request.args.get("end", end.isoformat()))
        if start > finish or (finish-start).days > 365:
            raise ValueError
    except ValueError:
        start, finish = end-timedelta(days=13), end
        flash("Choose a valid date range of no more than 366 days.", "error")
    con = connect(); labels = []; revenues = []; quantities = []
    for i in range((finish-start).days+1):
        d = (start+timedelta(days=i)).isoformat(); labels.append(d[5:]); row = con.execute("SELECT COALESCE(SUM(quantity*unit_price),0),COALESCE(SUM(quantity),0) FROM sales WHERE sold_at=?", (d,)).fetchone(); revenues.append(round(row[0], 2)); quantities.append(row[1])
    summary = con.execute("SELECT COALESCE(SUM(quantity*unit_price),0),COALESCE(SUM(quantity),0) FROM sales WHERE sold_at BETWEEN ? AND ?", (start.isoformat(), finish.isoformat())).fetchone()
    con.close(); return render_template("reports.html", labels=labels, revenues=revenues, quantities=quantities, total=summary[0], units=summary[1], start=start.isoformat(), end=finish.isoformat())


@app.route("/api/summary")
def api_summary():
    con = connect(); rows = con.execute("SELECT id,name,sku,stock,stock_known,reorder_level,lead_time_days FROM products WHERE active=1 ORDER BY name").fetchall(); data = []
    for p in rows:
        forecast, daily, model, mae = forecast_for(con, p["id"]); data.append(dict(product=p["name"], sku=p["sku"], stock=p["stock"] if p["stock_known"] else None, stock_known=bool(p["stock_known"]), forecast_30d=forecast, daily_demand=daily, forecast_method=model, validation_mae=mae, low_stock=bool(p["stock_known"] and p["stock"] <= p["reorder_level"])))
    con.close(); return jsonify(data)


@app.route("/health")
def health():
    try:
        con = connect(); con.execute("SELECT 1"); con.close()
        return jsonify(status="ok", application="Stockwise", database="ok")
    except sqlite3.Error:
        return jsonify(status="error", database="unavailable"), 503


@app.errorhandler(400)
def bad_request(error):
    if request.path.startswith("/api/"):
        return jsonify(error="bad_request", message=str(error.description)), 400
    return render_template("error.html", code=400, message=str(error.description)), 400


@app.errorhandler(404)
def not_found(error):
    if request.path.startswith("/api/"):
        return jsonify(error="not_found"), 404
    return render_template("error.html", code=404, message="That page or record was not found."), 404


init_db()

if __name__ == "__main__":
    print("Stockwise is ready at http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
