"""quota-pool-guard 스키마 — DDL 정본 (`docs/PLAN.md` §5.3).

`DDL_SQL`은 PLAN.md §5.3의 SQL 블록을 **문자열 그대로** 옮긴 것이다. 문장 분리는
`split_statements()`가 하며, `SCHEMA_SQL`은 그 파생값(`";\n".join`)이다.
`executescript()`는 시작 전에 암묵적 COMMIT을 하므로 쓰지 않는다(§5.2).
"""

from __future__ import annotations

import re

APPLICATION_ID = 0x51504731          # 'QPG1'
SCHEMA_VERSION = 1

TOOL_NAME = "quota-pool-guard"

TABLE_NAMES: tuple[str, ...] = (
    "meta",
    "chain",
    "snapshots",
    "pools",
    "plans",
    "allocations",
    "holds",
    "releases",
    "decisions",
    "usage_events",
    "anomalies",
    "ingest_runs",
    "freeze_effects",
    "immutability_guard",
)

INDEX_NAMES: tuple[str, ...] = (
    "idx_decisions_at",
    "idx_decisions_pool",
    "idx_events_at",
    "idx_events_pool",
    "idx_holds_expiry",
    "idx_holds_pool",
    "idx_ingest_time",
    "idx_plans_time",
    "idx_snapshots_time",
    "uq_anomalies_day",
    "uq_chain_hash",
    "uq_events_source_key",
    "uq_releases_hold",
    "uq_snapshots_origin",
)

VIEW_NAMES: tuple[str, ...] = (
    "v_latest_weekly",
    "v_latest_session",
    "v_snapshot_pairs",
    "v_unreleased_holds",
    "v_pool_usage",
    "v_chain_tip",
    "v_decisions_daily",
)

TRIGGER_NAMES: tuple[str, ...] = (
    "snapshots_no_update",
    "snapshots_no_delete",
    "snapshots_no_replace",
    "snapshots_guard_record",
    "plans_no_update",
    "plans_no_delete",
    "plans_no_replace",
    "plans_guard_record",
    "holds_no_update",
    "holds_no_delete",
    "holds_no_replace",
    "holds_guard_record",
    "releases_no_update",
    "releases_no_delete",
    "releases_no_replace",
    "releases_guard_record",
    "decisions_no_update",
    "decisions_no_delete",
    "decisions_no_replace",
    "decisions_guard_record",
    "usage_events_no_update",
    "usage_events_no_delete",
    "usage_events_no_replace",
    "usage_events_guard_record",
    "anomalies_no_update",
    "anomalies_no_delete",
    "anomalies_no_replace",
    "anomalies_guard_record",
    "chain_no_update",
    "chain_no_delete",
    "chain_contiguous",
    "chain_no_replace",
    "chain_guard_record",
    "allocations_no_update",
    "allocations_no_delete",
    "allocations_no_replace",
    "allocations_guard_record",
    "freeze_effects_no_update",
    "freeze_effects_no_delete",
    "freeze_effects_no_replace",
    "freeze_effects_guard_record",
    "immutability_guard_no_update",
    "immutability_guard_no_delete",
    "holds_expiry_required",
    "holds_pool_known",
    "releases_after_hold",
    "releases_no_double",
    "decisions_hold_expiry",
    "decisions_rule_prefix",
    "anomalies_severity_ladder",
    "snapshots_no_future",
    "snapshots_no_origin_duplicate",
    "usage_events_no_source_key_duplicate",
    "anomalies_no_day_duplicate",
    "chain_no_hash_duplicate",
    "immutability_guard_no_replace",
    "pools_reserve_only_interactive_insert",
    "pools_reserve_only_interactive_update",
)

