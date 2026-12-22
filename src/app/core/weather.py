"""Weather statistics at a NOAA station: fixed metric definitions and period resolution.
Pure functions, no I/O. The model picks only a metric name and a period; code owns the
definitions, the dates and the arithmetic."""

from dataclasses import dataclass
from datetime import date

from app.core.assumptions import SCORE_END, SCORE_START

DATA_START = date(2016, 1, 1)  # daily records stored from this date (Stage 1 window)


@dataclass(frozen=True)
class Metric:
    name: str
    column: str
    op: str              # '>', '>=', '<='
    threshold: float
    label: str           # plain words for answers
    ours: bool           # True when the threshold is our choice, not a standard
    note: str = ""
    kind: str = "count"  # count: days meeting the condition; sum: total amount (snow, in cm)


METRICS: dict[str, Metric] = {m.name: m for m in (
    Metric("snowfall_days", "snow_mm", ">", 0, "days with snowfall (any snowfall above 0)", False),
    Metric("total_snowfall", "snow_mm", ">", 0, "total snowfall", False, kind="sum"),
    Metric("heavy_snow_days", "snow_mm", ">=", 100,
           "heavy snow days (10 cm / 4 in or more of snowfall)", True,
           "10 cm is our threshold, the one the hub score uses"),
    Metric("precipitation_days", "prcp_mm", ">", 0,
           "days with precipitation (any measured rain or melted snow)", False),
    Metric("heavy_rain_days", "prcp_mm", ">=", 25.4,
           "heavy rain days (25.4 mm / 1 in or more of precipitation)", True,
           "25.4 mm (1 in) is our threshold"),
    Metric("freezing_days", "tmin_c", "<=", 0, "freezing days (minimum temperature 0 °C / 32 °F or lower)", False),
    Metric("extreme_heat_days", "tmax_c", ">=", 35,
           "extreme heat days (maximum temperature 35 °C / 95 °F or higher)", True,
           "35 °C (95 °F) is our threshold"),
    Metric("high_wind_days", "wsf5_ms", ">=", 20.1,
           "high wind days (5-second gust 20.1 m/s / 45 mph or more)", True,
           "20.1 m/s (45 mph) is our threshold"),
)}

STATION_LIMITS = (
    "Weather statistics come from one NOAA station near the city; they describe that station, "
    "not every part of the metro area.",
    "Shares use only the days with a report: a day with no report is missing, not a day "
    "without the event.",
)


def _value_sql(m: Metric) -> str:
    assert m.column in ("snow_mm", "prcp_mm", "tmax_c", "tmin_c", "wsf5_ms")
    assert m.op in (">", ">=", "<=")
    if m.kind == "sum":
        return f"SUM({m.column})"
    return f"SUM(CASE WHEN {m.column} {m.op} {float(m.threshold)} THEN 1 ELSE 0 END)"


def by_year_sql(m: Metric) -> str:
    """One station, one row per calendar year: (k = year, with_value, hits)."""
    return (f"SELECT substr(date, 1, 4) AS k, COUNT({m.column}) AS with_value, "
            f"{_value_sql(m)} AS hits FROM daily_obs WHERE station_id = ? "
            f"AND date BETWEEN ? AND ? GROUP BY k ORDER BY k")


def by_station_sql(m: Metric, n: int) -> str:
    """n stations, one row each: (k = station id, with_value, hits)."""
    marks = ", ".join("?" * n)
    return (f"SELECT station_id AS k, COUNT({m.column}) AS with_value, {_value_sql(m)} AS hits "
            f"FROM daily_obs WHERE station_id IN ({marks}) AND date BETWEEN ? AND ? "
            f"GROUP BY k")


def amount(m: Metric, hits) -> float | None:
    """The value to show: days for a count metric, centimetres for total snowfall."""
    if hits is None:
        return None
    return hits / 10.0 if m.kind == "sum" else float(hits)


def unit(m: Metric) -> str:
    return "cm" if m.kind == "sum" else "days"


def metric_sql(m: Metric) -> str:
    """Counts for one station and date range. Column, operator and threshold come from the
    fixed METRICS table above, never from the model; station and dates are bound."""
    assert m.column in ("snow_mm", "prcp_mm", "tmax_c", "tmin_c", "wsf5_ms")
    assert m.op in (">", ">=", "<=")
    return (f"SELECT COUNT({m.column}) AS with_value, {_value_sql(m)} AS hits "
            f"FROM daily_obs WHERE station_id = ? AND date BETWEEN ? AND ?")


def resolve_period(period: str, today: date, last_obs: date | None, year: int | None = None,
                   start: date | None = None, end: date | None = None) -> dict:
    """Turn the model's period words into dates, clamped to the data we have.
    Returns {start, end, label, partial, note}."""
    if last_obs is None:
        raise ValueError("this place has no NOAA station records")
    if period == "last_year":
        y = today.year - 1
        s, e, label = date(y, 1, 1), date(y, 12, 31), f"calendar year {y} (last year)"
    elif period == "year_to_date":
        s, e, label = date(today.year, 1, 1), last_obs, f"{today.year} to date"
    elif period == "calendar_year":
        if year is None:
            raise ValueError("calendar_year needs a year")
        s, e, label = date(year, 1, 1), date(year, 12, 31), f"calendar year {year}"
    elif period == "date_range":
        if start is None or end is None or start > end:
            raise ValueError("date_range needs start_date <= end_date")
        s, e, label = start, end, f"{start.isoformat()} to {end.isoformat()}"
    elif period == "scoring_window":
        s, e, label = SCORE_START, SCORE_END, f"{SCORE_START.year}-{SCORE_END.year}"
    else:
        raise ValueError(f"unknown period '{period}'")
    if e < DATA_START or s > last_obs:
        raise ValueError(f"no records for {label}: records run {DATA_START.isoformat()} to "
                         f"{last_obs.isoformat()}")
    note = None
    partial = False
    if s < DATA_START:
        s, partial, note = DATA_START, True, f"records start {DATA_START.isoformat()}"
    if e > last_obs:
        e, partial = last_obs, True
        note = f"records run to {last_obs.isoformat()}, so this period is partial"
    return {"start": s, "end": e, "label": label, "partial": partial, "note": note}


def stat(with_value: int, hits: int | None, start: date, end: date) -> dict:
    """Count, days with a report, missing days and the share (of days with a report)."""
    days = (end - start).days + 1
    hits = hits or 0
    return {"count": hits, "with_value": with_value, "days": days,
            "missing": days - with_value,
            "share_pct": None if with_value == 0 else 100.0 * hits / with_value,
            "coverage": with_value / days if days else 0.0}
