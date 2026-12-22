"""Problems found on the live site on 22 Dec: a NOAA outage saved a worse station for good
(Bozeman: 0 heavy snow days), "huston" loaded Huston, Idaho, and a disaster's start date was
given as its declaration date."""

import asyncio
import json
import re
import sys
import types
from datetime import date, timedelta

import pytest

if "workers" not in sys.modules:  # the Workers SDK only loads inside the Worker
    sys.modules["workers"] = types.ModuleType("workers")
    sys.modules["workers"].fetch = None

from app.agent.tools import Toolbox  # noqa: E402
from app.services import http  # noqa: E402
from app.services import loader as L  # noqa: E402
from app.services.http import HttpError  # noqa: E402
from test_review_fixes import SqliteDB  # noqa: E402

TODAY = date(2026, 12, 22)
LAT, LON = 45.68, -111.04


def noaa_days(snow: bool = True) -> list[dict]:
    """A station reporting every day 2016 to 10 Dec 2026; with snow=False it never reports
    snowfall, so it fails the coverage gate."""
    out, d = [], date(2016, 1, 1)
    while d <= date(2026, 12, 10):
        r = {"DATE": d.isoformat(), "PRCP": "0", "TMAX": "5", "TMIN": "-5"}
        if snow:
            r["SNOW"] = "120" if d.month == 1 and d.day < 10 else "0"
        out.append(r)
        d += timedelta(days=1)
    return out


class Upstream:
    """The outside services, by URL. noaa[station] is a list of answers, used in order:
    an exception is raised, anything else is returned."""

    def __init__(self, noaa: dict, places=None):
        self.noaa = noaa
        self.places = places or [{"name": "Bozeman", "admin1": "Montana", "feature_code": "PPL",
                                  "population": 53293, "latitude": LAT, "longitude": LON}]
        self.calls: list[str] = []

    async def get_json(self, url, headers=None, timeout_s=None):
        if "geocoding-api" in url:
            return {"results": self.places}, 5
        if "ncei.noaa.gov" in url:
            st = re.search(r"stations=([A-Z0-9]+)", url).group(1)
            self.calls.append(st)
            r = self.noaa[st].pop(0)
            if isinstance(r, Exception):
                raise r
            return r, 5
        if "fema.gov/api/open" in url:
            return {"DisasterDeclarationsSummaries": []}, 5
        return {"features": [{"attributes": {"STCOFIPS": "30031", "COUNTY": "Gallatin",
                                             "STATEABBRV": "MT"}}]}, 5  # FEMA NRI county


def db_with_stations() -> SqliteDB:
    """Like Bozeman: the airport ranks first but reports too little snow; the station with
    full records is second."""
    db = SqliteDB()
    for sid, name, km_north, usw in (("AIRPORT", "GALLATIN FLD AP", 15, 1),
                                     ("GOOD", "MONTANA STATE UNIV", 2, 0),
                                     ("POOR", "EXP FARM", 9, 0)):
        db.con.execute("INSERT INTO stations (id, name, state, lat, lon, is_usw, tmax_last, "
                       "tmin_last, wsf5_last) VALUES (?, ?, 'MT', ?, ?, ?, 2026, 2026, ?)",
                       (sid, name, LAT + km_north / 111.0, LON, usw, 2026 if usw else None))
    db.con.commit()
    return db


def loader(monkeypatch, db, up: Upstream) -> L.Loader:
    monkeypatch.setattr(L, "get_json", up.get_json)
    return L.Loader(db, TODAY)


def test_a_noaa_timeout_saves_nothing_and_the_next_question_gets_the_good_station(monkeypatch):
    db = db_with_stations()
    timeout = HttpError("https://www.ncei.noaa.gov/x", 0, "no answer within 35 s", timed_out=True)
    up = Upstream({"AIRPORT": [noaa_days(snow=False)], "GOOD": [timeout, noaa_days()]})
    with pytest.raises(L.DataUnavailable, match="GOOD.*next question tries again"):
        asyncio.run(loader(monkeypatch, db, up).ensure_location("Bozeman", "MT"))
    assert up.calls == ["AIRPORT", "GOOD"]  # a timeout is not retried at once; POOR not tried
    assert db.con.execute("SELECT count(*) FROM locations").fetchone()[0] == 0
    assert db.con.execute("SELECT count(*) FROM location_aliases").fetchone()[0] == 0
    logged = db.con.execute("SELECT target, status FROM source_log WHERE source = 'noaa'").fetchall()
    assert ("GOOD", "error") in [tuple(r) for r in logged]  # the failure is still on record

    out = asyncio.run(loader(monkeypatch, db, up).ensure_location("Bozeman", "MT"))
    assert out["location"]["station_id"] == "GOOD" and out["location"]["status"] == "ready"
    assert up.calls == ["AIRPORT", "GOOD", "GOOD"]  # the airport came from station_data


def test_a_quick_server_error_is_tried_once_more_at_once(monkeypatch):
    db = db_with_stations()
    busy = HttpError("https://www.ncei.noaa.gov/x", 503, "busy")
    up = Upstream({"AIRPORT": [noaa_days(snow=False)], "GOOD": [busy, noaa_days()]})
    out = asyncio.run(loader(monkeypatch, db, up).ensure_location("Bozeman", "MT"))
    assert out["location"]["station_id"] == "GOOD"
    assert up.calls == ["AIRPORT", "GOOD", "GOOD"]


