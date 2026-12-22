"""Stage 3: the agent's pure parts and the loop, with a fake Gemini and fake data."""

import asyncio
import json
import math
from datetime import date

import pytest
from pydantic import ValidationError

from app.agent import grounding, loop, prompt
from app.agent import models as M
from app.agent.facts import FactBook
from app.agent.tools import Toolbox
from app.core import areas, compare, weather

TODAY = date(2026, 12, 22)


# ---------- areas ----------

def test_named_areas_cover_the_right_states():
    _, _, east = areas.area_states("eastern_us")
    assert len(east) == 18 and "DC" in east and "FL" in east and "TX" not in east
    assert len(areas.AREAS["contiguous_us"]) == 49  # 48 states + DC
    divisions = [s for d in areas.DIVISIONS.values() for s in d]
    assert len(divisions) == 51 and len(set(divisions)) == 51  # every state exactly once
    assert areas.area_states(None, ["tx"])[1:] == ("Texas", ("TX",))
    with pytest.raises(ValueError):
        areas.area_states(None, ["XX"])


def test_chance_is_computed_from_frequency():
    assert round(areas.chance(0.525), 1) == 40.8   # average Texas county, tornado
    assert round(areas.chance(0.228), 1) == 20.4
    assert areas.chance(None) is None and areas.chance(0) == 0


def test_area_stats_use_the_average_county_and_keep_missing_apart():
    rows = [{"stcofips": "1", "county": "A", "state_abbr": "TX", "afreq": 1.0, "status": "rated"},
            {"stcofips": "2", "county": "B", "state_abbr": "TX", "afreq": 0.5, "status": "rated"},
            {"stcofips": "3", "county": "C", "state_abbr": "OK", "afreq": None,
             "status": "not_applicable"},
            {"stcofips": "4", "county": "D", "state_abbr": "OK", "afreq": None, "status": "none"}]
    st = areas.area_stats(rows, top_n=2)
    assert st["counties"] == 4 and st["with_data"] == 3 and st["missing"] == 1
    assert st["mean"] == pytest.approx(0.5)  # (1 + 0.5 + 0) / 3: not applicable is 0
    assert [t["county"] for t in st["top_counties"]] == ["A", "B"]
    assert st["state_means"] == {"OK": 0.0, "TX": 0.75}


# ---------- differences and ratios ----------

def test_pairs_give_difference_and_ratio_with_the_higher_side():
    [p] = compare.pairs([("Texas", 0.525), ("eastern US", 0.228)])
    assert p["higher"] == "Texas" and p["difference"] == pytest.approx(0.297)
    assert p["ratio"] == pytest.approx(0.525 / 0.228)
    [z] = compare.pairs([("A", 0.0), ("B", 2.0)])
    assert z["higher"] == "B" and z["ratio"] is None and "no ratio" in z["note"]
    [c] = compare.pairs([("A", 40.8), ("B", 20.4)], kind="points")
    assert c["ratio"] is None and c["difference"] == pytest.approx(20.4)
    [n] = compare.pairs([("A", None), ("B", 1.0)])
    assert n["difference"] is None


# ---------- weather metrics and periods ----------

def test_last_year_is_the_previous_calendar_year():
    p = weather.resolve_period("last_year", TODAY, date(2026, 12, 18))
    assert (p["start"], p["end"], p["partial"]) == (date(2025, 1, 1), date(2025, 12, 31), False)


def test_period_is_clamped_to_the_records_and_marked_partial():
    p = weather.resolve_period("calendar_year", TODAY, date(2026, 12, 18), year=2026)
    assert p["end"] == date(2026, 12, 18) and p["partial"] and "partial" in p["note"]
    with pytest.raises(ValueError):
        weather.resolve_period("calendar_year", TODAY, date(2026, 12, 18), year=2010)
    with pytest.raises(ValueError):
        weather.resolve_period("last_year", TODAY, None)


