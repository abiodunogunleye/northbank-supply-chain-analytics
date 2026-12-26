-- Load the CSVs from data/, mounted read-only at /import.
-- Runs once, on the container's first start, as the database owner.

COPY raw.orders          FROM '/import/orders.csv'          WITH (FORMAT csv, HEADER true);
COPY raw.order_lines     FROM '/import/order_lines.csv'     WITH (FORMAT csv, HEADER true);
COPY raw.products        FROM '/import/products.csv'        WITH (FORMAT csv, HEADER true);
COPY raw.inventory_daily FROM '/import/inventory_daily.csv' WITH (FORMAT csv, HEADER true);
COPY raw.suppliers       FROM '/import/suppliers.csv'       WITH (FORMAT csv, HEADER true);
COPY raw.purchase_orders FROM '/import/purchase_orders.csv' WITH (FORMAT csv, HEADER true);
COPY raw.labour_daily    FROM '/import/labour_daily.csv'    WITH (FORMAT csv, HEADER true);

CREATE INDEX order_lines_order_id_idx ON raw.order_lines (order_id);
CREATE INDEX orders_order_date_idx    ON raw.orders (order_date);

ANALYZE;
