"""오류 코드 단일 표와 종료 코드. 모듈은 종료 코드 상수를 새로 정의하지 않는다."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

EXIT_OK = 0
EXIT_WARN = 1
EXIT_BLOCK = 2
EXIT_USAGE = 3
EXIT_UNAVAILABLE = 4
EXIT_INTEGRITY = 5
EXIT_INTERNAL = 6
EXIT_SIGINT = 130


@dataclass(frozen=True)
class ErrorSpec:
    exit_code: int
    template: str
    hint: str = ""


_U = EXIT_USAGE
_E = EXIT_USAGE
_G = EXIT_BLOCK
_D = EXIT_INTEGRITY
_X = EXIT_INTERNAL

ERROR_TABLE: Mapping[str, ErrorSpec] = {
    # ── 사용법 U (exit 3) ──────────────────────────────────────────
    "CFB-U001": ErrorSpec(_U, "사용법 오류: {detail}", "--help를 확인하세요"),
    "CFB-U002": ErrorSpec(_U, "함께 쓸 수 없는 옵션입니다: {detail}", "옵션을 분리하세요"),
    "CFB-U003": ErrorSpec(_U, "알 수 없는 명령입니다: {detail}", "--help를 확인하세요"),
    "CFB-U004": ErrorSpec(_U, "필수 옵션이 없습니다: {detail}", "--help를 확인하세요"),
    "CFB-U005": ErrorSpec(_U, "옵션 값이 올바르지 않습니다: {detail}", "값 형식을 확인하세요"),
    "CFB-U006": ErrorSpec(_U, "`--as`는 collected 또는 failed만 됩니다: {detail}", "`--as failed`로 닫으세요"),
    "CFB-U007": ErrorSpec(_U, "`--from-file`과 `--fetch`는 함께 쓸 수 없습니다", "하나만 고르세요"),
    "CFB-U008": ErrorSpec(_U, "숫자 범위를 벗어났습니다: {detail}", "허용 범위를 확인하세요"),
    "CFB-U009": ErrorSpec(_U, "`--reason`이 필요합니다(8자 이상): {detail}", "왜 필요한지 한 줄로 적으세요"),
    "CFB-U010": ErrorSpec(_U, "이 명령·모드에 쓸 수 없는 옵션입니다: {detail}", "옵션을 빼세요"),
    "CFB-U011": ErrorSpec(_U, "지원하지 않는 단위·형식입니다: {detail}", "`7d`·`30d`·ISO-8601만 됩니다"),
    "CFB-U012": ErrorSpec(_U, "중단되었습니다", "다시 실행하세요(부분 상태는 원장에 남았습니다)"),
    # ── 입력·설정 E (exit 3) ──────────────────────────────────────
    "CFB-E101": ErrorSpec(_E, "파일이 없습니다: {detail}", "경로를 확인하세요"),
    "CFB-E102": ErrorSpec(_E, "TOML을 해석할 수 없습니다: {detail}", "지원 문법은 PLAN §4를 보세요"),
    "CFB-E103": ErrorSpec(_E, "지원하지 않는 설정 키입니다: {detail}", "화이트리스트(§3.1)를 확인하세요"),
    "CFB-E104": ErrorSpec(_E, "설정 값 타입·형식 오류: {detail}", "§3.1 키 표를 보세요"),
    "CFB-E105": ErrorSpec(_E, "필수 설정이 없습니다: {detail}", "예시는 examples/bridge.toml"),
    "CFB-E106": ErrorSpec(_E, "저장소가 없거나 디렉터리가 아닙니다: {detail}", "`[repo].path`를 확인하세요"),
    "CFB-E107": ErrorSpec(_E, "저장소 경로가 링크/정션입니다: {detail}", "실제 경로를 쓰세요"),
    "CFB-E108": ErrorSpec(_E, "저장소 HEAD를 해석할 수 없거나 작업과 다릅니다: {detail}",
                          "git rev-parse HEAD로 확인하거나 plan을 다시 하세요"),
    "CFB-E109": ErrorSpec(_E, "설정 값이 허용 범위를 벗어났습니다: {detail}", "§3.1 표를 보세요"),
    "CFB-E110": ErrorSpec(_E, "경로가 너무 깁니다: {detail}", "더 짧은 경로를 쓰세요"),
    "CFB-E111": ErrorSpec(_E, "크기 상한을 넘었습니다: {detail}", "프롬프트·파일을 줄이세요"),
    "CFB-E112": ErrorSpec(_E, "인코딩을 해석할 수 없습니다: {detail}", "UTF-8로 저장하세요"),
    "CFB-E113": ErrorSpec(_E, "JSON을 해석할 수 없습니다(중복 키·NaN 포함): {detail}", "파일을 확인하세요"),
    "CFB-E114": ErrorSpec(_E, "작업 JSON 계약 위반: {detail}", "examples/task.example.json"),
    "CFB-E115": ErrorSpec(_E, "task_id 형식 오류: {detail}", "^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$"),
    "CFB-E116": ErrorSpec(_E, "수용 기준이 올바르지 않습니다: {detail}", "5종 kind와 필드 규칙(§3.2)"),
    "CFB-E117": ErrorSpec(_E, "금지 태그가 올바르지 않습니다: {detail}", "pay/send/delete/sign만 됩니다"),
    "CFB-E118": ErrorSpec(_E, "증거·종결 계약 위반: {detail}", "증거 없이 성공으로 닫을 수 없습니다"),
    "CFB-E119": ErrorSpec(_E, "링크/정션 경로는 쓸 수 없습니다: {detail}", "실제 경로를 쓰세요"),
    "CFB-E120": ErrorSpec(_E, "금액 소수 자리가 너무 많습니다: {detail}", "microUSD로 정확히 표현되는 금액만"),
    "CFB-E121": ErrorSpec(_E, "금액이 범위를 벗어났습니다: {detail}", "0 이상 1,000,000 USD 이하"),
    "CFB-E122": ErrorSpec(_E, "파일 시스템 오류: {detail}", "경로·권한을 확인하세요"),
    "CFB-E123": ErrorSpec(_E, "경로가 허용된 루트 밖으로 나갑니다: {detail}", "루트 안 경로를 쓰세요"),
    "CFB-E124": ErrorSpec(_E, "시각 형식을 해석할 수 없습니다: {detail}",
                          "YYYY-MM-DDTHH:MM:SS.mmmZ(UTC)만 됩니다"),
    # ── 게이트 G (exit 2) ─────────────────────────────────────────
    "CFB-G001": ErrorSpec(_G, "예산 게이트를 쓸 수 없습니다(fail-closed): {detail}",
                          "budgetctl 설치·[budget] 확인"),
    "CFB-G002": ErrorSpec(_G, "예산이 거절했습니다: {detail}", "budgetctl status로 한도 확인"),
    "CFB-G003": ErrorSpec(_G, "비용 상한이 설정 상한을 넘습니다: {detail}",
                          "max_cost_usd를 낮추거나 hard_cap_usd를 올리세요"),
    "CFB-G004": ErrorSpec(_G, "킬 스위치가 켜져 있습니다: {detail}", "budgetctl unkill"),
    "CFB-G005": ErrorSpec(_G, "쿨다운 중입니다: {detail}", "잠시 뒤 다시"),
    "CFB-G006": ErrorSpec(_G, "금지 태그 작업입니다. 승인 해시가 필요합니다: {detail}",
                          "cfb approve --task … --reason …"),
    "CFB-G007": ErrorSpec(_G, "승인 해시가 유효하지 않습니다: {detail}",
                          "만료·재사용·내용 변경을 확인하세요"),
    "CFB-G008": ErrorSpec(_G, "research preview 실행에는 --allow-preview가 필요합니다", "동의하면 플래그를 붙이세요"),
    "CFB-G009": ErrorSpec(_G, "작업 시간당 상한(또는 서버 429)을 넘었습니다: {detail}",
                          "[limits].per_task_per_hour"),
    "CFB-G010": ErrorSpec(_G, "계정 시간당 상한을 넘었습니다: {detail}", "[limits].per_account_per_hour"),
    "CFB-G011": ErrorSpec(_G, "같은 작업이 이미 진행/완료되었습니다(멱등키): {detail}",
                          "결과를 확인하거나 --again --reason(unconfirmed는 불가)"),
    "CFB-G012": ErrorSpec(_G, "클라우드 자격증명이 없습니다: {detail}",
                          "token_env가 가리키는 환경변수를 설정하세요"),
    "CFB-G013": ErrorSpec(_G, "클라우드 모드 설정이 없습니다: {detail}", "routine_id·base_url"),
    "CFB-G014": ErrorSpec(_G, "실행 일지(run-journal)가 거절했습니다: {detail}", "이전 실행 기록을 확인하세요"),
    "CFB-G015": ErrorSpec(_G, "로컬 실행기를 찾을 수 없습니다(호출 전 판정): {detail}",
                          "[executor.local].command 경로·PATH"),
    "CFB-G016": ErrorSpec(_G, "예산 선행조건이 맞지 않습니다: {detail}",
                          "budgetctl price list·budget.model·TTL(1~86400)"),
    # ── 원장 D ───────────────────────────────────────────────────
    "CFB-D001": ErrorSpec(EXIT_INTEGRITY, "원장이 없습니다: {detail}", "cfb init"),
    "CFB-D002": ErrorSpec(EXIT_INTEGRITY, "원장 스키마가 미래 버전입니다: {detail}", "최신 도구를 쓰세요"),
    "CFB-D003": ErrorSpec(EXIT_INTEGRITY, "이 도구의 원장이 아닙니다: {detail}", "다른 [ledger].dir"),
    "CFB-D004": ErrorSpec(EXIT_INTEGRITY, "감사 체인이 손상되었습니다: {detail}", "백업·doctor"),
    "CFB-D005": ErrorSpec(EXIT_UNAVAILABLE, "DB 잠금·사용 오류: {detail}", "재시도"),
    "CFB-D006": ErrorSpec(EXIT_INTEGRITY, "WAL을 지원하지 않는 파일 시스템입니다: {detail}",
                          "로컬 디스크로 옮기세요"),
    "CFB-D007": ErrorSpec(EXIT_INTEGRITY, "원장의 루트가 설정과 다릅니다: {detail}", "새 원장을 만드세요"),
    "CFB-D008": ErrorSpec(EXIT_INTEGRITY, "원장이 손상되었습니다: {detail}", "백업 복원"),
    "CFB-D009": ErrorSpec(EXIT_INTEGRITY, "체인 버전이 달라 검증할 수 없습니다: {detail}", "도구 버전 확인"),
    "CFB-D010": ErrorSpec(EXIT_INTEGRITY, "허용되지 않는 상태 전이입니다: {detail}", "현재 상태를 확인하세요"),
    "CFB-D011": ErrorSpec(EXIT_INTEGRITY, "시도를 찾을 수 없습니다: {detail}", "cfb status"),
    "CFB-D012": ErrorSpec(EXIT_INTEGRITY, "append-only 표를 수정하려 했습니다: {detail}",
                          "이 도구의 정상 경로가 아닙니다"),
    "CFB-D013": ErrorSpec(EXIT_INTEGRITY, "원장 제약·불변식 위반(코드 버그 신호): {detail}",
                          "--verbose로 재현하고 이슈로 남기세요"),
    # ── 실행기·내부 X ────────────────────────────────────────────
    "CFB-X001": ErrorSpec(EXIT_INTERNAL, "내부 오류: {detail}", "--verbose"),
    "CFB-X002": ErrorSpec(EXIT_UNAVAILABLE, "실행기를 찾을 수 없습니다: {detail}", "[executor.local].command"),
    "CFB-X003": ErrorSpec(EXIT_WARN, "실행기가 시간 안에 끝나지 않았습니다: {detail}", "timeout_sec"),
    "CFB-X004": ErrorSpec(EXIT_WARN, "실행기가 비정상 종료했습니다(신호): {detail}", "캡처 로그 확인"),
    "CFB-X005": ErrorSpec(EXIT_WARN, "headless JSON 결과를 찾지 못했습니다: {detail}",
                          "--output-format json 확인"),
    "CFB-X006": ErrorSpec(EXIT_UNAVAILABLE, "네트워크 오류: {detail}", "연결·프록시 확인"),
    "CFB-X007": ErrorSpec(EXIT_BLOCK, "서버가 요청을 거절했습니다: {detail}", "본문·자격증명 확인"),
    "CFB-X008": ErrorSpec(EXIT_WARN, "서버 오류(5xx): {detail}", "재실행 금지 — reconcile"),
    "CFB-X009": ErrorSpec(EXIT_WARN, "응답 계약 위반: {detail}", "§0.7 가정(A1/A2) 확인"),
    "CFB-X010": ErrorSpec(EXIT_UNAVAILABLE, "리다이렉트·평문 전송을 거부했습니다: {detail}", "base_url 확인"),
    "CFB-X011": ErrorSpec(EXIT_WARN, "응답이 상한을 넘었습니다: {detail}", "서버 응답 확인"),
    "CFB-X012": ErrorSpec(EXIT_INTERNAL, "증거·캡처 파일을 쓸 수 없습니다: {detail}", "디스크·권한"),
    "CFB-X013": ErrorSpec(EXIT_INTERNAL, "리다크션 후에도 비밀값·제어문자가 남아 기록을 거부했습니다: {detail}",
                          "걸린 패턴 이름·위치만 보고됩니다(값은 로그에 없습니다)"),
}

# 경고 37개 (거절 아님). 코드 → 뜻.
WARNINGS: Mapping[str, str] = {
    "CFB-W001": "저장소가 dirty다(allow_dirty=false여도 진행)",
    "CFB-W002": "금지 태그 어휘가 프롬프트에 있는데 선언되지 않았다",
    "CFB-W003": "비용을 알 수 없어 추정으로 정산했다",
    "CFB-W004": "클라우드 세션 ID/URL을 응답에서 찾지 못했다(가정 A1)",
    "CFB-W005": "예산 정산/무효가 실패했다(재시도 대상)",
    "CFB-W006": "승인이 24시간 안에 만료된다",
    "CFB-W007": "시간당 상한의 90%에 도달했다",
    "CFB-W008": "수용 기준 중 수동 항목이 있다",
    "CFB-W009": "체인 검증이 부분적이다(limit)",
    "CFB-W010": "프롬프트가 잘렸다(발생하면 안 됨 — 계약 위반 신호)",
    "CFB-W011": "늦은 수집(미확인 → 종결)",
    "CFB-W012": "같은 내용을 다른 모드에서 이미 실행했다",
    "CFB-W013": "--again으로 재실행했다(이중 지출 가능)",
    "CFB-W014": "자식 프로세스가 남아 있을 수 있다(트리 종료 실패)",
    "CFB-W015": "서버가 Retry-After를 줬다",
    "CFB-W016": "시계 역행을 감지해 창을 now 기준으로 다시 계산했다",
    "CFB-W017": "저장소 HEAD를 해석하지 못했다",
    "CFB-W018": "비용 반올림이 일어났다(소수 7자리 이상)",
    "CFB-W019": "프로세스가 신호로 종료됐다",
    "CFB-W020": "마지막 JSON이 결과 타입이 아니다",
    "CFB-W021": "시도를 미확인으로 전이했다",
    "CFB-W022": "체인 앵커가 뒤처져 있다",
    "CFB-W023": "클라우드 토큰 환경변수가 없다(plan에서만)",
    "CFB-W024": "금지 태그가 없는데 승인 해시를 줬다",
    "CFB-W025": "비용 없음 + 추정 정산 꺼짐 → 0으로 정산했다",
    "CFB-W026": "budgetctl을 쓸 수 없어 예산 예행을 건너뛰었다(plan)",
    "CFB-W027": "체인 앵커를 쓰지 못했다",
    "CFB-W028": "실행 일지의 입력이 달라 새 step으로 진행했다",
    "CFB-W029": "실행 일지 연동에 실패했다(진행은 계속)",
    "CFB-W030": "캡처가 상한을 넘어 잘렸다",
    "CFB-W031": "task.json이 원장 스냅샷과 다르다(판정은 스냅샷 기준)",
    "CFB-W032": "수용 기준 grep이 시간 예산을 넘어 멈췄다(unverified)",
    "CFB-W033": "latest.json을 증거 파일 없이 원장 필드만으로 재구성했다",
    "CFB-W034": "executor.local.model을 설정했지만 실행기가 --model을 지원하지 않는다(가정 A7)",
    "CFB-W035": "budget.model이 단가표에 없다(plan 예행 — fire는 G016)",
    "CFB-W036": "plan 예행에서 킬 스위치·쿨다운을 발견했다(fire는 G004/G005)",
    "CFB-W037": "budgetctl이 살아 있는 같은 예약을 돌려줬다(멱등 적중)",
}


class CfbError(Exception):
    """브리지의 모든 예상 실패. code로 표를 찾는다."""

    code: str = "CFB-X001"

    def __init__(self, code: str | None = None, detail: str = "",
                 hint: str | None = None) -> None:
        self.code = code or type(self).code
        self.detail = detail
        spec = ERROR_TABLE.get(self.code)
        if spec is None:
            spec = ErrorSpec(EXIT_INTERNAL, "내부 오류({code}): {detail}", "--verbose")
        try:
            self.message = spec.template.format(detail=detail, code=self.code)
        except (KeyError, IndexError):
            self.message = spec.template
        self.hint = spec.hint if hint is None else hint
        self.exit_code = spec.exit_code
        super().__init__(self.message)

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "hint": self.hint}

    def __str__(self) -> str:
        return self.message


class UsageError(CfbError):
    code = "CFB-U001"


class InputError(CfbError):
    code = "CFB-E101"


class GateError(CfbError):
    code = "CFB-G001"


class LedgerError(CfbError):
    code = "CFB-D001"


class ExecutorError(CfbError):
    code = "CFB-X001"


class InternalError(CfbError):
    code = "CFB-X001"


def exit_for(value: str | CfbError | None) -> int:
    """코드 → 종료 코드. 표에 없으면 G는 2(거절), 그 밖은 6(내부)."""
    if value is None:
        return EXIT_OK
    if isinstance(value, CfbError):
        spec = ERROR_TABLE.get(value.code)
        return value.exit_code if spec is not None else value.exit_code
    spec = ERROR_TABLE.get(value)
    if spec is not None:
        return spec.exit_code
    if value.startswith("CFB-G"):
        return EXIT_BLOCK
    return EXIT_INTERNAL
