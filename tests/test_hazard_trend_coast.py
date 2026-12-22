"""Review fixes after Stage 5: one-hazard ranking, heat and wildfire, yearly trends, hub weather
ranking, coastal counties, Washington DC, typo hints, disaster names, repeated assumptions."""

import asyncio
from datetime import date, timedelta

from app.agent import grounding
from app.agent import tools as T
from app.agent.facts import FactBook, display
from app.agent.loop import merge_assumptions
from app.agent.tools import Toolbox
from app.core import areas
from app.core.geo import pick_place
from test_agent import TODAY
from test_review_fixes import SqliteDB


def _db_with_station(snow_by_day: dict[str, float], years=range(2016, 2026), skip_year=None):
    """One station reporting every day of the given years, with snow (mm) on some days."""
    db = SqliteDB()
    db.con.execute("INSERT INTO stations (id, name, state, lat, lon, is_usw) VALUES "
                   "('S1', 'OTHERTOWN MUNI AP', 'IL', 41.9, -87.6, 1)")
    rows = []
    for y in years:
        if y == skip_year:
            continue
        d = date(y, 1, 1)
        while d.year == y:
            rows.append(("S1", d.isoformat(), 0.0, snow_by_day.get(d.isoformat(), 0.0)))
            d += timedelta(days=1)
    db.con.executemany("INSERT INTO daily_obs (station_id, date, prcp_mm, snow_mm) "
                       "VALUES (?, ?, ?, ?)", rows)
    db.con.commit()
    return db


LOC = {"id": "testville-il", "city": "Testville", "state": "IL", "county_fips": "17031",
       "county_name": "Cook", "station_id": "S1", "station_distance_km": 12.4,
       "last_obs_date": "2026-12-15", "is_hub": 1}


def _toolbox(db, loc=LOC):
    tb = Toolbox(db=db, today=TODAY, loader_factory=None)

    async def resolve(place):
        return dict(loc)
    tb._resolve = resolve
    return tb


# ---------- one hazard ----------

def test_one_hazard_ranks_by_that_hazard_alone_with_no_estimate(monkeypatch):
    seen = {}

    async def fake_rank(db, region, groups, sort, **kw):
        seen.update(kw, groups=groups)
        hubs = [{"id": f"h{i}", "city": f"City{i}", "state": "TX", "county_name": "X",
                 "data": {"rank": i + 1, "events_per_year": 2.0 - i / 10, "drivers": [],
                          "components": []},
                 "estimate": {"rank": i + 1, "weighted_per_year": 1.0, "sensitivity": {}}}
                for i in range(8)]
        return {"hubs": hubs, "incomplete": []}
    monkeypatch.setattr(T.scores, "rank_hubs", fake_rank)
    tb = Toolbox(db=None, today=TODAY, loader_factory=None)
    asyncio.run(tb.run("rank_hubs", {"hazard": "tornado", "limit": 5}))
    tb.finish_charts()
    assert seen["hazards"] == ("TRND",) and seen["groups"] is None
    assert seen["with_sensitivity"] is False
    assert [c.view for c in tb.facts.charts] == ["data"]
    assert "(tornado)" in tb.facts.charts[0].title
    labels = [f.label for f in tb.facts.facts.values()]
    assert "City0, TX: tornado events per year" in labels
    assert not any(f.view == "estimate" for f in tb.facts.facts.values())


# ---------- heat wave and wildfire ----------

def test_heat_wave_and_wildfire_are_shown_as_not_in_the_score():
    db = SqliteDB()
    db.con.execute("INSERT INTO nri_county (stcofips, county, state_abbr) VALUES "
                   "('17031', 'Cook', 'IL')")
    db.con.executemany("INSERT INTO nri_hazard (stcofips, hazard, afreq, status) VALUES "
                       "(?, ?, ?, 'rated')", [("17031", "HWAV", 19.105), ("17031", "WFIR", 0.00049)])
    tb = _toolbox(db)
    res, tr = asyncio.run(tb.run("unscored_hazards", {"place": {"city": "Testville"}}))
    assert tr.ok, tr.error
    hw, wf = res["facts"]
    assert hw["value"] == 19.11 and "not in the score" in hw["label"]
    assert wf["value"] == 0.049 and wf["unit"] == "%"
    assert T.UNSCORED_LIMIT in tb.notes.limits


def test_heat_wave_event_days_pass_the_unit_check_and_hail_does_not():
    assert grounding.unit_problems("Heat waves come on 19.11 event-days a year.") == []
    assert grounding.unit_problems("Hail at 8.92 event-days a year.")


def test_tiny_percentages_keep_three_decimals_and_others_one():
    assert display(0.0488, "%") == 0.049
    assert display(36.24, "%") == 36.2
    assert display(0.5, "%") == 0.5


# ---------- trends and hub weather ----------