def test_snowfall_days_mean_any_snow_and_share_uses_reported_days():
    m = weather.METRICS["snowfall_days"]
    assert (m.column, m.op, m.threshold, m.ours) == ("snow_mm", ">", 0, False)
    assert weather.METRICS["heavy_snow_days"].ours and weather.METRICS["heavy_snow_days"].threshold == 100
    s = weather.stat(364, 26, date(2025, 1, 1), date(2025, 12, 31))
    assert (s["count"], s["with_value"], s["days"], s["missing"]) == (26, 364, 365, 1)
    assert round(s["share_pct"], 1) == 7.1
    assert weather.stat(0, None, date(2025, 1, 1), date(2025, 12, 31))["share_pct"] is None


def test_metric_sql_binds_station_and_dates():
    sql = weather.metric_sql(weather.METRICS["snowfall_days"])
    assert "snow_mm > 0.0" in sql and sql.count("?") == 3 and "COUNT(snow_mm)" in sql


# ---------- models ----------

def test_tools_declared_from_the_models():
    decls = M.tool_declarations()
    assert [d["name"] for d in decls] == ["rank_hubs", "place_score", "compare_places",
                                         "weather_stat", "area_hazard", "investment_shortlist",
                                         "disaster_history", "weather_by_year", "hubs_weather",
                                         "unscored_hazards", "describe_method"]
    text = json.dumps(decls)
    for city in ("Dallas", "Denver", "Miami", "Houston", "Philadelphia"):
        assert city not in text  # the agent gets there from the data, not from us


def test_area_spec_takes_states_or_region_not_both():
    with pytest.raises(ValidationError):
        M.AreaSpec(states=["TX"], region="south")
    with pytest.raises(ValidationError):
        M.AreaSpec()
    with pytest.raises(ValidationError):
        M.AreaSpec(states=["XX"])
    assert M.AreaSpec(region="eastern_us").region == "eastern_us"


def test_weather_stat_period_needs_its_arguments():
    with pytest.raises(ValidationError):
        M.WeatherStat(place={"city": "Ames"}, metric="snowfall_days", period="calendar_year")
    w = M.WeatherStat(place={"city": "Ames"}, metric="snowfall_days")
    assert w.period == "last_year"


# ---------- grounding ----------

def fact(fid, value, view="data", unit="events/yr"):
    return M.Fact(id=fid, label=fid, value=value, unit=unit, view=view, method="computed",
                  source="test")


def answer(data_summary, data_ids, est=None, headline="Headline.", est_ids=()):
    return M.AgentAnswer(answer_type="explanation", headline=headline,
                         data=M.DataBlock(summary=data_summary, fact_ids=list(data_ids)),
                         estimate=(M.EstimateBlock(summary=est, fact_ids=list(est_ids))
                                   if est is not None else None))


def test_numbers_skip_station_ids_dates_and_ordinals():
    toks = [v for _, v, _ in grounding.numbers_in(
        "Station USW00003017 on 2025-01-01 ranked 3rd with 7.1% and 1,500 calls")]
    assert toks == [7.1, 1500.0]


def test_numbers_must_match_facts_at_the_rounding_shown():
    facts = {"t1.f1": fact("t1.f1", 20.06), "t1.f2": fact("t1.f2", 7.14, unit="%")}
    ok = grounding.check(answer("About 20.1 events a year, or 20 when rounded; 7.1% of days.",
                                ["t1.f1", "t1.f2"]), facts, "q")
    assert ok["repair"] == [] and ok["unmatched"] == []
    bad = grounding.check(answer("About 23.4 events a year.", ["t1.f1"]), facts, "q")
    assert bad["unmatched"] == ["23.4"] and bad["repair"]


def test_settings_years_and_question_numbers_are_allowed():
    g = grounding.check(answer("Heavy snow means 10 cm or more; hurricane weight 4 and hail "
                               "0.1, over 2016 to 2025, compared with the 42 you mentioned.",
                               []), {}, "is it more than 42?")
    assert g["unmatched"] == []


def test_unknown_ids_are_dropped_and_estimates_move_out_of_the_data_block():
    facts = {"t1.f1": fact("t1.f1", 4.22, view="estimate", unit="heavy-snow-day equivalents/yr"),
             "t1.f2": fact("t1.f2", 20.06)}
    g = grounding.check(answer("20.06 events a year.", ["t1.f2", "t1.f1", "t9.f9"],
                               est="Our estimate is 4.22.", est_ids=[]), facts, "q")
    assert g["dropped"] == ["t9.f9"] and g["moved"] == ["t1.f1"]
    assert [f.id for f in g["data_facts"]] == ["t1.f2"]
    assert [f.id for f in g["estimate_facts"]] == ["t1.f1"]


