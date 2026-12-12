"""DDL 정본 문장 튜플 (PLAN §6.1·§6.4). 문장별 실행 — executescript 금지(D27)."""

from __future__ import annotations

CORE_STATEMENTS: tuple[str, ...] = (
    """
CREATE TABLE IF NOT EXISTS meta (
  key           TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64),
  value         TEXT NOT NULL,
  updated_at_ms INTEGER NOT NULL CHECK (updated_at_ms >= 0)
) WITHOUT ROWID
""",
    """
CREATE TABLE IF NOT EXISTS tasks (
  task_fp           TEXT PRIMARY KEY
                    CHECK (length(task_fp) = 64 AND task_fp NOT GLOB '*[^0-9a-f]*'),
  task_id           TEXT NOT NULL
                    CHECK (length(task_id) BETWEEN 3 AND 64
                           AND task_id NOT GLOB '*[^A-Za-z0-9._-]*'
                           AND substr(task_id, 1, 1) GLOB '[A-Za-z0-9]'),
  title             TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
  prompt_sha256     TEXT NOT NULL CHECK (length(prompt_sha256) = 64
                                         AND prompt_sha256 NOT GLOB '*[^0-9a-f]*'),
  prompt_bytes      INTEGER NOT NULL CHECK (prompt_bytes BETWEEN 1 AND 32768),
  acceptance_hash   TEXT NOT NULL CHECK (length(acceptance_hash) = 64),
  acceptance_json   TEXT NOT NULL CHECK (length(acceptance_json) BETWEEN 2 AND 8192),
  forbidden_tags_json TEXT NOT NULL CHECK (length(forbidden_tags_json) <= 200),
  repo_head         TEXT NOT NULL CHECK (length(repo_head) IN (0, 40, 64)),
  max_cost_micros   INTEGER NOT NULL CHECK (max_cost_micros BETWEEN 1 AND 1000000000000),
  notes_hash        TEXT NOT NULL CHECK (length(notes_hash) = 64),
  first_seen_ms     INTEGER NOT NULL CHECK (first_seen_ms >= 0),
  updated_at_ms     INTEGER NOT NULL CHECK (updated_at_ms >= first_seen_ms)
)
""",
    """
CREATE INDEX IF NOT EXISTS idx_tasks_task_id ON tasks (task_id, first_seen_ms DESC)
""",
    """
CREATE TABLE IF NOT EXISTS attempts (
  attempt_id        TEXT PRIMARY KEY
                    CHECK (length(attempt_id) = 24
                           AND substr(attempt_id, 1, 4) = 'att-'
                           AND substr(attempt_id, 5) NOT GLOB '*[^0-9a-f]*'),
  attempt_seq       INTEGER NOT NULL CHECK (attempt_seq >= 1),
  task_fp           TEXT NOT NULL REFERENCES tasks(task_fp) ON DELETE RESTRICT,
  task_id           TEXT NOT NULL CHECK (length(task_id) BETWEEN 3 AND 64),
  idem_key          TEXT NOT NULL CHECK (length(idem_key) = 64
                                         AND idem_key NOT GLOB '*[^0-9a-f]*'),
  mode              TEXT NOT NULL CHECK (mode IN ('local','cloud')),
  status            TEXT NOT NULL
                    CHECK (status IN ('planned','fired','collected','unconfirmed','failed','blocked')),
  approval_hash     TEXT CHECK (approval_hash IS NULL OR length(approval_hash) = 64),
  budget_reservation_id TEXT CHECK (budget_reservation_id IS NULL
                                    OR length(budget_reservation_id) BETWEEN 1 AND 200),
  budget_est_micros INTEGER NOT NULL DEFAULT 0 CHECK (budget_est_micros >= 0),
  budget_settled    INTEGER NOT NULL DEFAULT 0 CHECK (budget_settled IN (0,1)),
  cost_micros       INTEGER CHECK (cost_micros IS NULL
                                OR (cost_micros >= 0 AND cost_micros <= 1000000000000)),
  cost_source       TEXT CHECK (cost_source IS NULL
                                OR cost_source IN ('headless_json','estimate','none','unknown')),
  exit_code         INTEGER CHECK (exit_code IS NULL OR exit_code BETWEEN -1 AND 255),
  session_id        TEXT CHECK (session_id IS NULL OR length(session_id) <= 200),
  session_url       TEXT CHECK (session_url IS NULL OR length(session_url) <= 512),
  evidence_path     TEXT CHECK (evidence_path IS NULL OR length(evidence_path) <= 1024),
  evidence_sha256   TEXT CHECK (evidence_sha256 IS NULL OR length(evidence_sha256) = 64),
  stdout_path       TEXT CHECK (stdout_path IS NULL OR length(stdout_path) <= 1024),
  stderr_path       TEXT CHECK (stderr_path IS NULL OR length(stderr_path) <= 1024),
  error_code        TEXT CHECK (error_code IS NULL OR error_code GLOB 'CFB-[UDGX][0-9][0-9][0-9]'),
  warnings_json     TEXT NOT NULL DEFAULT '[]' CHECK (length(warnings_json) <= 4000),
  pre_hashes_json   TEXT NOT NULL DEFAULT '{}' CHECK (length(pre_hashes_json) <= 20000),
  created_ms        INTEGER NOT NULL CHECK (created_ms >= 0),
  updated_ms        INTEGER NOT NULL CHECK (updated_ms >= created_ms),
  finished_ms       INTEGER CHECK (finished_ms IS NULL OR finished_ms >= created_ms),
  UNIQUE (task_id, attempt_seq),
  CHECK (cost_source IS NOT NULL OR cost_micros IS NULL),
  CHECK ((status IN ('planned','fired','unconfirmed') AND finished_ms IS NULL)
      OR (status IN ('collected','failed','blocked') AND finished_ms IS NOT NULL)),
  CHECK (status IN ('planned','fired','unconfirmed','collected') OR error_code IS NOT NULL)
)
""",
    """
CREATE UNIQUE INDEX IF NOT EXISTS uq_attempts_live_idem
  ON attempts (idem_key)
  WHERE status IN ('planned','fired','collected','unconfirmed')
""",
    """
CREATE INDEX IF NOT EXISTS idx_attempts_status ON attempts (status, created_ms DESC)
""",
    """
CREATE INDEX IF NOT EXISTS idx_attempts_task   ON attempts (task_id, attempt_seq DESC)
""",
    """
CREATE INDEX IF NOT EXISTS idx_attempts_idem   ON attempts (idem_key)
""",
    """
CREATE TABLE IF NOT EXISTS acceptance_results (
  attempt_id   TEXT NOT NULL REFERENCES attempts(attempt_id) ON DELETE RESTRICT,
  revision     INTEGER NOT NULL CHECK (revision >= 1),
  criterion_id TEXT NOT NULL CHECK (length(criterion_id) BETWEEN 1 AND 32),
  verdict      TEXT NOT NULL CHECK (verdict IN ('pass','fail','unverified')),
  detail       TEXT NOT NULL CHECK (length(detail) <= 500),
  measured_json TEXT NOT NULL DEFAULT '{}' CHECK (length(measured_json) <= 4000),
  at_ms        INTEGER NOT NULL CHECK (at_ms >= 0),
  PRIMARY KEY (attempt_id, revision, criterion_id)
) WITHOUT ROWID
""",
    """
CREATE TABLE IF NOT EXISTS calls (
  call_id    INTEGER PRIMARY KEY AUTOINCREMENT,
  at_ms      INTEGER NOT NULL CHECK (at_ms >= 0),
  task_id    TEXT NOT NULL CHECK (length(task_id) BETWEEN 1 AND 64),
  attempt_id TEXT REFERENCES attempts(attempt_id) ON DELETE RESTRICT,
  mode       TEXT NOT NULL CHECK (mode IN ('local','cloud')),
  outcome    TEXT NOT NULL CHECK (outcome IN ('fired','refused'))
)
""",
    """
CREATE INDEX IF NOT EXISTS idx_calls_at   ON calls (at_ms DESC)
""",
    """
CREATE INDEX IF NOT EXISTS idx_calls_task ON calls (task_id, at_ms DESC)
""",
    """
CREATE TABLE IF NOT EXISTS approvals (
  approval_hash     TEXT PRIMARY KEY
                    CHECK (length(approval_hash) = 64
                           AND approval_hash NOT GLOB '*[^0-9a-f]*'),
  task_id           TEXT NOT NULL CHECK (length(task_id) BETWEEN 3 AND 64),
  prompt_sha256     TEXT NOT NULL CHECK (length(prompt_sha256) = 64),
  repo_head         TEXT NOT NULL CHECK (length(repo_head) IN (0, 40, 64)),
  forbidden_tags_json TEXT NOT NULL CHECK (length(forbidden_tags_json) <= 200),
  reason            TEXT NOT NULL CHECK (length(reason) BETWEEN 8 AND 500),
  actor             TEXT NOT NULL CHECK (length(actor) BETWEEN 1 AND 64),
  granted_ms        INTEGER NOT NULL CHECK (granted_ms >= 0),
  expires_ms        INTEGER NOT NULL CHECK (expires_ms > granted_ms),
  used_attempt_id   TEXT REFERENCES attempts(attempt_id) ON DELETE RESTRICT,
  note              TEXT CHECK (note IS NULL OR length(note) <= 500)
)
""",
    """
CREATE UNIQUE INDEX IF NOT EXISTS uq_approvals_use
  ON approvals (used_attempt_id) WHERE used_attempt_id IS NOT NULL
""",
    """
CREATE TABLE IF NOT EXISTS audit_events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  at_ms        INTEGER NOT NULL CHECK (at_ms >= 0),
  event_type   TEXT NOT NULL
               CHECK (event_type IN ('init','plan','approve','fire_requested','fire_refused',
                                     'fired','collected','reconcile','resolve','report',
                                     'repair','override')),
  task_id      TEXT,
  attempt_id   TEXT REFERENCES attempts(attempt_id) ON DELETE RESTRICT,
  actor        TEXT NOT NULL CHECK (length(actor) BETWEEN 1 AND 64),
  payload_json TEXT NOT NULL CHECK (length(payload_json) <= 65536),
  prev_hash    TEXT NOT NULL CHECK (length(prev_hash) = 64),
  hash         TEXT NOT NULL UNIQUE CHECK (length(hash) = 64)
)
""",
    """
CREATE INDEX IF NOT EXISTS idx_audit_attempt ON audit_events (attempt_id, id)
""",
    """
CREATE INDEX IF NOT EXISTS idx_audit_type    ON audit_events (event_type, id)
""",
    """
CREATE TABLE IF NOT EXISTS immutability_guard (
  kind        TEXT NOT NULL CHECK (kind IN ('attempt','approval','task')),
  guard_key   TEXT NOT NULL CHECK (length(guard_key) BETWEEN 1 AND 200),
  fingerprint TEXT NOT NULL CHECK (length(fingerprint) <= 512),
  recorded_ms INTEGER NOT NULL CHECK (recorded_ms >= 0),
  PRIMARY KEY (kind, guard_key)
) WITHOUT ROWID
""",
    """
CREATE VIEW IF NOT EXISTS v_live_attempts AS
SELECT a.* FROM attempts a
WHERE a.status IN ('planned','fired','collected','unconfirmed')
""",
    """
CREATE VIEW IF NOT EXISTS v_latest_attempt AS
SELECT a.* FROM attempts a
JOIN (SELECT task_id, MAX(attempt_seq) AS mx FROM attempts GROUP BY task_id) m
  ON a.task_id = m.task_id AND a.attempt_seq = m.mx
""",
    """
CREATE VIEW IF NOT EXISTS v_attempt_costs AS
SELECT task_id, mode, status,
       COUNT(*) AS attempts,
       COALESCE(SUM(cost_micros), 0) AS cost_micros
FROM attempts GROUP BY task_id, mode, status
""",
)

