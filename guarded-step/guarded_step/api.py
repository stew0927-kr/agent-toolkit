"""Library entry point: same verdict as the CLI, as a value (PLAN §7.4)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from .config import load_config, resolve_home
from .errors import GSError, verdict_of
from .runner import run_step
from .tools import Tools, resolve_all


@dataclass(frozen=True)
class StepResult:
    exit_code: int
    verdict: str
    payload: dict = field(default_factory=dict)


def build(cfg, options: Mapping[str, str] | None = None):
    options = dict(options or {})
    specs = resolve_all(cfg, options, require_budget=cfg.needs_budget,
                        require_stream=cfg.needs_stream)
    home = resolve_home(None, cfg.home)
    tools = Tools(specs, home=home, timeout=float(
        min((s.subprocess_timeout_s for s in cfg.steps.values()), default=30.0)),
        circuit_config=cfg.circuit_config)
    return tools, home


def run_with_config(cfg, run_id: str, step_id: str, argv: Sequence[str] = (), *,
                    key_input=None, tools: Mapping[str, str] | None = None,
                    timing: bool = False, no_precheck: bool = False) -> StepResult:
    try:
        specs = resolve_all(cfg, dict(tools or {}),
                            require_budget=cfg.needs_budget,
                            require_stream=cfg.needs_stream)
        from pathlib import Path
        tmo = float(min((s.subprocess_timeout_s for s in cfg.steps.values()),
                        default=30.0))
        bundle = Tools(specs, home=Path(cfg.home), timeout=tmo,
                       circuit_config=cfg.circuit_config)
        payload = run_step(cfg, step_id, run_id,
                           key_input=None if key_input is None else str(key_input),
                           argv=[str(a) for a in argv], tools=bundle, timing=timing,
                           no_precheck=no_precheck)
        return StepResult(exit_code=int(payload["exit"]),
                          verdict=str(payload["verdict"]), payload=payload)
    except GSError as exc:
        return StepResult(exit_code=exc.exit_code, verdict=verdict_of(exc.exit_code),
                          payload=exc.as_payload())


def run(run_id: str, step_id: str, argv: Sequence[str] = (), *,
        config: str | os.PathLike | None = None,
        key_input: str | os.PathLike | None = None,
        home: str | os.PathLike | None = None,
        tools: Mapping[str, str] | None = None,
        timing: bool = False,
        no_precheck: bool = False) -> StepResult:
    """Run one guarded step. Never raises for tool/config failures."""
    if not isinstance(run_id, str) or not isinstance(step_id, str):
        raise TypeError("run_id and step_id must be strings")
    argv = [str(a) for a in argv]
    try:
        cfg = load_config(None if config is None else str(config))
        if home is not None:
            from dataclasses import replace
            cfg = replace(cfg, home=str(resolve_home(str(home), cfg.home)))
        return run_with_config(cfg, run_id, step_id, argv, key_input=key_input,
                               tools=tools, timing=timing,
                               no_precheck=no_precheck)
    except GSError as exc:
        return StepResult(exit_code=exc.exit_code, verdict=verdict_of(exc.exit_code),
                          payload=exc.as_payload())