DDL_SQL = r"""
-- quota-pool-guard schema v1 (QPG1) — v1.1 (2026-12-14 적대적 감사 후)
-- 정수 단위: ppm = 1/1_000_000 (100% = 1000000), micro = USD 1/1_000_000.
-- 모든 시각은 unix epoch 초(정수). 금액·비율에 REAL을 쓰지 않는다.
-- 모든 INTEGER 열은 열 수준 CHECK(typeof(x) = 'integer' OR x IS NULL)을 갖는다:
--   SQLite의 INTEGER affinity는 4242.5를 REAL로 그대로 보관하므로(affinity는 손실 없이
--   변환될 때만 바꾼다) BETWEEN 검사만으로는 REAL이 통과한다. v1.0의 구멍이었다.

CREATE TABLE IF NOT EXISTS meta (
  key        TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64),
  value      TEXT NOT NULL CHECK (length(value) <= 4096),
  updated_at INTEGER CHECK (updated_at IS NULL OR typeof(updated_at) = 'integer') NOT NULL CHECK (updated_at >= 0)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS chain (
  seq            INTEGER CHECK (seq IS NULL OR typeof(seq) = 'integer') PRIMARY KEY CHECK (seq >= 1),
  at             INTEGER CHECK (at IS NULL OR typeof(at) = 'integer') NOT NULL CHECK (at >= 0),
  kind           TEXT NOT NULL CHECK (kind IN
                   ('init','snapshot','plan','decision','hold','release','event','anomaly','ingest','repair')),
  entity_id      TEXT NOT NULL CHECK (length(entity_id) BETWEEN 1 AND 64),
  payload_sha256 TEXT NOT NULL CHECK (length(payload_sha256) = 64
                                      AND payload_sha256 NOT GLOB '*[^0-9a-f]*'),
  prev_hash      TEXT NOT NULL CHECK (length(prev_hash) IN (0, 64)),
  hash           TEXT NOT NULL CHECK (length(hash) = 64 AND hash NOT GLOB '*[^0-9a-f]*')
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_chain_hash ON chain(hash);

CREATE TABLE IF NOT EXISTS snapshots (
  snapshot_id        TEXT PRIMARY KEY CHECK (length(snapshot_id) = 32
                                             AND snapshot_id NOT GLOB '*[^0-9a-f]*'),
  captured_at        INTEGER CHECK (captured_at IS NULL OR typeof(captured_at) = 'integer') NOT NULL CHECK (captured_at >= 0),
  weekly_used_ppm    INTEGER CHECK (weekly_used_ppm IS NULL OR typeof(weekly_used_ppm) = 'integer') CHECK (weekly_used_ppm IS NULL
                                    OR weekly_used_ppm BETWEEN 0 AND 1000000),
  session_used_ppm   INTEGER CHECK (session_used_ppm IS NULL OR typeof(session_used_ppm) = 'integer') CHECK (session_used_ppm IS NULL
                                    OR session_used_ppm BETWEEN 0 AND 1000000),
  weekly_reset_at    INTEGER CHECK (weekly_reset_at IS NULL OR typeof(weekly_reset_at) = 'integer') CHECK (weekly_reset_at IS NULL OR weekly_reset_at > 0),
  session_reset_at   INTEGER CHECK (session_reset_at IS NULL OR typeof(session_reset_at) = 'integer') CHECK (session_reset_at IS NULL OR session_reset_at > 0),
  promo_credit_micro INTEGER CHECK (promo_credit_micro IS NULL OR typeof(promo_credit_micro) = 'integer') CHECK (promo_credit_micro IS NULL OR promo_credit_micro >= 0),
  plan_limit_micro   INTEGER CHECK (plan_limit_micro IS NULL OR typeof(plan_limit_micro) = 'integer') CHECK (plan_limit_micro IS NULL OR plan_limit_micro >= 0),
  paid_credit_micro  INTEGER CHECK (paid_credit_micro IS NULL OR typeof(paid_credit_micro) = 'integer') CHECK (paid_credit_micro IS NULL OR paid_credit_micro >= 0),
  source             TEXT NOT NULL CHECK (source IN
                       ('manual','budgetctl','headless','prefix_guard','import')),
  source_ref         TEXT CHECK (source_ref IS NULL OR length(source_ref) <= 1024),
  note               TEXT CHECK (note IS NULL OR length(note) <= 200),
  origin_sha256      TEXT NOT NULL CHECK (length(origin_sha256) = 64
                                          AND origin_sha256 NOT GLOB '*[^0-9a-f]*'),
  created_ms         INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0),
  CHECK (weekly_used_ppm IS NOT NULL OR session_used_ppm IS NOT NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_snapshots_origin ON snapshots(origin_sha256);
CREATE INDEX IF NOT EXISTS idx_snapshots_time ON snapshots(captured_at DESC, snapshot_id);

CREATE TABLE IF NOT EXISTS pools (
  pool       TEXT PRIMARY KEY CHECK (pool IN
               ('cc-interactive','cc-headless','duet-brief','duet-routine')),
  weight_ppm INTEGER CHECK (weight_ppm IS NULL OR typeof(weight_ppm) = 'integer') NOT NULL CHECK (weight_ppm BETWEEN 0 AND 1000000),
  reserve_ppm INTEGER CHECK (reserve_ppm IS NULL OR typeof(reserve_ppm) = 'integer') NOT NULL DEFAULT 0 CHECK (reserve_ppm BETWEEN 0 AND 1000000),
  priority   INTEGER CHECK (priority IS NULL OR typeof(priority) = 'integer') NOT NULL CHECK (priority BETWEEN 1 AND 4),
  enabled    INTEGER CHECK (enabled IS NULL OR typeof(enabled) = 'integer') NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  updated_at INTEGER CHECK (updated_at IS NULL OR typeof(updated_at) = 'integer') NOT NULL CHECK (updated_at >= 0)
);

CREATE TABLE IF NOT EXISTS plans (
  plan_id              TEXT PRIMARY KEY CHECK (length(plan_id) = 32
                                               AND plan_id NOT GLOB '*[^0-9a-f]*'),
  created_at           INTEGER CHECK (created_at IS NULL OR typeof(created_at) = 'integer') NOT NULL CHECK (created_at >= 0),
  snapshot_id          TEXT REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  policy_version       TEXT NOT NULL CHECK (length(policy_version) BETWEEN 1 AND 32),
  ladder               TEXT NOT NULL CHECK (ladder IN
                         ('normal','guarded','tight','critical','unknown')),
  weekly_used_ppm      INTEGER CHECK (weekly_used_ppm IS NULL OR typeof(weekly_used_ppm) = 'integer') CHECK (weekly_used_ppm IS NULL
                                      OR weekly_used_ppm BETWEEN 0 AND 1000000),
  weekly_remaining_ppm INTEGER CHECK (weekly_remaining_ppm IS NULL OR typeof(weekly_remaining_ppm) = 'integer') CHECK (weekly_remaining_ppm IS NULL
                                      OR weekly_remaining_ppm BETWEEN 0 AND 1000000),
  session_used_ppm     INTEGER CHECK (session_used_ppm IS NULL OR typeof(session_used_ppm) = 'integer') CHECK (session_used_ppm IS NULL
                                      OR session_used_ppm BETWEEN 0 AND 1000000),
  burn_day_ppm         INTEGER CHECK (burn_day_ppm IS NULL OR typeof(burn_day_ppm) = 'integer') NOT NULL CHECK (burn_day_ppm >= 0),
  horizon_days         INTEGER CHECK (horizon_days IS NULL OR typeof(horizon_days) = 'integer') NOT NULL CHECK (horizon_days BETWEEN 1 AND 14),
  distributable_ppm    INTEGER CHECK (distributable_ppm IS NULL OR typeof(distributable_ppm) = 'integer') NOT NULL DEFAULT 0 CHECK (distributable_ppm >= 0),
  payload_json         TEXT NOT NULL CHECK (length(payload_json) BETWEEN 2 AND 16000),
  payload_sha256       TEXT NOT NULL CHECK (length(payload_sha256) = 64
                                            AND payload_sha256 NOT GLOB '*[^0-9a-f]*'),
  created_by           TEXT NOT NULL DEFAULT 'local-user' CHECK (length(created_by) BETWEEN 1 AND 64)
);
CREATE INDEX IF NOT EXISTS idx_plans_time ON plans(created_at DESC, plan_id);

CREATE TABLE IF NOT EXISTS allocations (
  plan_id    TEXT NOT NULL REFERENCES plans(plan_id) ON DELETE RESTRICT,
  pool       TEXT NOT NULL CHECK (pool IN
                ('cc-interactive','cc-headless','duet-brief','duet-routine')),
  budget_ppm INTEGER CHECK (budget_ppm IS NULL OR typeof(budget_ppm) = 'integer') NOT NULL CHECK (budget_ppm BETWEEN 0 AND 1000000),
  floor_ppm  INTEGER CHECK (floor_ppm IS NULL OR typeof(floor_ppm) = 'integer') NOT NULL DEFAULT 0 CHECK (floor_ppm BETWEEN 0 AND 1000000),
  cap_ppm    INTEGER CHECK (cap_ppm IS NULL OR typeof(cap_ppm) = 'integer') NOT NULL CHECK (cap_ppm BETWEEN 0 AND 1000000),
  priority   INTEGER CHECK (priority IS NULL OR typeof(priority) = 'integer') NOT NULL CHECK (priority BETWEEN 1 AND 4),
  rationale  TEXT NOT NULL CHECK (length(rationale) <= 200),
  PRIMARY KEY (plan_id, pool),
  CHECK (floor_ppm <= budget_ppm AND budget_ppm <= cap_ppm)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS holds (
  hold_id     TEXT PRIMARY KEY CHECK (length(hold_id) = 32
                                      AND hold_id NOT GLOB '*[^0-9a-f]*'),
  pool        TEXT NOT NULL CHECK (pool IN
                ('cc-interactive','cc-headless','duet-brief','duet-routine')),
  kind        TEXT NOT NULL CHECK (kind IN ('weekly_low','session_high','anomaly','manual')),
  created_at  INTEGER CHECK (created_at IS NULL OR typeof(created_at) = 'integer') NOT NULL CHECK (created_at >= 0),
  expires_at  INTEGER CHECK (expires_at IS NULL OR typeof(expires_at) = 'integer') NOT NULL,
  reason      TEXT NOT NULL CHECK (length(reason) BETWEEN 8 AND 500),
  actor       TEXT NOT NULL CHECK (length(actor) BETWEEN 1 AND 64),
  decision_id TEXT CHECK (decision_id IS NULL
                          OR (length(decision_id) = 32
                              AND decision_id NOT GLOB '*[^0-9a-f]*')),
  scope_json  TEXT NOT NULL DEFAULT '{}' CHECK (length(scope_json) <= 8000),
  created_ms  INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0),
  CHECK (expires_at > created_at),
  CHECK (expires_at - created_at <= 604800)
);
CREATE INDEX IF NOT EXISTS idx_holds_pool ON holds(pool, expires_at);
CREATE INDEX IF NOT EXISTS idx_holds_expiry ON holds(expires_at);

CREATE TABLE IF NOT EXISTS releases (
  release_id  TEXT PRIMARY KEY CHECK (length(release_id) = 32
                                      AND release_id NOT GLOB '*[^0-9a-f]*'),
  hold_id     TEXT NOT NULL REFERENCES holds(hold_id) ON DELETE RESTRICT,
  released_at INTEGER CHECK (released_at IS NULL OR typeof(released_at) = 'integer') NOT NULL CHECK (released_at >= 0),
  reason      TEXT NOT NULL CHECK (length(reason) BETWEEN 8 AND 500),
  actor       TEXT NOT NULL CHECK (length(actor) BETWEEN 1 AND 64),
  created_ms  INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_releases_hold ON releases(hold_id);

CREATE TABLE IF NOT EXISTS decisions (
  decision_id          TEXT PRIMARY KEY CHECK (length(decision_id) = 32
                                               AND decision_id NOT GLOB '*[^0-9a-f]*'),
  at                   INTEGER CHECK (at IS NULL OR typeof(at) = 'integer') NOT NULL CHECK (at >= 0),
  pool                 TEXT NOT NULL CHECK (pool IN
                         ('cc-interactive','cc-headless','duet-brief','duet-routine')),
  verdict              TEXT NOT NULL CHECK (verdict IN ('allow','hold','fail_closed')),
  rule                 TEXT NOT NULL CHECK (length(rule) BETWEEN 3 AND 32),
  reasons_json         TEXT NOT NULL CHECK (length(reasons_json) BETWEEN 2 AND 8000),
  snapshot_id          TEXT REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  plan_id              TEXT REFERENCES plans(plan_id) ON DELETE RESTRICT,
  weekly_remaining_ppm INTEGER CHECK (weekly_remaining_ppm IS NULL OR typeof(weekly_remaining_ppm) = 'integer') CHECK (weekly_remaining_ppm IS NULL
                                      OR weekly_remaining_ppm BETWEEN 0 AND 1000000),
  session_used_ppm     INTEGER CHECK (session_used_ppm IS NULL OR typeof(session_used_ppm) = 'integer') CHECK (session_used_ppm IS NULL
                                      OR session_used_ppm BETWEEN 0 AND 1000000),
  pool_budget_ppm      INTEGER CHECK (pool_budget_ppm IS NULL OR typeof(pool_budget_ppm) = 'integer') CHECK (pool_budget_ppm IS NULL
                                      OR pool_budget_ppm BETWEEN 0 AND 1000000),
  pool_used_ppm        INTEGER CHECK (pool_used_ppm IS NULL OR typeof(pool_used_ppm) = 'integer') CHECK (pool_used_ppm IS NULL OR pool_used_ppm >= 0),
  headroom_ppm         INTEGER CHECK (headroom_ppm IS NULL OR typeof(headroom_ppm) = 'integer'),
  est_ppm              INTEGER CHECK (est_ppm IS NULL OR typeof(est_ppm) = 'integer') CHECK (est_ppm IS NULL OR est_ppm >= 0),
  hold_id              TEXT CHECK (hold_id IS NULL
                                  OR (length(hold_id) = 32
                                      AND hold_id NOT GLOB '*[^0-9a-f]*')),
  expires_at           INTEGER CHECK (expires_at IS NULL OR typeof(expires_at) = 'integer'),
  actor                TEXT NOT NULL DEFAULT 'local-user'
                       CHECK (length(actor) BETWEEN 1 AND 64),
  note                 TEXT CHECK (note IS NULL OR length(note) <= 200),
  created_ms           INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0),
  CHECK (verdict <> 'hold' OR (expires_at IS NOT NULL AND expires_at > at)),
  CHECK (verdict <> 'fail_closed' OR rule GLOB 'fail_closed_*')
);
CREATE INDEX IF NOT EXISTS idx_decisions_at ON decisions(at DESC);
CREATE INDEX IF NOT EXISTS idx_decisions_pool ON decisions(pool, at DESC);

CREATE TABLE IF NOT EXISTS usage_events (
  event_id      TEXT PRIMARY KEY CHECK (length(event_id) = 32
                                        AND event_id NOT GLOB '*[^0-9a-f]*'),
  at            INTEGER CHECK (at IS NULL OR typeof(at) = 'integer') NOT NULL CHECK (at >= 0),
  source        TEXT NOT NULL CHECK (source IN
                  ('budgetctl','headless','prefix_guard','cron_guard','circuit_guard','manual')),
  source_key    TEXT NOT NULL CHECK (length(source_key) = 64
                                     AND source_key NOT GLOB '*[^0-9a-f]*'),
  pool          TEXT CHECK (pool IS NULL OR pool IN
                   ('cc-interactive','cc-headless','duet-brief','duet-routine')),
  cost_nano     INTEGER CHECK (cost_nano IS NULL OR typeof(cost_nano) = 'integer') CHECK (cost_nano IS NULL OR cost_nano >= 0),
  input_tokens  INTEGER CHECK (input_tokens IS NULL OR typeof(input_tokens) = 'integer') CHECK (input_tokens IS NULL OR input_tokens >= 0),
  output_tokens INTEGER CHECK (output_tokens IS NULL OR typeof(output_tokens) = 'integer') CHECK (output_tokens IS NULL OR output_tokens >= 0),
  cached_tokens INTEGER CHECK (cached_tokens IS NULL OR typeof(cached_tokens) = 'integer') CHECK (cached_tokens IS NULL OR cached_tokens >= 0),
  lost_tokens   INTEGER CHECK (lost_tokens IS NULL OR typeof(lost_tokens) = 'integer') CHECK (lost_tokens IS NULL OR lost_tokens >= 0),
  model         TEXT CHECK (model IS NULL OR length(model) <= 128),
  job           TEXT CHECK (job IS NULL OR length(job) <= 128),
  window_kind   TEXT NOT NULL DEFAULT 'unknown'
                CHECK (window_kind IN ('session5h','weekly','unknown')),
  raw_ref       TEXT CHECK (raw_ref IS NULL OR length(raw_ref) <= 1024),
  created_ms    INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_events_source_key ON usage_events(source, source_key);
CREATE INDEX IF NOT EXISTS idx_events_at ON usage_events(at DESC);
CREATE INDEX IF NOT EXISTS idx_events_pool ON usage_events(pool, at DESC);

CREATE TABLE IF NOT EXISTS anomalies (
  anomaly_id   TEXT PRIMARY KEY CHECK (length(anomaly_id) = 32
                                       AND anomaly_id NOT GLOB '*[^0-9a-f]*'),
  detected_at  INTEGER CHECK (detected_at IS NULL OR typeof(detected_at) = 'integer') NOT NULL CHECK (detected_at >= 0),
  window_kind  TEXT NOT NULL CHECK (window_kind IN ('weekly','session5h')),
  day_start    INTEGER CHECK (day_start IS NULL OR typeof(day_start) = 'integer') NOT NULL CHECK (day_start >= 0),
  day_ppm      INTEGER CHECK (day_ppm IS NULL OR typeof(day_ppm) = 'integer') NOT NULL CHECK (day_ppm >= 0),
  baseline_ppm INTEGER CHECK (baseline_ppm IS NULL OR typeof(baseline_ppm) = 'integer') NOT NULL CHECK (baseline_ppm >= 0),
  ratio_ppm    INTEGER CHECK (ratio_ppm IS NULL OR typeof(ratio_ppm) = 'integer') NOT NULL CHECK (ratio_ppm >= 0),
  severity     TEXT NOT NULL CHECK (severity IN ('notice','warning','critical')),
  causes_json  TEXT NOT NULL CHECK (length(causes_json) BETWEEN 2 AND 8000),
  top_cause    TEXT NOT NULL CHECK (top_cause IN
                 ('brief_checkin','watch_audit','model_effort','long_context','retry_storm','unknown')),
  confidence   TEXT NOT NULL CHECK (confidence IN ('low','medium','high')),
  snapshot_id  TEXT REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  created_ms   INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_anomalies_day ON anomalies(window_kind, day_start);

CREATE TABLE IF NOT EXISTS ingest_runs (
  run_id      TEXT PRIMARY KEY CHECK (length(run_id) = 32
                                      AND run_id NOT GLOB '*[^0-9a-f]*'),
  started_at  INTEGER CHECK (started_at IS NULL OR typeof(started_at) = 'integer') NOT NULL CHECK (started_at >= 0),
  finished_at INTEGER CHECK (finished_at IS NULL OR typeof(finished_at) = 'integer'),
  source      TEXT NOT NULL CHECK (source IN
                ('budgetctl','headless','prefix_guard','cron_guard','circuit_guard')),
  path        TEXT NOT NULL CHECK (length(path) <= 1024),
  path_sha256 TEXT NOT NULL CHECK (length(path_sha256) = 64
                                   AND path_sha256 NOT GLOB '*[^0-9a-f]*'),
  lines_seen  INTEGER CHECK (lines_seen IS NULL OR typeof(lines_seen) = 'integer') NOT NULL DEFAULT 0 CHECK (lines_seen >= 0),
  accepted    INTEGER CHECK (accepted IS NULL OR typeof(accepted) = 'integer') NOT NULL DEFAULT 0 CHECK (accepted >= 0),
  skipped     INTEGER CHECK (skipped IS NULL OR typeof(skipped) = 'integer') NOT NULL DEFAULT 0 CHECK (skipped >= 0),
  failed      INTEGER CHECK (failed IS NULL OR typeof(failed) = 'integer') NOT NULL DEFAULT 0 CHECK (failed >= 0),
  error_code  TEXT CHECK (error_code IS NULL OR length(error_code) <= 16),
  exit_code   INTEGER CHECK (exit_code IS NULL OR typeof(exit_code) = 'integer') NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_ingest_time ON ingest_runs(started_at DESC);

CREATE TABLE IF NOT EXISTS freeze_effects (
  hold_id     TEXT NOT NULL REFERENCES holds(hold_id) ON DELETE RESTRICT,
  target_tool TEXT NOT NULL CHECK (target_tool IN
                ('cron-guard','run-journal','circuit-guard','duet','cc-headless')),
  target_id   TEXT NOT NULL CHECK (length(target_id) BETWEEN 1 AND 128),
  action      TEXT NOT NULL CHECK (action IN ('disable','pause','trip','journal')),
  command     TEXT NOT NULL CHECK (length(command) BETWEEN 1 AND 1024),
  created_ms  INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0),
  PRIMARY KEY (hold_id, target_tool, target_id, action)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS immutability_guard (
  kind        TEXT NOT NULL CHECK (kind IN
                ('snapshot','plan','allocation','hold','release','decision','event','anomaly',
                 'chain','freeze_effect')),
  guard_key   TEXT NOT NULL CHECK (length(guard_key) BETWEEN 1 AND 128),
  fingerprint TEXT CHECK (fingerprint IS NULL OR length(fingerprint) <= 128),
  recorded_ms INTEGER CHECK (recorded_ms IS NULL OR typeof(recorded_ms) = 'integer') NOT NULL CHECK (recorded_ms >= 0),
  PRIMARY KEY (kind, guard_key)
) WITHOUT ROWID;

CREATE VIEW IF NOT EXISTS v_latest_weekly AS
SELECT snapshot_id, captured_at, weekly_used_ppm, weekly_reset_at,
       (1000000 - weekly_used_ppm) AS weekly_remaining_ppm, source
FROM snapshots
WHERE weekly_used_ppm IS NOT NULL
ORDER BY captured_at DESC, snapshot_id DESC
LIMIT 1;

CREATE VIEW IF NOT EXISTS v_latest_session AS
SELECT snapshot_id, captured_at, session_used_ppm, session_reset_at,
       (1000000 - session_used_ppm) AS session_remaining_ppm, source
FROM snapshots
WHERE session_used_ppm IS NOT NULL
ORDER BY captured_at DESC, snapshot_id DESC
LIMIT 1;

CREATE VIEW IF NOT EXISTS v_snapshot_pairs AS
SELECT snapshot_id, captured_at, weekly_used_ppm, prev_at, prev_used,
       CASE WHEN prev_at IS NOT NULL
                 AND captured_at > prev_at
                 AND weekly_used_ppm IS NOT NULL
                 AND prev_used IS NOT NULL
                 AND weekly_used_ppm >= prev_used
            THEN weekly_used_ppm - prev_used
       END AS delta_ppm,
       CASE WHEN prev_at IS NOT NULL
                 AND captured_at > prev_at
                 AND weekly_used_ppm IS NOT NULL
                 AND prev_used IS NOT NULL
                 AND weekly_used_ppm < prev_used
            THEN 1 ELSE 0
       END AS is_reset
FROM (
  SELECT snapshot_id, captured_at, weekly_used_ppm,
         LAG(captured_at) OVER (ORDER BY captured_at, snapshot_id) AS prev_at,
         LAG(weekly_used_ppm) OVER (ORDER BY captured_at, snapshot_id) AS prev_used
  FROM snapshots
  WHERE weekly_used_ppm IS NOT NULL
);

CREATE VIEW IF NOT EXISTS v_unreleased_holds AS
SELECT h.hold_id, h.pool, h.kind, h.created_at, h.expires_at, h.reason, h.actor
FROM holds h
WHERE NOT EXISTS (SELECT 1 FROM releases r WHERE r.hold_id = h.hold_id);

CREATE VIEW IF NOT EXISTS v_pool_usage AS
SELECT COALESCE(pool, 'unattributed') AS pool,
       COUNT(*) AS events,
       COALESCE(SUM(cost_nano), 0) AS cost_nano,
       COALESCE(SUM(input_tokens), 0) AS input_tokens,
       COALESCE(SUM(output_tokens), 0) AS output_tokens,
       COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
       COALESCE(SUM(lost_tokens), 0) AS lost_tokens,
       MAX(at) AS last_at
FROM usage_events
GROUP BY COALESCE(pool, 'unattributed');

CREATE VIEW IF NOT EXISTS v_chain_tip AS
SELECT seq, at, kind, entity_id, hash FROM chain ORDER BY seq DESC LIMIT 1;

CREATE VIEW IF NOT EXISTS v_decisions_daily AS
SELECT (at / 86400) AS day_index, pool, verdict, COUNT(*) AS n
FROM decisions
GROUP BY (at / 86400), pool, verdict;

-- ------------------------------------------------------------------
-- 1) append-only: UPDATE/DELETE 금지 + INSERT OR REPLACE 우회 차단
--    REPLACE는 (a) 충돌행 DELETE (b)INSERT 순서다. recursive_triggers=OFF면
--    (a)에서 DELETE 트리거가 돌지 않으므로, (b)의 BEFORE INSERT에서
--    immutability_guard 기록을 보고 같은 키의 두 번째 삽입을 ABORT한다.
--    문장 전체가 롤백되므로 REPLACE도 막힌다(ON/OFF 결과 동일).
-- ------------------------------------------------------------------

CREATE TRIGGER IF NOT EXISTS snapshots_no_update
BEFORE UPDATE ON snapshots BEGIN
  SELECT RAISE(ABORT, 'snapshots is append-only');
END;

CREATE TRIGGER IF NOT EXISTS snapshots_no_delete
BEFORE DELETE ON snapshots BEGIN
  SELECT RAISE(ABORT, 'snapshots is append-only');
END;

CREATE TRIGGER IF NOT EXISTS snapshots_no_replace
BEFORE INSERT ON snapshots
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'snapshot' AND g.guard_key = CAST(NEW.snapshot_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'snapshots: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS snapshots_guard_record
AFTER INSERT ON snapshots
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('snapshot', CAST(NEW.snapshot_id AS TEXT), substr(NEW.origin_sha256, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS plans_no_update
BEFORE UPDATE ON plans BEGIN
  SELECT RAISE(ABORT, 'plans is append-only');
END;

CREATE TRIGGER IF NOT EXISTS plans_no_delete
BEFORE DELETE ON plans BEGIN
  SELECT RAISE(ABORT, 'plans is append-only');
END;

CREATE TRIGGER IF NOT EXISTS plans_no_replace
BEFORE INSERT ON plans
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'plan' AND g.guard_key = CAST(NEW.plan_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'plans: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS plans_guard_record
AFTER INSERT ON plans
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('plan', CAST(NEW.plan_id AS TEXT), substr(NEW.payload_sha256, 1, 128), NEW.created_at * 1000);
END;
CREATE TRIGGER IF NOT EXISTS holds_no_update
BEFORE UPDATE ON holds BEGIN
  SELECT RAISE(ABORT, 'holds is append-only');
END;

CREATE TRIGGER IF NOT EXISTS holds_no_delete
BEFORE DELETE ON holds BEGIN
  SELECT RAISE(ABORT, 'holds is append-only');
END;

CREATE TRIGGER IF NOT EXISTS holds_no_replace
BEFORE INSERT ON holds
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'hold' AND g.guard_key = CAST(NEW.hold_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'holds: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS holds_guard_record
AFTER INSERT ON holds
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('hold', CAST(NEW.hold_id AS TEXT), substr(NEW.scope_json, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS releases_no_update
BEFORE UPDATE ON releases BEGIN
  SELECT RAISE(ABORT, 'releases is append-only');
END;

CREATE TRIGGER IF NOT EXISTS releases_no_delete
BEFORE DELETE ON releases BEGIN
  SELECT RAISE(ABORT, 'releases is append-only');
END;

CREATE TRIGGER IF NOT EXISTS releases_no_replace
BEFORE INSERT ON releases
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'release' AND g.guard_key = CAST(NEW.release_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'releases: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS releases_guard_record
AFTER INSERT ON releases
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('release', CAST(NEW.release_id AS TEXT), substr(NEW.hold_id, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS decisions_no_update
BEFORE UPDATE ON decisions BEGIN
  SELECT RAISE(ABORT, 'decisions is append-only');
END;

CREATE TRIGGER IF NOT EXISTS decisions_no_delete
BEFORE DELETE ON decisions BEGIN
  SELECT RAISE(ABORT, 'decisions is append-only');
END;

CREATE TRIGGER IF NOT EXISTS decisions_no_replace
BEFORE INSERT ON decisions
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'decision' AND g.guard_key = CAST(NEW.decision_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'decisions: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS decisions_guard_record
AFTER INSERT ON decisions
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('decision', CAST(NEW.decision_id AS TEXT), substr(NEW.reasons_json, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS usage_events_no_update
BEFORE UPDATE ON usage_events BEGIN
  SELECT RAISE(ABORT, 'usage_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS usage_events_no_delete
BEFORE DELETE ON usage_events BEGIN
  SELECT RAISE(ABORT, 'usage_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS usage_events_no_replace
BEFORE INSERT ON usage_events
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'event' AND g.guard_key = CAST(NEW.event_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'usage_events: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS usage_events_guard_record
AFTER INSERT ON usage_events
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('event', CAST(NEW.event_id AS TEXT), substr(NEW.source_key, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS anomalies_no_update
BEFORE UPDATE ON anomalies BEGIN
  SELECT RAISE(ABORT, 'anomalies is append-only');
END;

CREATE TRIGGER IF NOT EXISTS anomalies_no_delete
BEFORE DELETE ON anomalies BEGIN
  SELECT RAISE(ABORT, 'anomalies is append-only');
END;

CREATE TRIGGER IF NOT EXISTS anomalies_no_replace
BEFORE INSERT ON anomalies
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'anomaly' AND g.guard_key = CAST(NEW.anomaly_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'anomalies: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS anomalies_guard_record
AFTER INSERT ON anomalies
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('anomaly', CAST(NEW.anomaly_id AS TEXT), substr(NEW.causes_json, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS chain_no_update
BEFORE UPDATE ON chain BEGIN
  SELECT RAISE(ABORT, 'chain is append-only');
END;

CREATE TRIGGER IF NOT EXISTS chain_no_delete
BEFORE DELETE ON chain BEGIN
  SELECT RAISE(ABORT, 'chain is append-only');
END;

CREATE TRIGGER IF NOT EXISTS chain_contiguous
BEFORE INSERT ON chain
WHEN NEW.seq <> (SELECT COALESCE(MAX(seq), 0) + 1 FROM chain)
  OR NEW.prev_hash <> (SELECT COALESCE(hash, '') FROM chain ORDER BY seq DESC LIMIT 1)
BEGIN
  SELECT RAISE(ABORT, 'chain: seq/prev_hash must be contiguous');
END;

CREATE TRIGGER IF NOT EXISTS chain_no_replace
BEFORE INSERT ON chain
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'chain' AND g.guard_key = CAST(NEW.seq AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'chain: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS chain_guard_record
AFTER INSERT ON chain
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('chain', CAST(NEW.seq AS TEXT), substr(NEW.hash, 1, 128), NEW.at * 1000);
END;
CREATE TRIGGER IF NOT EXISTS allocations_no_update
BEFORE UPDATE ON allocations BEGIN
  SELECT RAISE(ABORT, 'allocations is append-only');
END;

CREATE TRIGGER IF NOT EXISTS allocations_no_delete
BEFORE DELETE ON allocations BEGIN
  SELECT RAISE(ABORT, 'allocations is append-only');
END;

CREATE TRIGGER IF NOT EXISTS allocations_no_replace
BEFORE INSERT ON allocations
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'allocation'
               AND g.guard_key = NEW.plan_id || char(31) || NEW.pool)
BEGIN
  SELECT RAISE(ABORT, 'allocations: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS allocations_guard_record
AFTER INSERT ON allocations
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('allocation', NEW.plan_id || char(31) || NEW.pool,
          CAST(NEW.budget_ppm AS TEXT), CAST(NEW.budget_ppm AS INTEGER));
END;
CREATE TRIGGER IF NOT EXISTS freeze_effects_no_update
BEFORE UPDATE ON freeze_effects BEGIN
  SELECT RAISE(ABORT, 'freeze_effects is append-only');
END;

CREATE TRIGGER IF NOT EXISTS freeze_effects_no_delete
BEFORE DELETE ON freeze_effects BEGIN
  SELECT RAISE(ABORT, 'freeze_effects is append-only');
END;

CREATE TRIGGER IF NOT EXISTS freeze_effects_no_replace
BEFORE INSERT ON freeze_effects
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'freeze_effect'
               AND g.guard_key = NEW.hold_id || char(31) || NEW.target_tool
                                 || char(31) || NEW.target_id || char(31) || NEW.action)
BEGIN
  SELECT RAISE(ABORT, 'freeze_effects: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS freeze_effects_guard_record
AFTER INSERT ON freeze_effects
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('freeze_effect',
          NEW.hold_id || char(31) || NEW.target_tool || char(31)
                      || NEW.target_id || char(31) || NEW.action,
          NEW.action, NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS immutability_guard_no_update
BEFORE UPDATE ON immutability_guard BEGIN
  SELECT RAISE(ABORT, 'immutability_guard is append-only');
END;

CREATE TRIGGER IF NOT EXISTS immutability_guard_no_delete
BEFORE DELETE ON immutability_guard BEGIN
  SELECT RAISE(ABORT, 'immutability_guard is append-only');
END;
-- ------------------------------------------------------------------
-- 2) 도메인 불변식 (영구 동결 금지·해제 순서·판정 정합)
-- ------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS holds_expiry_required
BEFORE INSERT ON holds
WHEN NEW.expires_at IS NULL
  OR NEW.expires_at <= NEW.created_at
  OR (NEW.expires_at - NEW.created_at) > 604800
BEGIN
  SELECT RAISE(ABORT, 'holds: expires_at is required (1s..7d, no permanent freeze)');
END;

CREATE TRIGGER IF NOT EXISTS holds_pool_known
BEFORE INSERT ON holds
WHEN NOT EXISTS (SELECT 1 FROM pools p WHERE p.pool = NEW.pool)
BEGIN
  SELECT RAISE(ABORT, 'holds: unknown pool');
END;

CREATE TRIGGER IF NOT EXISTS releases_after_hold
BEFORE INSERT ON releases
WHEN NEW.released_at < (SELECT h.created_at FROM holds h WHERE h.hold_id = NEW.hold_id)
BEGIN
  SELECT RAISE(ABORT, 'releases: released_at precedes hold created_at');
END;

CREATE TRIGGER IF NOT EXISTS releases_no_double
BEFORE INSERT ON releases
WHEN EXISTS (SELECT 1 FROM releases r WHERE r.hold_id = NEW.hold_id)
BEGIN
  SELECT RAISE(ABORT, 'releases: hold already released');
END;

CREATE TRIGGER IF NOT EXISTS decisions_hold_expiry
BEFORE INSERT ON decisions
WHEN NEW.verdict = 'hold'
 AND (NEW.expires_at IS NULL OR NEW.expires_at <= NEW.at)
BEGIN
  SELECT RAISE(ABORT, 'decisions: hold verdict requires expires_at > at');
END;

CREATE TRIGGER IF NOT EXISTS decisions_rule_prefix
BEFORE INSERT ON decisions
WHEN NEW.verdict = 'fail_closed' AND NEW.rule NOT GLOB 'fail_closed_*'
BEGIN
  SELECT RAISE(ABORT, 'decisions: fail_closed rule must use fail_closed_* prefix');
END;

CREATE TRIGGER IF NOT EXISTS anomalies_severity_ladder
BEFORE INSERT ON anomalies
WHEN NEW.severity = 'critical' AND NEW.ratio_ppm < 3000000
BEGIN
  SELECT RAISE(ABORT, 'anomalies: critical requires ratio >= 3.0');
END;

CREATE TRIGGER IF NOT EXISTS snapshots_no_future
BEFORE INSERT ON snapshots
WHEN NEW.captured_at > (NEW.created_ms / 1000) + 86400
BEGIN
  SELECT RAISE(ABORT, 'snapshots: captured_at is more than 1 day in the future');
END;

-- ------------------------------------------------------------------
-- 3) 보조 유니크 키의 REPLACE 우회 차단 (recursive_triggers=OFF에서
--    충돌행 DELETE가 DELETE 트리거를 발동하지 않는 구멍을 BEFORE INSERT에서 막는다)
-- ------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS snapshots_no_origin_duplicate
BEFORE INSERT ON snapshots
WHEN EXISTS (SELECT 1 FROM snapshots s WHERE s.origin_sha256 = NEW.origin_sha256)
BEGIN
  SELECT RAISE(ABORT, 'snapshots: origin_sha256 exists (append-only)');
END;

CREATE TRIGGER IF NOT EXISTS usage_events_no_source_key_duplicate
BEFORE INSERT ON usage_events
WHEN EXISTS (SELECT 1 FROM usage_events u
             WHERE u.source = NEW.source AND u.source_key = NEW.source_key)
BEGIN
  SELECT RAISE(ABORT, 'usage_events: (source, source_key) exists (append-only)');
END;

CREATE TRIGGER IF NOT EXISTS anomalies_no_day_duplicate
BEFORE INSERT ON anomalies
WHEN EXISTS (SELECT 1 FROM anomalies a
             WHERE a.window_kind = NEW.window_kind AND a.day_start = NEW.day_start)
BEGIN
  SELECT RAISE(ABORT, 'anomalies: (window_kind, day_start) exists (append-only)');
END;

CREATE TRIGGER IF NOT EXISTS chain_no_hash_duplicate
BEFORE INSERT ON chain
WHEN EXISTS (SELECT 1 FROM chain c WHERE c.hash = NEW.hash)
BEGIN
  SELECT RAISE(ABORT, 'chain: hash exists');
END;

CREATE TRIGGER IF NOT EXISTS immutability_guard_no_replace
BEFORE INSERT ON immutability_guard
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = NEW.kind AND g.guard_key = NEW.guard_key)
BEGIN
  SELECT RAISE(ABORT, 'immutability_guard: row exists');
END;

-- ------------------------------------------------------------------
-- 4) 풀 설정 불변식: reserve_ppm은 cc-interactive 전용(아니면 allocate가 QPG-E702)
-- ------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS pools_reserve_only_interactive_insert
BEFORE INSERT ON pools
WHEN NEW.pool <> 'cc-interactive' AND NEW.reserve_ppm <> 0
BEGIN
  SELECT RAISE(ABORT, 'pools: reserve_ppm is only for cc-interactive');
END;

CREATE TRIGGER IF NOT EXISTS pools_reserve_only_interactive_update
BEFORE UPDATE ON pools
WHEN NEW.pool <> 'cc-interactive' AND NEW.reserve_ppm <> 0
BEGIN
  SELECT RAISE(ABORT, 'pools: reserve_ppm is only for cc-interactive');
END;
"""


