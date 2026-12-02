Dataset: Online Retail
Publisher: UCI Machine Learning Repository
Dataset page: https://archive.ics.uci.edu/dataset/352/online+retail
Original dataset DOI: https://doi.org/10.24432/C5BW33
License: Creative Commons Attribution 4.0 International (CC BY 4.0)
License text: https://creativecommons.org/licenses/by/4.0/
Original citation: Chen, D. (2015). Online Retail [Dataset]. UCI Machine Learning Repository. https://doi.org/10.24432/C5BW33

This project redistributes a derived sample of transaction records from the UCI dataset. The original covers transactions of a UK-based online retailer from 2010-12-01 through 2011-12-09. For presentation, the sample transaction dates are shifted forward by a constant offset to 2025-11-23 through 2026-12-01; the transaction values and spacing are unchanged. The bundled file `uci_online_retail_sample.csv.gz` is a gzip-compressed CSV that keeps the 60 product SKUs with the greatest total sold quantity and includes positive-quantity, positive-unit-price invoice rows whose invoice number does not indicate cancellation. It contains 54,837 rows. Source fields are retained as SKU, description, invoice number, date, quantity, GBP unit price, and country. The project does not claim the retailer is Amazon; these are transactions from the retailer represented in the UCI dataset.

Attribution: Online Retail dataset by Chen (2015), UCI Machine Learning Repository, DOI above; licensed CC BY 4.0. Changes: filtered to a 60-SKU positive-sales sample, shifted dates by a constant offset for presentation, and converted to CSV with renamed column headers and gzip-compressed for compact distribution. Opening stock, reorder points, lead times, and unit costs are illustrative app seed values, not source data. Unit cost is estimated at 60% of sale price.
