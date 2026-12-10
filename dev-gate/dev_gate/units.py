"""바뀐 파일 → 도구 폴더 단위(§4.2, §6.1).

13개 도구가 모두 `tests/` 패키지를 가져 루트 단위로는 모듈 이름이 충돌한다.
그래서 py-codegraph 인덱스와 테스트 계획을 도구 폴더 단위로 나눈다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from . import globs

GITLINK = "160000"
NO_MODE = "000000"


@dataclass(frozen=True)
class Change:
    path: str
    status: str
    old_mode: str = ""
    new_mode: str = ""

    @property
    def deleted(self) -> bool:
        return self.status.startswith("D")

    @property
    def added(self) -> bool:
        return self.status.startswith("A")

    @property
    def gitlink(self) -> bool:
        return GITLINK in (self.old_mode, self.new_mode)

    @property
    def is_python(self) -> bool:
        return self.path.endswith(".py")


@dataclass
class Unit:
    tool: str
    root: Path
    package: str
    files: list = field(default_factory=list)
    py_files: list = field(default_factory=list)
    deleted: list = field(default_factory=list)
    nonpy: list = field(default_factory=list)

    @property
    def has_python(self) -> bool:
        return bool(self.py_files)

    def to_dict(self) -> dict:
        return {
            "tool": self.tool,
            "files": list(self.files),
            "py_files": list(self.py_files),
            "deleted": list(self.deleted),
        }


#: 도구 폴더 안에서 패키지로 보지 않는 이름들.
_NOT_PACKAGES = {"tests", "test", "__pycache__", "docs", "evals", "reports", "scripts", "bin"}


def _resolve_case_insensitive(root: Path, name: str) -> Path:
    """대소문자가 다른 경로 성분을 실제 폴더로 맞춘다(E28)."""
    if root.is_dir():
        for entry in root.iterdir():
            if entry.name.lower() == name.lower():
                return entry
    return root / name


def _detect_package(folder: Path) -> str | None:
    """`<folder>/<pkg>/__init__.py` 또는 `<folder>/<pkg>.py`가 있으면 도구 단위."""
    if not folder.is_dir():
        return None
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name)
    except OSError:
        return None
    for entry in entries:
        if entry.name in _NOT_PACKAGES or entry.name.startswith("."):
            continue
        if entry.is_dir() and (entry / "__init__.py").is_file():
            return entry.name
    for entry in entries:
        if entry.name in _NOT_PACKAGES:
            continue
        if entry.is_file() and entry.suffix == ".py" and entry.name != "setup.py":
            return entry.stem
    return None


def split_units(
    repo: str | Path,
    changes: list,
    *,
    exclude=(),
    casefold: bool | None = None,
) -> tuple[list, list]:
    """(도구 단위, 루트 파일)로 나눈다. 도구 밖 경로는 루트 파일로 기록만 한다."""
    root = Path(repo)
    if casefold is None:
        casefold = os.name == "nt"
    units: dict = {}
    root_files: list = []
    packages: dict = {}

    for change in changes:
        path = globs.normalize(change.path)
        if change.gitlink:
            root_files.append("submodule:" + path)
            continue
        if exclude and globs.match_any(path, exclude, casefold=casefold):
            continue
        parts = path.split("/")
        if len(parts) < 2:
            root_files.append(path)
            continue
        top = parts[0]
        if casefold and not (root / top).exists():
            top = _resolve_case_insensitive(root, top).name
        if top not in packages:
            packages[top] = _detect_package(root / top)
        package = packages[top]
        if package is None:
            root_files.append(path)
            continue
        unit = units.get(top)
        if unit is None:
            unit = Unit(tool=top, root=root / top, package=package)
            units[top] = unit
        unit.files.append(path)
        relative = "/".join(parts[1:])
        if change.deleted:
            unit.deleted.append(relative)
        elif change.is_python:
            unit.py_files.append(relative)
        else:
            unit.nonpy.append(relative)

    return [units[name] for name in sorted(units)], root_files


def test_modules_for(unit: Unit) -> list:
    """그 도구의 테스트 모듈 후보(`nonpy_change_tests: all`)."""
    names = []
    tests_dir = unit.root / "tests"
    if not tests_dir.is_dir():
        return names
    for entry in sorted(tests_dir.iterdir()):
        if entry.is_file() and entry.name.startswith("test_") and entry.suffix == ".py":
            names.append("tests." + entry.stem)
        elif entry.is_dir() and (entry / "__init__.py").is_file():
            names.append("tests." + entry.name)
    return names
