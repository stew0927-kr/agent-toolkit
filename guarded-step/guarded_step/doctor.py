"""``guarded-step doctor`` — D01..D14 (PLAN §4.3).

Other tools' SQLite files are never opened here (design P3): their own
``doctor`` is called and its answer is copied into the check list.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

from .config import load_config, resolve_home
from .errors import ConfigError, GSError
from .tools import (MIN_VERSION, Tools, resolve, version_tuple)

CHECK_ORDER = [f"D{i:02d}" for i in range(1, 15)]


class Check:
    def __init__(self, cid: str, name: str, status: str, detail: str = "",
                 fix: str = "") -> None:
        self.id = cid
        self.name = name
        self.status = status
        self.detail = detail
        self.fix = fix

    def as_dict(self) -> dict:
        payload = {"id": self.id, "status": self.status, "name": self.name,
                   "detail": self.detail}
        if self.fix:
            payload["fix"] = self.fix
        return payload


def _missing(specs: dict, name: str) -> bool:
    return name not in specs


def collect(args) -> tuple[list, object, Path]:
    checks: list = []
    cfg_error = None
    try:
        cfg = load_config(args.config, require=False)
    except ConfigError as exc:
        cfg = load_config(None, require=False)
        cfg_error = exc
    if args.home:
        cfg = replace(cfg, home=str(resolve_home(args.home, cfg.home)))
    home = Path(cfg.home or resolve_home(None, None))

    # D01 python
    checks.append(Check("D01", "python", "OK" if sys.version_info >= (3, 10) else "FAIL",
                        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"))

    # D02 config
    if cfg_error is not None:
        checks.append(Check("D02", "config", "FAIL", cfg_error.message, "--config 경로·내용 확인"))
    elif cfg.path is None:
        checks.append(Check("D02", "config", "SKIP", "설정 파일 없음"))
    else:
        checks.append(Check("D02", "config", "OK", f"{cfg.path} steps={len(cfg.steps)}"))

    # D03..D06 discovery
    specs = {}
    options = getattr(args, "tool_options", {}) or {}
    for cid, name in (("D03", "run-journal"), ("D04", "budgetctl"),
                      ("D05", "circuit-guard")):
        spec = resolve(name, options=options, cfg_tools=cfg.tools)
        if spec is None:
            checks.append(Check(cid, f"{name} discovery", "FAIL",
                                "찾을 수 없음", f"--tool {name}=PATH 또는 GS_TOOL_* 설정"))
        else:
            specs[name] = spec
            checks.append(Check(cid, f"{name} discovery", "OK",
                                f"{spec.source}: {' '.join(spec.argv_prefix)}"))
    if cfg.needs_stream:
        spec = resolve("stream-guard", options=options, cfg_tools=cfg.tools)
        if spec is None:
            checks.append(Check("D06", "stream-guard discovery", "FAIL",
                                "sse 단계가 있는데 도구를 찾을 수 없음",
                                "--tool stream-guard=PATH"))
        else:
            specs["stream-guard"] = spec
            checks.append(Check("D06", "stream-guard discovery", "OK", spec.source))
    else:
        checks.append(Check("D06", "stream-guard discovery", "SKIP", "sse 단계 없음"))

    bundle = Tools(specs, home=home, timeout=10.0, circuit_config=cfg.circuit_config)

    # D07 versions
    problems = []
    for name, spec in specs.items():
        version = bundle.version(name, timeout=10.0)
        if version is None:
            problems.append(f"{name}: 응답 없음")
        elif version_tuple(version) < version_tuple(MIN_VERSION[name]):
            problems.append(f"{name}: {version} < {MIN_VERSION[name]}")
    if problems:
        checks.append(Check("D07", "tool versions", "FAIL", "; ".join(problems)))
    else:
        checks.append(Check("D07", "tool versions", "OK",
                            ", ".join(f"{n}={bundle.version(n)}" for n in specs) or "없음"))

    # D08 run-journal doctor
    journal_db = home / "journal.db"
    if "run-journal" in specs and not journal_db.exists():
        checks.append(Check("D08", "run-journal doctor", "SKIP",
                            "journal.db 가 아직 없다 (첫 실행이 만든다)"))
    elif "run-journal" in specs:
        result = bundle.journal(["--json", "doctor"])
        ok = bool((result.json or {}).get("ok")) and result.code == 0
        if result.code != 0 or not ok:
            broken = []
            for item in (result.json or {}).get("checks") or []:
                if isinstance(item, dict) and item.get("ok") is False:
                    broken.append(f"{item.get('id')}:{item.get('name')}")
            checks.append(Check("D08", "run-journal doctor", "FAIL",
                                f"exit {result.code} {' '.join(broken)}".strip(),
                                "run-journal doctor --fix"))
        else:
            checks.append(Check("D08", "run-journal doctor", "OK", "20 checks"))
    else:
        checks.append(Check("D08", "run-journal doctor", "FAIL", "도구 없음"))

    # D09 budgetctl doctor
    budget_db = home / "budget.db"
    if "budgetctl" in specs and not budget_db.exists():
        if cfg.needs_budget:
            checks.append(Check("D09", "budgetctl doctor", "FAIL",
                                "budget.db 가 없다 — 예산 단계가 있다",
                                "budgetctl --db \"$GS_HOME/budget.db\" init"))
        else:
            checks.append(Check("D09", "budgetctl doctor", "SKIP",
                                "예산 단계 없음 · DB 없음"))
    elif "budgetctl" in specs:
        result = bundle.budget(["--json", "doctor"])
        payload = result.json or {}
        ok = result.code == 0 and payload.get("ok") is not False
        if not ok:
            failed = payload.get("failed") or []
            checks.append(Check("D09", "budgetctl doctor", "FAIL",
                                f"exit {result.code} failed={','.join(failed)}",
                                "--db 경로·파일 확인"))
        else:
            checks.append(Check("D09", "budgetctl doctor", "OK", "ledger identity ok"))
    else:
        checks.append(Check("D09", "budgetctl doctor", "FAIL", "도구 없음"))

    # D10 circuit-guard doctor
    if "circuit-guard" in specs:
        result = bundle.circuit(["doctor", "--json"])
        if result.code != 0 or (result.json or {}).get("ok") is False:
            checks.append(Check("D10", "circuit-guard doctor", "FAIL",
                                f"exit {result.code}", "circuit-guard doctor --fix"))
        else:
            checks.append(Check("D10", "circuit-guard doctor", "OK", "sqlite ok"))
    else:
        checks.append(Check("D10", "circuit-guard doctor", "FAIL", "도구 없음"))

    # D11 stream-guard doctor
    if "stream-guard" in specs:
        spec = specs["stream-guard"]
        from . import procs
        result = procs.run_tool([*spec.argv_prefix, "--state-dir", str(home / "stream"),
                                 "doctor"], env=spec.env(), timeout=10.0,
                                expect_json=False)
        if result.code != 0:
            checks.append(Check("D11", "stream-guard doctor", "FAIL",
                                f"exit {result.code}"))
        else:
            checks.append(Check("D11", "stream-guard doctor", "OK", "state dir ok"))
    else:
        checks.append(Check("D11", "stream-guard doctor", "SKIP", "sse 단계 없음"))

    # D12 GS_HOME writable / OneDrive / ctx population
    status = "OK"
    detail = str(home)
    fix = ""
    try:
        home.mkdir(parents=True, exist_ok=True)
        for sub in ("tokens", "logs", "ctx", "stream"):
            (home / sub).mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=str(home), prefix=".gs-doctor-",
                                         delete=True) as handle:
            handle.write(b"ok")
            handle.flush()
        if os.name == "posix":
            os.chmod(str(home), 0o700)
    except OSError as exc:
        status = "FAIL" if os.name == "posix" else "WARN"
        detail = f"쓰기 불가: {exc}"
        fix = "--home 또는 GS_HOME 을 쓰기 가능한 경로로"
    if "onedrive" in str(home).lower():
        status = "WARN" if status == "OK" else status
        detail += " (OneDrive 동기화 폴더 — SQLite WAL 잠금 충돌 위험)"
    ctx_files = 0
    try:
        ctx_files = sum(1 for _ in (home / "ctx").rglob("*.json"))
    except OSError:
        pass
    if ctx_files >= 10000:
        status = "WARN" if status == "OK" else status
        detail += f" ctx 파일 {ctx_files}개 — 정리 필요"
    checks.append(Check("D12", "GS_HOME", status, detail, fix))

    # D13 three DB files must be different
    paths = [home / "journal.db", home / "budget.db", home / "circuit.db"]
    same = None
    for i in range(len(paths)):
        for j in range(i + 1, len(paths)):
            a, b = paths[i], paths[j]
            try:
                if a.exists() and b.exists() and os.path.samefile(a, b):
                    same = (a.name, b.name)
            except OSError:
                pass
            if a.resolve() == b.resolve():
                same = (a.name, b.name)
    if same:
        checks.append(Check("D13", "distinct ledgers", "FAIL",
                            f"{same[0]} 와 {same[1]} 가 같은 파일",
                            "DB 경로를 도구별로 분리"))
    else:
        checks.append(Check("D13", "distinct ledgers", "OK", "journal/budget/circuit 분리"))

    # D14 config cross checks
    problems = []
    if cfg_error is not None:
        checks.append(Check("D14", "config cross-check", "SKIP", "설정 오류로 생략"))
    else:
        for step in cfg.steps.values():
            if step.lease_ttl_s < step.max_elapsed + 60:
                problems.append(f"{step.step_id}: lease TTL")
            if not 1 <= step.budget_ttl_s <= 86400:
                problems.append(f"{step.step_id}: budget TTL")
        models = {}
        if cfg.needs_budget and "budgetctl" in specs:
            result = bundle.budget(["--json", "price", "list"])
            for item in (result.json or {}).get("prices") or []:
                if isinstance(item, dict) and item.get("model"):
                    models[item["model"]] = True
            for step in cfg.steps.values():
                if step.budget and step.budget.model not in models:
                    problems.append(f"{step.step_id}: 단가표에 없는 모델 "
                                    f"{step.budget.model}")
        if problems:
            checks.append(Check("D14", "config cross-check", "FAIL", "; ".join(problems),
                                "budgetctl price set / 설정 수정"))
        else:
            checks.append(Check("D14", "config cross-check", "OK",
                                f"steps={len(cfg.steps)}"))

    checks.sort(key=lambda c: CHECK_ORDER.index(c.id) if c.id in CHECK_ORDER else 99)
    return checks, cfg, home


def run_doctor_cli(args) -> int:
    checks, cfg, home = collect(args)
    failed = [c for c in checks if c.status == "FAIL"]
    warned = [c for c in checks if c.status == "WARN"]
    exit_code = 20 if failed else (10 if warned else 0)
    if getattr(args, "strict", False) and warned:
        exit_code = 20

    # cache tool sources/versions for run's result JSON (no extra startup)
    try:
        versions = {}
        sources = {}
        for name in ("run-journal", "budgetctl", "circuit-guard", "stream-guard"):
            spec = resolve(name, cfg_tools=getattr(cfg, "tools", {}))
            if spec is not None:
                sources[name] = spec.source
                bundle = Tools({name: spec}, home=home, timeout=10.0)
                versions[name] = bundle.version(name)
        home.mkdir(parents=True, exist_ok=True)
        with open(home / "tools.json", "w", encoding="utf-8") as handle:
            json.dump({"versions": versions, "sources": sources,
                       "at": time.time()}, handle, sort_keys=True)
    except (OSError, GSError):
        pass

    payload = {"schema": "guarded-step.doctor/1", "ok": not failed,
               "exit": exit_code,
               "checks": [c.as_dict() for c in checks],
               "summmary": {"ok": sum(1 for c in checks if c.status == "OK"),
                            "warn": len(warned), "fail": len(failed),
                            "skip": sum(1 for c in checks if c.status == "SKIP")}}
    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    else:
        for check in checks:
            sys.stdout.write(f"{check.id}  {check.status:<5} {check.name:<24} {check.detail}\n")
        tail = "OK" if not failed and not warned else (
            f"WARN {len(warned)}" if not failed else f"FAIL {len(failed)}")
        sys.stdout.write(f"doctor: {tail}\n")
    return exit_code
