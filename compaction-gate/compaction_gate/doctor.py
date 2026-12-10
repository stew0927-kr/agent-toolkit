"""doctor D01~D16 — 환경·원장 진단(내용을 바꾸지 않는다)."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from . import ledger as L
from .extractor import compile_safe, is_reparse, resolve_input
from .models import (
    APPLICATION_ID, CheckStatus, LedgerError, Policy, SCHEMA_VERSION, StoreError,
    TOOL_VERSION, Verdict, now_iso,
)
from .rules import CATALOG, load_policy, load_stopwords, load_vocabulary


@dataclass(frozen=True, slots=True)
class Check:
    id: str
    title: str
    status: CheckStatus
    detail: str = ""
    hint: str = ""


def _ok(cid: str, title: str, detail: str = "") -> Check:
    return Check(cid, title, CheckStatus.PASS, detail)


def _warn(cid: str, title: str, detail: str = "", hint: str = "") -> Check:
    return Check(cid, title, CheckStatus.WARN, detail, hint)


def _fail(cid: str, title: str, detail: str = "", hint: str = "") -> Check:
    return Check(cid, title, CheckStatus.FAIL, detail, hint)


def run_doctor(*, root: Path, db_path: Path, policy_path: Path | None
               ) -> tuple[Check, ...]:
    checks: list[Check] = []
    root = Path(root)
    db_path = Path(db_path)

    checks.append(_check_python())
    checks.append(_check_sqlite())
    checks.append(_check_root(root))
    checks.append(_check_dir_writable(db_path))
    ident = L.identify(db_path)
    checks.append(_check_identity(ident))
    checks.append(_check_schema(db_path, ident))
    checks.append(_check_wal(db_path))
    checks.append(_check_foreign_keys(db_path))
    checks.append(_check_invariants(db_path, ident))
    checks.append(_check_chain(db_path, ident))
    checks.append(_check_policy(policy_path, root))
    checks.append(_check_data_files())
    checks.append(_check_stdout())
    checks.append(_check_ro_wal(db_path, ident))
    checks.append(_check_seal(root))
    checks.append(_check_atomic(db_path))

    if ident.kind == "ours":
        try:
            with L.connect(db_path, mode="rw") as con:
                with L.transaction(con):
                    L.append_audit(con, kind="doctor", run_id=None,
                                   subject=f"doctor:{TOOL_VERSION}",
                                   detail={"checks": len(checks)}, at=now_iso(),
                                   actor="local")
        except (L.LedgerError, StoreError, sqlite3.Error):
            checks.append(_warn("D17", "doctor 감사 이벤트", "쓰기가 불가해 생략했습니다",
                                hint="읽기 전용 매체"))
    return tuple(checks)


def _check_python() -> Check:
    if sys.version_info >= (3, 10):
        return _ok("D01", "Python", f"{sys.version_info.major}.{sys.version_info.minor}")
    return _fail("D01", "Python", f"{sys.version_info.major}.{sys.version_info.minor}",
                 hint="Python 3.10+ 가 필요합니다")


def _sqlite_tuple() -> tuple[int, int, int]:
    parts = sqlite3.sqlite_version.split(".")
    while len(parts) < 3:
        parts.append("0")
    return tuple(int(p) for p in parts[:3])  # type: ignore[return-value]


def _check_sqlite() -> Check:
    version = _sqlite_tuple()
    text = sqlite3.sqlite_version
    if version >= (3, 35, 0):
        return _ok("D02", "sqlite3", text)
    if version >= (3, 30, 0):
        return _warn("D02", "sqlite3", text, hint="3.35+ 를 권장합니다")
    return _fail("D02", "sqlite3", text, hint="sqlite3 3.30+ 가 필요합니다")


def _check_root(root: Path) -> Check:
    if not root.exists():
        return _fail("D03", "--root", str(root), hint="디렉터리가 없습니다")
    if not root.is_dir():
        return _fail("D03", "--root", str(root), hint="디렉터리가 아닙니다")
    if not os.access(root, os.R_OK):
        return _fail("D03", "--root", str(root), hint="읽기 권한이 없습니다")
    return _ok("D03", "--root", str(root))


def _check_dir_writable(db_path: Path) -> Check:
    directory = db_path.parent
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _fail("D04", "원장 디렉터리 쓰기", str(exc),
                     hint="쓰기 가능한 --db 를 지정하세요")
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".cg-doctor-", dir=str(directory))
        os.close(fd)
        os.unlink(tmp)
        tmp = None
        return _ok("D04", "원장 디렉터리 쓰기", str(directory))
    except OSError as exc:
        return _fail("D04", "원장 디렉터리 쓰기", str(exc))
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _check_identity(ident: L.DbIdentity) -> Check:
    if ident.kind in ("ours", "empty"):
        return _ok("D05", "원장 식별", ident.kind)
    if ident.kind == "missing":
        return _warn("D05", "원장 식별", "아직 init 하지 않았습니다",
                     hint="compaction-gate init")
    return _fail("D05", "원장 식별", ident.kind, hint=ident.detail)


def _check_schema(db_path: Path, ident: L.DbIdentity) -> Check:
    if ident.kind != "ours":
        return Check("D06", "스키마", CheckStatus.SKIP, "원장이 ours 가 아닙니다")
    try:
        with L.connect(db_path, mode="ro") as con:
            tables = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            views = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='view'")}
            triggers = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'")}
    except (L.LedgerError, sqlite3.Error) as exc:
        return _fail("D06", "스키마", str(exc))
    missing_tables = [t for t in L.TABLE_NAMES if t not in tables]
    missing_views = [v for v in L.VIEW_NAMES if v not in views]
    missing_triggers = [t for t in L.TRIGGER_NAMES if t not in triggers]
    if missing_tables or missing_views or missing_triggers:
        return _fail("D06", "스키마",
                     f"tables {len(missing_tables)} views {len(missing_views)} "
                     f"triggers {len(missing_triggers)} 누락",
                     hint=", ".join((missing_tables + missing_views +
                                     missing_triggers)[:5]))
    return _ok("D06", "스키마", f"표 9 뷰 3 트리거 {len(L.TRIGGER_NAMES)}")


def _check_wal(db_path: Path) -> Check:
    directory = db_path.parent
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".cg-wal-", suffix=".db", dir=str(directory))
        os.close(fd)
    except OSError as exc:
        return _fail("D07", "WAL 지원", str(exc))
    try:
        con = sqlite3.connect(tmp, isolation_level=None)
        try:
            mode = con.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        finally:
            con.close()
        if str(mode).lower() == "wal":
            return _ok("D07", "WAL 지원", "journal_mode=wal")
        return _fail("D07", "WAL 지원", str(mode))
    except sqlite3.Error as exc:
        return _fail("D07", "WAL 지원", str(exc))
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(tmp + suffix)
            except OSError:
                pass


def _check_foreign_keys(db_path: Path) -> Check:
    ident = L.identify(db_path)
    if ident.kind != "ours":
        return Check("D08", "foreign_keys", CheckStatus.SKIP, "원장 없음")
    try:
        with L.connect(db_path, mode="ro") as con:
            value = con.execute("PRAGMA foreign_keys").fetchone()[0]
    except (L.LedgerError, sqlite3.Error) as exc:
        return _fail("D08", "foreign_keys", str(exc))
    if value:
        return _ok("D08", "foreign_keys", "ON")
    return _fail("D08", "foreign_keys", "OFF")


def _check_invariants(db_path: Path, ident: L.DbIdentity) -> Check:
    if ident.kind != "ours":
        return Check("D09", "원장 불변식", CheckStatus.SKIP, "원장 없음")
    problems: list[str] = []
    warnings: list[str] = []
    try:
        with L.connect(db_path, mode="ro") as con:
            for row in con.execute("SELECT run_id, verdict, codes_json FROM compaction_runs"):
                run_id = row["run_id"]
                rows = con.execute(
                    "SELECT effective_severity, code FROM compaction_findings "
                    "WHERE run_id=?", (run_id,)).fetchall()
                worst = 0
                rank = {"INFO": 0, "WARN": 1, "BLOCK": 2}
                for item in rows:
                    worst = max(worst, rank.get(item["effective_severity"], 0))
                expected = ("PASS", "WARN", "BLOCKED")[worst]
                if row["verdict"] != expected:
                    problems.append(f"run {run_id}: verdict {row['verdict']} != {expected}")
                codes = sorted({item["code"] for item in rows})
                try:
                    stored = sorted(set(__import__("json").loads(row["codes_json"])))
                except (TypeError, ValueError):
                    stored = []
                if codes != stored:
                    problems.append(f"run {run_id}: codes_json 불일치")
            monotonic = con.execute(
                "SELECT COUNT(*) FROM compaction_runs r WHERE r.consecutive <> "
                "COALESCE((SELECT MAX(consecutive) FROM compaction_runs x "
                "WHERE x.session_id = r.session_id AND x.seq < r.seq), 0) + 1").fetchone()[0]
            if monotonic:
                problems.append(f"consecutive 단조 위반 {monotonic}건")
            ids = [int(r[0]) for r in con.execute(
                "SELECT run_id FROM compaction_runs ORDER BY run_id")]
            if ids and ids != list(range(min(ids), min(ids) + len(ids))):
                warnings.append("run_id 구멍(롤백·사본에서 정상일 수 있음)")
    except (L.LedgerError, sqlite3.Error) as exc:
        return _fail("D09", "원장 불변식", str(exc))
    if len(problems) >= 3:
        return _fail("D09", "원장 불변식", "; ".join(problems[:3]))
    if problems or warnings:
        return _warn("D09", "원장 불변식", "; ".join((problems + warnings)[:3]))
    return _ok("D09", "원장 불변식", "verdict·codes·consecutive 정상")


def _check_chain(db_path: Path, ident: L.DbIdentity) -> Check:
    if ident.kind != "ours":
        return Check("D10", "감사 체인", CheckStatus.SKIP, "원장 없음")
    try:
        result = L.verify_chain(db_path, limit=50_000, full=True)
    except (L.LedgerError, sqlite3.Error) as exc:
        return _fail("D10", "감사 체인", str(exc))
    if result.ok and not result.partial:
        return _ok("D10", "감사 체인", f"{result.checked}행")
    if result.ok:
        return _warn("D10", "감사 체인", "partial")
    return _fail("D10", "감사 체인", f"{result.reason} @ {result.first_bad_seq}")


def _check_policy(policy_path: Path | None, root: Path) -> Check:
    try:
        path = policy_path
        if path is None:
            candidate = Path(root) / "compaction-gate.policy.json"
            path = candidate if candidate.is_file() else None
        policy: Policy = load_policy(path, root=root)
    except Exception as exc:  # noqa: BLE001 - 진단은 어떤 오류도 보고한다
        return _fail("D11", "정책", str(exc), hint="policy validate")
    missing = [code for code in CATALOG if policy.severity(code) is None]
    if missing:
        return _fail("D11", "정책", f"심각도 없음 {missing[:3]}")
    if policy.source == "default":
        return _ok("D11", "정책", f"default sha {policy.sha256[:8]}…")
    return _warn("D11", "정책", f"{policy.source} sha {policy.sha256[:8]}…",
                 hint="기본 정책과 다릅니다")


def _check_data_files() -> Check:
    try:
        words = load_stopwords()
        vocab = load_vocabulary()
    except StoreError as exc:
        return _fail("D12", "어휘·불용어", str(exc))
    if not words or not vocab.strong_ko or not vocab.strong_en:
        return _fail("D12", "어휘·불용어", "비어 있습니다")
    return _ok("D12", "어휘·불용어",
               f"stopwords {len(words)} strong {len(vocab.strong_ko)}/{len(vocab.strong_en)}")


def _check_stdout() -> Check:
    stream = sys.stdout
    if not hasattr(stream, "reconfigure"):
        return Check("D13", "stdout UTF-8", CheckStatus.SKIP,
                     "래퍼 스트림(CLI가 시작 시 UTF-8로 재설정)")
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError) as exc:
        return _fail("D13", "stdout UTF-8", str(exc))
    return _ok("D13", "stdout UTF-8", getattr(stream, "encoding", None) or "utf-8")


def _check_ro_wal(db_path: Path, ident: L.DbIdentity) -> Check:
    if ident.kind != "ours":
        return Check("D14", "읽기 전용 WAL", CheckStatus.SKIP, "원장 없음")
    try:
        with L.connect(db_path, mode="ro") as con:
            con.execute("SELECT COUNT(*) FROM audit_events").fetchone()
    except L.LedgerError as exc:
        if "-shm" in str(exc.hint) or "unable to open" in str(exc.hint).lower():
            return _warn("D14", "읽기 전용 WAL", str(exc),
                         hint="쓰기 가능한 곳으로 원장을 옮기세요")
        return _warn("D14", "읽기 전용 WAL", str(exc), hint="원장을 쓰기 가능한 곳으로")
    except sqlite3.Error as exc:
        return _fail("D14", "읽기 전용 WAL", str(exc))
    return _ok("D14", "읽기 전용 WAL", "mode=ro SELECT ok")


def _check_seal(root: Path) -> Check:
    try:
        compile_safe("a+", max_chars=200)
    except StoreError:
        pass
    try:
        resolve_input(Path("..") / "cg-not-here.txt", root=root, must_exist=False,
                      seal=True)
        return _fail("D15", "경로 봉인", "root 밖 경로가 통과했습니다",
                     hint="버그입니다")
    except StoreError:
        pass
    try:
        resolve_input(Path("\\\\server\\share\\x"), root=root, must_exist=False)
        return _fail("D15", "경로 봉인", "UNC 경로가 통과했습니다")
    except StoreError:
        pass
    probe = root / ".cg-reparse-probe"
    return _ok("D15", "경로 봉인", "..·UNC 거부, reparse 판정 준비")


def _check_atomic(db_path: Path) -> Check:
    directory = db_path.parent
    try:
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / ".cg-doctor-atomic.txt"
        L.write_atomic(target, "probe\n")
        try:
            os.unlink(target)
        except OSError as exc:
            return _warn("D16", "원자적 쓰기", f"삭제 실패: {exc}",
                         hint="핸들 누수를 의심하세요")
        return _ok("D16", "원자적 쓰기", "write+delete ok")
    except (StoreError, OSError) as exc:
        return _fail("D16", "원자적 쓰기", str(exc))


def doctor_exit(checks: Sequence[Check]) -> int:
    return 1 if any(c.status is CheckStatus.FAIL for c in checks) else 0


def render_checks(checks: Sequence[Check], *, verbose: bool) -> str:
    lines = [f"compaction-gate {TOOL_VERSION}  doctor", ""]
    width = max((len(c.id) for c in checks), default=3)
    for check in checks:
        lines.append(f"  {check.id:<{width}}  {str(check.status):<4}  "
                     f"{check.title}  {check.detail}".rstrip())
        if check.hint and (verbose or check.status is not CheckStatus.PASS):
            lines.append(f"        hint: {check.hint}")
    summary: dict[str, int] = {}
    for check in checks:
        summary[str(check.status)] = summary.get(str(check.status), 0) + 1
    lines.append("")
    lines.append("summary  " + "  ".join(f"{k} {v}" for k, v in sorted(summary.items())))
    lines.append("")
    return "\n".join(lines)
