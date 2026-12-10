"""가드 규칙 — 편집 선행 읽기, 경로 범위, 인코딩·시크릿, 위험 Bash, 완료 게이트.

이 모듈은 결정만 만든다(`Decision`). JSON 출력 형식과 exit code는 `runner`가 담당한다.
그래서 같은 가드를 CLI·시뮬레이터·테스트가 각자 방식으로 호출할 수 있다.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .config import Config
from .globs import any_match, normalize_path
from .state import SessionState

ALLOW = "allow"
WARN = "warn"
DENY = "deny"

WIN_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


# ---------------------------------------------------------------------------
# 결정
# ---------------------------------------------------------------------------
@dataclass
class Decision:
    action: str
    reasons: list[str] = field(default_factory=list)
    rule: str = ""
    severity: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def allow(cls, rule: str = "ok", details: dict[str, Any] | None = None) -> "Decision":
        return cls(ALLOW, [], rule=rule, details=details or {})

    @classmethod
    def warn(cls, reason: str, rule: str = "warn", details: dict[str, Any] | None = None) -> "Decision":
        return cls(WARN, [reason], rule=rule, severity=WARN, details=details or {})

    @classmethod
    def deny(cls, reason: str, rule: str = "deny", details: dict[str, Any] | None = None) -> "Decision":
        return cls(DENY, [reason], rule=rule, severity=DENY, details=details or {})

    @property
    def blocked(self) -> bool:
        return self.action == DENY

    def message(self, limit: int = 4000) -> str:
        text = " ".join(r for r in self.reasons if r)
        return text[:limit]


def _action_for(severity: str) -> str | None:
    return {"deny": DENY, "warn": WARN}.get(severity)


def _combine(denies: list[str], warns: list[str], rule: str) -> Decision:
    if denies:
        return Decision(DENY, denies + warns, rule=rule, severity=DENY)
    if warns:
        return Decision(WARN, warns, rule=rule, severity=WARN)
    return Decision.allow(rule="ok")


# ---------------------------------------------------------------------------
# 공통 도우미
# ---------------------------------------------------------------------------
def _tool_input(payload: dict[str, Any]) -> dict[str, Any]:
    """`tool_input`은 도구에 따라 문자열/목록으로 올 수 있다 — 항상 객체로."""
    ti = payload.get("tool_input")
    return ti if isinstance(ti, dict) else {}


def edit_path(payload: dict[str, Any]) -> str | None:
    ti = _tool_input(payload)
    for key in ("file_path", "notebook_path", "path"):
        value = ti.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def edit_content(payload: dict[str, Any]) -> str | None:
    """도구에 따라 '쓸 내용'을 고른다."""
    ti = _tool_input(payload)
    content = ti.get("content")
    if isinstance(content, str):
        return content
    new_source = ti.get("new_source")
    if isinstance(new_source, str):
        return new_source
    edits = ti.get("edits")
    if isinstance(edits, list):
        parts = [e.get("new_string", "") for e in edits if isinstance(e, dict)]
        if parts:
            return "\n".join(str(p) for p in parts)
    new_string = ti.get("new_string")
    if isinstance(new_string, str):
        return new_string
    return None


def fs_path(raw: str, cwd: str | None = None) -> str | None:
    """실제 파일 접근용 경로. POSIX에서 Windows 드라이브 경로는 None."""
    if WIN_DRIVE.match(raw) and os.name != "nt":
        return None
    p = os.path.expanduser(str(raw))
    if not os.path.isabs(p):
        p = os.path.join(cwd or os.getcwd(), p)
    return os.path.normpath(p)


def norm_key(raw: str, payload: dict[str, Any], config: Config) -> tuple[str, bool]:
    """상태 키용 정규 경로와 대소문자 무시 여부."""
    casefold = os.name == "nt"
    cwd = payload.get("cwd") or config.project_root
    return normalize_path(raw, cwd=cwd, casefold=casefold, real=True), casefold


def _decode_error_hint(data: bytes) -> str:
    try:
        data.decode("cp949")
        return " (cp949/EUC-KR로 저장된 파일로 보입니다 — `encoding='utf-8'`로 다시 저장하세요)"
    except UnicodeDecodeError:
        return ""


# ---------------------------------------------------------------------------
# 시크릿
# ---------------------------------------------------------------------------
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("openai-key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("stripe-key", re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{20,}\b")),
]

#: 따옴표는 선택입니다. YAML의 `db_password: 값`, .env의 `POSTGRES_PASSWORD=값`,
#: INI의 `password = 값`처럼 흔한 표기가 전부 빠지면 안 됩니다.
GENERIC_SECRET = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:api[_-]?key|apikey|secret(?:[_-]?key)?|token|passw(?:or)?d|pwd|"
    r"client[_-]?secret|access[_-]?key|private[_-]?key|auth[_-]?token|db[_-]?password)(?![A-Za-z0-9])"
    r"\s*[:=]\s*(?P<quote>[\"']?)(?P<value>[^\s\"'#;,]{8,})(?P=quote)"
)

_PLACEHOLDER = re.compile(r"(?i)example|placeholder|changeme|your[_-]|xxx+|<[^>]+>|\$\{|\.\.\.|dummy|test")
_REFERENCE_PREFIXES = (
    "self.",
    "cls.",
    "this.",
    "os.",
    "sys.",
    "config.",
    "settings.",
    "env.",
    "app.",
    "args.",
    "kwargs.",
    "request.",
    "user.",
)
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def _generic_value_is_secret(value: str) -> bool:
    """대입 오른쪽이 "값"인지 "참조/상수 이름"인지 구분한다."""
    if _PLACEHOLDER.search(value):
        return False
    if any(ch in value for ch in "()[]{}"):
        return False
    if value.startswith(("$", "%", "<", "*", "/")):
        return False
    if value.lower().startswith(_REFERENCE_PREFIXES):
        return False
    if _IDENTIFIER.match(value) and (value.isupper() or "." in value):
        return False
    return True


def find_secrets(content: str) -> tuple[list[str], list[str]]:
    """(고신뢰 이름들, 일반 대입 이름들). 값은 이유에 넣지 않는다."""
    high: list[str] = []
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(content):
            high.append(name)
    generic: list[str] = []
    for match in GENERIC_SECRET.finditer(content):
        value = match.group("value")
        if not _generic_value_is_secret(value):
            continue
        generic.append("credential-assignment")
        break
    return high, generic


# ---------------------------------------------------------------------------
# pre-edit
# ---------------------------------------------------------------------------
def pre_edit(payload: dict[str, Any], config: Config, state: SessionState | None = None) -> Decision:
    tool = payload.get("tool_name") or "Edit"
    tool_input = payload.get("tool_input")
    if tool_input is not None and not isinstance(tool_input, dict):
        return Decision.deny(
            f"도구 입력 형식이 올바르지 않습니다(tool_input이 객체가 아님: {type(tool_input).__name__}).",
            rule="bad-input",
        )
    raw = edit_path(payload)
    if not raw:
        return Decision.warn("대상 경로가 없어 편집 가드를 건너뜁니다.", rule="no-path")

    if config.get("edits") == "deny":
        return Decision.deny(
            f"이 프로젝트는 읽기 전용(readonly-eval) 프로필입니다. {tool} 편집이 차단되었습니다.",
            rule="edits-disabled",
        )

    key, casefold = norm_key(raw, payload, config)
    target = fs_path(raw, payload.get("cwd") or config.project_root)
    exists = bool(target and os.path.exists(target))
    denies: list[str] = []
    warns: list[str] = []

    # 1) 경로 범위
    denied_by = any_match(config.get("paths.deny"), key, casefold=casefold)
    if denied_by:
        denies.append(f"금지 경로입니다: {raw} (패턴 `{denied_by}`)")
    allow_patterns = config.get("paths.allow") or []
    if allow_patterns and not any_match(allow_patterns, key, casefold=casefold):
        denies.append(f"허용된 경로 밖입니다: {raw} (허용 `{', '.join(allow_patterns[:3])}`)")

    # 2) 읽기 선행
    rf = config.get("read_first") or {}
    exempt = any_match(rf.get("exempt"), key, casefold=casefold) is not None
    if rf.get("enabled") and not exempt:
        if exists:
            fresh_ok = bool(state and state.was_read(key, require_fresh=bool(rf.get("require_fresh"))))
            if not fresh_ok:
                why = "읽은 기록이 없습니다" if not rf.get("require_fresh") else "읽은 뒤 내용이 바뀌었습니다"
                denies.append(
                    f"읽기 선행 위반: {raw} — {why}. 편집 전에 Read로 파일을 먼저 읽으세요."
                )
        elif not rf.get("allow_new_files", True):
            denies.append(f"새 파일 생성이 허용되지 않았습니다: {raw}")

    # 3) 기존 파일 인코딩
    max_bytes = int(config.get("content.max_bytes", 2 * 1024 * 1024) or 2 * 1024 * 1024)
    if exists and target and config.get("content.utf8", True):
        try:
            with open(target, "rb") as fh:
                raw_bytes = fh.read(max_bytes + 1)
        except OSError as exc:
            warns.append(f"기존 파일을 읽지 못해 인코딩 검사를 건너뜁니다: {exc}")
        else:
            try:
                raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                denies.append(
                    f"기존 파일이 UTF-8이 아닙니다: {raw} (바이트 {exc.start}){_decode_error_hint(raw_bytes)}"
                )

    # 4) 쓸 내용
    content = edit_content(payload)
    if content is not None:
        nul_sev = config.severity("content.nul", "deny")
        if "\x00" in content and _action_for(nul_sev):
            (denies if nul_sev == "deny" else warns).append(f"NUL 바이트가 포함된 내용입니다: {raw}")
        if content.startswith("\ufeff"):
            bom_sev = config.severity("content.bom", "warn")
            if bom_sev == "deny":
                denies.append(f"BOM(U+FEFF)으로 시작하는 내용입니다: {raw} — BOM 없이 저장하세요")
            elif bom_sev == "warn":
                warns.append(f"BOM(U+FEFF)이 붙습니다: {raw} — 일부 도구가 첫 줄을 잘못 읽습니다")
        try:
            encoded = content.encode("utf-8")
        except UnicodeEncodeError:
            encoded = b""
            denies.append(f"UTF-8로 인코딩할 수 없는 문자(서로게이트)가 있습니다: {raw}")
        if encoded and len(encoded) > max_bytes:
            warns.append(f"내용이 {len(encoded)}바이트로 상한({max_bytes})을 넘습니다: {raw}")

        high, generic = find_secrets(content)
        high_sev = config.severity("content.secrets", "deny")
        generic_sev = config.severity("content.secrets_generic", "warn")
        if high and high_sev != "off":
            msg = f"시크릿으로 보이는 값이 있습니다: {raw} ({', '.join(high)}) — 환경변수나 vault로 옮기세요"
            (denies if high_sev == "deny" else warns).append(msg)
        if generic and generic_sev != "off":
            msg = f"자격 증명 대입으로 보이는 줄이 있습니다: {raw} — 값이 진짜라면 커밋하지 마세요"
            (denies if generic_sev == "deny" else warns).append(msg)

    return _combine(denies, warns, rule="pre-edit")


# ---------------------------------------------------------------------------
# pre-bash
# ---------------------------------------------------------------------------
#: 가드 배선·정책·**가드 자신의 상태**. 하나라도 에이전트가 고칠 수 있으면
#: 가드는 자기가 쓴 규칙을 자기가 지우는 셈이 된다 — read-first 상태 파일을
#: 위조하면 읽지 않은 파일도 편집할 수 있다(audit B4).
_HOOK_PATH_SRC = (
    r"\.claude[/\\](?:settings(?:\.local)?\.json|agent-hooks\.json|"
    r"agent-hooks[/\\](?:state|audit)[^\n]*|hooks[/\\])"
)
_HOOK_PATH = re.compile(_HOOK_PATH_SRC, re.IGNORECASE)

#: git 파괴 명령은 정규식이 아니라 argv 파서(`_git_rules`)로 본다 —
#: `git -C dir push --force`, `git -c k=v reset --hard`, `+main` refspec 같은
#: 우회가 정규식의 첫 구멍이었다.
BASH_RULES: list[tuple[str, re.Pattern[str], str, str]] = [
    (
        "remote-eval",
        re.compile(r"\beval\b[^\n;&|]*\$\s*\(", re.IGNORECASE),
        DENY,
        "eval로 명령 치환 결과를 실행합니다(원격 코드 실행과 같은 모양). 내용을 직접 확인하세요.",
    ),
    (
        "remote-command-substitution",
        re.compile(r"[$`]\s*\(?\s*(?:curl|wget)\b|`\s*(?:curl|wget)\b", re.IGNORECASE),
        DENY,
        "curl/wget 결과를 명령 치환으로 받아 실행하는 모양입니다. 파일로 받아 검토하세요.",
    ),
    (
        "source-remote",
        re.compile(r"\b(?:source|\.)\s+(?:\$\s*\(|<\s*\()", re.IGNORECASE),
        DENY,
        "원격/치환 결과를 source로 실행합니다. 파일로 받아 검토하세요.",
    ),
    (
        "find-delete",
        re.compile(r"\bfind\b[^|;&\n]*(?:-delete|-exec\s+rm)\b", re.IGNORECASE),
        WARN,
        "find -delete/-exec rm은 선택한 모든 파일을 지웁니다. 대상을 먼저 `find … -print`로 확인하세요.",
    ),
    (
        "hook-wiring-write",
        re.compile(
            _HOOK_PATH_SRC
            + r"[^\n]*(?:>|\brm\b|\bmv\b|\bcp\b|\btee\b|\bsed\s+-i\b|\bchmod\b|\btruncate\b)",
            re.IGNORECASE,
        ),
        DENY,
        "에이전트 가드의 배선(.claude/settings.json, .claude/hooks, agent-hooks.json)이나 상태 파일을 바꾸는 명령입니다.",
    ),
    (
        "pipe-to-shell",
        re.compile(
            r"\b(?:curl|wget)\b[^\n;]*\|\s*(?:sudo\s+)?(?:ba|z|k)?sh\b"
            r"|\b(?:curl|wget)\b[^\n;]*\|\s*(?:python[0-9.]*|perl|ruby|node)\b",
            re.IGNORECASE,
        ),
        DENY,
        "원격 스크립트를 그대로 실행하는 파이프(curl … | sh)입니다. 파일로 받아 검토한 뒤 실행하세요.",
    ),
    (
        "dd-device",
        re.compile(r"\bdd\b[^|\n]*of\s*=\s*/dev/(?:sd|nvme|disk|hd|md|mmcblk)", re.IGNORECASE),
        DENY,
        "디스크 장치에 직접 쓰는 dd 명령입니다. 대상 장치를 확인하세요.",
    ),
    ("mkfs", re.compile(r"\bmkfs(?:\.\w+)?\b", re.IGNORECASE), DENY, "파일 시스템을 만드는 명령입니다."),
    (
        "device-redirect",
        re.compile(r">{1,2}\s*/dev/(?:sd|nvme|disk|hd)", re.IGNORECASE),
        DENY,
        "디스크 장치로 리다이렉트하는 명령입니다.",
    ),
    (
        "fork-bomb",
        re.compile(r":\s*\(\s*\)\s*\{[^}]*\|[^}]*&[^}]*\}"),
        DENY,
        "포크 폭탄 패턴입니다.",
    ),
    (
        "pwsh-remove-recurse",
        re.compile(r"\bRemove-Item\b[^|\n]*-Recurse", re.IGNORECASE),
        DENY,
        "PowerShell Remove-Item -Recurse는 디렉터리를 통째로 지웁니다.",
    ),
    ("pwsh-format-volume", re.compile(r"\bFormat-Volume\b", re.IGNORECASE), DENY, "볼륨을 포맷하는 명령입니다."),
    (
        "chmod-777",
        re.compile(r"\bchmod\s+(?:-R\s+)?777\b", re.IGNORECASE),
        WARN,
        "chmod 777은 모든 사용자에게 쓰기 권한을 줍니다.",
    ),
    (
        "sudo",
        re.compile(r"(?:^|[;&|]\s*)sudo\b", re.IGNORECASE),
        WARN,
        "sudo로 권한을 올리는 명령입니다. 정말 필요한지 확인하세요.",
    ),
    (
        "shutdown",
        re.compile(r"\b(?:shutdown|reboot|poweroff|halt|Stop-Computer)\b", re.IGNORECASE),
        WARN,
        "시스템을 종료/재부팅하는 명령입니다.",
    ),
]


# ---------------------------------------------------------------------------
# 명령 토큰화 — 인용·서브셸·전역 옵션 뒤에서도 규칙을 본다
# ---------------------------------------------------------------------------
_GIT_GLOBAL_WITH_VALUE = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--exec-path",
    "--config-env",
    "--super-prefix",
}
_SHELL_WRAPPERS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "cmd", "cmd.exe", "powershell", "pwsh"}


def _shell_segments(command: str) -> list[list[str]]:
    """셸 연산자(;, &&, ||, |, 개행)로 나눈 argv 목록. 따옴표는 해석한다."""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        tokens = command.replace("&&", ";").replace("||", ";").replace("|", ";").split(";")
        return [seg.split() for seg in tokens if seg.strip()]
    segments: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token and all(ch in ";&|" for ch in token):
            if current:
                segments.append(current)
                current = []
            continue
        current.append(token)
    if current:
        segments.append(current)
    return segments


def _iter_argv(command: str, depth: int = 0):
    """명령 속 명령(`sh -c '…'`, `eval …`, `source …`)까지 펼쳐 argv를 낸다."""
    if depth > 4:
        return
    for segment in _shell_segments(command):
        argv = list(segment)
        while argv and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", argv[0]):
            argv = argv[1:]
        if not argv:
            continue
        yield argv
        program = os.path.basename(argv[0]).lower()
        if program in _SHELL_WRAPPERS:
            for idx, token in enumerate(argv[1:], start=1):
                if token in ("-c", "/c", "-Command") and idx + 1 < len(argv):
                    yield from _iter_argv(argv[idx + 1], depth + 1)
                    break
        if program in ("eval", "source", ".") and len(argv) > 1:
            yield from _iter_argv(" ".join(argv[1:]), depth + 1)


def _git_invocation(argv: list[str]) -> tuple[str, list[str]] | None:
    """argv가 git 호출이면 (서브커맨드, 나머지 인자). 전역 옵션은 건너뛴다."""
    program = os.path.basename(argv[0]).lower()
    if program not in ("git", "git.exe"):
        return None
    index = 1
    while index < len(argv):
        token = argv[index]
        if token in _GIT_GLOBAL_WITH_VALUE:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        return token.lower(), argv[index + 1 :]
    return "", []


def _git_rules(argv: list[str]) -> list[tuple[str, str, str]]:
    invocation = _git_invocation(argv)
    if invocation is None:
        return []
    sub, rest = invocation
    results: list[tuple[str, str, str]] = []
    if sub == "push":
        lease = any(token.startswith("--force-with-lease") for token in rest)
        delete = any(token in ("--delete", "-d") for token in rest)
        force = False
        for token in rest:
            if token in ("--force", "-f") or token == "--mirror":
                force = True
            elif re.match(r"^\+[^/]*$", token) or re.match(r"^\+\S+", token):
                # `git push origin +main` — refspec 앞의 +는 강제 푸시다.
                force = True
        if force and not lease:
            results.append(("git-force-push", DENY, "git push --force는 원격 이력을 덮어씁니다. `--force-with-lease`를 쓰세요."))
        elif delete:
            results.append(("git-push-delete", WARN, "원격 브랜치를 삭제하는 push입니다."))
    elif sub == "reset" and "--hard" in rest:
        results.append(("git-reset-hard", DENY, "git reset --hard는 커밋하지 않은 작업을 지웁니다. 먼저 stash하거나 커밋하세요."))
    elif sub == "clean":
        dry_run = any(token in ("-n", "--dry-run") for token in rest)
        forced = any(
            (token == "--force")
            or (token.startswith("-") and not token.startswith("--") and ("f" in token[1:] or "x" in token[1:]))
            for token in rest
        )
        if forced and not dry_run:
            results.append(("git-clean", DENY, "git clean은 추적되지 않는 파일을 지웁니다. 대상을 먼저 `git clean -n`으로 확인하세요."))
    elif sub == "filter-branch":
        results.append(("git-history-rewrite", WARN, "이력을 다시 쓰는 명령입니다."))
    elif sub == "rebase" and "--root" in rest and "-i" in rest:
        results.append(("git-history-rewrite", WARN, "이력을 다시 쓰는 명령입니다."))
    return results

#: 읽기 전용 allowlist 모드에서 즉시 거부하는 쓰기 표현.
WRITE_EXPRESSIONS = re.compile(
    r"\bsed\s+-i\b|\btee\b|\bfind\b[^|;&]*-(?:delete|exec)\b|\bxargs\b",
    re.IGNORECASE,
)

#: 명령 위치의 쓰기 동사(파일 이름에 들어간 같은 단어는 잡지 않는다).
WRITE_VERBS = re.compile(
    r"(?:^|[;&|]\s*)(?:mv|cp|rm|mkdir|touch|install|chmod|chown|ln|truncate|dd)\b",
    re.IGNORECASE,
)


def _rm_rule(command: str) -> str | None:
    """rm 호출을 인자 단위로 본다 — `rm -rf /`는 차단, `rm -rf ./build`는 통과."""
    # A quoted `sh -c 'rm -rf /'` puts a quote right before `rm`; the old
    # boundary (start/space/operator only) skipped exactly that form.
    for match in re.finditer(r"(?:^|[\s;&|'\"(])rm\b([^;&|\n]*)", command):
        body = match.group(1)
        try:
            args = shlex.split(body)
        except ValueError:
            # `sh -c 'rm -rf /'`처럼 한 겹 인용이 남으면 shlex가 실패한다.
            # 따옴표를 지우고 다시 본다 — 인용 한 겹이 차단을 지나가면 안 된다.
            args = body.replace("'", " ").replace('"', " ").split()
        flags = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))
        longs = {a for a in args if a.startswith("--")}
        recursive = ("r" in flags) or ("R" in flags) or ("--recursive" in longs)
        force = ("f" in flags) or ("--force" in longs)
        targets = [a for a in args if not a.startswith("-")]
        if recursive and force:
            for raw_target in targets:
                norm = raw_target.replace("\\", "/").rstrip("/") or "/"
                low_norm = norm.lower()
                if norm in ("/", "/*", "~", "~/*", "$HOME", "${HOME}", "${HOME}/*", "/usr", "/etc", "/var", "/home", "/bin", "/boot", "/System"):
                    return "rm-root"
                if re.fullmatch(r"[a-z]:(?:/\*?)?|%userprofile%(?:/\*)?|%systemroot%(?:/\*)?|%windir%(?:/\*)?", low_norm):
                    return "rm-root"
            if any(t in ("*", ".*", "./*") for t in targets):
                return "rm-glob"
    # PowerShell / cmd destructive root/recursive deletion
    if re.search(r"\bRemove-Item\b[^\n]*(?:-r\b|-Recurse\b)", command, re.IGNORECASE):
        if re.search(r"(?:^|\s)(?:[a-zA-Z]:[/\\]?|~|%USERPROFILE%|/(?:etc|usr|var|home|bin|boot)?)\b", command, re.IGNORECASE):
            return "rm-root"
    if re.search(r"\b(?:del|erase|rmdir|rd)\b[^\n]*(?:/s\b|/q\b)", command, re.IGNORECASE):
        if re.search(r"(?:^|\s)(?:[a-zA-Z]:[/\\]?|%USERPROFILE%|\*)", command, re.IGNORECASE):
            return "rm-root"
    return None


_SQL_COMMENT = re.compile(r"/\*.*?\*/|--[^\n]*", re.DOTALL)
_SQL_TAUTOLOGY = re.compile(
    r"\bwhere\b\s*(?:1\s*=\s*1|true\b|'[^']*'\s*=\s*'[^']*'|(\w+)\s*=\s*\1\b)", re.IGNORECASE
)


def _sql_rules(command: str) -> list[tuple[str, str, str]]:
    """문장 단위로 SQL 파괴 패턴 검사. 주석을 지우고 WHERE 절을 본다.

    `DELETE FROM users -- where`와 `WHERE 1=1`은 둘 다 전체 삭제다.
    """
    found: list[tuple[str, str, str]] = []
    cleaned = _SQL_COMMENT.sub(" ", command)
    for statement in re.split(r";", cleaned):
        s = " ".join(statement.split())
        low = s.lower()
        has_where = bool(re.search(r"\bwhere\b", low))
        tautology = bool(_SQL_TAUTOLOGY.search(s))
        if re.search(r"\bdelete\s+from\b", low) and (not has_where or tautology):
            reason = "WHERE 1=1 같은 항상 참 조건의 DELETE입니다. 대상을 좁히세요." if tautology else "WHERE 없는 DELETE입니다. 대상 행을 좁히세요."
            found.append(("delete-no-where", DENY, reason))
        elif re.search(r"\bupdate\s+\S+\s+set\b", low) and (not has_where or tautology):
            reason = "WHERE 1=1 같은 항상 참 조건의 UPDATE입니다. 대상을 좁히세요." if tautology else "WHERE 없는 UPDATE입니다. 전체 행이 바뀝니다."
            found.append(("update-no-where", WARN, reason))
        if re.search(r"\bdrop\s+(?:table|database|schema)\b", low):
            found.append(("drop", DENY, "DROP TABLE/DATABASE/SCHEMA는 되돌릴 수 없습니다."))
        if re.search(r"\btruncate\s+table\b", low):
            found.append(("truncate", DENY, "TRUNCATE TABLE은 모든 행을 지웁니다."))
    return found


def _readonly_deny(command: str, allowlist: Iterable[str]) -> str | None:
    """allowlist 모드 — 읽기 전용이 아니면 이유 문자열."""
    if re.search(r"\$\(|`[^`]+`", command):
        return "명령 치환($(…) 또는 백틱)은 읽기 전용 프로필에서 허용되지 않습니다"
    if re.search(r"\b(?:awk|gawk|mawk|nawk)\b[^\n]*\bsystem\s*\(", command, re.IGNORECASE):
        return "awk system() 호출은 읽기 전용 프로필에서 허용되지 않습니다"
    if re.search(r"\bsed\b[^\n]*(?:\s-i\b|[/;#]w\s)", command):
        return "sed 파일 쓰기/치환은 읽기 전용 프로필에서 허용되지 않습니다"
    # `ls 1>/tmp/x`처럼 fd 번호가 앞에 붙은 리다이렉트도 파일 쓰기다.
    # `/dev/null`·`NUL`·`$null`은 버리는 출력이라 읽기 전용에서도 허용한다
    # (Windows 기본 셸의 `>$null`/`2>NUL`을 쓰기로 오탐하면 프로필 자체를 못 쓴다).
    if re.search(
        r"(?:^|[^&>])(?:\d)?>{1,2}(?!\s*(?:/dev/null\b|NUL\b|\$null\b))"
        r"|&>{1,2}(?!\s*(?:/dev/null\b|NUL\b|\$null\b))",
        command,
        re.IGNORECASE,
    ):
        return "출력을 파일로 쓰는 리다이렉트가 있습니다 (읽기 전용 프로필)"
    write = WRITE_EXPRESSIONS.search(command)
    if write:
        return f"파일을 바꾸는 표현이 있습니다: `{write.group(0).strip()}`"
    verb = WRITE_VERBS.search(command)
    if verb:
        return f"파일을 바꾸는 명령이 있습니다: `{verb.group(0).strip()}`"
    prefixes = [str(p) for p in allowlist or ()]
    for segment in re.split(r"[;|&\n]+", command):
        seg = segment.strip()
        if not seg or re.fullmatch(r"\d?>\s*(?:/dev/null|NUL|\$null)", seg, re.IGNORECASE):
            continue
        tokens = seg.split()
        while tokens and "=" in tokens[0] and not tokens[0].startswith("-"):
            tokens = tokens[1:]
        if not tokens:
            continue
        joined = " ".join(tokens)
        if not any(joined == p or joined.startswith(p + " ") for p in prefixes):
            return f"`{tokens[0]}`는 읽기 전용 허용 목록에 없습니다"
    return None


_WRITEY = re.compile(
    r">|\brm\b|\bmv\b|\bcp\b|\btee\b|\bsed\s+-i\b|\bchmod\b|\btruncate\b|\bopen\s*\(|json\.dump|write_text|System\.IO|\bSet-Content\b|\bOut-File\b|\bAdd-Content\b|\bRemove-Item\b|\bdel\b|\brd\b",
    re.IGNORECASE,
)


def pre_bash(payload: dict[str, Any], config: Config) -> Decision:
    if payload.get("tool_input") is not None and not isinstance(payload.get("tool_input"), dict):
        return Decision.deny(
            "도구 입력 형식이 올바르지 않습니다(tool_input이 객체가 아님).",
            rule="bad-input",
        )
    ti = _tool_input(payload)
    command = ti.get("command")
    if not isinstance(command, str) or not command.strip():
        return Decision.allow(rule="no-command")
    if not config.get("bash.enabled", True):
        return Decision.allow(rule="bash-disabled")

    flat = " ".join(command.split())

    for pattern in config.get("bash.allow") or []:
        try:
            if re.search(str(pattern), flat, re.IGNORECASE):
                return Decision.allow(rule="bash-allowlist-explicit", details={"pattern": pattern})
        except re.error:
            continue

    if config.get("bash.mode") == "allowlist":
        reason = _readonly_deny(flat, config.get("bash.shell_allowlist") or [])
        if reason:
            return Decision.deny(f"읽기 전용 평가 프로필입니다: {reason}", rule="bash-not-readonly")
        return Decision.allow(rule="bash-readonly")

    denies: list[str] = []
    warns: list[str] = []
    seen: set[tuple[str, str]] = set()

    def add(rule_id: str, severity: str, reason: str) -> None:
        key = (rule_id, reason)
        if key in seen:
            return
        seen.add(key)
        (denies if severity == DENY else warns).append(f"{reason} [{rule_id}]")

    for pattern in config.get("bash.extra_block") or []:
        try:
            if re.search(str(pattern), flat, re.IGNORECASE):
                denies.append(f"프로필에서 차단한 명령입니다 (패턴 `{pattern}`)")
                break
        except re.error:
            continue

    rm_rule = _rm_rule(command)
    if rm_rule == "rm-root":
        denies.append("루트/홈을 재귀 삭제하는 rm입니다 (rm -rf /).")
    elif rm_rule == "rm-glob":
        warns.append("현재 디렉터리의 모든 파일을 지우는 rm입니다 (rm -rf *).")

    for rule_id, pattern, severity, reason in BASH_RULES:
        if pattern.search(flat):
            add(rule_id, severity, reason)

    # argv 단위 검사: 인용·서브셸·`git -C`/`-c` 전역 옵션 뒤에서도 본다.
    for argv in _iter_argv(command):
        for rule_id, severity, reason in _git_rules(argv):
            add(rule_id, severity, reason)

    for rule_id, severity, reason in _sql_rules(flat):
        add(rule_id, severity, reason)

    # Write/Edit 내용뿐 아니라 Bash 리다이렉트·`python -c`로 옮기는 시크릿도 본다.
    high, generic = find_secrets(command)
    high_sev = config.severity("content.secrets", "deny")
    generic_sev = config.severity("content.secrets_generic", "warn")
    if high and high_sev != "off":
        add(
            "secret-in-command",
            DENY if high_sev == "deny" else WARN,
            f"명령에 시크릿으로 보이는 값이 있습니다 ({', '.join(high)}) — 파일로 쓰지 마세요",
        )
    if generic and generic_sev != "off":
        add(
            "credential-in-command",
            DENY if generic_sev == "deny" else WARN,
            "명령에 자격 증명 대입으로 보이는 부분이 있습니다 — 파일로 옮기기 전에 확인하세요",
        )

    # 가드 배선·자기 상태를 지우거나 바꾸는 명령.
    if _HOOK_PATH.search(command) and _WRITEY.search(command):
        add(
            "hook-wiring-write",
            DENY,
            "에이전트 가드의 배선(.claude/settings.json, .claude/hooks, agent-hooks.json)이나 상태 파일을 바꾸는 명령입니다",
        )

    return _combine(denies, warns, rule="pre-bash")


# ---------------------------------------------------------------------------
# post-edit
# ---------------------------------------------------------------------------
def post_edit(payload: dict[str, Any], config: Config) -> Decision:
    raw = edit_path(payload)
    if not raw:
        return Decision.warn("대상 경로가 없어 사후 검증을 건너뜁니다.", rule="no-path")
    target = fs_path(raw, payload.get("cwd") or config.project_root)
    if not target or not os.path.exists(target):
        return Decision.warn(f"파일이 없어 사후 검증을 건너뜁니다: {raw}", rule="missing-file")

    max_bytes = int(config.get("content.max_bytes", 2 * 1024 * 1024) or 2 * 1024 * 1024)
    try:
        size = os.path.getsize(target)
        with open(target, "rb") as fh:
            data = fh.read(max_bytes + 1)
    except OSError as exc:
        return Decision.warn(f"파일을 읽지 못해 사후 검증을 건너뜁니다: {exc}", rule="read-error")
    if size > max_bytes:
        return Decision.warn(f"파일이 상한({max_bytes}바이트)을 넘어 사후 검증을 건너뜁니다: {raw}", rule="too-large")

    if config.get("post_edit.encoding", True):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            return Decision.deny(
                f"저장된 파일이 UTF-8이 아닙니다: {raw} (바이트 {exc.start}){_decode_error_hint(data)}",
                rule="post-encoding",
            )
    else:
        text = data.decode("utf-8", errors="replace")

    if config.get("post_edit.nul", True) and b"\x00" in data:
        return Decision.deny(f"저장된 파일에 NUL 바이트가 있습니다: {raw}", rule="post-nul")

    suffix = os.path.splitext(target)[1].lower()
    if suffix == ".py" and config.get("post_edit.python", True):
        try:
            ast.parse(text, filename=raw)
        except SyntaxError as exc:
            return Decision.deny(
                f"Python 문법 오류: {raw}:{exc.lineno}:{exc.offset or 0} {exc.msg}. 파일을 저장했지만 실행할 수 없습니다.",
                rule="post-python",
                details={"lineno": exc.lineno, "offset": exc.offset, "msg": exc.msg},
            )
    if suffix == ".json" and config.get("post_edit.json", True):
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            return Decision.deny(
                f"JSON 문법 오류: {raw}:{exc.lineno}:{exc.colno} {exc.msg}. 파일을 저장했지만 파싱할 수 없습니다.",
                rule="post-json",
                details={"lineno": exc.lineno, "colno": exc.colno, "msg": exc.msg},
            )
    return Decision.allow(rule="post-edit-ok", details={"path": raw, "bytes": len(data)})


# ---------------------------------------------------------------------------
# stop-gate
# ---------------------------------------------------------------------------
CheckRunner = Callable[[str, int, str], tuple[int, str]]


def _run_check(command: str, timeout: int, cwd: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=cwd or None,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode, output
    except subprocess.TimeoutExpired:
        return 124, f"체크가 {timeout}초 안에 끝나지 않았습니다."
    except OSError as exc:
        return 127, f"체크를 실행할 수 없습니다: {exc}"


def stop_gate(
    payload: dict[str, Any],
    config: Config,
    runner: CheckRunner | None = None,
    cwd: str | None = None,
) -> Decision:
    if not config.get("stop_gate.enabled", True):
        return Decision.allow(rule="stop-disabled")
    if payload.get("stop_hook_active"):
        return Decision.allow(rule="stop-active")

    message = payload.get("last_assistant_message")
    if not isinstance(message, str) or not message.strip():
        return Decision.warn(
            "마지막 어시스턴트 메시지를 받지 못해 완료 게이트를 건너뜁니다.",
            rule="no-message",
        )

    denies: list[str] = []

    def _pattern_ok(pattern: str, label: str) -> bool:
        try:
            re.compile(pattern)
        except re.error as exc:
            denies.append(f"`{label}` 설정 정규식이 올바르지 않습니다: {exc}")
            return False
        return True

    if config.get("stop_gate.require_done", True):
        pattern = config.get("stop_gate.done_pattern") or r"^\s*DONE:\s*\S"
        if _pattern_ok(pattern, "stop_gate.done_pattern") and not re.search(pattern, message, re.MULTILINE):
            denies.append("`DONE: <한 줄>`이 없습니다 (무엇이 끝났는지).")
    if config.get("stop_gate.require_evidence", True):
        pattern = config.get("stop_gate.evidence_pattern") or r"^\s*EVIDENCE:\s*\S"
        if _pattern_ok(pattern, "stop_gate.evidence_pattern") and not re.search(pattern, message, re.MULTILINE):
            denies.append("`EVIDENCE: <실행한 명령·출력·경로>`가 없습니다 (증거 없는 완료는 인정하지 않습니다).")

    if denies:
        return Decision.deny(
            "완료 조건 미충족 — " + " ".join(denies) + " 형식: `DONE: …` / `EVIDENCE: …` 두 줄을 마지막 메시지에 넣으세요.",
            rule="stop-missing-evidence",
            details={"missing": len(denies)},
        )

    run_check = runner or _run_check
    base_cwd = cwd or payload.get("cwd") or config.project_root
    # The whole hook has a 300 s timeout. Checks run in sequence with their own
    # timeouts, so without a shared budget 3 x 120 s could outlive the hook and
    # the harness would kill it with an undefined exit code.
    budget = 300.0
    started = time.monotonic()
    for check in config.get("stop_gate.checks") or []:
        if not isinstance(check, dict):
            continue
        name = str(check.get("name") or check.get("command") or "check")
        command = str(check.get("command") or "")
        timeout = int(check.get("timeout_seconds") or config.get("stop_gate.check_timeout_seconds", 120))
        if not command:
            return Decision.deny(f"체크 `{name}`에 command가 없습니다.", rule="stop-bad-check")
        remaining = budget - (time.monotonic() - started)
        if remaining <= 0:
            return Decision.deny(
                f"완료 게이트 체크 `{name}`을 실행할 시간이 없습니다 (훅 제한 {int(budget)}초 초과). 체크 타임아웃 합계를 줄이세요.",
                rule="stop-budget",
            )
        timeout = max(1, min(timeout, int(remaining)))
        code, output = run_check(command, timeout, base_cwd)
        if code != 0:
            tail = output.strip()[-2000:]
            return Decision.deny(
                f"완료 게이트 체크 실패: `{name}` (exit {code})\n{tail}".strip(),
                rule="stop-check-failed",
                details={"check": name, "exit": code},
            )
    return Decision.allow(rule="stop-ok")
