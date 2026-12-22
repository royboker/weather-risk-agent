-- Weather Risk Agent: data layer (Stage 1)
-- Rule everywhere: NULL means "not reported / not known", never zero.

DROP TABLE IF EXISTS spike;  -- leftover from the Stage 0 spike

-- FEMA National Risk Index (Dec 2025), preloaded for all counties.
CREATE TABLE nri_county (
  stcofips     TEXT PRIMARY KEY,          -- 5-digit county FIPS
  county       TEXT,
  state        TEXT,
  state_abbr   TEXT,
  population   INTEGER,
  risk_score   REAL,
  risk_rating  TEXT,
  sovi_score   REAL,                      -- social vulnerability
  resl_score   REAL,                      -- community resilience
  nri_version  TEXT
);

-- One row per county and hazard. afreq is NULL when FEMA gives none; status says why.
CREATE TABLE nri_hazard (
  stcofips     TEXT NOT NULL REFERENCES nri_county(stcofips),
  hazard       TEXT NOT NULL,             -- HRCN, IFLD, CFLD, TRND, WNTW, ISTM, CWAV, SWND, HAIL
  events       REAL,                      -- recorded events in FEMA's period of record
  afreq        REAL,                      -- annualized frequency (events per year)
  risk_score   REAL,                      -- FEMA risk percentile 0-100 (losses x vulnerability)
  risk_rating  TEXT,                      -- FEMA rating text, e.g. 'Not Applicable'
  eal_score    REAL,                      -- expected annual loss percentile
  status       TEXT NOT NULL CHECK (status IN
                 ('rated', 'no_rating', 'not_applicable', 'insufficient_data', 'missing')),
  PRIMARY KEY (stcofips, hazard)
) WITHOUT ROWID;

-- NOAA GHCN-Daily US stations that reported PRCP and SNOW across 2016-2025 (inventory years).
CREATE TABLE stations (
  id           TEXT PRIMARY KEY,          -- e.g. USW00094846
  name         TEXT,
  state        TEXT,
  lat          REAL NOT NULL,
  lon          REAL NOT NULL,
  elevation_m  REAL,
  is_usw       INTEGER NOT NULL,          -- first-order / airport station
  prcp_first INTEGER, prcp_last INTEGER,
  snow_first INTEGER, snow_last INTEGER,
  tmax_first INTEGER, tmax_last INTEGER,  -- NULL = element never reported
  tmin_first INTEGER, tmin_last INTEGER,
  wsf5_first INTEGER, wsf5_last INTEGER
);
CREATE INDEX stations_lat ON stations(lat);

-- What we measured after downloading a station (rejected candidates too, so they are
-- not downloaded again for the next nearby city). Coverage = share of 2016-2025 days
-- with a value.
CREATE TABLE station_data (
  station_id     TEXT PRIMARY KEY REFERENCES stations(id),
  first_date     TEXT,
  last_obs_date  TEXT,                    -- latest day with any value (the alert job needs it)
  n_rows         INTEGER NOT NULL,
  cov_prcp REAL, cov_snow REAL, cov_tmax REAL, cov_tmin REAL, cov_wsf5 REAL,
  passes_gate    INTEGER NOT NULL,
  missing        TEXT,                    -- JSON list of required elements under 90%
  daily_loaded   INTEGER NOT NULL,        -- 1 when its rows are in daily_obs
  fetched_at     TEXT NOT NULL
);

-- Daily observations, metric units. NULL = NOAA has no value that day.
CREATE TABLE daily_obs (
  station_id  TEXT NOT NULL,
  date        TEXT NOT NULL,              -- YYYY-MM-DD
  prcp_mm     REAL,
  snow_mm     REAL,
  tmax_c      REAL,
  tmin_c      REAL,
  wsf5_ms     REAL,
  PRIMARY KEY (station_id, date)
) WITHOUT ROWID;

-- Resolved places (company hubs and cities asked about). Written last in a load, so a
-- failed load never looks like a cache hit.
CREATE TABLE locations (
  id                   TEXT PRIMARY KEY,  -- slug, e.g. denver-co
  city                 TEXT NOT NULL,
  state                TEXT NOT NULL,
  state_name           TEXT,
  region               TEXT,              -- Census region
  lat                  REAL NOT NULL,
  lon                  REAL NOT NULL,
  population           INTEGER,
  county_fips          TEXT,
  county_name          TEXT,
  station_id           TEXT,
  station_distance_km  REAL,
  status               TEXT NOT NULL CHECK (status IN ('ready', 'partial', 'fema_only')),
  missing_elements     TEXT,              -- JSON list
  selection            TEXT,              -- JSON: candidates tried, their coverage, the reason
  alternatives         TEXT,              -- JSON: other places with the same name
  is_hub               INTEGER NOT NULL DEFAULT 0,
  last_obs_date        TEXT,
  loaded_at            TEXT NOT NULL,
  load_ms              INTEGER,
  timings              TEXT               -- JSON: ms per step of the load
);
CREATE INDEX locations_hub ON locations(is_hub, region);

-- What analysts typed -> resolved location ("chicago" -> chicago-il), for instant cache hits.
CREATE TABLE location_aliases (
  alias        TEXT PRIMARY KEY,
  location_id  TEXT NOT NULL REFERENCES locations(id)
);

-- OpenFEMA disaster declarations (weather types), loaded per county on first use.
CREATE TABLE disasters (
  county_fips       TEXT NOT NULL,
  disaster_number   INTEGER NOT NULL,
  declaration_date  TEXT,
  incident_type     TEXT,
  title             TEXT,
  incident_begin    TEXT,
  incident_end      TEXT,
  declaration_type  TEXT,                 -- DR major disaster, EM emergency, FM fire mgmt
  PRIMARY KEY (county_fips, disaster_number)
);
CREATE TABLE disaster_loads (
  county_fips  TEXT PRIMARY KEY,
  n            INTEGER NOT NULL,          -- 0 is a real answer: no weather declarations
  fetched_at   TEXT NOT NULL
);

-- Provenance: every external call that fed the database.
CREATE TABLE source_log (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  source  TEXT NOT NULL,                  -- noaa | nri | openfema | geocode | fcc
  target  TEXT,
  url     TEXT,
  status  TEXT NOT NULL,                  -- ok | error | empty
  rows    INTEGER,
  ms      INTEGER,
  detail  TEXT,
  at      TEXT NOT NULL
);
