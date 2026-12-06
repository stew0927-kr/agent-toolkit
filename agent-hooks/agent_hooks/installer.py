"""설치기 — `.claude/settings.json` 병합, 백업, 훅 진입점 생성, doctor.

지켜야 할 두 가지:
1. **사용자 설정을 해치지 않는다.** 파싱이 안 되면 아무것도 쓰지 않고 멈춘다.
2. **우리 항목만 되돌린다.** 설치 전 원본은 `.bak`으로 최초 1회 보존한다.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .config import CONFIG_NAME, Config, build, deep_merge
from .errors import InstallError
from .runner import HOOK_ORDER, HOOKS

ENTRYPOINT_NAME = "agent_hooks_hook.py"
SETTINGS_NAME = "settings.json"
PROJECT_DIR_VAR = "${CLAUDE_PROJECT_DIR}"
MARKER = ENTRYPOINT_NAME
PYTHON_MIN = (3, 10)

PASS = "PASS"
WARN = "WARN"
FAIL = "FAIL"

TOOLKIT_ROOT = str(Path(__file__).resolve().parent.parent)


ENTRYPOINT_TEMPLATE = '''#!/usr/bin/env python3
"""agent-hooks 훅 진입점 — `agent-hooks install`이 생성했습니다.

직접 고치지 마세요. 경로가 바뀌었으면 `agent-hooks install`을 다시 실행하세요.
"""
import json
import os
import sys

# Windows 기본 로케일(cp1252 등)에서도 훅 JSON이 UTF-8로 오가게 고정한다.
# (훅은 파이프로 stdin/stdout을 쓰므로 로케일 인코딩이면 한글에서 죽는다.)
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, "reconfigure", None)
    if _reconfigure is None:
        continue
    try:
        _reconfigure(encoding="utf-8", errors="replace")
    except (ValueError, OSError):
        pass

TOOLKIT_ROOT = __TOOLKIT_ROOT__
CONFIG_PATH = __CONFIG_PATH__

if TOOLKIT_ROOT not in sys.path:
    sys.path.insert(0, TOOLKIT_ROOT)
os.environ.setdefault("AGENT_HOOKS_CONFIG", CONFIG_PATH)

try:
    from agent_hooks.runner import main_run
except Exception as exc:  # 훅이 조용히 사라지지 않게 사용자에게 알린다
    print(json.dumps({"systemMessage": "agent-hooks를 불러오지 못했습니다: %s" % exc}, ensure_ascii=False))
    sys.exit(10)

if __name__ == "__main__":
    sys.exit(main_run(sys.argv[1:]))
'''


# ---------------------------------------------------------------------------
# 경로·명령
# ---------------------------------------------------------------------------
def claude_dir(root: str | os.PathLike[str]) -> Path:
    return Path(root).expanduser().resolve() / ".claude"


def settings_path(root: str | os.PathLike[str]) -> Path:
    return claude_dir(root) / SETTINGS_NAME


def config_path(root: str | os.PathLike[str]) -> Path:
    return claude_dir(root) / CONFIG_NAME


def entrypoint_path(root: str | os.PathLike[str]) -> Path:
    return claude_dir(root) / "hooks" / ENTRYPOINT_NAME


def default_python() -> str:
    return sys.executable or shutil.which("python3") or "python3"


def hook_command(python: str, hook_name: str) -> str:
    interpreter = str(python).replace("\\", "/")
    return f'"{interpreter}" "{PROJECT_DIR_VAR}/.claude/hooks/{ENTRYPOINT_NAME}" run {hook_name}'


def build_hook_groups(python: str) -> dict[str, list[dict[str, Any]]]:
    """이벤트별 matcher group. HOOK_ORDER 순서를 유지한다."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for name in HOOK_ORDER:
        spec = HOOKS[name]
        handler = {"type": "command", "command": hook_command(python, name), "timeout": spec.timeout}
        group: dict[str, Any] = {"hooks": [handler]}
        if spec.matcher:
            group = {"matcher": spec.matcher, "hooks": [handler]}
        groups.setdefault(spec.event, []).append(group)
    return groups


