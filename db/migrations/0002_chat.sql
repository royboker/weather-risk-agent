-- Stage 3: agent sessions and the daily cap on Gemini calls.

-- One row per conversation. The id is 128-bit random, made by the server.
CREATE TABLE chat_sessions (
  id          TEXT PRIMARY KEY,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  turns       INTEGER NOT NULL DEFAULT 0
);

-- One row per question. answer_json is the ChatAnswer the user saw; places_json lists the
-- places resolved in this turn, so follow-ups like "and Houston?" have context. Numbers are
-- never reused from here: a follow-up calls the tools again.
CREATE TABLE chat_turns (
  session_id    TEXT NOT NULL REFERENCES chat_sessions(id),
  turn          INTEGER NOT NULL,
  user_message  TEXT NOT NULL,
  answer_json   TEXT NOT NULL,
  places_json   TEXT,
  tools_json    TEXT,
  grounded      INTEGER NOT NULL,
  ms            INTEGER,
  created_at    TEXT NOT NULL,
  PRIMARY KEY (session_id, turn)
) WITHOUT ROWID;

-- Gemini calls per UTC day, counted on every call (tools, final, repair, retry).
CREATE TABLE usage_daily (
  day           TEXT PRIMARY KEY,           -- YYYY-MM-DD (UTC)
  gemini_calls  INTEGER NOT NULL DEFAULT 0,
  questions     INTEGER NOT NULL DEFAULT 0,
  limited       INTEGER NOT NULL DEFAULT 0  -- questions refused by the cap
);
