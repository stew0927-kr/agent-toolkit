"""훅 러너 — stdin 이벤트 JSON을 가드로 넘기고 Claude Code 규격 출력을 만든다.

이 모듈이 훅 프로세스의 유일한 진입점이다. stdout에는 JSON 한 개만 쓰고,
사람이 읽는 안내는 stderr로 보낸다.
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .config import Config, find_config
from .errors import ConfigError
from .guards import (
    ALLOW,
    DENY,
    WARN,
    Decision,
    post_edit,
    pre_bash,
    pre_edit,
    stop_gate,
)
from .state import SessionState, state_file

EXIT_ALLOW = 0
EXIT_BLOCK = 2
EXIT_WARN = 10

MAX_REASON = 4000


@dataclass(frozen=True)
class HookSpec:
    """훅 하나의 계약 — 이벤트, matcher, 타임아웃(초), 성격."""

    name: str
    event: str
    matcher: str
    timeout: int
    kind: str  # "gate" | "record"
    description: str = ""

    @property
    def is_gate(self) -> bool:
        return self.kind == "gate"


HOOK_ORDER = ["session-start", "read-track", "pre-edit", "pre-bash", "post-edit", "stop-gate"]

HOOKS: dict[str, HookSpec] = {
    "session-start": HookSpec(
        "session-start",
        "SessionStart",
        "startup|resume|clear|compact|fork",
        10,
        "record",
        "세션 상태 초기화·TTL 정리, 적용 프로필 안내",
    ),
    "read-track": HookSpec(
        "read-track",
        "PostToolUse",
        "Read|View",
        10,
        "record",
        "읽은 파일·크기·mtime 기록",
    ),
    "pre-edit": HookSpec(
        "pre-edit",
        "PreToolUse",
        "Edit|Write|MultiEdit|NotebookEdit",
        15,
        "gate",
        "읽기 선행·경로 범위·인코딩·시크릿 검사",
    ),
    "pre-bash": HookSpec(
        "pre-bash",
        "PreToolUse",
        "Bash|PowerShell",
        15,
        "gate",
        "위험 명령 차단 / 읽기 전용 allowlist",
    ),
    "post-edit": HookSpec(
        "post-edit",
        "PostToolUse",
        "Edit|Write|MultiEdit",
        30,
        "gate",
        "저장된 Python/JSON/UTF-8/NUL 즉시 검증",
    ),
    "stop-gate": HookSpec(
        "stop-gate",
        "Stop",
        "",
        300,
        "gate",
        "DONE:/EVIDENCE: 및 체크 커맨드 통과 시에만 종료",
    ),
}


@dataclass
class HookResult:
    hook: str
    event: str
    action: str
    exit_code: int
    stdout: dict[str, Any] | None
    stderr: str
    decision: Decision
    elapsed_ms: float = 0.0
    audit: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 출력
# ---------------------------------------------------------------------------
def build_output(spec: HookSpec, decision: Decision) -> dict[str, Any] | None:
    """이벤트별 Claude Code JSON. 허용이면 None(아무것도 출력하지 않음)."""
    message = decision.message(MAX_REASON)
    if decision.action == ALLOW:
        context = decision.details.get("context")
        if context and spec.event in ("SessionStart", "PostToolUse", "PreToolUse"):
            return {
                "hookSpecificOutput": {
                    "hookEventName": spec.event,
                    "additionalContext": str(context),
                }
            }
        return None
    if decision.action == WARN:
        return {"systemMessage": f"agent-hooks[{spec.name}] {message}"[:MAX_REASON]}
    # DENY
    if spec.event == "PreToolUse":
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": message,
            },
            "systemMessage": f"agent-hooks[{spec.name}] 차단: {message}"[:MAX_REASON],
        }
    if spec.event in ("PostToolUse", "Stop", "SubagentStop"):
        return {"decision": "block", "reason": message}
    return {"systemMessage": f"agent-hooks[{spec.name}] 차단: {message}"[:MAX_REASON]}


def exit_for(decision: Decision) -> int:
    return {ALLOW: EXIT_ALLOW, WARN: EXIT_WARN, DENY: EXIT_BLOCK}.get(decision.action, EXIT_BLOCK)


def stderr_for(spec: HookSpec, decision: Decision) -> str:
    if decision.action != DENY:
        return ""
    return f"agent-hooks[{spec.name}] {decision.message(MAX_REASON)}"[:MAX_REASON]


# ---------------------------------------------------------------------------
# 감사 로그
# ---------------------------------------------------------------------------
AUDIT_MAX_BYTES = 5 * 1024 * 1024
AUDIT_KEEP = 1


def _rotate_audit(path: str, max_bytes: int = AUDIT_MAX_BYTES, keep: int = AUDIT_KEEP) -> None:
    """감사 로그 한 개가 무한히 자라지 않게 크기 기준으로 굴린다."""
    try:
        if os.path.getsize(path) < max_bytes:
            return
    except OSError:
        return
    for index in range(keep, 0, -1):
        older = f"{path}.{index}"
        newer = f"{path}.{index - 1}" if index > 1 else path
        try:
            if os.path.exists(older):
                os.replace(older, f"{path}.{index + 1}")
            os.replace(newer, older)
        except OSError:
            continue


def append_audit(config: Config, record: dict[str, Any]) -> None:
    """감사 로그는 최선 노력 — 실패해도 가드 결정을 바꾸지 않는다."""
    path = config.resolve("audit_log")
    if not path:
        return
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        _rotate_audit(path)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    except OSError:
        pass


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 가드 핸들러
# ---------------------------------------------------------------------------
def _session_summary(config: Config) -> str:
    profile = config.get("profile", "strict-dev")
    edits = "차단" if config.get("edits") == "deny" else "허용(가드 통과 시)"
    gate = "필요" if config.get("stop_gate.enabled") else "없음"
    source = {
        "env": "환경변수 AGENT_HOOKS_CONFIG",
        "project": "프로젝트 .claude/agent-hooks.json",
        "parent": "상위 디렉터리 .claude/agent-hooks.json",
        "default": "기본 프로필(설정 파일 없음)",
    }.get(config.origin, config.origin)
    text = (
        f"agent-hooks {__version__} 활성 — 프로필 {profile}. "
        f"편집 {edits}, 위험한 Bash 차단, 완료 시 DONE:/EVIDENCE: {gate}. "
        f"설정 출처: {source}"
    )
    if config.path and config.origin != "default":
        text += f" ({config.path})"
    if config.weaknesses:
        text += ". 설정 주의 — 기본보다 약한 보안 설정: " + ", ".join(config.weaknesses)
    return text


def handle_session_start(payload: dict[str, Any], config: Config, state: SessionState) -> Decision:
    pruned = 0
    try:
        state.mutate(lambda data: data.update({"cwd": payload.get("cwd") or config.project_root}))
        pruned = state.prune()
    except Exception:  # noqa: BLE001 - 세션 시작은 막지 않는다
        return Decision.warn("세션 상태를 초기화하지 못했습니다(읽기 기록이 없을 수 있음).", rule="session-state")
    decision = Decision.allow(rule="session-start", details={"context": _session_summary(config)})
    decision.details["pruned"] = pruned
    return decision


def handle_read_track(payload: dict[str, Any], config: Config, state: SessionState) -> Decision:
    from .guards import edit_path, norm_key

    raw = edit_path(payload)
    if not raw:
        return Decision.allow(rule="read-no-path")
    target = None
    try:
        from .guards import fs_path

        target = fs_path(raw, payload.get("cwd") or config.project_root)
    except Exception:  # noqa: BLE001
        target = None
    size = mtime = None
    if target:
        try:
            st = os.stat(target)
            size, mtime = st.st_size, st.st_mtime_ns
        except OSError:
            size = mtime = None
    key, _ = norm_key(raw, payload, config)
    try:
        state.record_read(key, size=size, mtime_ns=mtime, tool=str(payload.get("tool_name") or "Read"))
    except Exception as exc:  # noqa: BLE001
        return Decision.warn(f"읽기 기록을 저장하지 못했습니다: {exc}", rule="read-state")
    return Decision.allow(rule="read-recorded", details={"path": key, "size": size})


HANDLERS: dict[str, Callable[[dict[str, Any], Config, SessionState], Decision]] = {
    "session-start": handle_session_start,
    "read-track": handle_read_track,
    "pre-edit": lambda payload, config, state: pre_edit(payload, config, state),
    "pre-bash": lambda payload, config, state: pre_bash(payload, config),
    "post-edit": lambda payload, config, state: post_edit(payload, config),
    "stop-gate": lambda payload, config, state: stop_gate(payload, config),
}


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------
def load_config(cwd: str | None = None, env: dict[str, str] | None = None) -> tuple[Config, str]:
    """설정을 찾아 읽는다. 못 찾으면 기본 프로필로 동작한다(경고 문구 포함)."""
    start = cwd or (env or os.environ).get("CLAUDE_PROJECT_DIR") or os.getcwd()
    path = find_config(start, env=env)
    if path and os.path.exists(path):
        lookup_env = env if env is not None else os.environ
        if lookup_env.get("AGENT_HOOKS_CONFIG"):
            origin = "env"
        elif Path(path).parent.parent.resolve() == Path(start).resolve():
            origin = "project"
        else:
            origin = "parent"
        config = Config.from_file(path, project_root=os.getenv("CLAUDE_PROJECT_DIR") or None, origin=origin)
        warning = ""
        if origin == "env":
            warning = f"agent-hooks 설정을 환경변수 AGENT_HOOKS_CONFIG에서 읽었습니다: {path}"
        elif origin == "parent":
            warning = f"agent-hooks 설정을 상위 디렉터리에서 읽었습니다: {path}"
        if config.weaknesses:
            note = "agent-hooks 설정 주의 — 기본보다 약한 보안 설정: " + ", ".join(config.weaknesses)
            warning = (warning + " · " + note) if warning else note
        return config, warning
    profile = (env or os.environ).get("AGENT_HOOKS_PROFILE", "strict-dev")
    config = Config.default(profile, project_root=os.getenv("CLAUDE_PROJECT_DIR") or start)
    return config, f"agent-hooks 설정을 찾지 못해 기본 프로필({profile})로 동작합니다."


def _input_failure(spec: HookSpec, config: Config, reason: str) -> Decision:
    if spec.is_gate and config.get("fail_closed", True):
        return Decision.deny(reason, rule="bad-input")
    return Decision.warn(reason, rule="bad-input")


def _mismatch_notice(spec: HookSpec, payload: dict[str, Any]) -> str:
    actual = payload.get("hook_event_name")
    if actual and actual != spec.event:
        return f"설정 오류: 훅 {spec.name}은 {spec.event}용인데 입력은 {actual}입니다."
    return ""


def run_hook(
    name: str,
    payload: dict[str, Any] | None = None,
    config: Config | None = None,
    state: SessionState | None = None,
    stdin_text: str | None = None,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    audit: bool = True,
) -> HookResult:
    """훅 하나를 실행한다. 예외를 던지지 않고 항상 HookResult를 돌려준다."""
    started = time.monotonic()
    spec = HOOKS.get(name)
    if spec is None:
        raise ConfigError(f"알 수 없는 훅: {name!r} (가능: {', '.join(HOOK_ORDER)})")

    def _fallback_config() -> Config:
        return config or Config.default("strict-dev", project_root=cwd or os.getcwd())

    if payload is None:
        text = stdin_text if stdin_text is not None else sys.stdin.read()
        reason = ""
        try:
            parsed = json.loads(text) if text.strip() else None
        except json.JSONDecodeError as exc:
            parsed = None
            reason = f"훅 입력이 JSON이 아닙니다: {exc.msg} (stdin {len(text)}자)"
        if parsed is None:
            if not text.strip():
                reason = "훅 입력(stdin)이 비었습니다."
            elif not reason:
                reason = "훅 입력 JSON이 null입니다."
            fallback = _fallback_config()
            decision = _input_failure(spec, fallback, reason)
            return _finish(spec, decision, {}, fallback, None, started, audit, "")
        if not isinstance(parsed, dict):
            fallback = _fallback_config()
            decision = _input_failure(spec, fallback, "훅 입력 JSON 최상위가 객체가 아닙니다.")
            return _finish(spec, decision, {}, fallback, None, started, audit, "")
        payload = parsed

    # 설정은 payload의 cwd에서 찾는다 — Claude Code는 프로젝트 루트를 cwd로 준다.
    config_warning = ""
    if config is None:
        try:
            config, config_warning = load_config(cwd=payload.get("cwd") or cwd, env=env)
        except ConfigError as exc:
            config = Config.default("strict-dev", project_root=payload.get("cwd") or cwd or os.getcwd())
            config_warning = f"설정 오류로 기본 프로필을 사용합니다: {exc}"

    session_id = payload.get("session_id") or "default"
    cwd_value = payload.get("cwd") or cwd or config.project_root

    if state is None:
        try:
            state_dir = config.resolve("state_dir") or os.path.join(config.project_root, ".claude/agent-hooks/state")
            state = SessionState(
                state_file(state_dir, session_id),
                session_id=session_id,
                ttl=float(config.get("state_ttl_seconds", 43200)),
                cwd=cwd_value,
            )
        except Exception as exc:  # noqa: BLE001
            state = SessionState(None, session_id=session_id)

    notice = _mismatch_notice(spec, payload)
    try:
        decision = HANDLERS[name](payload, config, state)
    except Exception as exc:  # noqa: BLE001 - fail-closed
        message = f"agent-hooks 내부 오류: {type(exc).__name__}: {exc}"
        if spec.is_gate and config.get("fail_closed", True):
            decision = Decision.deny(message + " — 안전하게 차단했습니다.", rule="internal-error")
        else:
            decision = Decision.warn(message, rule="internal-error")

    if notice:
        if decision.action == ALLOW:
            decision = Decision.warn(notice, rule="event-mismatch")
        else:
            decision.reasons.append(notice)

    if spec.is_gate and state is not None:
        try:
            state.bump(decision.action)
        except Exception:  # noqa: BLE001
            pass

    return _finish(spec, decision, payload, config, state, started, audit, config_warning, cwd=cwd_value)


def _finish(
    spec: HookSpec,
    decision: Decision,
    payload: dict[str, Any],
    config: Config,
    state: SessionState | None,
    started: float,
    audit: bool,
    config_warning: str,
    cwd: str | None = None,
) -> HookResult:
    stdout = build_output(spec, decision)
    exit_code = exit_for(decision)
    stderr = stderr_for(spec, decision)
    if config_warning:
        stderr = (stderr + "\n" if stderr else "") + config_warning
        if stdout is None:
            stdout = {"systemMessage": config_warning}
    elapsed_ms = round((time.monotonic() - started) * 1000, 1)

    result = HookResult(
        hook=spec.name,
        event=spec.event,
        action=decision.action,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        decision=decision,
        elapsed_ms=elapsed_ms,
    )
    # `tool_input`는 도구마다 다르고 문자열로 오는 경우도 있다. 여기서
    # AttributeError가 나면 가드 결정 대신 "치명적 오류"가 사용자에게 간다.
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}
    record = {
        "ts": _iso(),
        "hook": spec.name,
        "event": spec.event,
        "tool": payload.get("tool_name"),
        "path": tool_input.get("file_path") or tool_input.get("notebook_path"),
        "action": decision.action,
        "rule": decision.rule,
        "reasons": decision.reasons[:3],
        "session_id": payload.get("session_id"),
        "cwd": cwd or payload.get("cwd"),
        "ms": elapsed_ms,
        "version": __version__,
    }
    result.audit = record
    if audit and config is not None:
        append_audit(config, record)
    return result


# ---------------------------------------------------------------------------
# CLI 진입(훅 프로세스)
# ---------------------------------------------------------------------------
def main_run(argv: list[str]) -> int:
    """`agent-hooks run <hook-name>` — stdout은 JSON 하나만."""
    args = list(argv)
    if args and args[0] == "run":
        args = args[1:]
    config_path: str | None = None
    if "--config" in args:
        idx = args.index("--config")
        if idx + 1 >= len(args):
            sys.stderr.write("--config 뒤에 경로가 필요합니다.\n")
            return EXIT_BLOCK
        config_path = args[idx + 1]
        del args[idx : idx + 2]
    if not args:
        sys.stderr.write(f"훅 이름이 필요합니다: {', '.join(HOOK_ORDER)}\n")
        return EXIT_BLOCK
    name = args[0]
    if name not in HOOKS:
        sys.stderr.write(f"알 수 없는 훅: {name} (가능: {', '.join(HOOK_ORDER)})\n")
        return EXIT_BLOCK

    config = None
    if config_path:
        try:
            config = Config.from_file(config_path)
        except ConfigError as exc:
            sys.stderr.write(f"{exc}\n")
            config = Config.default("strict-dev", project_root=os.getcwd())

    try:
        result = run_hook(name, config=config, stdin_text=sys.stdin.read())
    except Exception as exc:  # noqa: BLE001 - 어떤 경우에도 규격 밖으로 나가지 않는다
        sys.stderr.write(f"agent-hooks 치명적 오류: {type(exc).__name__}: {exc}\n")
        print(json.dumps({"systemMessage": f"agent-hooks 치명적 오류: {exc}"}, ensure_ascii=False))
        return EXIT_BLOCK if HOOKS[name].is_gate else EXIT_WARN

    if result.stdout is not None:
        print(json.dumps(result.stdout, ensure_ascii=False))
    if result.stderr:
        sys.stderr.write(result.stderr.rstrip() + "\n")
    return result.exit_code


def format_result_human(result: HookResult) -> str:
    return (
        f"{result.hook:<14} {result.event:<12} {result.action.upper():<5} "
        f"exit={result.exit_code} {result.elapsed_ms:>6.1f}ms  {result.decision.message(160)}"
    )
