"""환경·계약 자기검사 D01~D14 (§12.1)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .audit import AuditReader, AuditWriter, iso_z, utcnow
from .canon import fingerprints, render
from .lint import mask
from .models import Policy, Provider, Snapshot, SourceRef
from .pricing import PriceTable
from .snapshot import normalize_usage, resolve_tz
from . import __version__
from .models import RENDER_VERSION

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"

GOLDEN_FIXTURE_SYSTEM = "You are a coding agent. Follow the repository rules.\n" * 20
GOLDEN_FIXTURE_TOOLS = [
    {"name": "read_file", "description": "파일 읽기",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}},
    {"name": "grep", "description": "검색",
     "input_schema": {"type": "object", "properties": {"pat": {"type": "string"}}}},
]
GOLDEN_FIXTURE_MESSAGES = [{"role": "user", "content": "u1"},
                           {"role": "assistant", "content": "a1"}]
GOLDEN_FIXTURE_SETTINGS = {"effort": "high", "stream": True}
GOLDEN_FIXTURE_MODEL = "claude-sonnet-4-6"

GOLDEN: dict[str, str] = {
    "prefix": "d8e321ad86ab20b4c7035e8ad08dd15d",
    "tools": "b8283086c73ea9d2f2e117dfa17d039c",
    "tools_set": "9378c15b22df0c00c0da969ae8da17c5",
    "system": "390dcbf217ff821570045fe1db14534c",
    "messages": "3ca24b27d4c66bd32919e2b1b521c1c0",
    "settings": "aa6fc9eb11fddd5b7ccadffb2a78e2f6",
    "cache_key": "fdfdf89557482843a204e19ba0c6960d",
    "message[0]": "a88a0b799f4464a497935f86d1460bb8",
    "message[1]": "b300069168fde4b7724e5ae4d17e707e",
}
GOLDEN_LENGTHS = (1396, 1314)


def golden_snapshot() -> Snapshot:
    return Snapshot(ts=datetime(2026, 12, 8, 2, 27, 57, tzinfo=timezone.utc),
                    ts_raw="2026-12-08T02:27:57Z", session_id="golden",
                    model=GOLDEN_FIXTURE_MODEL, system=GOLDEN_FIXTURE_SYSTEM,
                    tools=tuple(GOLDEN_FIXTURE_TOOLS),
                    messages=tuple(GOLDEN_FIXTURE_MESSAGES),
                    settings=dict(GOLDEN_FIXTURE_SETTINGS), usage=None,
                    source=SourceRef(origin="golden", line_no=1, byte_offset=0,
                                     line_sha256=""))


def _check(cid: str, status: str, message: str, *, hint: str | None = None,
           evidence: Mapping[str, Any] | None = None,
           notes: list[str] | None = None) -> dict[str, Any]:
    return {"id": cid, "status": status, "message": message, "hint": hint,
            "evidence": dict(evidence or {}), "notes": list(notes or [])}


def _temp_dir(tmp_dir: str | None) -> str:
    if tmp_dir:
        Path(tmp_dir).mkdir(parents=True, exist_ok=True)
        return str(tmp_dir)
    return tempfile.mkdtemp(prefix="pg-doctor-")


def run_doctor(*, tmp_dir: str | None = None, prices: str | None = None,
               clock=utcnow) -> tuple[dict[str, Any], int]:
    checks: list[dict[str, Any]] = []
    work = _temp_dir(tmp_dir)

    # D01 버전
    if sys.version_info >= (3, 10):
        checks.append(_check("D01", PASS, "Python %d.%d.%d" % sys.version_info[:3]))
    else:
        checks.append(_check("D01", FAIL, "Python 3.10+가 필요합니다",
                             evidence={"version": sys.version.split()[0]}))

    # D02 인코딩
    enc = getattr(sys.stdout, "encoding", None)
    if enc is None:
        checks.append(_check("D02", PASS, "출력 스트림이 UTF-8로 재설정되었습니다",
                             notes=["캡처된 스트림에는 encoding이 없습니다"]))
    elif str(enc).lower().replace("-", "") in ("utf8", "utf_8"):
        checks.append(_check("D02", PASS, "stdout 인코딩 %s" % enc))
    else:
        checks.append(_check("D02", FAIL, "stdout 인코딩이 UTF-8이 아닙니다: %s" % enc))

    # D03 tty
    checks.append(_check("D03", PASS, "stdin=%s stdout=%s" % (
        bool(getattr(sys.stdin, "isatty", lambda: False)()),
        bool(getattr(sys.stdout, "isatty", lambda: False)())),
        notes=["파이프에서는 색·진행 표시를 끕니다"]))

    # D04 한글 왕복
    sample = "한글😀"
    try:
        ok = sample.encode("utf-8").decode("utf-8") == sample
        checks.append(_check("D04", PASS if ok else FAIL,
                             "한글·이모지 UTF-8 왕복 %s" % ("성공" if ok else "실패")))
    except UnicodeError as exc:
        checks.append(_check("D04", FAIL, "UTF-8 왕복 실패: %s" % exc))

    # D05 개행 계약
    try:
        path = os.path.join(work, "newline.txt")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("a\nb\n")
        data = Path(path).read_bytes()
        ok = b"\r" not in data
        checks.append(_check("D05", PASS if ok else FAIL,
                             "파일 쓰기가 \\n만 사용합니다" if ok else "\\r\\n이 발견되었습니다"))
    except OSError as exc:
        checks.append(_check("D05", FAIL, "개행 검사 실패: %s" % exc))

    # D06 os.replace
    try:
        src = os.path.join(work, "replace-a.tmp")
        dst = os.path.join(work, "replace-b.txt")
        Path(src).write_text("x", encoding="utf-8")
        os.replace(src, dst)
        checks.append(_check("D06", PASS, "os.replace 원자적 교체 동작"))
    except OSError as exc:
        checks.append(_check("D06", FAIL, "os.replace 실패: %s" % exc))

    # D07 임시 디렉터리
    try:
        probe = Path(tempfile.gettempdir()) / ("pg-probe-%d" % os.getpid())
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        checks.append(_check("D07", PASS, "임시 디렉터리 쓰기 가능: %s" % tempfile.gettempdir()))
    except OSError as exc:
        checks.append(_check("D07", FAIL, "임시 디렉터리 쓰기 실패: %s" % exc))

    # D08 단가표
    try:
        table = PriceTable.load(prices)
        checks.append(_check("D08", PASS, "단가표 로드: %d 모델 (%s)"
                             % (len(table.models), table.source)))
    except Exception as exc:
        checks.append(_check("D08", FAIL, "단가표 로드 실패: %s" % exc))

    # D09 시드 안내(항상 PASS)
    checks.append(_check("D09", PASS, "내장 단가는 예시값입니다",
                         notes=["예시값, 실제 청구와 다릅니다",
                                "구조 검증용이며 회계 정본이 아닙니다"]))

    # D10 마스킹
    fakes = ["sk-abcdef1234567890", "AKIAABCDEFGHIJKLMNOP", "Bearer abcdefghijkl",
             "password=hunter2hunter2", "A" * 48]
    leaked = [raw for raw in fakes if raw in mask(raw)]
    checks.append(_check("D10", PASS if not leaked else FAIL,
                         "마스킹 자기검사 %d/%d" % (len(fakes) - len(leaked), len(fakes)),
                         evidence={"leaked": len(leaked)}))

    # D11 렌더 결정성
    try:
        snap = golden_snapshot()
        flipped = Snapshot(**{**snap.__dict__,
                              "settings": dict(reversed(list(snap.settings.items())))})
        first = fingerprints(snap, render(snap), Policy()).prefix
        second = fingerprints(flipped, render(flipped), Policy()).prefix
        checks.append(_check("D11", PASS if first == second else FAIL,
                             "정규 렌더 결정성(키 순서 무관)"))
    except Exception as exc:
        checks.append(_check("D11", FAIL, "렌더 결정성 검사 실패: %s" % exc))

    # D12 시간대
    try:
        base, warn = resolve_tz("UTC")
        ok = base == timezone.utc and warn is None
        import zoneinfo
        original = zoneinfo.ZoneInfo

        def _boom(name):
            raise zoneinfo.ZoneInfoNotFoundError(name)

        zoneinfo.ZoneInfo = _boom                  # tzdata 없는 Windows 경로 재현
        try:
            fallback, fb_warn = resolve_tz("Asia/Seoul")
        finally:
            zoneinfo.ZoneInfo = original
        ok = ok and fallback.utcoffset(None).total_seconds() == 9 * 3600 \
            and fb_warn == "PG-W002"
        checks.append(_check("D12", PASS if ok else FAIL,
                             "기본 UTC 객체 + ZoneInfo 실패 시 +09:00 폴백",
                             evidence={"fallback_offset": fallback.utcoffset(None)
                                       .total_seconds()}))
    except Exception as exc:
        checks.append(_check("D12", FAIL, "시간대 해석 실패: %s" % exc))

    # D13 감사 로그 왕복
    try:
        path = os.path.join(work, "audit-roundtrip.jsonl")
        header = {"type": "run", "v": 1, "run_id": "doctor", "started_at": iso_z(clock()),
                  "tool_version": __version__, "render_version": RENDER_VERSION,
                  "input": {"name": "x", "sha256": "", "bytes": 0},
                  "args_fingerprint": "0" * 16, "args": {},
                  "policy": {}, "disabled_rules": []}
        with AuditWriter(path, header, clock=clock) as writer:
            writer.write_request({"session": "s", "seq": 1, "ts": iso_z(clock()),
                                  "model": "m", "prefix": "p", "cache_key": "c",
                                  "tokens": {"prefix": 1, "lower": 1, "upper": 1},
                                  "usage": None, "cause": None, "kind": None,
                                  "block": None, "offset": None, "matched": None,
                                  "lost": None, "lost_nano": None,
                                  "saved_nano": None, "reconciliation": None,
                                  "findings": []})
            writer.finish(status="ok", totals={}, exit_code=0)
        records = list(AuditReader().iter_records(path))
        kinds = [r.get("type") for r in records]
        ok = kinds == ["run", "request", "run_end"]
        checks.append(_check("D13", PASS if ok else FAIL,
                             "감사 로그 왕복(run/request/run_end)",
                             evidence={"records": len(records)}))
    except Exception as exc:
        checks.append(_check("D13", FAIL, "감사 왕복 실패: %s" % exc))

    # D14 렌더 골든
    try:
        snap = golden_snapshot()
        rendered = render(snap)
        fp = fingerprints(snap, rendered, Policy())
        actual = {"prefix": fp.prefix, "tools": fp.tools, "tools_set": fp.tools_set,
                  "system": fp.system, "messages": fp.messages, "settings": fp.settings,
                  "cache_key": fp.cache_key, "message[0]": fp.message_hashes[0],
                  "message[1]": fp.message_hashes[1]}
        mismatched = {k: (GOLDEN[k], actual.get(k)) for k in GOLDEN if GOLDEN[k] != actual.get(k)}
        lengths = (len(rendered.canonical_prefix), len(rendered.aligned))
        if lengths != GOLDEN_LENGTHS:
            mismatched["lengths"] = (GOLDEN_LENGTHS, lengths)
        checks.append(_check("D14", PASS if not mismatched else FAIL,
                             "렌더 골든 11개 %s" % ("일치" if not mismatched else "불일치"),
                             hint=None if not mismatched else "렌더가 계약과 다릅니다",
                             evidence={"mismatched": mismatched}))
    except Exception as exc:
        checks.append(_check("D14", FAIL, "렌더 골든 검사 실패: %s" % exc))

    statuses = [c["status"] for c in checks]
    overall = "fail" if FAIL in statuses else ("warn" if WARN in statuses else "ok")
    payload = {"tool": "prefix-guard", "version": __version__,
               "render_version": RENDER_VERSION, "checks": checks, "status": overall}
    return payload, (6 if overall == "fail" else 0)
