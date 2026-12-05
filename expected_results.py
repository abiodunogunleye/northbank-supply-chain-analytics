#!/usr/bin/env python3
"""Answer key for the Northbank daily operations report.

Usage:
    python expected_results.py 2026-10-25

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
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

DATA_DIR = Path(__file__).resolve().parent / "data"
FIRST_DATE = pd.Timestamp("2026-08-18")
LAST_DATE = pd.Timestamp("2026-11-15")
DEMAND_WINDOW_DAYS = 28


def parse_report_date(argv: list[str]) -> pd.Timestamp:
    if len(argv) != 2:
        print("Usage: python expected_results.py YYYY-MM-DD", file=sys.stderr)
        sys.exit(2)
    try:
        d = pd.to_datetime(argv[1], format="%Y-%m-%d")
    except (ValueError, TypeError):
        print(f"Invalid date '{argv[1]}': expected YYYY-MM-DD.", file=sys.stderr)
        sys.exit(2)
    if not FIRST_DATE <= d <= LAST_DATE:
        print(f"Date {d.date()} is outside the data range "
              f"{FIRST_DATE.date()} to {LAST_DATE.date()}.", file=sys.stderr)
        sys.exit(2)
    return d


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


def main() -> None:
    d = parse_report_date(sys.argv)
    data = load_data()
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
    if uncertain.any():
        notes.append(f"{int(uncertain.sum())} Delivered order(s) with a blank dispatched_date "
                     f"may have been open on {d.date()}; treated as dispatched: "
                     f"{', '.join(orders.loc[uncertain, 'order_id'])}.")

    # ---- delayed orders ----
    no_promise = backlog["promised_date"].isna()
    if no_promise.any():
        notes.append(f"{int(no_promise.sum())} backlog order(s) have a blank promised_date and "
                     f"are excluded from delayed: {', '.join(backlog.loc[no_promise, 'order_id'])}.")
    delayed = backlog[backlog["promised_date"] < d].copy()
    delayed["days_late"] = (d - delayed["promised_date"]).dt.days
    delayed = delayed.sort_values(["days_late", "order_id"], ascending=[False, True])

    # ---- SKUs below reorder point ----
    window_start = max(d - pd.Timedelta(days=DEMAND_WINDOW_DAYS - 1), FIRST_DATE)
    window_days = (d - window_start).days + 1
    in_window = orders[(orders["order_date"] >= window_start)
                       & (orders["order_date"] <= d)
                       & (orders["status"] != "Cancelled")]
    demand = (data["lines"][data["lines"]["order_id"].isin(in_window["order_id"])]
              .groupby("sku")["qty_ordered"].sum() / window_days)

    stock = data["inventory"][data["inventory"]["date"] == d].merge(
        data["products"][["sku", "reorder_point"]], on="sku", how="left")
    below = stock[stock["on_hand"] < stock["reorder_point"]].copy()
    below["avg_daily_demand"] = below["sku"].map(demand).fillna(0.0)
    has_demand = below["avg_daily_demand"] > 0
    below["_cover"] = float("inf")
    below.loc[has_demand, "_cover"] = (below.loc[has_demand, "on_hand"]
                                       / below.loc[has_demand, "avg_daily_demand"])
    below = below.sort_values(["_cover", "sku"])
    below["days_of_cover"] = [f"{c:.1f}" if c != float("inf") else "no recent demand"
                              for c in below["_cover"]]
    below["avg_daily_demand"] = below["avg_daily_demand"].round(2)

    # ---- overdue purchase orders ----
    pos = data["pos"]
    not_received_by_d = pos["received_date"].isna() | (pos["received_date"] > d)
    overdue = pos[(pos["promised_date"] < d) & not_received_by_d].copy()
    overdue["days_overdue"] = (d - overdue["promised_date"]).dt.days
    overdue = overdue.sort_values(["days_overdue", "po_id"], ascending=[False, True])
    short_received = int(((pos["received_date"] <= d)
                          & (pos["qty_received"] < pos["qty_ordered"])).sum())

    # ---- output ----
    print(f"Northbank expected results for {d.date()}")
    print("=" * 44)
    print(f"Orders received:              {received}")
    print(f"Orders dispatched:            {dispatched}")
    print(f"Backlog (open at end of day): {len(backlog)}")
    print(f"Delayed orders:               {len(delayed)}")
    print(f"SKUs below reorder point:     {len(below)}")
    print(f"Overdue purchase orders:      {len(overdue)}")
    print(f"POs received short to date:   {short_received}  (not counted as overdue)")

    print(f"\nDelayed orders ({len(delayed)})")
    if delayed.empty:
        print("  none")
    else:
        print(delayed[["order_id", "order_date", "promised_date", "days_late"]]
              .to_string(index=False))

    print(f"\nSKUs below reorder point ({len(below)}); "
          f"demand window {window_start.date()} to {d.date()} ({window_days} days)")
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
    for note in notes:
        print(f"  - {note}")


if __name__ == "__main__":
    main()
