"""Stage 5: the streamed steps, and the charts and main rows built by code."""

import asyncio

import pytest

from app.agent import loop
from app.agent.facts import FactBook
from test_agent import DENVER_ARGS, TODAY, FakeLLM, FakeToolbox, call, good_final


def test_steps_are_emitted_in_order_and_the_text_never_before_the_checks():
    events = []

    async def emit(kind, **data):
        events.append((kind, data))

    llm = FakeLLM([call("weather_stat", DENVER_ARGS, "abc"), good_final()])
    out = asyncio.run(loop.run_turn(llm, FakeToolbox(), "Denver snow days?", [], TODAY,
                                    "2026-12-18", "", emit))
    assert [k for k, _ in events] == ["status", "tool_start", "tool_done", "facts", "status"]
    assert events[0][1] == {"stage": "planning"} and events[-1][1] == {"stage": "writing"}
    facts = events[3][1]["facts"]
    assert [f["value"] for f in facts][:2] == [26, 364]  # the table is there before the text
    assert "answer" not in {k for k, _ in events}         # the API sends it after the checks
    assert out["grounding"].ok


def test_a_chart_takes_its_values_from_the_facts_and_keeps_missing_as_none():
    fb = FactBook()
    fb.next_call()
    a = fb.add("Miami, FL: hazard events per year", 6.551, "events/yr", "data", "computed", "x")
    b = fb.add("Houston, TX: hazard events per year", None, "events/yr", "data", "computed", "x")
    fb.chart("Hazard events per year", "data", "events/yr", [("Miami", a), ("Houston", b)])
    bars = fb.charts[0].bars
    assert [(x.label, x.value, x.fact_id) for x in bars] == [("Miami", 6.55, a["id"]),
                                                             ("Houston", None, b["id"])]


def test_data_and_estimate_never_share_a_chart():
    fb = FactBook()
    fb.next_call()
    a = fb.add("Dallas: hazard events per year", 20.4, "events/yr", "data", "computed", "x")
    e = fb.add("Dallas: our estimate", 4.1, "heavy-snow-day equivalents/yr", "estimate",
               "computed", "x")
    with pytest.raises(ValueError, match="is data but fact"):
        fb.chart("mixed", "data", "events/yr", [("Dallas", a), ("Dallas est", e)])
    fb.chart("one bar", "data", "events/yr", [("Dallas", a)])
    assert fb.charts == []  # one bar is not a chart


def test_detail_facts_are_marked_by_code():
    fb = FactBook()
    fb.next_call()
    fb.add("x: total", 1.0, "events/yr", "data", "computed", "x")
    fb.add("x: best estimate rank", 3, "rank of 30", "estimate", "computed", "x", main=False)
    assert [f.main for f in fb.facts.values()] == [True, False]


def test_a_chart_whose_bars_are_all_drawn_already_is_skipped():
    fb = FactBook()
    fb.next_call()
    a = fb.add("A: hazard events per year", 4.29, "events/yr", "data", "computed", "x")
    b = fb.add("B: hazard events per year", 3.88, "events/yr", "data", "computed", "x")
    c = fb.add("C: hazard events per year", 3.27, "events/yr", "data", "computed", "x")
    fb.chart("ranking", "data", "events/yr", [("A", a), ("B", b), ("C", c)])
    fb.next_call()
    a2 = fb.add("A: hazard events per year", 4.29, "events/yr", "data", "computed", "x")
    b2 = fb.add("B: hazard events per year", 3.88, "events/yr", "data", "computed", "x")
    fb.chart("shortlist", "data", "events/yr", [("A", a2), ("B", b2)])
    assert [ch.title for ch in fb.charts] == ["ranking"]


def test_facts_round_half_up_like_the_ui():
    from app.agent.facts import display
    assert display(15.475, "events/yr") == 15.48   # Python's round() gives 15.47
    assert display(0.5245, "events/yr") == 0.525
    assert display(2.5, "days") == 3.0 and display(None, "days") is None


# ---------- ranking charts, the sample-hubs note, data coverage ----------