def test_a_trend_shows_every_year_in_a_chart_and_leaves_gaps_out_of_averages():
    snow = {"2016-01-10": 120.0, "2021-02-01": 150.0, "2021-02-02": 110.0, "2024-12-20": 40.0}
    db = _db_with_station(snow, skip_year=2019)
    tb = _toolbox(db)
    res, tr = asyncio.run(tb.run("weather_by_year", {"place": {"city": "Testville"},
                                                     "metrics": ["heavy_snow_days"]}))
    assert tr.ok, tr.error
    chart = tb.facts.charts[0]
    assert chart.series and [b.label for b in chart.bars] == [str(y) for y in range(2016, 2026)]
    by_year = {b.label: b.value for b in chart.bars}
    assert by_year["2016"] == 1 and by_year["2017"] == 0 and by_year["2021"] == 2
    assert by_year["2019"] is None  # missing is not zero
    labels = {f.label: f.value for f in tb.facts.facts.values()}
    # 2016-2020 without 2019: (1+0+0+0)/4; 2021-2025: (2+0+0+0+0)/5
    assert labels["Testville, IL: heavy snow days (10 cm / 4 in or more of snowfall), "
                  "average 2016-2020"] == 0.25
    assert labels["Testville, IL: heavy snow days (10 cm / 4 in or more of snowfall), "
                  "average 2021-2025"] == 0.4
    assert any("2019" in g for g in tb.notes.coverage_gaps)
    assert T.TREND_LIMITS[0] in tb.notes.limits
    # the station is named for another town: said as an assumption
    assert any("OTHERTOWN MUNI AP" in a and "12 km" in a for a in tb.notes.assumptions)


def test_a_zero_series_is_still_drawn_when_another_zero_series_exists():
    db = _db_with_station({})
    tb = _toolbox(db)
    asyncio.run(tb.run("weather_by_year", {"place": {"city": "Testville"},
                                           "metrics": ["heavy_snow_days", "snowfall_days"]}))
    asyncio.run(tb.run("weather_by_year", {"place": {"city": "Testville"}, "start_year": 2018,
                                           "metrics": ["heavy_rain_days"]}))
    tb.finish_charts()  # the live path also drops repeated charts here
    assert len([c for c in tb.facts.charts if c.series]) == 3


def test_hubs_ranked_by_total_snowfall_in_cm():
    db = _db_with_station({"2024-01-05": 300.0, "2024-02-05": 163.0}, years=[2024])
    db.con.execute("INSERT INTO stations (id, name, state, lat, lon, is_usw) VALUES "
                   "('S2', 'B', 'CO', 39.7, -105.0, 1)")
    db.con.executemany("INSERT INTO daily_obs (station_id, date, snow_mm) VALUES ('S2', ?, ?)",
                       [((date(2024, 1, 1) + timedelta(days=i)).isoformat(),
                         20.0 if i < 50 else 0.0) for i in range(366)])
    for i, (city, st, sid) in enumerate((("Alpha", "IL", "S1"), ("Beta", "CO", "S2"))):
        db.con.execute("INSERT INTO locations (id, city, state, region, lat, lon, station_id, "
                       "status, is_hub, loaded_at) VALUES (?, ?, ?, 'Midwest', 0, 0, ?, 'ready', "
                       "1, '2026-01-01')", (f"{city.lower()}-{st.lower()}", city, st, sid))
    db.con.commit()
    tb = Toolbox(db=db, today=TODAY, loader_factory=None)
    res, tr = asyncio.run(tb.run("hubs_weather", {"metric": "total_snowfall", "year": 2024}))
    assert tr.ok, tr.error
    chart = tb.facts.charts[0]
    assert [(b.label, b.value, b.rank) for b in chart.bars] == [("Beta, CO", 100.0, 1),
                                                                 ("Alpha, IL", 46.3, 2)]
    assert chart.unit == "cm" and tb.notes.hub_ranks


def test_this_year_ends_where_most_hubs_records_end_not_yesterday():
    """Records loaded up to 10 Nov, asked on 22 Dec: the stations are complete to 10 Nov,
    so no hub is flagged; one loaded later doesn't move the end, and one that stopped
    earlier is still flagged."""
    db = SqliteDB()
    for sid, stop in (("S1", date(2026, 11, 10)), ("S2", date(2026, 11, 10)),
                      ("S3", date(2026, 6, 30)), ("S4", date(2026, 12, 20))):
        db.con.execute("INSERT INTO stations (id, name, state, lat, lon, is_usw) VALUES "
                       "(?, 'X', 'IL', 0, 0, 1)", (sid,))
        n = (stop - date(2026, 1, 1)).days + 1
        db.con.executemany("INSERT INTO daily_obs (station_id, date, snow_mm) VALUES (?, ?, ?)",
                           [(sid, (date(2026, 1, 1) + timedelta(days=i)).isoformat(),
                             120.0 if i % 30 == 0 else 0.0) for i in range(n)])
        db.con.execute("INSERT INTO locations (id, city, state, region, lat, lon, station_id, "
                       "status, is_hub, loaded_at, last_obs_date) VALUES (?, ?, 'IL', 'Midwest', "
                       "0, 0, ?, 'ready', 1, '2026-11-11', ?)",
                       (sid.lower(), f"City {sid}", sid, stop.isoformat()))
    db.con.commit()
    tb = Toolbox(db=db, today=TODAY, loader_factory=None)
    res, tr = asyncio.run(tb.run("hubs_weather", {"metric": "heavy_snow_days", "year": 2026}))
    assert tr.ok, tr.error
    assert {f.period for f in tb.facts.facts.values()} == {"2026-01-01..2026-11-10"}
    flagged = " ".join(tb.notes.coverage_gaps)
    assert "City S3" in flagged
    assert not any(f"City {x}" in flagged for x in ("S1", "S2", "S4"))
    assert any("counted to 2026-11-10 only" in g for g in tb.notes.coverage_gaps)


