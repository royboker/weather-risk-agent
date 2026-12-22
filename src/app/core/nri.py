"""FEMA National Risk Index: which fields we keep and what a null means. Pure functions.

NRI uses null for more than one reason. The rating field (*_RISKR) says which:
  'Not Applicable'    hazard cannot occur here (hurricane in Denver)      -> not_applicable
  'Insufficient Data' FEMA could not assess it                            -> insufficient_data
  'No Rating'         assessed, nothing expected (Miami winter: freq 0)   -> no_rating (a real zero)
  any other rating    assessed and rated                                  -> rated
"""

from app.config import NRI_HAZARDS

NRI_QUERY_URL = ("https://services.arcgis.com/XG15cJAlne2vxtgt/ArcGIS/rest/services/"
                 "National_Risk_Index_Counties/FeatureServer/0/query")

COUNTY_FIELDS = ["STCOFIPS", "COUNTY", "STATE", "STATEABBRV", "POPULATION", "RISK_SCORE",
                 "RISK_RATNG", "SOVI_SCORE", "RESL_SCORE", "NRI_VER"]
HAZARD_SUFFIXES = ["EVNTS", "AFREQ", "RISKS", "RISKR", "EALS"]

STATUS_BY_RATING = {
    "Not Applicable": "not_applicable",
    "Insufficient Data": "insufficient_data",
    "No Rating": "no_rating",
}


def out_fields() -> list[str]:
    return COUNTY_FIELDS + [f"{h}_{s}" for h in NRI_HAZARDS for s in HAZARD_SUFFIXES]


def hazard_status(rating: str | None) -> str:
    if rating is None or str(rating).strip() == "":
        return "missing"
    return STATUS_BY_RATING.get(str(rating).strip(), "rated")


def split_feature(attrs: dict) -> tuple[tuple, list[tuple]]:
    """One NRI county record -> (county row, [hazard rows]). Nulls stay None."""
    county = tuple(attrs.get(f) for f in COUNTY_FIELDS)
    hazards = []
    for h in NRI_HAZARDS:
        rating = attrs.get(f"{h}_RISKR")
        hazards.append((attrs["STCOFIPS"], h, attrs.get(f"{h}_EVNTS"), attrs.get(f"{h}_AFREQ"),
                        attrs.get(f"{h}_RISKS"), rating, attrs.get(f"{h}_EALS"),
                        hazard_status(rating)))
    return county, hazards
