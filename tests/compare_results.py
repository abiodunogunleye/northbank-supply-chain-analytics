#!/usr/bin/env python3
"""Compare a report produced by the automation with the answer key.

Usage:
    python tests/compare_results.py 2026-10-25 actual_2026-10-25.json

ACTUAL.json is the output of wem.report_json(d) (from psql, or the `results`
column of wem.run_log). The expected values come from expected_results.py.

Rules:
- counts, dates, IDs and lists must match exactly
- below_reorder: total and window must match; the top rows are compared in
  order, with avg_daily_demand within 0.006 and days_of_cover within 0.05
  (SQL rounds exact .x5 values half-up, Python rounds the float)
- notes are free text and are not compared; data_quality is compared instead

Prints PASS/FAIL per field and exits 1 if anything fails.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import expected_results as er  # noqa: E402

DEMAND_TOL = 0.006
COVER_TOL = 0.05


class Checker:
    def __init__(self) -> None:
        self.failures = 0

    def check(self, name: str, ok: bool, expected=None, actual=None) -> None:
        if ok:
            print(f"PASS  {name}")
        else:
            self.failures += 1
            print(f"FAIL  {name}\n      expected: {expected}\n      actual:   {actual}")

    def equal(self, name: str, expected, actual) -> None:
        self.check(name, expected == actual, expected, actual)


def close(a, b, tol: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= tol + 1e-9


def compare(expected: dict, actual: dict) -> int:
    c = Checker()
    c.equal("report_date", expected["report_date"], actual.get("report_date"))

    for key, value in expected["summary"].items():
        c.equal(f"summary.{key}", value, actual.get("summary", {}).get(key))

    c.equal("delayed_orders", expected["delayed_orders"], actual.get("delayed_orders"))
    c.equal("overdue_pos", expected["overdue_pos"], actual.get("overdue_pos"))

    exp_b, act_b = expected["below_reorder"], actual.get("below_reorder", {})
    for key in ("total", "window_start", "window_days"):
        c.equal(f"below_reorder.{key}", exp_b[key], act_b.get(key))
    exp_top, act_top = exp_b["top"], act_b.get("top", [])
    c.equal("below_reorder.top (row count)", len(exp_top), len(act_top))
    for i, (e, a) in enumerate(zip(exp_top, act_top), start=1):
        ok = (e["sku"] == a.get("sku")
              and e["on_hand"] == a.get("on_hand")
              and e["reorder_point"] == a.get("reorder_point")
              and close(e["avg_daily_demand"], a.get("avg_daily_demand"), DEMAND_TOL)
              and close(e["days_of_cover"], a.get("days_of_cover"), COVER_TOL))
        c.check(f"below_reorder.top[{i}] {e['sku']}", ok, e, a)

    exp_dq, act_dq = expected["data_quality"], actual.get("data_quality", {})
    for key, value in exp_dq.items():
        got = act_dq.get(key)
        if isinstance(value, list) and isinstance(got, list):
            value, got = sorted(value), sorted(got)
        c.equal(f"data_quality.{key}", value, got)

    print(f"\n{'ALL PASSED' if c.failures == 0 else f'{c.failures} FAILED'} "
          f"for {expected['report_date']}")
    return c.failures


def main() -> None:
    if len(sys.argv) != 3:
        print("Usage: python tests/compare_results.py YYYY-MM-DD ACTUAL.json", file=sys.stderr)
        sys.exit(2)
    d, _ = er.parse_args([sys.argv[0], sys.argv[1]])
    actual = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8-sig").strip())
    expected = er.to_json(er.compute(d))
    sys.exit(1 if compare(expected, actual) else 0)


if __name__ == "__main__":
    main()
