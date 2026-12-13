"""`doctor` — D01~D22 (`docs/PLAN.md` §9.3). 읽기 + savepoint 프로브, 고치지 않는다."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable

from . import schema
from .config import Config
from .errors import QpgError
from .jsonio import dumps, sha256_hex
from .models import DoctorCheck, DoctorReport
from .store import Store, chain_hash
from .units import PPM_FULL

FAIL_CODES: dict[str, str] = {
    "D04": "QPG-E503",
    "D09": "QPG-E603",
    "D11": "QPG-E604",
    "D13": "QPG-E605",
    "D14": "QPG-E606",
    "D07": "QPG-E607",
    "D15": "QPG-E608",
}

GUARD_TABLES: tuple[tuple[str, str], ...] = (
    ("snapshots", "snapshot"),
    ("plans", "plan"),
    ("allocations", "allocation"),
    ("holds", "hold"),
    ("releases", "release"),
    ("decisions", "decision"),
    ("usage_events", "event"),
    ("anomalies", "anomaly"),
    ("chain", "chain"),
    ("freeze_effects", "freeze_effect"),
)


def _check(check_id: str, name: str, status: str, detail: str,
           fix_hint: str | None = None) -> DoctorCheck:
    return DoctorCheck(check_id, name, status, detail, fix_hint)


def _probe_append_only(store: Store, now: int) -> tuple[bool, str]:
    """임시 행을 넣고 UPDATE/DELETE/REPLACE를 시도한 뒤 되돌린다."""
    store.raw.execute("PRAGMA recursive_triggers=ON")

    def _body(con: sqlite3.Connection) -> tuple[bool, str]:
        problems: list[str] = []
        now_ms = now * 1000
        # 체인 먼저(가드 키가 seq).
        seq_row = con.execute("SELECT COALESCE(MAX(seq), 0) AS seq FROM chain").fetchone()
        seq = int(seq_row["seq"]) + 1
        tip = con.execute("SELECT hash FROM chain ORDER BY seq DESC LIMIT 1").fetchone()
        prev = "" if tip is None else str(tip["hash"])
        digest = chain_hash(seq, now, "repair", "probe", "0" * 64, prev)
        con.execute(
            "INSERT INTO chain (seq, at, kind, entity_id, payload_sha256, prev_hash, hash)"
            " VALUES (?,?,?,?,?,?,?)",
            (seq, now, "repair", "probe", "0" * 64, prev, digest),
        )
        for statement in (
            f"UPDATE chain SET at = {now + 1} WHERE seq = {seq}",
            f"DELETE FROM chain WHERE seq = {seq}",
            f"INSERT OR REPLACE INTO chain (seq, at, kind, entity_id, payload_sha256, prev_hash,"
            f" hash) VALUES ({seq}, {now}, 'repair', 'probe', '{'0' * 64}', '{prev}', '{digest}')",
            # 같은 hash를 다른 seq로 REPLACE (보조 유니크 키 우회 시도)
            f"INSERT OR REPLACE INTO chain (seq, at, kind, entity_id, payload_sha256, prev_hash,"
            f" hash) VALUES ({seq + 1}, {now}, 'repair', 'probe', '{'1' * 64}', '{digest}',"
            f" '{digest}')",
        ):
            if not _blocked(con, statement):
                problems.append(statement.split()[0] + " chain")

        snapshot_id = "f" * 32
        origin = "e" * 64
        con.execute(
            "INSERT INTO snapshots (snapshot_id, captured_at, weekly_used_ppm, session_used_ppm,"
            " weekly_reset_at, session_reset_at, promo_credit_micro, plan_limit_micro,"
            " paid_credit_micro, source, source_ref, note, origin_sha256, created_ms)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (snapshot_id, now, 0, None, None, None, None, None, None, "manual", None, None,
             origin, now_ms),
        )
        for statement in (
            f"UPDATE snapshots SET weekly_used_ppm = 1 WHERE snapshot_id = '{snapshot_id}'",
            f"DELETE FROM snapshots WHERE snapshot_id = '{snapshot_id}'",
            "INSERT OR REPLACE INTO snapshots (snapshot_id, captured_at, weekly_used_ppm,"
            " session_used_ppm, weekly_reset_at, session_reset_at, promo_credit_micro,"
            " plan_limit_micro, paid_credit_micro, source, source_ref, note, origin_sha256,"
            " created_ms) VALUES ('%s', %d, 1, NULL, NULL, NULL, NULL, NULL, NULL, 'manual',"
            " NULL, NULL, '%s', %d)" % (snapshot_id, now, origin, now_ms),
            "INSERT OR REPLACE INTO snapshots (snapshot_id, captured_at, weekly_used_ppm,"
            " session_used_ppm, weekly_reset_at, session_reset_at, promo_credit_micro,"
            " plan_limit_micro, paid_credit_micro, source, source_ref, note, origin_sha256,"
            " created_ms) VALUES ('%s', %d, 2, NULL, NULL, NULL, NULL, NULL, NULL, 'manual',"
            " NULL, NULL, '%s', %d)" % ("1" * 32, now, origin, now_ms),
        ):
            if not _blocked(con, statement):
                problems.append("snapshot probe")

        event_id = "d" * 32
        con.execute(
            "INSERT INTO usage_events (event_id, at, source, source_key, pool, cost_nano,"
            " input_tokens, output_tokens, cached_tokens, lost_tokens, model, job, window_kind,"
            " raw_ref, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (event_id, now, "manual", "c" * 64, None, 1, None, None, None, None, None, None,
             "unknown", None, now_ms),
        )
        for statement in (
            f"UPDATE usage_events SET cost_nano = 5 WHERE event_id = '{event_id}'",
            f"DELETE FROM usage_events WHERE event_id = '{event_id}'",
            "INSERT OR REPLACE INTO usage_events (event_id, at, source, source_key, pool,"
            " cost_nano, input_tokens, output_tokens, cached_tokens, lost_tokens, model, job,"
            " window_kind, raw_ref, created_ms) VALUES ('%s', %d, 'manual', '%s', NULL, 2,"
            " NULL, NULL, NULL, NULL, NULL, NULL, 'unknown', NULL, %d)"
            % ("b" * 32, now, "c" * 64, now_ms),
        ):
            if not _blocked(con, statement):
                problems.append("event probe")

        anomaly_id = "a" * 32
        con.execute(
            "INSERT INTO anomalies (anomaly_id, detected_at, window_kind, day_start, day_ppm,"
            " baseline_ppm, ratio_ppm, severity, causes_json, top_cause, confidence, snapshot_id,"
            " created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (anomaly_id, now, "weekly", 1, 1, 0, 1, "warning", "[]", "unknown", "low", None,
             now_ms),
        )
        for statement in (
            f"UPDATE anomalies SET day_ppm = 2 WHERE anomaly_id = '{anomaly_id}'",
            f"DELETE FROM anomalies WHERE anomaly_id = '{anomaly_id}'",
            "INSERT OR REPLACE INTO anomalies (anomaly_id, detected_at, window_kind, day_start,"
            " day_ppm, baseline_ppm, ratio_ppm, severity, causes_json, top_cause, confidence,"
            " snapshot_id, created_ms) VALUES ('%s', %d, 'weekly', 1, 3, 0, 1, 'warning', '[]',"
            " 'unknown', 'low', NULL, %d)" % ("9" * 32, now, now_ms),
        ):
            if not _blocked(con, statement):
                problems.append("anomaly probe")

        guard_rows = con.execute("SELECT COUNT(*) AS n FROM immutability_guard").fetchone()
        if int(guard_rows["n"]) == 0 and any(
            con.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"] for table, _ in GUARD_TABLES
        ):
            problems.append("immutability_guard 기록 없음")
        for table, kind in GUARD_TABLES:
            rows = int(con.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])
            guards = int(
                con.execute(
                    "SELECT COUNT(*) AS n FROM immutability_guard WHERE kind = ?", (kind,)
                ).fetchone()["n"]
            )
            if rows > guards:
                problems.append(f"immutability_guard {kind} {rows}행 중 {guards}개만 기록")
                break
        if problems:
            return False, "; ".join(sorted(set(problems)))[:200]
        return True, "UPDATE/DELETE/REPLACE·보조 키 우회 모두 차단"

    return store.savepoint_probe(_body)


def _blocked(con: sqlite3.Connection, statement: str) -> bool:
    try:
        con.execute(statement)
    except sqlite3.Error:
        return True
    return False


def _integer_columns(con: sqlite3.Connection) -> list[tuple[str, str]]:
    columns: list[tuple[str, str]] = []
    tables = [row[0] for row in con.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()]
    for table in tables:
        for row in con.execute(f"PRAGMA table_info({table})").fetchall():
            declared = str(row[2]).upper()
            if declared.startswith("INTEGER") or declared == "INT":
                columns.append((str(table), str(row[1])))
    return columns


def run(*, store: Store, config: Config, now: int,
        config_error: QpgError | None = None) -> DoctorReport:
    checks: list[DoctorCheck] = []

    # D01
    version_tuple = tuple(sys.version_info[:2])
    version_text = "%d.%d" % version_tuple
    if version_tuple >= (3, 10):
        checks.append(_check("D01", "파이썬 버전", "ok", version_text))
    else:
        checks.append(_check("D01", "파이썬 버전", "fail", f"{version_text} < 3.10", "3.10+"))

    # D02
    if config_error is not None:
        checks.append(_check("D02", "설정 파일 로드", "fail",
                             f"{config_error.code} {config_error.message}",
                             "examples/qpg.example.json"))
    else:
        checks.append(_check("D02", "설정 파일 로드", "ok",
                             "설정 없음(기본값)" if config.config_path is None
                             else str(config.config_path)))

    con = store.raw

    # D03
    if Path(store.path).exists():
        checks.append(_check("D03", "DB 파일 존재·열기", "ok", str(store.path)))
    else:
        checks.append(_check("D03", "DB 파일 존재·열기", "fail", str(store.path), "qpg init"))

    # D04
    app_id = store.application_id()
    if app_id == schema.APPLICATION_ID:
        checks.append(_check("D04", "application_id", "ok", "0x%08X" % app_id))
    else:
        checks.append(_check("D04", "application_id", "fail", "0x%08X" % app_id,
                             "다른 파일을 가리키고 있다"))

    # D05
    version = store.user_version()
    if version == schema.SCHEMA_VERSION:
        checks.append(_check("D05", "user_version", "ok", str(version)))
    else:
        checks.append(_check("D05", "user_version", "fail", str(version),
                             "init 또는 도구 버전 확인"))

    # D06
    mode = store.journal_mode()
    checks.append(
        _check("D06", "journal_mode", "ok" if mode == "wal" else "fail", mode, "init 재실행")
    )

    # D07
    tables = store.table_names()
    missing_tables = sorted(set(schema.TABLE_NAMES) - tables)
    checks.append(
        _check("D07", "표 14개 존재", "ok" if not missing_tables else "fail",
               "14개" if not missing_tables else f"없음: {', '.join(missing_tables)}",
               "init 재실행")
    )

    # D08
    views = store.view_names()
    missing_views = sorted(set(schema.VIEW_NAMES) - views)
    checks.append(
        _check("D08", "뷰 7개 존재", "ok" if not missing_views else "fail",
               "7개" if not missing_views else f"없음: {', '.join(missing_views)}", "init 재실행")
    )

    # D09
    triggers = store.trigger_names()
    expected_triggers = set(schema.TRIGGER_NAMES)
    missing_triggers = sorted(expected_triggers - triggers)
    extra_triggers = sorted(triggers - expected_triggers)
    if not missing_triggers and not extra_triggers:
        checks.append(_check("D09", "트리거 58개 존재", "ok", "58개"))
    else:
        detail = []
        if missing_triggers:
            detail.append(f"없음 {len(missing_triggers)}: {', '.join(missing_triggers[:4])}")
        if extra_triggers:
            detail.append(f"추가 {len(extra_triggers)}: {', '.join(extra_triggers[:4])}")
        checks.append(_check("D09", "트리거 58개 존재", "fail", " / ".join(detail),
                             "init 재실행(스키마 손상)"))

    if missing_tables or app_id != schema.APPLICATION_ID or version != schema.SCHEMA_VERSION:
        # 스키마가 없거나 남의 DB면 나머지 검사는 의미가 없다.
        for index, name in ((10, "금액·비율 열에 REAL 없음"), (11, "append-only 프로브"),
                            (12, "체인 연속성"), (13, "홀드 만료 필수"), (14, "해제 중복"),
                            (15, "고아 참조"), (16, "풀 시드"), (17, "가중치 합"),
                            (18, "priority 유일"), (19, "스냅샷 범위"),
                            (20, "최신 주간 스냅샷 신선도"), (21, "수집 경로 접근성"),
                            (22, "체인 앵커")):
            checks.append(_check(f"D{index:02d}", name, "skip", "스키마 미비로 확인 불가"))
        return DoctorReport(
            checks=tuple(checks),
            ok=sum(1 for check in checks if check.status == "ok"),
            warn=sum(1 for check in checks if check.status == "warn"),
            fail=sum(1 for check in checks if check.status == "fail"),
            skip=sum(1 for check in checks if check.status == "skip"),
        )

    # D10
    bad: list[str] = []
    try:
        for table, column in _integer_columns(con):
            row = con.execute(
                f"SELECT COUNT(*) AS n FROM {table} WHERE {column} IS NOT NULL"
                f" AND typeof({column}) <> 'integer'"
            ).fetchone()
            if int(row["n"]):
                bad.append(f"{table}.{column}={int(row['n'])}행")
    except sqlite3.Error as exc:
        bad.append(str(exc))
    checks.append(
        _check("D10", "금액·비율 열에 REAL 없음", "ok" if not bad else "fail",
               "정수만" if not bad else ", ".join(bad[:4]), "코드 버그 — 보고")
    )

    # D11
    try:
        ok, detail = _probe_append_only(store, now)
    except QpgError as exc:
        ok, detail = False, f"{exc.code} {exc.message}"
    checks.append(
        _check("D11", "append-only 프로브", "ok" if ok else "fail", detail, "트리거 누락")
    )

    # D12
    chain = store.verify_chain()
    checks.append(
        _check("D12", "체인 연속성", "ok" if chain.verified else "fail",
               f"seq {chain.tip_seq} · {chain.seqs_checked}개 검증"
               if chain.verified else f"first_bad_seq={chain.first_bad_seq}",
               "백업 복원")
    )

    # D13
    row = con.execute(
        "SELECT COUNT(*) AS n FROM holds WHERE expires_at IS NULL OR expires_at <= created_at"
    ).fetchone()
    bad_holds = int(row["n"])
    checks.append(
        _check("D13", "홀드 만료 필수", "ok" if not bad_holds else "fail",
               "모두 만료 시각 있음" if not bad_holds else f"{bad_holds}행", "데이터 손상")
    )

    # D14
    row = con.execute(
        "SELECT COUNT(*) AS n FROM (SELECT hold_id FROM releases GROUP BY hold_id"
        " HAVING COUNT(*) > 1)"
    ).fetchone()
    duplicate_releases = int(row["n"])
    checks.append(
        _check("D14", "해제 중복", "ok" if not duplicate_releases else "fail",
               "홀드당 1행" if not duplicate_releases else f"{duplicate_releases}건", "unique index 확인")
    )

    # D15
    fk = store.foreign_key_check()
    checks.append(
        _check("D15", "고아 참조", "ok" if not fk else "fail",
               "없음" if not fk else f"{len(fk)}건", "PRAGMA foreign_key_check")
    )

    # D16
    pools = store.count("pools")
    checks.append(
        _check("D16", "풀 시드", "ok" if pools == 4 else "fail", f"{pools}행", "init(행 추가)")
    )

    # D17
    row = con.execute("SELECT COALESCE(SUM(weight_ppm), 0) AS total FROM pools").fetchone()
    total_weight = int(row["total"])
    if total_weight == PPM_FULL:
        checks.append(_check("D17", "가중치 합", "ok", f"{total_weight}ppm"))
    elif total_weight > PPM_FULL:
        checks.append(_check("D17", "가중치 합", "fail", f"{total_weight}ppm > 1000000",
                             "설정 조정"))
    else:
        checks.append(_check("D17", "가중치 합", "warn", f"{total_weight}ppm ≠ 1000000",
                             "설정 조정"))

    # D18
    rows = con.execute("SELECT pool, priority FROM pools ORDER BY pool").fetchall()
    priorities = [int(row["priority"]) for row in rows]
    checks.append(
        _check("D18", "priority 유일", "ok" if len(set(priorities)) == len(priorities) else "fail",
               f"{sorted(priorities)}", "설정")
    )

    # D19
    row = con.execute(
        "SELECT COUNT(*) AS n FROM snapshots WHERE"
        " (weekly_used_ppm IS NOT NULL AND (weekly_used_ppm < 0 OR weekly_used_ppm > 1000000))"
        " OR (session_used_ppm IS NOT NULL AND (session_used_ppm < 0 OR session_used_ppm > 1000000))"
        " OR captured_at > ?",
        (now + 86_400,),
    ).fetchone()
    bad_snapshots = int(row["n"])
    checks.append(
        _check("D19", "스냅샷 범위", "ok" if not bad_snapshots else "fail",
               "정상" if not bad_snapshots else f"{bad_snapshots}행", "입력 정정(새 행)")
    )

    # D20
    row = con.execute(
        "SELECT captured_at FROM snapshots WHERE weekly_used_ppm IS NOT NULL"
        " ORDER BY captured_at DESC, snapshot_id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        checks.append(_check("D20", "최신 주간 스냅샷 신선도", "warn", "주간 스냅샷 없음",
                             "snapshot --weekly ..."))
    else:
        age = now - int(row["captured_at"])
        if age > config.freshness.snapshot_max_age_sec:
            checks.append(_check("D20", "최신 주간 스냅샷 신선도", "warn",
                                 f"{age}초 전 > {config.freshness.snapshot_max_age_sec}초",
                                 "snapshot --weekly ..."))
        else:
            checks.append(_check("D20", "최신 주간 스냅샷 신선도", "ok", f"{age}초 전"))

    # D21
    problems: list[str] = []
    for name in ("budgetctl", "headless", "prefix_guard", "cron_guard", "circuit_guard"):
        source = config.ingest.source(name)
        if not source.enabled:
            continue
        if not source.path:
            problems.append(f"{name}: 경로 없음")
            continue
        path = Path(str(source.path)).expanduser()
        if not path.exists():
            problems.append(f"{name}: {path}")
    checks.append(
        _check("D21", "수집 경로 접근성", "ok" if not problems else "fail",
               "정상" if not problems else "; ".join(problems[:3]), "설정")
    )

    # D22
    if config.chain_anchor_path is None:
        checks.append(_check("D22", "체인 앵커", "skip", "설정되지 않음"))
    else:
        anchor = Path(str(config.chain_anchor_path)).expanduser()
        seq, digest = store.chain_tip()
        expected = f"{seq}:{digest}"
        try:
            actual = anchor.read_text(encoding="utf-8").strip()
        except OSError:
            actual = ""
        if actual == expected:
            checks.append(_check("D22", "체인 앵커", "ok", expected[:24]))
        else:
            checks.append(_check("D22", "체인 앵커", "fail",
                                 f"파일={actual[:24]!r} tip={expected[:24]!r}", "백업 확인"))

    ok = sum(1 for check in checks if check.status == "ok")
    warn = sum(1 for check in checks if check.status == "warn")
    fail = sum(1 for check in checks if check.status == "fail")
    skip = sum(1 for check in checks if check.status == "skip")
    return DoctorReport(checks=tuple(checks), ok=ok, warn=warn, fail=fail, skip=skip)
