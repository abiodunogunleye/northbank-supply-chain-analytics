-- Warehouse Exception Manager: settings, replay mode and run log.

-- One row only (id = 1).
--   report_date      fixed date to report on; NULL = today (Europe/London)
--   replay           true = each scheduled run reports on report_date, then
--                    moves it on 1 day (after last_date it wraps to first_date)
--   recipient_email  where the daily email goes. Kept only here, never logged.
CREATE TABLE wem.settings (
    id              integer PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    report_date     date,
    replay          boolean NOT NULL DEFAULT false,
    recipient_email text,
    updated_at      timestamptz NOT NULL DEFAULT now()
);
INSERT INTO wem.settings (id) VALUES (1);

-- Decide which date this run reports on, and move the replay date on.
-- p_trigger: 'schedule' or 'manual'. Manual runs never move the date.
-- The date moves on at the start of the run, so a failing date cannot stall
-- the schedule; the failure is still recorded in wem.run_log.
CREATE FUNCTION wem.next_report_date(p_trigger text)
    RETURNS TABLE (run_date date, recipient text, replay_mode boolean)
    LANGUAGE plpgsql AS $$
DECLARE
    s      wem.settings%ROWTYPE;
    v_date date;
    v_next date;
BEGIN
    IF p_trigger IS NULL OR p_trigger NOT IN ('schedule', 'manual') THEN
        RAISE EXCEPTION 'trigger must be ''schedule'' or ''manual'', got %', p_trigger;
    END IF;

    SELECT * INTO s FROM wem.settings WHERE id = 1 FOR UPDATE;
    v_date := coalesce(s.report_date, (now() AT TIME ZONE 'Europe/London')::date);

    IF s.replay AND p_trigger = 'schedule' THEN
        IF s.report_date IS NULL THEN
            RAISE EXCEPTION 'Replay is on but wem.settings.report_date is not set';
        END IF;
        v_next := s.report_date + 1;
        IF v_next < wem.first_date() OR v_next > wem.last_date() THEN
            v_next := wem.first_date();
        END IF;
        UPDATE wem.settings
        SET report_date = v_next, updated_at = now()
        WHERE id = 1;
    END IF;

    RETURN QUERY SELECT v_date, s.recipient_email, s.replay;
END
$$;

-- One row per workflow run. No email address, customer_id or email body.
CREATE TABLE wem.run_log (
    id                 bigserial PRIMARY KEY,
    run_at             timestamptz NOT NULL DEFAULT now(),
    report_date        date,
    trigger            text CHECK (trigger IN ('schedule', 'manual')),
    replay             boolean,
    status             text NOT NULL CHECK (status IN ('success', 'failed', 'skipped_out_of_range')),
    orders_received    integer,
    orders_dispatched  integer,
    backlog            integer,
    delayed_orders     integer,
    skus_below_reorder integer,
    overdue_pos        integer,
    results            jsonb,
    summary_ok         boolean,
    email_sent         boolean,
    duration_ms        integer,
    error_message      text
);
CREATE INDEX run_log_report_date_idx ON wem.run_log (report_date, id DESC);

-- Keep 90 days of run history. Runs as the owner so the n8n role needs no DELETE.
CREATE FUNCTION wem.purge_run_log() RETURNS integer
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, wem AS $$
    WITH gone AS (
        DELETE FROM wem.run_log WHERE run_at < now() - interval '90 days' RETURNING 1
    )
    SELECT count(*)::integer FROM gone
$$;
