#!/usr/bin/env python3
"""Answer key for the Northbank daily operations report.

Usage:
    python expected_results.py 2026-10-25          # human-readable report
    python expected_results.py 2026-10-25 --json   # same results as JSON

Prints the values the automation must match for the given report date:
orders received and dispatched that day, backlog at end of day, delayed
orders, SKUs below reorder point (with days of cover) and overdue purchase
orders.

The CSVs are a final snapshot as of 2026-11-15, so the state on any earlier
date is rebuilt from the event dates. Duplicate order rows are removed first.

Definitions (D = report date):
- Received:    order_date == D (cancelled orders included).
- Dispatched:  dispatched_date == D.
- Backlog:     order_date <= D, not Cancelled, and not dispatched by end of D.
               Delivered orders with a blank dispatched_date count as dispatched.
- Delayed:     backlog orders with promised_date < D.
- Below ROP:   on_hand at end of D < reorder_point. Days of cover = on_hand /
               average daily qty_ordered over the 28 days ending D
               (non-cancelled orders; fewer days near the start of the data).
- Overdue PO:  promised_date < D and not received by end of D.

The --json output has the same structure as wem.report_json(d) in
n8n/sql/03_report.sql; tests/compare_results.py compares the two.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

DATA_DIR = Path(__file__).resolve().parent / "data"
FIRST_DATE = pd.Timestamp("2026-08-18")
LAST_DATE = pd.Timestamp("2026-11-15")
DEMAND_WINDOW_DAYS = 28
TOP_N_JSON = 10
NO_DEMAND = "no recent demand"


def parse_args(argv: list[str]) -> tuple[pd.Timestamp, bool]:
    args = argv[1:]
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    if len(args) != 1:
        print("Usage: python expected_results.py YYYY-MM-DD [--json]", file=sys.stderr)
        sys.exit(2)
    try:
        d = pd.to_datetime(args[0], format="%Y-%m-%d")
    except (ValueError, TypeError):
        print(f"Invalid date '{args[0]}': expected YYYY-MM-DD.", file=sys.stderr)
        sys.exit(2)
    if not FIRST_DATE <= d <= LAST_DATE:
        print(f"Date {d.date()} is outside the data range "
              f"{FIRST_DATE.date()} to {LAST_DATE.date()}.", file=sys.stderr)
        sys.exit(2)
    return d, as_json


def load_data() -> dict[str, pd.DataFrame]:
    return {
        "orders": pd.read_csv(DATA_DIR / "orders.csv", parse_dates=[
            "order_date", "promised_date", "dispatched_date", "delivered_date"]),
        "lines": pd.read_csv(DATA_DIR / "order_lines.csv"),
        "products": pd.read_csv(DATA_DIR / "products.csv"),
        "inventory": pd.read_csv(DATA_DIR / "inventory_daily.csv", parse_dates=["date"]),
        "pos": pd.read_csv(DATA_DIR / "purchase_orders.csv", parse_dates=[
            "order_date", "promised_date", "received_date"]),
        "labour": pd.read_csv(DATA_DIR / "labour_daily.csv", parse_dates=["date"]),
    }


def dedup_orders(orders: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    clean = orders.drop_duplicates().reset_index(drop=True)
    if not clean["order_id"].is_unique:
        dupes = clean.loc[clean["order_id"].duplicated(keep=False), "order_id"].unique()
        raise ValueError(f"order_id still not unique after removing exact duplicates: "
                         f"{list(dupes)[:10]}")
    return clean, len(orders) - len(clean)


def compute(d: pd.Timestamp, data: dict[str, pd.DataFrame] | None = None) -> dict:
    """Compute every figure in the report for date d."""
    data = data if data is not None else load_data()
    orders, n_dupes = dedup_orders(data["orders"])
    notes: list[str] = [f"Removed {n_dupes} duplicate order rows "
                        f"({len(data['orders'])} -> {len(orders)})."]

    # ---- orders received / dispatched on D ----
    received = int((orders["order_date"] == d).sum())
    dispatched = int((orders["dispatched_date"] == d).sum())
    labour_orders = int(data["labour"].loc[data["labour"]["date"] == d, "orders_picked"].sum())
    if labour_orders != dispatched:
        notes.append(f"Dispatched on {d.date()}: orders.csv gives {dispatched}, "
                     f"labour_daily orders_picked gives {labour_orders} "
                     f"(difference {labour_orders - dispatched}; likely blank dispatched_date rows).")

    # ---- backlog at end of D ----
    blank_disp_delivered = orders["dispatched_date"].isna() & (orders["status"] == "Delivered")
    not_dispatched_by_d = orders["dispatched_date"].isna() | (orders["dispatched_date"] > d)
    open_mask = ((orders["order_date"] <= d)
                 & (orders["status"] != "Cancelled")
                 & ~blank_disp_delivered
                 & not_dispatched_by_d)
    backlog = orders[open_mask]

    uncertain = blank_disp_delivered & (orders["order_date"] <= d) & ~(
        orders["delivered_date"].notna() & (orders["delivered_date"] <= d))
    uncertain_ids = sorted(orders.loc[uncertain, "order_id"])
    if uncertain_ids:
        notes.append(f"{len(uncertain_ids)} Delivered order(s) with a blank dispatched_date "
                     f"may have been open on {d.date()}; treated as dispatched: "
                     f"{', '.join(uncertain_ids)}.")

    # ---- delayed orders ----
    no_promise = backlog["promised_date"].isna()
    no_promise_ids = sorted(backlog.loc[no_promise, "order_id"])
    if no_promise_ids:
        notes.append(f"{len(no_promise_ids)} backlog order(s) have a blank promised_date and "
                     f"are excluded from delayed: {', '.join(no_promise_ids)}.")
    delayed = backlog[backlog["promised_date"] < d].copy()
    delayed["days_late"] = (d - delayed["promised_date"]).dt.days
    delayed = delayed.sort_values(["days_late", "order_id"], ascending=[False, True])

    # ---- SKUs below reorder point ----
    window_start = max(d - pd.Timedelta(days=DEMAND_WINDOW_DAYS - 1), FIRST_DATE)
    window_days = (d - window_start).days + 1
    in_window = orders[(orders["order_date"] >= window_start)
                       & (orders["order_date"] <= d)
                       & (orders["status"] != "Cancelled")]
    window_qty = (data["lines"][data["lines"]["order_id"].isin(in_window["order_id"])]
                  .groupby("sku")["qty_ordered"].sum())

    stock = data["inventory"][data["inventory"]["date"] == d].merge(
        data["products"][["sku", "reorder_point"]], on="sku", how="left")
    below = stock[stock["on_hand"] < stock["reorder_point"]].copy()
    qty = below["sku"].map(window_qty).fillna(0).astype("int64")
    below["avg_daily_demand"] = qty / window_days
    has_demand = qty > 0
    below["cover_num"] = float("inf")
    # on_hand * window_days / qty: integer operands, so equal ratios give equal floats
    below.loc[has_demand, "cover_num"] = (below.loc[has_demand, "on_hand"] * window_days
                                       / qty[has_demand])
    below = below.sort_values(["cover_num", "sku"])
    below["days_of_cover"] = [f"{c:.1f}" if c != float("inf") else NO_DEMAND
                              for c in below["cover_num"]]
    below["avg_daily_demand"] = below["avg_daily_demand"].round(2)

    # ---- overdue purchase orders ----
    pos = data["pos"]
    not_received_by_d = pos["received_date"].isna() | (pos["received_date"] > d)
    overdue = pos[(pos["promised_date"] < d) & not_received_by_d].copy()
    overdue["days_overdue"] = (d - overdue["promised_date"]).dt.days
    overdue = overdue.sort_values(["days_overdue", "po_id"], ascending=[False, True])
    short_received = int(((pos["received_date"] <= d)
                          & (pos["qty_received"] < pos["qty_ordered"])).sum())

    status_delivered = orders["status"] == "Delivered"
    return {
        "report_date": d,
        "received": received,
        "dispatched": dispatched,
        "backlog": backlog,
        "delayed": delayed,
        "below": below,
        "window_start": window_start,
        "window_days": window_days,
        "overdue": overdue,
        "short_received": short_received,
        "notes": notes,
        "data_quality": {
            "orders_rows_raw": int(len(data["orders"])),
            "orders_unique": int(len(orders)),
            "duplicate_rows_removed": int(n_dupes),
            "labour_orders_picked": labour_orders,
            "dispatch_count_difference": labour_orders - dispatched,
            "uncertain_open_orders": uncertain_ids,
            "backlog_blank_promised": no_promise_ids,
            "blank_dispatched_on_delivered": int(blank_disp_delivered.sum()),
            "blank_delivered_on_delivered": int(
                (orders["delivered_date"].isna() & status_delivered).sum()),
            "blank_promised": int(orders["promised_date"].isna().sum()),
        },
    }


def _iso(ts) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


def to_json(r: dict, top_n: int = TOP_N_JSON) -> dict:
    """Same structure as wem.report_json(d)."""
    below = r["below"]
    return {
        "report_date": _iso(r["report_date"]),
        "summary": {
            "orders_received": r["received"],
            "orders_dispatched": r["dispatched"],
            "backlog": int(len(r["backlog"])),
            "delayed_orders": int(len(r["delayed"])),
            "skus_below_reorder": int(len(below)),
            "overdue_pos": int(len(r["overdue"])),
            "pos_received_short": r["short_received"],
        },
        "delayed_orders": [
            {"order_id": row.order_id, "order_date": _iso(row.order_date),
             "promised_date": _iso(row.promised_date), "days_late": int(row.days_late)}
            for row in r["delayed"].itertuples()],
        "below_reorder": {
            "total": int(len(below)),
            "window_start": _iso(r["window_start"]),
            "window_days": int(r["window_days"]),
            "top": [
                {"sku": row.sku, "on_hand": int(row.on_hand),
                 "reorder_point": int(row.reorder_point),
                 "avg_daily_demand": float(row.avg_daily_demand),
                 "days_of_cover": None if row.cover_num == float("inf") else round(float(row.cover_num), 1)}
                for row in below.head(top_n).itertuples()],
        },
        "overdue_pos": [
            {"po_id": row.po_id, "supplier_id": row.supplier_id, "sku": row.sku,
             "qty_ordered": int(row.qty_ordered), "promised_date": _iso(row.promised_date),
             "days_overdue": int(row.days_overdue)}
            for row in r["overdue"].itertuples()],
        "data_quality": r["data_quality"],
        "notes": r["notes"],
    }


def print_report(r: dict) -> None:
    d, below, delayed, overdue = r["report_date"], r["below"], r["delayed"], r["overdue"]
    print(f"Northbank expected results for {d.date()}")
    print("=" * 44)
    print(f"Orders received:              {r['received']}")
    print(f"Orders dispatched:            {r['dispatched']}")
    print(f"Backlog (open at end of day): {len(r['backlog'])}")
    print(f"Delayed orders:               {len(delayed)}")
    print(f"SKUs below reorder point:     {len(below)}")
    print(f"Overdue purchase orders:      {len(overdue)}")
    print(f"POs received short to date:   {r['short_received']}  (not counted as overdue)")

    print(f"\nDelayed orders ({len(delayed)})")
    if delayed.empty:
        print("  none")
    else:
        print(delayed[["order_id", "order_date", "promised_date", "days_late"]]
              .to_string(index=False))

    print(f"\nSKUs below reorder point ({len(below)}); "
          f"demand window {r['window_start'].date()} to {d.date()} ({r['window_days']} days)")
    if below.empty:
        print("  none")
    else:
        print(below[["sku", "on_hand", "reorder_point", "avg_daily_demand", "days_of_cover"]]
              .to_string(index=False))

    print(f"\nOverdue purchase orders ({len(overdue)})")
    if overdue.empty:
        print("  none")
    else:
        print(overdue[["po_id", "supplier_id", "sku", "qty_ordered", "promised_date",
                       "days_overdue"]].to_string(index=False))

    print("\nData-quality notes")
    for note in r["notes"]:
        print(f"  - {note}")


def main() -> None:
    d, as_json = parse_args(sys.argv)
    result = compute(d)
    if as_json:
        print(json.dumps(to_json(result), indent=2))
    else:
        print_report(result)


if __name__ == "__main__":
    main()
