"""Checks on Gemini's final answer, all deterministic. Pure functions, no I/O.

- Cited fact ids are resolved; unknown ids are dropped; a fact cited in the wrong block moves
  to the block of its own view, so an estimate can never be shown as data.
- Every number in the text must match a fact from this turn at the rounding shown, or be a
  year, a number from the user's question, or one of our own settings.
- The estimate summary must say "our estimate"; removed terms are not allowed.
"""

import re

from app.agent.models import AgentAnswer, Fact
from app.core.assumptions import (HAZARDS, HEAVY_SNOW_MM, LOW_COVERAGE, SHORTLIST_SIZE,
                                  SNOW_THRESHOLDS_MM, WORTH_A_LOOK_MIN_GAP)
from app.core.weather import METRICS

# 2025-01-01, 2025-01, 1/2/2025: dates, stripped before numbers are read
_DATE = re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")
# a number not glued to letters or digits: skips station ids (USW00003017) and ordinals (3rd)
_NUM = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?![\w])")
# Matched only as the old metric names, not the word "disruption" in general.
REMOVED_TERMS = ("disruption days", "disruption-days", "days of disruption", "p_affected",
                 "days_down", "chance the hub is hit", "probability the hub is hit",
                 "chance of being hit")


# Only these two FEMA hazards are counted in event-days; the others are events, snow is days.
EVENT_DAY_HAZARDS = {"ice storm", "inland flood"}
_HAZARD = re.compile(r"\b(ice[- ]storms?|inland[- ]flood(?:s|ing)?|coastal[- ]flood(?:s|ing)?|"
                     r"hail(?:storms?)?|strong[- ]winds?|winds?|tornado(?:e?s)?|hurricanes?|"
                     r"heavy[- ]snow|snow(?:fall)?)\b")
_EVENT_DAYS = re.compile(r"\bevent[- ]days?\b")
_CLAUSE_END = re.compile(r"[,;:]|\.(?=\s|$)")


def _hazard_name(token: str) -> str:
    t = token.replace("-", " ")
    for prefix, name in (("ice storm", "ice storm"), ("inland flood", "inland flood"),
                         ("coastal flood", "coastal flood"), ("hail", "hail"),
                         ("tornado", "tornado"), ("hurricane", "hurricane")):
        if t.startswith(prefix):
            return name
    return "strong wind" if "wind" in t else "heavy snow"


# "event-days per year of inland flood": the unit points forward to its hazard
_POINTS_FORWARD = re.compile(r"^\s*(?:/\s*(?:yr|year)|per year|a year|each year|annually)?"
                             r"\s*(?:of|from|for)\s+(?:the\s+)?$")


def unit_problems(text: str) -> list[str]:
    """'event-days' tied to a hazard counted in events (e.g. 'hail at 8.92 event-days'). Each
    use is matched to its hazard in the same clause: the one it points to ("event-days of
    inland flood"), else the nearest one before it, else the first one after it."""
    t, out = (text or "").lower(), []
    for m in _EVENT_DAYS.finditer(t):
        start = max((b.end() for b in _CLAUSE_END.finditer(t, 0, m.start())), default=0)
        nxt = _CLAUSE_END.search(t, m.end())
        end = nxt.start() if nxt else len(t)
        before = list(_HAZARD.finditer(t, start, m.start()))
        after = _HAZARD.search(t, m.end(), end)
        if after and _POINTS_FORWARD.match(t[m.end():after.start()]):
            h = after
        else:
            h = before[-1] if before else after
        if h and _hazard_name(h.group(0)) not in EVENT_DAY_HAZARDS:
            name = _hazard_name(h.group(0))
            msg = (f"{name} is counted in {'days' if name == 'heavy snow' else 'events'}, not "
                   "event-days (only ice storm and inland flood are event-days)")
            if msg not in out:
                out.append(msg)
    return out