def _fake_table(n=12):
    hubs = []
    for i in range(n):
        hubs.append({"id": f"h{i}", "city": f"City{i}", "state": "TX",
                     "data": {"rank": i + 1, "events_per_year": 30.0 - i, "drivers": [],
                              "components": []},
                     "estimate": {"rank": n - i, "weighted_per_year": 1.0 + i,
                                  "sensitivity": {}}})
    return {"hubs": hubs, "incomplete": []}


def _ranked_toolbox(monkeypatch, limit=12):
    from app.agent import tools as T
    from app.agent.tools import Toolbox

    async def fake_rank(db, region, groups, sort, **kw):
        return _fake_table()
    monkeypatch.setattr(T.scores, "rank_hubs", fake_rank)
    tb = Toolbox(db=None, today=TODAY, loader_factory=None)
    asyncio.run(tb.run("rank_hubs", {"limit": limit}))
    return tb


def test_a_ranking_alone_draws_the_listed_hubs(monkeypatch):
    tb = _ranked_toolbox(monkeypatch, limit=10)
    tb.finish_charts()
    data = [c for c in tb.facts.charts if c.view == "data"][0]
    assert len(data.bars) == 10 and [b.rank for b in data.bars][:3] == [1, 2, 3]
    assert tb.notes.hub_ranks


def test_without_a_named_city_each_view_charts_its_own_top_hubs(monkeypatch):
    """The fake table is in data order and the estimate order is reversed: the estimate
    chart must still show the estimate's top 10, not the data's."""
    tb = _ranked_toolbox(monkeypatch, limit=10)
    tb.finish_charts()
    data = [c for c in tb.facts.charts if c.view == "data"][0]
    est = [c for c in tb.facts.charts if c.view == "estimate"][0]
    assert sorted(b.rank for b in data.bars) == list(range(1, 11))
    assert sorted(b.rank for b in est.bars) == list(range(1, 11))
    assert "City11, TX" in [b.label for b in est.bars]  # 12th in the data, 1st in the estimate


def test_two_places_with_equal_values_keep_both_charts():
    """Two cities in one county share their FEMA values: the second chart is not a repeat."""
    fb = FactBook()
    for city in ("Los Angeles", "Long Beach"):
        fb.next_call()
        bars = [(hz, fb.add(f"{city}: {hz}", v, "events/yr", "data", "published", "x"))
                for hz, v in (("Tornado", 0.12), ("Hail", 0.4), ("Heavy snow", 0.0))]
        fb.chart(f"{city}: hazard events per year by hazard", "data", "per year", bars)
    fb.drop_repeats()
    assert len(fb.charts) == 2


def test_a_ranking_next_to_a_named_city_shows_top_5_and_that_city(monkeypatch):
    tb = _ranked_toolbox(monkeypatch, limit=12)
    tb.notes.places.append({"id": "h10", "name": "City10, TX", "is_hub": True})
    tb.finish_charts()
    data = [c for c in tb.facts.charts if c.view == "data"][0]
    est = [c for c in tb.facts.charts if c.view == "estimate"][0]
    assert [b.rank for b in data.bars] == [1, 2, 3, 4, 5, 11]
    assert [b.label for b in data.bars][-1] == "City10, TX"
    assert sorted(b.rank for b in est.bars) == [1, 2, 3, 4, 5]  # City10 is 2nd in the estimate
    tb.finish_charts()  # a second round redraws, it does not add
    assert len(tb.facts.charts) == 2


def test_coverage_levels_and_the_hub_note():
    from app.agent.loop import _coverage, _hub_note
    from app.agent.tools import HUB_NOTE, Toolbox
    tb = Toolbox(db=None, today=TODAY, loader_factory=None)
    assert _coverage(tb) is None and _hub_note(tb) is None  # nothing looked up
    tb.facts.add("x", 1.0, "events/yr", "data", "computed", "s")
    assert _coverage(tb).level == "good"
    tb.notes.coverage("station covers 87% of days.", 0.87)
    assert _coverage(tb).level == "partial"
    tb.notes.coverage("station covers 10% of days.", 0.10)
    assert _coverage(tb).level == "poor"
    tb.notes.hub_ranks = True
    assert _hub_note(tb) == HUB_NOTE and "sample hubs" in HUB_NOTE
