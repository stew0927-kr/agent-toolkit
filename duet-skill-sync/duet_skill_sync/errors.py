"""오류 코드·경고 코드·종료 코드의 **단일 표** (§11).

다른 모듈은 종료 코드 상수를 두지 않는다. `cli.py`는 `exit_for()`만 쓴다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

EXIT_OK = 0
EXIT_WARN = 1
EXIT_BLOCK = 2
EXIT_USAGE = 3
EXIT_SIGINT = 130


@dataclass(frozen=True)
class ErrorSpec:
    exit_code: int
    template: str
    hint: str = ""


ERROR_TABLE: Mapping[str, ErrorSpec] = {
    # 사용법
    "DSS-U001": ErrorSpec(EXIT_USAGE, "사용법 오류: {detail}", "--help 를 확인하세요"),
    "DSS-U002": ErrorSpec(EXIT_USAGE, "조합할 수 없는 옵션입니다: {detail}",
                          "단위 1개를 지정하거나 옵션을 분리하세요"),
    # 입력
    "DSS-E001": ErrorSpec(EXIT_USAGE, "루트가 없거나 디렉터리가 아닙니다: {detail}", "--root 를 확인하세요"),
    "DSS-E002": ErrorSpec(EXIT_USAGE, "경로가 루트 밖으로 나갑니다: {detail}", "루트 안 경로만 쓰세요"),
    "DSS-E003": ErrorSpec(EXIT_USAGE, "파일 인코딩을 해석하지 못했습니다: {detail}",
                          "--allow-cp949 또는 저장 인코딩을 확인하세요"),
    "DSS-E004": ErrorSpec(EXIT_USAGE, "파일 크기 상한을 넘었습니다: {detail}", "--max-file-bytes 를 올리세요"),
    "DSS-E005": ErrorSpec(EXIT_USAGE, "지원하지 않는 YAML 구성입니다: {detail}", "지원 문법은 README §4 를 보세요"),
    "DSS-E006": ErrorSpec(EXIT_USAGE, "duet.yaml 키·타입 오류: {detail}", "키 화이트리스트와 타입을 확인하세요"),
    "DSS-E007": ErrorSpec(EXIT_USAGE, "SKILL.md frontmatter 오류: {detail}", "frontmatter 형식을 확인하세요"),
    "DSS-E008": ErrorSpec(EXIT_USAGE, "링크·정션 경로는 쓸 수 없습니다: {detail}", "실제 파일 경로를 쓰세요"),
    "DSS-E009": ErrorSpec(EXIT_USAGE, "파일 시스템 오류: {detail}", "경로와 권한을 확인하세요"),
    "DSS-E010": ErrorSpec(EXIT_USAGE, "경로가 너무 깁니다: {detail}", "루트를 짧게 하거나 깊이를 줄이세요"),
    "DSS-E011": ErrorSpec(EXIT_USAGE, "파일이어야 하는 경로가 디렉터리입니다: {detail}", "실제 파일 경로를 쓰세요"),
    "DSS-E012": ErrorSpec(EXIT_USAGE, "인식된 소스가 0개입니다: {detail}",
                          "CLAUDE.md·AGENTS.md·rules/·.claude/skills 를 두세요"),
    "DSS-E013": ErrorSpec(EXIT_USAGE, "이 대상에 필요한 설정이 없습니다: {detail}", "duet.yaml 을 작성하세요"),
    "DSS-E014": ErrorSpec(EXIT_USAGE, "스킬 이름이 중복됩니다: {detail}", "name 을 고유하게 하세요"),
    "DSS-E015": ErrorSpec(EXIT_USAGE, "설정이 없는 스킬·절을 가리킵니다: {detail}", "duet.yaml 을 수정하세요"),
    # 정책·게이트
    "DSS-P001": ErrorSpec(EXIT_BLOCK, "린트 게이트가 막았습니다: {detail}", "lint 결과를 확인하거나 유예하세요"),
    "DSS-P002": ErrorSpec(EXIT_BLOCK, "예산을 넘었습니다: {detail}", "소스를 줄이거나 --max-chars 를 올리세요"),
    "DSS-P003": ErrorSpec(EXIT_BLOCK, "유예할 수 없는 규칙입니다: {detail}", "고치거나 대상에서 빼세요"),
    "DSS-P004": ErrorSpec(EXIT_BLOCK, "본문에 제어문자가 있습니다: {detail}", "--strip-controls 로만 제거할 수 있습니다"),
    "DSS-P005": ErrorSpec(EXIT_BLOCK, "스캔 시간 예산을 넘었습니다: {detail}", "규칙 팩 정규식을 점검하세요"),
    "DSS-P006": ErrorSpec(EXIT_BLOCK, "묶음 디렉터리가 우리 산출물이 아닙니다: {detail}", "다른 --out 을 쓰세요"),
    "DSS-P007": ErrorSpec(EXIT_BLOCK, "중첩 깊이 상한을 넘었습니다: {detail}", "입력을 단순화하세요"),
    # 규칙 팩
    "DSS-V001": ErrorSpec(EXIT_BLOCK, "규칙 팩 스키마 오류: {detail}", "팩을 수정하세요"),
    "DSS-V002": ErrorSpec(EXIT_BLOCK, "규칙·신호 id 오류: {detail}", "팩을 수정하세요"),
    "DSS-V003": ErrorSpec(EXIT_BLOCK, "규칙 정규식이 안전 검사에 실패했습니다: {detail}", "선형 패턴으로 바꾸세요"),
    # 원장
    "DSS-D001": ErrorSpec(EXIT_BLOCK, "원장이 없습니다: {detail}", "dss init 을 먼저 실행하세요"),
    "DSS-D002": ErrorSpec(EXIT_BLOCK, "원장 스키마가 미래 버전입니다: {detail}", "최신 도구를 쓰세요"),
    "DSS-D003": ErrorSpec(EXIT_BLOCK, "원장이 이 도구의 것이 아닙니다: {detail}", "--db 를 분리하세요"),
    "DSS-D004": ErrorSpec(EXIT_BLOCK, "감사 체인이 손상되었습니다: {detail}", "status 와 백업을 확인하세요"),
    "DSS-D005": ErrorSpec(EXIT_BLOCK, "DB 잠금·사용 오류: {detail}", "재시도하거나 다른 --db 를 쓰세요"),
    "DSS-D006": ErrorSpec(EXIT_BLOCK, "WAL 을 지원하지 않는 파일 시스템입니다: {detail}", "로컬 디스크로 옮기세요"),
    "DSS-D007": ErrorSpec(EXIT_BLOCK, "원장의 루트가 다릅니다: {detail}", "--db 를 새로 지정하세요"),
    "DSS-D008": ErrorSpec(EXIT_BLOCK, "원장이 손상되었습니다: {detail}", "백업 복원 또는 새 원장"),
    "DSS-D009": ErrorSpec(EXIT_BLOCK, "체인 버전이 달라 검증할 수 없습니다: {detail}", "도구 버전을 확인하세요"),
    # 내부
    "DSS-X001": ErrorSpec(EXIT_BLOCK, "내부 오류: {detail}", "--verbose 로 traceback 을 보세요"),
}

WARNINGS: Mapping[str, str] = {
    "DSS-W001": "큰 파일을 건너뛰었습니다(size)",
    "DSS-W002": "인코딩을 해석하지 못해 건너뛰었습니다(encoding)",
    "DSS-W003": "링크·정션을 건너뛰었습니다",
    "DSS-W004": "추적 중인 단위가 없습니다",
    "DSS-W005": "만료된 유예를 무시했습니다",
    "DSS-W006": "하위 디렉터리의 duet.yaml 을 무시했습니다",
    "DSS-W007": "스킬 name·description 을 추론했습니다",
    "DSS-W008": "긴 줄을 잘랐습니다(line_too_long)",
    "DSS-W009": "유사도 쌍 상한에 도달했습니다(pairs_skipped)",
    "DSS-W010": "예산의 90%에 근접했습니다",
    "DSS-W011": "확인이 필요한 필드가 있습니다(미지정)",
    "DSS-W012": "체인 검증이 부분적입니다(limit 초과)",
    "DSS-W013": "L008 승인이 먼 곳(제목·절 본문)에만 있습니다",
}


class DssError(Exception):
    """도구의 모든 오류. `code`는 ERROR_TABLE의 키다."""

    code = "DSS-X001"

    def __init__(self, code: str | None = None, detail: str = "",
                 hint: str | None = None) -> None:
        self.code = code or type(self).code
        self.detail = detail
        spec = ERROR_TABLE.get(self.code)
        self.exit_code = spec.exit_code if spec else EXIT_BLOCK
        self.hint = hint if hint is not None else (spec.hint if spec else "")
        template = spec.template if spec else "{detail}"
        try:
            self.message = template.format(detail=detail) if detail else template.split(":")[0]
        except (KeyError, IndexError):
            self.message = template
        super().__init__(self.message)

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "hint": self.hint}

    def __str__(self) -> str:  # pragma: no cover - 표시용
        return f"{self.code}: {self.message}"


class UsageError(DssError):
    code = "DSS-U001"


class InputError(DssError):
    code = "DSS-E001"


class PolicyError(DssError):
    code = "DSS-P001"


class ValidationError(DssError):
    code = "DSS-V001"


class LedgerError(DssError):
    code = "DSS-D001"


class InternalError(DssError):
    code = "DSS-X001"


def exit_for(value: str | DssError | None) -> int:
    """오류 코드 또는 예외에서 종료 코드를 돌려준다. 표에 없으면 2(fail-closed)."""
    if value is None:
        return EXIT_OK
    if isinstance(value, DssError):
        return value.exit_code
    spec = ERROR_TABLE.get(str(value))
    return spec.exit_code if spec else EXIT_BLOCK
