"""One question, end to end: tools phase -> guard -> final answer in the schema -> checks ->
one repair -> code-built fallback. The model client and the toolbox are passed in, so this
module runs in tests without the Workers runtime."""

import re
import json
import time

from pydantic import ValidationError

from app.agent import grounding, prompt
from app.agent.gemini import GeminiError
from app.agent.models import (AgentAnswer, ChatAnswer, DataSection, EstimateSection, Fact,
                              DataCoverage, Grounding, tool_declarations)
from app.agent.tools import ESTIMATE_UNCERTAINTY, HUB_NOTE
from app.core.geo import STATES
from app.core.assumptions import ESTIMATE_VIEW, LIMITS, UNKNOWNS

MAX_TOOL_ROUNDS = 3  # tool rounds per question: the first, plus up to two "more data" rounds
# Thinking budgets (tokens), hard caps. Writing the JSON from
# tool results needs little reasoning: at the default level the final call took ~20 s (1,251
# thinking tokens); thinkingLevel "low" is not a cap (one shortlist answer still used 4,140).
# A "more data" round only fetches what the final answer named as missing.
FINAL_THINKING = 1024
LATER_ROUND_THINKING = 256
# Choosing tools: at the default level the first call used 677-1,415 thought tokens and took
# 6-21 s, the slowest step once the extra round was gone. A cap keeps it to a few seconds.
FIRST_ROUND_THINKING = 512
DATA_SHORT_REASON = ("The agent wanted more data than it could fetch in one question, so this "
                     "answer may be incomplete.")
TOOL_TO_TYPE = {"rank_hubs": "ranking", "place_score": "explanation",
                "compare_places": "comparison", "weather_stat": "weather_stat",
                "area_hazard": "area", "investment_shortlist": "shortlist",
                "disaster_history": "disasters", "describe_method": "method",
                "unscored_hazards": "explanation", "weather_by_year": "weather_stat",
                "hubs_weather": "ranking"}


def _text(content: dict) -> str:
    return "".join(p.get("text", "") for p in content.get("parts", []) if not p.get("thought"))


def _schema_errors(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}"
                     for err in e.errors()[:6])


def _coverage(toolbox) -> DataCoverage | None:
    """How complete the data is: poor, partial (some gaps) or good. None with no data."""
    notes = toolbox.notes
    if not toolbox.facts.facts:
        return None
    reasons = list(notes.coverage_gaps)
    level = "poor" if notes.poor else ("partial" if reasons else "good")
    return DataCoverage(level=level, reasons=reasons)


def _hub_note(toolbox) -> str | None:
    return HUB_NOTE if toolbox.notes.hub_ranks else None


def _fmt(f: Fact) -> str:
    if f.value is None:
        return f"{f.label}: not available"
    v = int(f.value) if float(f.value).is_integer() else f.value
    return f"{f.label}: {v} {f.unit}"


def build_answer(ans: AgentAnswer, g: dict, toolbox) -> ChatAnswer:
    notes = toolbox.notes
    est = None
    if ans.estimate:
        summary = ans.estimate.summary
        if "our estimate" not in summary.lower():
            summary = "Our estimate: " + summary
        est = EstimateSection(summary=summary, basis=ESTIMATE_VIEW["basis"],
                              facts=g["estimate_facts"],
                              uncertainty=[ESTIMATE_UNCERTAINTY] + notes.estimate_notes)
    limits = list(notes.limits)
    if est and LIMITS[5] not in limits:
        limits.append(LIMITS[5])
    unknowns = list(UNKNOWNS) if notes.unknowns or ans.answer_type == "shortlist" else []
    return ChatAnswer(
        answer_type=ans.answer_type, headline=ans.headline, premise_check=ans.premise_check,
        data=DataSection(summary=ans.data.summary, facts=g["data_facts"],
                         sources=list(dict.fromkeys(f.source for f in g["data_facts"]))),
        estimate=est,
        assumptions=merge_assumptions(ans.assumptions, notes.assumptions),
        limits=limits, unknowns=unknowns, data_coverage=_coverage(toolbox),
        hub_note=_hub_note(toolbox), follow_ups=g.get("follow_ups", ans.follow_ups)[:3])


_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "and", "for", "with", "that", "this", "are", "was", "from", "our", "its", "not",
         "all", "any", "one", "has", "have", "which", "per", "than", "into", "only"}
_PLACE_CHOICE = re.compile(r"\b(refers? to|read as|interpret\w*|taken as|understood as|"
                           r"means?)\b", re.I)
_READ_AS = re.compile(r"'[^']+' read as ([^,]+), ([A-Z]{2})\b")


