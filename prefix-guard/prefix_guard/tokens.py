"""토큰 근사 (§5). 문자 기반·가산적·구간 필수."""
from __future__ import annotations

import re
from typing import Any

from .models import Counts, Policy, Provider, TokenEstimate

CJK_RANGES = (
    (0x1100, 0x11FF), (0x2E80, 0x303F), (0x3040, 0x30FF), (0x3130, 0x318F),
    (0xA960, 0xA97F), (0xAC00, 0xD7FF), (0xF900, 0xFAFF), (0xFF00, 0xFF60),
    (0x20000, 0x2FA1F),
)
CJK_RE = re.compile(
    "[\u1100-\u11ff\u2e80-\u303f\u3040-\u30ff\u3130-\u318f"
    "\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff\uff00-\uff60\U00020000-\U0002fa1f]"
)
SPACE_TABLE = {ord(c): None for c in " \t\r\n"}

METHOD_SCRIPT = "script-mix/1"
METHOD_FIXED = "fixed-cpt/1"

MIN_TOKENS_OPENAI = 1024
MIN_TOKENS_ANTHROPIC = 1024
MIN_TOKENS_HAIKU = 2048
MIN_TOKENS_FALLBACK = 1024


def counts(text: str) -> Counts:
    n = len(text)
    cjk = CJK_RE.subn("", text)[1]          # findall보다 빠르다(부록 E: 11ms vs 18ms)
    spaces = n - len(text.translate(SPACE_TABLE))
    return Counts(chars=n, cjk=cjk, other=n - cjk - spaces, spaces=spaces)


def estimate_from_counts(c: Counts, chars_per_token: float | None = None) -> TokenEstimate:
    if chars_per_token is not None:
        return TokenEstimate(counts=c, chars_per_token=float(chars_per_token),
                             method=METHOD_FIXED)
    return TokenEstimate(counts=c, chars_per_token=None, method=METHOD_SCRIPT)


def estimate_tokens(text: str, chars_per_token: float | None = None) -> TokenEstimate:
    return estimate_from_counts(counts(text), chars_per_token)


def min_token_state(est: TokenEstimate, min_tokens: int) -> str:
    if est.upper < min_tokens:
        return "below"          # 확정: 캐시가 만들어질 수 없다
    if est.lower >= min_tokens:
        return "above"          # 확정: 최소치를 넘는다
    return "indeterminate"      # 구간이 최소치를 걸친다 — 단정하지 않는다


def _provider_of(value: Any) -> Provider:
    if isinstance(value, Provider):
        return value
    try:
        return Provider(str(value))
    except ValueError:
        return Provider.UNKNOWN


def is_haiku(model: str) -> bool:
    return "haiku" in model.lower()


def resolve_min_tokens(model: str, provider: Any, policy: Policy) -> tuple[int, str | None]:
    """최소 캐시 토큰 해석 사다리(§5.3). 위가 이긴다. (값, 경고 코드)를 돌려준다."""
    if policy.min_tokens is not None:
        return int(policy.min_tokens), None
    if model in policy.min_tokens_model:
        return int(policy.min_tokens_model[model]), None
    p = _provider_of(provider)
    if p is Provider.OPENAI:
        return MIN_TOKENS_OPENAI, None
    if p is Provider.ANTHROPIC:
        if is_haiku(model):
            return MIN_TOKENS_HAIKU, None
        return MIN_TOKENS_ANTHROPIC, None
    return MIN_TOKENS_FALLBACK, "PG-W007"


def default_ttl(provider: Any) -> int:
    """TTL 기본값(초). 문서값이며 우리가 재측정한 값이 아니다(§0.7-7)."""
    p = _provider_of(provider)
    if p is Provider.ANTHROPIC:
        return 300
    if p is Provider.OPENAI:
        return 1800
    return 300


def prefix_tokens(aligned: str, policy: Policy) -> TokenEstimate:
    return estimate_tokens(aligned, policy.chars_per_token)