def test_removed_terms_need_a_repair_but_the_word_disruption_is_fine():
    g = grounding.check(answer("Expected disruption days per year are high.", []), {}, "q")
    assert any("do not use" in p for p in g["repair"])
    g2 = grounding.check(answer("The data shows weather disruption exposure.", []), {}, "q")
    assert g2["repair"] == []


# ---------- the loop, with a fake Gemini ----------

class FakeLLM:
    def __init__(self, script):
        self.script, self.requests, self.calls, self.ms = list(script), [], 0, 0

    async def generate(self, system, contents, tools=None, schema=None, thinking=None):
        self.calls += 1
        self.requests.append({"contents": json.loads(json.dumps(contents)),
                              "tools": tools is not None, "schema": schema is not None,
                              "thinking": thinking})
        return self.script.pop(0)


def call(name, args, cid="c1"):
    return {"role": "model", "parts": [{"functionCall": {"name": name, "args": args, "id": cid},
                                        "thoughtSignature": "sig"}]}


def final(obj):
    return {"role": "model", "parts": [{"text": json.dumps(obj)}]}


class FakeToolbox(Toolbox):
    """Real dispatch and fact book; the weather tool returns fixed numbers."""

    def __init__(self):
        super().__init__(db=None, today=TODAY, loader_factory=None)

    async def weather_stat(self, inp):
        return {"facts": [
            self.facts.add("Denver, CO: days with snowfall", 26, "days", "data", "measured",
                           "NOAA GHCN-Daily, station USW00003017", "2025-01-01..2025-12-31"),
            self.facts.add("Denver, CO: days with a report", 364, "days", "data", "measured",
                           "NOAA GHCN-Daily, station USW00003017", "2025-01-01..2025-12-31"),
            self.facts.add("Denver, CO: share of reported days", 100 * 26 / 364, "%", "data",
                           "computed", "NOAA GHCN-Daily, station USW00003017")]}


DENVER_ARGS = {"place": {"city": "Denver"}, "metric": "snowfall_days", "period": "last_year"}


def good_final():
    return final({"answer_type": "weather_stat",
                  "headline": "Denver had snowfall on 26 of 364 reported days in 2025 (7.1%).",
                  "data": {"summary": "NOAA station USW00003017: 26 days with snowfall.",
                           "fact_ids": ["t1.f1", "t1.f2", "t1.f3"]},
                  "estimate": None, "assumptions": [], "follow_ups": []})


def run(llm, tb=None, q="What percentage of days in Denver last year had snowfall?"):
    tb = tb or FakeToolbox()
    return asyncio.run(loop.run_turn(llm, tb, q, [], TODAY, "2026-12-18")), tb


def more(missing="Denver heavy snow days"):
    return final({"needs_more_data": True, "missing": missing, "answer_type": "weather_stat",
                  "headline": "Pending.", "data": {"summary": "Pending.", "fact_ids": []}})


def test_after_the_tools_the_next_call_is_the_final_answer():
    llm = FakeLLM([call("weather_stat", DENVER_ARGS, "abc"), good_final()])
    out, _ = run(llm)
    assert out["grounding"].ok and not out["grounding"].fallback
    assert [r["tools"] for r in llm.requests] == [True, False]  # 2 model calls, not 3
    assert [r["schema"] for r in llm.requests] == [False, True]
    last = llm.requests[1]["contents"][-1]
    assert last["role"] == "user" and last["parts"][0]["functionResponse"]["id"] == "abc"
    assert last["parts"][-1]["text"] == prompt.FINAL_TURN  # results and request in one turn
    assert llm.requests[1]["contents"][-2]["parts"][0]["thoughtSignature"] == "sig"  # verbatim
    assert llm.requests[1]["thinking"] == loop.FINAL_THINKING
    assert llm.requests[0]["thinking"] == loop.FIRST_ROUND_THINKING
    a = out["answer"]
    assert [f.value for f in a.data.facts] == [26, 364, 7.1] and a.estimate is None
    assert out["timings_ms"]["model_calls"] == 2 and out["timings_ms"]["rounds"] == 1


