"""하위 도구 탐색과 argv 조립(§6.1).

탐색 순위: env `DG_TOOL_<NAME>` → `--tool NAME=PATH` → `dev-gate.json`의 `tools.<name>`
→ 모노레포 형제 폴더 → PATH. 명시한 경로가 없으면 다른 위치로 대체하지 않고
사용법 오류(`DG-U030`, exit 2)로 끝난다.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .errors import DGError
from . import procs

#: 도구 폴더 이름 → import 이름.
MODULES = {
    "py-codegraph": "py_codegraph",
    "exec-critic": "exec_critic",
    "merge-gate": "merge_gate",
    "agent-hooks": "agent_hooks",
}

TOOL_NAMES = tuple(MODULES)


def env_var(name: str) -> str:
    return "DG_TOOL_" + name.upper().replace("-", "_")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    argv_prefix: tuple[str, ...]
    root: str
    pythonpath: tuple[str, ...] = ()
    origin: str = "sibling"
    available: bool = True

    def argv(self, *args: str) -> list[str]:
        return list(self.argv_prefix) + [str(a) for a in args]

    def describe(self) -> str:
        return "%s (%s)" % (self.root, self.origin)


def _from_directory(name: str, path: Path, origin: str) -> ToolSpec | None:
    # 상대 경로를 그대로 두면 자식 cwd가 바뀔 때 PYTHONPATH가 다른 곳을 가리킨다.
    path = path.resolve()
    module = MODULES[name]
    package_dir = path / module
    if (package_dir / "__init__.py").is_file():
        return ToolSpec(name=name, argv_prefix=(procs.python_executable(), "-m", module),
                        root=str(path), pythonpath=(str(path),), origin=origin)
    module_file = path / (module + ".py")
    if module_file.is_file():
        return ToolSpec(name=name, argv_prefix=(procs.python_executable(), str(module_file)),
                        root=str(path), pythonpath=(str(path),), origin=origin)
    return None


def _from_path(name: str, value: str, origin: str) -> ToolSpec:
    path = Path(value).expanduser().resolve()
    if path.is_dir():
        spec = _from_directory(name, path, origin)
        if spec is None:
            raise DGError(
                "%s 경로에 %s 패키지가 없다: %s (%s)"
                % (name, MODULES[name], value, env_var(name) if origin == "env" else origin),
                code="DG-U030",
            )
        return spec
    if path.is_file():
        if path.suffix == ".py":
            return ToolSpec(name=name, argv_prefix=(procs.python_executable(), str(path)),
                            root=str(path.parent), origin=origin)
        return ToolSpec(name=name, argv_prefix=(str(path),), root=str(path.parent), origin=origin)
    raise DGError(
        "%s 경로가 없다: %s (%s). 명시한 경로는 다른 위치로 대체하지 않는다"
        % (name, value, env_var(name) if origin == "env" else origin),
        code="DG-U030",
    )


def resolve(
    name: str,
    *,
    repo: str | Path,
    overrides: dict | None = None,
    cfg_tools: dict | None = None,
) -> ToolSpec | None:
    """도구 하나를 찾는다. 없으면 None(판정은 그 체크만 error가 된다)."""
    overrides = overrides or {}
    cfg_tools = cfg_tools or {}
    env_value = os.environ.get(env_var(name))
    if env_value:
        return _from_path(name, env_value, "env")
    if overrides.get(name):
        return _from_path(name, overrides[name], "option")
    if cfg_tools.get(name):
        return _from_path(name, cfg_tools[name], "config")

    sibling = Path(repo) / name
    if sibling.is_dir():
        spec = _from_directory(name, sibling, "sibling")
        if spec is not None:
            return spec

    found = shutil.which(name)
    if found:
        return ToolSpec(name=name, argv_prefix=(found,), root=str(Path(found).parent), origin="PATH")
    return None


def resolve_all(
    *,
    repo: str | Path,
    overrides: dict | None = None,
    cfg_tools: dict | None = None,
    names=TOOL_NAMES,
) -> dict:
    return {name: resolve(name, repo=repo, overrides=overrides, cfg_tools=cfg_tools) for name in names}


def version_of(spec: ToolSpec | None, *, timeout: float = 20.0) -> str | None:
    """도구 버전 문자열(doctor·캐시 키). py-codegraph에는 `--version`이 없다(U01)."""
    if spec is None:
        return None
    if spec.name == "py-codegraph":
        result = procs.run(spec.argv("status", "--json"), cwd=spec.root,
                           env=procs.child_env(tool=spec.name, pythonpath=list(spec.pythonpath)),
                           timeout=timeout)
        import json

        try:
            payload = json.loads(result.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None
        if isinstance(payload, dict) and payload.get("engine_version"):
            return str(payload["engine_version"])
        # 인덱스가 없으면 status가 실패한다 — 패키지 버전을 서브프로세스로 읽는다(import 금지).
        fallback = procs.run(
            [procs.python_executable(), "-c",
             "import %s as m; print(getattr(m, '__version__', '?'))" % MODULES[spec.name]],
            cwd=spec.root, env=procs.child_env(tool=spec.name, pythonpath=list(spec.pythonpath)),
            timeout=timeout)
        text = (fallback.stdout or "").strip()
        return text or None
    argv = spec.argv("--version")
    result = procs.run(argv, cwd=spec.root,
                       env=procs.child_env(tool=spec.name, pythonpath=list(spec.pythonpath)),
                       timeout=timeout)
    text = (result.stdout or "").strip().splitlines()
    if result.returncode == 0 and text:
        return text[0]
    result = procs.run(spec.argv("version"), cwd=spec.root,
                       env=procs.child_env(tool=spec.name, pythonpath=list(spec.pythonpath)),
                       timeout=timeout)
    text = (result.stdout or "").strip().splitlines()
    if result.returncode == 0 and text:
        return text[0]
    return None
