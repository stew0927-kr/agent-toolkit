"""simhash.py — 정규화 3종, 5-gram shingle, 64bit simhash, 해밍, 안전한 FTS 질의 조립."""
from __future__ import annotations

import hashlib
import re
import unicodedata

from .models import Candidate, CandidateKey, fact_id

WS_COLLAPSE_RE = re.compile(r"[ \t\u00a0\u2007\u202f]+")
TOKEN_RE = re.compile(r"[0-9A-Za-z\uac00-\ud7a3]{2,40}")
WORD_SPLIT_RE = re.compile(r"[^0-9A-Za-z\uac00-\ud7a3]+")
_END_PUNCT = ".!。"


def normalize_claim(text: str) -> str:
    """claim 정본: NFKC → 개항 통일 → 공백 접기 → strip → 끝 문장부호 1개 제거."""
    if not isinstance(text, str):
        return ""
    out = unicodedata.normalize("NFKC", text)
    out = out.replace("\r\n", "\n").replace("\r", "\n")
    out = WS_COLLAPSE_RE.sub(" ", out).strip()
    if out and out[-1] in _END_PUNCT:
        out = out[:-1].rstrip()
    out = WS_COLLAPSE_RE.sub(" ", out).strip()
    return out


def normalize_subject(text: str) -> str:
    """표시·저장용 주어: NFKC → strip → casefold. 내부 공백은 제거하지 않는다."""
    if not isinstance(text, str):
        return ""
    return unicodedata.normalize("NFKC", text).strip().casefold()


def subject_key(text: str) -> str:
    """슬롯 키: normalize_subject + 모든 공백 제거."""
    return "".join(normalize_subject(text).split())


def normalize_for_sim(text: str) -> str:
    """시그니처·인용 대조용: NFKC → casefold → isalnum만 남긴다."""
    if not isinstance(text, str):
        return ""
    out = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in out if ch.isalnum())


def shingles(text: str, n: int = 5) -> frozenset[str]:
    """문자 n-gram 집합. len(s) < n 이면 {s}, 빈 텍스트면 빈 집합."""
    s = normalize_for_sim(text)
    n = int(n)
    if not s:
        return frozenset()
    if n <= 0:
        return frozenset({s})
    if len(s) < n:
        return frozenset({s})
    return frozenset(s[i:i + n] for i in range(len(s) - n + 1))


def shingle_counts(text: str, n: int = 5) -> dict[str, int]:
    """빈도 포함 문자 n-gram. 슬라이딩 윈도로 겹침을 모두 센다."""
    s = normalize_for_sim(text)
    n = int(n)
    if not s:
        return {}
    if n <= 0 or len(s) < n:
        return {s: 1}
    out: dict[str, int] = {}
    for i in range(len(s) - n + 1):
        sh = s[i:i + n]
        out[sh] = out.get(sh, 0) + 1
    return out


def _shingle_hash(s: str) -> int:
    """blake2b(digest_size=8) — 파이썬 내장 hash()를 쓰지 않는다(결정성)."""
    return int.from_bytes(hashlib.blake2b(s.encode("utf-8"), digest_size=8).digest(), "big")


def simhash64(text: str, *, n: int = 5) -> int:
    """문자 n-gram 빈도 가중 64bit SimHash. 동점(0)은 0."""
    counts = shingle_counts(text, n)
    if not counts:
        return 0
    vector = [0] * 64
    for sh, w in counts.items():
        h = _shingle_hash(sh)
        for bit in range(64):
            if (h >> bit) & 1:
                vector[bit] += w
            else:
                vector[bit] -= w
    out = 0
    for bit in range(64):
        if vector[bit] > 0:
            out |= 1 << bit
    return out


def hamming64(a: int, b: int) -> int:
    return ((a ^ b) & 0xFFFFFFFFFFFFFFFF).bit_count()


def word_tokens(text: str) -> frozenset[str]:
    """어절 집합(2자 이상). normalize_subject 후 비영숫자·비한글로 나눈다."""
    norm = normalize_subject(text)
    return frozenset(t for t in WORD_SPLIT_RE.split(norm) if len(t) >= 2)


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def containment(a: frozenset[str], b: frozenset[str]) -> float:
    """|A ∩ B| / |A|. A가 비면 0.0."""
    if not a:
        return 0.0
    return len(a & b) / len(a)


def subject_segments(key: str) -> frozenset[str]:
    return frozenset(t for t in re.split(r"[.\-_]+", key or "") if t)


def is_subject_alias(a: str, b: str, *, min_jaccard: float) -> bool:
    """마디 토큰 Jaccard가 임계 이상이고 두 키가 다르면 표류 의심."""
    if a == b:
        return True
    return jaccard(subject_segments(a), subject_segments(b)) >= float(min_jaccard)


_FTS_FLAG_RE = re.compile(r"(^|\s)-[0-9A-Za-z\uac00-\ud7a3_]+")
_FTS_NEAR_RE = re.compile(r"\bNEAR(?:/\d+)?\b", re.I)
_FTS_TOKEN_RE = re.compile(r"[0-9A-Za-z\uac00-\ud7a3]{1,40}")
MAX_QUERY_CHARS = 20000


def build_match_query(text: str, *, max_tokens: int = 16) -> str:
    """사용자 텍스트 → FTS5 MATCH 질의(토큰 화이트리스트 + 항상 인용).

    연산자(NEAR)·CLI 플래그(-q는)는 토큰 경계에서 버리고, 남은 토큰은 항상
    큰따옴표로 감싼다. FTS5는 이 안의 연산자를 해석하지 않는다.
    """
    src = (text or "")[:MAX_QUERY_CHARS]
    src = unicodedata.normalize("NFKC", src)
    src = _FTS_FLAG_RE.sub(lambda m: m.group(1), src)
    src = _FTS_NEAR_RE.sub(" ", src)
    toks: list[str] = []
    seen: set[str] = set()
    for m in _FTS_TOKEN_RE.finditer(src):
        t = m.group(0)
        if len(t) == 1 and not (t.isascii() and t.isalpha()):
            continue
        low = t.lower()
        if low in seen:
            continue
        seen.add(low)
        toks.append(t)
        if len(toks) >= int(max_tokens):
            break
    return " OR ".join('"' + t + '"' for t in toks)


def make_key(c: Candidate, policy) -> CandidateKey:
    """유일한 정규화 진입점. Candidate → CandidateKey."""
    skey = subject_key(c.subject)
    claim_norm = normalize_claim(c.claim)
    claim_sha = hashlib.sha256(claim_norm.encode("utf-8")).hexdigest()
    sim_src = normalize_for_sim(claim_norm)
    n = int(policy.sim.shingle)
    key = CandidateKey(
        subject_key=skey,
        claim_norm=claim_norm,
        claim_sha256=claim_sha,
        simhash=simhash64(sim_src, n=n),
        shingle_count=len(shingles(sim_src, n)),
        word_tokens=word_tokens(c.claim),
        fact_id="",
    )
    return CandidateKey(
        subject_key=key.subject_key,
        claim_norm=key.claim_norm,
        claim_sha256=key.claim_sha256,
        simhash=key.simhash,
        shingle_count=key.shingle_count,
        word_tokens=key.word_tokens,
        fact_id=fact_id(c, key),
    )
