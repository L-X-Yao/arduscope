"""Suggestion follow-up compares the previous advice with the new flight."""

from __future__ import annotations

import pytest

from arduscope.lib.followup import build_followup_result
from arduscope.lib.i18n import t

pytestmark = pytest.mark.fast

SERIAL = "001A002B-3030510C-31323334"


def _row(sha, name, statuses, suggestions=None, date="2026-01-01"):
    metrics = {"statuses": statuses}
    if suggestions is not None:
        metrics["suggestions"] = suggestions
    return {"log_sha1": sha, "log_name": name, "flight_date": date,
            "metrics": metrics}


def _suggestion(param="INS_HNTCH_FREQ", suggested=120, analyzer="notch_tuning",
                current=80):
    return {"analyzer": analyzer, "param": param, "current": current,
            "suggested": suggested}


def _build(prev, curr, params, serial=SERIAL):
    return build_followup_result([prev, curr], serial, "curr", params)


def test_applied_and_improved():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion()])
    curr = _row("curr", "b.BIN", {"notch_tuning": "good"})
    card = _build(prev, curr, {"INS_HNTCH_FREQ": 120.0})
    assert card.title == t("followup.title")
    assert card.status == "info"
    assert card.action_level == "ok"
    assert card.param_suggestions == []
    assert t("followup.verdict_improved") in card.details[0]
    assert "a.BIN" in card.summary
    assert card.details[-1] == t("followup.caveat")


def test_applied_but_unchanged():
    prev = _row("prev", "a.BIN", {"notch_tuning": "warning"},
                [_suggestion()])
    curr = _row("curr", "b.BIN", {"notch_tuning": "warning"})
    card = _build(prev, curr, {"INS_HNTCH_FREQ": 120.0})
    assert t("followup.verdict_unchanged") in card.details[0]


def test_applied_and_worse():
    prev = _row("prev", "a.BIN", {"notch_tuning": "good"},
                [_suggestion()])
    curr = _row("curr", "b.BIN", {"notch_tuning": "critical"})
    card = _build(prev, curr, {"INS_HNTCH_FREQ": 120.0})
    assert t("followup.verdict_worse") in card.details[0]


def test_not_applied():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion()])
    curr = _row("curr", "b.BIN", {"notch_tuning": "good"})
    card = _build(prev, curr, {"INS_HNTCH_FREQ": 81.0})
    assert t("followup.verdict_not_applied") in card.details[0]
    assert "81" in card.details[0]


def test_missing_parameter_cannot_be_judged():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion()])
    curr = _row("curr", "b.BIN", {"notch_tuning": "good"})
    card = _build(prev, curr, {})
    assert t("followup.verdict_cannot_judge") in card.details[0]


def test_missing_status_cannot_be_judged():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion()])
    curr = _row("curr", "b.BIN", {})
    card = _build(prev, curr, {"INS_HNTCH_FREQ": 120.0})
    assert t("followup.verdict_cannot_judge") in card.details[0]


def test_missing_status_with_an_unapplied_value_cannot_be_judged():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion()])
    curr = _row("curr", "b.BIN", {})
    card = _build(prev, curr, {"INS_HNTCH_FREQ": 81.0})
    assert t("followup.verdict_cannot_judge") in card.details[0]


def test_info_is_better_than_critical():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion()])
    curr = _row("curr", "b.BIN", {"notch_tuning": "info"})
    card = _build(prev, curr, {"INS_HNTCH_FREQ": 120.0})
    assert t("followup.verdict_improved") in card.details[0]


def test_a_string_value_compares_exactly():
    prev = _row("prev", "a.BIN", {"log_health": "warning"},
                [_suggestion(param="LOG_BITMASK", suggested="default",
                             analyzer="log_health")])
    curr = _row("curr", "b.BIN", {"log_health": "good"})
    card = _build(prev, curr, {"LOG_BITMASK": "default"})
    assert t("followup.verdict_improved") in card.details[0]


def test_a_numeric_string_compares_as_a_number():
    prev = _row("prev", "a.BIN", {"log_health": "warning"},
                [_suggestion(param="X", suggested="7", analyzer="log_health")])
    curr = _row("curr", "b.BIN", {"log_health": "good"})
    assert t("followup.verdict_improved") in _build(
        prev, curr, {"X": 7.0}).details[0]


def test_absolute_tolerance_near_zero():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion(suggested=0)])
    curr = _row("curr", "b.BIN", {"notch_tuning": "good"})
    assert t("followup.verdict_improved") in _build(
        prev, curr, {"INS_HNTCH_FREQ": 0.0009}).details[0]
    assert t("followup.verdict_improved") in _build(
        prev, curr, {"INS_HNTCH_FREQ": 0.001}).details[0]
    assert t("followup.verdict_not_applied") in _build(
        prev, curr, {"INS_HNTCH_FREQ": 0.0011}).details[0]


def test_relative_tolerance_boundary():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion(suggested=100)])
    curr = _row("curr", "b.BIN", {"notch_tuning": "good"})
    assert t("followup.verdict_improved") in _build(
        prev, curr, {"INS_HNTCH_FREQ": 101}).details[0]
    assert t("followup.verdict_not_applied") in _build(
        prev, curr, {"INS_HNTCH_FREQ": 101.1}).details[0]


def test_numeric_tolerance_is_one_percent():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion()])
    curr = _row("curr", "b.BIN", {"notch_tuning": "good"})
    assert t("followup.verdict_improved") in _build(
        prev, curr, {"INS_HNTCH_FREQ": 120.5}).details[0]
    assert t("followup.verdict_not_applied") in _build(
        prev, curr, {"INS_HNTCH_FREQ": 122.0}).details[0]


def test_no_previous_flight_means_no_card():
    curr = _row("curr", "b.BIN", {"notch_tuning": "good"})
    assert build_followup_result([curr], SERIAL, "curr", {}) is None


def test_previous_without_suggestions_means_no_card():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"})
    curr = _row("curr", "b.BIN", {"notch_tuning": "good"})
    assert _build(prev, curr, {"INS_HNTCH_FREQ": 120}) is None


def test_unknown_serial_means_no_card():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion()])
    curr = _row("curr", "b.BIN", {"notch_tuning": "good"})
    assert _build(prev, curr, {"INS_HNTCH_FREQ": 120},
                  serial="unknown") is None


def test_current_not_in_rows_means_no_card():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion()])
    curr = _row("other", "b.BIN", {"notch_tuning": "good"})
    assert build_followup_result([prev, curr], SERIAL, "curr", {}) is None


def test_a_reanalysis_uses_the_row_before_the_current_one():
    prev = _row("prev", "a.BIN", {"notch_tuning": "critical"},
                [_suggestion()])
    curr = _row("curr", "b.BIN", {"notch_tuning": "good"})
    newer = _row("newer", "c.BIN", {"notch_tuning": "critical"},
                 [_suggestion(suggested=90)])
    card = build_followup_result(
        [prev, curr, newer], SERIAL, "curr", {"INS_HNTCH_FREQ": 120})
    assert card is not None
    assert t("followup.verdict_improved") in card.details[0]
    assert "c.BIN" not in card.summary
