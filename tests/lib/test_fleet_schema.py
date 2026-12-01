"""fleet.db carries a schema version and refuses a newer one."""

from __future__ import annotations

import re
import sqlite3
import threading

import pytest

from arduscope.lib import fleet_history

# The schema as it existed before v2, so a v0/v1 fixture really lacks the
# judgment columns. Do not build it from fleet_history._SCHEMA.
_LEGACY_SCHEMA = """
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


def _legacy_db(path, version):
    conn = sqlite3.connect(path)
    conn.executescript(_LEGACY_SCHEMA)
    conn.execute(f"PRAGMA user_version={version}")
    conn.execute(
        "INSERT INTO airframes(serial, alias, board)"
        " VALUES('s', 'alias0', 'board')")
    conn.execute(
        "INSERT INTO flights(serial, log_sha1, log_name, health_score,"
        " metrics_json) VALUES('s', 'sha', 'a.BIN', 88, ?)",
        ('{"statuses": {"vibration": "critical"}}',))
    conn.commit()
    conn.close()


def _v0_db(path):
    _legacy_db(path, 0)


def _v1_db(path):
    _legacy_db(path, 1)


@pytest.mark.fast
def test_a_version_zero_database_upgrades_in_place(tmp_path):
    db = tmp_path / "fleet.db"
    _v0_db(db)

    conn = fleet_history._connect(str(db))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        assert conn.execute(
            "SELECT health_score, judgment, judged_at FROM flights"
        ).fetchone() == (88, "", "")
        columns = {row[1] for row in
                   conn.execute("PRAGMA table_info(flights)")}
        assert {"judgment", "judged_at"} <= columns
        assert conn.execute(
            "SELECT a.alias, f.log_name FROM flights f"
            " JOIN airframes a USING(serial)").fetchone() == ("alias0", "a.BIN")
    finally:
        conn.close()


@pytest.mark.fast
def test_a_v1_database_gains_judgment_columns_and_keeps_rows(tmp_path):
    db = tmp_path / "fleet.db"
    _v1_db(db)

    # A reader must not fail before a writer upgrades the file.
    rows = fleet_history.query_history(str(db), "s")
    assert rows[0]["judgment"] == ""
    all_rows = fleet_history.query_all_flights(str(db))
    assert all_rows[0]["judgment"] == ""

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


@pytest.mark.fast
def test_connect_retries_a_locked_open(tmp_path, monkeypatch):
    calls = []
    real = fleet_history._open_and_migrate

    def flaky(path):
        calls.append(1)
        if len(calls) < 3:
            raise sqlite3.OperationalError("database is locked")
        return real(path)

    monkeypatch.setattr(fleet_history, "_open_and_migrate", flaky)
    conn = fleet_history._connect(str(tmp_path / "fleet.db"))
    conn.close()
    assert len(calls) == 3


@pytest.mark.fast
def test_concurrent_first_writers_upgrade_once(tmp_path):
    """Eight web writers opening one legacy archive at the same time."""
    for trial in range(3):
        db = tmp_path / f"fleet-{trial}.db"
        _v1_db(db)
        barrier = threading.Barrier(8)
        errors = []

        def worker():
            try:
                barrier.wait(timeout=5)
                conn = fleet_history._connect(str(db))
                conn.close()
            except Exception as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        assert not any(thread.is_alive() for thread in threads)
        assert not errors, errors

        conn = sqlite3.connect(db)
        try:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
            columns = {row[1] for row in
                       conn.execute("PRAGMA table_info(flights)")}
            assert {"judgment", "judged_at"} <= columns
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
