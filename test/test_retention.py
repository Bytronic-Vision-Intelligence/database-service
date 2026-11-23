"""2026-11-23: rows older than retention_days are deleted, a batch at a time (Dunbia: 90 days)."""
from datetime import datetime

import pytest

from app.dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions
from app.dependencies.retention import Retention

NOW = datetime(2026, 11, 23, 12, 0, 0)


@pytest.fixture
def db():
    actions = SqliteDatabaseActions(":memory:")
    actions.connection.execute("CREATE TABLE results (id INTEGER PRIMARY KEY, sku TEXT, date_time TEXT)")
    return actions


def add(db, *stamps):
    db.connection.executemany("INSERT INTO results (sku, date_time) VALUES (?, ?)",
                              [(f"r{i}", s) for i, s in enumerate(stamps)])
    db.connection.commit()


def stamps(db):
    rows = db.connection.execute("SELECT date_time FROM results ORDER BY id").fetchall()
    return [r[0] for r in rows]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_rows_older_than_the_days_go_the_rest_stay(db):
    add(db, "2026-08-25 11:59:59.999999",      # 90 days + 1 ms ago
        "2026-08-25 12:00:00",                 # exactly the cutoff: kept
        "2026-11-23 11:00:00.123456", None)    # recent, and a row with no time
    retention = Retention(db, "results", 90, now=lambda: NOW)

    assert retention.tick() == 1
    assert stamps(db) == ["2026-08-25 12:00:00", "2026-11-23 11:00:00.123456", None]


def test_a_large_backlog_goes_a_batch_per_tick_then_waits_for_the_next_check(db):
    add(db, *["2026-01-01 00:00:00"] * 25, "2026-11-23 10:00:00")
    clock = Clock()
    retention = Retention(db, "results", 90, batch=10, check_hours=6, clock=clock, now=lambda: NOW)

    assert [retention.tick() for _ in range(4)] == [10, 10, 5, 0]   # the 4th: not due yet
    assert stamps(db) == ["2026-11-23 10:00:00"]

    add(db, "2026-01-02 00:00:00")
    clock.t += 6 * 3600 - 1
    assert retention.tick() == 0          # 1 s before the next check
    clock.t += 1
    assert retention.tick() == 1


def test_no_retention_days_means_no_retention(db):
    assert Retention.from_table_config(db, {"database_table": "results"}) is None
    assert Retention.from_table_config(db, {"database_table": "results", "retention_days": 0}) is None


def test_the_config_keys(db):
    retention = Retention.from_table_config(db, {"database_table": "results", "retention_days": 90,
                                                 "retention_column": "date_time",
                                                 "retention_check_hours": 2})
    assert (retention.table, retention.days, retention.column, retention.check_s) == \
           ("results", 90.0, "date_time", 7200.0)


def test_the_time_column_gets_an_index(db):
    Retention(db, "results", 90, now=lambda: NOW).tick()

    columns = [db.connection.execute(f"PRAGMA index_info({index[1]})").fetchone()[2]
               for index in db.connection.execute("PRAGMA index_list(results)").fetchall()]
    assert "date_time" in columns


def test_a_failed_delete_waits_for_the_next_check(db, capsys):
    clock = Clock()
    retention = Retention(db, "no_such_table", 90, clock=clock, now=lambda: NOW)

    assert retention.tick() == 0
    assert "retention on no_such_table failed" in capsys.readouterr().out
    assert retention.next_check == clock.t + 6 * 3600


def test_a_bad_column_name_is_refused(db):
    with pytest.raises(ValueError):
        db.delete_older_than("results", "date_time; DROP TABLE results", "2026-01-01", 10)
