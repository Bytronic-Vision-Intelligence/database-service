'''search_tolerances {exact: true}: a column that must be equal, such as the method a depth was
measured with. A reference measured another way is never offered, however close its numbers.'''

import pytest

from app.dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions

SEARCH_COLUMNS = ["depth", "perimeter", "radius", "depth_method"]
TOLERANCES = {"depth": {"absolute": 2}, "perimeter": {"percent": 2.5}, "radius": {"percent": 2.5},
              "depth_method": {"exact": True}}
PLATE = {"depth": 22.4, "perimeter": 700.0, "radius": 110.0, "depth_method": "sectors"}


@pytest.fixture
def db():
    '''two references of the same size, one measured each way'''
    actions = SqliteDatabaseActions(":memory:")
    actions.connection.execute(
        "CREATE TABLE test_table (id TEXT, depth REAL, perimeter REAL, radius REAL, depth_method TEXT, sku TEXT)")
    actions.connection.executemany(
        "INSERT INTO test_table VALUES (?, ?, ?, ?, ?, ?)",
        [("id-1", 22.5, 700.0, 110.0, "top_pixels", "old"),
         ("id-2", 22.9, 701.0, 110.0, "sectors", "new"),
         ("id-3", 22.4, 700.0, 110.0, None, "unknown")])
    actions.connection.commit()
    actions.set_database_map("test_table")
    return actions


@pytest.mark.parametrize("max_results", [None, 8])
def test_only_references_measured_the_same_way_are_found(db, max_results):
    found = db.search("test_table", PLATE, SEARCH_COLUMNS, TOLERANCES, max_results)

    assert [row["sku"] for row in found.values()] == ["new"]


def test_exact_columns_do_not_change_the_nearest_first_order(db):
    db.connection.execute("INSERT INTO test_table VALUES ('id-4', 22.4, 700.0, 110.0, 'sectors', 'nearest')")
    db.connection.commit()

    found = db.search("test_table", PLATE, SEARCH_COLUMNS, TOLERANCES, 8)

    assert [row["sku"] for row in found.values()] == ["nearest", "new"]


def test_a_search_on_exact_columns_alone_still_works(db):
    found = db.search("test_table", {"depth_method": "top_pixels"}, ["depth_method"], {"depth_method": {"exact": True}}, 8)

    assert [row["sku"] for row in found.values()] == ["old"]


@pytest.mark.parametrize("spec", [{"exact": False}, {"exact": "yes"}, {"exact": True, "absolute": 1}])
def test_exact_must_be_true_on_its_own(spec):
    with pytest.raises(ValueError, match="search_tolerances.depth_method"):
        SqliteDatabaseActions._tolerance("depth_method", 1.0, {"depth_method": spec})
