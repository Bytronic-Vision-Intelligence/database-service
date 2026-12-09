'''profile_match: drop search results whose radial depth profile differs from the live one.

Height, perimeter and radius cannot tell apart two parts of near-equal size with differently shaped
wells (Churchill trial of 2026-12-02: WH VPOB and APR AB6). depth-analysis-service publishes a
radial profile (its image_options.depth_profile) as JSON text; references store it in a TEXT column.
After the SQL search, a result is kept when its profile is within max_rms_mm of the live one, or when
either profile is missing or too short to compare (the search then behaves as before for it).'''

import json
import logging
from math import sqrt
from statistics import median

logger = logging.getLogger(__name__)

PROFILE_MATCH_DEFAULTS = {
    "column": "depth_profile",       # the stored column, and the key of the live profile in the search message
    "radius_column": "radius",       # bounds the rings compared: the rim straddles the outermost ones
    "max_rms_mm": 0.6,               # Churchill: a moved part repeats to 0.12-0.25 mm, pair 1 differs by 1.15 mm
    "edge_mm": 6.0,                  # rings within this of the smaller radius are left out
    "ring_mm": 2.0,                  # must equal depth-analysis-service's image_options.depth_profile.ring_mm
    "min_rings": 5,                  # fewer rings in common than this: not compared, the result is kept
    "remove_offset": True,           # compare shape only: a uniform height offset is the depth search's job
    "mode": "filter",                # "filter": drop over max_rms_mm; "select": keep the nearest by profile
    "max_rms_mm_select": 3.0,        # "select" only: a reference further than this is dropped as a gross mismatch
}
PROFILE_MODES = ("filter", "select")


def parse_profile_match(settings, table_columns: list) -> dict:
    '''service.database.profile_match: absent or false = off (as always), or a mapping over PROFILE_MATCH_DEFAULTS
    Raises:
        ValueError at start-up for an unknown key, a bad value or a column the table does not have'''
    if settings is None or settings is False:
        return None
    if settings is True:
        settings = {}
    if not isinstance(settings, dict):
        raise ValueError(f"Error : profile_match must be a mapping, not {settings!r}")
    unknown = set(settings) - set(PROFILE_MATCH_DEFAULTS)
    if unknown:
        raise ValueError(f"Error : profile_match has unknown keys {sorted(unknown)}")
    parsed = {**PROFILE_MATCH_DEFAULTS, **settings}
    known = {str(column).lower() for column in table_columns}
    for key in ("column", "radius_column"):
        if str(parsed[key]).lower() not in known:
            raise ValueError(f"Error : profile_match.{key} {parsed[key]!r} is not a column of the table")
    if parsed["mode"] not in PROFILE_MODES:
        raise ValueError(f"Error : profile_match.mode must be one of {PROFILE_MODES}, not {parsed['mode']!r}")
    for key in ("max_rms_mm", "ring_mm", "max_rms_mm_select"):
        if not _is_number(parsed[key]) or parsed[key] <= 0:
            raise ValueError(f"Error : profile_match.{key} must be a number above 0")
    if not _is_number(parsed["edge_mm"]) or parsed["edge_mm"] < 0:
        raise ValueError("Error : profile_match.edge_mm must be a number, 0 or more")
    if not isinstance(parsed["min_rings"], int) or isinstance(parsed["min_rings"], bool) or parsed["min_rings"] < 1:
        raise ValueError("Error : profile_match.min_rings must be a whole number, 1 or more")
    if not isinstance(parsed["remove_offset"], bool):
        raise ValueError("Error : profile_match.remove_offset must be true or false")
    return parsed


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def read_profile(value) -> list:
    '''a stored or published profile (JSON text, or already a list) as a list; None when absent or unreadable'''
    if value is None or value == "":
        return None
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, list) else None


