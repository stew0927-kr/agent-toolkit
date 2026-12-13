"""오류 코드·경고 코드·예외 계층 (`docs/PLAN.md` §11).

이 모듈은 정책도 DB도 모른다. 코드 한 곳에서 종료 코드가 나온다.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass


class ExitCode(enum.IntEnum):
    """CLI 종료 코드(§11.1·§9.5)."""

    OK = 0
    USAGE = 1
    INTERNAL = 2
    HOLD = 3
    FAIL_CLOSED = 4
    STORE = 5
    INTEGRITY = 6
    SELFTEST = 7
    INTERRUPTED = 130


@dataclass(frozen=True, slots=True)
class ErrorSpec:
    code: str
    message: str
    hint: str | None
    exit_code: int


def _spec(code: str, message: str, hint: str | None, exit_code: int) -> ErrorSpec:
    return ErrorSpec(code=code, message=message, hint=hint, exit_code=int(exit_code))


_SPECS: tuple[ErrorSpec, ...] = (
    # --- E1xx 사용법 ---------------------------------------------------
    _spec("QPG-E101", "사용법 오류: {detail}", "--help를 확인하세요", ExitCode.USAGE),
    _spec("QPG-E102", "알 수 없는 명령입니다: {detail}",
          "init/snapshot/burn/plan/check/freeze/unfreeze/report/doctor/selftest", ExitCode.USAGE),
    _spec("QPG-E103", "필수 옵션이 없습니다: {detail}", "--pool·--reason 등", ExitCode.USAGE),
    _spec("QPG-E104", "함께 쓸 수 없는 옵션입니다: {detail}", "옵션을 분리하세요", ExitCode.USAGE),
    _spec("QPG-E105", "옵션 값이 올바르지 않습니다: {detail}", "값 형식을 확인하세요", ExitCode.USAGE),
    _spec("QPG-E106", "숫자 범위를 벗어났습니다: {detail}", "허용 범위를 확인하세요", ExitCode.USAGE),
    _spec("QPG-E107", "--reason이 필요합니다({n}자 이상): {detail}", "왜 동결/해제하는지 한 줄로",
          ExitCode.USAGE),
    _spec("QPG-E108", "--minutes와 --until은 함께 쓸 수 없습니다", "하나만 고르세요", ExitCode.USAGE),
    _spec("QPG-E109", "지원하지 않는 --format/--since입니다: {detail}", "md·json, 7d·24h·ISO",
          ExitCode.USAGE),
    _spec("QPG-E110", "길이 상한을 넘었습니다: {detail}", "--note 200자, scope 8,000자", ExitCode.USAGE),
    _spec("QPG-E111", "알 수 없는 풀입니다: {detail}",
          "cc-interactive·cc-headless·duet-brief·duet-routine", ExitCode.USAGE),
    _spec("QPG-E112", "--est-ppm과 --est-pct는 함께 쓸 수 없습니다", "하나만", ExitCode.USAGE),
    _spec("QPG-E113", "창 값이 하나도 없습니다", "--weekly 또는 --session이 필요합니다", ExitCode.USAGE),
    _spec("QPG-E114", "수동 값과 --ingest를 함께 쓸 수 없습니다", "모드를 하나만", ExitCode.USAGE),
    _spec("QPG-E115", "알 수 없는 --ingest 소스입니다: {detail}",
          "budgetctl·headless·prefix-guard·cron-guard", ExitCode.USAGE),
    _spec("QPG-E116", "--list는 다른 모드와 함께 쓸 수 없습니다", "snapshot --list만", ExitCode.USAGE),
    _spec("QPG-E120", "정수는 받지 않습니다(단위 불명): {detail}",
          '비율은 "42.5"(%), ppm은 --weekly-ppm 425000', ExitCode.USAGE),
    _spec("QPG-E121", "float은 받지 않습니다: {detail}", "문자열 또는 Decimal로 주세요", ExitCode.USAGE),
    # --- E2xx 설정 -----------------------------------------------------
    _spec("QPG-E201", "설정 파일이 없습니다: {detail}", "--config 경로 확인", ExitCode.USAGE),
    _spec("QPG-E202", "설정 JSON을 해석할 수 없습니다: {detail}", "examples/qpg.example.json",
          ExitCode.USAGE),
    _spec("QPG-E203", "지원하지 않는 설정 키입니다: {detail}", "PLAN.md §2.3.1 표", ExitCode.USAGE),
    _spec("QPG-E204", "설정 값 타입 오류: {detail}", "숫자는 정수, true/false만", ExitCode.USAGE),
    _spec("QPG-E205", "설정 값이 범위를 벗어났습니다: {detail}", "PLAN.md §2.3.1 표", ExitCode.USAGE),
    _spec("QPG-E206", "quota.weekly_nano 없이 비용→ppm 환산을 요청했습니다",
          "quota.weekly_nano를 설정하거나 비용을 쓰지 마세요", ExitCode.USAGE),
    _spec("QPG-E207", "routine의 tool·pool 조합이 잘못되었습니다: {detail}",
          "duet*←duet/cron-guard, cc-*←cc-headless/cron-guard/manual", ExitCode.USAGE),
    _spec("QPG-E208", "routine 정의 오류: {detail}", "id 중복·job_id 누락 확인", ExitCode.USAGE),
    _spec("QPG-E209", "임계값 순서가 잘못되었습니다: {detail}", "guarded ≥ tight ≥ critical",
          ExitCode.USAGE),
    _spec("QPG-E210", "가중치 합이 100%를 넘습니다: {detail}", "pools.*.weight_ppm 합 ≤ 1,000,000",
          ExitCode.USAGE),
    _spec("QPG-E211", "알 수 없는 시간대입니다: {detail}", "display_tz·utc_offset_minutes",
          ExitCode.USAGE),
    _spec("QPG-E212", "경로가 허용 루트 밖입니다: {detail}", "원장·설정과 같은 트리 안", ExitCode.USAGE),
    _spec("QPG-E213", "지원하지 않는 설정 버전입니다: {detail}", '"version": 1', ExitCode.USAGE),
    _spec("QPG-E214", "풀 priority가 중복입니다: {detail}", "4풀이 서로 다른 1..4", ExitCode.USAGE),
    _spec("QPG-E215", "reserve_ppm은 cc-interactive에만 설정할 수 있습니다: {detail}", "다른 풀은 0",
          ExitCode.USAGE),
    # --- E3xx 입력 -----------------------------------------------------
    _spec("QPG-E301", "퍼센트 형식이 올바르지 않습니다: {detail}", "42.5처럼 소수 4자리까지",
          ExitCode.USAGE),
    _spec("QPG-E302", "퍼센트가 범위를 벗어났습니다: {detail}", "0..100", ExitCode.USAGE),
    _spec("QPG-E303", "소수 자릿수가 너무 많습니다: {detail}", "%는 4자리, USD는 6자리",
          ExitCode.USAGE),
    _spec("QPG-E304", "ppm 값이 범위를 벗어났습니다: {detail}", "0..1,000,000", ExitCode.USAGE),
    _spec("QPG-E305", "USD 금액이 올바르지 않습니다: {detail}", "0..1,000,000", ExitCode.USAGE),
    _spec("QPG-E306", "시각 형식을 해석할 수 없습니다: {detail}", "ISO8601 또는 epoch 초",
          ExitCode.USAGE),
    _spec("QPG-E307", "시각이 1일 넘게 미래입니다: {detail}", "--at 확인", ExitCode.USAGE),
    _spec("QPG-E308", "수집 경로가 없습니다: {detail}", "--path 확인", ExitCode.FAIL_CLOSED),
    _spec("QPG-E309", "수집 경로가 디렉터리이거나 정규 파일이 아닙니다: {detail}",
          "headless만 디렉터리 허용",
          ExitCode.FAIL_CLOSED),
    _spec("QPG-E310", "수집 파일이 상한(64MiB)을 넘습니다: {detail}", "파일을 나누세요",
          ExitCode.FAIL_CLOSED),
    _spec("QPG-E311", "심링크 경로는 쓸 수 없습니다: {detail}", "실제 경로를 쓰세요",
          ExitCode.FAIL_CLOSED),
    _spec("QPG-E312", "인코딩을 해석할 수 없습니다: {detail}", "UTF-8로 저장", ExitCode.FAIL_CLOSED),
    _spec("QPG-E313", "SQLite DB가 아닙니다: {detail}", "파일 확인", ExitCode.FAIL_CLOSED),
    _spec("QPG-E314", "budgetctl DB 신원이 다릅니다: {detail}", "application_id 확인",
          ExitCode.FAIL_CLOSED),
    _spec("QPG-E315", "budgetctl 표·열이 없습니다: {detail}", "table·스키마 버전", ExitCode.FAIL_CLOSED),
    _spec("QPG-E316", "headless JSON에서 total_cost_usd를 하나도 찾지 못했습니다: {detail}",
          "claude -p --output-format json 출력인지", ExitCode.FAIL_CLOSED),
    _spec("QPG-E318", "prefix-guard 감사 손상 줄이 한도(10)를 넘었습니다: {detail}", "파일 확인",
          ExitCode.FAIL_CLOSED),
    _spec("QPG-E321", "수집 skip 비율이 상한을 넘어 전부 롤백했습니다: {detail}",
          "max_skip_ratio_ppm·입력 확인", ExitCode.FAIL_CLOSED),
    _spec("QPG-E322", "--note에 제어문자가 있습니다", "눈에 보이는 문자만", ExitCode.USAGE),
    _spec("QPG-E323", "경로·source_ref가 너무 깁니다: {detail}", "1024자 이하", ExitCode.USAGE),
    # --- E4xx 정책 -----------------------------------------------------
    _spec("QPG-E401", "주간 스냅샷이 없습니다", "snapshot --weekly ...", ExitCode.FAIL_CLOSED),
    _spec("QPG-E402", "주간 스냅샷이 오래되었습니다: {detail}",
          "새 스냅샷 또는 check --allow-stale", ExitCode.FAIL_CLOSED),
    _spec("QPG-E405", "소모율을 계산할 스냅샷 쌍이 없습니다: {detail}", "스냅샷을 2개 이상 기록",
          ExitCode.FAIL_CLOSED),
    _spec("QPG-E408", "--horizon-days가 범위를 벗어났습니다: {detail}", "1..14", ExitCode.USAGE),
    _spec("QPG-E409", "est가 범위를 벗어났습니다: {detail}", "0..100,000ppm", ExitCode.USAGE),
    # --- E5xx 저장소 ---------------------------------------------------
    _spec("QPG-E500", "저장소 오류: {detail}", "doctor로 확인", ExitCode.STORE),
    _spec("QPG-E501", "원장 파일이 없습니다: {detail}", "quota-pool-guard init", ExitCode.STORE),
    _spec("QPG-E502", "원장이 잠겨 있습니다: {detail}", "잠시 뒤 다시", ExitCode.STORE),
    _spec("QPG-E503", "다른 DB입니다(application_id 불일치): {detail}", "경로 확인", ExitCode.STORE),
    _spec("QPG-E504", "원장 스키마가 더 새롭습니다: {detail}", "도구 업데이트", ExitCode.STORE),
    _spec("QPG-E505", "원장이 초기화되지 않았습니다: {detail}", "init", ExitCode.STORE),
    _spec("QPG-E506", "원장 파일이 손상되었습니다: {detail}", "백업 복원", ExitCode.STORE),
    _spec("QPG-E507", "원장 경로가 디렉터리입니다: {detail}", "파일 경로", ExitCode.STORE),
    _spec("QPG-E508", "읽기 전용 열기/권한 오류: {detail}", "권한 확인", ExitCode.STORE),
    _spec("QPG-E509", "쓰기에 실패했습니다: {detail}", "디스크·권한", ExitCode.STORE),
    # --- E6xx 무결성 ---------------------------------------------------
    _spec("QPG-E601", "해시 체인이 끊겼습니다: {detail}", "백업 확인", ExitCode.INTEGRITY),
    _spec("QPG-E602", "체인 seq에 구멍이 있습니다: {detail}", "백업 확인", ExitCode.INTEGRITY),
    _spec("QPG-E603", "무결성 위반(정수 오버플로 포함): {detail}", "원장 백업", ExitCode.INTEGRITY),
    _spec("QPG-E604", "append-only 위반이 감지되었습니다: {detail}", "도구 버그 — 보고",
          ExitCode.INTEGRITY),
    _spec("QPG-E605", "만료 없는 홀드가 있습니다: {detail}", "데이터 손상", ExitCode.INTEGRITY),
    _spec("QPG-E606", "같은 홀드의 해제가 중복입니다: {detail}", "unique index 확인",
          ExitCode.INTEGRITY),
    _spec("QPG-E607", "immutability_guard 기록이 없습니다: {detail}", "init 재실행",
          ExitCode.INTEGRITY),
    _spec("QPG-E608", "외래키 위반: {detail}", "PRAGMA foreign_key_check", ExitCode.INTEGRITY),
    _spec("QPG-E609", "doctor FAIL: {detail}", "doctor 출력 확인", ExitCode.INTEGRITY),
    # --- E7xx 내부 -----------------------------------------------------
    _spec("QPG-E701", "selftest 실패: {detail}", "doctor로 상태 확인", ExitCode.SELFTEST),
    _spec("QPG-E702", "내부 불변식 위반: {detail}", "도구 버그 — 보고", ExitCode.INTERNAL),
    _spec("QPG-E703", "예상하지 못한 오류: {detail}", "--verbose로 traceback", ExitCode.INTERNAL),
    _spec("QPG-E704", "중단되었습니다", None, ExitCode.INTERRUPTED),
    _spec("QPG-E705", "데드라인을 넘었습니다: {detail}", "다음 실행으로", ExitCode.INTERNAL),
)

ERROR_TABLE: dict[str, ErrorSpec] = {spec.code: spec for spec in _SPECS}

WARNING_TABLE: dict[str, str] = {
    "QPG-W001": "스냅샷 순서가 뒤바뀌었습니다",
    "QPG-W002": "같은 스냅샷이 이미 있습니다(dedupe)",
    "QPG-W003": "오래된 스냅샷으로 판정했습니다(--allow-stale)",
    "QPG-W004": "세션(5h) 값이 없거나 오래되었습니다",
    "QPG-W005": "기저를 계산할 날이 부족합니다(급증 탐지 생략)",
    "QPG-W006": "풀 사용량을 알 수 없습니다(귀속 없음)",
    "QPG-W007": "비용→ppm 환산을 썼습니다(추정)",
    "QPG-W008": "주간 사용량이 줄었습니다(리셋)",
    "QPG-W009": "세션 사용량이 줄었습니다(리셋)",
    "QPG-W010": "해제 기록 없는 만료 홀드/대상 홀드 없음",
    "QPG-W011": "같은 풀에 이미 유효 홀드가 있습니다",
    "QPG-W012": "이미 해제된 홀드입니다",
    "QPG-W013": "중복 이벤트를 건너뛰었습니다",
    "QPG-W014": "해석할 수 없는 줄을 건너뛰었습니다",
    "QPG-W015": "수집 파일이 비어 있습니다",
    "QPG-W016": "설정 기본값을 적용했습니다",
    "QPG-W017": "시간대 DB가 없어 고정 오프셋을 씁니다",
    "QPG-W018": "스냅샷 시각이 미래입니다(1일 이내)",
    "QPG-W019": "cron-guard 원장에 없는/비활성 job입니다",
    "QPG-W020": "대화형 풀이 최후 보호로 허용되었습니다",
    "QPG-W021": "수집 입력을 건너뛰었습니다(경로 없음·열 수 없음)",
    "QPG-W022": "풀 귀속이 모호합니다(같은 모델이 두 풀)",
}

ERROR_CODES: frozenset[str] = frozenset(ERROR_TABLE)
WARNING_CODES: frozenset[str] = frozenset(WARNING_TABLE)
ALL_CODES: frozenset[str] = ERROR_CODES | WARNING_CODES


def exit_for(code: str, default: int = int(ExitCode.INTERNAL)) -> int:
    spec = ERROR_TABLE.get(code)
    if spec is None:
        return default
    return spec.exit_code


def hint_for(code: str) -> str | None:
    spec = ERROR_TABLE.get(code)
    return None if spec is None else spec.hint


def template_for(code: str) -> str | None:
    spec = ERROR_TABLE.get(code)
    return None if spec is None else spec.message


def _render(template: str, detail: str | None, extra: dict[str, object]) -> str:
    values: dict[str, object] = {"detail": "" if detail is None else detail}
    values.update(extra)
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        return template


class QpgError(Exception):
    """도구의 모든 예외. `code` 하나로 종료 코드가 정해진다(§11.9)."""

    code: str = "QPG-E703"
    exit_code: int = int(ExitCode.INTERNAL)

    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        detail: str | None = None,
        hint: str | None = None,
        **extra: object,
    ) -> None:
        if code is not None:
            self.code = code
        spec = ERROR_TABLE.get(self.code)
        if spec is not None:
            self.exit_code = spec.exit_code
        self.detail = detail
        if message:
            self.message = message
        elif spec is not None:
            self.message = _render(spec.message, detail, extra)
        else:
            self.message = "" if detail is None else detail
        self.hint = hint if hint is not None else hint_for(self.code)
        super().__init__(self.message)

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "message": self.message,
            "hint": self.hint,
            "detail": self.detail,
        }

    def __str__(self) -> str:
        if self.hint:
            return f"{self.code}: {self.message} — {self.hint}"
        return f"{self.code}: {self.message}"


class UsageError(QpgError):
    code = "QPG-E101"
    exit_code = int(ExitCode.USAGE)


class ConfigError(QpgError):
    code = "QPG-E202"
    exit_code = int(ExitCode.USAGE)


class InputError(QpgError):
    code = "QPG-E308"
    exit_code = int(ExitCode.FAIL_CLOSED)


class PolicyError(QpgError):
    code = "QPG-E401"
    exit_code = int(ExitCode.FAIL_CLOSED)


class HoldError(QpgError):
    code = "QPG-E107"
    exit_code = int(ExitCode.USAGE)


class StoreError(QpgError):
    code = "QPG-E500"
    exit_code = int(ExitCode.STORE)


class IntegrityError(QpgError):
    code = "QPG-E603"
    exit_code = int(ExitCode.INTEGRITY)


class SelftestError(QpgError):
    code = "QPG-E701"
    exit_code = int(ExitCode.SELFTEST)
