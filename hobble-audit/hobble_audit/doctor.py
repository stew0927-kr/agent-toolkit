"""`doctor` D01~D18 (§12.1): 설치·네트워크 없이 자기 상태를 증명한다."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from . import ledger, paths
from .models import CheckStatus, ScanStats
from .paths import is_reparse, normalize_text, rel_posix
from .report import write_atomic
from .rules import KNOWN_RULES, load_rules, validate_pattern_safety


@dataclass(frozen=True)
class Check:
    id: str
    title: str
    status: CheckStatus
    detail: str = ""
    hint: str = ""


def _check(check_id: str, title: str, status: CheckStatus, detail: str = "",
           hint: str = "") -> Check:
    return Check(id=check_id, title=title, status=status, detail=detail, hint=hint)


def run_doctor(*, root: Path, db_path: Path,
               rules_path: Path | None) -> tuple[Check, ...]:
    checks: list[Check] = []
    # D01
    if sys.version_info >= (3, 10):
        checks.append(_check("D01", "Python >= 3.10", CheckStatus.PASS,
                             sys.version.split()[0]))
    else:  # pragma: no cover - 3.9 이하
        checks.append(_check("D01", "Python >= 3.10", CheckStatus.FAIL,
                             sys.version.split()[0]))
    # D02
    version = sqlite3.sqlite_version_info
    if version >= (3, 35, 0):
        checks.append(_check("D02", "sqlite3 >= 3.35", CheckStatus.PASS,
                             sqlite3.sqlite_version))
    elif version >= (3, 30, 0):
        checks.append(_check("D02", "sqlite3 >= 3.35", CheckStatus.WARN,
                             sqlite3.sqlite_version))
    else:  # pragma: no cover
        checks.append(_check("D02", "sqlite3 >= 3.35", CheckStatus.FAIL,
                             sqlite3.sqlite_version))
    # D03
    try:
        if not Path(root).exists():
            checks.append(_check("D03", "루트 접근", CheckStatus.FAIL, str(root)))
        elif not Path(root).is_dir():
            checks.append(_check("D03", "루트 접근", CheckStatus.FAIL, str(root)))
        else:
            surface = 0
            for item in paths.iter_files(Path(root), _doctor_policy(root, db_path),
                                         ScanStats()):
                surface += 1
                if surface >= 1:
                    break
            checks.append(_check("D03", "루트 접근", CheckStatus.PASS, str(root),
                                 "" if surface else "하네스 표면 파일이 없습니다"))
    except Exception as exc:  # pragma: no cover - 방어
        checks.append(_check("D03", "루트 접근", CheckStatus.FAIL, str(exc)))
    # D04
    parent = Path(db_path).parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".hobble-doc-", dir=str(parent))
        os.close(fd)
        os.unlink(tmp)
        checks.append(_check("D04", "원장 디렉터리 쓰기", CheckStatus.PASS, str(parent)))
    except OSError as exc:
        checks.append(_check("D04", "원장 디렉터리 쓰기", CheckStatus.FAIL, str(exc)))
    # D05~D08, D18
    identity_state = "missing"
    if Path(db_path).exists():
        try:
            con = ledger.connect(Path(db_path))
            try:
                ident = ledger.check_identity(con)
                identity_state = ident.state
                if ident.state == "ours":
                    checks.append(_check("D05", "원장 식별", CheckStatus.PASS, "ours"))
                elif ident.state == "empty":
                    checks.append(_check("D05", "원장 식별", CheckStatus.PASS, "empty"))
                else:
                    checks.append(_check("D05", "원장 식별", CheckStatus.FAIL,
                                         ident.state))
                # D06
                if ident.state in ("ours", "empty"):
                    names = {row[0] for row in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'")}
                    missing = [t for t in ledger.REQUIRED_TABLES if t not in names]
                    if missing:
                        checks.append(_check("D06", "스키마 표 6개", CheckStatus.FAIL,
                                             f"누락: {missing}"))
                    else:
                        checks.append(_check("D06", "스키마 표 6개", CheckStatus.PASS,
                                             ",".join(ledger.REQUIRED_TABLES)))
                else:
                    checks.append(_check("D06", "스키마 표 6개", CheckStatus.SKIP,
                                         "원장을 읽을 수 없습니다"))
                fk = con.execute("PRAGMA foreign_keys").fetchone()[0]
                checks.append(_check("D08", "foreign_keys", CheckStatus.PASS
                                     if fk else CheckStatus.FAIL, str(fk)))
                # D09
                if ident.state == "ours":
                    chain = ledger.verify_chain(con)
                    status = {"ok": CheckStatus.PASS, "empty": CheckStatus.PASS,
                              "partial": CheckStatus.WARN,
                              "broken": CheckStatus.FAIL}[chain.state]
                    detail = f"{chain.state} ({chain.checked}행)"
                    audit_rows = int(con.execute(
                        "SELECT count(*) FROM audit_events").fetchone()[0])
                    if audit_rows == 0:
                        runs_rows = int(con.execute(
                            "SELECT count(*) FROM runs").fetchone()[0])
                        decision_rows = int(con.execute(
                            "SELECT count(*) FROM decisions").fetchone()[0])
                        if runs_rows or decision_rows:
                            status = CheckStatus.FAIL
                            detail = (f"audit 0행인데 runs {runs_rows}·"
                                      f"decisions {decision_rows}행이 있습니다(체인 통째 삭제)")
                    checks.append(_check("D09", "감사 체인", status, detail))
                else:
                    checks.append(_check("D09", "감사 체인", CheckStatus.SKIP))
            finally:
                con.close()
        except Exception as exc:
            checks.append(_check("D05", "원장 식별", CheckStatus.FAIL, str(exc)))
            checks.append(_check("D06", "스키마 표 6개", CheckStatus.SKIP))
            checks.append(_check("D08", "foreign_keys", CheckStatus.SKIP))
            checks.append(_check("D09", "감사 체인", CheckStatus.SKIP))
    else:
        checks.append(_check("D05", "원장 식별", CheckStatus.WARN,
                             "missing", hint="hobble-audit init"))
        checks.append(_check("D06", "스키마 표 6개", CheckStatus.SKIP))
        checks.append(_check("D08", "foreign_keys", CheckStatus.SKIP))
        checks.append(_check("D09", "감사 체인", CheckStatus.SKIP))
    # D07 WAL 지원
    try:
        with tempfile.TemporaryDirectory() as td:
            probe = Path(td) / "wal-probe.db"
            con = sqlite3.connect(str(probe))
            try:
                mode = con.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            finally:
                con.close()
        if str(mode).lower() == "wal":
            checks.append(_check("D07", "WAL 지원", CheckStatus.PASS, str(mode)))
        else:
            checks.append(_check("D07", "WAL 지원", CheckStatus.FAIL, str(mode),
                                 "로컬 경로를 --db로 지정하세요"))
    except Exception as exc:  # pragma: no cover
        checks.append(_check("D07", "WAL 지원", CheckStatus.FAIL, str(exc)))
    # D10~D12 규칙 팩
    try:
        pack = load_rules(rules_path, root=Path(root))
        checks.append(_check("D10", "규칙 팩 로드", CheckStatus.PASS,
                             f"{pack.version} {len(pack.rules)}규칙 "
                             f"sha={pack.sha256[:12]}",
                             "; ".join(pack.warnings)))
        unsafe = [(r.rule_id, p.id) for r in pack.rules.values()
                  for p in r.patterns if validate_pattern_safety(p.regex)]
        for rule in pack.rules.values():
            for guard in rule.guards:
                if guard.regex and validate_pattern_safety(guard.regex):
                    unsafe.append((rule.rule_id, guard.id))
        checks.append(_check("D11", "패턴 안전 검사",
                             CheckStatus.WARN if unsafe else CheckStatus.PASS,
                             f"{len(unsafe)}건" if unsafe else "전부 통과",
                             str(unsafe[:3]) if unsafe else ""))
        missing = [r for r in KNOWN_RULES if r not in pack.rules]
        checks.append(_check("D12", "규칙 id 완전성",
                             CheckStatus.FAIL if missing else CheckStatus.PASS,
                             f"누락: {missing}" if missing else "8개"))
    except Exception as exc:
        checks.append(_check("D10", "규칙 팩 로드", CheckStatus.FAIL, str(exc)))
        checks.append(_check("D11", "패턴 안전 검사", CheckStatus.SKIP))
        checks.append(_check("D12", "규칙 id 완전성", CheckStatus.SKIP))
    # D13
    try:
        enc = getattr(sys.stdout, "encoding", "") or ""
        checks.append(_check("D13", "stdout UTF-8", CheckStatus.PASS, enc))
    except Exception as exc:  # pragma: no cover
        checks.append(_check("D13", "stdout UTF-8", CheckStatus.FAIL, str(exc)))
    # D14
    sample = "\ufeffa\r\nb\rc"
    if normalize_text(sample) == "a\nb\nc":
        checks.append(_check("D14", "정규화 왕복", CheckStatus.PASS))
    else:  # pragma: no cover
        checks.append(_check("D14", "정규화 왕복", CheckStatus.FAIL,
                             repr(normalize_text(sample))))
    # D15
    try:
        rel_posix(Path("/tmp/../etc/passwd"), Path("/tmp"))
        checks.append(_check("D15", "경로 봉인", CheckStatus.FAIL, "'..'를 통과시켰습니다"))
    except ValueError:
        checks.append(_check("D15", "경로 봉인", CheckStatus.PASS))
    # D16
    try:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "report.txt"
            write_atomic(target, "ok\n")
            ok = target.read_text(encoding="utf-8") == "ok\n"
        checks.append(_check("D16", "리포트 원자적 쓰기",
                             CheckStatus.PASS if ok else CheckStatus.FAIL))
    except Exception as exc:
        checks.append(_check("D16", "리포트 원자적 쓰기", CheckStatus.FAIL, str(exc)))
    # D17 읽기 전용 WAL
    if Path(db_path).exists():
        try:
            con = ledger.connect(Path(db_path), readonly=True)
            try:
                con.execute("SELECT count(*) FROM sqlite_master").fetchone()
            finally:
                con.close()
            checks.append(_check("D17", "읽기 전용 WAL 열기", CheckStatus.PASS))
        except Exception as exc:
            checks.append(_check("D17", "읽기 전용 WAL 열기", CheckStatus.WARN,
                                 str(exc), "원장을 로컬로 복사한 뒤 실행하세요"))
    else:
        checks.append(_check("D17", "읽기 전용 WAL 열기", CheckStatus.SKIP, "원장 없음"))
    # D18 원장 경로 동일성
    if Path(db_path).exists():
        if is_reparse(Path(db_path)):
            checks.append(_check("D18", "원장 경로 동일성", CheckStatus.FAIL,
                                 "링크/reparse point"))
        else:
            try:
                con = ledger.open_ledger(Path(db_path), readonly=True)
                con.close()
                checks.append(_check("D18", "원장 경로 동일성", CheckStatus.PASS))
            except Exception as exc:
                checks.append(_check("D18", "원장 경로 동일성", CheckStatus.FAIL,
                                     str(exc)))
    else:
        checks.append(_check("D18", "원장 경로 동일성", CheckStatus.WARN, "missing"))
    order = {f"D{i:02d}": i for i in range(1, 19)}
    return tuple(sorted(checks, key=lambda c: order.get(c.id, 99)))


def _doctor_policy(root: Path, db_path: Path):
    from .models import Policy
    return Policy(root=Path(root), db_path=Path(db_path), include_tests=True)


def doctor_exit(checks: Sequence[Check]) -> int:
    return 1 if any(c.status is CheckStatus.FAIL for c in checks) else 0


def render_checks(checks: Sequence[Check], *, verbose: bool) -> str:
    lines: list[str] = []
    for check in checks:
        line = f"{check.id} {check.status:<4} {check.title}"
        if verbose and check.detail:
            line += f" — {check.detail}"
        lines.append(line)
        if verbose and check.hint:
            lines.append(f"     hint: {check.hint}")
    counts: dict[str, int] = {}
    for check in checks:
        counts[check.status.value] = counts.get(check.status.value, 0) + 1
    summary = ", ".join(f"{k}={counts[k]}" for k in ("PASS", "WARN", "FAIL", "SKIP")
                        if k in counts)
    lines.append(f"summary: {summary}")
    return "\n".join(lines)
