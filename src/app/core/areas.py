"""States and regions: which states an area covers, and FEMA county statistics for it.
Pure functions, no I/O.

Areas are compared by their average county, never by totals: the eastern US has 806 counties
and Texas 254, so totals mostly measure how many counties an area has.
"""

import math
import statistics

from app.core.geo import STATES

# Census Bureau divisions (50 states + DC). Territories are out of scope.
DIVISIONS: dict[str, tuple[str, ...]] = {
    "new_england": ("CT", "ME", "MA", "NH", "RI", "VT"),
    "middle_atlantic": ("NJ", "NY", "PA"),
    "east_north_central": ("IL", "IN", "MI", "OH", "WI"),
    "west_north_central": ("IA", "KS", "MN", "MO", "NE", "ND", "SD"),
    "south_atlantic": ("DE", "DC", "FL", "GA", "MD", "NC", "SC", "VA", "WV"),
    "east_south_central": ("AL", "KY", "MS", "TN"),
    "west_south_central": ("AR", "LA", "OK", "TX"),
    "mountain": ("AZ", "CO", "ID", "MT", "NV", "NM", "UT", "WY"),
    "pacific": ("AK", "CA", "HI", "OR", "WA"),
}
REGIONS: dict[str, tuple[str, ...]] = {
    "northeast": DIVISIONS["new_england"] + DIVISIONS["middle_atlantic"],
    "midwest": DIVISIONS["east_north_central"] + DIVISIONS["west_north_central"],
    "south": DIVISIONS["south_atlantic"] + DIVISIONS["east_south_central"]
             + DIVISIONS["west_south_central"],
    "west": DIVISIONS["mountain"] + DIVISIONS["pacific"],
}
NAMED: dict[str, tuple[str, ...]] = {
    "eastern_us": REGIONS["northeast"] + DIVISIONS["south_atlantic"],
    "gulf_coast": ("TX", "LA", "MS", "AL", "FL"),
    "east_coast": ("ME", "NH", "MA", "RI", "CT", "NY", "NJ", "PA", "DE", "MD", "DC", "VA", "NC",
                   "SC", "GA", "FL"),
    "contiguous_us": tuple(s for s in STATES if s not in ("AK", "HI")),
}
AREAS: dict[str, tuple[str, ...]] = {**REGIONS, **DIVISIONS, **NAMED}
AREA_LABELS = {
    "northeast": "Northeast (Census region)", "midwest": "Midwest (Census region)",
    "south": "South (Census region)", "west": "West (Census region)",
    "new_england": "New England", "middle_atlantic": "Middle Atlantic",
    "east_north_central": "East North Central", "west_north_central": "West North Central",
    "south_atlantic": "South Atlantic", "east_south_central": "East South Central",
    "west_south_central": "West South Central", "mountain": "Mountain", "pacific": "Pacific",
    "eastern_us": "eastern US (Northeast + South Atlantic)",
    "gulf_coast": "Gulf Coast (coastal counties)",
    "east_coast": "East Coast (Atlantic coastal counties)",
    "contiguous_us": "contiguous US (48 states + DC)",
}

# Coasts are compared by their coastal counties only, so inland Texas doesn't make the Gulf
# look safer. Coastal = FEMA records coastal (tidal) flooding at least once a year. Most shore
# and tidal-estuary counties are at 1.6 or more and inland ones near 0.01, but a few tidal-river
# counties sit near the cut (Brevard FL 1.05 in, Lake FL 0.98 and sound-side NC 0.8 out): the
# cut is our judgement.
COASTAL_AREAS = ("gulf_coast", "east_coast")
COASTAL_MIN_CFLD = 1.0
# Florida's Atlantic-side coastal counties; its other coastal counties face the Gulf (Monroe,
# the Keys, is counted with the Gulf).
FL_ATLANTIC = {"12089", "12031", "12109", "12035", "12127", "12009", "12061", "12111", "12085",
               "12099", "12011", "12086"}
