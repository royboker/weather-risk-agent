-- Site password: wrong attempts per address per hour, so the shared password can't be guessed
-- quickly. The address is hashed (sha256) and never stored; rows older than a day are deleted.
CREATE TABLE login_failures (
  key    TEXT NOT NULL,             -- sha256 of "login|" + the address, first 32 hex characters
  hour   TEXT NOT NULL,             -- YYYY-MM-DDTHH (UTC)
  wrong  INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (key, hour)
) WITHOUT ROWID;
