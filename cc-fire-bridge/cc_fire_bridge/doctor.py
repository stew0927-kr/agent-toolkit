"""doctor D01~D17 — 아무것도 쓰지 않는 자가 진단."""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any, Mapping

from .budget import BudgetClient
from .config import Config
from .errors import CfbError
from .executor import env_values
from .ledger import Ledger, connect
from .models import ASSUMPTIONS, SCHEMA_VERSION, TOOL_VERSION
from .paths import resolve_repo


def _check(cid: str, name: str, status: str, detail: str = "", hint: str = "") -> dict:
    return {"id": cid, "name": name, "status": status, "detail": detail,
            "hint": hint}


def run(config: Config | None, env: Mapping[str, str], *, assumptions: bool = False,
        error: CfbError | None = None) -> tuple[list[dict], int]:
    checks: list[dict] = []
    checks.append(_check(
        "D01", "Python 3.10+",
        "OK" if sys.version_info >= (3, 10) else "FAIL",
        sys.version.split()[0]))

    if error is not None:
        checks.append(_check("D02", "설정 로드", "FAIL", f"{error.code}: {error.message}",
                             error.hint))
    elif config is None:
        checks.append(_check("D02", "설정 로드", "FAIL", "설정이 없습니다",
                             "bridge.toml을 만드세요"))
    elif config.warnings:
        checks.append(_check("D02", "설정 로드", "WARN",
                             ",".join(config.warnings)))
    else:
        checks.append(_check("D02", "설정 로드", "OK", str(config.path)))

    repo = None
    if config is not None:
        try:
            repo = resolve_repo(config.repo.path)
            if repo.head:
                checks.append(_check("D03", "저장소", "OK", repo.head[:12]))
            else:
                checks.append(_check("D03", "저장소", "WARN", "HEAD 미해석",
                                     "git init / rev-parse HEAD"))
        except CfbError as exc:
            checks.append(_check("D03", "저장소", "FAIL", exc.message, exc.hint))
    else:
        checks.append(_check("D03", "저장소", "FAIL", "설정 없음"))

    ledger: Ledger | None = None
    if config is not None:
        try:
            ledger = Ledger.open(config, readonly=True)
        except CfbError as exc:
            status = "FAIL" if exc.code in ("CFB-D001", "CFB-D003", "CFB-D008",
                                            "CFB-D002") else "FAIL"
            checks.append(_check("D04", "원장", status, exc.message, exc.hint))
    else:
        checks.append(_check("D04", "원장", "FAIL", "설정 없음"))

    if ledger is not None:
        checks.append(_check("D04", "원장", "OK", str(ledger.db)))
        try:
            mode = ledger._con.execute("PRAGMA journal_mode").fetchone()[0]
            checks.append(_check("D05", "WAL", "OK" if str(mode).lower() == "wal"
                                 else "FAIL", str(mode)))
        except sqlite3.Error as exc:
            checks.append(_check("D05", "WAL", "FAIL", str(exc)))
        try:
            version = int(ledger._con.execute("PRAGMA user_version").fetchone()[0])
            checks.append(_check("D06", "스키마 버전",
                                 "OK" if version == SCHEMA_VERSION else "FAIL",
                                 str(version)))
        except sqlite3.Error as exc:
            checks.append(_check("D06", "스키마 버전", "FAIL", str(exc)))
        meta_root = ledger.meta("root_id")
        if repo is not None and meta_root:
            checks.append(_check("D07", "root_id",
                                 "OK" if meta_root == repo.root_id else "FAIL",
                                 f"{meta_root} vs {repo.root_id}"))
        else:
            checks.append(_check("D07", "root_id", "WARN", "비교 불가"))
        chain = ledger.verify_chain()
        if chain.ok:
            checks.append(_check("D08", "체인", "OK", f"{chain.events} events"))
        elif chain.warnings and not chain.problems:
            checks.append(_check("D08", "체인", "WARN", ",".join(chain.problems)))
        else:
            checks.append(_check("D08", "체인", "FAIL",
                                 "; ".join(chain.problems[:3]) or "체인 손상",
                                 "백업 후 복원"))
        anchor = chain.anchor_status
        if anchor in ("ok", "absent"):
            checks.append(_check("D09", "앵커", "OK", anchor))
        elif anchor == "stale":
            checks.append(_check("D09", "앵커", "WARN", "stale"))
        else:
            checks.append(_check("D09", "앵커", "FAIL", anchor))
        try:
            duplicates = ledger._con.execute(
                "SELECT attempt_id, COUNT(*) AS n FROM calls WHERE outcome='fired' "
                "AND attempt_id IS NOT NULL GROUP BY attempt_id HAVING COUNT(*) > 1"
            ).fetchall()
            if duplicates:
                checks.append(_check("D15", "calls 중복", "FAIL",
                                     f"{len(duplicates)} attempt_id 중복"))
            else:
                checks.append(_check("D15", "calls 중복", "OK", "0"))
        except sqlite3.Error as exc:
            checks.append(_check("D15", "calls 중복", "FAIL", str(exc)))
        try:
            counts = {}
            for kind, table in (("attempt", "attempts"), ("approval", "approvals"),
                                ("task", "tasks")):
                rows = ledger._con.execute(
                    f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
                guard = ledger._con.execute(
                    "SELECT COUNT(*) AS n FROM immutability_guard WHERE kind=?",
                    (kind,)).fetchone()["n"]
                counts[kind] = (int(rows), int(guard))
            bad = [f"{k}:{v[0]}/{v[1]}" for k, v in counts.items() if v[0] != v[1]]
            if bad:
                checks.append(_check("D16", "immutability_guard", "WARN",
                                     ", ".join(bad), "repair"))
            else:
                checks.append(_check("D16", "immutability_guard", "OK",
                                     "1:1"))
        except sqlite3.Error as exc:
            checks.append(_check("D16", "immutability_guard", "FAIL", str(exc)))
        try:
            fk = ledger._con.execute("PRAGMA foreign_keys").fetchone()[0]
            rt = ledger._con.execute("PRAGMA recursive_triggers").fetchone()[0]
            jm = ledger._con.execute("PRAGMA journal_mode").fetchone()[0]
            ok = bool(fk) and bool(rt) and str(jm).lower() == "wal"
            checks.append(_check("D17", "연결 PRAGMA", "OK" if ok else "FAIL",
                                 f"foreign_keys={fk} recursive_triggers={rt} "
                                 f"journal_mode={jm}"))
        except sqlite3.Error as exc:
            checks.append(_check("D17", "연결 PRAGMA", "FAIL", str(exc)))
    else:
        for cid, name in (("D05", "WAL"), ("D06", "스키마 버전"), ("D07", "root_id"),
                          ("D08", "체인"), ("D09", "앵커"), ("D15", "calls 중복"),
                          ("D16", "immutability_guard"), ("D17", "연결 PRAGMA")):
            checks.append(_check(cid, name, "FAIL", "원장 없음"))

    # D10·D11 예산
    if config is None:
        checks.append(_check("D10", "예산 원장", "WARN", "설정 없음"))
        checks.append(_check("D11", "단가 등록", "WARN", "설정 없음"))
    elif not config.budget.enabled:
        checks.append(_check("D10", "예산 원장", "WARN", "budget.enabled=false"))
        checks.append(_check("D11", "단가 등록", "WARN", "budget.enabled=false"))
    else:
        client = BudgetClient(config)
        ok, version = client.available()
        if ok:
            checks.append(_check("D10", "예산 원장", "OK", version))
            models = client.price_models()
            checks.append(_check("D11", "단가 등록",
                                 "OK" if config.budget.model in models else "WARN",
                                 f"{config.budget.model} "
                                 f"{'등록' if config.budget.model in models else '미등록'}"))
        else:
            checks.append(_check("D10", "예산 원장", "WARN", version))
            checks.append(_check("D11", "단가 등록", "WARN", "budgetctl 없음"))

    # D12 실행기
    if config is None:
        checks.append(_check("D12", "실행기", "WARN", "설정 없음"))
    else:
        command = config.local.command
        found = shutil.which(command) or (Path(command).exists() if command else False)
        if found:
            checks.append(_check("D12", "실행기", "OK", command))
        else:
            checks.append(_check("D12", "실행기", "WARN",
                                 f"{command} 없음(로컬 미사용 가능)"))

    # D13 클라우드
    if config is None:
        checks.append(_check("D13", "클라우드 설정", "WARN", "설정 없음"))
    else:
        problems = []
        if not config.cloud.routine_id:
            problems.append("routine_id 빈 값")
        if not env.get(config.cloud.token_env):
            problems.append(f"{config.cloud.token_env} 없음")
        if problems:
            checks.append(_check("D13", "클라우드 설정", "WARN", ", ".join(problems)))
        else:
            checks.append(_check("D13", "클라우드 설정", "OK", config.cloud.base_url))

    # D14 쓰기 가능
    if config is None:
        checks.append(_check("D14", "증거 디렉터리", "FAIL", "설정 없음"))
    else:
        try:
            base = config.ledger_dir()
            target = config.evidence_dir()
            probe = target if target.exists() else base
            ok = probe.exists() and os.access(probe, os.W_OK)
            checks.append(_check("D14", "증거 디렉터리", "OK" if ok else "FAIL",
                                 str(target)))
        except CfbError as exc:
            checks.append(_check("D14", "증거 디렉터리", "FAIL", exc.message))

    if assumptions:
        for key, text in ASSUMPTIONS.items():
            checks.append(_check(key, "가정", "OK", text))

    if ledger is not None:
        ledger.close()
    fails = [c for c in checks if c["status"] == "FAIL"]
    warns = [c for c in checks if c["status"] == "WARN"]
    if fails:
        return checks, 5
    if warns:
        return checks, 1
    return checks, 0