def test_two_calls_in_one_turn_both_get_answers():
    two = {"role": "model", "parts": [
        {"functionCall": {"name": "weather_stat", "args": DENVER_ARGS, "id": "a"}},
        {"functionCall": {"name": "describe_method", "args": {"topic": "limits"}, "id": "b"}}]}
    llm = FakeLLM([two, good_final()])
    out, _ = run(llm)
    parts = llm.requests[1]["contents"][-1]["parts"]
    assert [p["functionResponse"]["id"] for p in parts[:2]] == ["a", "b"]
    assert [t.name for t in out["traces"]] == ["weather_stat", "describe_method"]


def test_tools_are_offered_again_only_when_the_answer_needs_more_data():
    llm = FakeLLM([call("describe_method", {"topic": "limits"}), more("Denver snowfall days"),
                   call("weather_stat", DENVER_ARGS, "c2"), good_final()])
    out, _ = run(llm)
    assert [r["tools"] for r in llm.requests] == [True, False, True, False]
    assert "Denver snowfall days" in llm.requests[2]["contents"][-1]["parts"][0]["text"]
    assert llm.requests[2]["thinking"] == loop.LATER_ROUND_THINKING
    assert out["timings_ms"]["rounds"] == 2 and out["more_data"] == ["Denver snowfall days"]
    assert out["grounding"].ok and [t.name for t in out["traces"]] == ["describe_method", "weather_stat"]


def test_a_repeated_call_closes_the_tools():
    llm = FakeLLM([call("weather_stat", DENVER_ARGS), more(), call("weather_stat", DENVER_ARGS),
                   good_final()])
    out, _ = run(llm)
    assert out["guard"] == "repeated call" and len(out["traces"]) == 1 and out["grounding"].ok
    assert llm.requests[-1]["contents"][-1]["parts"][-1]["text"] == prompt.FINAL_TURN_LAST


def test_still_wanting_data_with_the_tools_closed_is_never_shown_as_an_answer():
    rounds = [call("describe_method", {"topic": "limits"}), more(),
              call("describe_method", {"topic": "weights"}), more(),
              call("describe_method", {"topic": "sources"}), more("x")]
    # the model complies on the repair: a real answer
    plain = final({"answer_type": "method", "headline": "The method has limits.",
                   "data": {"summary": "Some data is missing.", "fact_ids": []}})
    llm = FakeLLM(rounds + [plain])
    out, _ = run(llm)
    assert out["timings_ms"]["rounds"] == loop.MAX_TOOL_ROUNDS
    assert out["grounding"].ok and out["grounding"].repaired
    assert prompt.NO_MORE_TOOLS in out["grounding"].repair_reasons
    assert out["answer"].headline != "Pending."
    assert out["answer"].data_coverage.level == "poor"
    assert loop.DATA_SHORT_REASON in out["answer"].data_coverage.reasons
    # the model still wants data after the repair: the code-built answer, not "Pending."
    llm = FakeLLM(list(rounds) + [more("x")])
    out, _ = run(llm)
    assert out["grounding"].fallback and out["answer"].headline != "Pending."


def test_a_wrong_number_gets_one_repair_then_passes():
    bad = json.loads(good_final()["parts"][0]["text"])
    bad["headline"] = "Denver had snowfall on 31 days."
    llm = FakeLLM([call("weather_stat", DENVER_ARGS), final(bad), good_final()])
    out, _ = run(llm)
    assert out["grounding"].ok and out["grounding"].repaired
    assert "31" in llm.requests[-1]["contents"][-1]["parts"][0]["text"]
    assert "31" in out["grounding"].repair_reasons[0]


def test_two_failures_fall_back_to_an_answer_built_from_the_facts():
    bad = json.loads(good_final()["parts"][0]["text"])
    bad["headline"] = "Denver had snowfall on 31 days."
    llm = FakeLLM([call("weather_stat", DENVER_ARGS), final(bad), final(bad)])
    out, _ = run(llm)
    g, a = out["grounding"], out["answer"]
    assert g.fallback and not g.ok and "31" in g.unmatched_numbers
    assert "26" in a.data.summary and a.data_coverage is not None


