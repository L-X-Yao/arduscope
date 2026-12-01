"""Recurring findings across the fleet archive.

Aggregation only: the archive already stores each flight's per-analyzer
status snapshot, so this module counts how often an analyzer reported
warning or critical. A critical on a flight the operator marked `normal`
is a false-alarm lead for calibration. It is not a verdict about the
flight or the analyzer, and it never changes a report.
"""

from __future__ import annotations

from typing import Iterable

_STATUSES = ("good", "warning", "critical", "info")


def summarize(rows: Iterable[dict],
              serial: str | None = None) -> list[dict]:
    """Per-analyzer counts over archived flights, worst findings first.

    `rows` are the dicts from query_history()/query_all_flights().
    A malformed metrics blob or an unknown status is skipped, not
    counted as good: the board shows what the archive actually holds.
    """
    agg: dict[str, dict] = {}
    for row in rows:
        if serial is not None and row.get("serial") != serial:
            continue
        metrics = row.get("metrics")
        if not isinstance(metrics, dict):
            continue
        statuses = metrics.get("statuses")
        if not isinstance(statuses, dict):
            continue
        date = row.get("flight_date") or ""
        judged_normal = row.get("judgment") == "normal"
        for key, status in statuses.items():
            if not isinstance(key, str) or not key:
                continue
            if status not in _STATUSES:
                continue
            ent = agg.get(key)
            if ent is None:
                ent = agg[key] = {
                    "analyzer": key,
                    "critical": 0,
                    "warning": 0,
                    "flights": 0,
                    "normal_critical": 0,
                    "first_date": "",
                    "last_date": "",
                }
            ent["flights"] += 1
            if status == "critical":
                ent["critical"] += 1
                if judged_normal:
                    ent["normal_critical"] += 1
            elif status == "warning":
                ent["warning"] += 1
            if date:
                if not ent["first_date"] or date < ent["first_date"]:
                    ent["first_date"] = date
                if not ent["last_date"] or date > ent["last_date"]:
                    ent["last_date"] = date
    return sorted(
        agg.values(),
        key=lambda e: (-e["critical"], -e["warning"],
                       -e["normal_critical"], e["analyzer"]))
