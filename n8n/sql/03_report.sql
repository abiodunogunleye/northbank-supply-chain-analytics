-- Warehouse Exception Manager: report logic.
-- Every rule matches expected_results.py (the answer key). d = report date.
--
--   Received:   order_date = d (cancelled included)
--   Dispatched: dispatched_date = d
--   Backlog:    order_date <= d, not Cancelled, not dispatched by end of d.
--               Delivered orders with a blank dispatched_date count as dispatched.
--   Delayed:    backlog orders with promised_date < d
--   Below ROP:  on_hand at end of d < reorder_point; days of cover =
--               on_hand / avg daily qty_ordered over the 28 days ending d
--               (non-cancelled orders, window clipped at the first data date)
--   Overdue PO: promised_date < d and not received by end of d
--
-- wem.report_json(d) returns everything as one JSONB document, in the same
-- structure as `python expected_results.py D --json`.

CREATE SCHEMA wem;

-- ---------------------------------------------------------------- constants
CREATE FUNCTION wem.first_date() RETURNS date
    LANGUAGE sql IMMUTABLE AS $$ SELECT date '2026-08-18' $$;

CREATE FUNCTION wem.last_date() RETURNS date
    LANGUAGE sql IMMUTABLE AS $$ SELECT date '2026-11-15' $$;

CREATE FUNCTION wem.demand_window_days() RETURNS integer
    LANGUAGE sql IMMUTABLE AS $$ SELECT 28 $$;

-- ------------------------------------------------------- de-duplicated orders
-- The duplicates are exact copies of whole rows.
CREATE VIEW wem.orders_clean AS
SELECT DISTINCT * FROM raw.orders;

-- ------------------------------------------------------------------ backlog
CREATE FUNCTION wem.backlog_orders(d date) RETURNS SETOF wem.orders_clean
    LANGUAGE sql STABLE AS $$
    SELECT o.*
    FROM wem.orders_clean o
    WHERE o.order_date <= d
      AND o.status <> 'Cancelled'
      AND NOT (o.dispatched_date IS NULL AND o.status = 'Delivered')
      AND (o.dispatched_date IS NULL OR o.dispatched_date > d)
$$;

-- ---------------------------------------------------------- delayed orders
CREATE FUNCTION wem.delayed_orders(d date)
    RETURNS TABLE (order_id text, order_date date, promised_date date, days_late integer)
    LANGUAGE sql STABLE AS $$
    SELECT b.order_id, b.order_date, b.promised_date, (d - b.promised_date)
    FROM wem.backlog_orders(d) b
    WHERE b.promised_date < d
    ORDER BY (d - b.promised_date) DESC, b.order_id COLLATE "C"
$$;

-- ------------------------------------------------ SKUs below reorder point
-- top_n NULL returns every row. total = all SKUs below reorder point.
CREATE FUNCTION wem.below_reorder(d date, top_n integer DEFAULT 10)
    RETURNS TABLE (rank integer, sku text, on_hand integer, reorder_point integer,
                   avg_daily_demand numeric, days_of_cover numeric, cover_label text,
                   total integer, window_start date, window_days integer)
    LANGUAGE sql STABLE AS $$
    WITH w AS (
        SELECT greatest(d - (wem.demand_window_days() - 1), wem.first_date()) AS ws
    ), wd AS (
        SELECT ws, (d - ws + 1) AS days FROM w
    ), demand AS (
        SELECT l.sku, sum(l.qty_ordered) AS qty
        FROM raw.order_lines l
        JOIN wem.orders_clean o ON o.order_id = l.order_id
        CROSS JOIN wd
        WHERE o.order_date BETWEEN wd.ws AND d
          AND o.status <> 'Cancelled'
        GROUP BY l.sku
    ), below AS (
        SELECT i.sku, i.on_hand, p.reorder_point, coalesce(dm.qty, 0) AS qty,
               CASE WHEN coalesce(dm.qty, 0) > 0
                    THEN i.on_hand::numeric * wd.days / dm.qty END AS cover,
               wd.ws, wd.days
        FROM raw.inventory_daily i
        JOIN raw.products p ON p.sku = i.sku
        LEFT JOIN demand dm ON dm.sku = i.sku
        CROSS JOIN wd
        WHERE i.date = d
          AND i.on_hand < p.reorder_point
    ), ranked AS (
        SELECT b.*,
               row_number() OVER (ORDER BY b.cover NULLS LAST, b.sku COLLATE "C")::integer AS rn,
               count(*) OVER ()::integer AS n
        FROM below b
    )
    SELECT r.rn, r.sku, r.on_hand, r.reorder_point,
           round(r.qty::numeric / r.days, 2),
           round(r.cover, 1),
           coalesce(round(r.cover, 1)::text, 'no recent demand'),
           r.n, r.ws, r.days
    FROM ranked r
    WHERE top_n IS NULL OR r.rn <= top_n
    ORDER BY r.rn
