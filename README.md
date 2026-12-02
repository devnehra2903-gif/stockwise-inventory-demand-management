# Stockwise — Inventory and Demand Management

A locally runnable inventory application built with Python, Flask, SQLite, Jinja templates, and Chart.js. The bundled demonstration transactions come from a real UK online retailer dataset published by the UCI Machine Learning Repository.

## Run on Windows

1. Install Python 3.10 or later and enable **Add Python to PATH**.
2. Extract the project folder.
3. Double-click `run_windows.bat`, or open PowerShell in this folder and run:

   ```powershell
   python -m pip install -r requirements.txt
   python app.py
   ```

4. Open <http://127.0.0.1:5000>. Leave the terminal window open while using the site; press Ctrl+C there to stop it.

The app creates `inventory.db` beside `app.py` on first start. A fresh database imports the bundled UCI transaction sample without making a network request. An untouched starter database from the earlier project version is automatically replaced with the real dataset; databases containing business activity are preserved. Set `STOCKWISE_DB` before launching to choose another database file. Back up the database before moving or replacing it.

## Real dataset and limits

The sample is drawn from UCI's **Online Retail** dataset, which records transactions for a UK-based online retailer from 2010-12-01 to 2011-12-09. For presentation, sample dates are shifted forward by a constant offset to 2025-11-23 through 2026-12-01; transaction values and spacing are unchanged. This project includes positive-quantity, positive-price, non-cancelled invoice lines for the 60 products with the highest total units sold. It contains 54,837 transaction rows and retains SKU, description, invoice reference, date, quantity, unit price in GBP, and country. See `data/README.txt` for attribution and filtering details.

These historical transactions are genuine, but the source has no current on-hand inventory, purchase costs, categories, or supplier records. For presentation, imported products receive illustrative opening stock, reorder points, and lead times scaled from the sample sales volume; a few products start below reorder level to demonstrate alerts. Unit cost is estimated at 60% of sale price because purchase costs are absent from the source. These are demo values, not verified inventory or costs. Add your actual suppliers and costs before operational use. The historic sale prices are in GBP, and reports use those source values.

The sample represents one retailer's past UK sales, not your STR project's own supply chain. Replace it with authorized STR sales and inventory records before operational decisions. Forecasts are an ML-assisted baseline over this old sample, not guaranteed demand.

## Features

- Dashboard with product count, known-stock alerts, inventory cost valuation, sales on the latest data date, and best sellers.
- Product create, edit, search, archive, CSV export, separate unit cost and sale price, reorder thresholds, and lead time.
- Supplier directory with archive behavior that preserves historical references.
- Sales recording with optional per-sale price override, automatic stock deduction, and movement ledger entry.
- Manual stock receipts and issues with insufficient-stock protection and an audit trail.
- Purchase orders with supplier, product, quantity, estimated cost, cancel, and receive actions.
- Demand forecast and suggested replenishment based on recent sales and supplier lead time.
- Date-filtered revenue and unit reports, JSON summary endpoint, and database health endpoint.
- SQLite foreign keys, transactional stock changes, form validation, CSRF tokens, safer response headers, and in-place schema upgrades.

## Forecasting

The app trains a small per-product ridge regression model from daily sales, using demand lags (1, 7, 14, and 28 days), 7- and 28-day averages, weekday effects, and annual seasonality. It evaluates the model on the latest 14–28 days and uses the model only when its mean absolute error (MAE) is no more than 5% worse than a recent-mean baseline. Products with too little history, or where the model performs worse, use the existing weighted moving-average baseline (60% 30-day mean, 40% seven-day weighted mean). Suggested stock covers forecast demand over supplier lead time plus a three-day safety buffer, with a two-unit minimum. Reorder quantities are withheld until on-hand stock is known. This is a lightweight ML baseline, not a guarantee of demand; its sample dates are presentation-shifted from historical UCI transactions, so operational use requires actual recent sales and ongoing accuracy checks.

## Routes

`/` dashboard · `/products` catalog · `/stock` movement ledger · `/sales` sales · `/purchase-orders` purchasing · `/suppliers` supplier directory · `/forecast` forecast · `/reports` analytics · `/api/summary` JSON · `/health` health check.

## API keys and costs

No API keys or paid services are required. The dataset is bundled locally. The source dataset is available at no charge under **CC BY 4.0**; attribution is included in `data/README.txt`. Installing Flask with pip requires internet access unless Flask is already installed. Chart.js loads from jsDelivr, so charts need internet; core inventory pages and data work locally.

## Scope and deployment

This is a single-user application. It does not include role permissions, multi-location stock, tax/accounting integration, returns, or partial purchase receipts. For hosting, the repository includes a `Procfile` that starts the app with Waitress. Configure `STOCKWISE_PASSWORD` to enable the sign-in page, set `STOCKWISE_SECRET_KEY` to a long random secret, set `STOCKWISE_COOKIE_SECURE=true` when served over HTTPS, and point `STOCKWISE_DB` to a persistent writable disk path. Without a persistent disk, SQLite data can be lost when the hosting service restarts or redeploys. Do not expose the app publicly without setting these values. The JavaScript charts load from a CDN, so charts need an internet connection.

### Deploying this Flask app on Vercel

Vercel detects the root-level `app.py` Flask application automatically. On Vercel, the app uses `/tmp/inventory.db` because the deployment filesystem is read-only. Set these two variables in **Vercel → Project → Settings → Environment Variables**, then redeploy:

- `STOCKWISE_PASSWORD`: a strong password for the app sign-in page.
- `STOCKWISE_SECRET_KEY`: a long, random secret used to sign login sessions.

The app will show a configuration error until both are set. Vercel `/tmp` is temporary and each serverless instance can have a separate database. This makes the demo start, but it is not durable storage for real inventory: changes may disappear or differ between instances. For real use, move the database layer to a managed persistent database or host the app on a service with a persistent disk.

## Project structure

```text
app.py
requirements.txt
Procfile
.gitignore
run_windows.bat
data/uci_online_retail_sample.csv.gz
data/README.txt
templates/
static/
inventory.db (created on first run)
```
