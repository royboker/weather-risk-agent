"""The agent's tools. Each one validates its input with Pydantic, runs deterministic code (the
Stage 1-2 services), and returns compact results whose numbers are facts with ids. Any
failure comes back to Gemini as a tool error, never as a 500."""

import json
import time
import traceback
from datetime import date, timedelta

from pydantic import ValidationError

from app.agent import models as M
from app.agent import grounding
from app.agent.facts import FactBook, display
from app.core.assumptions import LOW_COVERAGE
from app.core.geo import normalize_name
from app.core import areas, compare, scoring, weather
from app.core.assumptions import (BY_HAZARD, GROUPS, LIMITS, SCORE_END, SCORE_START,
                                  SHORTLIST_SIZE, UNKNOWNS)
from app.services import scores

WINDOW = f"{SCORE_START.isoformat()}..{SCORE_END.isoformat()}"
FEMA = "FEMA National Risk Index (Dec 2025)"
EST_SOURCE = "Our estimate: FEMA and NOAA counts multiplied by our severity weights"
SUM_SOURCE = "FEMA National Risk Index (county) + NOAA station heavy-snow days, summed by code"
FEMA_SUM_SOURCE = "FEMA National Risk Index (county), summed by code"
FEMA_PERIODS = "FEMA period of record per hazard"


def _sum(hazards) -> tuple[str, str]:
    """(source, period) for a total: snow comes from NOAA over the scoring window, the FEMA
    hazards over their own periods of record."""
    if hazards is None or "SNOW" in hazards:
        return SUM_SOURCE, f"snow {WINDOW}; FEMA hazards over their periods of record"
    return FEMA_SUM_SOURCE, FEMA_PERIODS
DISASTER_LIMIT = ("Disaster declarations count only events large enough for a federal "
                  "declaration in the county: evidence of past impact, not a frequency. One "
                  "storm can have both an emergency and a major disaster declaration, so "
                  "declarations can outnumber storms.")
TREND_LIMITS = (
    "Ten years is a short record: one heavy winter moves a five-year average a lot, so a "
    "change between the two halves is not proof of a trend.",
    "FEMA's frequencies are long-run averages with no yearly values, so only the NOAA "
    "weather can be followed year by year.",
)
UNSCORED_LIMIT = ("Heat waves and wildfires are not in the score: heat rarely closes a hub, and "
                  "FEMA's wildfire figure is a yearly burn chance, not a count of events. Ask "
                  "about them to see FEMA's numbers.")
UNSCORED_NOTE = {"HWAV": "not in the score: heat rarely closes a hub",
                 "WFIR": "not in the score: a yearly chance that a spot in the county burns, "
                         "not a count of events"}
POOR_COVERAGE = 0.5  # a station reporting on under half the days: poor data coverage
FOCUS_TOP = 5  # a ranking next to a named place shows the top 5 and that place, not every hub
HUB_NOTE = "Ranks are among 30 sample hubs, chosen by us because the brief has no hub list."
ESTIMATE_UNCERTAINTY = ("High: read our estimate's ranks as a range, because they move when "
                        "the weights change.")
SIZEABLE_ALTERNATIVE = 0.25  # a same-name place this share of the chosen one's size is a real doubt


# Short period labels for facts. The long record notes (core/assumptions.py) stay in
# describe_method and the docs; a short label can't be compressed into a false claim.
RECORD = {"SNOW": "2016-2025, one NOAA station", "ISTM": "FEMA record, 68 years",
          "HRCN": "FEMA period of record, varies by county",
          "IFLD": "FEMA record, 28 years", "CFLD": "FEMA model, no period of record",
          "TRND": "FEMA period of record, varies by county", "HAIL": "FEMA record, 38 years",
          "SWND": "FEMA record, 38 years"}


class ToolError(Exception):
    pass


class TurnNotes:
    """Must-say items that code adds to the answer, whatever the model writes."""

    def __init__(self):
        self.assumptions: list[str] = []
        self.limits: list[str] = []
        self.coverage_gaps: list[str] = []   # missing data: shown as "Data coverage"
        self.poor = False                      # a gap big enough to make coverage poor
        self.estimate_notes: list[str] = []    # how far our estimate moves with the weights
        self.hub_ranks = False                 # a hub rank was given: show HUB_NOTE
        self.unknowns = False
        self.places: list[dict] = []

    def add(self, bucket: list, text: str) -> None:
        if text and text not in bucket:
            bucket.append(text)

    def coverage(self, text: str, coverage: float | None) -> None:
        """A station with gaps: a reason always, and poor coverage under half the days."""
        self.add(self.coverage_gaps, text)
        if coverage is not None and coverage < POOR_COVERAGE:
            self.poor = True


def _unit(code: str) -> str:
    return {"SNOW": "days/yr", "ISTM": "event-days/yr", "IFLD": "event-days/yr"}.get(code,
                                                                                    "events/yr")


NOUN = {"events/yr": "events per year", "event-days/yr": "event-days per year",
        "days/yr": "days per year"}


def _hz(code: str) -> str:
    """A hazard with its own counting unit, so a label can't borrow a neighbour's unit:
    'hail events per year', 'inland flood event-days per year', 'heavy snow days per year'."""
    return f"{BY_HAZARD[code].name.lower()} {NOUN[_unit(code)]}"


def _by_value(bars: list[tuple]) -> list[tuple]:
    """Largest first; a bar with no data last (never drawn as zero)."""
    return sorted(bars, key=lambda b: (b[1]["value"] is None, -(b[1]["value"] or 0)))


DECLARATION_KINDS = {"DR": "major disaster", "EM": "emergency", "FM": "fire management"}


def _declared(text: str | None) -> str:
    """'EM 2021-09-02,DR 2021-09-05' -> 'emergency declared 2021-09-02, major disaster
    declared 2021-09-05' (earliest first)."""
    parts = sorted((p.split(" ", 1) for p in (text or "").split(",") if " " in p),
                   key=lambda kd: kd[1])
    return ", ".join(f"{DECLARATION_KINDS.get(k, k)} declared {d[:10]}" for k, d in parts) \
        or "declaration date unknown"


def _title(text: str) -> str:
    """FEMA titles are upper case: 'SEVERE STORMS AND FLOODING' -> 'Severe Storms and Flooding'."""
    small = {"and", "of", "the", "in", "on", "to", "a"}
    words = text.lower().split()
    return " ".join(w if i and w in small else w[:1].upper() + w[1:] for i, w in enumerate(words))


def _name(loc: dict) -> str:
    return f"{loc['city']}, {loc['state']}"