def profile_distance(live: list, stored: list, live_radius: float, stored_radius: float, settings: dict):
    '''RMS height difference in mm over the rings both profiles have, out to edge_mm inside the smaller
    radius; None when fewer than min_rings can be compared'''
    limit_mm = min(live_radius, stored_radius) - settings["edge_mm"]
    rings = max(0, min(len(live), len(stored), int(limit_mm // settings["ring_mm"])))
    differences = [a - b for a, b in zip(live[:rings], stored[:rings]) if _is_number(a) and _is_number(b)]
    if len(differences) < settings["min_rings"]:
        return None
    if settings["remove_offset"]:
        offset = median(differences)
        differences = [d - offset for d in differences]
    return sqrt(sum(d * d for d in differences) / len(differences))


def filter_by_profile(results: dict, search_data: dict, settings: dict, max_results: int = None,
                      drop_columns: tuple = ()) -> dict:
    '''keeps the results whose profile is close to the live one, nearest first, at most max_results
    Args:
        results: the search's results, nearest first
        search_data: the search message, carrying the live profile under settings["column"] and the radius
        max_results: the most results to keep; None keeps every one that passes
        drop_columns: columns read only for this comparison, removed from the kept results
    Returns:
        the kept results in their original order, numbered from 0'''
    live = read_profile(search_data.get(settings["column"]))
    live_radius = search_data.get(settings["radius_column"])
    if live is None:
        logger.warning("Profile match: the search carried no %s, results not filtered", settings["column"])
    kept = {}
    for key, row in results.items():
        if max_results and len(kept) >= max_results:
            break
        distance = _distance_to(row, live, live_radius, settings)
        if distance is not None and distance > settings["max_rms_mm"]:
            logger.info("Profile match: %s left out, profile %.2f mm RMS from the live one (limit %.2f)",
                        row.get("sku", key), distance, settings["max_rms_mm"])
            continue
        # numbered 0, 1, 2 ... again, as the search numbers its results
        kept[len(kept)] = {name: value for name, value in row.items() if name not in drop_columns}
    return kept


def select_by_profile(results: dict, search_data: dict, settings: dict, max_results: int = None,
                      drop_columns: tuple = ()) -> dict:
    '''profile_match mode "select" (story CH-SRCH-03a): the max_results results nearest the live profile, each with
    its profile_rms (mm). Only a gross mismatch, over max_rms_mm_select, is removed. Results that cannot be compared
    (no stored profile, too few rings) carry no profile_rms and come after those that can, in the search's order.

    A profile that does not repeat between placements (Churchill 9 Dec 2026: WH EVB9, WHVM EVB9 and SBBS WP211 vary
    by 1-2 mm) can fail the filter's 0.6 mm on every press; here it still reaches colour, and lookalikes are still
    kept out because the nearest profiles fill the list.
    Args: as filter_by_profile
    Returns:
        the chosen results nearest profile first, numbered from 0'''
    live = read_profile(search_data.get(settings["column"]))
    live_radius = search_data.get(settings["radius_column"])
    if live is None:
        logger.warning("Profile match: the search carried no %s, results kept in search order", settings["column"])
    measured = []
    for order, (key, row) in enumerate(results.items()):
        distance = _distance_to(row, live, live_radius, settings)
        if distance is not None and distance > settings["max_rms_mm_select"]:
            logger.info("Profile match: %s left out, profile %.2f mm RMS from the live one (gross limit %.2f)",
                        row.get("sku", key), distance, settings["max_rms_mm_select"])
            continue
        measured.append((distance is None, distance or 0.0, order, row))
    measured.sort(key=lambda item: item[:3])
    kept = {}
    for not_compared, distance, _, row in measured[:max_results or None]:
        chosen = {name: value for name, value in row.items() if name not in drop_columns}
        if not not_compared:
            chosen["profile_rms"] = round(distance, 3)
        kept[len(kept)] = chosen
    return kept


def _distance_to(row: dict, live: list, live_radius, settings: dict):
    '''the row's profile distance to the live one; None when either cannot be compared'''
    stored = read_profile(row.get(settings["column"]))
    stored_radius = row.get(settings["radius_column"])
    if live is None or stored is None or not _is_number(live_radius) or not _is_number(stored_radius):
        return None
    return profile_distance(live, stored, live_radius, stored_radius, settings)