def _place_choices(code: list[str]) -> list[re.Pattern]:
    """From code's "'X' read as City, ST ..." notes: the city followed by its state, as the
    abbreviation (dots allowed: D.C.) or the full name."""
    out = []
    for c in code:
        m = _READ_AS.match(c)
        if m:
            city, abbr = m.group(1), m.group(2)
            state = STATES.get(abbr, (abbr, ""))[0]
            # the abbreviation in capitals only: "Portland or Seattle" is not "Portland, OR"
            out.append(re.compile(rf"(?i:\b{re.escape(city)})[\s,]+(?:{abbr[0]}\.?{abbr[1]}\b\.?|"
                                  rf"(?i:{re.escape(state)})\b)"))
    return out


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if len(w) > 2 and w not in _STOP}


def merge_assumptions(model: list[str], code: list[str]) -> list[str]:
    """Code's assumptions are kept as written. One of the model's is dropped when it repeats
    one of them (most of its words are in it), or restates a place choice that code already
    noted ("Springfield refers to Springfield, MO" next to "'Springfield' read as ...").
    Naming the city is not enough: "We assume the Denver station represents the hub" stays."""
    code = list(dict.fromkeys(code))
    code_words = [_words(c) for c in code]
    chosen = _place_choices(code)
    kept = []
    for a in dict.fromkeys(model):
        w = _words(a)
        if not w or any(len(w & cw) >= 0.6 * len(w) for cw in code_words):
            continue
        if _PLACE_CHOICE.search(a) and any(p.search(a) for p in chosen):
            continue
        kept.append(a)
    return kept + code


def fallback_answer(toolbox, reason: str) -> ChatAnswer:
    """Built by code from the facts when the model's answer can't be checked."""
    # main facts first (a trend's averages before its years), and only those in the text
    facts = sorted(toolbox.facts.facts.values(), key=lambda f: not f.main)
    data = [f for f in facts if f.view == "data"][:12]
    est = [f for f in facts if f.view == "estimate"][:8]
    said = [f for f in data if f.main][:5] or data[:5]
    kind = TOOL_TO_TYPE.get(toolbox.used[-1], "explanation") if toolbox.used else "clarify"
    notes = toolbox.notes
    return ChatAnswer(
        answer_type=kind,
        headline=("The answer could not be checked against the data, so here are the figures "
                  "the tools returned." if data else
                  "I could not answer this from the data. Try naming a US city, state or hub."),
        data=DataSection(summary="; ".join(_fmt(f) for f in said) or "No data was returned.",
                         facts=data, sources=list(dict.fromkeys(f.source for f in data))),
        estimate=(EstimateSection(summary="Our estimate: " + "; ".join(_fmt(f) for f in est[:3]),
                                  basis=ESTIMATE_VIEW["basis"], facts=est,
                                  uncertainty=[ESTIMATE_UNCERTAINTY] + notes.estimate_notes)
                  if est else None),
        assumptions=list(notes.assumptions), limits=list(notes.limits),
        unknowns=list(UNKNOWNS) if notes.unknowns else [],
        data_coverage=_coverage(toolbox), hub_note=_hub_note(toolbox))


async def _no_emit(kind: str, **data) -> None:
    return None


async def _run_calls(toolbox, content: dict, seen: dict, traces: list,
                     emit=_no_emit) -> tuple[list, bool, bool]:
    """Run every function call in a model turn. Returns (functionResponse parts, any calls,
    any repeated call). A repeated call gets its earlier result and is not run again."""
    calls = [p["functionCall"] for p in content.get("parts", []) if "functionCall" in p]
    parts, repeated = [], False
    for c in calls:
        key = c["name"] + json.dumps(c.get("args") or {}, sort_keys=True)
        if key in seen:
            result, repeated = seen[key], True
        else:
            await emit("tool_start", name=c["name"], args=c.get("args") or {})
            result, trace = await toolbox.run(c["name"], c.get("args") or {})
            seen[key] = result
            traces.append(trace)
            await emit("tool_done", **trace.model_dump())
        resp = {"name": c["name"], "response": result}
        if c.get("id"):
            resp["id"] = c["id"]
        parts.append({"functionResponse": resp})
    return parts, bool(calls), repeated