ONE_HAZARD = {"heavy_snow": "SNOW", "ice_storm": "ISTM", "hurricane": "HRCN",
              "inland_flood": "IFLD", "coastal_flood": "CFLD", "tornado": "TRND", "hail": "HAIL",
              "strong_wind": "SWND"}


def _group_label(groups) -> str:
    return "" if not groups else " (" + ", ".join(groups) + ")"


class Toolbox:
    def __init__(self, db, today: date, loader_factory, facts: FactBook | None = None):
        self.db, self.today, self.loader_factory = db, today, loader_factory
        self.facts = facts or FactBook()
        self.notes = TurnNotes()
        self._rankings: list[dict] = []     # rank_hubs results, drawn by finish_charts
        self._ranking_charts: list[str] = []
        self.used: list[str] = []
        self.allowed_numbers: set[float] = set()  # beyond facts: method text quoted by a tool

    # ---------- dispatch ----------

    async def run(self, name: str, args: dict) -> tuple[dict, M.ToolTrace]:
        t0 = time.perf_counter()
        self.facts.next_call()
        spec = M.TOOL_DESCRIPTIONS.get(name)
        error = None
        if spec is None:
            result = {"error": f"unknown tool '{name}'"}
        else:
            try:
                inp = spec[0].model_validate(args or {})
            except ValidationError as e:
                details = [f"{'.'.join(str(x) for x in err['loc']) or 'input'}: {err['msg']}"
                           for err in e.errors()]
                result = {"error": "invalid arguments", "details": details}
            else:
                try:
                    result = await getattr(self, name)(inp)
                    self.used.append(name)
                except (ToolError, ValueError) as e:
                    result = {"error": str(e)}
                except Exception as e:  # never a 500: Gemini gets the error and can say so
                    print(f"tool {name} failed: {traceback.format_exc()[-1500:]}")
                    result = {"error": f"internal error in {name} ({type(e).__name__})"}
        if "error" in result:
            error = result["error"]
        trace = M.ToolTrace(name=name, args=args or {}, ok=error is None,
                            ms=int((time.perf_counter() - t0) * 1000), error=error)
        return result, trace

    # ---------- shared helpers ----------

    async def _resolve(self, place: M.Place) -> dict:
        try:
            out = await self.loader_factory(self.db).ensure_location(place.city, place.state)
        except Exception as e:
            kind = type(e).__name__
            if kind == "LocationNotFound":
                raise ToolError(str(e)) from e
            if kind == "DataUnavailable":
                raise ToolError(f"a data source is unavailable right now: {e}") from e
            raise
        loc = out["location"]
        alts = loc.get("alternatives") or []
        if not place.state and alts:
            others = ", ".join(f"{a['city']}, {a['state']}" for a in alts[:3])
            self.notes.add(self.notes.assumptions,
                           f"'{place.city}' read as {_name(loc)}, the largest US place with that "
                           f"name (others: {others}).")
            pop = loc.get("population") or 0
            big = [a for a in alts if not pop or (a.get("population") or 0)
                   >= SIZEABLE_ALTERNATIVE * pop]
            if big:
                self.notes.add(self.notes.assumptions, f"'{place.city}' could also mean "
                               f"{big[0]['city']}, {big[0]['state']}.")
        self.notes.places.append({"id": loc["id"], "name": _name(loc),
                                  "is_hub": bool(loc.get("is_hub"))})
        return loc

    def _hub_limits(self, hazards: tuple | None) -> None:
        for i in (0, 1, 2, 3):
            self.notes.add(self.notes.limits, LIMITS[i])
        self.notes.add(self.notes.limits, UNSCORED_LIMIT)
        if hazards is None or "SNOW" in hazards:
            self.notes.add(self.notes.limits, LIMITS[4])

    def _fema_source(self, code: str, loc: dict) -> str:
        if code == "SNOW":
            return f"NOAA GHCN-Daily, station {loc.get('station_id')}"
        return f"{FEMA}, county {loc.get('county_name')}"

    def _component_facts(self, name: str, loc: dict, comps: list[dict],
                         with_chance: bool, bars: list | None = None) -> list[dict]:
        """Facts per hazard, largest first (missing last), so the first rows of the facts
        table are the hazards that matter; (hazard name, fact) pairs go to bars for charts."""
        out = []
        for c in sorted(comps, key=lambda c: (c["events_per_year"] is None,
                                              -(c["events_per_year"] or 0))):
            code = c["hazard"]
            note = c.get("note")
            if c["status"] == "low_coverage":
                self.notes.coverage(f"{name}: snow data covers {c.get('coverage', 0):.0%} of "
                                    "days.", c.get("coverage"))
            if c["events_per_year"] is None:
                self.notes.poor = True
                self.notes.add(self.notes.coverage_gaps, f"{name}: {c['name'].lower()} is not "
                               "available, so the total is incomplete.")
            out.append(self.facts.add(f"{name}: {_hz(code)}", c["events_per_year"],
                                      _unit(code), "data",
                                      "measured" if code == "SNOW" else "published",
                                      self._fema_source(code, loc), RECORD[code], note))
            if bars is not None:
                bars.append((c["name"], out[-1]))
            if with_chance and c["events_per_year"] is not None:
                out.append(self.facts.add(
                    f"{name}: chance of at least one {c['name'].lower()} "
                    f"{'day' if code in ('SNOW', 'ISTM', 'IFLD') else 'event'} in a year",
                    areas.chance(c["events_per_year"]), "%", "data", "computed",
                    self._fema_source(code, loc), RECORD[code],
                    "1 - e^(-yearly frequency), assuming independent events"))
        if with_chance:
            self.notes.add(self.notes.assumptions, "Chances are computed as 1 - e^(-yearly "
                           "frequency): at least one event in a year, assuming independent events.")
        return out

    def finish_charts(self) -> None:
        """Draw the ranking charts once the tools have run. When the question named a place,
        a ranking shows only the top 5 and that place (with its rank), not every hub. Called
        after each tool round, so it redraws what it drew before."""
        self.facts.drop(self._ranking_charts)
        self._ranking_charts = []
        focus = {p["name"] for p in self.notes.places}
        for spec in self._rankings:
            unit = {"data": spec["unit"], "estimate": "heavy-snow-day equivalents/yr"}
            for view in ("data", "estimate") if spec["estimate_chart"] else ("data",):
                def rank(h, v=view):
                    return h["data" if v == "data" else "estimate"]["rank"]
                if focus:
                    hubs = [h for h in spec["hubs"]
                            if (rank(h) or 999) <= FOCUS_TOP or _name(h) in focus]
                else:  # each view's own top hubs, not the first ones in the list's sort order
                    hubs = [h for h in spec["hubs"] if (rank(h) or 999) <= spec["limit"]]
                bars = [(_name(h), self._ranking_fact(spec, h, view), None, rank(h))
                        for h in hubs]
                title = spec["title"] + (f": {NOUN[spec['unit']]}" if view == "data"
                                         else ": our estimate")
                if focus:
                    title += f" (top {FOCUS_TOP} and {', '.join(sorted(focus))})"
                cid = self.facts.chart(title, view, unit[view], _by_value(bars))
                if cid:
                    self._ranking_charts.append(cid)
        self.facts.drop_repeats()

    def _ranking_fact(self, spec: dict, h: dict, view: str) -> dict:
        """The fact behind a ranking bar; a hub outside the listed ones gets one now."""
        nm = _name(h)
        if (nm, view) not in spec["facts"]:
            if view == "data":
                spec["facts"][(nm, view)] = self.facts.add(
                    f"{nm}: {spec['label']}", h["data"]["events_per_year"],
                    spec["unit"], "data", "computed", spec["src"], spec["period"], main=False)
            else:
                spec["facts"][(nm, view)] = self.facts.add(
                    f"{nm}: our estimate{spec['gl']}", h["estimate"]["weighted_per_year"],
                    "heavy-snow-day equivalents/yr", "estimate", "computed", EST_SOURCE,
                    main=False)
        return spec["facts"][(nm, view)]

    # ---------- tools ----------

    async def rank_hubs(self, inp: M.RankHubs) -> dict:
        # One named hazard ranks every hub by that hazard alone; one weight can't reorder
        # hubs, so it has no estimate chart and no weight ranges.
        one = ONE_HAZARD[inp.hazard] if inp.hazard else None
        groups = None if one else (list(inp.hazard_groups) or None)
        hazards = (one,) if one else scoring.group_hazards(groups)
        table = await scores.rank_hubs(self.db, inp.region, groups, inp.sort,
                                       with_sensitivity=not one, with_components=True,
                                       hazards=hazards)
        n = len(table["hubs"])
        gl = f" ({BY_HAZARD[one].name.lower()})" if one else _group_label(groups)
        src, period = _sum(hazards)
        if one:
            src = (f"{FEMA}, each hub's county" if one != "SNOW"
                   else "NOAA GHCN-Daily, each hub's station")
            period = RECORD[one]
        total_label = _hz(one) if one else f"hazard events per year{gl}"
        total_unit = _unit(one) if one else "events/yr"
        where = f" {inp.region}" if inp.region else ""
        rows = [{"facts": [self.facts.add(f"sample hubs ranked{where}{gl}", n, "hubs", "data",
                                          "computed", "our sample hub list", main=False)]}]
        self.notes.hub_ranks = True
        spec = {"title": f"{inp.region or 'All'} sample hubs{gl}", "hubs": table["hubs"],
                "limit": inp.limit, "gl": gl, "src": src, "period": period, "facts": {},
                "label": total_label, "unit": total_unit, "estimate_chart": not one}
        self._rankings.append(spec)
        for h in table["hubs"][:inp.limit]:
            nm, d, e = f"{h['city']}, {h['state']}", h["data"], h["estimate"]
            fs = [self.facts.add(f"{nm}: data rank among{where} hubs{gl}", d["rank"],
                                 f"rank of {n}", "data", "computed", src, period, main=False),
                  self.facts.add(f"{nm}: {total_label}", d["events_per_year"],
                                 total_unit, "data", "computed", src, period)]
            spec["facts"][(nm, "data")] = fs[-1]
            for x in ([] if one else d["drivers"]):
                fs.append(self.facts.add(f"{nm}: {_hz(x['hazard'])}", x["events_per_year"],
                                         _unit(x["hazard"]), "data",
                                         "measured" if x["hazard"] == "SNOW" else "published",
                                         self._fema_source(x["hazard"], h),
                                         RECORD[x["hazard"]], main=False))
            if not one:  # one hazard: one weight can't reorder the hubs, so no estimate
                fs += [self.facts.add(f"{nm}: our estimate rank{gl}", e["rank"],
                                      f"rank of {n}", "estimate", "computed", EST_SOURCE,
                                      main=False),
                       self.facts.add(f"{nm}: our estimate{gl}", e["weighted_per_year"],
                                      "heavy-snow-day equivalents/yr", "estimate", "computed",
                                      EST_SOURCE)]
                spec["facts"][(nm, "estimate")] = fs[-1]
            sens = e.get("sensitivity") or {}
            if "best" in sens:
                fs += [self.facts.add(f"{nm}: best estimate rank when one weight is halved or "
                                      "doubled", sens["best"], f"rank of {n}", "estimate",
                                      "computed", EST_SOURCE, main=False),
                       self.facts.add(f"{nm}: worst estimate rank when one weight is halved "
                                      "or doubled", sens["worst"], f"rank of {n}", "estimate",
                                      "computed", EST_SOURCE, main=False)]
            row = {"hub": nm, "facts": fs}
            snow = next((c for c in d.get("components", []) if c["hazard"] == "SNOW"), None)
            if snow and snow["status"] == "low_coverage":
                row["note"] = snow["note"]
                self.notes.coverage(f"{nm}: snow data covers {snow['coverage']:.0%} of days.",
                                    snow["coverage"])
            rows.append(row)
        if table["incomplete"]:
            self.notes.poor = True
        self._hub_limits(hazards)
        self.notes.unknowns = True
        return {"region": inp.region or "all hubs",
                "hazards": [BY_HAZARD[one].name] if one else (groups or "all"),
                "sorted_by": "this hazard alone" if one else inp.sort, "rows": rows,
                "incomplete": [f"{h['city']}, {h['state']} (missing: {', '.join(h['unknown'])})"
                               for h in table["incomplete"]],
                "notes": [f"ranked by {_hz(one)} alone, over every hub" if one else
                          "data rank = more hazard events per year; our estimate weights them "
                          "by severity (heavy snow day = 1)"]}

    async def _place(self, place: M.Place, groups,
                     with_chance: bool) -> tuple[dict, dict, dict, dict]:
        loc = await self._resolve(place)
        out = await scores.score_location(self.db, loc["id"], groups)
        nm = _name(loc)
        gl = _group_label(groups)
        d, e = out["data"], out["estimate"]
        hub_word = "hubs" if out["is_hub"] else "hubs if it were added (not a hub)"
        src, period = _sum(scoring.group_hazards(groups))
        fs_data = [self.facts.add(f"{nm}: hazard events per year{gl}",
                                  d["events_per_year"] if out["complete"] else None, "events/yr",
                                  "data", "computed", src, period,
                                  None if out["complete"] else "incomplete: a hazard is missing")]
        if d["rank"] is not None:
            self.notes.hub_ranks = True
            fs_data.append(self.facts.add(f"{nm}: data rank among the {hub_word}{gl}", d["rank"],
                                          f"rank of {d['rank_out_of']}", "data", "computed",
                                          src, period))
        bars = {"total": fs_data[0], "data": [], "estimate": []}
        fs_data += self._component_facts(nm, loc, d["components"], with_chance, bars["data"])
        fs_est = [self.facts.add(f"{nm}: our estimate{gl}", e["weighted_per_year"]
                                 if out["complete"] else None, "heavy-snow-day equivalents/yr",
                                 "estimate", "computed", EST_SOURCE)]
        bars["est_total"] = fs_est[0]
        if e["rank"] is not None:
            fs_est.append(self.facts.add(f"{nm}: our estimate rank among the {hub_word}{gl}",
                                         e["rank"], f"rank of {e['rank_out_of']}", "estimate",
                                         "computed", EST_SOURCE))
        sens = e.get("sensitivity") or {}
        if "best" in sens:
            fs_est += [self.facts.add(f"{nm}: best estimate rank when one weight is halved or "
                                      "doubled", sens["best"], f"rank of {e['rank_out_of']}",
                                      "estimate", "computed", EST_SOURCE, main=False),
                       self.facts.add(f"{nm}: worst estimate rank when one weight is halved or "
                                      "doubled", sens["worst"], f"rank of {e['rank_out_of']}",
                                      "estimate", "computed", EST_SOURCE, main=False)]
            if sens["worst"] - sens["best"] > 5:
                self.notes.add(self.notes.estimate_notes, f"{nm}: our estimate rank moves between "
                               f"{sens['best']} and {sens['worst']} as the weights change.")
        for c in e["components"]:
            if c["weighted_per_year"]:
                fs_est.append(self.facts.add(f"{nm}: our estimate, {c['name'].lower()} part",
                                             c["weighted_per_year"],
                                             "heavy-snow-day equivalents/yr", "estimate",
                                             "computed", EST_SOURCE, None,
                                             f"weight {c['weight']:g}", main=False))
                bars["estimate"].append((c["name"], fs_est[-1]))
        if not out["is_hub"]:
            self.notes.add(self.notes.assumptions, f"{nm} is not one of the 30 sample hubs; "
                           "its rank shows where it would sit among them.")
        if not loc.get("station_id"):
            self.notes.add(self.notes.coverage_gaps, f"{nm}: no NOAA station within 50 km, so "
                           "heavy snow is not available.")
        block = {"place": nm, "county": loc.get("county_name"),
                 "station": loc.get("station_id"), "is_hub": out["is_hub"],
                 "complete": out["complete"], "data_facts": fs_data, "estimate_facts": fs_est}
        self._hub_limits(scoring.group_hazards(groups))
        return block, out, loc, bars

    async def place_score(self, inp: M.PlaceScore) -> dict:
        groups = list(inp.hazard_groups) or None
        block, _, _, bars = await self._place(inp.place, groups, inp.with_chance)
        nm, gl = block["place"], _group_label(groups)
        self.facts.chart(f"{nm}: hazard events per year by hazard{gl}", "data", "per year",
                         _by_value(bars["data"]))
        self.facts.chart(f"{nm}: our estimate by hazard{gl}", "estimate",
                         "heavy-snow-day equivalents/yr", _by_value(bars["estimate"]))
        return {**block, "hazards": groups or "all"}

    async def compare_places(self, inp: M.ComparePlaces) -> dict:
        groups = list(inp.hazard_groups) or None
        gl = _group_label(groups)
        blocks, outs, place_bars = [], [], []
        for p in inp.places:
            block, out, loc, bars = await self._place(p, groups, inp.with_chance)
            blocks.append(block)
            outs.append((_name(loc), out))
            place_bars.append((_name(loc), bars))
        comparisons = []

        def add_pairs(items, what, unit, view, kind="ratio", main=True):
            src = EST_SOURCE if view == "estimate" else "computed by code from the facts above"
            items = [(n, display(v, "%" if kind == "points" else unit)) for n, v in items]
            for pr in compare.pairs(items, kind):
                if pr["higher"] is None:
                    if pr["note"] == "equal":
                        comparisons.append(self.facts.add(
                            f"{pr['a']} vs {pr['b']}: {what} difference", 0.0, unit, view,
                            "computed", src, None, "equal", main=main))
                    continue
                hi, lo = pr["higher"], pr["lower"]
                comparisons.append(self.facts.add(
                    f"{hi} vs {lo}: {what}, difference ({hi} higher)", pr["difference"], unit,
                    view, "computed", src, main=main))
                if kind == "ratio":
                    comparisons.append(self.facts.add(
                        f"{hi} vs {lo}: {what}, ratio ({hi} / {lo})", pr["ratio"], "times",
                        view, "computed", src, None, pr["note"], main=main))

        add_pairs([(n, o["data"]["events_per_year"] if o["complete"] else None) for n, o in outs],
                  f"hazard events per year{gl}", "events/yr", "data")
        add_pairs([(n, o["estimate"]["weighted_per_year"] if o["complete"] else None)
                   for n, o in outs], f"our estimate{gl}", "heavy-snow-day equivalents/yr",
                  "estimate")
        if groups or len(outs) == 2:
            codes = [c["hazard"] for c in outs[0][1]["data"]["components"]]
            for code in codes:
                vals = [(n, next(c["events_per_year"] for c in o["data"]["components"]
                                 if c["hazard"] == code)) for n, o in outs]
                hname = BY_HAZARD[code].name.lower()
                add_pairs(vals, _hz(code), _unit(code), "data", main=False)
                if inp.with_chance:
                    add_pairs([(n, areas.chance(v)) for n, v in vals],
                              f"chance of at least one {hname} a year", "percentage points",
                              "data", kind="points", main=False)
        self.facts.chart(f"Hazard events per year{gl}", "data", "events/yr",
                         [(n, b["total"]) for n, b in place_bars])
        self.facts.chart(f"Our estimate{gl}", "estimate", "heavy-snow-day equivalents/yr",
                         [(n, b["est_total"]) for n, b in place_bars])
        if groups or len(outs) == 2:  # hazard by hazard, a bar per place in each group
            by_hazard = [(n, fact, hz) for hz in [h for h, _ in place_bars[0][1]["data"]]
                         for n, b in place_bars for h, fact in b["data"] if h == hz]
            self.facts.chart(f"By hazard{gl}", "data", "per year", by_hazard)
        return {"hazards": groups or "all", "places": blocks, "comparisons": comparisons,
                "notes": ["differences are higher minus lower; ratios are higher / lower"]}

    async def weather_stat(self, inp: M.WeatherStat) -> dict:
        loc = await self._resolve(inp.place)
        nm = _name(loc)
        if not loc.get("station_id"):
            raise ToolError(f"{nm} has no NOAA station within 50 km with records, so weather "
                            "statistics are not available (FEMA county data still is)")
        m = weather.METRICS[inp.metric]
        last = date.fromisoformat(loc["last_obs_date"]) if loc.get("last_obs_date") else None
        p = weather.resolve_period(inp.period, self.today, last, inp.year, inp.start_date,
                                   inp.end_date)
        row = await self.db.first(weather.metric_sql(m), loc["station_id"], p["start"].isoformat(),
                                  p["end"].isoformat())
        st = weather.stat((row or {}).get("with_value") or 0, (row or {}).get("hits"),
                          p["start"], p["end"])
        source = await self._station(loc)
        period = f"{p['start'].isoformat()}..{p['end'].isoformat()}"
        no_reports = st["with_value"] == 0
        facts = [
            self.facts.add(f"{nm}: {m.label}", None if no_reports else
                           weather.amount(m, st["count"]), weather.unit(m), "data",
                           "measured", source, period,
                           "no reports for this element in the period" if no_reports else None),
            self.facts.add(f"{nm}: days with a report", st["with_value"], "days", "data",
                           "measured", source, period),
            self.facts.add(f"{nm}: days in the period", st["days"], "days", "data", "computed",
                           source, period, main=False),
            self.facts.add(f"{nm}: days with no report", st["missing"], "days", "data",
                           "measured", source, period, main=False),
        ]
        if m.kind == "count":
            facts.append(self.facts.add(f"{nm}: {m.label}, as a share of days with a report",
                                        st["share_pct"], "%", "data", "computed", source, period,
                                        "count / days with a report"))
        if m.ours:
            self.notes.add(self.notes.assumptions, f"{m.note} (our choice).")
        if p["partial"]:
            self.notes.add(self.notes.coverage_gaps, f"{nm}: {p['note']}.")
        if no_reports:
            self.notes.poor = True
            self.notes.add(self.notes.coverage_gaps, f"{nm}: the station reports no values for "
                           f"this in {p['label']}.")
        elif st["coverage"] < 0.9:
            self.notes.coverage(f"{nm}: the station reported on {st['coverage']:.0%} of days "
                                f"in {p['label']}.", st["coverage"])
        for lim in weather.STATION_LIMITS:
            self.notes.add(self.notes.limits, lim)
        return {"place": nm, "station": source, "metric": inp.metric, "definition": m.label,
                "period": p["label"], "dates": period, "partial": p["partial"], "facts": facts}

    async def area_hazard(self, inp: M.AreaHazard) -> dict:
        specs = [areas.area_states(a.region, a.states) for a in inp.areas]
        union = sorted({s for _, _, sts in specs for s in sts})
        codes = [areas.AREA_HAZARDS[h] for h in dict.fromkeys(inp.hazards) if areas.AREA_HAZARDS[h]]
        rows_by: dict[str, list] = {}
        for code in codes:
            rows_by[code] = await self.db.all(
                "SELECT c.stcofips, c.county, c.state_abbr, h.afreq, h.status FROM nri_hazard h "
                "JOIN nri_county c ON c.stcofips = h.stcofips WHERE h.hazard = ? AND "
                f"c.state_abbr IN ({','.join('?' * len(union))})", code, *union)
        src = f"{FEMA}, county annualized frequency"
        coastal: set[str] = set()
        if any(key in areas.COASTAL_AREAS for key, _, _ in specs):
            coastal = {r["stcofips"] for r in await self.db.all(
                "SELECT stcofips FROM nri_hazard WHERE hazard = 'CFLD' AND afreq >= ?",
                areas.COASTAL_MIN_CFLD)}
        results, means, mean_bars = [], {}, []
        for key, label, states in specs:
            keep = ((lambda r, k=key: areas.on_coast(k, r["stcofips"], coastal))
                    if key in areas.COASTAL_AREAS else (lambda r: True))
            self.notes.add(self.notes.assumptions, f"{label}: states included: "
                           f"{', '.join(states)} ({len(states)}).")
            if key in areas.COASTAL_AREAS:
                n_coast = len({r["stcofips"] for rows in rows_by.values() for r in rows
                               if r["state_abbr"] in states and keep(r)})
                self.notes.add(self.notes.assumptions,
                               areas.COASTAL_NOTE.format(label=label, n=n_coast))
            area_out = {"area": label, "states_included": list(states), "hazards": []}
            area_out["facts"] = [self.facts.add(f"{label}: states included", len(states),
                                                "states", "data", "computed", "Census Bureau",
                                                main=False)]
            for hname in dict.fromkeys(inp.hazards):
                code = areas.AREA_HAZARDS[hname]
                if code is None:
                    area_out["hazards"].append({"hazard": hname, "available": False,
                                                "note": areas.SNOW_NOT_AVAILABLE})
                    continue
                st = areas.area_stats([r for r in rows_by[code]
                                       if r["state_abbr"] in states and keep(r)], inp.top_n)
                unit, hz = _unit(code), BY_HAZARD[code].name.lower()
                rec = RECORD[code]
                fs = [self.facts.add(f"{label}: counties", st["counties"], "counties", "data",
                                     "computed", src, main=False),
                      self.facts.add(f"{label}: counties with {hz} data", st["with_data"],
                                     "counties", "data", "computed", src, main=False),
                      self.facts.add(f"{label}: average county, {_hz(code)}", st["mean"], unit, "data",
                                     "computed", src, rec, "unweighted mean of county frequencies"),
                      self.facts.add(f"{label}: median county, {_hz(code)}", st["median"], unit, "data",
                                     "computed", src, rec, main=False)]
                mean_bars.append((label, fs[2], BY_HAZARD[code].name))
                if inp.with_chance:
                    fs.append(self.facts.add(f"{label}: chance of at least one {hz} "
                                             f"{'day' if code in ('ISTM', 'IFLD') else 'event'} "
                                             "a year in a county with the average frequency",
                                             areas.chance(st["mean"]), "%", "data", "computed",
                                             src, rec, areas.CHANCE_NOTE))
                for t in st["top_counties"]:
                    fs.append(self.facts.add(f"{label}: high county, {t['county']} {t['state']}, "
                                             f"{_hz(code)}", t["value"], unit, "data", "published", src,
                                             rec))
                    if inp.with_chance:
                        fs.append(self.facts.add(f"{t['county']} {t['state']}: chance of at least "
                                                 f"one {hz} a year", areas.chance(t["value"]),
                                                 "%", "data", "computed", src, rec,
                                                 areas.CHANCE_NOTE, main=False))
                sm = st["state_means"]
                shown = (sorted(sm) if len(sm) <= 20 else
                         sorted(sm, key=lambda s: -sm[s])[:5] + sorted(sm, key=lambda s: sm[s])[:3])
                for s in dict.fromkeys(shown):
                    fs.append(self.facts.add(f"{label}: average county in {s}, {_hz(code)}", sm[s], unit,
                                             "data", "computed", src, rec, main=False))
                if st["missing"]:
                    self.notes.add(self.notes.coverage_gaps, f"{label}: {st['missing']} counties "
                                   f"have no {hz} value and are left out of the average.")
                area_out["hazards"].append({"hazard": hname, "facts": fs})
                means.setdefault(code, []).append((label, display(st["mean"], unit)))
            results.append(area_out)
        comparisons = []
        if len(specs) > 1:
            for code, items in means.items():
                hz, unit = BY_HAZARD[code].name.lower(), _unit(code)
                for pr in compare.pairs(items):
                    if pr["higher"] is None:
                        continue
                    hi, lo = pr["higher"], pr["lower"]
                    comparisons.append(self.facts.add(
                        f"{hi} vs {lo}: average county {_hz(code)}, difference ({hi} higher)",
                        pr["difference"], unit, "data", "computed", src))
                    comparisons.append(self.facts.add(
                        f"{hi} vs {lo}: average county {_hz(code)}, ratio ({hi} / {lo})", pr["ratio"],
                        "times", "data", "computed", src, None, pr["note"]))
                    if inp.with_chance:
                        ch = compare.pairs([(n, areas.chance(v)) for n, v in items
                                            if n in (hi, lo)], "points")[0]
                        if ch["higher"]:
                            comparisons.append(self.facts.add(
                                f"{ch['higher']} vs {ch['lower']}: chance of at least one {hz} a "
                                f"year in an average county, difference", ch["difference"],
                                "percentage points", "data", "computed", src))
        if inp.with_chance:
            self.notes.add(self.notes.assumptions, areas.CHANCE_NOTE)
        hazard_names = list(dict.fromkeys(g for _, _, g in mean_bars))
        self.facts.chart("Average county: " + ", ".join(h.lower() for h in hazard_names)
                         + " per year", "data", "per year",
                         [(lb, f, g if len(hazard_names) > 1 else None)
                          for hz in hazard_names for lb, f, g in mean_bars if g == hz])
        for lim in areas.AREA_LIMITS:
            self.notes.add(self.notes.limits, lim)
        return {"areas": results, "comparisons": comparisons,
                "notes": ["compare the average county, never totals", areas.SNOW_NOT_AVAILABLE
                          if "heavy_snow" in inp.hazards else "snow is only available per city"]}

    async def investment_shortlist(self, inp: M.InvestmentShortlist) -> dict:
        groups = list(inp.hazard_groups) or None
        out = await scores.shortlist(self.db, inp.region, groups, inp.n)
        n = out["n_hubs"]
        gl = _group_label(groups)
        src, period = _sum(scoring.group_hazards(groups))
        self.notes.hub_ranks = True

        data_bars = []

        def hub_facts(h, with_data_counts: bool):
            # shortlist hubs (with_data_counts) lead with the data; 'worth a look' hubs with
            # our estimate rank. The rest of each hub's facts sit behind "show all".
            nm = f"{h['city']}, {h['state']}"
            lead = with_data_counts
            fs = [self.facts.add(f"{nm}: data rank{gl}", h["data"]["rank"], f"rank of {n}",
                                 "data", "computed", src, period, main=lead),
                  self.facts.add(f"{nm}: hazard events per year{gl}", h["data"]["events_per_year"],
                                 "events/yr", "data", "computed", src, period, main=lead)]
            if lead:
                data_bars.append((nm, fs[-1], None, h["data"]["rank"]))
            if with_data_counts:
                for x in h["data"]["top_counts"]:
                    fs.append(self.facts.add(f"{nm}: {_hz(x['hazard'])}", x["events_per_year"],
                                             _unit(x["hazard"]), "data",
                                             "measured" if x["hazard"] == "SNOW" else "published",
                                             self._fema_source(x["hazard"], h),
                                             RECORD[x["hazard"]], main=False))
            fs += [self.facts.add(f"{nm}: our estimate rank{gl}", h["estimate"]["rank"],
                                  f"rank of {n}", "estimate", "computed", EST_SOURCE,
                                  main=not lead),
                   self.facts.add(f"{nm}: best estimate rank as weights change",
                                  h["estimate"]["range"][0], f"rank of {n}", "estimate",
                                  "computed", EST_SOURCE, main=False),
                   self.facts.add(f"{nm}: worst estimate rank as weights change",
                                  h["estimate"]["range"][1], f"rank of {n}", "estimate",
                                  "computed", EST_SOURCE, main=False)]
            if not with_data_counts:
                for x in h["estimate"]["top_weighted"][:2]:
                    fs.append(self.facts.add(f"{nm}: our estimate, {x['name'].lower()} part",
                                             x["weighted_per_year"],
                                             "heavy-snow-day equivalents/yr", "estimate",
                                             "computed", EST_SOURCE, main=False))
            if h["low_coverage"]:
                self.notes.add(self.notes.coverage_gaps, f"{nm}: snow data is partial.")
            return {"hub": nm, "facts": fs}

        short = [hub_facts(h, True) for h in out["shortlist"]]
        look = [hub_facts(h, False) for h in out["worth_a_look"]["hubs"]]
        self.facts.chart(f"Shortlist{gl}: hazard events per year", "data", "events/yr",
                         data_bars)
        self.notes.add(self.notes.assumptions, out["rule"])
        if look:
            self.notes.add(self.notes.assumptions, "The 'worth a look' hubs come from our "
                           "estimate (our severity weights), not from the data.")
        self._hub_limits(scoring.group_hazards(groups))
        self.notes.unknowns = True
        return {"rule": out["rule"], "shortlist": short,
                "worth_a_look": {"from": out["worth_a_look"]["from"], "hubs": look},
                "unknowns": list(UNKNOWNS)}

    async def _station(self, loc: dict) -> str:
        """Source line for a city's NOAA station, plus an assumption when the station is
        named for another place (e.g. Phoenix measured at a Scottsdale airport)."""
        sta = await self.db.first("SELECT name FROM stations WHERE id = ?", loc["station_id"])
        name = ((sta or {}).get("name") or "").strip()
        if name and normalize_name(loc["city"]) not in normalize_name(name):
            km = loc.get("station_distance_km")
            dist = f", {km:.0f} km from the city centre" if km is not None else ""
            self.notes.add(self.notes.assumptions, f"{_name(loc)}: weather is from NOAA "
                           f"station {name} ({loc['station_id']}){dist}.")
        return f"NOAA GHCN-Daily, station {name} ({loc['station_id']})"

    def _metric_notes(self, m) -> None:
        if m.ours:
            self.notes.add(self.notes.assumptions, f"{m.note} (our choice).")
        for lim in weather.STATION_LIMITS:
            self.notes.add(self.notes.limits, lim)

    async def weather_by_year(self, inp: M.WeatherByYear) -> dict:
        """One value per calendar year at the city's station, a chart of all the years, and
        the averages of the two halves. Years with gaps are shown but left out of averages."""
        loc = await self._resolve(inp.place)
        nm = _name(loc)
        if not loc.get("station_id") or not loc.get("last_obs_date"):
            raise ToolError(f"{nm} has no NOAA station within 50 km with records, so yearly "
                            "weather is not available")
        last = date.fromisoformat(loc["last_obs_date"])
        end_year = min(inp.end_year or self.today.year - 1, last.year)
        start_year = min(inp.start_year, end_year)
        source = await self._station(loc)
        years = list(range(start_year, end_year + 1))
        half = len(years) // 2
        out = []
        for metric in dict.fromkeys(inp.metrics):
            m = weather.METRICS[metric]
            unit = weather.unit(m)
            avg_unit = "cm/yr" if unit == "cm" else "days/yr"
            rows = await self.db.all(weather.by_year_sql(m), loc["station_id"],
                                     f"{start_year}-01-01", f"{end_year}-12-31")
            by = {int(r["k"]): r for r in rows}
            bars, full, gaps = [], {}, []
            for y in years:
                r = by.get(y) or {}
                wv = r.get("with_value") or 0
                y_end = min(date(y, 12, 31), last)
                days = (y_end - date(y, 1, 1)).days + 1
                cov = wv / days if days else 0.0
                value = None if wv == 0 else weather.amount(m, r.get("hits"))
                notes = []
                if wv == 0:
                    notes.append("no reports this year")
                elif cov < LOW_COVERAGE:
                    notes.append(f"the station reported on {cov:.0%} of days")
                if y_end < date(y, 12, 31):
                    notes.append(f"records run to {y_end.isoformat()} only")
                f = self.facts.add(f"{nm}: {m.label}, {y}", value, unit, "data", "measured",
                                   source, str(y), "; ".join(notes) or None, main=False)
                bars.append((str(y), f))
                if notes:
                    gaps.append(f"{y} ({notes[0]})")
                else:
                    full[y] = value
            facts = [b[1] for b in bars]
            self.facts.chart(f"{nm}: {m.label}, by year", "data", unit, bars, series=True)
            first, second = years[:half], years[half:]
            a = [full[y] for y in first if y in full]
            b = [full[y] for y in second if y in full]
            if half and len(a) * 2 >= len(first) and len(b) * 2 >= len(second):
                fa = self.facts.add(f"{nm}: {m.label}, average {first[0]}-{first[-1]}",
                                    sum(a) / len(a), avg_unit, "data", "computed", source,
                                    f"{first[0]}-{first[-1]}", "complete years only")
                fb = self.facts.add(f"{nm}: {m.label}, average {second[0]}-{second[-1]}",
                                    sum(b) / len(b), avg_unit, "data", "computed", source,
                                    f"{second[0]}-{second[-1]}", "complete years only")
                fc = self.facts.add(f"{nm}: {m.label}, change between the two averages",
                                    sum(b) / len(b) - sum(a) / len(a), avg_unit, "data",
                                    "computed", source, f"{years[0]}-{years[-1]}",
                                    "second average minus first")
                facts = [fa, fb, fc] + facts
            if gaps:
                self.notes.coverage(f"{nm}, {m.label}: incomplete years are shown but left out "
                                    f"of the averages: {', '.join(gaps)}.",
                                    1.0 - len(gaps) / len(years))
            self._metric_notes(m)
            out.append({"metric": metric, "definition": m.label, "unit": unit, "facts": facts})
        for lim in TREND_LIMITS:
            self.notes.add(self.notes.limits, lim)
        return {"place": nm, "station": source, "years": f"{years[0]}-{years[-1]}",
                "metrics": out}

    async def hubs_weather(self, inp: M.HubsWeather) -> dict:
        """The sample hubs ranked by one weather measure in one calendar year."""
        m = weather.METRICS[inp.metric]
        unit = weather.unit(m)
        locs = await scores.hubs(self.db, inp.region)
        with_station = [l for l in locs if l.get("station_id")]
        # One period for every hub, so they're compared over the same days. It ends at the
        # median hub's last record, not at yesterday: records are loaded, not live, and days
        # nobody has loaded yet would count as gaps at every station. The median, so one hub
        # loaded later can't move the end for all the others.
        lasts = sorted(date.fromisoformat(l["last_obs_date"]) for l in with_station
                       if l.get("last_obs_date"))
        loaded_to = lasts[len(lasts) // 2] if lasts else self.today - timedelta(days=1)
        start = date(inp.year, 1, 1)
        end = min(date(inp.year, 12, 31), self.today - timedelta(days=1), loaded_to)
        if end < start:
            raise ToolError(f"no records yet for {inp.year}")
        rows = {}
        ids = [l["station_id"] for l in with_station]
        for i in range(0, len(ids), 90):  # D1 binds at most 100 parameters
            chunk = ids[i:i + 90]
            for r in await self.db.all(weather.by_station_sql(m, len(chunk)), *chunk,
                                       start.isoformat(), end.isoformat()):
                rows[r["k"]] = r
        days = (end - start).days + 1
        values, missing = [], [_name(l) for l in locs if not l.get("station_id")]
        for l in with_station:
            r = rows.get(l["station_id"]) or {}
            wv = r.get("with_value") or 0
            if wv == 0:
                missing.append(_name(l))
                continue
            values.append((l, weather.amount(m, r.get("hits")), wv / days))
        values.sort(key=lambda x: (-display(x[1], unit), x[0]["id"]))
        period = f"{start.isoformat()}..{end.isoformat()}"
        where = f" {inp.region}" if inp.region else ""
        bars, facts, rank, prev = [], [], 0, None
        for i, (l, v, cov) in enumerate(values):
            shown = display(v, unit)
            rank = rank if shown == prev else i + 1
            prev = shown
            nm = _name(l)
            note = f"the station reported on {cov:.0%} of days" if cov < LOW_COVERAGE else None
            src = f"NOAA GHCN-Daily, station {l['station_id']}"
            f = self.facts.add(f"{nm}: {m.label}, {inp.year}", v, unit, "data", "measured", src,
                               period, note, main=i < 5)
            facts += [f, self.facts.add(f"{nm}: rank among the{where} sample hubs for "
                                        f"{m.label}, {inp.year}", rank, f"rank of {len(values)}",
                                        "data", "computed", src, period, main=False)]
            if i < inp.limit:
                bars.append((nm, f, None, rank))
            if note and i < inp.limit:  # a gap among the hubs shown can change the answer
                self.notes.coverage(f"{nm}: {note} in {inp.year}.", cov)
            elif note:
                self.notes.add(self.notes.coverage_gaps, f"{nm}: {note} in {inp.year}.")
        self.facts.chart(f"{inp.region or 'All'} sample hubs: {m.label}, {inp.year}", "data",
                         unit, bars)
        self.notes.hub_ranks = True
        if end < date(inp.year, 12, 31):
            self.notes.add(self.notes.coverage_gaps, f"{inp.year} is counted to "
                           f"{end.isoformat()} only, where most hubs' loaded records end.")
        if missing:
            self.notes.add(self.notes.coverage_gaps, f"No {m.label} reports in {inp.year}: "
                           f"{', '.join(missing)}.")
        if m.kind == "sum":
            self.notes.add(self.notes.limits, "A total counts only the days the station "
                           "reported, so a station with gaps can show less than really fell.")
        self._metric_notes(m)
        return {"metric": inp.metric, "definition": m.label, "year": inp.year,
                "hubs_ranked": len(values), "facts": facts}

    async def unscored_hazards(self, inp: M.UnscoredHazards) -> dict:
        """FEMA heat wave and wildfire figures for the county, shown only when asked."""
        loc = await self._resolve(inp.place)
        nm, fips = _name(loc), loc.get("county_fips")
        if not fips:
            raise ToolError(f"{nm}: no county was found, so FEMA data is not available")
        rows = {r["hazard"]: r for r in await self.db.all(
            "SELECT hazard, afreq, status FROM nri_hazard WHERE stcofips = ? "
            "AND hazard IN ('HWAV', 'WFIR')", fips)}
        src = f"{FEMA}, county {loc.get('county_name')}"
        hw, wf = rows.get("HWAV") or {}, rows.get("WFIR") or {}
        facts = [
            self.facts.add(f"{nm}: heat wave event-days per year (not in the score)",
                           hw.get("afreq"), "event-days/yr", "data", "published", src,
                           "FEMA period of record", UNSCORED_NOTE["HWAV"]),
            self.facts.add(f"{nm}: wildfire, yearly chance a spot in the county burns (not in "
                           "the score)", None if wf.get("afreq") is None else wf["afreq"] * 100,
                           "%", "data", "published", src, "FEMA period of record",
                           UNSCORED_NOTE["WFIR"]),
        ]
        self.notes.add(self.notes.limits, UNSCORED_LIMIT)
        return {"place": nm, "county": loc.get("county_name"), "facts": facts,
                "not_in_score": UNSCORED_LIMIT}

    async def disaster_history(self, inp: M.DisasterHistory) -> dict:
        loc = await self._resolve(inp.place)
        nm, fips = _name(loc), loc.get("county_fips")
        if not fips:
            raise ToolError(f"no county is known for {nm}")
        loaded = await self.loader_factory(self.db).ensure_disasters(fips)
        if loaded is None:
            raise ToolError("OpenFEMA is unavailable right now, so disaster declarations could "
                            "not be loaded")
        since = f"{inp.since_year}-01-01"
        by_type = await self.db.all(
            "SELECT incident_type, COUNT(*) AS n FROM disasters WHERE county_fips = ? AND "
            "declaration_date >= ? GROUP BY incident_type ORDER BY n DESC", fips, since)
        # One row per event: a storm often has both an emergency and a major disaster
        # declaration, under one title and start month.
        events = await self.db.all(
            "SELECT title, incident_type, MIN(incident_begin) AS began, MAX(incident_end) AS "
            "ended, COUNT(*) AS n, GROUP_CONCAT(declaration_type || ' ' || declaration_date) "
            "AS declared FROM disasters WHERE county_fips = ? AND declaration_date >= ? "
            "GROUP BY title, substr(incident_begin, 1, 7) ORDER BY began DESC LIMIT 10",
            fips, since)
        src = f"OpenFEMA Disaster Declarations Summaries, county {loc.get('county_name')}"
        period = f"{since}..{self.today.isoformat()}"
        facts = [self.facts.add(f"{nm}: weather disaster declarations since {inp.since_year}",
                                sum(r["n"] for r in by_type), "declarations", "data",
                                "published", src, period)]
        for r in by_type:
            facts.append(self.facts.add(f"{nm}: {r['incident_type']} declarations since "
                                        f"{inp.since_year}", r["n"], "declarations", "data",
                                        "published", src, period))
        self.facts.chart(f"{nm}: declarations by type since {inp.since_year}", "data",
                         "declarations", [(r["incident_type"], f)
                                          for r, f in zip(by_type, facts[1:])])
        named = []
        for i, r in enumerate(events):
            began, ended = (r.get("began") or "")[:10], (r.get("ended") or "")[:10]
            # the storm's start is not its declaration: each declaration keeps its own date
            # (Ida in New York began 1 Sep 2021: emergency declared 2 Sep, major disaster 5 Sep)
            named.append(self.facts.add(
                f"{nm}: {_title(r.get('title') or r['incident_type'])}, began {began or 'unknown'}",
                r["n"], "declarations", "data", "published", src,
                f"{began}..{ended}" if began and ended else began or None,
                f"{r['incident_type']}; {_declared(r.get('declared'))}", main=i < 5))
        self.notes.add(self.notes.limits, DISASTER_LIMIT)
        return {"place": nm, "county": loc.get("county_name"), "facts": facts,
                "events_latest_first": named}

    async def describe_method(self, inp: M.DescribeMethod) -> dict:
        m = scoring.method()
        topic = {"overview": {"data": {k: m["data"][k] for k in ("name", "basis", "formula")},
                              "estimate": {k: m["estimate"][k] for k in ("name", "basis",
                                                                         "formula")},
                              "window": m["window"]},
                 "sources": [{**h, "record": RECORD[h["hazard"]]} for h in m["data"]["hazards"]],
                 "weights": m["estimate"]["weights"],
                 "limits": m["limits"],
                 "unknowns": m["unknowns"]}[inp.topic]
        out = {"topic": inp.topic, "method": topic, "excluded": m["excluded"],
               "shortlist_size": SHORTLIST_SIZE, "groups": {g: list(h) for g, h in GROUPS.items()}}
        # numbers in this text are our own method settings: the answer may quote them
        self.allowed_numbers |= {v for _, v, _ in grounding.numbers_in(json.dumps(out))}
        return out
