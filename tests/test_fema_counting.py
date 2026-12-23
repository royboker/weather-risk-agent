"""FEMA's hail, strong wind and tornado figures are spread and scaled grid counts, not counts of
reports inside the county (NRI Technical Documentation, Dec 2025, sections 11.3, 18.3, 19.5).
The method answer and the limits must say so; no figure changes."""

import asyncio
import json
from datetime import date

from app.agent.tools import Toolbox
from app.core import scoring
from app.core.areas import AREA_LIMITS
from app.core.assumptions import FEMA_COUNTING, LIMITS


def _sources():
    return {h["hazard"]: h for h in scoring.method()["data"]["hazards"]}


def test_method_says_how_fema_counts_hail_wind_and_tornado():
    src = _sources()
    for code in ("HAIL", "SWND", "TRND"):
        how = src[code]["how_fema_counts"]
        assert how.startswith("Not a count of")
        assert "80 km" in how and "49 km grid cells" in how and "scales" in how
        assert "national total" in how
    assert "average of the cells" in src["HAIL"]["how_fema_counts"]
    assert "average of the cells" in src["SWND"]["how_fema_counts"]
    assert "county's area" in src["TRND"]["how_fema_counts"]
    for code in ("SNOW", "ISTM", "HRCN", "IFLD", "CFLD"):
        assert "how_fema_counts" not in src[code]
    assert set(FEMA_COUNTING) == {"HAIL", "SWND", "TRND"}


def test_limits_no_longer_say_fema_counts_inside_the_county():
    text = " ".join(LIMITS + AREA_LIMITS)
    assert "counts events anywhere in the hub's county" not in text
    assert "counts events anywhere in each county" not in text
    assert "not plain counts" in LIMITS[0] and "80 km" in LIMITS[0] and "per county" in LIMITS[0]
    assert "not plain counts" in AREA_LIMITS[1] and "number of years" in AREA_LIMITS[1]


def test_method_answer_may_quote_the_grid_numbers():
    tb = Toolbox(db=None, today=date(2026, 12, 22), loader_factory=None)
    out = asyncio.run(tb.run("describe_method", {"topic": "sources"}))[0]
    assert "how_fema_counts" in json.dumps(out)
    assert {80.0, 49.0} <= tb.allowed_numbers


def test_the_figures_do_not_change():
    # the counting note is text only: hazards keep their units, periods and weights
    src = _sources()
    assert src["HAIL"]["unit"] == src["SWND"]["unit"] == src["TRND"]["unit"] == "events/yr, county"
    assert [src[c]["record_years"] for c in ("HAIL", "SWND", "TRND")] == [38, 38, 38]
    assert "how_fema_counts" not in json.dumps(scoring.method()["estimate"])
