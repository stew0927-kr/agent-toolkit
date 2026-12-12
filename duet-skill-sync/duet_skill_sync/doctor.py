"""자기 상태 검사 D01~D16 (§12.1). 원장이 없어도 돈다."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from . import ledger, linter, models, parser, paths
from . import text as text_mod
from .errors import DssError
from .models import SCHEMA_VERSION, TOOL_VERSION, Policy

TRIGGER_TABLES = ("audit_events", "waivers", "drift_events", "lint_findings", "exports")


@dataclass(frozen=True)
class DoctorResult:
    checks: list[dict[str, Any]]
    summary: Mapping[str, int]
    exit_code: int


def _check(cid: str, status: str, detail: str) -> dict[str, Any]:
    return {"id": cid, "status": status, "detail": detail}


def run_doctor(root: Path, *, db_path: Path, rules_path: Path | None, policy: Policy,
               now: int) -> DoctorResult:
    checks: list[dict[str, Any]] = []
    root_path = Path(root)
    con: sqlite3.Connection | None = None
    identity = None
    chain = None
    try:
        # D01 Python
        if sys.version_info >= (3, 10):
            checks.append(_check("D01", "pass", f"python {sys.version.split()[0]}"))
        else:  # pragma: no cover
            checks.append(_check("D01", "fail", f"python {sys.version.split()[0]}"))

        # D02 root
        try:
            canonical = paths.canonical_root(root_path)
            ok = canonical.is_dir()
        except DssError as exc:
            canonical = root_path
            ok = False
            detail = exc.message
        checks.append(_check("D02", "pass" if ok else "fail",
                             str(canonical) if ok else "루트 없음"))

        # D03 sources
        surface = None
        try:
            surface = parser.parse_surface(canonical, policy=policy)
            count = len(surface.sources)
            checks.append(_check("D03", "pass" if count >= 1 else "warn",
                                 f"{count} sources"))
        except DssError as exc:
            checks.append(_check("D03", "warn", f"표면 없음: {exc.code}"))

        # ledger-dependent
        if Path(db_path).is_file():
            try:
                con = ledger.connect(Path(db_path), readonly=True)
            except DssError as exc:
                checks.append(_check("D04", "fail", exc.code))
                con = None
        if con is None:
            for cid in ("D04", "D05", "D06", "D07", "D08", "D09", "D13", "D15"):
                if cid == "D04":
                    checks.append(_check("D04", "warn", "원장 없음(init 전)"))
                else:
                    checks.append(_check(cid, "warn", "원장 없음"))
        else:
            identity = ledger.check_identity(con)
            if identity.state == "ours":
                checks.append(_check("D04", "pass", "원장 식별 ok"))
            elif identity.state == "missing":
                checks.append(_check("D04", "warn", "원장 없음(init 전)"))
            else:
                checks.append(_check("D04", "fail", identity.state))
            # D05
            if identity.state == "future":
                checks.append(_check("D05", "fail", f"user_version {identity.user_version}"))
            elif identity.state != "ours":
                checks.append(_check("D05", "warn", identity.state))
            else:
                uv = int(ledger._pragma(con, "user_version") or 0)
                meta = ledger.read_meta(con, "schema_version")
                if uv == SCHEMA_VERSION and meta == str(SCHEMA_VERSION):
                    checks.append(_check("D05", "pass", f"user_version {uv}"))
                else:
                    checks.append(_check("D05", "fail", f"user_version {uv} meta {meta}"))
            # D06
            mode = str(ledger._pragma(con, "journal_mode") or "")
            checks.append(_check("D06", "pass" if mode.lower() == "wal" else "warn", mode))
            # D07 synchronous — 읽기 연결은 PRAGMA 를 바꾸지 않는다. 쓰기 연결로 본다.
            try:
                wcon = ledger.connect(Path(db_path))
                try:
                    sync = int(ledger._pragma(wcon, "synchronous") or 0)
                finally:
                    wcon.close()
                checks.append(_check("D07", "pass" if sync == 2 else "fail", f"synchronous {sync}"))
            except DssError as exc:
                checks.append(_check("D07", "fail", exc.code))
            # D08 chain
            try:
                chain = ledger.verify_chain(con)
                status = {"ok": "pass", "partial": "warn"}.get(chain.state, "fail")
                checks.append(_check("D08", status,
                                     f"{chain.state} {chain.checked} {chain.detail}".strip()))
            except DssError as exc:
                checks.append(_check("D08", "fail", exc.code))
            # D09 triggers
            try:
                names = {row[0] for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}
                expected = {f"{table}_{kind}" for table in TRIGGER_TABLES
                            for kind in ("no_update", "no_delete")}
                missing = expected - names
                checks.append(_check("D09", "pass" if not missing else "fail",
                                     f"{len(names)} triggers" +
                                     ("" if not missing else " missing " +
                                      ",".join(sorted(missing)))))
            except sqlite3.Error as exc:  # pragma: no cover
                checks.append(_check("D09", "fail", str(exc)))
            # D13 no secrets in ledger
            secrets = text_mod.secret_patterns(policy)
            hits = 0
            try:
                for row in con.execute("SELECT preview, file_path FROM lint_findings").fetchall():
                    blob = (row[0] or "") + " " + (row[1] or "")
                    for _kind, pattern in secrets:
                        import re
                        if re.search(pattern, blob):
                            hits += 1
                for row in con.execute("SELECT rel_path FROM sources").fetchall():
                    for _kind, pattern in secrets:
                        import re
                        if re.search(pattern, row[0] or ""):
                            hits += 1
                for row in con.execute("SELECT reason FROM waivers").fetchall():
                    for _kind, pattern in secrets:
                        import re
                        if re.search(pattern, row[0] or ""):
                            hits += 1
            except sqlite3.Error:  # pragma: no cover
                pass
            checks.append(_check("D13", "pass" if hits == 0 else "fail",
                                 "비밀값 패턴 0" if hits == 0 else f"{hits} hits"))
            # D15 root_id
            if identity.state == "ours":
                meta_rid = ledger.read_meta(con, "root_id") or ""
                current = paths.root_id(canonical)
                if meta_rid == current:
                    checks.append(_check("D15", "pass", current))
                else:
                    checks.append(_check("D15", "warn",
                                         f"{meta_rid} != {current} (8.3 표기 의심)"))
            else:
                checks.append(_check("D15", "warn", identity.state))

        # D10 pack
        try:
            pack = linter.load_rulepack(rules_path)
            detail = f"{len(pack.rules)} rules, {pack.sha256[:8]}"
            if con is not None and identity is not None and identity.state == "ours":
                meta_hash = ledger.read_meta(con, "rulepack_hash")
                if meta_hash and meta_hash != pack.sha256:
                    checks.append(_check("D10", "fail", "팩 해시가 원장과 다름"))
                else:
                    checks.append(_check("D10", "pass", detail))
            else:
                checks.append(_check("D10", "pass", detail))
        except DssError as exc:
            checks.append(_check("D10", "fail", exc.code))

        # D11 regex safety
        try:
            pack = linter.load_rulepack(rules_path)
            bad = []
            for rule in pack.rules:
                for sig in rule.signals:
                    ok, reason = linter.check_pattern_safety(str(sig["regex"]))
                    if not ok:
                        bad.append(f"{sig['id']}: {reason}")
            checks.append(_check("D11", "pass" if not bad else "fail",
                                 "안전" if not bad else ",".join(bad)))
        except DssError as exc:
            checks.append(_check("D11", "fail", exc.code))

        # D12 parser roundtrip
        try:
            sample = ("---\nname: doctor-probe\ndone_when: \"1줄\"\n---\n\n# 제목\n\n## 하는 일\n- 확인한다.\n")
            doc = parser.parse_text_doc("probe.md", sample.encode("utf-8"), allow_cp949=False)
            parsed = parser.parse_doc(doc)
            ok = len(parsed.sections) >= 2 and len(parsed.sentences) >= 1
            checks.append(_check("D12", "pass" if ok else "fail",
                                 f"{len(parsed.sections)} sections"))
        except DssError as exc:  # pragma: no cover
            checks.append(_check("D12", "fail", exc.code))

        # D14 writable
        try:
            base = Path(db_path).parent if Path(db_path).parent.exists() else Path(canonical)
            with tempfile.NamedTemporaryFile(dir=str(base), prefix=".dss-doctor-",
                                             delete=False) as handle:
                handle.write(b"ok")
                temp_path = Path(handle.name)
            temp_path.unlink()
            checks.append(_check("D14", "pass", str(base)))
        except OSError as exc:
            checks.append(_check("D14", "fail", str(exc)[:80]))

        # D16 streams
        try:
            enc = (sys.stdout.encoding or "").lower().replace("_", "-")
            sample = "한글 ✓"
            data = sample.encode("utf-8")
            ok = data.decode("utf-8") == sample and enc.startswith("utf")
            checks.append(_check("D16", "pass" if ok else "warn", f"stdout {enc}"))
        except Exception as exc:  # noqa: BLE001  # pragma: no cover
            checks.append(_check("D16", "fail", str(exc)[:80]))
    finally:
        if con is not None:
            con.close()
    order = {f"D{i:02d}": i for i in range(1, 17)}
    checks.sort(key=lambda c: order.get(c["id"], 99))
    summary = {"pass": sum(1 for c in checks if c["status"] == "pass"),
               "warn": sum(1 for c in checks if c["status"] == "warn"),
               "fail": sum(1 for c in checks if c["status"] == "fail")}
    return DoctorResult(checks=checks, summary=summary,
                        exit_code=2 if summary["fail"] else 0)
