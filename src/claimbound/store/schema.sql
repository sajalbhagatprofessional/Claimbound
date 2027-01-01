-- Claimbound schema, version 1. Times are UTC ISO 8601 strings. Money is whole micro-dollars.

CREATE TABLE runs (
  id TEXT PRIMARY KEY,                -- "run_" plus 16 random hex characters
  request_key TEXT UNIQUE,            -- from the caller, so a repeated call finds this run
  question TEXT NOT NULL,
  request_json TEXT NOT NULL,         -- the validated request, never changed
  config_json TEXT NOT NULL,          -- models and settings used; never keys
  status TEXT NOT NULL CHECK (status IN
    ('awaiting_approval','queued','running','paused','done','failed','cancelled')),
  stop_reason TEXT,
  kind TEXT,                          -- lookup, compare, list or open; set by the plan
  depth TEXT,                         -- set by the plan when the request says auto
  round INTEGER NOT NULL DEFAULT 0,
  limit_micros INTEGER NOT NULL,
  limit_seconds INTEGER NOT NULL,
  limit_requests INTEGER,             -- empty means no limit
  active_seconds REAL NOT NULL DEFAULT 0, -- running time, excluding pauses
  created_at TEXT NOT NULL,
  finished_at TEXT,
  runner_id TEXT,                     -- which process owns the run
  lease_until TEXT                    -- the owner must renew this
);

CREATE TABLE subquestions (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  text TEXT NOT NULL,
  importance INTEGER NOT NULL CHECK (importance BETWEEN 1 AND 3), -- 3 is essential
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','partial','answered','dropped')),
  added_in_round INTEGER NOT NULL,
  UNIQUE (run_id, text)
);

CREATE TABLE jobs (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK (kind IN ('plan','search','fetch','read','check','review','write','draft')),
  key TEXT NOT NULL,                  -- same work, same key, so it is never queued twice
  input_json TEXT NOT NULL,
  result_json TEXT,                   -- for plan, review, write and draft jobs
  status TEXT NOT NULL DEFAULT 'ready' CHECK (status IN ('ready','running','done','failed')),
  attempts INTEGER NOT NULL DEFAULT 0,
  not_before TEXT,
  error TEXT,
  UNIQUE (run_id, kind, key)
);
CREATE INDEX jobs_next ON jobs(run_id, status, kind, id);

CREATE TABLE searches (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  subquestion_id INTEGER NOT NULL REFERENCES subquestions(id) ON DELETE CASCADE,
  service TEXT NOT NULL,
  query TEXT NOT NULL,
  results_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE sources (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  url TEXT NOT NULL,                  -- cleaned address that was requested
  final_url TEXT,                     -- address after redirects; this one is cited
  status TEXT NOT NULL CHECK (status IN ('ok','blocked','robots','failed','unsupported')),
  http_status INTEGER,
  detail TEXT,
  title TEXT,
  published_at TEXT,
  fetched_at TEXT NOT NULL,
  text_sha256 TEXT,                   -- name of the saved text file
  site TEXT NOT NULL,                 -- registered domain, such as example.co.uk
  user_generated INTEGER NOT NULL DEFAULT 0,
  canonical_url TEXT,                 -- the page's own statement of its main address
  copy_group INTEGER,                 -- pages with nearly the same text share a number
  UNIQUE (run_id, url)
);

CREATE TABLE claims (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  subquestion_id INTEGER NOT NULL REFERENCES subquestions(id) ON DELETE CASCADE,
  text TEXT NOT NULL,
  item TEXT,                          -- the thing described, for "list every X" questions
  verdict TEXT NOT NULL DEFAULT 'unverified'
    CHECK (verdict IN ('supported','disputed','unverified')),
  merged_into INTEGER REFERENCES claims(id)
);

CREATE TABLE evidence (
  id INTEGER PRIMARY KEY,
  claim_id INTEGER NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
  quote TEXT NOT NULL,                -- copied from the saved page, not from the model
  start INTEGER NOT NULL,             -- character positions in the saved text
  end INTEGER NOT NULL,
  judgment TEXT NOT NULL DEFAULT 'pending'
    CHECK (judgment IN ('pending','supports','contradicts','unrelated','not_sure')),
  reason TEXT,
  checker TEXT,                       -- model and prompt version
  UNIQUE (claim_id, source_id, start, end)
);

CREATE TABLE conflicts (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  claim_a INTEGER NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  claim_b INTEGER NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  about TEXT NOT NULL,
  confirmed INTEGER NOT NULL DEFAULT 0, -- 1 once the checker agrees
  CHECK (claim_a < claim_b),
  UNIQUE (run_id, claim_a, claim_b)
);

CREATE TABLE spending (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  service TEXT NOT NULL,
  model TEXT,
  reserved_micros INTEGER NOT NULL,
  actual_micros INTEGER,              -- empty until the cost is known
  input_tokens INTEGER,
  output_tokens INTEGER,
  state TEXT NOT NULL CHECK (state IN ('reserved','settled','released','unknown')),
  created_at TEXT NOT NULL
);

CREATE TABLE quotas (                  -- shared by every run on this machine
  account TEXT NOT NULL,               -- a setup name from config, never a key
  window_start TEXT NOT NULL,
  window_seconds INTEGER NOT NULL,     -- 60 or 86400
  requests INTEGER NOT NULL DEFAULT 0,
  blocked_until TEXT,
  PRIMARY KEY (account, window_seconds, window_start)
);

CREATE TABLE events (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  at TEXT NOT NULL,
  kind TEXT NOT NULL,
  data_json TEXT NOT NULL              -- never keys or full prompts
);
