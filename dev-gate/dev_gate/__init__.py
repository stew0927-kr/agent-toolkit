"""dev-gate — 동결-격리 개발 루프 게이트 (표준 라이브러리만).

`py-codegraph`·`exec-critic`·`merge-gate`의 판정을 하나로 합치는 어댑터.
하위 도구는 항상 서브프로세스로 부르고, import하지 않는다(§2.4).
"""

from __future__ import annotations

__version__ = "0.1.0"
__all__ = ["__version__", "check", "CheckResult"]


class CheckResult:
    """`check()`가 돌려주는 결과(판정·종료 코드·리포트 페이로드)."""

    __slots__ = ("verdict", "exit_code", "payload")

    def __init__(self, verdict: str, exit_code: int, payload: dict) -> None:
        self.verdict = verdict
        self.exit_code = exit_code
        self.payload = payload

    def __repr__(self) -> str:  # pragma: no cover - 디버그용
        return "CheckResult(%r, %d)" % (self.verdict, self.exit_code)


def check(**kwargs):
    """`dev_gate.cli`의 check 경로를 라이브러리로 부른다(CLI와 같은 함수)."""
    from .collect import run_check

    return run_check(**kwargs)
