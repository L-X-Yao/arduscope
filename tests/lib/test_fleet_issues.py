"""Aggregation of the archived per-analyzer statuses."""

from __future__ import annotations

import json
import sys

import pytest

import fleet_report
from arduscope.lib import fleet_history, fleet_issues
from arduscope.lib.i18n import t

pytestmark = pytest.mark.fast


def _row(statuses, serial="s", date="2026-01-01", judgment="", metrics=None):
    if metrics is None:
        metrics = {"statuses": statuses}
    return {"serial": serial, "flight_date": date, "judgment": judgment,
            "metrics": metrics}


def test_counts_critical_and_warning_per_analyzer():
    rows = [
        _row({"vibration": "critical", "battery": "warning"}),
        _row({"vibration": "warning", "battery": "good"}),
        _row({"vibration": "good"}),
    ]
    out = {e["analyzer"]: e for e in fleet_issues.summarize(rows)}
    assert out["vibration"]["critical"] == 1
    assert out["vibration"]["warning"] == 1
    assert out["vibration"]["flights"] == 3
    assert out["battery"]["critical"] == 0
    assert out["battery"]["warning"] == 1
    assert out["battery"]["flights"] == 2


def test_normal_critical_needs_a_normal_judgment_and_critical_status():
    rows = [
        _row({"vibration": "critical"}, judgment="normal"),
        _row({"vibration": "critical"}, judgment="issue"),
        _row({"vibration": "critical"}),
        _row({"vibration": "warning"}, judgment="normal"),
    ]
    out = fleet_issues.summarize(rows)[0]
    assert out["critical"] == 3
    assert out["normal_critical"] == 1


def test_good_and_info_count_as_flights_but_not_findings():
    rows = [_row({"ekf": "good"}), _row({"ekf": "info"})]
    out = fleet_issues.summarize(rows)[0]
    assert out["flights"] == 2
    assert out["critical"] == 0
    assert out["warning"] == 0


def test_dates_span_only_rows_with_a_date():
    rows = [
        _row({"motor": "warning"}, date="2026-01-05"),
        _row({"motor": "warning"}, date=""),
        _row({"motor": "warning"}, date="2026-02-01"),
    ]
    out = fleet_issues.summarize(rows)[0]
    assert out["first_date"] == "2026-01-05"
    assert out["last_date"] == "2026-02-01"


def test_malformed_metrics_and_unknown_statuses_are_skipped():
    rows = [
        {"serial": "s", "flight_date": "", "judgment": "",
         "metrics": "not-a-dict"},
        {"serial": "s", "flight_date": "", "judgment": "",
         "metrics": {"statuses": ["critical"]}},
        _row({"vibration": "failed"}),
        _row({"vibration": "critical"}),
    ]
    out = fleet_issues.summarize(rows)
    assert len(out) == 1
    assert out[0]["critical"] == 1


def test_a_serial_filters_before_aggregation():
    rows = [
        _row({"vibration": "critical"}, serial="a", date="2026-01-02"),
        _row({"vibration": "warning"}, serial="b", date="2026-01-03"),
    ]
    out = fleet_issues.summarize(rows, serial="a")
    assert len(out) == 1
    assert out[0]["critical"] == 1
    assert out[0]["warning"] == 0
    assert out[0]["last_date"] == "2026-01-02"


def test_normal_critical_breaks_a_tie_after_warning():
    # Same critical/warning counts. b is the normal-marked flight, so the
    # normal_critical key must put b first; the name tie-break alone would
    # return a, b.
    rows = [
        _row({"a": "critical"}, judgment="issue"),
        _row({"b": "critical"}, judgment="normal"),
    ]
    order = [e["analyzer"] for e in fleet_issues.summarize(rows)]
    assert order == ["b", "a"]


def test_name_breaks_a_full_tie():
    rows = [_row({"b": "critical"}), _row({"a": "critical"})]
    order = [e["analyzer"] for e in fleet_issues.summarize(rows)]
    assert order == ["a", "b"]


def test_order_is_critical_then_warning_then_name():
    rows = [
        _row({"b": "warning", "a": "critical", "c": "critical",
              "d": "warning"}),
        _row({"c": "warning", "d": "warning"}),
    ]
    order = [e["analyzer"] for e in fleet_issues.summarize(rows)]
    assert order == ["c", "a", "d", "b"]


def _cli_db(tmp_path):
    db = str(tmp_path / "fleet.db")
    conn = fleet_history._connect(db)
    with conn:
        conn.execute(
            "INSERT INTO airframes(serial) VALUES('s1')")
        conn.execute(
            "INSERT INTO airframes(serial) VALUES('s2')")
        conn.execute(
            "INSERT INTO flights(serial, log_sha1, log_name, flight_date,"
            " metrics_json) VALUES('s1', 'sha1', 'a.BIN', '2026-01-01', ?)",
            (json.dumps({"statuses": {"vibration": "critical"}}),))
        conn.execute(
            "INSERT INTO flights(serial, log_sha1, log_name, flight_date,"
            " metrics_json) VALUES('s2', 'sha2', 'b.BIN', '2026-01-02', ?)",
            (json.dumps({"statuses": {"battery": "warning"}}),))
    conn.close()
    return db


def test_cli_issues_prints_the_board(tmp_path, monkeypatch, capsys):
    db = _cli_db(tmp_path)
    monkeypatch.setattr(sys, "argv",
                        ["fleet_report.py", "--db", db, "--issues"])
    fleet_report.main()
    out = capsys.readouterr().out
    assert t("fleet.issues_title") in out
    assert "vibration" in out and "battery" in out
    assert t("fleet.issues_note") in out


def test_cli_issues_filters_to_one_airframe(tmp_path, monkeypatch, capsys):
    db = _cli_db(tmp_path)
    monkeypatch.setattr(sys, "argv",
                        ["fleet_report.py", "--db", db, "--issues", "s1"])
    fleet_report.main()
    out = capsys.readouterr().out
    assert "vibration" in out
    assert "battery" not in out


def test_a_bad_judgment_value_is_rejected(tmp_path):
    db = _cli_db(tmp_path)
    with pytest.raises(ValueError):
        fleet_history.set_judgment(db, "s1", 1, "good")


def test_an_oversized_flight_id_is_rejected(tmp_path):
    db = _cli_db(tmp_path)
    with pytest.raises(ValueError):
        fleet_history.set_judgment(db, "s1", 2 ** 63, "normal")
