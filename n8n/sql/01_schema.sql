-- Warehouse Exception Manager: raw tables, one per CSV in data/.
-- Loaded as-is (duplicates and blanks included) so the data-quality checks
-- can see them. Blank CSV fields load as NULL.

CREATE SCHEMA raw;

CREATE TABLE raw.orders (
    order_id        text NOT NULL,
    order_date      date,
    customer_id     text,
    region          text,
    promised_date   date,
    dispatched_date date,
    delivered_date  date,
    lines_ordered   integer,
    lines_shipped   integer,
    status          text
);

CREATE TABLE raw.order_lines (
    order_id    text NOT NULL,
    sku         text NOT NULL,
    qty_ordered integer NOT NULL,
    qty_shipped integer NOT NULL
);

CREATE TABLE raw.products (
    sku            text PRIMARY KEY,
    description    text,
    category       text,
    unit_cost      numeric(10, 2),
    unit_price     numeric(10, 2),
    supplier_id    text,
    reorder_point  integer NOT NULL,
    lead_time_days integer
);

CREATE TABLE raw.inventory_daily (
    date      date    NOT NULL,
    sku       text    NOT NULL,
    on_hand   integer NOT NULL,
    allocated integer NOT NULL,
    PRIMARY KEY (date, sku)
);

CREATE TABLE raw.suppliers (
    supplier_id text PRIMARY KEY,
    name        text,
    country     text
);

CREATE TABLE raw.purchase_orders (
    po_id         text PRIMARY KEY,
    supplier_id   text,
    sku           text,
    qty_ordered   integer NOT NULL,
    qty_received  integer NOT NULL,
    order_date    date,
    promised_date date,
    received_date date
);

CREATE TABLE raw.labour_daily (
    date          date    NOT NULL,
    shift         text    NOT NULL,
    operatives    integer,
    hours_worked  numeric(6, 1),
    units_picked  integer,
    orders_picked integer,
    PRIMARY KEY (date, shift)
);