def test_a_station_noaa_cannot_serve_is_skipped(monkeypatch):
    db = db_with_stations()
    gone = HttpError("https://www.ncei.noaa.gov/x", 400, "bad station")
    up = Upstream({"AIRPORT": [noaa_days(snow=False)], "GOOD": [gone], "POOR": [noaa_days()]})
    out = asyncio.run(loader(monkeypatch, db, up).ensure_location("Bozeman", "MT"))
    assert out["location"]["station_id"] == "POOR"
    assert any("GOOD" in e for e in out["location"]["selection"]["errors"])


def test_no_answer_in_time_is_an_http_error_that_can_be_retried(monkeypatch):
    async def slow_fetch(url, **kw):
        await asyncio.sleep(1)
    monkeypatch.setattr(http, "fetch", slow_fetch)
    with pytest.raises(HttpError) as e:
        asyncio.run(http.get_json("https://example.test/x", timeout_s=0.01))
    assert e.value.timed_out and e.value.transient and "no answer within 0.01 s" in str(e.value)
    assert HttpError("u", 503, "").transient and HttpError("u", 429, "").transient
    assert HttpError("u", 408, "").transient
    assert HttpError("u", 200, "not JSON: <html>").transient  # a block page
    assert not HttpError("u", 404, "").transient and not HttpError("u", 400, "").transient


# ---------- a misspelt city typed without a state ----------

HUSTON = [{"name": "Huston", "admin1": "Idaho", "feature_code": "PPL", "population": None,
           "latitude": 43.60, "longitude": -116.79}]


def db_with_houston() -> SqliteDB:
    db = db_with_stations()
    db.con.execute("INSERT INTO locations (id, city, state, region, lat, lon, population, "
                   "status, is_hub, loaded_at) VALUES ('houston-tx', 'Houston', 'TX', 'South', "
                   "29.76, -95.37, 2314157, 'ready', 1, '2026-12-22')")
    db.con.commit()
    return db


def test_huston_without_a_state_asks_about_houston(monkeypatch):
    db = db_with_houston()
    up = Upstream({}, places=HUSTON)
    with pytest.raises(L.LocationNotFound, match=r"Did you mean Houston, TX\?"):
        asyncio.run(loader(monkeypatch, db, up).ensure_location("huston"))
    assert up.calls == []  # nothing was loaded for Huston, ID
    # an alias cached before this check is caught too
    db.con.execute("INSERT INTO locations (id, city, state, region, lat, lon, status, is_hub, "
                   "loaded_at) VALUES ('huston-id', 'Huston', 'ID', 'West', 43.6, -116.79, "
                   "'ready', 0, '2026-12-22')")
    db.con.execute("INSERT INTO location_aliases VALUES ('huston', 'huston-id')")
    db.con.commit()
    with pytest.raises(L.LocationNotFound, match="Did you mean Houston, TX"):
        asyncio.run(loader(monkeypatch, db, up).ensure_location("Huston"))
    # with the state given it is Huston, Idaho
    out = asyncio.run(loader(monkeypatch, db, up).ensure_location("Huston", "ID"))
    assert out["location"]["id"] == "huston-id"


def test_a_big_or_unlike_place_is_not_questioned(monkeypatch):
    db = db_with_houston()
    big = [{"name": "Irvine", "admin1": "California", "feature_code": "PPL",
            "population": 307670, "latitude": LAT, "longitude": LON}]
    up = Upstream({"AIRPORT": [noaa_days()]}, places=big)
    assert asyncio.run(loader(monkeypatch, db, up).ensure_location("Irvine"))["location"]
    small = [{"name": "Bozeman", "admin1": "Montana", "feature_code": "PPL", "population": 53293,
              "latitude": LAT, "longitude": LON}]
    up = Upstream({"AIRPORT": [noaa_days()]}, places=small)
    assert asyncio.run(loader(monkeypatch, db, up).ensure_location("Bozeman"))["location"]


# ---------- disaster dates ----------

def test_a_disaster_gives_its_start_and_each_declaration_date():
    db = SqliteDB()
    db.con.execute("INSERT INTO locations (id, city, state, region, lat, lon, county_fips, "
                   "county_name, status, is_hub, loaded_at) VALUES ('new-york-ny', 'New York', "
                   "'NY', 'Northeast', 40.7, -74.0, '36061', 'New York, NY', 'ready', 1, "
                   "'2026-12-22')")
    db.con.execute("INSERT INTO location_aliases VALUES ('new york|NY', 'new-york-ny')")
    db.con.execute("INSERT INTO disaster_loads VALUES ('36061', 2, '2026-12-22')")
    db.con.executemany("INSERT INTO disasters VALUES ('36061', ?, ?, 'Hurricane', "
                       "'REMNANTS OF HURRICANE IDA', '2021-09-01', '2021-09-03', ?)",
                       [(4615, "2021-09-05", "DR"), (3572, "2021-09-02", "EM")])
    db.con.commit()
    tb = Toolbox(db=db, today=TODAY, loader_factory=lambda d: L.Loader(d, TODAY))
    res, tr = asyncio.run(tb.run("disaster_history", {"place": {"city": "New York",
                                                                 "state": "NY"}}))
    assert tr.ok, tr.error
    ida = res["events_latest_first"][0]
    assert ida["label"] == "New York, NY: Remnants of Hurricane Ida, began 2021-09-01"
    assert ida["period"] == "2021-09-01..2021-09-03"
    assert ida["note"] == ("Hurricane; emergency declared 2021-09-02, major disaster declared "
                           "2021-09-05")
