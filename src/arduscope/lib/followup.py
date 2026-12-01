"""Suggestion follow-up: what happened to the previous flight's advice.

The archive stores each flight's parameter suggestions. When the next
flight of the same airframe is analyzed, this module compares the value
the suggestion asked for with the value in the new log, and compares the
source analyzer's status between the two archived flights. The card it
builds is informational: it never changes an analyzer, a threshold, an
action level or a `.param` file.
"""

from __future__ import annotations

import math
from typing import Any

from arduscope.lib.i18n import t
from arduscope.lib.results import AnalysisResult

_STATUS_RANK = {"good": 0, "info": 1, "warning": 2, "critical": 3}


def _unknown_serial(serial: str) -> bool:
    # Imported here: fleet_history imports this module at load time.
    from arduscope.lib.fleet_history import UNKNOWN_SERIAL
    return serial == UNKNOWN_SERIAL


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, (int, float)):
        return f"{value:g}"
    return str(value)


def _applied(actual: Any, suggested: Any) -> bool | None:
    """Whether the new flight's value matches the suggestion.

    Numeric values allow for the precision a parameter can be written
    with; strings (the few non-numeric settings) compare exactly.
    """
    if actual is None or suggested is None:
        return None
    try:
        return math.isclose(float(actual), float(suggested),
                            rel_tol=1e-2, abs_tol=1e-3)
    except (TypeError, ValueError):
        return str(actual) == str(suggested)


def _verdict(applied: bool | None, before: Any, after: Any) -> str:
    if applied is None:
        return "cannot_judge"
    if before not in _STATUS_RANK or after not in _STATUS_RANK:
        return "cannot_judge"
    if not applied:
        return "not_applied"
    if _STATUS_RANK[after] < _STATUS_RANK[before]:
        return "improved"
    if _STATUS_RANK[after] > _STATUS_RANK[before]:
        return "worse"
    return "unchanged"


def _metrics(row: dict) -> dict:
    value = row.get("metrics")
    return value if isinstance(value, dict) else {}


def build_followup_result(rows: list[dict], serial: str,
                          current_sha1: str | None,
                          current_params: dict | None):
    """Info card for the previous flight's suggestions, or None.

    `rows` is oldest first, as returned by fleet_history.query_history.
    """
    if not rows or not current_sha1 or _unknown_serial(serial):
        return None
    index = next((i for i, row in enumerate(rows)
                  if row.get("log_sha1") == current_sha1), None)
    if index is None or index == 0:
        return None
    current = rows[index]
    previous = rows[index - 1]
    previous_metrics = _metrics(previous)
    current_metrics = _metrics(current)
    suggestions = previous_metrics.get("suggestions")
    if not isinstance(suggestions, list) or not suggestions:
        return None
    params = current_params if isinstance(current_params, dict) else {}
    before = previous_metrics.get("statuses")
    after = current_metrics.get("statuses")
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}

    lines = []
    for suggestion in suggestions:
        if not isinstance(suggestion, dict):
            continue
        param = suggestion.get("param")
        if not isinstance(param, str) or not param:
            continue
        analyzer = suggestion.get("analyzer") or ""
        suggested = suggestion.get("suggested")
        actual = params.get(param)
        applied = _applied(actual, suggested)
        verdict = _verdict(applied, before.get(analyzer),
                           after.get(analyzer))
        lines.append(t(
            "followup.line",
            analyzer=analyzer or "-",
            param=param,
            suggested=_fmt(suggested),
            actual=_fmt(actual),
            before=_fmt(before.get(analyzer)),
            after=_fmt(after.get(analyzer)),
            verdict=t(f"followup.verdict_{verdict}"),
        ))
    if not lines:
        return None
    return AnalysisResult(
        title=t("followup.title"),
        status="info",
        summary=t("followup.summary",
                  prev=previous.get("log_name") or "-",
                  date=previous.get("flight_date") or "-",
                  n=len(lines)),
        details=lines + [t("followup.caveat")],
    )
