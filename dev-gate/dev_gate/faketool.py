"""가짜 도구(selftest·단위 테스트 전용). 하위 도구 4개를 흉내 낸다(§9.1).

`DG_TOOL_NAME`으로 역할을 알고, `DG_FAKE_PLAN`(JSON)의 각본대로 답하며,
호출마다 `DG_FAKE_LOG`(JSONL)에 argv를 남긴다. 실제 도구는 이 모듈을 쓰지 않는다.
"""

from __future__ import annotations

import json
import os
import sys

DEFAULT_PLAN = {
    "py_codegraph": {
        "update": 0,
        "status": {"exit": 0, "problems": []},
        "cycles_head": {"cycles": [], "truncated": False},
        "cycles_base": {"cycles": [], "truncated": False},
        "affected": {"exit": 0, "tests": ["tests.test_a"]},
    },
    "exec_critic": {
        "status": {"exit": 0, "rounds": 0, "max_rounds": 5},
        "qualify": {"exit": 0, "code": None},
        "audit": {"exit": 0, "code": None},
        "verify": {"exit": 0, "code": None},
    },
    "merge_gate": {"exit": 0, "merge_ready": True, "trustworthy": True, "findings": []},
}


def load_plan() -> dict:
    path = os.environ.get("DG_FAKE_PLAN")
    plan = dict(DEFAULT_PLAN)
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        for key, value in (data or {}).items():
            if isinstance(value, dict) and isinstance(plan.get(key), dict):
                merged = dict(plan[key])
                merged.update(value)
                plan[key] = merged
            else:
                plan[key] = value
    return plan


def log_call(role: str, argv) -> None:
    path = os.environ.get("DG_FAKE_LOG")
    if not path:
        return
    entry = {"tool": role, "argv": list(argv)}
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _subcommand(argv) -> str:
    for item in argv:
        if not item.startswith("-"):
            return item
    return ""


def _value(argv, name, default=None):
    if name in argv:
        index = argv.index(name)
        if index + 1 < len(argv):
            return argv[index + 1]
    return default


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    role = os.environ.get("DG_TOOL_NAME") or _value(argv, "--as") or ""
    if "--as" in argv:
        index = argv.index("--as")
        argv = argv[:max(0, index - 1)] + argv[index + 2:]
    plan = load_plan()
    log_call(role, argv)
    sub = _subcommand(argv)

    if role == "py-codegraph":
        section = plan.get("py_codegraph", {})
        if sub in ("init", "update"):
            code = int(section.get(sub, 0))
            sys.stdout.write(json.dumps({"ok": code == 0, "command": sub}) + "\n")
            return code
        if sub == "status":
            spec = section.get("status", {})
            payload = {
                "ok": int(spec.get("exit", 0)) == 0,
                "problems": spec.get("problems", []),
                "engine_version": section.get("engine_version", "fake-codegraph 1.0"),
                "command": "status",
            }
            sys.stdout.write(json.dumps(payload) + "\n")
            return int(spec.get("exit", 0))
        if sub == "cycles":
            key = "cycles_base" if "--db" in argv else "cycles_head"
            spec = section.get(key, {})
            payload = {
                "ok": not spec.get("cycles"),
                "cycles": spec.get("cycles", []),
                "counts": spec.get("counts", {"hard": len(spec.get("cycles", [])), "package_init": 0}),
                "self_imports": [],
                "truncated": bool(spec.get("truncated", False)),
            }
            sys.stdout.write(json.dumps(payload) + "\n")
            return 1 if payload["cycles"] else 0
        if sub == "affected":
            spec = section.get("affected", {})
            payload = {
                "ok": True,
                "targets": [],
                "tests": spec.get("tests", []),
                "sources": [],
                "possible": [],
                "truncated": bool(spec.get("truncated", False)),
                "ambiguous": False,
            }
            sys.stdout.write(json.dumps(payload) + "\n")
            return int(spec.get("exit", 0))
        sys.stderr.write("faketool: unknown py-codegraph command %r\n" % sub)
        return 2

    if role == "exec-critic":
        section = plan.get("exec_critic", {})
        if sub == "status":
            spec = section.get("status", {})
            payload = {
                "command": "status",
                "rounds": int(spec.get("rounds", 0)),
                "max_rounds": int(spec.get("max_rounds", 5)),
                "integrity": spec.get("integrity", "ok"),
                "code": spec.get("code"),
            }
            sys.stdout.write(json.dumps(payload) + "\n")
            return int(spec.get("exit", 0))
        if sub in ("qualify", "audit", "verify"):
            spec = section.get(sub, {})
            payload = {"command": sub, "code": spec.get("code"),
                       "verdict": spec.get("verdict", "OK" if int(spec.get("exit", 0)) == 0 else "ERROR")}
            sys.stdout.write(json.dumps(payload) + "\n")
            return int(spec.get("exit", 0))
        sys.stderr.write("faketool: unknown exec-critic command %r\n" % sub)
        return 2

    if role == "merge-gate":
        section = plan.get("merge_gate", {})
        payload = {
            "schema": "merge-gate/report/v1",
            "verdict": section.get("verdict", "PASS" if int(section.get("exit", 0)) == 0 else "WARN"),
            "merge_ready": bool(section.get("merge_ready", True)),
            "trustworthy": bool(section.get("trustworthy", True)),
            "findings": section.get("findings", []),
            "reasons": section.get("reasons", []),
            "tests": {"executed": True, "passed": True, "ran": 3},
        }
        target = _value(argv, "--json")
        if target and target != "-":
            with open(target, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
        else:
            sys.stdout.write(json.dumps(payload) + "\n")
        return int(section.get("exit", 0))

    if role == "agent-hooks":
        sys.stdout.write(json.dumps({"ok": True}) + "\n")
        return 0

    sys.stderr.write("faketool: DG_TOOL_NAME이 없다\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
