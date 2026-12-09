'''reference_scans (opt-in, story CH-REF-01a): Add New Part stores the mean of several agreeing scans, not one.

Why (Churchill, 9 Dec 2026): 10 of 80 single-scan references had been captured with the plate past the edge of the
depth region, so their perimeters were 23-88 mm short, and single scans carry per-part height offsets of up to
1 mm. Three-scan means cut the median height error on trial A from 0.23 to 0.14 mm. Three scans of parts 9, WH EVB9
and WHVM EVB9 differed by 55 mm in perimeter (a low rim seen in some placements, missed in others), so a mixed set
is refused and the operator starts again; it is never averaged.

Each Add New Part press is one scan. A scan whose outline depth-analysis flagged as cut off at the region's edge
(outline_at_edge, its image_options.edge_check) or that carries no measurement does not count. When `count` scans
are in, they must agree within max_depth_mm in height and max_perimeter_pct of the mean perimeter; then one
reference is stored with the mean depth, perimeter and radius, and every other column (images, depth profile)
from the scan nearest the mean. Scans of another SKU, or older than timeout_s, start the count again.

Known debt (the user, 9 Dec 2026): collating measurements is not the database's job by its definition; this belongs
in a translation service between the measuring services and the database. It is kept in this one module, with no
ties into the search, so that it can be moved.
'''
from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

REFERENCE_SCANS_DEFAULTS = {"count": 3, "max_depth_mm": 0.5, "max_perimeter_pct": 1.0, "timeout_s": 600}
MEASURED = ("depth", "perimeter", "radius")
#: from the press that completes the set, not from the scan nearest the mean
NAMING = ("sku", "description")


def parse_reference_scans(setting) -> dict | None:
    '''service.database.reference_scans: absent/false = one scan per Add New Part (as always); true or a mapping over
    REFERENCE_SCANS_DEFAULTS; checked at start-up'''
    if setting is None or setting is False:
        return None
    if setting is True:
        setting = {}
    if not isinstance(setting, dict):
        raise ValueError(f"Error : reference_scans must be true or a mapping, not {setting!r}")
    unknown = set(setting) - set(REFERENCE_SCANS_DEFAULTS)
    if unknown:
        raise ValueError(f"Error : reference_scans has unknown keys {sorted(unknown)}")
    parsed = {**REFERENCE_SCANS_DEFAULTS, **setting}
    count = parsed["count"]
    if not isinstance(count, int) or isinstance(count, bool) or count < 2:
        raise ValueError("Error : reference_scans.count must be a whole number, 2 or more")
    for key in ("max_depth_mm", "max_perimeter_pct", "timeout_s"):
        if not _is_number(parsed[key]) or parsed[key] <= 0:
            raise ValueError(f"Error : reference_scans.{key} must be a number above 0")
    return parsed


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class ReferenceScans:
    '''the scans of the part being added, until there are enough to store'''

    def __init__(self, settings: dict):
        self.settings = settings
        self.scans: list[dict] = []
        self._last_at = None

    def cancel(self):
        '''forget the scans so far; nothing is stored'''
        self.scans = []
        self._last_at = None

    def add(self, scan: dict, now: float) -> dict:
        '''one Add New Part press
        Args:
            scan: the press's message with every measurement and image merged in
            now: a monotonic time, s
        Returns:
            {"status", "sku", "scan" (scans counted), "of", "text" for the operator, "store": the row to store
            when status is "ready", else None}'''
        count = self.settings["count"]
        sku = scan.get("sku")
        if self.scans and (self.scans[0].get("sku") != sku or now - self._last_at > self.settings["timeout_s"]):
            logger.info("Reference scans: %d scan(s) of %s discarded (%s)", len(self.scans), self.scans[0].get("sku"),
                        "another part" if self.scans[0].get("sku") != sku else "too old")
            self.cancel()

        def outcome(status, text, store=None):
            return {"status": status, "sku": sku, "scan": len(self.scans), "of": count, "text": text, "store": store}

        if not all(_is_number(scan.get(key)) for key in MEASURED):
            logger.warning("Reference scans: scan of %s refused, no depth measurement arrived", sku)
            return outcome("no_measurement", "No measurement arrived for this scan: press Confirm to scan again")
        if scan.get("outline_at_edge"):
            logger.info("Reference scans: scan of %s refused, outline at the %s edge", sku,
                        ", ".join(scan.get("edge_sides") or []))
            return outcome("scan_at_edge", "Plate is past the edge of the scan: centre it on the target and press "
                                           "Confirm again")
        self.scans.append(scan)
        self._last_at = now
        if len(self.scans) < count:
            return outcome("scan_accepted", f"Scan {len(self.scans)} of {count} taken: lift the plate, put it back "
                                            f"on the target and press Confirm again")

        scans, self.scans = self.scans, []
        depths = [s["depth"] for s in scans]
        perimeters = [s["perimeter"] for s in scans]
        depth_spread = max(depths) - min(depths)
        perimeter_spread_pct = 100.0 * (max(perimeters) - min(perimeters)) / (sum(perimeters) / count)
        # a small allowance for float rounding, so a spread exactly at the limit passes
        if (depth_spread > self.settings["max_depth_mm"] + 1e-9
                or perimeter_spread_pct > self.settings["max_perimeter_pct"] + 1e-9):
            logger.info("Reference scans: %s not stored, scans %.2f mm and %.1f %% apart (limits %.2f mm, %.1f %%)",
                        sku, depth_spread, perimeter_spread_pct, self.settings["max_depth_mm"],
                        self.settings["max_perimeter_pct"])
            return {**outcome("scans_disagree",
                              f"The {count} scans did not agree (height {depth_spread:.2f} mm, perimeter "
                              f"{perimeter_spread_pct:.1f} % apart): nothing stored; re-place the plate and scan "
                              f"the part {count} times again"), "scan": count}
        store = self._combine(scans)
        logger.info("Reference scans: %s ready from %d scans, depth %.2f, perimeter %.1f, radius %.1f", sku, count,
                    store["depth"], store["perimeter"], store["radius"])
        return {**outcome("ready", f"{sku} stored from {count} scans", store), "scan": count}

    def _combine(self, scans: list[dict]) -> dict:
        '''the mean measurements, the rest from the scan nearest the mean'''
        means = {key: sum(s[key] for s in scans) / len(scans) for key in MEASURED}
        perimeter_unit = means["perimeter"] * self.settings["max_perimeter_pct"] / 100.0

        def distance(s):
            return (abs(s["depth"] - means["depth"]) / self.settings["max_depth_mm"]
                    + abs(s["perimeter"] - means["perimeter"]) / perimeter_unit)

        nearest = min(scans, key=distance)
        return {**nearest, **{key: scans[-1][key] for key in NAMING if key in scans[-1]}, **means}


def backup_replaced_row(database, table: str, sku: str, replaced_at: str):
    '''copies a stored part's row into <table>_replaced, with the time, before it is replaced (CH-REF-01 criterion 5)
    Raises:
        ValueError for a table name that is not a plain identifier; ConnectionError if the copy fails'''
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
        raise ValueError("Invalid database table name")
    backup = f"{table}_replaced"
    database.execute_query(f"CREATE TABLE IF NOT EXISTS {backup} AS SELECT *, '' AS replaced_at FROM {table} WHERE 0", ())
    database.execute_query(f"INSERT INTO {backup} SELECT *, ? FROM {table} WHERE sku = ?", (replaced_at, sku))
