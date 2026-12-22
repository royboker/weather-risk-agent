"""Facts: every number the agent may say, made by code with an id, view, source and period.
Values are rounded for display here, so the text and the fact agree."""

from decimal import ROUND_HALF_UP, Decimal

from app.agent.models import Chart, ChartBar, Fact

DECIMALS = {"events/yr": 2, "event-days/yr": 2, "days/yr": 2, "events or event-days/yr": 2,
            "heavy-snow-day equivalents/yr": 2, "%": 1, "percentage points": 1, "times": 2,
            "cm": 1, "cm/yr": 1,
            "weight": 2}


PER_YEAR = ("events/yr", "event-days/yr", "days/yr", "heavy-snow-day equivalents/yr")


def _half_up(value: float, digits: int) -> float:
    """Round as people do (15.475 -> 15.48), on the decimal shown, not the binary float that
    Python's round() sees (15.474999... -> 15.47). The UI rounds the same way."""
    q = Decimal(1).scaleb(-digits)
    return float(Decimal(repr(float(value))).quantize(q, rounding=ROUND_HALF_UP))


def display(value: float | None, unit: str) -> float | None:
    if value is None:
        return None
    if unit.startswith("rank") or unit in ("days", "counties", "states", "declarations", "hubs",
                                           "years"):
        return _half_up(value, 0)
    if unit in PER_YEAR and abs(value) < 1:
        return _half_up(value, 3)  # small frequencies keep three decimals (0.525, not 0.52)
    if unit == "%" and 0 < abs(value) < 0.1:
        return _half_up(value, 3)  # tiny chances (a wildfire's 0.049 %) don't round to 0
    return _half_up(value, DECIMALS.get(unit, 2))


class FactBook:
    """All facts made in one turn. Ids are 't<call>.f<n>' so they are unique in the turn."""

    def __init__(self):
        self.facts: dict[str, Fact] = {}
        self.charts: list[Chart] = []
        self._chart_n = 0
        self._call = 0
        self._n = 0

    def next_call(self) -> None:
        self._call += 1
        self._n = 0

    def add(self, label: str, value: float | None, unit: str, view: str, method: str,
            source: str, period: str | None = None, note: str | None = None,
            main: bool = True) -> dict:
        self._n += 1
        fid = f"t{self._call}.f{self._n}"
        fact = Fact(id=fid, label=label, value=display(value, unit), unit=unit, view=view,
                    method=method, source=source, period=period, note=note, main=main)
        self.facts[fid] = fact
        return for_model(fact)

    def chart(self, title: str, view: str, unit: str, bars: list[tuple],
              series: bool = False) -> str | None:
        """bars: (label, fact dict from add(), group or None, rank or None). Values come from
        the facts, so the chart always matches the table. Fewer than two bars is not a chart.
        Returns the chart id, or None when nothing was drawn."""
        if len(bars) < 2:
            return None
        seen = {self._bar_key(b) for c in self.charts if c.view == view for b in c.bars}
        if not series and all((self.facts[fact["id"]].label, fact["value"], fact["unit"]) in seen
                              for _, fact, *_ in bars):
            return None  # every bar is already drawn (e.g. the shortlist after the ranking)
        out = []
        for label, fact, *rest in bars:
            f = self.facts[fact["id"]]
            if f.view != view:
                raise ValueError(f"chart '{title}' is {view} but fact {f.id} is {f.view}")
            out.append(ChartBar(label=label, value=f.value, unit=f.unit, fact_id=f.id,
                                group=rest[0] if rest else None,
                                rank=rest[1] if len(rest) > 1 else None))
        self._chart_n += 1
        cid = f"c{self._chart_n}"
        self.charts.append(Chart(id=cid, title=title, view=view, unit=unit, bars=out,
                                 series=series))
        return cid

    def drop(self, ids: list[str]) -> None:
        self.charts = [c for c in self.charts if c.id not in ids]

    def _bar_key(self, b: ChartBar) -> tuple:
        """A bar is a repeat only when its fact is: same fact label, value and unit. The fact
        label names the place ("Long Beach: Tornado"), the bar label often doesn't ("Tornado"),
        so two places with equal values are not repeats of each other."""
        return (self.facts[b.fact_id].label, b.value, b.unit)

    def drop_repeats(self) -> None:
        """Drop a chart whose bars all appear in a bigger chart of the same view. A year
        series is never dropped: two all-zero years charts are different measures."""
        def keys(c):
            return {self._bar_key(b) for b in c.bars}
        self.charts = [c for c in self.charts if c.series or not any(
            o is not c and o.view == c.view and len(o.bars) > len(c.bars) and keys(c) <= keys(o)
            for o in self.charts)]

    def values(self) -> list[float]:
        return [f.value for f in self.facts.values() if f.value is not None]


def for_model(f: Fact) -> dict:
    """What Gemini sees of a fact: enough to cite it and name its source."""
    out = {"id": f.id, "label": f.label, "value": f.value, "unit": f.unit, "view": f.view,
           "source": f.source}
    if f.period:
        out["period"] = f.period
    if f.note:
        out["note"] = f.note
    return out