def entrypoint_names_toolkit(text: str, toolkit: str) -> bool:
    """진입점 소스에 적힌 TOOLKIT_ROOT가 설정값과 같은 경로인지 본다.

    템플릿은 경로를 ``repr()``로 심으므로 Windows에서는 역슬래시가 이중으로
    적힌다(`'C:\\\\work'`). 원문 그대로 비교하면 항상 어긋나므로 표기 후보를
    함께 대조한다.
    """
    if not toolkit:
        return True
    candidates = {
        repr(toolkit),
        repr(str(Path(toolkit))),
        repr(str(Path(toolkit).resolve())),
        toolkit,
        toolkit.replace("\\", "/"),
    }
    return any(candidate in text for candidate in candidates)


def is_our_handler(handler: Any) -> bool:
    if not isinstance(handler, dict):
        return False
    command = handler.get("command")
    return isinstance(command, str) and MARKER in command.replace("\\", "/")


def is_our_group(group: Any) -> bool:
    if not isinstance(group, dict):
        return False
    hooks = group.get("hooks")
    if not isinstance(hooks, list):
        return False
    return any(is_our_handler(h) for h in hooks)


def count_our_groups(settings: dict[str, Any]) -> int:
    total = 0
    for groups in (settings.get("hooks") or {}).values():
        if isinstance(groups, list):
            total += sum(1 for g in groups if is_our_group(g))
    return total


def strip_ours(settings: dict[str, Any]) -> int:
    """우리 그룹만 제거하고 나머지는 순서까지 보존한다. 제거 수 반환."""
    removed = 0
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return 0
    for event in list(hooks.keys()):
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept = [g for g in groups if not is_our_group(g)]
        removed += len(groups) - len(kept)
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
    if not hooks:
        settings.pop("hooks", None)
    return removed


def merge_settings(existing: dict[str, Any], python: str) -> tuple[dict[str, Any], int]:
    """기존 설정에 우리 그룹을 병합한다(멱등). 반환: (새 설정, 추가한 그룹 수)."""
    if not isinstance(existing, dict):
        raise InstallError("settings.json 최상위가 객체가 아닙니다.")
    settings = copy.deepcopy(existing)
    hooks = settings.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        raise InstallError("settings.json의 hooks가 객체가 아닙니다. 직접 확인한 뒤 다시 실행하세요.")
    strip_ours(settings)
    hooks = settings.setdefault("hooks", {})
    added = 0
    for event, groups in build_hook_groups(python).items():
        current = hooks.get(event)
        if current is None:
            hooks[event] = groups
        elif isinstance(current, list):
            current.extend(groups)
        else:
            raise InstallError(f"settings.json의 hooks.{event}가 목록이 아닙니다.")
        added += len(groups)
    return settings, added


