PRAGMA journal_mode = WAL;
PRAGMA synchronous  = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 10000;
PRAGMA auto_vacuum  = INCREMENTAL;

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS users (
  id                  INTEGER PRIMARY KEY,
  tg_id               INTEGER NOT NULL UNIQUE,
  username            TEXT,
  first_name          TEXT,
  last_name           TEXT,
  photo_url           TEXT,
  role                TEXT    NOT NULL DEFAULT 'user' CHECK (role IN ('user','admin')),
  is_active           INTEGER NOT NULL DEFAULT 1    CHECK (is_active IN (0,1)),
  storage_quota_bytes INTEGER NOT NULL DEFAULT 5368709120 CHECK (storage_quota_bytes > 0),
  storage_used_bytes  INTEGER NOT NULL DEFAULT 0    CHECK (storage_used_bytes >= 0),
  ai_token_limit      INTEGER NOT NULL DEFAULT 2000000  CHECK (ai_token_limit >= 0),
  ai_tokens_used      INTEGER NOT NULL DEFAULT 0    CHECK (ai_tokens_used >= 0),
  api_key_enc         BLOB,
  api_key_hint        TEXT,
  created_at          INTEGER NOT NULL DEFAULT (CAST(strftime('%s','now') AS INTEGER)),
  last_seen_at        INTEGER
) STRICT;

CREATE TABLE IF NOT EXISTS temp_projects (
  id             TEXT PRIMARY KEY,
  user_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title          TEXT,
  prompt         TEXT    NOT NULL,
  status         TEXT    NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending','generating','ready','failed','expired','deleted')),
  dir_path       TEXT,
  zip_path       TEXT,
  zip_size_bytes INTEGER,
  file_count     INTEGER,
  model          TEXT,
  error          TEXT,
  created_at     INTEGER NOT NULL,
  started_at     INTEGER,
  finished_at    INTEGER,
  expires_at     INTEGER NOT NULL,
  deleted_at     INTEGER
) STRICT;

CREATE INDEX IF NOT EXISTS idx_tp_expiry ON temp_projects(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_tp_user   ON temp_projects(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS files (
  id            TEXT PRIMARY KEY,
  user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  original_name TEXT    NOT NULL,
  stored_path   TEXT    NOT NULL,
  size_bytes    INTEGER NOT NULL CHECK (size_bytes >= 0),
  sha256        TEXT    NOT NULL,
  mime          TEXT,
  status        TEXT    NOT NULL DEFAULT 'active'
                CHECK (status IN ('active','deleted','quarantined')),
  created_at    INTEGER NOT NULL,
  deleted_at    INTEGER
) STRICT;

CREATE UNIQUE INDEX IF NOT EXISTS uq_files_stored ON files(stored_path);
CREATE INDEX IF NOT EXISTS idx_files_user   ON files(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_files_status ON files(status, created_at);

CREATE TABLE IF NOT EXISTS ai_usage_logs (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id           INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  temp_project_id   TEXT REFERENCES temp_projects(id) ON DELETE SET NULL,
  model             TEXT    NOT NULL,
  key_source        TEXT    NOT NULL CHECK (key_source IN ('user','shared','mock')),
  prompt_tokens     INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  total_tokens      INTEGER NOT NULL DEFAULT 0,
  cache_hit_tokens  INTEGER NOT NULL DEFAULT 0,
  cost_usd_micros   INTEGER NOT NULL DEFAULT 0,
  latency_ms        INTEGER,
  http_status       INTEGER,
  status            TEXT    NOT NULL CHECK (status IN ('ok','error')),
  error_code        TEXT,
  created_at        INTEGER NOT NULL,
  created_day       TEXT GENERATED ALWAYS AS (date(created_at,'unixepoch')) STORED
) STRICT;

CREATE INDEX IF NOT EXISTS idx_usage_user_day ON ai_usage_logs(user_id, created_day);
CREATE INDEX IF NOT EXISTS idx_usage_project  ON ai_usage_logs(temp_project_id);

CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  ip         TEXT,
  user_agent TEXT
) STRICT;

CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_exp  ON sessions(expires_at);

PRAGMA user_version = 1;