$$;

-- ------------------------------------------------------------ overdue POs
CREATE FUNCTION wem.overdue_pos(d date)
    RETURNS TABLE (po_id text, supplier_id text, sku text, qty_ordered integer,
                   promised_date date, days_overdue integer)
    LANGUAGE sql STABLE AS $$
    SELECT p.po_id, p.supplier_id, p.sku, p.qty_ordered, p.promised_date,
           (d - p.promised_date)
    FROM raw.purchase_orders p
    WHERE p.promised_date < d
      AND (p.received_date IS NULL OR p.received_date > d)
    ORDER BY (d - p.promised_date) DESC, p.po_id COLLATE "C"
$$;

-- ---------------------------------------------------------------- summary
CREATE FUNCTION wem.summary(d date)
    RETURNS TABLE (orders_received integer, orders_dispatched integer, backlog integer,
                   delayed_orders integer, skus_below_reorder integer, overdue_pos integer,
                   pos_received_short integer)
    LANGUAGE sql STABLE AS $$
    SELECT
        (SELECT count(*) FROM wem.orders_clean o WHERE o.order_date = d)::integer,
        (SELECT count(*) FROM wem.orders_clean o WHERE o.dispatched_date = d)::integer,
        (SELECT count(*) FROM wem.backlog_orders(d))::integer,
        (SELECT count(*) FROM wem.delayed_orders(d))::integer,
        (SELECT count(*) FROM raw.inventory_daily i JOIN raw.products p ON p.sku = i.sku
          WHERE i.date = d AND i.on_hand < p.reorder_point)::integer,
        (SELECT count(*) FROM wem.overdue_pos(d))::integer,
        (SELECT count(*) FROM raw.purchase_orders p
          WHERE p.received_date <= d AND p.qty_received < p.qty_ordered)::integer
$$;

-- ----------------------------------------------------------- data quality
-- Returns {"data_quality": {...}, "notes": [...]}, matching expected_results.py.
CREATE FUNCTION wem.dq(d date) RETURNS jsonb
    LANGUAGE plpgsql STABLE AS $$
DECLARE
    n_raw        integer;
    n_clean      integer;
    n_dispatched integer;
    n_labour     integer;
    uncertain    text[];
    no_promise   text[];
    notes        text[] := '{}';
