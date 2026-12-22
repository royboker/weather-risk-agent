"""Pydantic models: tool inputs (Gemini declarations are generated from them and arguments are
validated with them), the answer Gemini must return, and the chat API."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, model_validator

# ---------- shared types ----------

HazardGroup = Literal["winter", "hurricane", "flood", "storm"]
HubRegion = Literal["Northeast", "Midwest", "South", "West"]
StateCode = Literal["AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID",
                    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO",
                    "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA",
                    "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY"]
AreaRegion = Literal["northeast", "midwest", "south", "west", "new_england", "middle_atlantic",
                     "east_north_central", "west_north_central", "south_atlantic",
                     "east_south_central", "west_south_central", "mountain", "pacific",
                     "eastern_us", "gulf_coast", "east_coast", "contiguous_us"]
AreaHazardName = Literal["tornado", "hurricane", "inland_flood", "coastal_flood", "hail",
                         "strong_wind", "ice_storm", "heavy_snow"]
WeatherMetric = Literal["snowfall_days", "total_snowfall", "heavy_snow_days", "precipitation_days",
                        "heavy_rain_days", "freezing_days", "extreme_heat_days", "high_wind_days"]
Period = Literal["last_year", "year_to_date", "calendar_year", "date_range", "scoring_window"]


class Place(BaseModel):
    city: str = Field(min_length=2, max_length=80, description="City name as the user wrote it")
    state: str | None = Field(None, max_length=30,
                              description="US state code or name, only if the user gave one")


# ---------- tool inputs ----------

class RankHubs(BaseModel):
    region: HubRegion | None = Field(None, description="Census region of the hubs; omit for all hubs")
    hazard_groups: list[HazardGroup] = Field(
        default_factory=list, description="Hazard groups to include; empty means all hazards. "
        "winter = heavy snow + ice storm; hurricane; flood = inland + coastal; storm = tornado, "
        "hail, strong wind")
    sort: Literal["data", "estimate"] = Field(
        "data", description="List order: data (yearly event counts), or estimate (our severity "
        "weights) only when the user asks about severity")
    hazard: AreaHazardName | None = Field(
        None, description="Rank by this ONE hazard only, over all hubs (e.g. 'which hub has "
        "the most tornadoes' = tornado). Use it whenever the question names a single hazard; "
        "never rank by its group and pick from the list.")
    limit: int = Field(10, ge=1, le=30, description="How many hubs to return")


class PlaceScore(BaseModel):
    place: Place
    hazard_groups: list[HazardGroup] = Field(default_factory=list,
                                             description="Empty means all hazards")
    with_chance: bool = Field(False, description="True only if the user asks how likely or "
                                                 "for a chance")


class ComparePlaces(BaseModel):
    places: list[Place] = Field(min_length=2, max_length=4)
    hazard_groups: list[HazardGroup] = Field(default_factory=list,
                                             description="Empty means all hazards")
    with_chance: bool = Field(False, description="True only if the user asks how likely or "
                                                 "for a chance")


class WeatherStat(BaseModel):
    place: Place
    metric: WeatherMetric = Field(description="snowfall_days = any snowfall above 0; "
                                  "heavy_snow_days = 10 cm or more; total_snowfall = cm")
    period: Period = Field("last_year", description="last_year = the previous calendar year; "
                           "calendar_year needs year; date_range needs start_date and end_date")
    year: int | None = Field(None, ge=2016, le=2026)
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def _period_args(self):
        if self.period == "calendar_year" and self.year is None:
            raise ValueError("period calendar_year needs year")
        if self.period == "date_range" and (self.start_date is None or self.end_date is None):
            raise ValueError("period date_range needs start_date and end_date")
        return self


class AreaSpec(BaseModel):
    states: list[StateCode] = Field(default_factory=list, max_length=51,
                                    description="US state codes; leave empty when using region")
    region: AreaRegion | None = Field(None, description="A named region; leave empty when "
                                      "giving states. eastern_us = Northeast + South Atlantic; gulf_coast and "
                                      "east_coast use coastal counties only")

    @model_validator(mode="after")
    def _one_of(self):
        if bool(self.states) == bool(self.region):
            raise ValueError("give either states or region, not both or neither")
        return self


class AreaHazard(BaseModel):
    areas: list[AreaSpec] = Field(min_length=1, max_length=4)
    hazards: list[AreaHazardName] = Field(min_length=1, max_length=8)
    with_chance: bool = Field(False, description="True only if the user asks how likely or "
                                                 "for a chance")
    top_n: int = Field(5, ge=1, le=10, description="How many highest counties to list")


class InvestmentShortlist(BaseModel):
    region: HubRegion | None = None
    hazard_groups: list[HazardGroup] = Field(default_factory=list,
                                             description="Empty means all hazards")
    n: int = Field(5, ge=1, le=10)


class DisasterHistory(BaseModel):
    place: Place
    since_year: int = Field(2000, ge=2000, le=2026)


class WeatherByYear(BaseModel):
    place: Place
    metrics: list[WeatherMetric] = Field(min_length=1, max_length=3, description=(
        "For 'did the risk go up': heavy_snow_days (the yearly part of the score), plus "
        "heavy_rain_days and high_wind_days. total_snowfall is in cm."))
    start_year: int = Field(2016, ge=2016, le=2025)
    end_year: int | None = Field(None, ge=2016, le=2026,
                                 description="Default: the last complete year")


class HubsWeather(BaseModel):
    metric: WeatherMetric
    year: int = Field(ge=2016, le=2026)
    region: HubRegion | None = None
    limit: int = Field(10, ge=1, le=30)


class UnscoredHazards(BaseModel):
    place: Place


class DescribeMethod(BaseModel):
    topic: Literal["overview", "sources", "weights", "limits", "unknowns"] = "overview"


TOOL_DESCRIPTIONS = {
    "rank_hubs": (RankHubs, "Rank the 30 sample hubs by hazard events per year (the data) "
                  "and by our severity-weighted estimate, optionally for one region or some "
                  "hazard groups."),
    "place_score": (PlaceScore, "One city (a hub or any US city): each hazard's yearly count "
                    "with its source, the totals, and where it ranks among the hubs in both "
                    "views."),
    "compare_places": (ComparePlaces, "Compare 2-4 cities side by side, with the difference "
                       "and ratio of each compared figure computed for you."),
    "weather_stat": (WeatherStat, "Count days meeting a weather condition at a city's NOAA "
                     "station for a period, with the share of days with a report."),
    "area_hazard": (AreaHazard, "FEMA county data for states or regions: the average county, "
                    "median, average per state and highest counties for a hazard, plus "
                    "differences and ratios between areas. Never totals. No snow."),
    "investment_shortlist": (InvestmentShortlist, "Where to look first for investment: hubs "
                             "with the most hazard events per year, a separate 'worth a look' "
                             "line from our estimate, and what the data cannot tell."),
    "disaster_history": (DisasterHistory, "Federal disaster declarations (OpenFEMA) for a "
                         "city's county since a year, by type, with the latest ones."),
    "weather_by_year": (WeatherByYear, "One weather measure at a city's NOAA station, year by "
                        "year (2016 on), with the average of the first and second half and the "
                        "change, for questions about trends or 'the last 10 years'."),
    "hubs_weather": (HubsWeather, "Rank the 30 sample hubs by one weather measure in one year "
                     "at their NOAA stations (e.g. most total snowfall in 2024)."),
    "unscored_hazards": (UnscoredHazards, "Heat waves and wildfires in a city's county, from "
                         "FEMA. They are NOT part of the score: say so whenever you give them."),
    "describe_method": (DescribeMethod, "How the scores are built: sources, our weights, "
                        "limits and unknowns."),
}


def tool_declarations() -> list[dict]:
    return [{"name": name, "description": desc, "parametersJsonSchema": model.model_json_schema()}
            for name, (model, desc) in TOOL_DESCRIPTIONS.items()]


# ---------- facts (made by code) ----------

class Fact(BaseModel):
    id: str
    label: str
    value: float | None                       # None = not available, never 0 for missing
    unit: str
    view: Literal["data", "estimate"]
    method: Literal["published", "measured", "computed"]
    source: str
    period: str | None = None
    note: str | None = None
    main: bool = True  # set by code: shown before "show all" in the facts table


class ChartBar(BaseModel):
    label: str
    value: float | None  # None = no data: drawn as "no data", never as a zero bar
    unit: str
    fact_id: str
    group: str | None = None  # e.g. the hazard, when places are compared hazard by hazard
    rank: int | None = None   # in ranking charts: the hub's rank, so a gap (1-5, then 12) shows


class Chart(BaseModel):
    """A bar chart built by code from facts (same ids, same values). One view per chart:
    data and our estimate are never drawn on the same bars or axis."""
    id: str
    title: str
    view: Literal["data", "estimate"]
    unit: str
    bars: list[ChartBar]
    series: bool = False  # years in order: every bar drawn, zeros included


# ---------- what Gemini returns (responseJsonSchema) ----------

AnswerType = Literal["ranking", "comparison", "explanation", "weather_stat", "area",
                     "shortlist", "disasters", "method", "clarify", "out_of_scope"]


class DataBlock(BaseModel):
    summary: str = Field(description="2-3 sentences: the figures that matter most, with their "
                         "source. Numbers must match the cited facts.")
    fact_ids: list[str] = Field(default_factory=list,
                                description="Every data fact that supports the answer, also "
                                "ones the text does not mention: they make the facts table")


class EstimateBlock(BaseModel):
    summary: str = Field(description="1-2 sentences, starting with 'Our estimate'. Weighted "
                         "counts, never data.")
    fact_ids: list[str] = Field(default_factory=list,
                                description="Every estimate fact that supports the answer")


class AgentAnswer(BaseModel):
    needs_more_data: bool = Field(False, description="True only if the tool results above "
                                  "cannot answer the question and another tool call would. "
                                  "Then keep the other fields short: they are not shown.")
    missing: str | None = Field(None, max_length=300, description="Only with needs_more_data: "
                                "what is missing (place, measure, period)")
    answer_type: AnswerType
    headline: str = Field(max_length=400, description="One or two sentences, led by the data")
    premise_check: str | None = Field(None, description="Only when the question assumes "
                                      "something the data does not show")
    data: DataBlock
    estimate: EstimateBlock | None = Field(None, description="Null when our estimate does not "
                                           "apply")
    assumptions: list[str] = Field(default_factory=list,
                                   description="How the question was read")
    follow_ups: list[str] = Field(default_factory=list, max_length=3)


# ---------- what the API returns (built by code) ----------

class DataSection(BaseModel):
    is_estimate: Literal[False] = False
    summary: str
    facts: list[Fact]
    sources: list[str]


class EstimateSection(BaseModel):
    is_estimate: Literal[True] = True
    summary: str
    basis: str
    facts: list[Fact]
    uncertainty: list[str] = []  # set by code: our weights are judgement, rank ranges


class DataCoverage(BaseModel):
    """How complete the data behind this answer is (missing data, station gaps), set by code.
    The estimate's own uncertainty (our weights) is in EstimateSection.uncertainty."""
    level: Literal["good", "partial", "poor"]
    reasons: list[str] = []


class Grounding(BaseModel):
    ok: bool
    unmatched_numbers: list[str] = []
    dropped_fact_ids: list[str] = []
    moved: list[str] = []
    problems: list[str] = []
    repaired: bool = False
    repair_reasons: list[str] = []  # why the first answer was sent back
    fallback: bool = False


class ChatAnswer(BaseModel):
    answer_type: AnswerType
    headline: str
    premise_check: str | None = None
    data: DataSection
    estimate: EstimateSection | None = None
    assumptions: list[str] = []
    limits: list[str] = []
    unknowns: list[str] = []
    data_coverage: DataCoverage | None = None  # None when no data was looked up
    hub_note: str | None = None  # set by code on any answer with hub ranks
    follow_ups: list[str] = []


class ToolTrace(BaseModel):
    name: str
    args: dict
    ok: bool
    ms: int
    error: str | None = None


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")


class ChatResponse(BaseModel):
    session_id: str
    answer: ChatAnswer
    grounding: Grounding
    tools: list[ToolTrace]
    timings_ms: dict[str, int]
    model: str
    model_calls: list[dict] = []
    facts: list[Fact] = []    # every fact made in this turn, for the facts table
    charts: list[Chart] = []  # built by code from those facts
