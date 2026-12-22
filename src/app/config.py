"""Fixed settings for data loading. Every number here is a stated assumption."""

from datetime import date

# NOAA daily observations: stored from WINDOW_START up to the latest day NOAA has.
WINDOW_START = date(2016, 1, 1)
# Coverage is judged on complete years only, so a partial year or a station that
# stopped reporting cannot look complete.
GATE_START = date(2016, 1, 1)
GATE_END = date(2025, 12, 31)

ELEMENTS = ("PRCP", "SNOW", "TMAX", "TMIN", "WSF5")
# A station passes when each of these has a value on at least MIN_COVERAGE of gate days.
# WSF5 (fastest 5-second gust) is mostly recorded at airport stations: flagged, never required.
GATE_ELEMENTS = ("PRCP", "SNOW", "TMAX", "TMIN")
MIN_COVERAGE = 0.90
# A station whose last observation is older than this is treated as not current.
STALE_AFTER_DAYS = 60

MAX_STATION_KM = 50.0
MAX_STATION_TRIES = 3
# NOAA answered 125 of 133 station downloads within 28 s (most within 10 s); the rest came in
# a slow spell on 22 Dec: 80-113 s, or a 524 error after 125 s. Past this we stop waiting:
# nothing is saved and the next question tries again (the same stations then took 2-4 s).
NOAA_TIMEOUT_S = 35.0

# FEMA National Risk Index hazards we keep (prefix of the NRI field names).
NRI_HAZARDS = {
    "HRCN": "hurricane",
    "IFLD": "inland flood",
    "CFLD": "coastal flood",
    "TRND": "tornado",
    "WNTW": "winter weather",
    "ISTM": "ice storm",
    "CWAV": "cold wave",
    "SWND": "strong wind",
    "HAIL": "hail",
    # Stored but not in the score (shown only when asked): heat rarely closes a hub, and
    # FEMA's wildfire frequency is a yearly burn chance, not a count of events.
    "HWAV": "heat wave",
    "WFIR": "wildfire",
}

# OpenFEMA incident types that count as weather disruption evidence.
WEATHER_INCIDENT_TYPES = (
    "Hurricane", "Tropical Storm", "Typhoon", "Coastal Storm", "Flood", "Severe Storm",
    "Severe Storm(s)", "Tornado", "Winter Storm", "Severe Ice Storm", "Snowstorm",
    "Freezing", "Mud/Landslide",
)
DISASTERS_SINCE = "2000-01-01"