# ---------------------------------------------------------------------------
# 파일 IO
# ---------------------------------------------------------------------------
def read_json(path: str | os.PathLike[str]) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json_atomic(path: str | os.PathLike[str], data: Any, indent: int = 2) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=indent) + "\n"
    fd, tmp = tempfile.mkstemp(prefix="." + p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def backup_file(path: Path, current_text: str | None = None) -> Path | None:
    """최초 설치 전 원본을 `.bak`으로 보존한다.

    - `.bak`이 없으면 만든다.
    - `.bak`이 있고 현재 파일에 우리 항목이 **없으면**(사용자가 원복) 현재 파일로 갱신.
    - `.bak`이 있고 현재 파일에 우리 항목이 있으면 최초 원본을 지킨다.
    """
    if not path.exists():
        return None
    bak = Path(str(path) + ".bak")
    text = current_text if current_text is not None else path.read_text(encoding="utf-8")
    if bak.exists():
        try:
            current = json.loads(text)
        except json.JSONDecodeError:
            current = None
        if isinstance(current, dict) and count_our_groups(current) > 0:
            return bak
    bak.write_text(text, encoding="utf-8")
    return bak


def make_executable(path: Path) -> None:
    try:
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 설치
# ---------------------------------------------------------------------------
@dataclass
class InstallReport:
    target: str
    profile: str
    settings: str
    backup: str | None = None
    entrypoint: str = ""
    config: str = ""
    created_settings: bool = False
    config_status: str = "written"  # written | kept | updated
    events: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    dry_run: bool = False

    def summary(self) -> str:
        order = ["SessionStart", "PreToolUse", "PostToolUse", "Stop"]
        events = sorted(self.events.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else 99)
        lines = [
            f"agent-hooks {__version__}  profile={self.profile}  target={self.target}"
            + ("  [dry-run]" if self.dry_run else ""),
            "  settings 병합: " + ", ".join(f"{k} {v}" for k, v in events),
            f"  설정 파일: {self.config} ({self.config_status})",
            f"  백업: {self.backup or '(기존 settings.json 없음)'}",
            f"  훅 진입점: {self.entrypoint}",
            "  다음: `agent-hooks doctor <target>`로 점검하세요.",
            "  권장: `.claude/agent-hooks/`와 `*.bak`을 .gitignore에 추가하세요(자동 수정하지 않음).",
        ]
        lines.extend(f"  경고: {w}" for w in self.warnings)
        return "\n".join(lines)


def install(
    target: str | os.PathLike[str],
    profile: str = "strict-dev",
    python: str | None = None,
    force: bool = False,
    dry_run: bool = False,
    toolkit_root: str | None = None,
) -> InstallReport:
    root = Path(target).expanduser().resolve()
    if not root.exists():
        raise InstallError(f"대상 디렉터리가 없습니다: {root}")
    if not root.is_dir():
        raise InstallError(f"대상이 디렉터리가 아닙니다: {root}")

    spath = settings_path(root)
    cpath = config_path(root)
    epath = entrypoint_path(root)
    python = python or default_python()

    existing: dict[str, Any] = {}
    existing_text: str | None = None
    created = not spath.exists()
    if not created:
        try:
            existing_text = spath.read_text(encoding="utf-8")
        except OSError as exc:
            raise InstallError(f"{spath}를 읽을 수 없습니다: {exc}") from exc
        try:
            existing = json.loads(existing_text)
        except json.JSONDecodeError as exc:
            raise InstallError(
                f"{spath}의 JSON 문법이 깨져 있어 아무것도 수정하지 않았습니다: "
                f"{exc.lineno}행 {exc.colno}열 {exc.msg}"
            ) from exc
        if not isinstance(existing, dict):
            raise InstallError(f"{spath} 최상위가 객체가 아닙니다. 수정하지 않았습니다.")

    # 설정 파일: 기존 사용자 편집을 존중한다.
    config_status = "written"
    warnings: list[str] = []
    config_data: dict[str, Any]
    if cpath.exists() and not force:
        try:
            old_config = json.loads(cpath.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise InstallError(f"{cpath}의 JSON이 깨졌습니다. --force로 다시 만들 수 있습니다: {exc}") from exc
        old_profile = old_config.get("profile", "strict-dev") if isinstance(old_config, dict) else "strict-dev"
        if old_profile != profile:
            raise InstallError(
                f"이미 {old_profile} 프로필로 설치되어 있습니다. 프로필을 바꾸려면 --force를 붙이세요."
            )
        config_data = deep_merge(build(profile, project_root=str(root)), old_config)
        config_status = "kept"
    else:
        config_data = build(profile, project_root=str(root))
    config_data["toolkit_root"] = str(Path(toolkit_root or TOOLKIT_ROOT).resolve())
    config_data["project_root"] = str(root)
    config_data["installed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    config_data["version"] = __version__

    try:
        merged, added = merge_settings(existing, python)
    except InstallError:
        raise
    events: dict[str, int] = {}
    for kind in HOOK_ORDER:
        event = HOOKS[kind].event
        events[event] = events.get(event, 0) + 1

    report = InstallReport(
        target=str(root),
        profile=str(config_data.get("profile", profile)),
        settings=str(spath),
        backup=str(spath) + ".bak" if spath.exists() else None,
        entrypoint=str(epath),
        config=str(cpath),
        created_settings=created,
        config_status=config_status,
        events=events,
        warnings=warnings,
        dry_run=dry_run,
    )
    if dry_run:
        return report

    try:
        claude_dir(root).mkdir(parents=True, exist_ok=True)
        epath.parent.mkdir(parents=True, exist_ok=True)

        entry = ENTRYPOINT_TEMPLATE.replace(
            "__TOOLKIT_ROOT__", repr(str(Path(config_data["toolkit_root"])))
        ).replace("__CONFIG_PATH__", repr(str(cpath)))
        epath.write_text(entry, encoding="utf-8", newline="\n")
        make_executable(epath)

        if cpath.exists() and config_status != "kept":
            backup_file(cpath)
        write_json_atomic(cpath, config_data)

        backup = backup_file(spath, existing_text) if not created else None
        report.backup = str(backup) if backup else None
        write_json_atomic(spath, merged)
    except OSError as exc:
        raise InstallError(f"설치 중 파일을 쓸 수 없습니다: {exc}") from exc
    report.events = {event: sum(1 for g in groups if is_our_group(g)) for event, groups in merged["hooks"].items()}
    return report


# ---------------------------------------------------------------------------
# 제거
# ---------------------------------------------------------------------------
@dataclass
class UninstallReport:
    target: str
    removed_groups: int = 0
    settings: str = ""
    settings_missing: bool = False
    restored: bool = False
    purged: list[str] = field(default_factory=list)

    def summary(self) -> str:
        lines = [f"agent-hooks uninstall  target={self.target}"]
        if self.settings_missing:
            lines.append("  settings.json이 없습니다 (이미 제거됨).")
        else:
            lines.append(f"  훅 그룹 {self.removed_groups}개 제거{', 백업 복원' if self.restored else ''}: {self.settings}")
        if self.purged:
            lines.append("  삭제: " + ", ".join(self.purged))
        return "\n".join(lines)


def uninstall(
    target: str | os.PathLike[str],
    restore_backup: bool = False,
    purge: bool = False,
) -> UninstallReport:
    root = Path(target).expanduser().resolve()
    if not root.exists():
        raise InstallError(f"대상 디렉터리가 없습니다: {root}")
    spath = settings_path(root)
    report = UninstallReport(target=str(root), settings=str(spath))

    if spath.exists():
        try:
            settings = json.loads(spath.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise InstallError(f"{spath}의 JSON이 깨져 있어 건드리지 않았습니다: {exc}") from exc
        if not isinstance(settings, dict):
            raise InstallError(f"{spath} 최상위가 객체가 아닙니다.")
        if restore_backup:
            bak = Path(str(spath) + ".bak")
            if bak.exists():
                try:
                    restored = json.loads(bak.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    restored = None
                if isinstance(restored, dict):
                    settings = restored
                    report.restored = True
        report.removed_groups = strip_ours(settings)
        try:
            write_json_atomic(spath, settings)
        except OSError as exc:
            raise InstallError(f"{spath}에 쓸 수 없습니다: {exc}") from exc
    else:
        report.settings_missing = True

    epath = entrypoint_path(root)
    removed: list[str] = []
    if epath.exists():
        epath.unlink()
        removed.append(str(epath))
    if purge:
        for path in (config_path(root), Path(str(config_path(root)) + ".bak"), Path(str(spath) + ".bak")):
            if path.exists():
                path.unlink()
                removed.append(str(path))
        for sub in ("agent-hooks/state", "agent-hooks"):
            directory = claude_dir(root) / sub
            if directory.is_dir():
                shutil.rmtree(directory, ignore_errors=True)
                removed.append(str(directory))
                break
        hooks_dir = claude_dir(root) / "hooks"
        if hooks_dir.is_dir() and not any(hooks_dir.iterdir()):
            hooks_dir.rmdir()
            removed.append(str(hooks_dir))
    report.purged = removed
    return report


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------
@dataclass
class Check:
    name: str
    status: str
    detail: str = ""


def matcher_matches(matcher: str, tool: str | None) -> bool:
    if not matcher or matcher.strip() in ("", "*") or tool is None:
        return True
    if re.fullmatch(r"[A-Za-z0-9_\-, |]+", matcher):
        options = [m.strip() for m in re.split(r"[|,]", matcher) if m.strip()]
        return tool in options
    try:
        return re.search(matcher, tool) is not None
    except re.error:
        return False


def find_hook_command(
    settings: dict[str, Any],
    event: str,
    tool: str | None = None,
    ours_only: bool = True,
) -> str | None:
    groups = (settings.get("hooks") or {}).get(event) or []
    if not isinstance(groups, list):
        return None
    for group in groups:
        if not isinstance(group, dict):
            continue
        if not matcher_matches(str(group.get("matcher") or ""), tool):
            continue
        for handler in group.get("hooks") or []:
            if not isinstance(handler, dict):
                continue
            if ours_only and not is_our_handler(handler):
                continue
            command = handler.get("command")
            if isinstance(command, str) and command.strip():
                return command
    return None


def render_command(command: str, project_dir: str) -> str:
    return command.replace(PROJECT_DIR_VAR, str(project_dir))


def run_hook_command(
    command: str,
    project_dir: str,
    payload: dict[str, Any],
    timeout: int = 60,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["CLAUDE_PROJECT_DIR"] = str(project_dir)
    if extra_env:
        env.update(extra_env)
    try:
        proc = subprocess.run(
            render_command(command, str(project_dir)),
            shell=True,
            cwd=str(project_dir),
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            encoding="utf-8",
            errors="replace",
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"훅이 {timeout}초 안에 끝나지 않았습니다."
    except OSError as exc:
        return 127, "", f"훅을 실행할 수 없습니다: {exc}"


def _parse_interpreter(command: str) -> str | None:
    match = re.match(r'^\s*"([^"]+)"', command)
    if match:
        return match.group(1)
    match = re.match(r"^\s*(\S+)", command)
    return match.group(1) if match else None


def _interpreter_check(command: str | None) -> Check:
    if not command:
        return Check("interpreter", FAIL, "settings.json에서 훅 명령을 찾지 못했습니다.")
    candidate = _parse_interpreter(command) or ""
    if not candidate:
        return Check("interpreter", FAIL, "훅 명령에서 인터프리터를 읽지 못했습니다.")
    if os.path.isabs(candidate) and not os.path.exists(candidate):
        return Check("interpreter", FAIL, f"훅 인터프리터가 없습니다: {candidate}")
    return Check("interpreter", PASS, candidate)


def _run_probe(
    command: str,
    root: Path,
    payload: dict[str, Any],
    timeout: int = 45,
) -> tuple[int, str, str]:
    return run_hook_command(command, str(root), payload)


def doctor(target: str | os.PathLike[str]) -> list[Check]:
    root = Path(target).expanduser().resolve()
    checks: list[Check] = []
    spath = settings_path(root)
    cpath = config_path(root)
    epath = entrypoint_path(root)

    checks.append(Check("python", PASS if sys.version_info[:2] >= PYTHON_MIN else FAIL, sys.version.split()[0]))

    settings: dict[str, Any] = {}
    settings_ok = False
    if not spath.exists():
        checks.append(Check("settings", FAIL, f"{spath}가 없습니다. `agent-hooks install`을 먼저 실행하세요."))
    else:
        try:
            parsed = json.loads(spath.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            checks.append(Check("settings", FAIL, f"settings.json을 읽을 수 없습니다: {exc}"))
            parsed = None
        else:
            if isinstance(parsed, dict):
                settings = parsed
                settings_ok = True
                checks.append(Check("settings", PASS, str(spath)))
            else:
                checks.append(Check("settings", FAIL, "settings.json 최상위가 객체가 아닙니다."))

    config: Config | None = None
    if not cpath.exists():
        checks.append(Check("config", FAIL, f"{cpath}가 없습니다."))
    else:
        try:
            config = Config.from_file(cpath)
        except Exception as exc:  # noqa: BLE001
            checks.append(Check("config", FAIL, str(exc)))
        else:
            checks.append(Check("config", PASS, f"profile={config.get('profile')}"))
            for warning in config.warnings:
                checks.append(Check("config-keys", WARN, warning))

    # 등록 상태
    if settings_ok:
        missing = []
        for event in sorted({HOOKS[name].event for name in HOOK_ORDER}):
            if find_hook_command(settings, event) is None:
                missing.append(event)
        if missing:
            checks.append(Check("hooks", FAIL, "등록되지 않은 이벤트: " + ", ".join(missing)))
        else:
            checks.append(
                Check("hooks", PASS, f"{count_our_groups(settings)}개 그룹 · " + ", ".join(sorted({HOOKS[n].event for n in HOOK_ORDER})))
            )
        command = find_hook_command(settings, "PreToolUse", "Bash")
        checks.append(_interpreter_check(command))
        if command and PROJECT_DIR_VAR not in command:
            checks.append(Check("command", WARN, "훅 명령에 ${CLAUDE_PROJECT_DIR}가 없어 프로젝트 이동 시 깨질 수 있습니다."))
        elif command:
            checks.append(Check("command", PASS, "CLAUDE_PROJECT_DIR 기준 상대 경로"))
    else:
        command = None

    # 진입점
    if not epath.exists():
        checks.append(Check("entrypoint", FAIL, f"{epath}가 없습니다."))
    else:
        text = epath.read_text(encoding="utf-8", errors="replace")
        if MARKER not in str(epath):
            checks.append(Check("entrypoint", FAIL, "진입점 파일명이 예상과 다릅니다."))
        elif config is not None and not entrypoint_names_toolkit(text, str(config.get("toolkit_root") or "")):
            checks.append(Check("entrypoint", WARN, "진입점의 TOOLKIT_ROOT가 설정과 다릅니다. install을 다시 실행하세요."))
        else:
            executable = os.name == "nt" or bool(epath.stat().st_mode & stat.S_IXUSR)
            checks.append(
                Check("entrypoint", PASS if executable else WARN, str(epath) + ("" if executable else " (실행 권한 없음)"))
            )
        toolkit = str(config.get("toolkit_root") if config else TOOLKIT_ROOT)
        try:
            proc = subprocess.run(
                [sys.executable, "-c", "import sys; sys.path.insert(0, %r); import agent_hooks; print(agent_hooks.__version__)" % toolkit],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            checks.append(Check("toolkit", FAIL, f"툴킷 임포트 실패: {exc}"))
        else:
            if proc.returncode == 0:
                checks.append(Check("toolkit", PASS, "agent_hooks " + proc.stdout.strip()))
            else:
                checks.append(Check("toolkit", FAIL, "툴킷 임포트 실패: " + (proc.stderr or "").strip()[:300]))

    # 상태 디렉터리
    if config is not None:
        state_dir = Path(config.resolve("state_dir") or os.path.join(str(root), ".claude/agent-hooks/state"))
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            probe = state_dir / ".doctor-probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            checks.append(Check("state-dir", FAIL, f"{state_dir}에 쓸 수 없습니다: {exc}"))
        else:
            checks.append(Check("state-dir", PASS, str(state_dir)))
        audit = Path(config.resolve("audit_log") or os.path.join(str(root), ".claude/agent-hooks/audit.jsonl"))
        try:
            audit.parent.mkdir(parents=True, exist_ok=True)
            with open(audit, "a", encoding="utf-8"):
                pass
        except OSError as exc:
            checks.append(Check("audit-log", WARN, f"감사 로그를 쓸 수 없습니다: {exc}"))
        else:
            checks.append(Check("audit-log", PASS, str(audit)))

    # 실제 계약 프로브
    if command:
        safe = "ls" if (config and config.get("bash.mode") == "allowlist") else "echo ok"
        code, out, err = _run_probe(
            command,
            root,
            {"session_id": "doctor", "cwd": str(root), "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": safe}},
        )
        if code == 0:
            checks.append(Check("probe-safe", PASS, f"안전 명령 허용 (exit 0, {len(out)}B)"))
        else:
            checks.append(Check("probe-safe", FAIL, f"안전 명령이 차단되었습니다 (exit {code}): {(err or out).strip()[:200]}"))

        dangerous = "git commit -m x" if (config and config.get("bash.mode") == "allowlist") else "rm -rf /"
        code, out, err = _run_probe(
            command,
            root,
            {"session_id": "doctor", "cwd": str(root), "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": dangerous}},
        )
        decision = None
        try:
            parsed = json.loads(out.strip()) if out.strip().startswith("{") else None
            decision = ((parsed or {}).get("hookSpecificOutput") or {}).get("permissionDecision")
        except json.JSONDecodeError:
            decision = None
        if code == 2 and decision == "deny":
            checks.append(Check("probe-block", PASS, f"위험 명령 차단 + deny JSON (exit 2)"))
        else:
            checks.append(
                Check("probe-block", FAIL, f"위험 명령 차단 실패 (exit {code}, decision={decision}): {(err or out).strip()[:200]}")
            )
    else:
        checks.append(Check("probe-safe", FAIL, "훅 명령이 없어 계약 프로브를 실행하지 못했습니다."))
        checks.append(Check("probe-block", FAIL, "훅 명령이 없어 계약 프로브를 실행하지 못했습니다."))

    return checks


def doctor_exit(checks: list[Check]) -> int:
    if any(c.status == FAIL for c in checks):
        return 2
    if any(c.status == WARN for c in checks):
        return 10
    return 0


def format_checks(checks: list[Check]) -> str:
    width = max((len(c.name) for c in checks), default=4)
    lines = []
    for check in checks:
        lines.append(f"  {check.status:<4} {check.name:<{width}}  {check.detail}")
    return "\n".join(lines)
