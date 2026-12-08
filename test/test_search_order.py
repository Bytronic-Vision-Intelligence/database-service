"""search_order: rank the nearest-first results by some searched columns only (opt-in)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))   # state modules import "dependencies."

from dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions  # noqa: E402
from dependencies.state_machine.database_state_machine import parse_search_order  # noqa: E402

SEARCHED = ["depth", "perimeter"]
TOLERANCES = {"depth": {"absolute": 2}, "perimeter": {"percent": 5}}


@pytest.fixture
def db():
    """'near_size' is close in perimeter but 1.5 mm off in depth; 'near_depth' is the reverse."""
    actions = SqliteDatabaseActions(":memory:")
    actions.connection.execute("CREATE TABLE sku_table (id TEXT, depth REAL, perimeter REAL, sku TEXT)")
    actions.connection.executemany("INSERT INTO sku_table VALUES (?, ?, ?, ?)", [
        ("a", 21.5, 800.0, "near_size"),
        ("b", 20.1, 836.0, "near_depth"),
        ("c", 20.9, 820.0, "between"),
    ])
    actions.set_database_map("sku_table")
    return actions


def _skus(db, order_columns=None, max_results=None):
    terms = {"depth": 20.0, "perimeter": 800.0}
    results = db.search("sku_table", terms, SEARCHED, TOLERANCES, max_results, None, order_columns)
    return [row["sku"] for row in results.values()]


def test_default_ranks_by_every_searched_column(db):
    # depth 1.5/2 + 0, 0.1/2 + 36/40, 0.9/2 + 20/40
    assert _skus(db) == ["near_size", "between", "near_depth"]


def test_search_order_ranks_by_the_named_columns_only(db):
    assert _skus(db, ["depth"]) == ["near_depth", "between", "near_size"]


def test_search_order_changes_which_results_the_limit_keeps(db):
    assert _skus(db, None, 1) == ["near_size"]
    assert _skus(db, ["depth"], 1) == ["near_depth"]


def test_search_order_does_not_change_which_results_match(db):
    assert sorted(_skus(db, ["depth"])) == sorted(_skus(db))


def test_parse_search_order_absent_keeps_the_old_ranking():
    assert parse_search_order(None, SEARCHED, TOLERANCES) is None


def test_parse_search_order_accepts_searched_columns():
    assert parse_search_order(["depth"], SEARCHED, TOLERANCES) == ["depth"]


@pytest.mark.parametrize("bad", [[], "depth", [1], ["radius"]])
def test_parse_search_order_refuses_bad_values(bad):
    with pytest.raises(ValueError):
        parse_search_order(bad, SEARCHED, TOLERANCES)


def test_parse_search_order_refuses_exact_columns():
    tolerances = {**TOLERANCES, "depth_method": {"exact": True}}
    with pytest.raises(ValueError):
        parse_search_order(["depth_method"], SEARCHED + ["depth_method"], tolerances)
