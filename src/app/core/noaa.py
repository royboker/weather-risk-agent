"""NOAA GHCN-Daily parsing and coverage. Pure functions.

Empty is not zero: a day NOAA did not report stays None here and NULL in D1.
"""

from datetime import date, timedelta

from app.config import ELEMENTS, GATE_ELEMENTS, GATE_END, GATE_START, MIN_COVERAGE, STALE_AFTER_DAYS

NOAA_URL = ("https://www.ncei.noaa.gov/access/services/data/v1?dataset=daily-summaries"
            "&stations={station}&startDate={start}&endDate={end}"
            "&dataTypes=PRCP,SNOW,TMAX,TMIN,WSF5&units=metric&format=json")

# D1 column for each element, in insert order. Units with units=metric:
# PRCP and SNOW in mm, TMAX and TMIN in deg C, WSF5 in m/s.
COLUMNS = {"PRCP": "prcp_mm", "SNOW": "snow_mm", "TMAX": "tmax_c", "TMIN": "tmin_c", "WSF5": "wsf5_ms"}


def noaa_url(station: str, start: date, end: date) -> str:
    return NOAA_URL.format(station=station, start=start.isoformat(), end=end.isoformat())


def _num(v) -> float | None:
    """NOAA sends numbers as strings; '' or a missing key means not reported (None, never 0)."""
    if v is None:
        return None
    s = str(v).strip()
    if s == "":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_daily(raw: list[dict]) -> list[dict]:
    """NOAA JSON rows -> [{'date': 'YYYY-MM-DD', 'PRCP': float|None, ...}], sorted by date."""
    rows = []
    for r in raw:
        d = r.get("DATE")
        if not d:
            continue
        rows.append({"date": d[:10], **{e: _num(r.get(e)) for e in ELEMENTS}})
    rows.sort(key=lambda r: r["date"])
    return rows


def last_obs_date(rows: list[dict]) -> str | None:
    """Latest date with at least one reported value."""
    for r in reversed(rows):
        if any(r[e] is not None for e in ELEMENTS):
            return r["date"]
    return None


def coverage(rows: list[dict], start: date = GATE_START, end: date = GATE_END) -> dict[str, float]:
    """Share of calendar days in [start, end] with a reported value, per element.

    The denominator is the fixed window, not the days NOAA returned: a station that
    stopped reporting in 2023 gets low coverage instead of looking complete.
    """
    total = (end - start).days + 1
    lo, hi = start.isoformat(), end.isoformat()
    counts = dict.fromkeys(ELEMENTS, 0)
    for r in rows:
        if lo <= r["date"] <= hi:
            for e in ELEMENTS:
                if r[e] is not None:
                    counts[e] += 1
    return {e: round(counts[e] / total, 4) for e in ELEMENTS}


def is_stale(last_obs: str | None, today: date) -> bool:
    if last_obs is None:
        return True
    return date.fromisoformat(last_obs) < today - timedelta(days=STALE_AFTER_DAYS)


def gate(cov: dict[str, float], last_obs: str | None, today: date) -> dict:
    """Does this station have enough data? Returns passes + which elements fall short."""
    missing = [e for e in GATE_ELEMENTS if cov.get(e, 0.0) < MIN_COVERAGE]
    stale = is_stale(last_obs, today)
    flags = []
    if cov.get("WSF5", 0.0) < MIN_COVERAGE:
        flags.append("WSF5")  # gusts: reported, not required
    return {
        "passes": not missing and not stale,
        "missing": missing,
        "stale": stale,
        "flags": flags,
        # used to pick the best station when none passes: weakest required element first
        "rank_key": (min(cov.get(e, 0.0) for e in GATE_ELEMENTS),
                     sum(cov.get(e, 0.0) for e in GATE_ELEMENTS)),
    }


def to_db_rows(station: str, rows: list[dict]) -> list[tuple]:
    """Rows in D1 column order: station_id, date, prcp_mm, snow_mm, tmax_c, tmin_c, wsf5_ms."""
    return [(station, r["date"], *(r[e] for e in COLUMNS)) for r in rows]
