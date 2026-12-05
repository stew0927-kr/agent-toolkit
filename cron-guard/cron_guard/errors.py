"""cron-guard 예외 계층.

CLI는 이 계층만 보고 종료 코드를 정한다.
- ConfigError / NotFoundError / StateError → 설정·사용법 오류(2)
- 그 밖의 예외 → 내부 오류(3)
"""

from __future__ import annotations


class CronGuardError(Exception):
    """cron-guard가 의도적으로 내는 모든 오류의 뿌리."""


class ConfigError(CronGuardError):
    """설정 파일·인자·before.json이 잘못됨."""


class NotFoundError(CronGuardError):
    """job·run·plan·item이 없음."""


class JobExistsError(CronGuardError):
    """같은 job_id(또는 migrated_from)가 이미 등록됨."""


class StateError(CronGuardError):
    """허용되지 않는 상태 전이(이미 끝난 run을 다시 끝내는 등)."""


class SendError(CronGuardError):
    """아웃박스 발송 실패(재시도 대상)."""