# ---------- places and areas ----------

def test_washington_means_washington_dc():
    results = [
        {"name": "Washington", "admin1": "Utah", "feature_code": "PPL", "population": 24299},
        {"name": "Washington D.C.", "admin1": "District of Columbia", "feature_code": "PPLC",
         "population": 689545},
    ]
    chosen, alts = pick_place(results, "Washington")
    assert chosen["state"] == "DC" and chosen["name"] == "Washington" and alts[0]["state"] == "UT"
    assert pick_place(results, "Washington DC")[0]["state"] == "DC"
    assert pick_place(results, "Washington", "UT")[0]["state"] == "UT"


def test_coasts_use_coastal_counties_and_split_florida():
    coastal = {"48201", "48113", "12086", "12103", "12087"}  # Harris, Dallas, Miami, Pinellas, Monroe
    coastal.discard("48113")  # Dallas County is inland: no coastal flooding
    assert areas.on_coast("gulf_coast", "48201", coastal)
    assert not areas.on_coast("gulf_coast", "48113", coastal)
    assert areas.on_coast("gulf_coast", "12103", coastal)
    assert not areas.on_coast("gulf_coast", "12086", coastal)
    assert areas.on_coast("east_coast", "12086", coastal)
    assert areas.on_coast("gulf_coast", "12087", coastal)  # the Keys count with the Gulf


def test_a_typo_gets_a_suggestion_from_loaded_places():
    from app.services.loader import Loader
    db = SqliteDB()
    db.con.execute("INSERT INTO locations (id, city, state, lat, lon, status, loaded_at) VALUES "
                   "('philadelphia-pa', 'Philadelphia', 'PA', 0, 0, 'ready', '2026-01-01')")
    db.con.commit()
    loader = Loader(db, TODAY)
    assert asyncio.run(loader._suggest("Philadelpia", None)) == "Philadelphia, PA"
    assert asyncio.run(loader._suggest("Zzyzx", None)) is None


# ---------- answers ----------

def test_disaster_titles_read_as_names():
    assert T._title("SEVERE STORMS AND FLOODING") == "Severe Storms and Flooding"
    assert T._title("HURRICANE HARVEY") == "Hurricane Harvey"


def test_an_assumption_is_not_said_twice():
    code = ["'Springfield' read as Springfield, MO, the largest US place with that name "
            "(others: Springfield, IL).",
            "10 cm is our threshold, the one the hub score uses (our choice)."]
    model = ["Springfield refers to Springfield, Missouri.",
             "The 10 cm threshold is our choice for the hub score.",
             "Hub operations are assumed to run all year."]
    assert merge_assumptions(model, code) == ["Hub operations are assumed to run all year."] + code


def test_an_assumption_that_only_names_the_city_is_kept():
    code = ["'Denver' read as Denver, CO, the largest US place with that name "
            "(others: Denver, PA).",
            "'Washington' read as Washington, DC, the largest US place with that name "
            "(others: Washington, UT)."]
    model = ["We assume the Denver airport station represents conditions at the hub site.",
             "Snow days at Denver are assumed to close the hub for the whole day.",
             "Denver is taken as Denver, Colorado.",
             "Washington means Washington, D.C."]
    assert merge_assumptions(model, code) == model[:2] + code
    portland = ["'Portland' read as Portland, OR, the largest US place with that name "
                "(others: Portland, ME)."]
    other = ["Portland or Seattle is taken as the nearest hub for the West."]
    assert merge_assumptions(other, portland) == other + portland
    assert merge_assumptions(["Portland means Portland, oregon."], portland) == portland


def test_series_charts_keep_zero_years():
    fb = FactBook()
    fb.next_call()
    a = [(str(y), fb.add(f"a {y}", 0, "days", "data", "measured", "x")) for y in (2020, 2021)]
    b = [(str(y), fb.add(f"b {y}", 0, "days", "data", "measured", "x")) for y in (2020, 2021)]
    assert fb.chart("a", "data", "days", a, series=True)
    assert fb.chart("b", "data", "days", b, series=True)


def test_a_negative_change_can_be_written_without_its_sign():
    from app.agent.models import Fact
    facts = {"t1.f1": Fact(id="t1.f1", label="change", value=-3.6, unit="days/yr", view="data",
                           method="computed", source="x")}
    allowed = grounding.allowed_numbers(facts, "did it go up?")
    assert 3.6 in allowed
