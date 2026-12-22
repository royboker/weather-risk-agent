"""Fixes from the code review of Stages 0-3 (22 Dec)."""

import asyncio
import json
import pathlib
import sqlite3
import sys
import types

import pytest

# the loader imports workers.fetch, which exists only in the Workers runtime
if "workers" not in sys.modules:
    sys.modules["workers"] = types.ModuleType("workers")
    sys.modules["workers"].fetch = None

from app.agent import grounding, limits, sessions  # noqa: E402
from app.agent import models as M  # noqa: E402
from app.agent.gemini import Gemini, GeminiError  # noqa: E402
from app.agent.tools import TurnNotes  # noqa: E402
from app.core.stations import shortlist  # noqa: E402
from app.services import loader as L  # noqa: E402

MIGRATIONS = pathlib.Path(__file__).parent.parent / "db" / "migrations"


class SqliteDB:
    """The D1 wrapper's interface on in-memory SQLite, with the real migrations."""

    def __init__(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys = ON")
        for f in sorted(MIGRATIONS.glob("*.sql")):
            self.con.executescript(f.read_text())

    async def all(self, sql, *params):
        rows = [dict(r) for r in self.con.execute(sql, params).fetchall()]
        self.con.commit()
        return rows

    async def first(self, sql, *params):
        rows = await self.all(sql, *params)
        return rows[0] if rows else None

    async def run(self, sql, *params):
        self.con.execute(sql, params)
        self.con.commit()

    async def batch(self, statements):
        with self.con:
            for sql, params in statements:
                self.con.execute(sql, params)


def fact(fid, value, unit="events/yr", label=None, note=None):
    return M.Fact(id=fid, label=label or fid, value=value, unit=unit, view="data",
                  method="computed", source="test", note=note)


def answer(summary, ids=(), follow_ups=()):
    return M.AgentAnswer(answer_type="explanation", headline="Headline.",
                         data=M.DataBlock(summary=summary, fact_ids=list(ids)),
                         follow_ups=list(follow_ups))


# ---------- number check ----------

def test_numbers_glued_to_a_unit_are_checked():
    assert [v for _, v, _ in grounding.numbers_in("3x more, 12cm snow, 45mph gusts")] == [3, 12, 45]
    g = grounding.check(answer("Hail is 3x more common here, with 12cm snow days."), {}, "q")
    assert "12cm" in " ".join(g["repair"]) or g["unmatched"]
    # ordinals, station ids and fact ids are still skipped
    assert grounding.numbers_in("ranked 3rd and 21st at USW00003017 (t1.f5)") == []


def test_month_name_dates_are_not_figures():
    for text in ("The latest declaration was on May 17, 2024.", "On 9 October 2023 and Sept. 3."):
        g = grounding.check(answer(text), {}, "q")
        assert g["unmatched"] == [], text
    # a number before a month word that is not a date is still read
    assert [v for _, v, _ in grounding.numbers_in("26 may differ; 5 mar the record")] == [26, 5]


def test_numbers_in_fact_notes_and_labels_are_allowed():
    facts = {"t1.f1": fact("t1.f1", 2.8, "days/yr", note="snowfall reported on 87% of days"),
             "t1.f2": fact("t1.f2", 3, "days", label="X: high wind days (5-second gust 20.1 m/s)")}
    g = grounding.check(answer("Snowfall was reported on only 87% of days; 5-second gusts.",
                               ["t1.f1", "t1.f2"]), facts, "q")
    assert g["unmatched"] == []


def test_follow_ups_with_unchecked_numbers_are_dropped_by_code():
    g = grounding.check(answer("No numbers.", follow_ups=[
        "Why does Chicago get 57 tornadoes a year?", "How does Denver compare in 2024?",
        "What are the disruption days in Miami?"]), {}, "q")
    assert g["follow_ups"] == ["How does Denver compare in 2024?"]
    assert g["repair"] == [] and "dropped by code" in g["fixes"][0]


def test_unit_check_knows_bare_flooding_and_contrasts():
    assert grounding.unit_problems("8.92 hail events and 4.61 event-days of flooding a year.") == []
    assert grounding.unit_problems("Hail and strong wind are counted in events rather than "
                                   "event-days.") == []
    assert grounding.unit_problems("Hail is not counted in event-days.") == []
    assert grounding.unit_problems("hail (8.92 event-days/year)") != []  # still caught
    # "vs." is not the end of a clause (the probable cause of a Miami vs Houston fallback)
    assert grounding.unit_problems("Houston leads in inland flooding (5.14 vs. 4 event-days "
                                   "per year) and coastal flooding (3.76 vs. 2.25 events).") == []
    assert grounding.unit_problems("Hail (e.g. 8.92 event-days) is common.") != []
    # a comparison word is not a contrast of units
    assert grounding.unit_problems("Dallas has more than 9 hail event-days a year.") != []
    assert grounding.unit_problems("Hail does not exceed 9 event-days.") != []
    assert grounding.unit_problems("Hail is counted in events, not event-days.") == []


# ---------- uncertainty ----------

def test_coverage_under_half_makes_data_coverage_poor():
    n = TurnNotes()
    n.coverage("snow data covers 87% of days.", 0.87)
    assert not n.poor and n.coverage_gaps
    n.coverage("snow data covers 5% of days.", 0.05)
    assert n.poor


# ---------- Gemini client ----------

def gemini_with(steps):
    class G(Gemini):
        async def _post(self, payload):
            step = steps.pop(0)
            if isinstance(step, Exception):
                raise step
            return step

    return G("k", "m", {"tools": 5, "final": 5})


OK = (200, json.dumps({"candidates": [{"content": {"parts": [{"text": "hi"}]}}]}))


def test_a_failed_fetch_is_retried_then_raised_as_gemini_error():
    g = gemini_with([RuntimeError("Network connection lost"), OK])
    assert asyncio.run(g.generate("s", []))["parts"][0]["text"] == "hi"
    assert [t["status"] for t in g.trace] == ["network_error", 200]
    g = gemini_with([RuntimeError("Network connection lost"), RuntimeError("again")])
    with pytest.raises(GeminiError, match="request failed"):
        asyncio.run(g.generate("s", []))


def test_a_reply_that_is_not_json_is_retried_then_raised():
    g = gemini_with([(200, "<html>busy</html>"), (200, "<html>busy</html>")])
    with pytest.raises(GeminiError, match="not JSON"):
        asyncio.run(g.generate("s", []))
    assert g.calls == 2


# ---------- daily cap and sessions, on the real SQL ----------

class Env:
    DAILY_GEMINI_CAP = "20"
    CHAT_LIMIT_PER_MINUTE = "6"


def test_the_daily_cap_is_reserved_before_a_question_runs():
    db = SqliteDB()
    gates = [asyncio.run(limits.check(Env(), db, {}, admin=True)) for _ in range(4)]
    # 20 calls, 6 reserved per question: 3 questions start, the 4th is refused at once
    assert [("blocked" in g) for g in gates] == [False, False, False, True]
    assert gates[3]["blocked"]["body"]["error"] == "daily_cap"
    for g in gates[:3]:
        asyncio.run(limits.settle(db, g, 2))  # each really made 2 calls
    row = asyncio.run(db.first("SELECT gemini_calls, questions, limited FROM usage_daily"))
    assert row == {"gemini_calls": 6, "questions": 3, "limited": 1}
    assert "blocked" not in asyncio.run(limits.check(Env(), db, {}, admin=True))


def test_two_answers_at_once_in_one_session_keep_both_turns():
    db = SqliteDB()
    sid = sessions.new_id()
    assert asyncio.run(sessions.load(db, sid))[2] is False  # unknown session
    for q in ("first", "second"):  # both loaded before either saved: no turn number passed in
        asyncio.run(sessions.save(db, sid, q, {"headline": q}, [], [], True, 10))
    turns = asyncio.run(sessions.turns(db, sid))
    assert [(t["turn"], t["question"]) for t in turns] == [(1, "first"), (2, "second")]
    assert asyncio.run(db.first("SELECT turns FROM chat_sessions WHERE id = ?", sid))["turns"] == 2


# ---------- loader ----------

def test_a_stateless_ask_for_a_hub_keeps_the_other_state_alternatives():
    db = SqliteDB()
    asyncio.run(db.run("INSERT INTO locations (id, city, state, lat, lon, alternatives, is_hub, "
                       "status, loaded_at) VALUES ('kansas-city-mo', 'Kansas City', 'MO', 39.1, "
                       "-94.6, '[]', 1, 'ready', '2026-12-22')"))
    ld = L.Loader(db)

    async def geocode(city, abbr):
        return ({"name": "Kansas City", "state": "MO", "latitude": 39.1, "longitude": -94.6},
                [{"city": "Kansas City", "state": "KS", "population": 156607}])

    ld._geocode = geocode
    out = asyncio.run(ld.ensure_location("Kansas City"))
    assert out["location"]["alternatives"][0]["state"] == "KS"
    again = asyncio.run(ld.ensure_location("Kansas City"))  # alias hit, no search
    assert again["cache"] and again["location"]["alternatives"][0]["state"] == "KS"


def county_loader(monkeypatch, responses):
    async def get_json(url, headers=None, timeout_s=None):
        r = responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r, 5

    monkeypatch.setattr(L, "get_json", get_json)
    return L.Loader(SqliteDB())


def test_a_point_just_outside_a_county_uses_a_small_search(monkeypatch):
    one = {"features": [{"attributes": {"STCOFIPS": "12086", "COUNTY": "Miami-Dade",
                                        "STATEABBRV": "FL"}}]}
    ld = county_loader(monkeypatch, [{"features": []}, one])
    assert asyncio.run(ld._county(25.79, -80.11)) == ("12086", "Miami-Dade, FL")


def test_no_county_and_a_failed_check_is_unknown_not_cached(monkeypatch):
    two = {"features": [{"attributes": {"STCOFIPS": "12011", "COUNTY": "Broward",
                                        "STATEABBRV": "FL"}},
                        {"attributes": {"STCOFIPS": "12086", "COUNTY": "Miami-Dade",
                                        "STATEABBRV": "FL"}}]}
    ld = county_loader(monkeypatch, [{"features": []}, two, L.HttpError("census", 403, "blocked")])
    with pytest.raises(L.DataUnavailable, match="inconclusive"):
        asyncio.run(ld._county(25.97, -80.11))
    # FEMA finds no county at the point or within ~2 km: none, even though Census fails on
    # Workers (it always does there)
    ld = county_loader(monkeypatch, [{"features": []}, {"features": []},
                                     L.HttpError("census", 200, "blocked")])
    assert asyncio.run(ld._county(40.0, -60.0)) == (None, None)


def test_stations_whose_temperatures_stopped_long_ago_rank_as_not_reporting():
    def st(id, km_east, tmax_last, usw=0):
        return {"id": id, "name": id, "lat": 41.85, "lon": -87.65 + km_east / 83.0,
                "is_usw": usw, "tmax_last": tmax_last, "tmin_last": tmax_last,
                "wsf5_last": None}

    ranked = shortlist([st("STALE_NEAR", 1, 1990), st("STALE_2", 2, 2005),
                        st("STALE_3", 3, 2010), st("CURRENT_FAR", 20, 2026)], 41.85, -87.65)
    assert ranked[0]["id"] == "CURRENT_FAR" and not ranked[1]["has_temps"]
