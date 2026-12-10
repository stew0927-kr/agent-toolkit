"""4개 도구의 실행 결과 → 체크 결과(§5.3 번역표, 데이터 테이블).

정본은 각 도구 소스다: py-codegraph `codes.py`, exec-critic `errors.py`,
merge-gate `cli.py`, agent-hooks `guards.py`. 표에 없는 조합은 `error`다(불변식 J4).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .judge import Check

#: 체크 ID 기본값(번역되지 않는 호출도 어느 체크에 속하는지 남긴다).
CALL_CHECK = {
    ("py-codegraph", "init"): "DG-C10",
    ("py-codegraph", "update"): "DG-C10",
    ("py-codegraph", "status"): "DG-C10",
    ("py-codegraph", "cycles"): "DG-C11",
    ("py-codegraph", "affected"): "DG-C14",
    ("exec-critic", "qualify"): "DG-C22",
    ("exec-critic", "audit"): "DG-C23",
    ("exec-critic", "verify"): "DG-C24",
    ("merge-gate", "check"): "DG-C30",
}

#: 도구가 낼 수 있는 호출 이름(속성 테스트의 8칸).
CALLS = {
    "py-codegraph": ("init", "update", "status", "cycles", "affected", "version", "explore", "mcp-serve"),
    "exec-critic": ("qualify", "freeze", "verify", "status", "audit", "ledger", "attempt", "selftest"),
    "merge-gate": ("check", "isolate", "eval", "version", "help", "report", "explain", "cache"),
    "agent-hooks": ("run", "install", "doctor", "simulate", "events", "version", "uninstall", "selftest"),
}


@dataclass(frozen=True)
class Rule:
    check: str
    status: str
    cap: str | None = None
    code: str | None = None
    detail: str = ""


TABLE: dict = {}


def _row(tool, call, code, rule):
    TABLE[(tool, call, code)] = rule


# --- py-codegraph: 11행 ---------------------------------------------------
_row("py-codegraph", "init", 0, Rule("DG-C10", "info", None, "INDEX_BUILT", "index built"))
_row("py-codegraph", "update", 0, Rule("DG-C10", "info", None, "INDEX_UPDATED", "index updated"))
_row("py-codegraph", "update", 4, Rule("DG-C10", "error", None, "E_DB_STATE", "index state error"))
_row("py-codegraph", "update", 2, Rule("DG-C10", "error", None, "E_USAGE", "usage error"))
_row("py-codegraph", "update", 3, Rule("DG-C10", "error", None, "E_DB_CORRUPT", "index corrupted"))
_row("py-codegraph", "status", 0, Rule("DG-C10", "pass", None, None, "index fresh"))
_row("py-codegraph", "status", 1, Rule("DG-C10", "block", None, "S_INDEX_PROBLEM", "index problems"))
_row("py-codegraph", "cycles", 0, Rule("DG-C11", "pass", None, None, "no cycles"))
_row("py-codegraph", "cycles", 1, Rule("DG-C11", "info", None, "CYCLES_FOUND", "cycles present"))
_row("py-codegraph", "affected", 0, Rule("DG-C14", "pass", None, None, "impact complete"))
_row("py-codegraph", "affected", 1, Rule("DG-C14", "warn", "warn", "W_RESOLVE_DEGRADED",
                                          "impact set degraded or truncated"))

# --- exec-critic: 26행 ---------------------------------------------------
_row("exec-critic", "verify", 0, Rule("DG-C24", "pass", None, None, "verify PASS"))
_row("exec-critic", "verify", 1, Rule("DG-C24", "block", None, "V_TEST_FAILED", "verify gate failed"))
_row("exec-critic", "verify", 2, Rule("DG-C24", "error", None, "E_USAGE", "verify usage/IO error"))
_row("exec-critic", "verify", 3, Rule("DG-C24", "error", None, "E_INTERNAL", "verify internal error"))
_row("exec-critic", "verify", 4, Rule("DG-C24", "human", None, "EXHAUSTED", "rounds exhausted"))
_row("exec-critic", "verify", 5, Rule("DG-C24", "human", None, "V_BASE_MISMATCH", "base changed"))
_row("exec-critic", "verify", 6, Rule("DG-C24", "warn", "warn", "V_INCONCLUSIVE", "verify inconclusive"))
_row("exec-critic", "verify", 7, Rule("DG-C24", "block", None, "V_INTEGRITY", "frozen integrity"))
_row("exec-critic", "verify", 8, Rule("DG-C24", "block", None, "E_STATE_TAMPERED", "harness state tampered"))
_row("exec-critic", "verify", 9, Rule("DG-C24", "warn", "warn", "E_ENVIRONMENT", "environment problem"))

_row("exec-critic", "qualify", 0, Rule("DG-C22", "pass", None, None, "QUALIFIED"))
_row("exec-critic", "qualify", 2, Rule("DG-C22", "error", None, "E_USAGE", "qualify usage error"))
_row("exec-critic", "qualify", 3, Rule("DG-C22", "error", None, "E_INTERNAL", "qualify internal error"))
_row("exec-critic", "qualify", 5, Rule("DG-C22", "block", None, "Q_REJECTED", "bundle not qualified"))
_row("exec-critic", "qualify", 6, Rule("DG-C22", "warn", "warn", "Q_INCONCLUSIVE", "qualify inconclusive"))
_row("exec-critic", "qualify", 8, Rule("DG-C22", "block", None, "E_STATE_TAMPERED", "state tampered"))
_row("exec-critic", "qualify", 9, Rule("DG-C22", "warn", "warn", "E_ENVIRONMENT", "environment problem"))

_row("exec-critic", "audit", 0, Rule("DG-C23", "pass", None, None, "audit clean"))
_row("exec-critic", "audit", 1, Rule("DG-C23", "block", None, "AUDIT_BLOCK", "audit blocked"))
_row("exec-critic", "audit", 2, Rule("DG-C23", "error", None, "E_USAGE", "audit usage error"))
_row("exec-critic", "audit", 3, Rule("DG-C23", "error", None, "E_INTERNAL", "audit internal error"))
_row("exec-critic", "audit", 5, Rule("DG-C23", "human", None, "V_BASE_MISMATCH", "base changed"))
_row("exec-critic", "audit", 6, Rule("DG-C23", "warn", "warn", "Q_INCONCLUSIVE", "audit inconclusive"))
_row("exec-critic", "audit", 7, Rule("DG-C23", "block", None, "V_INTEGRITY", "frozen integrity"))
_row("exec-critic", "audit", 8, Rule("DG-C23", "block", None, "E_STATE_TAMPERED", "state tampered"))
_row("exec-critic", "audit", 9, Rule("DG-C23", "warn", "warn", "E_ENVIRONMENT", "environment problem"))

# --- merge-gate: 6행 -----------------------------------------------------
_row("merge-gate", "check", 0, Rule("DG-C30", "pass", None, None, "merge-gate PASS"))
_row("merge-gate", "check", 10, Rule("DG-C30", "warn", None, "MG_WARN", "merge-gate WARN"))
_row("merge-gate", "check", 20, Rule("DG-C30", "block", None, "MG_BLOCK", "merge-gate BLOCK"))
_row("merge-gate", "check", 2, Rule("DG-C30", "error", None, "MG_CONFIG", "merge-gate config error"))
_row("merge-gate", "check", 3, Rule("DG-C30", "error", None, "MG_GIT", "merge-gate git/OS error"))
_row("merge-gate", "check", 124, Rule("DG-C30", "error", None, "MG_TIMEOUT", "merge-gate timed out"))

# --- 세부 코드: 9행 ------------------------------------------------------
DETAIL: dict = {}


def _detail(tool, call, code, exit_code, rule):
    DETAIL[(tool, call, exit_code, code)] = rule


_detail("exec-critic", "verify", "E_NOT_FROZEN", 2, Rule("DG-C20", "warn", "warn", "E_NOT_FROZEN",
                                                        "not frozen yet"))
_detail("exec-critic", "audit", "E_NOT_FROZEN", 2, Rule("DG-C20", "warn", "warn", "E_NOT_FROZEN",
                                                       "no frozen mirror"))
_detail("exec-critic", "verify", "V_BASE_MISMATCH", 5, Rule("DG-C24", "human", None, "V_BASE_MISMATCH",
                                                           "base changed — requalify"))
_detail("exec-critic", "audit", "V_BASE_MISMATCH", 5, Rule("DG-C23", "human", None, "V_BASE_MISMATCH",
                                                          "base changed — requalify"))
_detail("exec-critic", "qualify", "Q_BASE_PASS", 5, Rule("DG-C22", "block", None, "Q_BASE_PASS",
                                                        "weak test: passes on base too"))
_detail("exec-critic", "qualify", "Q_FLAKY", 5, Rule("DG-C22", "block", None, "Q_FLAKY",
                                                    "flaky frozen test"))
_detail("exec-critic", "verify", "V_OUT_OF_SCOPE", 7, Rule("DG-C24", "block", None, "V_OUT_OF_SCOPE",
                                                          "edit outside editable_paths"))
_detail("exec-critic", "verify", "E_ANCHOR_MISMATCH", 8, Rule("DG-C24", "block", None,
                                                             "E_ANCHOR_MISMATCH", "ledger anchor mismatch"))
_detail("exec-critic", "audit", "E_BUNDLE_TAMPERED", 8, Rule("DG-C23", "block", None, "E_BUNDLE_TAMPERED",
                                                            "frozen mirror tampered"))

#: 번역표 전체 행 수(테스트가 상수와 대조한다).
EXPECTED_ROWS = 52


def rows() -> int:
    return len(TABLE) + len(DETAIL)


#: py-codegraph `status --strict` 문제 코드 중 "기존 순환"뿐인 경우(§5.3 (a)).
INFORMATIONAL_STATUS = frozenset({"S_CYCLE_HARD", "W_CYCLE_PACKAGE_INIT"})


def classify_status(problems) -> tuple[str, str]:
    """`status --strict --json`의 problems → (status, detail).

    `S_STALE_*` 같은 error는 BLOCK, 순환·경고만이면 pass다. `status --strict`는
    기존 순환에도 1을 내므로 그대로 쓰면 모든 기존 순환이 BLOCK이 된다(README 14행).
    """
    if not problems:
        return "pass", "index fresh"
    codes = []
    severity_error = []
    for problem in problems:
        if not isinstance(problem, dict):
            continue
        code = str(problem.get("code") or "")
        codes.append(code)
        severity = str(problem.get("severity") or "error")
        if severity != "warning" and code not in INFORMATIONAL_STATUS:
            severity_error.append(code)
    if severity_error:
        return "block", "index problems: " + ", ".join(sorted(set(severity_error))[:6])
    return "pass", "index fresh (informational: %s)" % (", ".join(sorted(set(codes))[:4]) or "none")


def _payload_code(payload) -> str | None:
    if not isinstance(payload, dict):
        return None
    code = payload.get("code")
    if isinstance(code, str) and code:
        return code
    error = payload.get("error")
    if isinstance(error, dict) and isinstance(error.get("code"), str):
        return error["code"]
    return None


def check_for(tool: str, call: str) -> str:
    return CALL_CHECK.get((tool, call), "DG-C90")


def translate(tool: str, call: str, exit_code: int, payload=None, *, detail: str = "") -> list[Check]:
    """도구 호출 하나를 체크 목록으로 옮긴다(표에 없으면 error, J4)."""
    code = _payload_code(payload)
    rule = None
    if code:
        rule = DETAIL.get((tool, call, int(exit_code), code))
    if rule is None:
        rule = TABLE.get((tool, call, int(exit_code)))
    if rule is None:
        return [
            Check(
                id=check_for(tool, call),
                tool=tool,
                status="error",
                code="DG-X%d" % int(exit_code),
                detail=(detail or "%s %s exit %d (표에 없는 조합)" % (tool, call, int(exit_code))),
            )
        ]
    return [
        Check(
            id=rule.check,
            tool=tool,
            status=rule.status,
            code=code or rule.code,
            detail=detail or rule.detail,
            cap=rule.cap,
        )
    ]


def unlisted(tool: str, call: str, exit_code: int, payload=None) -> bool:
    code = _payload_code(payload)
    if code and (tool, call, int(exit_code), code) in DETAIL:
        return False
    return (tool, call, int(exit_code)) not in TABLE
