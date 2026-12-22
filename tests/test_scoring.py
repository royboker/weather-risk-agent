import asyncio
import dataclasses
import json

import pytest

from app.core import scoring
from app.core.assumptions import (BY_HAZARD, GROUPS, HAZARDS, LIMITS, SCORE_END, SCORE_START,
                                  UNKNOWNS)
from app.services import scores

FEMA = ("ISTM", "HRCN", "IFLD", "CFLD", "TRND", "HAIL", "SWND")
# Dallas County FEMA NRI frequencies (rounded), no heavy snow at DFW
DALLAS = {"ISTM": 1.23, "HRCN": 0.01, "IFLD": 4.61, "CFLD": 0.0, "TRND": 0.93, "HAIL": 8.92,
          "SWND": 4.36}


def nri(**afreq):
    """County NRI rows: every FEMA hazard rated 0 unless given."""
    return {h: {"afreq": afreq.get(h, 0.0), "status": "rated"} for h in FEMA}


def snow(days=3653, heavy=0, ge50=None, ge150=None):
    return {"days_with_value": days,
            "heavy": {50: heavy if ge50 is None else ge50, 100: heavy,
                      150: heavy if ge150 is None else ge150}}


def comp(result, hazard, view="data"):
    return next(c for c in result[view]["components"] if c["hazard"] == hazard)


# ---------- config ----------

def test_estimate_weights_relative_to_a_heavy_snow_day():
    assert {h.hazard: h.weight for h in HAZARDS} == {
        "SNOW": 1.0, "HRCN": 4.0, "ISTM": 0.75, "TRND": 0.35, "IFLD": 0.3, "CFLD": 0.2,
        "SWND": 0.15, "HAIL": 0.1}


def test_old_hit_chance_model_is_gone():
    fields = {f.name for f in dataclasses.fields(HAZARDS[0])}
    assert not {"p_affected", "days_down"} & fields
    text = json.dumps([scoring.score(nri(**DALLAS), snow()), scoring.method()]).lower()
    for gone in ("p_affected", "days_down", "days_per_unit", "disruption days", "downtime"):
        assert gone not in text


def test_every_hazard_has_source_unit_and_record():
    for h in HAZARDS:
        assert h.source and h.unit and h.record and h.weight_note
    assert BY_HAZARD["CFLD"].record.startswith("modelled")


def test_record_lengths_match_femas_own_counts():
    # Dallas County, FEMA NRI Dec 2025: EVNTS / AFREQ (this ratio is the same in every county)
    assert round(129 / 4.607142857142857) == BY_HAZARD["IFLD"].record_years == 28
    assert round(338.9282608311676 / 8.92241579145822) == BY_HAZARD["HAIL"].record_years == 38
    assert BY_HAZARD["CFLD"].record_years is None  # modelled, not counted
    assert "28" in " ".join(LIMITS) and "26" not in " ".join(LIMITS)


def test_no_double_counting():
    counted = {h.hazard for h in HAZARDS}
    assert "WNTW" not in counted and "CWAV" not in counted  # NOAA snow replaces FEMA winter
    assert sorted(h for g in GROUPS.values() for h in g) == sorted(counted)


def test_window_is_complete_years():
    assert (SCORE_START.isoformat(), SCORE_END.isoformat()) == ("2016-01-01", "2025-12-31")
    assert scoring.WINDOW_DAYS == 3653


def test_limits_and_unknowns_are_stated():
    text = " ".join(LIMITS).lower()
    assert "per county" in text and "several hazards" in text and "number of years" in text
    u = " ".join(UNKNOWNS).lower()
    assert "important" in u and "protection costs" in u
    m = scoring.method()
    assert list(m)[:5] == ["window", "heavy_snow_threshold_mm", "groups", "data", "estimate"]
    assert m["estimate"]["is_estimate"] is True and m["data"]["is_estimate"] is False


# ---------- data view: plain sum ----------

def test_data_view_is_the_plain_sum():
    r = scoring.score(nri(**DALLAS), snow(heavy=0))
    assert r["data"]["events_per_year"] == pytest.approx(20.06)  # Dallas ~20.1
    assert r["complete"]


def test_data_view_ignores_weights():
    a = scoring.score(nri(**DALLAS), snow(heavy=38))
    b = scoring.score(nri(**DALLAS), snow(heavy=38), weights={"HAIL": 5.0, "HRCN": 0.0})
    assert a["data"] == b["data"]
    assert a["estimate"]["weighted_per_year"] != b["estimate"]["weighted_per_year"]