COASTAL_NOTE = ("{label}: only coastal counties are compared ({n}): those where FEMA records "
                "coastal flooding at least once a year; Florida's counties are split between "
                "its Gulf and Atlantic coasts.")


def on_coast(key: str, fips: str, coastal: set[str]) -> bool:
    """Whether a county belongs to a coastal area (key in COASTAL_AREAS)."""
    if fips not in coastal:
        return False
    if fips.startswith("12"):
        return (fips in FL_ATLANTIC) == (key == "east_coast")
    return True


# Area tool hazard names -> NRI codes. Snow is only measured per city (NOAA station).
AREA_HAZARDS = {"tornado": "TRND", "hurricane": "HRCN", "inland_flood": "IFLD",
                "coastal_flood": "CFLD", "hail": "HAIL", "strong_wind": "SWND",
                "ice_storm": "ISTM", "heavy_snow": None}
SNOW_NOT_AVAILABLE = ("Not available for states or regions: snow is measured only per city, at "
                      "a NOAA station near it. Ask about specific cities instead.")
CHANCE_NOTE = ("Chance of at least one event in a year in a county with this yearly frequency, "
               "1 - e^(-frequency), assuming events are independent.")
AREA_LIMITS = (
    "Areas are compared by their average county: every county counts the same, whatever its "
    "size, and the highest counties are shown because the average hides differences.",
    "FEMA's county figures are not plain counts inside the county: hail, strong wind and "
    "tornado reports are spread over 80 km, counted in 49 km grid cells and scaled down to the "
    "national total, and each hazard is measured over a different number of years.",
)


def area_states(region: str | None = None, states: list[str] | tuple[str, ...] = ()) -> tuple[str, str, tuple[str, ...]]:
    """(key, label, states) for a named region or an explicit list of state codes."""
    if region:
        if region not in AREAS:
            raise ValueError(f"unknown region '{region}'")
        return region, AREA_LABELS[region], AREAS[region]
    codes = tuple(dict.fromkeys(s.upper() for s in states))
    bad = [s for s in codes if s not in STATES]
    if bad or not codes:
        raise ValueError(f"unknown state codes {bad}" if bad else "no states given")
    label = (STATES[codes[0]][0] if len(codes) == 1
             else ", ".join(codes[:6]) + (f" and {len(codes) - 6} more" if len(codes) > 6 else ""))
    return "+".join(codes), label, codes


def chance(frequency: float | None) -> float | None:
    """P(at least one event in a year) for a yearly frequency, as a percentage."""
    if frequency is None:
        return None
    return 100.0 * (1.0 - math.exp(-frequency))


def county_value(row: dict) -> float | None:
    """FEMA 'not applicable' means it cannot occur there: 0. Any other missing value: None."""
    if row.get("afreq") is not None:
        return float(row["afreq"])
    return 0.0 if row.get("status") == "not_applicable" else None


def area_stats(rows: list[dict], top_n: int = 5) -> dict:
    """Average-county statistics for one hazard over an area's county rows
    ({stcofips, county, state_abbr, afreq, status})."""
    vals = [(r, county_value(r)) for r in rows]
    known = [(r, v) for r, v in vals if v is not None]
    numbers = [v for _, v in known]
    by_state: dict[str, list[float]] = {}
    for r, v in known:
        by_state.setdefault(r["state_abbr"], []).append(v)
    top = sorted(known, key=lambda rv: (-rv[1], rv[0]["stcofips"]))[:top_n]
    return {
        "counties": len(rows),
        "with_data": len(known),
        "not_applicable": sum(1 for r, v in vals if v == 0.0 and r.get("afreq") is None),
        "missing": len(rows) - len(known),
        "mean": statistics.fmean(numbers) if numbers else None,
        "median": statistics.median(numbers) if numbers else None,
        "state_means": {s: statistics.fmean(v) for s, v in sorted(by_state.items())},
        "top_counties": [{"stcofips": r["stcofips"], "county": r["county"],
                          "state": r["state_abbr"], "value": v} for r, v in top],
    }
