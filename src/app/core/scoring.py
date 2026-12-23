"""Deterministic hub scoring in two views. Pure functions, no I/O.

  data      hazard events per year in the hub's area, plain sum (published counts only)
  estimate  the same counts x our severity weight per hazard (heavy snow day = 1); an estimate

Inputs per location:
  nri:  {hazard: {'afreq': float|None, 'status': str}} for its county (FEMA NRI)
  snow: {'days_with_value': int, 'heavy': {threshold_mm: count}} for its station over
        SCORE_START..SCORE_END, or None when it has no station

Empty is not zero:
  - FEMA 'not_applicable' with no frequency -> 0, labelled n/a (FEMA: cannot occur there)
  - any other missing FEMA frequency, or a station with no snowfall values -> unknown: left
    out of both sums, and the result is marked incomplete, never filled with 0
  - incomplete results are never ranked against complete ones
"""

from app.core.assumptions import (BY_HAZARD, DATA_VIEW, ESTIMATE_VIEW, EXCLUDED, FEMA_COUNTING,
                                  GROUPS, HAZARDS, HEAVY_SNOW_MM, LIMITS, LOW_COVERAGE, SCORE_END,
                                  SCORE_START, SHORTLIST_SIZE, SNOW_THRESHOLDS_MM, UNKNOWNS,
                                  WORTH_A_LOOK_MIN_GAP, Hazard)

WINDOW_DAYS = (SCORE_END - SCORE_START).days + 1
VIEWS = {"data": "events_per_year", "estimate": "weighted_per_year"}


def _frequency(h: Hazard, nri: dict | None, snow: dict | None, snow_mm: int) -> dict:
    """Yearly count for one hazard plus how far to trust it."""
    if h.hazard == "SNOW":
        if snow is None:
            return {"events_per_year": None, "status": "unknown",
                    "note": "no NOAA station for this place"}
        n = snow.get("days_with_value") or 0
        if n == 0:
            return {"events_per_year": None, "status": "unknown",
                    "note": f"station reports no snowfall values {SCORE_START.year}-{SCORE_END.year}"}
        heavy = snow.get("heavy") or {}
        if snow_mm not in heavy or heavy[snow_mm] is None:
            raise ValueError(f"snow input has no count for the {snow_mm} mm threshold")
        cov = n / WINDOW_DAYS
        out = {"events_per_year": heavy[snow_mm] / n * 365.25, "status": "measured",
               "coverage": round(cov, 3), "heavy_days": heavy[snow_mm], "days_with_value": n,
               "threshold_mm": snow_mm}
        if cov < LOW_COVERAGE:
            out["status"] = "low_coverage"
            out["note"] = f"snowfall reported on {cov:.0%} of days; the rate uses those days only"
        return out
    row = (nri or {}).get(h.hazard)
    if row is None:
        return {"events_per_year": None, "status": "unknown",
                "note": "no FEMA NRI row for this county"}
    if row.get("afreq") is not None:
        return {"events_per_year": row["afreq"], "status": row.get("status") or "rated"}
    if row.get("status") == "not_applicable":
        return {"events_per_year": 0.0, "status": "not_applicable",
                "note": "FEMA: hazard not applicable here"}
    return {"events_per_year": None, "status": "unknown",
            "note": f"FEMA gives no frequency ({row.get('status')})"}


def score(nri: dict | None, snow: dict | None, hazards: tuple[str, ...] | None = None,
          weights: dict[str, float] | None = None, snow_mm: int = HEAVY_SNOW_MM) -> dict:
    """Both views for one place, with every component visible and kept apart.

    hazards: limit to these hazard codes (see group_hazards); default all.
    weights: override estimate weights for some hazards (the sensitivity run uses this);
             the data view never uses weights.
    """
    data_parts, est_parts, unknown = [], [], []
    data_total = est_total = 0.0
    for h in HAZARDS:
        if hazards is not None and h.hazard not in hazards:
            continue
        f = _frequency(h, nri, snow, snow_mm)
        w = (weights or {}).get(h.hazard, h.weight)
        freq = f["events_per_year"]
        if freq is None:
            unknown.append(h.hazard)
        else:
            data_total += freq
            est_total += freq * w
            f["events_per_year"] = round(freq, 4)
        data_parts.append({"hazard": h.hazard, "name": h.name, "group": h.group,
                           "source": h.source, "unit": h.unit, "record": h.record,
                           "record_years": h.record_years, **f})
        est_parts.append({"hazard": h.hazard, "name": h.name, "weight": round(w, 4),
                          "weighted_per_year": None if freq is None else round(freq * w, 3),
                          "weight_note": h.weight_note})
    return {"complete": not unknown, "unknown": unknown,
            "low_coverage": [c["hazard"] for c in data_parts if c["status"] == "low_coverage"],
            "data": {**DATA_VIEW, "events_per_year": round(data_total, 3),
                     "components": data_parts},
            "estimate": {**ESTIMATE_VIEW, "weighted_per_year": round(est_total, 3),
                         "components": est_parts}}


def total(result: dict, view: str = "data") -> float:
    if view not in VIEWS:
        raise ValueError(f"unknown view '{view}'; use data or estimate")
    return result[view][VIEWS[view]]


def drivers(result: dict, view: str = "data", n: int = 3) -> list[dict]:
    """Largest contributors in one view, for explanations."""
    key = VIEWS[view]
    parts = sorted((c for c in result[view]["components"] if c[key]), key=lambda c: -c[key])
    return [{"hazard": c["hazard"], "name": c["name"], key: c[key]} for c in parts[:n]]


def place(value: float, others: list[float]) -> int:
    """Shared rank for ties: 1 + how many totals are strictly higher (0, 0, 0 all rank alike)."""
    return 1 + sum(1 for v in others if v > value)