def test_snow_rate_uses_days_with_a_value():
    half = scoring.score(nri(), snow(days=1826, heavy=19))
    full = scoring.score(nri(), snow(days=3653, heavy=38))
    assert comp(half, "SNOW")["events_per_year"] == pytest.approx(
        comp(full, "SNOW")["events_per_year"], rel=1e-3)
    assert half["low_coverage"] == ["SNOW"] and full["low_coverage"] == []
    assert "50%" in comp(half, "SNOW")["note"]


# ---------- estimate view ----------

def test_estimate_is_weighted_and_labelled():
    r = scoring.score(nri(**DALLAS), snow(heavy=38))
    snow_rate = 38 / 3653 * 365.25
    expected = sum(DALLAS[h] * BY_HAZARD[h].weight for h in FEMA) + snow_rate
    assert r["estimate"]["weighted_per_year"] == pytest.approx(expected, abs=1e-3)
    assert comp(r, "HAIL", "estimate")["weighted_per_year"] == pytest.approx(0.892)
    assert r["estimate"]["is_estimate"] is True and "not measured" in r["estimate"]["basis"]
    for c in r["data"]["components"]:  # the data block carries no weights
        assert not {"weight", "weighted_per_year", "weight_note"} & set(c)


# ---------- empty is not zero (both views) ----------

def test_not_applicable_is_zero_and_labelled():
    county = nri()
    county["HRCN"] = {"afreq": None, "status": "not_applicable"}
    r = scoring.score(county, snow())
    assert comp(r, "HRCN")["events_per_year"] == 0.0
    assert comp(r, "HRCN")["status"] == "not_applicable" and r["complete"]


def test_missing_fema_frequency_is_unknown_not_zero():
    county = nri(HAIL=5.0)
    county["TRND"] = {"afreq": None, "status": "insufficient_data"}
    r = scoring.score(county, snow())
    assert comp(r, "TRND")["events_per_year"] is None
    assert comp(r, "TRND", "estimate")["weighted_per_year"] is None
    assert not r["complete"] and r["unknown"] == ["TRND"]
    assert r["data"]["events_per_year"] == pytest.approx(5.0)  # the known part only


def test_no_snow_values_is_unknown():
    r = scoring.score(nri(), snow(days=0, heavy=0))
    assert comp(r, "SNOW")["events_per_year"] is None and not r["complete"]
    assert scoring.score(nri(), None)["unknown"] == ["SNOW"]  # fema_only place, no station


def test_missing_threshold_raises():
    with pytest.raises(ValueError):
        scoring.score(nri(), {"days_with_value": 3653, "heavy": {"100": 5}})


# ---------- ranking ----------

def test_views_can_disagree():
    s = {"hail_town": scoring.score(nri(HAIL=20), snow()),       # 20 events, estimate 2.0
         "hurricane_town": scoring.score(nri(HRCN=1.5), snow())}  # 1.5 events, estimate 6.0
    assert scoring.rank(s, "data")["ranked"] == ["hail_town", "hurricane_town"]
    assert scoring.rank(s, "estimate")["ranked"] == ["hurricane_town", "hail_town"]
    with pytest.raises(ValueError):
        scoring.rank(s, "severity")


def test_incomplete_never_ranked_below_complete():
    s = {"a": scoring.score(nri(HAIL=10), snow()),
         "b": scoring.score(nri(HAIL=1), snow()),
         "c": scoring.score(nri(HAIL=1), None)}  # partial sum would look smallest
    for view in ("data", "estimate"):
        r = scoring.rank(s, view)
        assert r["ranked"] == ["a", "b"] and r["incomplete"] == ["c"]
        assert r["positions"] == {"a": 1, "b": 2}


def test_equal_totals_share_a_rank():
    s = {"x": scoring.score(nri(HAIL=10), snow()),
         "inland1": scoring.score(nri(), snow()), "inland2": scoring.score(nri(), snow())}
    assert scoring.rank(s)["positions"] == {"x": 1, "inland1": 2, "inland2": 2}
    assert scoring.place(0.0, [1.0, 0.0]) == 2  # the single-location path agrees


