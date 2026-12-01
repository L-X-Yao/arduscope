"""fleet.db carries a schema version and refuses a newer one."""

from __future__ import annotations

import re
import sqlite3

import pytest

from arduscope.lib import fleet_history


def _v0_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(fleet_history._SCHEMA)
    conn.execute("PRAGMA user_version=0")
    conn.execute(
        "INSERT INTO airframes(serial, board) VALUES('s', 'board')")
    conn.execute(
        "INSERT INTO flights(serial, log_sha1, health_score) "
        "VALUES('s', 'sha', 88)")
    conn.commit()
    conn.close()


@pytest.mark.fast
def test_a_version_zero_database_upgrades_in_place(tmp_path):
    db = tmp_path / "fleet.db"
    _v0_db(db)

    conn = fleet_history._connect(str(db))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        assert conn.execute("SELECT health_score FROM flights").fetchone()[0] == 88
        columns = {row[1] for row in
                   conn.execute("PRAGMA table_info(flights)")}
        assert {"judgment", "judged_at"} <= columns
    finally:
        conn.close()


_V1_SCHEMA = """
CREATE TABLE IF NOT EXISTS airframes (
    serial TEXT PRIMARY KEY, alias TEXT DEFAULT '', board TEXT DEFAULT '',
    first_seen TEXT DEFAULT '', last_seen TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS flights (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    serial TEXT NOT NULL REFERENCES airframes(serial),
    log_sha1 TEXT UNIQUE NOT NULL,
    log_name TEXT DEFAULT '', flight_date TEXT DEFAULT '',
    duration_s REAL DEFAULT 0, health_score INTEGER DEFAULT -1,
    fw_version TEXT DEFAULT '', fw_hash TEXT DEFAULT '',
    metrics_json TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_flights_serial
    ON flights(serial, flight_date);
"""


def _v1_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(_V1_SCHEMA)
    conn.execute("PRAGMA user_version=1")
    conn.execute(
        "INSERT INTO airframes(serial, board) VALUES('s', 'board')")
    conn.execute(
        "INSERT INTO flights(serial, log_sha1, health_score, metrics_json)"
        " VALUES('s', 'sha', 88, '{\"statuses\": {\"vibration\": \"critical\"}}')")
    conn.commit()
    conn.close()


@pytest.mark.fast
def test_a_v1_database_gains_judgment_columns_and_keeps_rows(tmp_path):
    db = tmp_path / "fleet.db"
    _v1_db(db)

    # A reader must not fail before a writer upgrades the file.
    rows = fleet_history.query_history(str(db), "s")
    assert rows[0]["judgment"] == ""

    conn = fleet_history._connect(str(db))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        row = conn.execute(
            "SELECT health_score, judgment, judged_at FROM flights").fetchone()
        assert row == (88, "", "")
    finally:
        conn.close()


@pytest.mark.fast
def test_a_v1_judgment_round_trips_after_upgrade(tmp_path):
    db = tmp_path / "fleet.db"
    _v1_db(db)
    flight_id = fleet_history.query_history(str(db), "s")[0]["id"]
    assert fleet_history.set_judgment(str(db), "s", flight_id, "normal")
    rows = fleet_history.query_history(str(db), "s")
    assert rows[0]["judgment"] == "normal"

    conn = sqlite3.connect(db)
    try:
        judged_at = conn.execute(
            "SELECT judged_at FROM flights").fetchone()[0]
    finally:
        conn.close()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", judged_at)

    assert fleet_history.set_judgment(str(db), "s", flight_id, "")
    conn = sqlite3.connect(db)
    try:
        assert conn.execute(
            "SELECT judgment, judged_at FROM flights").fetchone() == ("", "")
    finally:
        conn.close()


@pytest.mark.parametrize("open_db", [
    fleet_history._connect,
    fleet_history._read_conn,
])
@pytest.mark.fast
def test_a_newer_schema_is_refused(tmp_path, open_db):
    db = tmp_path / "fleet.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA user_version=3")
    conn.close()

    with pytest.raises(RuntimeError, match="newer than this ArduScope"):
        open_db(str(db))
