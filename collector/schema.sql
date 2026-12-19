-- Cloudflare D1 schema for anonymous AI DJ feedback & pro tuning events
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  schema_version INTEGER NOT NULL,
  ts_month TEXT NOT NULL,
  signal TEXT NOT NULL,
  style TEXT NOT NULL,
  bpm_bucket TEXT NOT NULL,
  bpm_rel TEXT NOT NULL,
  camelot_bucket TEXT NOT NULL,
  from_outro_type TEXT NOT NULL,
  to_intro_type TEXT NOT NULL,
  genre_mode TEXT NOT NULL,
  timing_mode TEXT NOT NULL,
  client_tier TEXT NOT NULL DEFAULT 'standard',
  label INTEGER NOT NULL,
  weight REAL NOT NULL,
  note TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_created_at ON events(created_at);
CREATE INDEX IF NOT EXISTS idx_events_signal ON events(signal);