async def run_turn(llm, toolbox, question: str, history: list[dict], today,
                   last_obs_date: str | None, context: str = "", emit=None) -> dict:
    """One question: a tools round, then straight to the final answer in the schema. Only if
    that answer says needs_more_data are the tools offered again (up to MAX_TOOL_ROUNDS).
    Then the number check, one repair, and a code-built fallback.
    Returns {answer: ChatAnswer, grounding: Grounding, traces, guard, timings_ms}.

    emit(kind, **data), if given, is told each step as it happens (for the streaming API):
    status, tool_start, tool_done, and facts (all facts and charts so far, from code) after
    every tools round. The answer itself is never emitted here, only after the checks."""
    emit = emit or _no_emit
    t0 = time.perf_counter()
    system = prompt.system_prompt(today, last_obs_date)
    user_text = question if not context else f"{context}\n\nQuestion: {question}"
    contents = list(history) + [{"role": "user", "parts": [{"text": user_text}]}]
    decls = tool_declarations()
    schema = AgentAnswer.model_json_schema()
    seen: dict[str, dict] = {}
    traces: list = []
    rounds, guard, more_data_asked = 0, None, []

    async def tools_round(thinking) -> list:
        """One model turn with the tools; returns the parts for the next user turn."""
        nonlocal rounds, guard
        content = await llm.generate(system, contents, tools=decls, thinking=thinking)
        contents.append(content)
        parts, called, repeated = await _run_calls(toolbox, content, seen, traces, emit)
        if called:
            rounds += 1
            toolbox.finish_charts()
            await emit("facts", facts=[f.model_dump() for f in toolbox.facts.facts.values()],
                       charts=[c.model_dump() for c in toolbox.facts.charts],
                       hub_note=_hub_note(toolbox))
        if repeated:
            guard = "repeated call"
        return parts, called, repeated

    await emit("status", stage="planning")
    parts, called, repeated = await tools_round(FIRST_ROUND_THINKING)
    tools_open = not repeated  # even with no call yet, the final answer may ask for data
    answer, g, problems, repaired, text = None, None, [], False, prompt.FINAL_TURN
    repair_reasons: list[str] = []
    data_short = False  # the model still wanted data when no more tools were allowed
    while True:
        if not tools_open or rounds >= MAX_TOOL_ROUNDS:
            text = prompt.FINAL_TURN_LAST if text == prompt.FINAL_TURN else text
        contents.append({"role": "user", "parts": parts + [{"text": text}]})
        await emit("status", stage="repairing" if repaired else "writing")
        try:
            content = await llm.generate(system, contents, schema=schema, thinking=FINAL_THINKING)
        except GeminiError as e:
            if not toolbox.facts.facts:
                raise  # nothing gathered: the API answers 503
            answer, problems = None, [f"the model did not answer ({str(e)[:120]})"]
            break
        contents.append(content)
        try:
            answer = AgentAnswer.model_validate_json(_text(content))
        except ValidationError as e:
            answer, problems = None, [f"the JSON does not match the schema: {_schema_errors(e)}"]
        if (answer is not None and answer.needs_more_data and tools_open
                and rounds < MAX_TOOL_ROUNDS):
            more_data_asked.append(answer.missing or "")
            contents.append({"role": "user", "parts": [{"text": prompt.more_data_turn(
                answer.missing)}]})
            await emit("status", stage="more_data")
            try:
                parts, called, repeated = await tools_round(LATER_ROUND_THINKING)
            except GeminiError:
                parts, called, repeated = [], False, False
                guard = "model error"
            tools_open = called and not repeated
            text = prompt.FINAL_TURN
            continue
        if answer is not None:
            g = grounding.check(answer, toolbox.facts.facts, question, toolbox.allowed_numbers)
            problems = list(g["repair"])
            if answer.needs_more_data:  # tools closed: its fields were written as "not shown"
                problems.append(prompt.NO_MORE_TOOLS)
                data_short = True
        if not problems or repaired:
            break
        repaired, parts, text = True, [], prompt.repair_turn(problems)
        tools_open = False  # a repair fixes the answer; it does not fetch more data
        repair_reasons = list(problems)

    if answer is not None and not problems:
        chat = build_answer(answer, g, toolbox)
        if data_short:  # set by code, in code's words: the model's 'missing' is unchecked
            cov = chat.data_coverage or DataCoverage(level="poor")
            cov.level = "poor"
            cov.reasons.append(DATA_SHORT_REASON)
            chat.data_coverage = cov
        ground = Grounding(ok=True, dropped_fact_ids=g["dropped"], moved=g["moved"],
                           problems=g["fixes"], repaired=repaired,
                           repair_reasons=repair_reasons)
    else:
        if answer is not None:  # in the Worker log, so a rejected answer can be read later
            print("answer rejected: " + json.dumps({
                "problems": problems, "headline": answer.headline,
                "data": answer.data.summary,
                "estimate": answer.estimate.summary if answer.estimate else None}))
        chat = fallback_answer(toolbox, "the model's answer did not pass the checks: "
                               + "; ".join(problems)[:300])
        ground = Grounding(ok=False, unmatched_numbers=(g or {}).get("unmatched", []),
                           dropped_fact_ids=(g or {}).get("dropped", []), problems=problems,
                           repaired=repaired, repair_reasons=repair_reasons, fallback=True)
    t_end = time.perf_counter()
    return {"answer": chat, "grounding": ground, "traces": traces, "guard": guard,
            "more_data": more_data_asked,
            "timings_ms": {"total": int((t_end - t0) * 1000), "rounds": rounds,
                           "model_calls": llm.calls, "model_ms": llm.ms,
                           "tools_ms": sum(t.ms for t in traces)}}