def settings_numbers() -> set[float]:
    """Numbers from our own config that an answer may quote."""
    s = {HEAVY_SNOW_MM, HEAVY_SNOW_MM / 10, LOW_COVERAGE * 100, SHORTLIST_SIZE,
         WORTH_A_LOOK_MIN_GAP, 30}
    for mm in SNOW_THRESHOLDS_MM:
        s |= {mm, mm / 10}
    for h in HAZARDS:
        s.add(h.weight)
        if h.record_years:
            s.add(h.record_years)
    s |= {10, 74, 4, 1}  # 10 years of snow, Pacific hurricane record, 4 in, 1 in
    for m in METRICS.values():
        s.add(m.threshold)
    s |= {25.4, 35, 95, 20.1, 45, 32, 0}  # the same thresholds in the other unit
    return {float(x) for x in s}


def numbers_in(text: str) -> list[tuple[str, float, int]]:
    """(token, value, decimals) for every number in the text."""
    text = _DATE.sub(" ", text or "")
    out = []
    for m in _NUM.finditer(text):
        whole, frac = m.group(1).replace(",", ""), m.group(2) or ""
        out.append((m.group(0), float(whole + frac), len(frac) - 1 if frac else 0))
    return out


def _matches(x: float, decimals: int, allowed: set[float]) -> bool:
    tol = 0.5 * 10 ** (-decimals) + 1e-9
    return any(abs(x - v) <= tol for v in allowed)


def allowed_numbers(facts: dict[str, Fact], question: str,
                    extra: set[float] = frozenset()) -> set[float]:
    allowed = {f.value for f in facts.values() if f.value is not None} | set(extra)
    # numbers in a fact's own unit, e.g. the 31 in "rank of 31" (30 hubs + a non-hub place)
    allowed |= {v for f in facts.values() for _, v, _ in numbers_in(f.unit)}
    allowed |= settings_numbers()
    allowed |= {v for _, v, _ in numbers_in(question)}
    allowed |= {float(y) for y in range(1950, 2031)}
    return allowed


def check(answer: AgentAnswer, facts: dict[str, Fact], question: str,
          extra: set[float] = frozenset()) -> dict:
    """Resolve citations and check the text. Returns the facts for each block and the
    problems found (an empty 'repair' list means the answer can be shown as checked)."""
    data_ids = list(dict.fromkeys(answer.data.fact_ids))
    est_ids = list(dict.fromkeys(answer.estimate.fact_ids)) if answer.estimate else []
    dropped = [i for i in data_ids + est_ids if i not in facts]
    data_facts, est_facts, moved = [], [], []
    for i in data_ids + est_ids:
        if i not in facts:
            continue
        f = facts[i]
        target = data_facts if f.view == "data" else est_facts
        if (f.view == "data") != (i in data_ids):
            moved.append(i)
        if f not in target:
            target.append(f)

    allowed = allowed_numbers(facts, question, extra)
    texts = [answer.headline, answer.premise_check or "", answer.data.summary,
             answer.estimate.summary if answer.estimate else ""] + answer.assumptions
    unmatched = []
    for t in texts:
        for token, value, dec in numbers_in(t):
            if not _matches(value, dec, allowed) and token not in unmatched:
                unmatched.append(token)

    repair = []
    if unmatched:
        repair.append("these numbers match no tool result in this turn: " + ", ".join(unmatched)
                      + ". Use only numbers from the tool results above, or remove them")
    units = [p for t in texts for p in unit_problems(t)]
    if units:
        repair.append("wrong units: " + "; ".join(dict.fromkeys(units)))
    lowered = " ".join(texts).lower()
    bad_terms = [t for t in REMOVED_TERMS if t in lowered]
    if bad_terms:
        repair.append("do not use these terms: " + ", ".join(bad_terms)
                      + ". The score counts hazard events; our estimate weights them")
    if answer.estimate is None and est_facts:
        repair.append("you cited estimate facts but gave no estimate block")
    fixes = []
    if answer.estimate and "our estimate" not in answer.estimate.summary.lower():
        fixes.append("estimate summary labelled 'Our estimate' by code")
    return {"data_facts": data_facts, "estimate_facts": est_facts, "dropped": dropped,
            "moved": moved, "unmatched": unmatched, "repair": repair, "fixes": fixes}
