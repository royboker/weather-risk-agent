from datetime import date, timedelta

from app.core import noaa

TODAY = date(2026, 12, 22)


def _days(start: date, n: int, **values):
    """n consecutive days; each element gets values[e] (callable(i) or constant), else ''."""
    out = []
    for i in range(n):
        r = {"DATE": (start + timedelta(days=i)).isoformat(), "STATION": "X"}
        for e in noaa.ELEMENTS:
            v = values.get(e, "")
            r[e] = v(i) if callable(v) else v
        out.append(r)
    return out


def test_empty_is_not_zero():
    rows = noaa.parse_daily([{"DATE": "2025-01-01", "SNOW": "", "PRCP": "0.0", "TMAX": " 3.1"}])
    r = rows[0]
    assert r["SNOW"] is None          # '' -> not reported
    assert r["PRCP"] == 0.0           # '0.0' -> a real zero
    assert r["TMAX"] == 3.1
    assert r["TMIN"] is None and r["WSF5"] is None  # key absent -> not reported


def test_coverage_uses_fixed_window_not_returned_days():
    # station reported every element daily, but stopped at the end of 2022
    start = date(2016, 1, 1)
    n = (date(2022, 12, 31) - start).days + 1
    rows = noaa.parse_daily(_days(start, n, PRCP="1", SNOW="0", TMAX="5", TMIN="1", WSF5="9"))
    cov = noaa.coverage(rows)
    assert 0.69 < cov["PRCP"] < 0.71  # 7 of 10 gate years, not 100%


def test_midway_case_fails_on_snow_only():
    start = date(2016, 1, 1)
    n = (date(2026, 12, 6) - start).days + 1
    rows = noaa.parse_daily(_days(start, n, PRCP="0", TMAX="5", TMIN="1", WSF5="8",
                                  SNOW=lambda i: "0" if i % 20 == 0 else ""))
    g = noaa.gate(noaa.coverage(rows), noaa.last_obs_date(rows), TODAY)
    assert g["passes"] is False and g["missing"] == ["SNOW"] and g["stale"] is False


def test_gust_is_flagged_not_required():
    start = date(2016, 1, 1)
    n = (date(2026, 12, 6) - start).days + 1
    rows = noaa.parse_daily(_days(start, n, PRCP="0", SNOW="0", TMAX="5", TMIN="1"))
    g = noaa.gate(noaa.coverage(rows), noaa.last_obs_date(rows), TODAY)
    assert g["passes"] is True and g["flags"] == ["WSF5"]


def test_stale_station_fails():
    rows = noaa.parse_daily(_days(date(2016, 1, 1), 3653, PRCP="0", SNOW="0", TMAX="5", TMIN="1"))
    assert noaa.last_obs_date(rows) == "2025-12-31"
    g = noaa.gate(noaa.coverage(rows), noaa.last_obs_date(rows), TODAY)
    assert g["stale"] is True and g["passes"] is False


def test_last_obs_ignores_trailing_empty_days():
    rows = noaa.parse_daily([{"DATE": "2026-12-05", "PRCP": "0"}, {"DATE": "2026-12-06", "PRCP": ""}])
    assert noaa.last_obs_date(rows) == "2026-12-05"


def test_db_rows_keep_none():
    rows = noaa.parse_daily([{"DATE": "2025-02-01", "PRCP": "2.5", "SNOW": ""}])
    assert noaa.to_db_rows("S", rows) == [("S", "2025-02-01", 2.5, None, None, None, None)]
