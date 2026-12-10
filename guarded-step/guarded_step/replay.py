"""``guarded-step replay`` — re-run the translation table over a stored verdict.

No tool and no child is invoked. The point is regression: after changing
``translate.py``, replay tells you which past verdicts would change.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .errors import GSError
from .translate import NEXT, translate


def _find(ctx: str | None, run: str | None, step: str | None,
          gen: int | None, home: Path) -> Path:
    if ctx:
        return Path(ctx)
    if not (run and step and gen):
        raise GSError("replay 는 --ctx PATH 또는 --run/--step/--gen 이 필요하다",
                      code="GS-U016")
    return home / "ctx" / run / f"{step}.g{int(gen)}.verdict.json"


def _recompute(payload: dict) -> int:
    sub = payload.get("sub") or {}
    pairs = (("precheck_circuit", "cg_dry"), ("journal_step", "rj_step"),
             ("budget_gate", "bc_gate"), ("circuit_run", "cg_run"))
    started = bool((sub.get("child") or {}).get("exit") is not None)
    last = None
    for key, call in pairs:
        item = sub.get(key)
        if not item:
            continue
        if key == "journal_step" and item.get("outcome") == "start_failed":
            call = "rj_start"
        rule = translate(call, int(item.get("exit") or 0),
                         detail=item.get("code"), child_may_have_started=started)
        if rule.block != NEXT:
            last = rule.block
    finish = sub.get("journal_finish") or {}
    if finish and int(finish.get("exit") or 0) != 0:
        return 40
    if last is not None:
        return last
    return int(payload.get("exit") or 2)


def run_replay(args) -> int:
    from .config import resolve_home
    home = resolve_home(getattr(args, "home", None), None)
    path = _find(getattr(args, "ctx", None), getattr(args, "run", None),
                 getattr(args, "step", None), getattr(args, "gen", None), home)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError) as exc:
        raise GSError(f"판정 파일을 읽을 수 없다: {path} ({exc})", code="GS-X002") from None
    recorded = int(payload.get("exit") or 2)
    recomputed = _recompute(payload)
    diff = [] if recorded == recomputed else [{"exit": [recorded, recomputed]}]
    out = {"schema": "guarded-step.replay/1", "recorded": recorded,
           "recomputed": recomputed, "diff": diff, "file": str(path)}
    if args.json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, sort_keys=True) + "\n")
    else:
        sys.stdout.write(f"replay: recorded={recorded} recomputed={recomputed}"
                         f" {'OK' if not diff else 'DIFF'}\n")
    return 0 if not diff else 7