def test_bad_tool_arguments_become_a_tool_error_not_an_exception():
    llm = FakeLLM([call("weather_stat", {"place": {"city": "Denver"}, "metric": "snow_inches"}),
                   final({"answer_type": "clarify", "headline": "Which measure do you mean?",
                          "data": {"summary": "No data was looked up.", "fact_ids": []}})])
    out, _ = run(llm)
    resp = llm.requests[1]["contents"][-1]["parts"][0]["functionResponse"]["response"]
    assert resp["error"] == "invalid arguments" and not out["traces"][0].ok
    assert out["grounding"].ok


def test_event_days_only_for_ice_storm_and_inland_flood():
    bad = ("The high count is driven by hail (8.92 event-days/year over 38 years), inland "
           "flooding (4.61 event-days/year over 28 years), and strong winds at 4.36 "
           "event-days per year.")
    probs = grounding.unit_problems(bad)
    assert len(probs) == 2 and probs[0].startswith("hail") and probs[1].startswith("strong wind")
    ok = ("Hail leads at 8.92 events per year, then inland flooding at 4.61 event-days per "
          "year; Dallas also records 1.23 ice storm event-days a year, or 1.23 event-days of "
          "ice storms. Ice storm and inland flood are counted in event-days.")
    assert grounding.unit_problems(ok) == []
    forward = ("This includes 0.8 days/yr of heavy snow using our 10 cm threshold and 0.786 "
               "event-days/yr of inland flood, and 0.104 event-days per year from ice storms.")
    assert grounding.unit_problems(forward) == []  # seen live: was a false positive
    assert grounding.unit_problems("0.8 heavy snow event-days a year") != []
    facts = {"t1.f1": fact("t1.f1", 8.92)}
    g = grounding.check(answer("Hail at 8.92 event-days per year.", ["t1.f1"]), facts, "q")
    assert any("wrong units" in p for p in g["repair"])


def test_estimate_summary_is_labelled_by_code():
    tb = FakeToolbox()
    tb.facts.next_call()
    tb.facts.add("X: our estimate", 4.22, "heavy-snow-day equivalents/yr", "estimate",
                 "computed", "ours")
    llm = FakeLLM([{"role": "model", "parts": [{"text": "."}]},
                   final({"answer_type": "explanation", "headline": "Data first.",
                          "data": {"summary": "None.", "fact_ids": []},
                          "estimate": {"summary": "The weighted figure is 4.22.",
                                       "fact_ids": ["t1.f1"]}})])
    out, _ = run(llm, tb)
    est = out["answer"].estimate
    assert est.is_estimate and est.summary.startswith("Our estimate") and est.basis
    assert out["answer"].data.is_estimate is False


def test_fact_values_are_rounded_for_display():
    fb = FactBook()
    fb.next_call()
    assert fb.add("x", 20.0649, "events/yr", "data", "computed", "s")["value"] == 20.06
    assert fb.add("y", 7.1428, "%", "data", "computed", "s")["value"] == 7.1
    assert fb.add("z", 3.0, "rank of 30", "data", "computed", "s")["value"] == 3
    assert fb.add("n", None, "days", "data", "measured", "s")["value"] is None
    assert fb.add("s", 0.52496, "events/yr", "data", "computed", "s")["value"] == 0.525
    assert math.isclose(sum(fb.values()), 30.685)


def test_a_rounded_small_frequency_still_matches():
    facts = {"t1.f1": fact("t1.f1", 0.525)}
    assert grounding.check(answer("About 0.53 a year (0.525).", ["t1.f1"]), facts, "q")["unmatched"] == []


# ---------- review fixes ----------

FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures"