def rank(scores: dict[str, dict], view: str = "data") -> dict:
    """Complete results ordered highest first in one view (ids only order the listing of
    ties) with their shared ranks; incomplete ones kept apart, because their sum leaves a
    hazard out and would rank too low."""
    complete = [k for k in scores if scores[k]["complete"]]
    ranked = sorted(complete, key=lambda k: (-total(scores[k], view), k))
    values = [total(scores[k], view) for k in complete]
    return {"ranked": ranked,
            "positions": {k: place(total(scores[k], view), values) for k in ranked},
            "incomplete": sorted(k for k in scores if k not in complete)}


def _positions(inputs: dict, hazards, view: str, **kw) -> dict[str, int]:
    s = {k: score(nri, snow, hazards=hazards, **kw) for k, (nri, snow) in inputs.items()}
    return rank(s, view)["positions"]


def sensitivity(inputs: dict[str, tuple[dict | None, dict | None]],
                hazards: tuple[str, ...] | None = None) -> dict:
    """How each view's ranking moves.

    data:     only the heavy-snow threshold is a choice, so it is tested at the other
              thresholds; no weights exist to vary.
    estimate: each weight halved and doubled, one at a time (best/worst rank comes from these
              runs only), and, reported separately, the other snow thresholds.
    """
    scored = [h for h in HAZARDS if hazards is None or h.hazard in hazards]
    has_snow = any(h.hazard == "SNOW" for h in scored)
    out = {}
    for view in VIEWS:
        base = _positions(inputs, hazards, view)
        thresholds = ({f"snow >= {mm / 10:g} cm": _positions(inputs, hazards, view, snow_mm=mm)
                       for mm in SNOW_THRESHOLDS_MM if mm != HEAVY_SNOW_MM} if has_snow else {})
        entry = {"threshold_runs": thresholds}
        weight_runs = {}
        if view == "estimate":
            weight_runs = {f"{h.hazard} x{m:g}": _positions(inputs, hazards, view,
                                                            weights={h.hazard: h.weight * m})
                           for h in scored for m in (0.5, 2.0)}
            doubled = _positions(inputs, hazards, view,
                                 weights={h.hazard: h.weight * 2 for h in HAZARDS})
            entry.update(weight_runs=weight_runs, all_doubled_same_ranking=doubled == base)
        per_hub = {}
        for k, r in base.items():
            p = {"rank": r, "snow_threshold_ranks": {n: run[k] for n, run in thresholds.items()}}
            if view == "estimate":
                p["best"] = min([r] + [run[k] for run in weight_runs.values()])
                p["worst"] = max([r] + [run[k] for run in weight_runs.values()])
            per_hub[k] = p
        out[view] = {"per_hub": per_hub, **entry}
    return out


def pick_shortlist(data_pos: dict[str, int], est_pos: dict[str, int],
                   n: int = SHORTLIST_SIZE, min_gap: int = WORTH_A_LOOK_MIN_GAP) -> dict:
    """The data leads: the shortlist is every hub with data rank <= n (ties at the cut are
    kept). 'Worth a look' comes from our estimate: hubs outside the shortlist that the estimate
    ranks in its own top n and at least min_gap places above their data rank."""
    picks = sorted((k for k, r in data_pos.items() if r <= n), key=lambda k: (data_pos[k], k))
    worth = sorted((k for k, r in est_pos.items()
                    if k not in picks and r <= n and data_pos.get(k, 10**6) - r >= min_gap),
                   key=lambda k: (est_pos[k], k))
    return {"shortlist": picks, "worth_a_look": worth}


def group_hazards(groups: str | list[str] | tuple[str, ...] | None) -> tuple[str, ...] | None:
    """'winter', ['hurricane', 'flood'], 'hurricane,flood' or None/'all' -> hazard codes."""
    if groups is None:
        return None
    names = groups.split(",") if isinstance(groups, str) else list(groups)
    names = [g.strip().lower() for g in names if g.strip()]
    if not names or "all" in names:
        return None
    bad = [g for g in names if g not in GROUPS]
    if bad:
        raise ValueError(f"unknown hazard group {bad}; use {sorted(GROUPS)} or all")
    return tuple(h for g in GROUPS for h in GROUPS[g] if g in names)


def method() -> dict:
    """The full method, data first, then the estimate, then limits and unknowns."""
    return {
        "window": f"{SCORE_START.isoformat()}..{SCORE_END.isoformat()} (complete years)",
        "heavy_snow_threshold_mm": HEAVY_SNOW_MM,
        "groups": {g: list(h) for g, h in GROUPS.items()},
        "data": {**DATA_VIEW, "formula": "sum of yearly counts over hazards, no weights",
                 "hazards": [{"hazard": h.hazard, "name": h.name, "group": h.group,
                              "source": h.source, "unit": h.unit, "record": h.record,
                              "record_years": h.record_years,
                              **({"how_fema_counts": FEMA_COUNTING[h.hazard]}
                                 if h.hazard in FEMA_COUNTING else {})}
                             for h in HAZARDS]},
        "estimate": {**ESTIMATE_VIEW, "formula": "sum over hazards of yearly count x weight",
                     "weights": [{"hazard": h.hazard, "name": h.name, "weight": h.weight,
                                  "weight_note": h.weight_note} for h in HAZARDS]},
        "excluded": EXCLUDED,
        "limits": list(LIMITS),
        "unknowns": list(UNKNOWNS),
    }


__all__ = ["score", "total", "drivers", "place", "rank", "sensitivity", "pick_shortlist",
           "group_hazards", "method", "BY_HAZARD", "VIEWS"]