def test_sensitivity():
    inputs = {"snowy": (nri(), snow(heavy=40, ge50=120, ge150=5)),  # est ~4.0
              "hail": (nri(HAIL=35), snow()),                        # est 3.5, data 35
              "flood": (nri(IFLD=10), snow())}                       # est 3.0, data 10
    s = scoring.sensitivity(inputs)
    # data view: no weights to vary, only the snow threshold
    assert "weight_runs" not in s["data"] and set(s["data"]["threshold_runs"]) == {
        "snow >= 5 cm", "snow >= 15 cm"}
    assert s["data"]["per_hub"]["hail"]["rank"] == 1
    assert "best" not in s["data"]["per_hub"]["hail"]
    # estimate view: every weight halved and doubled
    e = s["estimate"]
    assert e["all_doubled_same_ranking"] is True
    assert len(e["weight_runs"]) == 2 * len(HAZARDS)
    assert e["per_hub"]["snowy"]["rank"] == 1
    assert e["per_hub"]["snowy"]["worst"] == 3   # SNOW x0.5 -> 2.0, last
    assert e["per_hub"]["flood"]["best"] == 1    # IFLD x2 -> 6.0, first
    assert e["per_hub"]["snowy"]["snow_threshold_ranks"]["snow >= 5 cm"] == 1


def test_group_hazards():
    assert scoring.group_hazards(None) is None and scoring.group_hazards("all") is None
    assert scoring.group_hazards("winter") == ("SNOW", "ISTM")
    assert scoring.group_hazards("hurricane,flood") == ("HRCN", "IFLD", "CFLD")
    assert scoring.group_hazards(["flood", "hurricane"]) == ("HRCN", "IFLD", "CFLD")
    with pytest.raises(ValueError):
        scoring.group_hazards("earthquake")
    r = scoring.score(nri(HAIL=5), snow(heavy=10), hazards=scoring.group_hazards("winter"))
    assert [c["hazard"] for c in r["data"]["components"]] == ["SNOW", "ISTM"]


def test_drivers_per_view():
    r = scoring.score(nri(HAIL=9, HRCN=1), snow())
    assert scoring.drivers(r, "data")[0]["hazard"] == "HAIL"      # 9 events vs 1
    assert scoring.drivers(r, "estimate")[0]["hazard"] == "HRCN"  # 4.0 vs 0.9


# ---------- D1 reads ----------

class FakeD1:
    def __init__(self, nri_rows, snow_rows):
        self.nri_rows, self.snow_rows, self.calls = nri_rows, snow_rows, []

    async def all(self, sql, *params):
        self.calls.append((sql, params))
        return self.snow_rows if "daily_obs" in sql else self.nri_rows


def test_snow_query_is_limited_to_the_window():
    sql = scores.snow_sql(2)
    assert "date BETWEEN ? AND ?" in sql and "snow_mm >= 100" in sql and "COUNT(snow_mm)" in sql
    db = FakeD1([{"stcofips": "27053", "hazard": "HAIL", "afreq": 6.4, "status": "rated"}],
                [{"station_id": "USW1", "days_with_value": 3653, "ge50": 90, "ge100": 38,
                  "ge150": 12}])
    locs = [{"id": "msp", "county_fips": "27053", "station_id": "USW1"},
            {"id": "nostation", "county_fips": "27053", "station_id": None},
            {"id": "norows", "county_fips": "27053", "station_id": "USW2"}]
    out = asyncio.run(scores.load_inputs(db, locs))
    snow_call = next(c for c in db.calls if "daily_obs" in c[0])
    assert snow_call[1][-2:] == ("2016-01-01", "2025-12-31")
    assert out["msp"][1] == {"days_with_value": 3653, "heavy": {50: 90, 100: 38, 150: 12}}
    assert out["nostation"][1] is None
    r = scoring.score(*out["norows"])
    assert comp(r, "SNOW")["status"] == "unknown" and not r["complete"]  # no rows in window
    assert comp(r, "TRND")["status"] == "unknown"  # county row missing from NRI: unknown too


# ---------- investment shortlist ----------

def test_shortlist_is_led_by_the_data():
    # live ranks (data, estimate) for a few hubs
    data = {"phl": 1, "kc": 2, "dal": 3, "ewr": 4, "chi": 5, "msp": 6, "abe": 7, "bos": 13}
    est = {"phl": 1, "msp": 2, "bos": 3, "ewr": 4, "abe": 5, "chi": 7, "kc": 11, "dal": 13}
    r = scoring.pick_shortlist(data, est, n=5, min_gap=3)
    assert r["shortlist"] == ["phl", "kc", "dal", "ewr", "chi"]   # estimate cannot remove kc, dal
    assert r["worth_a_look"] == ["msp", "bos"]                    # abe: only 2 places higher


def test_shortlist_keeps_ties_at_the_cut():
    r = scoring.pick_shortlist({"a": 1, "b": 2, "c": 2, "d": 4}, {"a": 1, "b": 2, "c": 3, "d": 4},
                               n=2)
    assert r["shortlist"] == ["a", "b", "c"] and r["worth_a_look"] == []
