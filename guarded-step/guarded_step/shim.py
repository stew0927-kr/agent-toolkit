"""``guarded_step _exec`` — the internal shim process (PLAN §6.4).

circuit-guard launches this, this launches the real child. The journal
``intent`` reservation happens **here**, inside the same process boundary that
circuit-guard actually spawned, because of the run-journal behaviour recorded in
``docs/UPSTREAM.md`` (fact 2): once an intent is open, a retryable fail voids it
and does not create a new generation, so a circuit race would leave the step
permanently FAILED. If circuit-guard refuses to spawn (3/4), no intent exists
and the adapter's ``fail --effect none --retryable`` correctly makes a new
generation.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import procs


def load_ctx(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_child(ctx: dict, payload: dict) -> None:
    target = Path(ctx["paths"]["child"])
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, target)


def _touch(path: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a", encoding="utf-8"):
        pass


def _read_result(path: str) -> dict | None:
    try:
        if os.path.getsize(path) > 64 * 1024:
            return None
        with open(path, "r", encoding="utf-8-sig") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def exec_main(ctx_path: str) -> int:
    ctx = load_ctx(ctx_path)
    _touch(ctx["paths"]["started"])

    # F09: a missing executable is detected *before* the intent reservation, so
    # the step can be retried instead of being left "may have run".
    argv = list(ctx["argv"])
    if not procs.exec_exists(argv):
        _write_child(ctx, {"phase": "exec_not_found", "argv": argv})
        return 87

    if not ctx.get("pure"):
        journal = ctx["journal"]
        args = [*journal["prefix"], "--db", journal["db"], "--anchor", journal["anchor"],
                "--json", "intent", "--run", ctx["run"], "--step", ctx["step"],
                "--token", ctx["token"], "--external-key", ctx["external_key"]]
        result = procs.run_tool(args, env=procs.tool_env(pythonpath=journal.get("pythonpath")),
                                timeout=float(journal.get("timeout", 30.0)),
                                expect_json=True)
        if result.code != 0:
            _write_child(ctx, {"phase": "intent_failed", "rj_code": result.code,
                               "rj_error": (result.json or {}).get("code")})
            return 86

    env = procs.child_env(extra=ctx.get("child_env"))
    for key, value in (ctx.get("child_env_extra") or {}).items():
        existing = env.get(key)
        env[key] = (str(value) + os.pathsep + existing) if existing else str(value)
    code, sig, truncated = procs.run_child(
        argv, env=env,
        stdout_path=Path(ctx["paths"]["log_out"]),
        stderr_path=Path(ctx["paths"]["log_err"]),
        limit=int(ctx.get("log_limit_bytes", 1 << 20)))
    result_payload = {
        "phase": "done",
        "child_exit": code,
        "signal": sig,
        "truncated": truncated,
        "result": _read_result(ctx["paths"]["result"]),
    }
    _write_child(ctx, result_payload)
    if code < 0 and sig:
        return 128 + sig
    return code


def main(argv: list | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2 or argv[0] != "--ctx":
        sys.stderr.write("error [GS-U001]: _exec --ctx PATH\n")
        return 1
    return exec_main(argv[1])