_NAME_RE = re.compile(r"IF NOT EXISTS\s+([A-Za-z0-9_]+)")


def _first_statement_line(chunk: str) -> str | None:
    for line in chunk.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("--"):
            return stripped
    return None


def split_statements(sql: str) -> tuple[str, ...]:
    """`;`로 끝나는 문장을 순서대로 나눈다(트리거는 `END;`에서 끝난다)."""
    statements: list[str] = []
    buffered: list[str] = []
    for line in sql.splitlines():
        buffered.append(line)
        chunk = "\n".join(buffered)
        head = _first_statement_line(chunk)
        if head is None:
            continue
        is_trigger = head.upper().startswith("CREATE TRIGGER")
        stripped = line.rstrip()
        finished = (stripped == "END;") if is_trigger else stripped.endswith(";")
        if finished:
            statements.append(chunk.strip())
            buffered = []
    rest = "\n".join(buffered).strip()
    if _first_statement_line(rest) is not None:
        statements.append(rest)
    return tuple(statements)


CORE_STATEMENTS: tuple[str, ...] = split_statements(DDL_SQL)
SCHEMA_SQL: str = ";\n".join(CORE_STATEMENTS)


def statement_name(statement: str) -> str:
    """`CREATE ... IF NOT EXISTS <name>`의 이름."""
    head = _first_statement_line(statement) or ""
    match = _NAME_RE.search(head)
    if match is None:
        return ""
    return match.group(1)


def verify_catalogue(con) -> dict[str, list[str]]:
    """`sqlite_master`의 표·뷰·트리거·인덱스 이름(정렬)."""
    rows = con.execute("SELECT type, name FROM sqlite_master ORDER BY type, name").fetchall()
    out: dict[str, list[str]] = {"table": [], "view": [], "trigger": [], "index": []}
    for kind, name in rows:
        if kind in out:
            out[kind].append(name)
    return out
