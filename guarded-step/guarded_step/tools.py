"""Tool discovery and argv assembly (PLAN §4.2, §6.6).

Resolution order: environment variable → CLI/config option → monorepo sibling
folder → PATH. A path the operator named explicitly is never silently replaced
by another tool: if it does not exist the run stops with ``GS-U020``.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from . import procs
from .config import StepCfg, SseCfg
from .contract import Ids
from .errors import ToolError, UsageError

PKG = {
    "run-journal": "run_journal",
    "budgetctl": "budgetctl",
    "circuit-guard": "circuit_guard",
    "stream-guard": "stream_guard",
}
ENV_VAR = {
    "run-journal": "GS_TOOL_RUN_JOURNAL",
    "budgetctl": "GS_TOOL_BUDGETCTL",
    "circuit-guard": "GS_TOOL_CIRCUIT_GUARD",
    "stream-guard": "GS_TOOL_STREAM_GUARD",
}
MIN_VERSION = {
    "run-journal": "1.0.0",
    "budgetctl": "0.1.0",
    "circuit-guard": "1.0.0",
    "stream-guard": "0.1.0",
}
VERSION_ARGS = {
    "run-journal": ["--version"],
    "budgetctl": ["--json", "version"],
    "circuit-guard": ["--version"],
    "stream-guard": ["--version"],
}


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    argv_prefix: list
    source: str
    root: str | None = None

    def env(self, *, pythonpath: str | None = None) -> dict:
        pp = self.root
        if pp and pythonpath:
            pp = pp + os.pathsep + pythonpath
        elif pp is None:
            pp = pythonpath
        return procs.tool_env(pythonpath=pp)


def _spec_from_path(name: str, path: str, source: str) -> ToolSpec:
    pkg = PKG[name]
    p = Path(path).expanduser()
    if p.is_dir():
        if (p / pkg / "__init__.py").exists():
            return ToolSpec(name=name, argv_prefix=[sys.executable, "-m", pkg],
                            source=source, root=str(p))
        if (p / "__init__.py").exists() and p.name == pkg:
            return ToolSpec(name=name, argv_prefix=[sys.executable, "-m", pkg],
                            source=source, root=str(p.parent))
        raise UsageError(f"{name} 폴더에 {pkg}/__init__.py 가 없다: {p}", code="GS-U020")
    if p.is_file():
        if p.suffix == ".py":
            return ToolSpec(name=name, argv_prefix=[sys.executable, str(p)],
                            source=source, root=None)
        return ToolSpec(name=name, argv_prefix=[str(p)], source=source, root=None)
    raise UsageError(f"{name} 경로가 없다: {p}", code="GS-U020")


def resolve(name: str, *, options: dict | None = None, cfg_tools: dict | None = None,
            enabled: bool = True) -> ToolSpec | None:
    if not enabled:
        return None
    options = options or {}
    cfg_tools = cfg_tools or {}
    env_value = os.environ.get(ENV_VAR[name])
    if env_value:
        return _spec_from_path(name, env_value, "env")
    if options.get(name):
        return _spec_from_path(name, options[name], "option")
    if cfg_tools.get(name):
        return _spec_from_path(name, cfg_tools[name], "option")
    if os.environ.get("GS_NO_SIBLING") != "1":
        sibling = repo_root() / name
        if (sibling / PKG[name] / "__init__.py").exists():
            return ToolSpec(name=name, argv_prefix=[sys.executable, "-m", PKG[name]],
                            source="sibling", root=str(sibling))
    found = shutil.which(name)
    if found:
        return ToolSpec(name=name, argv_prefix=[found], source="path")
    return None


def resolve_all(cfg, options: dict, *, require_budget: bool, require_stream: bool):
    specs = {}
    for name in ("run-journal", "circuit-guard"):
        spec = resolve(name, options=options, cfg_tools=cfg.tools)
        if spec is None:
            raise ToolError(
                f"필수 도구를 찾을 수 없다: {name} "
                f"(${ENV_VAR[name]}, --tool {name}=PATH, 형제 폴더, PATH 순으로 찾음)",
                code="GS-T001")
        specs[name] = spec
    if require_budget:
        spec = resolve("budgetctl", options=options, cfg_tools=cfg.tools)
        if spec is None:
            raise ToolError(f"필수 도구를 찾을 수 없다: budgetctl (설정에 budget 단계가 있다)",
                            code="GS-T001")
        specs["budgetctl"] = spec
    if require_stream:
        spec = resolve("stream-guard", options=options, cfg_tools=cfg.tools)
        if spec is None:
            raise ToolError("필수 도구를 찾을 수 없다: stream-guard (설정에 kind=\"sse\" 단계가 있다)",
                            code="GS-T001")
        specs["stream-guard"] = spec
    return specs


def parse_version(text: str) -> str | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return match.group(0) if match else None


def version_tuple(text: str) -> tuple:
    parts = [int(p) for p in text.split(".")]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


class Tools:
    """Thin wrapper: every call is a subprocess with explicit ledger paths."""

    def __init__(self, specs: dict, *, home: Path, timeout: float,
                 circuit_config: str | None = None,
                 journal_db: Path | None = None, budget_db: Path | None = None,
                 circuit_db: Path | None = None, anchor: Path | None = None) -> None:
        self.specs = specs
        self.home = Path(home)
        self.timeout = float(timeout)
        self.circuit_config = circuit_config
        self.journal_db = Path(journal_db or self.home / "journal.db")
        self.budget_db = Path(budget_db or self.home / "budget.db")
        self.circuit_db = Path(circuit_db or self.home / "circuit.db")
        self.anchor = Path(anchor or self.home / "journal.anchor")
        self._versions: dict = {}

    # -- plumbing ---------------------------------------------------------
    def has(self, name: str) -> bool:
        return name in self.specs

    def _call(self, name: str, args: list, *, timeout: float | None = None,
              expect_json: bool = True, pythonpath_extra: str | None = None) -> procs.ProcResult:
        spec = self.specs.get(name)
        if spec is None:
            raise ToolError(f"도구가 준비되지 않았다: {name}", code="GS-T001")
        env = spec.env(pythonpath=pythonpath_extra)
        if name == "circuit-guard":
            env["CIRCUIT_GUARD_DB"] = str(self.circuit_db)
        return procs.run_tool([*spec.argv_prefix, *args], env=env,
                              timeout=self.timeout if timeout is None else timeout,
                              expect_json=expect_json)

    def journal(self, args: list, *, timeout: float | None = None,
                expect_json: bool = True) -> procs.ProcResult:
        return self._call("run-journal",
                          ["--db", str(self.journal_db), "--anchor", str(self.anchor), *args],
                          timeout=timeout, expect_json=expect_json)

    def budget(self, args: list, *, timeout: float | None = None,
               expect_json: bool = True) -> procs.ProcResult:
        return self._call("budgetctl", ["--db", str(self.budget_db), *args],
                          timeout=timeout, expect_json=expect_json)

    def circuit(self, args: list, *, timeout: float | None = None,
                expect_json: bool = True, pythonpath_extra: str | None = None) -> procs.ProcResult:
        prefix = ["--db", str(self.circuit_db)]
        if self.circuit_config:
            prefix += ["--config", str(self.circuit_config)]
        return self._call("circuit-guard", [*prefix, *args], timeout=timeout,
                          expect_json=expect_json, pythonpath_extra=pythonpath_extra)

    # -- versions ---------------------------------------------------------
    def version(self, name: str, *, timeout: float | None = None) -> str | None:
        if name in self._versions:
            return self._versions[name]
        spec = self.specs.get(name)
        if spec is None:
            return None
        env = spec.env()
        result = procs.run_tool([*spec.argv_prefix, *VERSION_ARGS[name]], env=env,
                                timeout=timeout if timeout is not None else 10.0,
                                expect_json=(name == "budgetctl"))
        text = result.stdout
        if name == "budgetctl" and result.json:
            text = str(result.json.get("version") or "")
        version = parse_version(text)
        self._versions[name] = version
        return version

    # -- stream-guard -----------------------------------------------------
    def stream_argv(self, sse: SseCfg, ids: Ids, step: StepCfg, *, resume: bool,
                    base_dir: Path, state_dir: Path | None = None) -> tuple[list, list]:
        """Assemble ``stream-guard fetch`` for an SSE step, plus warnings."""
        warnings: list = []
        state = Path(state_dir) if state_dir is not None else Path(base_dir) / "stream"
        args = ["--json", "--state-dir", str(state), "fetch",
                "--run-id", ids.stream_run_id,
                "--deadline", str(step.max_elapsed),
                "--timeout", str(min(step.timeout, step.max_elapsed)),
                "-X", sse.method]
        for header, env_name in sse.headers_env.items():
            value = os.environ.get(env_name)
            if value is None:
                warnings.append("GS-W041")
                continue
            args += ["-H", f"{header}: {value}"]
        if sse.data_file:
            data_path = Path(sse.data_file)
            if not data_path.is_absolute():
                data_path = base_dir / data_path
            args += ["--data-file", str(data_path)]
        if sse.text_path:
            args += ["--text-path", sse.text_path]
        if sse.require_done:
            args.append("--require-done")
        if resume:
            args.append("--resume")
        args.append(sse.url)
        return args, warnings

    def stream_prefix(self) -> list:
        spec = self.specs.get("stream-guard")
        if spec is None:
            raise ToolError("stream-guard 가 준비되지 않았다", code="GS-T001")
        return list(spec.argv_prefix)