TRIGGER_STATEMENTS: tuple[str, ...] = (
    """
CREATE TRIGGER IF NOT EXISTS audit_events_no_update
BEFORE UPDATE ON audit_events BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
BEFORE DELETE ON audit_events BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS acceptance_results_no_update
BEFORE UPDATE ON acceptance_results BEGIN
  SELECT RAISE(ABORT, 'acceptance_results is append-only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS acceptance_results_no_delete
BEFORE DELETE ON acceptance_results BEGIN
  SELECT RAISE(ABORT, 'acceptance_results is append-only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS calls_no_update
BEFORE UPDATE ON calls BEGIN
  SELECT RAISE(ABORT, 'calls is append-only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS calls_no_delete
BEFORE DELETE ON calls BEGIN
  SELECT RAISE(ABORT, 'calls is append-only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS approvals_use_once
BEFORE UPDATE ON approvals
WHEN OLD.used_attempt_id IS NOT NULL
  OR NEW.used_attempt_id IS NULL
  OR NEW.approval_hash <> OLD.approval_hash
  OR NEW.task_id <> OLD.task_id
  OR NEW.prompt_sha256 <> OLD.prompt_sha256
  OR NEW.repo_head <> OLD.repo_head
  OR NEW.reason <> OLD.reason
  OR NEW.expires_ms <> OLD.expires_ms
BEGIN
  SELECT RAISE(ABORT, 'approvals: single-use only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS approvals_no_delete
BEFORE DELETE ON approvals BEGIN
  SELECT RAISE(ABORT, 'approvals is append-only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS attempts_no_delete
BEFORE DELETE ON attempts BEGIN
  SELECT RAISE(ABORT, 'attempts is append-only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS attempts_identity_guard
BEFORE UPDATE ON attempts
WHEN NEW.attempt_id <> OLD.attempt_id
  OR NEW.task_id <> OLD.task_id
  OR NEW.attempt_seq <> OLD.attempt_seq
  OR NEW.idem_key <> OLD.idem_key
  OR NEW.mode <> OLD.mode
  OR NEW.created_ms <> OLD.created_ms
  OR NEW.approval_hash IS NOT OLD.approval_hash
BEGIN
  SELECT RAISE(ABORT, 'attempts: identity columns are immutable');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS attempts_state_guard
BEFORE UPDATE OF status ON attempts
WHEN NEW.status <> OLD.status AND NOT (
     (OLD.status = 'planned'     AND NEW.status IN ('fired','failed','blocked','unconfirmed'))
  OR (OLD.status = 'fired'       AND NEW.status IN ('collected','failed','unconfirmed'))
  OR (OLD.status = 'unconfirmed' AND NEW.status IN ('collected','failed'))
)
BEGIN
  SELECT RAISE(ABORT, 'attempts: illegal state transition');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS attempts_time_guard
BEFORE UPDATE ON attempts
WHEN NEW.updated_ms < OLD.updated_ms
BEGIN
  SELECT RAISE(ABORT, 'attempts: updated_ms must not decrease');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS attempts_no_replace
BEFORE INSERT ON attempts
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'attempt' AND g.guard_key = NEW.attempt_id)
BEGIN
  SELECT RAISE(ABORT, 'attempts: row exists (REPLACE forbidden)');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS attempts_guard_record
AFTER INSERT ON attempts
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('attempt', NEW.attempt_id, NEW.idem_key, NEW.created_ms);
END
""",
    """
CREATE TRIGGER IF NOT EXISTS approvals_no_replace
BEFORE INSERT ON approvals
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'approval' AND g.guard_key = NEW.approval_hash)
BEGIN
  SELECT RAISE(ABORT, 'approvals: row exists (REPLACE forbidden)');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS approvals_guard_record
AFTER INSERT ON approvals
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('approval', NEW.approval_hash, NEW.prompt_sha256, NEW.granted_ms);
END
""",
    """
CREATE TRIGGER IF NOT EXISTS tasks_no_overwrite
BEFORE INSERT ON tasks
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'task' AND g.guard_key = NEW.task_fp
               AND g.fingerprint <> (NEW.prompt_sha256 || ':' || NEW.acceptance_hash
                                     || ':' || NEW.max_cost_micros || ':' || NEW.notes_hash))
BEGIN
  SELECT RAISE(ABORT, 'tasks: snapshot content differs');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS tasks_guard_record
AFTER INSERT ON tasks
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('task', NEW.task_fp, NEW.prompt_sha256 || ':' || NEW.acceptance_hash
          || ':' || NEW.max_cost_micros || ':' || NEW.notes_hash, NEW.first_seen_ms);
END
""",
    """
CREATE TRIGGER IF NOT EXISTS tasks_no_update
BEFORE UPDATE ON tasks BEGIN
  SELECT RAISE(ABORT, 'tasks is append-only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS tasks_no_delete
BEFORE DELETE ON tasks BEGIN
  SELECT RAISE(ABORT, 'tasks is append-only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS immutability_guard_no_update
BEFORE UPDATE ON immutability_guard BEGIN
  SELECT RAISE(ABORT, 'immutability_guard is append-only');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS immutability_guard_no_delete
BEFORE DELETE ON immutability_guard BEGIN
  SELECT RAISE(ABORT, 'immutability_guard is append-only');
END
""",
)
