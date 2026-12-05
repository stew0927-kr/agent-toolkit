"""예외 계층.

CLI 종료 코드와 분리해 두어, 라이브러리 사용자가 메시지만 보고 판단할 수 있게 한다.
"""

from __future__ import annotations


class AgentHooksError(Exception):
    """모든 오류의 뿌리."""


class ConfigError(AgentHooksError):
    """설정·인자 문제 → 종료 코드 2."""


class StateError(AgentHooksError):
    """상태 파일 접근 실패."""


class InstallError(AgentHooksError):
    """설치·제거 실패 → 종료 코드 2."""


class HookInputError(AgentHooksError):
    """훅 입력 stdin이 계약과 다름."""
