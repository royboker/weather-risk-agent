"""One question, end to end: tools phase -> guard -> final answer in the schema -> checks ->
one repair -> code-built fallback. The model client and the toolbox are passed in, so this
module runs in tests without the Workers runtime."""

import json
import time

from pydantic import ValidationError

from app.agent import grounding, prompt
from app.agent.gemini import GeminiError
from app.agent.models import (AgentAnswer, ChatAnswer, DataSection, EstimateSection, Fact,
                              Grounding, Uncertainty, tool_declarations)
from app.core.assumptions import ESTIMATE_VIEW, LIMITS, UNKNOWNS

MAX_ROUNDS = 6
# Thinking budgets (tokens). Choosing tools keeps the model's default. Writing the JSON from
# tool results needs little reasoning: at the default level the final call took ~20 s (1,251
# thinking tokens); thinkingLevel "low" is not a cap (one shortlist answer still used 4,140).
# Later tool rounds only decide whether more data is needed (the prompt asks for DONE).
FINAL_THINKING = 1024
LATER_ROUND_THINKING = 256
TOOL_TO_TYPE = {"rank_hubs": "ranking", "place_score": "explanation",
                "compare_places": "comparison", "weather_stat": "weather_stat",
                "area_hazard": "area", "investment_shortlist": "shortlist",
                "disaster_history": "disasters", "describe_method": "method"}


def _text(content: dict) -> str:
    return "".join(p.get("text", "") for p in content.get("parts", []) if not p.get("thought"))


def _schema_errors(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}"
                     for err in e.errors()[:6])


def _uncertainty(notes) -> Uncertainty:
    reasons = list(notes.uncertainty)
    level = "high" if notes.high else ("medium" if reasons else "low")
    return Uncertainty(level=level, reasons=reasons)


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
                              facts=g["estimate_facts"])
    limits = list(notes.limits)
    if est and LIMITS[5] not in limits:
        limits.append(LIMITS[5])
    unknowns = list(UNKNOWNS) if notes.unknowns or ans.answer_type == "shortlist" else []
    return ChatAnswer(
        answer_type=ans.answer_type, headline=ans.headline, premise_check=ans.premise_check,
        data=DataSection(summary=ans.data.summary, facts=g["data_facts"],
                         sources=list(dict.fromkeys(f.source for f in g["data_facts"]))),
        estimate=est,
        assumptions=list(dict.fromkeys(ans.assumptions + notes.assumptions)),
        limits=limits, unknowns=unknowns, uncertainty=_uncertainty(notes),
        follow_ups=ans.follow_ups[:3])


def fallback_answer(toolbox, reason: str) -> ChatAnswer:
    """Built by code from the facts when the model's answer can't be checked."""
    facts = list(toolbox.facts.facts.values())
    data = [f for f in facts if f.view == "data"][:12]
    est = [f for f in facts if f.view == "estimate"][:8]
    kind = TOOL_TO_TYPE.get(toolbox.used[-1], "explanation") if toolbox.used else "clarify"
    notes = toolbox.notes
    return ChatAnswer(
        answer_type=kind,
        headline=("The answer could not be checked against the data, so here are the figures "
                  "the tools returned." if data else
                  "I could not answer this from the data. Try naming a US city, state or hub."),
        data=DataSection(summary="; ".join(_fmt(f) for f in data) or "No data was returned.",
                         facts=data, sources=list(dict.fromkeys(f.source for f in data))),
        estimate=(EstimateSection(summary="Our estimate: " + "; ".join(_fmt(f) for f in est),
                                  basis=ESTIMATE_VIEW["basis"], facts=est) if est else None),
        assumptions=list(notes.assumptions), limits=list(notes.limits),
        unknowns=list(UNKNOWNS) if notes.unknowns else [],
        uncertainty=Uncertainty(level="high", reasons=[reason] + list(notes.uncertainty)))


async def run_turn(llm, toolbox, question: str, history: list[dict], today,
                   last_obs_date: str | None, context: str = "") -> dict:
    """Returns {answer: ChatAnswer, grounding: Grounding, traces, timings_ms}."""
    t0 = time.perf_counter()
    system = prompt.system_prompt(today, last_obs_date)
    user_text = question if not context else f"{context}\n\nQuestion: {question}"
    contents = list(history) + [{"role": "user", "parts": [{"text": user_text}]}]
    decls = tool_declarations()
    seen: dict[str, dict] = {}
    traces, rounds, guard = [], 0, None

    for rounds in range(1, MAX_ROUNDS + 1):
        try:
            content = await llm.generate(system, contents, tools=decls,
                                         thinking=LATER_ROUND_THINKING if rounds > 1 else None)
        except GeminiError:
            if not traces:
                raise  # nothing gathered yet: the API answers 503
            guard = "model error"  # keep the facts gathered so far
            break
        contents.append(content)
        calls = [p["functionCall"] for p in content.get("parts", []) if "functionCall" in p]
        if not calls:
            break
        parts, repeated = [], False
        for c in calls:
            key = c["name"] + json.dumps(c.get("args") or {}, sort_keys=True)
            if key in seen:
                result, repeated = seen[key], True
            else:
                result, trace = await toolbox.run(c["name"], c.get("args") or {})
                seen[key] = result
                traces.append(trace)
            resp = {"name": c["name"], "response": result}
            if c.get("id"):
                resp["id"] = c["id"]
            parts.append({"functionResponse": resp})
        contents.append({"role": "user", "parts": parts})
        if repeated:
            guard = "repeated call"
            break
    else:
        guard = "round limit"
    t_tools = time.perf_counter()

    contents.append({"role": "user", "parts": [{"text": prompt.FINAL_TURN}]})
    schema = AgentAnswer.model_json_schema()
    facts = toolbox.facts.facts
    answer, g, problems, repaired = None, None, [], False
    for attempt in range(2):
        try:
            content = await llm.generate(system, contents, schema=schema,
                                         thinking=FINAL_THINKING)
        except GeminiError as e:
            if not facts:
                raise
            answer, problems = None, [f"the model did not answer ({str(e)[:120]})"]
            break
        try:
            answer = AgentAnswer.model_validate_json(_text(content))
            g = grounding.check(answer, facts, question, toolbox.allowed_numbers)
            problems = g["repair"]
        except ValidationError as e:
            answer, problems = None, [f"the JSON does not match the schema: {_schema_errors(e)}"]
        if not problems:
            break
        if attempt == 0:
            repaired = True
            contents.append(content)
            contents.append({"role": "user", "parts": [{"text": prompt.repair_turn(problems)}]})

    if answer is not None and not problems:
        chat = build_answer(answer, g, toolbox)
        ground = Grounding(ok=True, dropped_fact_ids=g["dropped"], moved=g["moved"],
                           problems=g["fixes"], repaired=repaired)
    else:
        chat = fallback_answer(toolbox, "the model's answer did not pass the checks: "
                               + "; ".join(problems)[:300])
        ground = Grounding(ok=False, unmatched_numbers=(g or {}).get("unmatched", []),
                           dropped_fact_ids=(g or {}).get("dropped", []), problems=problems,
                           repaired=repaired, fallback=True)
    t_end = time.perf_counter()
    return {"answer": chat, "grounding": ground, "traces": traces, "guard": guard,
            "timings_ms": {"tools_phase": int((t_tools - t0) * 1000),
                           "final_phase": int((t_end - t_tools) * 1000),
                           "total": int((t_end - t0) * 1000), "rounds": rounds,
                           "model_calls": llm.calls, "model_ms": llm.ms}}
