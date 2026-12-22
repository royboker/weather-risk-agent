"""Facts: every number the agent may say, made by code with an id, view, source and period.
Values are rounded for display here, so the text and the fact agree."""

from app.agent.models import Fact

DECIMALS = {"events/yr": 2, "event-days/yr": 2, "days/yr": 2, "events or event-days/yr": 2,
            "heavy-snow-day equivalents/yr": 2, "%": 1, "percentage points": 1, "times": 2,
            "weight": 2}


PER_YEAR = ("events/yr", "event-days/yr", "days/yr", "heavy-snow-day equivalents/yr")


def display(value: float | None, unit: str) -> float | None:
    if value is None:
        return None
    if unit.startswith("rank") or unit in ("days", "counties", "states", "declarations", "hubs",
                                           "years"):
        return float(round(value))
    if unit in PER_YEAR and abs(value) < 1:
        return round(float(value), 3)  # small frequencies keep three decimals (0.525, not 0.52)
    return round(float(value), DECIMALS.get(unit, 2))


class FactBook:
    """All facts made in one turn. Ids are 't<call>.f<n>' so they are unique in the turn."""

    def __init__(self):
        self.facts: dict[str, Fact] = {}
        self._call = 0
        self._n = 0

    def next_call(self) -> None:
        self._call += 1
        self._n = 0

    def add(self, label: str, value: float | None, unit: str, view: str, method: str,
            source: str, period: str | None = None, note: str | None = None) -> dict:
        self._n += 1
        fid = f"t{self._call}.f{self._n}"
        fact = Fact(id=fid, label=label, value=display(value, unit), unit=unit, view=view,
                    method=method, source=source, period=period, note=note)
        self.facts[fid] = fact
        return for_model(fact)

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
