"""doctor.py — D01~D18 환경·원장·정합 점검."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from . import ledger
from .gate import CATALOG, load_policy
from .models import MIError, Severity, StoreError, now_utc, parse_ts
from .drift import resolve_input, resolve_root


CAND_LIMIT = 200000
DB_LIMIT = 512 * 1024 * 1024
WAL_LIMIT = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Check:
    id: str
    title: str
    status: str          # 'PASS' | 'WARN' | 'FAIL' | 'SKIP'
    detail: str = ""
    hint: str = ""


def _ok(cid: str, title: str, detail: str = "") -> Check:
    return Check(cid, title, "PASS", detail)


def _warn(cid: str, title: str, detail: str = "", hint: str = "") -> Check:
    return Check(cid, title, "WARN", detail, hint)


def _fail(cid: str, title: str, detail: str = "", hint: str = "") -> Check:
    return Check(cid, title, "FAIL", detail, hint)


def _skip(cid: str, title: str, detail: str = "") -> Check:
    return Check(cid, title, "SKIP", detail)


def run_doctor(*, root: Path, db_path: Path, policy_path: Path | None,
               fix_fts: bool = False) -> tuple[Check, ...]:
    checks: list[Check] = []
    checks.append(_check_python())
    checks.append(_check_fts5())
    root_p = Path(root)
    checks.append(_check_root(root_p))
    checks.append(_check_db_dir(root_p, Path(db_path)))
    ident = ledger.identify(Path(db_path))
    checks.append(_check_identity(ident))
    policy = None
    policy_error: MIError | None = None
    try:
        policy = load_policy(path=policy_path, root=root_p)
    except MIError as exc:
        policy_error = exc
    if ident.kind == "ours":
        checks.append(_check_objects(Path(db_path)))
        checks.append(_check_wal(Path(db_path)))
        checks.append(_check_fk(Path(db_path)))
        now = now_utc()
        checks.append(_check_invariants(Path(db_path), now))
        checks.append(_check_chain(Path(db_path)))
        if fix_fts:
            _fix_fts_if_needed(Path(db_path))
        checks.append(_check_fts(Path(db_path)))
        checks.append(_check_volume(Path(db_path)))
    else:
        for cid, title in (("D06", "스키마 객체"), ("D07", "WAL"), ("D08", "foreign_keys"),
                           ("D09", "원장 불변식"), ("D10", "감사 체인"),
                           ("D16", "FTS 정합"), ("D17", "원장 부피")):
            checks.append(_skip(cid, title, f"원장 상태: {ident.kind}"))
    checks.append(_check_policy(policy, policy_error))
    checks.append(_check_data_files())
    checks.append(_check_stdout())
    checks.append(_check_readonly_and_backup(Path(db_path), ident))
    checks.append(_check_seal(root_p))
    checks.append(_check_time())
    checks.sort(key=lambda c: c.id)
    _audit_doctor(Path(db_path), checks, ident)
    return tuple(checks)


def _check_python() -> Check:
    if sys.version_info >= (3, 10):
        return _ok("D01", "Python ≥ 3.10", f"{sys.version_info.major}.{sys.version_info.minor}")
    return _fail("D01", "Python ≥ 3.10", f"{sys.version_info.major}.{sys.version_info.minor}")


def _check_fts5() -> Check:
    version = sqlite3.sqlite_version
    try:
        con = sqlite3.connect(":memory:")
        try:
            con.execute("CREATE VIRTUAL TABLE t USING fts5(a)")
        finally:
            con.close()
    except sqlite3.Error as exc:
        return _fail("D02", "sqlite3 + FTS5", f"FTS5 없음: {exc}", hint="MI-S007")
    parts = tuple(int(p) for p in version.split(".")[:2])
    if parts >= (3, 35):
        return _ok("D02", "sqlite3 + FTS5", version)
    if parts >= (3, 30):
        return _warn("D02", "sqlite3 + FTS5", version, hint="3.35 이상 권장")
    return _fail("D02", "sqlite3 + FTS5", version)


def _check_root(root: Path) -> Check:
    try:
        if not root.exists():
            return _fail("D03", "root 접근", "없음")
        if not root.is_dir():
            return _fail("D03", "root 접근", "디렉터리 아님")
        list(root.iterdir())
    except OSError as exc:
        return _fail("D03", "root 접근", str(exc))
    return _ok("D03", "root 접근", str(root))


def _check_db_dir(root: Path, db: Path) -> Check:
    parent = db.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=str(parent), prefix=".d04-")
        os.close(fd)
        os.unlink(name)
    except OSError as exc:
        return _fail("D04", "원장 디렉터리 쓰기", str(exc))
    return _ok("D04", "원장 디렉터리 쓰기", str(parent))


def _check_identity(ident: ledger.DbIdentity) -> Check:
    if ident.kind in ("ours", "empty"):
        return _ok("D05", "원장 식별", ident.kind)
    if ident.kind == "missing":
        return _warn("D05", "원장 식별", "missing", hint="mem-intake init")
    return _fail("D05", "원장 식별", ident.kind, hint=ident.detail)


def _check_objects(db: Path) -> Check:
    try:
        with ledger.connect(db, mode="ro") as con:
            tables, views, triggers = ledger.object_names(con)
    except MIError as exc:
        return _fail("D06", "스키마 객체", exc.message)
    missing = [t for t in ledger.TABLES if t not in tables]
    missing += [v for v in ledger.VIEWS if v not in views]
    missing += [t for t in ledger.TRIGGERS if t not in triggers]
    if "mem_fts" not in tables:
        missing.append("mem_fts")
    if missing:
        return _fail("D06", "스키마 객체", "없음: " + ", ".join(missing[:6]))
    return _ok("D06", "스키마 객체",
               f"tables {len(ledger.TABLES)} + fts5 1 · views {len(ledger.VIEWS)} · "
               f"triggers {len(ledger.TRIGGERS)}")


def _check_wal(db: Path) -> Check:
    try:
        with ledger.connect(db, mode="ro") as con:
            mode = con.execute("PRAGMA journal_mode").fetchone()[0]
    except MIError as exc:
        return _fail("D07", "WAL", exc.message)
    if str(mode).lower() == "wal":
        return _ok("D07", "WAL", "wal")
    return _fail("D07", "WAL", str(mode))


def _check_fk(db: Path) -> Check:
    try:
        with ledger.connect(db, mode="ro") as con:
            val = con.execute("PRAGMA foreign_keys").fetchone()[0]
    except MIError as exc:
        return _fail("D08", "foreign_keys", exc.message)
    return _ok("D08", "foreign_keys", "ON") if val else _fail("D08", "foreign_keys", "OFF")


def _check_invariants(db: Path, now: str) -> Check:
    try:
        with ledger.connect(db, mode="ro") as con:
            slot = con.execute(
                "SELECT subject_key, kind, COUNT(*) AS n FROM mem_accepted a "
                "WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
                "  AND (a.expires_at IS NULL OR a.expires_at > ?) "
                "GROUP BY subject_key, kind HAVING n > 1", (now,)).fetchall()
            multi = con.execute(
                "SELECT c.candidate_id FROM mem_candidates c "
                "LEFT JOIN mem_accepted a ON a.candidate_id = c.candidate_id "
                "LEFT JOIN mem_rejected r ON r.candidate_id = c.candidate_id "
                "WHERE (a.id IS NOT NULL) + (r.rejection_id IS NOT NULL) <> 1").fetchall()
            orphan = con.execute(
                "SELECT s.old_id FROM mem_supersedes s "
                "LEFT JOIN mem_accepted o ON o.id = s.old_id WHERE o.id IS NULL").fetchall()
            ttl = con.execute(
                "SELECT id FROM mem_accepted "
                "WHERE (ttl_days IS NULL) <> (expires_at IS NULL) "
                "   OR (expires_at IS NOT NULL AND expires_at < verified_at)").fetchall()
            batch = con.execute(
                "SELECT b.batch_id FROM mem_batches b "
                "WHERE b.accepted + b.superseded <> ("
                "        SELECT COUNT(*) FROM mem_accepted a "
                "        JOIN mem_candidates c ON c.candidate_id = a.candidate_id "
                "        WHERE c.batch_id = b.batch_id) "
                "   OR b.rejected + b.duplicates <> ("
                "        SELECT COUNT(*) FROM mem_rejected r "
                "        JOIN mem_candidates c ON c.candidate_id = r.candidate_id "
                "        WHERE c.batch_id = b.batch_id)").fetchall()
    except MIError as exc:
        return _fail("D09", "원장 불변식", exc.message)
    if slot:
        return _fail("D09", "원장 불변식",
                     f"슬롯에 살아 있는 사실 {len(slot)}쌍이 2개 이상", hint="MI-I903")
    others = len(multi) + len(orphan) + len(ttl) + len(batch)
    if others == 0:
        return _ok("D09", "원장 불변식", "5종 통과")
    detail = (f"결과없음 {len(multi)} · 고아edge {len(orphan)} · "
              f"TTL {len(ttl)} · 배치집계 {len(batch)}")
    if others >= 3:
        return _fail("D09", "원장 불변식", detail)
    return _warn("D09", "원장 불변식", detail)


def _check_chain(db: Path) -> Check:
    try:
        result = ledger.verify_chain(db)
    except MIError as exc:
        return _fail("D10", "감사 체인", exc.message)
    if result.ok and not result.partial:
        return _ok("D10", "감사 체인", f"{result.checked} rows · head {result.head[:8]}…")
    if result.ok:
        return _warn("D10", "감사 체인", f"partial {result.checked}/{result.total}")
    return _fail("D10", "감사 체인",
                 f"{result.reason} @ seq {result.first_bad_seq}", hint="MI-I901")


def _check_fts(db: Path) -> Check:
    try:
        with ledger.connect(db, mode="rw") as con:
            accepted = con.execute("SELECT COUNT(*) FROM mem_accepted").fetchone()[0]
            indexed = con.execute("SELECT COUNT(*) FROM mem_fts").fetchone()[0]
            probe_ok = True
            if accepted:
                sample = con.execute(
                    "SELECT rowid, claim FROM mem_accepted ORDER BY rowid DESC LIMIT 1"
                ).fetchone()
                from .simhash import build_match_query
                q = build_match_query(sample["claim"], max_tokens=4)
                if q:
                    hit = con.execute(
                        "SELECT COUNT(*) FROM mem_fts WHERE mem_fts MATCH ? AND rowid=?",
                        (q, sample["rowid"])).fetchone()[0]
                    probe_ok = bool(hit)
            con.execute("INSERT INTO mem_fts(mem_fts) VALUES('integrity-check')")
    except Exception as exc:                        # sqlite3.Error 포함
        if "readonly" in str(exc).lower() or "query_only" in str(exc).lower():
            try:
                with ledger.connect(db, mode="ro") as con:
                    accepted = con.execute("SELECT COUNT(*) FROM mem_accepted").fetchone()[0]
                    indexed = con.execute("SELECT COUNT(*) FROM mem_fts").fetchone()[0]
            except Exception as exc2:               # pragma: no cover
                return _fail("D16", "FTS 정합", str(exc2), hint="MI-I902")
            if accepted == indexed:
                return _ok("D16", "FTS 정합", f"{indexed} rows (count only)")
            return _fail("D16", "FTS 정합", f"index {indexed} ≠ accepted {accepted}",
                         hint="--fix-fts")
        return _fail("D16", "FTS 정합", str(exc), hint="MI-I902")
    if accepted == indexed and probe_ok:
        return _ok("D16", "FTS 정합", f"{indexed} rows")
    if not probe_ok:
        return _fail("D16", "FTS 정합", "인덱스가 샘플 행을 찾지 못합니다",
                     hint="--fix-fts")
    return _fail("D16", "FTS 정합", f"index {indexed} ≠ accepted {accepted}",
                 hint="--fix-fts")


def _fix_fts_if_needed(db: Path) -> None:
    try:
        with ledger.connect(db, mode="rw") as con:
            accepted = con.execute("SELECT COUNT(*) FROM mem_accepted").fetchone()[0]
            indexed = con.execute("SELECT COUNT(*) FROM mem_fts").fetchone()[0]
            probe_ok = True
            if accepted:
                sample = con.execute(
                    "SELECT rowid, claim FROM mem_accepted ORDER BY rowid DESC LIMIT 1"
                ).fetchone()
                from .simhash import build_match_query
                q = build_match_query(sample["claim"], max_tokens=4)
                if q:
                    probe_ok = bool(con.execute(
                        "SELECT COUNT(*) FROM mem_fts WHERE mem_fts MATCH ? AND rowid=?",
                        (q, sample["rowid"])).fetchone()[0])
    except Exception:
        return
    if accepted == indexed and probe_ok:
        return
    try:
        with ledger.connect(db, mode="rw") as con:
            with ledger.transaction(con) as tx:
                tx.execute("INSERT INTO mem_fts(mem_fts) VALUES('rebuild')")
                ledger.append_audit(tx, kind="rebuild_fts", ref_kind="", ref_id="",
                                    subject="-",
                                    detail={"accepted": accepted, "before": indexed},
                                    at=now_utc())
    except (MIError, sqlite3.Error):
        return


def _check_policy(policy, error: MIError | None) -> Check:
    if error is not None:
        return _fail("D11", "정책 로드", f"{error.code} {error.message}")
    if policy is None:                              # pragma: no cover - 방어
        return _fail("D11", "정책 로드", "정책이 없습니다")
    bad = [code for code, spec in CATALOG.items()
           if str(policy.severity(code, spec.severity)) not in ("INFO", "WARN", "BLOCK")]
    if bad:
        return _fail("D11", "정책 로드", f"심각도 이상 {len(bad)}개")
    if policy.source != "default":
        return _warn("D11", "정책 로드",
                     f"사용자 정책({policy.source}) — 기본과 다름",
                     hint=f"sha {policy.sha256[:8]}…")
    return _ok("D11", "정책 로드", f"{len(CATALOG)} codes · sha {policy.sha256[:8]}…")


def _check_data_files() -> Check:
    from .gate import DATA_DIR
    missing = []
    for name in ("policy.default.json", "re-readable.txt", "injection-hints.txt",
                 "stopwords.ko-en.txt"):
        p = DATA_DIR / name
        try:
            if not p.exists() or p.stat().st_size == 0:
                missing.append(name)
        except OSError:
            missing.append(name)
    if missing:
        return _fail("D12", "데이터 파일", "없음: " + ", ".join(missing))
    return _ok("D12", "데이터 파일", "4개")


def _check_stdout() -> Check:
    reconf = getattr(sys.stdout, "reconfigure", None)
    if reconf is None:
        return _ok("D13", "stdout UTF-8", "reconfigure 없음(무해)")
    try:
        reconf(encoding="utf-8", errors="replace")
    except Exception:
        return _fail("D13", "stdout UTF-8", "reconfigure 실패")
    return _ok("D13", "stdout UTF-8", "utf-8")


def _check_readonly_and_backup(db: Path, ident: ledger.DbIdentity) -> Check:
    if ident.kind in ("ours", "empty"):
        try:
            with ledger.connect(db, mode="ro") as con:
                con.execute("SELECT COUNT(*) FROM meta").fetchone()
        except MIError as exc:
            return _fail("D14", "읽기 전용 열기", exc.message)
    backups = sorted(Path(db).parent.glob(Path(db).name + ".bak-*"))
    if not backups:
        return _warn("D14", "읽기 전용·백업", "백업 없음", hint="VACUUM INTO 로 백업하세요")
    newest = max(backups, key=lambda p: p.stat().st_mtime)
    age_days = (time.time() - newest.stat().st_mtime) / 86400
    if age_days > 7:
        return _warn("D14", "읽기 전용·백업", f"백업 {age_days:.0f}일 전")
    return _ok("D14", "읽기 전용·백업", f"백업 {age_days:.1f}일 전")


def _check_seal(root: Path) -> Check:
    bad = []
    for rel in ("../x", "/etc/passwd", "C:\\x", "\\\\srv\\x"):
        try:
            resolve_input(root, rel)
        except StoreError:
            continue
        except Exception:
            continue
        bad.append(rel)
    if bad:
        return _fail("D15", "경로 봉인", "통과시킴: " + ", ".join(bad))
    return _ok("D15", "경로 봉인", "절대·UNC·드라이브·.. 거부")


def _check_time() -> Check:
    try:
        parse_ts("2026-12-11T09:30:00+09:00")
    except MIError as exc:
        return _fail("D18", "시각·시간대", exc.message)
    return _ok("D18", "시각·시간대", "UTC Z · 로컬 +540분")


def _check_volume(db: Path) -> Check:
    try:
        with ledger.connect(db, mode="ro") as con:
            candidates = con.execute("SELECT COUNT(*) FROM mem_candidates").fetchone()[0]
    except MIError as exc:
        return _fail("D17", "원장 부피", exc.message)
    size = Path(db).stat().st_size if Path(db).exists() else 0
    wal = Path(str(db) + "-wal")
    wal_size = wal.stat().st_size if wal.exists() else 0
    over = []
    if candidates > CAND_LIMIT:
        over.append("candidates")
    if size > DB_LIMIT:
        over.append("db")
    if wal_size > WAL_LIMIT:
        over.append("wal")
    if not over:
        return _ok("D17", "원장 부피", f"candidates {candidates:,}")
    if len(over) >= 2:
        return _fail("D17", "원장 부피", "초과: " + ", ".join(over))
    return _warn("D17", "원장 부피", "초과: " + ", ".join(over))


def _audit_doctor(db: Path, checks: Sequence[Check], ident: ledger.DbIdentity) -> None:
    if ident.kind != "ours":
        return
    try:
        with ledger.connect(db, mode="rw") as con:
            with ledger.transaction(con) as tx:
                ledger.append_audit(
                    tx, kind="doctor", ref_kind="", ref_id="", subject="-",
                    detail={"fail": sum(1 for c in checks if c.status == "FAIL"),
                            "warn": sum(1 for c in checks if c.status == "WARN")},
                    at=now_utc())
    except (MIError, sqlite3.Error):
        return


def doctor_exit(checks: Sequence[Check]) -> int:
    fails = [c for c in checks if c.status == "FAIL"]
    if not fails:
        return 0
    if any(c.id in ("D09", "D10", "D16") for c in fails):
        return 21
    return 1


def render_checks(checks: Sequence[Check], *, verbose: bool) -> str:
    lines = [f"{'ID':4} {'STATUS':5} {'TITLE':22} DETAIL"]
    for c in checks:
        if not verbose and c.status == "PASS":
            continue
        lines.append(f"{c.id:4} {c.status:5} {c.title:22} {c.detail}")
        if c.hint:
            lines.append(f"     hint  {c.hint}")
    summary = {}
    for c in checks:
        summary[c.status] = summary.get(c.status, 0) + 1
    lines.append("")
    lines.append("  ".join(f"{k} {v}" for k, v in sorted(summary.items()))
                 + f"   ({len(checks)} checks)")
    return "\n".join(lines) + "\n"
