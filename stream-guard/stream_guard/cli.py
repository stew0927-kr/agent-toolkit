"""stream-guard CLI (UTF-8 stdout 재설정, 전역 옵션, fetch/parse/partial-json/selftest/doctor)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
from typing import Any, Sequence

from .cancel import CancelToken
from .client import StreamClient
from .errors import (
    EXIT_CANCELLED,
    EXIT_DEADLINE,
    EXIT_EOF,
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_PARTIAL_JSON,
    EXIT_PROTOCOL,
    EXIT_SELFTEST,
    EXIT_SIGINT,
    EXIT_STORE,
    EXIT_TRANSPORT,
    EXIT_USAGE,
    StreamGuardError,
    UsageError,
)
from .models import SSEEvent, StreamResult
from .partialjson import PartialJSONParser
from .sse import SSEParser
from .store import PartialStore

_ALLOW_PARTIAL_CODES = {EXIT_EOF, EXIT_TRANSPORT, EXIT_CANCELLED, EXIT_DEADLINE}


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if reconf is not None:
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def exit_code_for_result(result: StreamResult, *, allow_partial: bool = False) -> int:
    if result.complete:
        return EXIT_OK
    reason_map = {
        "EOF": EXIT_EOF,
        "TRANSPORT": EXIT_TRANSPORT,
        "CANCELLED": EXIT_CANCELLED,
        "DEADLINE": EXIT_DEADLINE,
        "PROTOCOL": EXIT_PROTOCOL,
        "STORE": EXIT_STORE,
    }
    code = reason_map.get(result.stop_reason, EXIT_INTERNAL)
    if allow_partial and code in _ALLOW_PARTIAL_CODES:
        return EXIT_OK
    return code


def _extract_by_path(data: str, path: str) -> tuple[str | None, bool]:
    """점(.) 경로로 JSON 필드에서 텍스트를 추출한다. 반환: (추출 텍스트 또는 None, 매치 여부)."""
    try:
        obj: Any = json.loads(data)
    except json.JSONDecodeError:
        return None, False
    cur: Any = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None, False
    if cur is None:
        return None, False
    return (cur if isinstance(cur, str) else json.dumps(cur, ensure_ascii=False)), True


def _add_global_options(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    d_false = argparse.SUPPRESS if suppress else False
    d_none = argparse.SUPPRESS if suppress else None
    parser.add_argument("--json", action="store_true", default=d_false, help="JSON 결과 출력")
    parser.add_argument("--state-dir", default=d_none, help="부분 결과 저장 디렉터리")


def build_parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="stream-guard", description="SSE tail-safe stream consumer")
    _add_global_options(root, suppress=False)
    sub = root.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="SSE URL 소비")
    _add_global_options(p_fetch, suppress=True)
    p_fetch.add_argument("url")
    p_fetch.add_argument("-X", "--method", default="GET")
    p_fetch.add_argument("-H", "--header", action="append", default=[])
    p_fetch.add_argument("--data", default=None)
    p_fetch.add_argument("--data-file", default=None)
    p_fetch.add_argument("--deadline", type=float, default=None)
    p_fetch.add_argument("--timeout", type=float, default=15.0)
    p_fetch.add_argument("--reconnects", type=int, default=0)
    p_fetch.add_argument("--run-id", default=None)
    p_fetch.add_argument("--resume", action="store_true", default=False)
    p_fetch.add_argument("--no-save-partial", action="store_true", default=False)
    p_fetch.add_argument("--allow-partial", action="store_true", default=False)
    p_fetch.add_argument("--require-done", action="store_true", default=False)
    p_fetch.add_argument("--events", action="store_true", default=False, help="NDJSON 이벤트 출력")
    p_fetch.add_argument("--no-text", action="store_true", default=False, help="stdout 텍스트 억제")
    p_fetch.add_argument("--text-path", default=None, help="JSON data에서 추출할 경로 (예: delta.text)")

    p_parse = sub.add_parser("parse", help="stdin 또는 파일에서 SSE 바이트 파싱")
    _add_global_options(p_parse, suppress=True)
    p_parse.add_argument("--file", default="-")
    p_parse.add_argument("--events", action="store_true", default=False)

    p_pj = sub.add_parser("partial-json", help="부분 JSON 스트림 파싱")
    _add_global_options(p_pj, suppress=True)
    p_pj.add_argument("--file", default="-")

    p_st = sub.add_parser("selftest", help="내장 자가 검증")
    _add_global_options(p_st, suppress=True)

    p_doc = sub.add_parser("doctor", help="환경 및 저장소 상태 점검")
    _add_global_options(p_doc, suppress=True)

    return root


def _run_selftest() -> tuple[int, list[str]]:
    results: list[str] = []
    # 1. 1-byte split + Korean UTF-8 multi-byte + CRLF
    raw = "event: msg\r\nid: 1\r\ndata: 안녕하세요\r\n\r\ndata: [DONE]\n\n".encode("utf-8")
    p = SSEParser()
    evs: list[SSEEvent] = []
    for i in range(len(raw)):
        evs.extend(p.feed(raw[i : i + 1]))
    tail_evs, kind = p.finish()
    evs.extend(tail_evs)
    assert len(evs) == 1 and evs[0].data == "안녕하세요" and evs[0].id == "1" and p.saw_done and kind == "empty"
    results.append("S01 PASS: 1-byte UTF-8 CRLF SSE")

    # 2. Partial JSON A-rule ("123" + "456" -> 123456)
    pj = PartialJSONParser()
    r1 = pj.feed("123")
    assert r1.pieces == []
    r2 = pj.feed("456")
    assert r2.pieces == []
    r3 = pj.finish()
    assert r3.pieces == [123456] and r3.is_complete and r3.is_strict
    results.append("S02 PASS: PartialJSON A-rule scalar boundary")

    # 3. PartialStore commit boundary + uncommitted tail recovery
    with tempfile.TemporaryDirectory() as tmp:
        st = PartialStore(Path(tmp))
        st.ensure_run("r1", url="https://api.example.com/v1?key=secret123", fingerprint="fp1")
        st.append_text("r1", "hello ")
        st.checkpoint("r1", events_count=1, next_index=1, last_event_id="1", bytes_wire=10, bytes_decoded=10, stop_reason="STREAMING", complete=False)
        st.append_text("r1", "world")  # crash before checkpoint!
        txt, recovered = st.resume_text("r1")
        assert txt == "hello world" and recovered is True
        meta = st.load_meta("r1")
        assert "secret123" not in meta["url"]
    results.append("S03 PASS: PartialStore commit boundary & URL masking")
    return EXIT_OK, results


def _run_doctor(state_dir: Path | None) -> tuple[int, list[str]]:
    checks: list[str] = []
    sdir = state_dir or PartialStore().state_dir
    sdir.mkdir(parents=True, exist_ok=True)
    probe = sdir / ".doctor-probe"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink()
    checks.append(f"state_dir writable: {sdir}")
    checks.append(f"python: {sys.version.split()[0]}")
    return EXIT_OK, checks


def main(argv: Sequence[str] | None = None) -> int:
    _ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    state_dir = Path(args.state_dir) if args.state_dir else None

    if args.command == "selftest":
        code, lines = _run_selftest()
        if args.json:
            print(json.dumps({"ok": code == 0, "checks": lines}, ensure_ascii=False))
        else:
            for ln in lines:
                print(ln)
        return code

    if args.command == "doctor":
        code, lines = _run_doctor(state_dir)
        if args.json:
            print(json.dumps({"ok": code == 0, "checks": lines}, ensure_ascii=False))
        else:
            for ln in lines:
                print(ln)
        return code

    if args.command == "parse":
        raw = sys.stdin.buffer.read() if args.file == "-" else Path(args.file).read_bytes()
        sp = SSEParser()
        evs = sp.feed(raw)
        tail_evs, kind = sp.finish()
        evs.extend(tail_evs)
        if args.json:
            print(json.dumps({"events": [e.to_dict() for e in evs], "saw_done": sp.saw_done, "tail": kind}, ensure_ascii=False))
        elif args.events:
            for e in evs:
                print(json.dumps(e.to_dict(), ensure_ascii=False))
        else:
            for e in evs:
                print(e.data)
        return EXIT_OK if (sp.saw_done or kind == "empty") else EXIT_EOF

    if args.command == "partial-json":
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        pj = PartialJSONParser()
        pj.feed(text)
        res = pj.finish()
        print(json.dumps(res.to_dict(), ensure_ascii=False))
        return EXIT_OK if res.is_complete else EXIT_PARTIAL_JSON

    if args.command == "fetch":
        if args.json and args.events:
            print(json.dumps({"error": {"code": "SG-U003", "message": "--json과 --events는 함께 쓸 수 없습니다"}}, ensure_ascii=False))
            return EXIT_USAGE
        if args.resume and args.no_save_partial:
            print(json.dumps({"error": {"code": "SG-U003", "message": "--resume와 --no-save-partial은 함께 쓸 수 없습니다"}}, ensure_ascii=False))
            return EXIT_USAGE

        hdrs: dict[str, str] = {}
        for h in args.header:
            if ":" not in h:
                raise UsageError(f"잘못된 헤더 형식: {h!r}", code="SG-U005")
            k, v = h.split(":", 1)
            hdrs[k.strip()] = v.strip()

        body: bytes | None = None
        if args.data_file:
            body = Path(args.data_file).read_bytes()
        elif args.data is not None:
            body = args.data.encode("utf-8")

        token = CancelToken()
        sig_count = 0

        def _on_sigint(_signum: int, _frame: Any) -> None:
            nonlocal sig_count
            sig_count += 1
            if sig_count >= 2:
                os._exit(EXIT_SIGINT)
            token.cancel("SIGINT")
            raise KeyboardInterrupt()

        old_handler = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, _on_sigint)
        client = StreamClient(socket_timeout=args.timeout, state_dir=state_dir)

        stdout_text = not args.no_text and not args.events and not args.json
        missed_text_paths = 0
        matched_text_paths = 0

        def _extract(ev: SSEEvent) -> str | None:
            nonlocal missed_text_paths, matched_text_paths
            if not args.text_path:
                return ev.data
            txt, ok = _extract_by_path(ev.data, args.text_path)
            if ok:
                matched_text_paths += 1
                return txt
            missed_text_paths += 1
            return None

        def _on_ev(ev: SSEEvent) -> None:
            if args.events:
                print(json.dumps(ev.to_dict(), ensure_ascii=False), flush=True)
            elif stdout_text:
                txt = _extract(ev)
                if txt:
                    print(txt, end="", flush=True)

        try:
            res = client.fetch(
                args.url,
                method=args.method,
                headers=hdrs,
                body=body,
                deadline_sec=args.deadline,
                token=token,
                max_reconnects=args.reconnects,
                require_done=args.require_done,
                run_id=args.run_id,
                save_partial=not args.no_save_partial,
                resumed=args.resume,
                on_event=_on_ev,
                text_extractor=_extract,
            )
        except KeyboardInterrupt:
            return EXIT_SIGINT
        except StreamGuardError as exc:
            if args.json:
                print(json.dumps({"error": exc.to_dict()}, ensure_ascii=False))
            else:
                print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
            return exc.exit_code
        finally:
            signal.signal(signal.SIGINT, old_handler)

        if args.text_path and matched_text_paths == 0 and res.events > 0:
            res.warnings.append(f"SG-J004: --text-path {args.text_path!r} 전량 미스 ({missed_text_paths}건)")
            if args.json:
                print(json.dumps(res.to_dict(), ensure_ascii=False))
            return EXIT_PARTIAL_JSON

        if args.json:
            print(json.dumps(res.to_dict(), ensure_ascii=False))
        return exit_code_for_result(res, allow_partial=args.allow_partial)


if __name__ == "__main__":
    raise SystemExit(main())