BEGIN
    SELECT count(*) INTO n_raw FROM raw.orders;
    SELECT count(*) INTO n_clean FROM wem.orders_clean;
    SELECT count(*) INTO n_dispatched FROM wem.orders_clean o WHERE o.dispatched_date = d;
    SELECT coalesce(sum(l.orders_picked), 0) INTO n_labour FROM raw.labour_daily l WHERE l.date = d;

    SELECT coalesce(array_agg(o.order_id ORDER BY o.order_id COLLATE "C"), '{}') INTO uncertain
    FROM wem.orders_clean o
    WHERE o.dispatched_date IS NULL AND o.status = 'Delivered'
      AND o.order_date <= d
      AND NOT (o.delivered_date IS NOT NULL AND o.delivered_date <= d);

    SELECT coalesce(array_agg(b.order_id ORDER BY b.order_id COLLATE "C"), '{}') INTO no_promise
    FROM wem.backlog_orders(d) b
    WHERE b.promised_date IS NULL;

    notes := notes || format('Removed %s duplicate order rows (%s -> %s).',
                             n_raw - n_clean, n_raw, n_clean);
    IF n_labour <> n_dispatched THEN
        notes := notes || format(
            'Dispatched on %s: orders.csv gives %s, labour_daily orders_picked gives %s '
            '(difference %s; likely blank dispatched_date rows).',
            d, n_dispatched, n_labour, n_labour - n_dispatched);
    END IF;
    IF cardinality(uncertain) > 0 THEN
        notes := notes || format(
            '%s Delivered order(s) with a blank dispatched_date may have been open on %s; '
            'treated as dispatched: %s.',
            cardinality(uncertain), d, array_to_string(uncertain, ', '));
    END IF;
    IF cardinality(no_promise) > 0 THEN
        notes := notes || format(
            '%s backlog order(s) have a blank promised_date and are excluded from delayed: %s.',
            cardinality(no_promise), array_to_string(no_promise, ', '));
    END IF;

    RETURN jsonb_build_object(
        'data_quality', jsonb_build_object(
            'orders_rows_raw', n_raw,
            'orders_unique', n_clean,
            'duplicate_rows_removed', n_raw - n_clean,
            'labour_orders_picked', n_labour,
            'dispatch_count_difference', n_labour - n_dispatched,
            'uncertain_open_orders', to_jsonb(uncertain),
            'backlog_blank_promised', to_jsonb(no_promise),
            'blank_dispatched_on_delivered',
                (SELECT count(*) FROM wem.orders_clean o
                  WHERE o.dispatched_date IS NULL AND o.status = 'Delivered'),
            'blank_delivered_on_delivered',
                (SELECT count(*) FROM wem.orders_clean o
                  WHERE o.delivered_date IS NULL AND o.status = 'Delivered'),
            'blank_promised',
                (SELECT count(*) FROM wem.orders_clean o WHERE o.promised_date IS NULL)),
        'notes', to_jsonb(notes));
END
$$;

-- ------------------------------------------------------- whole report
CREATE FUNCTION wem.report_json(d date) RETURNS jsonb
    LANGUAGE plpgsql STABLE AS $$
DECLARE
    dup_id  text;
    s       record;
    dq      jsonb;
    w_start date;
    w_days  integer;
BEGIN
    IF d IS NULL OR d < wem.first_date() OR d > wem.last_date() THEN
        RAISE EXCEPTION 'Report date % is outside the data range % to %',
            d, wem.first_date(), wem.last_date();
    END IF;

    SELECT o.order_id INTO dup_id
    FROM wem.orders_clean o GROUP BY o.order_id HAVING count(*) > 1 LIMIT 1;
    IF dup_id IS NOT NULL THEN
        RAISE EXCEPTION 'order_id % is still not unique after removing exact duplicates', dup_id;
    END IF;

    SELECT * INTO s FROM wem.summary(d);
    dq := wem.dq(d);
    w_start := greatest(d - (wem.demand_window_days() - 1), wem.first_date());
    w_days := d - w_start + 1;

    RETURN jsonb_build_object(
        'report_date', to_char(d, 'YYYY-MM-DD'),
        'summary', to_jsonb(s),
        'delayed_orders', coalesce((
            SELECT jsonb_agg(jsonb_build_object(
                       'order_id', x.order_id,
                       'order_date', x.order_date,
                       'promised_date', x.promised_date,
                       'days_late', x.days_late)
                   ORDER BY x.days_late DESC, x.order_id COLLATE "C")
            FROM wem.delayed_orders(d) x), '[]'::jsonb),
        'below_reorder', jsonb_build_object(
            'total', s.skus_below_reorder,
            'window_start', w_start,
            'window_days', w_days,
            'top', coalesce((
                SELECT jsonb_agg(jsonb_build_object(
                           'sku', b.sku,
                           'on_hand', b.on_hand,
                           'reorder_point', b.reorder_point,
                           'avg_daily_demand', b.avg_daily_demand,
                           'days_of_cover', b.days_of_cover,
                           'cover_label', b.cover_label)
                       ORDER BY b.rank)
                FROM wem.below_reorder(d, 10) b), '[]'::jsonb)),
        'overdue_pos', coalesce((
            SELECT jsonb_agg(jsonb_build_object(
                       'po_id', p.po_id,
                       'supplier_id', p.supplier_id,
                       'sku', p.sku,
                       'qty_ordered', p.qty_ordered,
                       'promised_date', p.promised_date,
                       'days_overdue', p.days_overdue)
                   ORDER BY p.days_overdue DESC, p.po_id COLLATE "C")
            FROM wem.overdue_pos(d) p), '[]'::jsonb),
        'data_quality', dq -> 'data_quality',
        'notes', dq -> 'notes');
END
$$;