def test_area_pins_from_real_fema_tornado_rows():
    rows = json.loads((FIXTURES / "nri_trnd_east_tx.json").read_text())

    def stats(region=None, states=()):
        _, _, sts = areas.area_states(region, states)
        return areas.area_stats([r for r in rows if r["state_abbr"] in sts])

    east, tx, ne = stats("eastern_us"), stats(None, ["TX"]), stats("northeast")
    assert (east["counties"], round(east["mean"], 3), round(areas.chance(east["mean"]), 1)) == (806, 0.228, 20.4)
    assert (tx["counties"], round(tx["mean"], 3), round(areas.chance(tx["mean"]), 1)) == (254, 0.525, 40.8)
    assert (ne["counties"], round(ne["mean"], 3)) == (218, 0.165)
    assert east["top_counties"][0]["county"] == "Polk" and tx["top_counties"][0]["county"] == "Harris"


def test_fact_periods_are_short_and_name_no_hub():
    from app.agent.tools import RECORD
    from app.core.assumptions import HAZARDS
    assert set(RECORD) == {h.hazard for h in HAZARDS}
    text = json.dumps(RECORD)
    for city in ("Dallas", "Denver", "Miami", "Houston", "Philadelphia"):
        assert city not in text
    assert "varies by county" in RECORD["TRND"] and "varies by county" in RECORD["HRCN"]


def test_method_text_numbers_may_be_quoted():
    tb = Toolbox(db=None, today=TODAY, loader_factory=None)
    asyncio.run(tb.run("describe_method", {"topic": "limits"}))
    assert 49.0 in tb.allowed_numbers  # "any 49 km grid cell" in the limits text
    g = grounding.check(answer("Ice storms count any 49 km grid cell touching the county.", []),
                        tb.facts.facts, "q", tb.allowed_numbers)
    assert g["unmatched"] == []
    assert "Dallas" not in json.dumps(asyncio.run(tb.run("describe_method", {"topic": "sources"}))[0])


class FailingFinalLLM(FakeLLM):
    async def generate(self, system, contents, tools=None, schema=None, thinking=None):
        if schema is not None:
            self.calls += 1
            from app.agent.gemini import GeminiError
            raise GeminiError("HTTP 503: overloaded")
        return await super().generate(system, contents, tools, schema, thinking)


def test_model_failure_after_tools_falls_back_to_the_facts():
    llm = FailingFinalLLM([call("weather_stat", DENVER_ARGS)])
    out, _ = run(llm)
    assert out["grounding"].fallback and "did not answer" in out["grounding"].problems[0]
    assert "26" in out["answer"].data.summary


def test_model_failure_before_any_tool_is_raised():
    from app.agent.gemini import GeminiError
    llm = FailingFinalLLM([{"role": "model", "parts": [{"text": "hello"}]}])
    with pytest.raises(GeminiError):
        run(llm)


def test_numbers_in_a_fact_unit_are_allowed():
    facts = {"t1.f1": fact("t1.f1", 3, unit="rank of 31")}
    g = grounding.check(answer("Springfield would rank 3 of 31.", ["t1.f1"]), facts, "q")
    assert g["unmatched"] == []


class ScriptedGemini:
    """Gemini client with a fake transport: each attempt waits, then answers."""

    @staticmethod
    def make(steps, timeouts=None):
        from app.agent.gemini import Gemini

        class G(Gemini):
            async def _post(self, payload):
                delay, status, body = steps.pop(0)
                await asyncio.sleep(delay)
                return status, json.dumps(body)

        return G("k", "m", timeouts or {"tools": 0.05, "final": 0.05})


OK_BODY = {"candidates": [{"content": {"parts": [{"text": "hi"}]}}], "usageMetadata": {}}


def test_a_stalled_call_is_abandoned_and_tried_again():
    g = ScriptedGemini.make([(1.0, 200, OK_BODY), (0.0, 200, OK_BODY)])
    content = asyncio.run(g.generate("s", [], tools=[{"name": "x"}]))
    assert content["parts"][0]["text"] == "hi" and g.calls == 2
    assert [t["status"] for t in g.trace] == ["timeout", 200]


def test_two_stalls_raise_and_both_count_against_the_cap():
    from app.agent.gemini import GeminiError
    g = ScriptedGemini.make([(1.0, 200, OK_BODY), (1.0, 200, OK_BODY)])
    with pytest.raises(GeminiError, match="no answer within"):
        asyncio.run(g.generate("s", [], schema={"type": "object"}))
    assert g.calls == 2
