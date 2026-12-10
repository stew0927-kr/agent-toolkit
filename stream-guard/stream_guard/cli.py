"""stream-guard CLI (UTF-8 stdio 재설정, 전역 옵션, fetch/parse/partial-json/selftest/doctor).

종료 코드 계약
--------------
0 성공 · 1 사용법/인자 오류 · 2 스트림이 미완성으로 끝남(EOF) · 3 전송 오류 ·
4 취소/중단(``SG-C001``/``SG-C002``) · 5 deadline 초과 · 6 부분 JSON/``--text-path`` 미스 ·
7 저장소 오류 · 8 selftest 실패 · 9 내부 오류 · 10 프로토콜 오류 · 130 파이프 절단/SIGINT 2회

``argparse`` 자체 오류는 ``_Parser.error``가 ``UsageError``로 바꿔 **1**로 통일한다
(``EXIT_EOF=2``와 충돌하지 않는다). 모든 예외는 raw traceback 없이 구조화되어 나온다.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import signal
import sys
import tempfile
from typing import Any, Sequence
import urllib.parse

from . import __version__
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
    CancelError,
    StoreError,
    StreamGuardError,
    UsageError,
)
from .models import SSEEvent, StreamResult
from .partialjson import PartialJSONParser
from .sse import SSEParser
from .store import PartialStore

_ALLOW_PARTIAL_CODES = {EXIT_EOF, EXIT_TRANSPORT, EXIT_CANCELLED, EXIT_DEADLINE}


class _Parser(argparse.ArgumentParser):
    """argparse 오류를 ``UsageError``(exit 1)로 바꾼다(SG-03)."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(message, code="SG-U001", hint=self.format_usage().strip())


class _ExplicitText(argparse.Action):
    """`--text`를 명시했는지만 따로 기록한다(기본값으로 켜진 텍스트와 구분, M-20)."""

    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        setattr(namespace, "no_text", False)
        setattr(namespace, "text_explicit", True)


def configure_stdio() -> None:
    """stdin/stdout/stderr를 모두 UTF-8로 재설정한다(SG-04, Windows cp949/cp1252 대비)."""
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        reconf = getattr(stream, "reconfigure", None)
        if reconf is None:
            continue
        try:
            reconf(encoding="utf-8", errors="replace", newline="\n")
        except Exception:
            pass


# 하위 호환(기존 이름)
def _ensure_utf8_stdio() -> None:
    configure_stdio()


def _safe_write(stream: Any, text: str) -> None:
    try:
        stream.write(text)
        stream.flush()
    except (BrokenPipeError, OSError, ValueError):
        pass


def _silence_stdout() -> None:
    """파이프 절단 후 종료 시 인터프리터의 flush 재예외를 막는다(PLAN L-16)."""
    try:
        sys.stdout.flush()
    except Exception:
        pass
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
    except (OSError, ValueError, AttributeError):
        pass


def _report_error(exc: StreamGuardError, json_mode: bool, exit_code: int) -> int:
    if json_mode:
        _safe_write(sys.stdout, json.dumps({"error": exc.to_dict()}, ensure_ascii=False) + "\n")
    else:
        _safe_write(sys.stderr, f"error [{exc.code}]: {exc.message}\n")
        if exc.hint:
            _safe_write(sys.stderr, f"hint: {exc.hint}\n")
    return exit_code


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
    """점(.) 경로로 JSON 필드에서 텍스트를 추출한다. 반환: (추출 텍스트 또는 None, 매치 여부).

    서버가 보낸 깊은 중첩(``RecursionError``)이나 초대형 정수(``ValueError``)는 미스로 처리해
    프로세스를 죽이지 않는다(SG-A2).
    """
    try:
        obj: Any = json.loads(data)
    except (json.JSONDecodeError, RecursionError, ValueError):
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
    if isinstance(cur, str):
        return cur, True
    try:
        return json.dumps(cur, ensure_ascii=False), True
    except (TypeError, ValueError, RecursionError):
        return None, False


def _add_global_options(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    d_false = argparse.SUPPRESS if suppress else False
    d_none = argparse.SUPPRESS if suppress else None
    parser.add_argument("--json", action="store_true", default=d_false, help="결과를 JSON 한 줄로 출력")
    parser.add_argument("--state-dir", default=d_none, help="부분 결과 저장 디렉터리 (기본 ~/.stream-guard/runs)")


def build_parser() -> argparse.ArgumentParser:
    root = _Parser(prog="stream-guard", description="SSE tail-safe stream consumer")
    _add_global_options(root, suppress=False)
    root.add_argument("--version", action="version", version=f"stream-guard {__version__}")
    sub = root.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="SSE URL 소비")
    _add_global_options(p_fetch, suppress=True)
    p_fetch.add_argument("url")
    p_fetch.add_argument("-X", "--method", default="GET")
    p_fetch.add_argument("-H", "--header", action="append", default=[], help="'Key: value' 형식(반복 가능)")
    p_fetch.add_argument("--data", default=None)
    p_fetch.add_argument("--data-file", default=None)
    p_fetch.add_argument("--deadline", type=float, default=None, help="전체 벽시계 상한(초)")
    p_fetch.add_argument("--timeout", type=float, default=15.0, help="소켓 타임아웃(초)")
    p_fetch.add_argument("--reconnects", type=int, default=0, help="재연결 최대 횟수")
    p_fetch.add_argument("--run-id", default=None)
    p_fetch.add_argument("--resume", action="store_true", default=False, help="--run-id의 실행을 이어받기")
    p_fetch.add_argument("--no-save-partial", action="store_true", default=False)
    p_fetch.add_argument("--allow-partial", action="store_true", default=False)
    p_fetch.add_argument("--require-done", action="store_true", default=False)
    p_fetch.add_argument("--events", action="store_true", default=False, help="이벤트를 NDJSON으로 출력")
    p_fetch.add_argument("--no-text", action="store_true", default=False, help="stdout 텍스트 억제")
    p_fetch.add_argument(
        "--text",
        nargs=0,
        action=_ExplicitText,
        default=argparse.SUPPRESS,
        help="stdout에 텍스트 출력(기본). --events와 함께 명시하면 SG-U003",
    )
    p_fetch.set_defaults(text_explicit=False)
    p_fetch.add_argument("--data-join", default="", help="텍스트 출력에서 이벤트 사이 구분자")
    p_fetch.add_argument("--out", dest="out_path", default=None, help="텍스트를 파일로(원자적 교체)")
    p_fetch.add_argument("--max-events", type=int, default=0, help="이벤트 수 상한 (0=무제한)")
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
        try:
            st.ensure_run("r1", url="https://api.example.com/v1", fingerprint="fp1", resumed=False)
        except StoreError:
            pass
        else:  # pragma: no cover - 방어
            raise AssertionError("이미 존재하는 run_id가 거부되지 않았습니다")
    results.append("S03 PASS: PartialStore commit boundary, URL masking & run reuse guard")
    return EXIT_OK, results


def _run_doctor(state_dir: Path | None) -> tuple[int, list[str]]:
    checks: list[str] = []
    sdir = state_dir or PartialStore().state_dir
    try:
        sdir.mkdir(parents=True, exist_ok=True)
        probe = sdir / ".doctor-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise StoreError(f"state_dir에 쓸 수 없습니다: {sdir} ({exc})", code="SG-S001") from exc
    checks.append(f"state_dir writable: {sdir}")
    checks.append(f"python: {sys.version.split()[0]}")
    return EXIT_OK, checks


def _read_stdin_bytes() -> bytes:
    buf = getattr(sys.stdin, "buffer", None)
    if buf is not None:
        return buf.read()
    try:
        return sys.stdin.read().encode("utf-8", errors="replace")
    except Exception:
        return b""


def _read_body(args: argparse.Namespace) -> bytes | None:
    if args.data_file:
        try:
            return Path(args.data_file).read_bytes()
        except OSError as exc:
            raise UsageError(
                f"--data-file을 읽을 수 없습니다: {args.data_file} ({exc})",
                code="SG-U005",
                detail=args.data_file,
            ) from exc
    if args.data is not None:
        return args.data.encode("utf-8")
    return None


def _parse_headers(raw_headers: Sequence[str]) -> dict[str, str]:
    hdrs: dict[str, str] = {}
    for h in raw_headers:
        if ":" not in h:
            raise UsageError(f"잘못된 헤더 형식입니다(‘Key: value’ 필요): {h!r}", code="SG-U005")
        key, value = h.split(":", 1)
        key = key.strip()
        if not key:
            raise UsageError(f"헤더 이름이 비어 있습니다: {h!r}", code="SG-U005")
        hdrs[key] = value.strip()
    return hdrs


def _validate_fetch_args(args: argparse.Namespace) -> None:
    if args.json and args.events:
        raise UsageError("--json과 --events는 함께 쓸 수 없습니다", code="SG-U003")
    if args.resume and args.no_save_partial:
        raise UsageError("--resume와 --no-save-partial은 함께 쓸 수 없습니다", code="SG-U003")
    if args.resume and not args.run_id:
        raise UsageError("--resume에는 --run-id가 필요합니다", code="SG-U003")
    if args.run_id and args.no_save_partial:
        raise UsageError("--run-id는 --no-save-partial과 함께 쓸 수 없습니다", code="SG-U003")
    if args.data is not None and args.data_file is not None:
        raise UsageError("--data와 --data-file은 함께 쓸 수 없습니다", code="SG-U003")
    if args.events and getattr(args, "text_explicit", False):
        raise UsageError(
            "--events는 stdout에 NDJSON을 쓰고 텍스트를 끕니다. --text를 빼세요"
            "(텍스트가 필요하면 --out PATH)",
            code="SG-U003",
        )
    if args.text_path and args.events:
        raise UsageError("--text-path는 --events와 함께 쓸 수 없습니다", code="SG-U003")
    if args.text_path and args.no_text:
        raise UsageError("--text-path는 텍스트 출력을 끌 수 없습니다", code="SG-U003")
    if args.max_events < 0:
        raise UsageError(f"--max-events는 0 이상이어야 합니다: {args.max_events}", code="SG-U004")
    if args.out_path is not None and not args.out_path.strip():
        raise UsageError("--out에는 파일 경로가 필요합니다", code="SG-U003")
    timeout = args.timeout
    if timeout is None or not math.isfinite(timeout) or timeout <= 0:
        raise UsageError(f"--timeout은 0보다 큰 유한한 초여야 합니다: {timeout!r}", code="SG-U004")
    if args.reconnects < 0:
        raise UsageError(f"--reconnects는 0 이상이어야 합니다: {args.reconnects}", code="SG-U004")
    # URL은 상태 디렉터리를 만들기 전에 검증한다(잘못된 포트/스킴으로 빈 run이 남지 않도록).
    try:
        parsed = urllib.parse.urlsplit(args.url)
        parsed.port  # noqa: B018 - 포트 범위 검증(ValueError)
    except ValueError as exc:
        raise UsageError(f"URL이 올바르지 않습니다: {args.url!r} ({exc})", code="SG-U001") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise UsageError(f"http/https URL이 아닙니다: {args.url!r}", code="SG-U002")


def _install_signal_handlers(token: CancelToken) -> list[tuple[int, Any]]:
    """SIGINT/SIGTERM → 취소 + KeyboardInterrupt(즉시 중단). 두 번째 신호는 os._exit(130)."""
    installed: list[tuple[int, Any]] = []
    counter = {"n": 0}

    def _handler(signum: int, _frame: Any) -> None:
        counter["n"] += 1
        if counter["n"] >= 2:
            os._exit(EXIT_SIGINT)
        try:
            reason = signal.Signals(signum).name
        except ValueError:  # pragma: no cover - 플랫폼별 비표준 신호
            reason = f"signal {signum}"
        token.cancel(reason)
        raise KeyboardInterrupt()

    for name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            previous = signal.getsignal(sig)
            signal.signal(sig, _handler)
        except (OSError, ValueError, RuntimeError):  # Windows/비메인 스레드 등록 실패는 무시
            continue
        installed.append((sig, previous))
    return installed


def _write_out_file(path: Path, text: str) -> None:
    """텍스트를 `.<name>.sg-tmp`에 쓰고 `os.replace`로 원자적 교체(T-9)."""
    parent = path.parent if str(path.parent) else Path(".")
    tmp = parent / ("." + path.name + ".sg-tmp")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise StoreError(f"--out 파일을 쓸 수 없습니다: {path} ({exc})", code="SG-S001") from exc


def _cmd_fetch(args: argparse.Namespace, json_mode: bool) -> int:
    _validate_fetch_args(args)
    hdrs = _parse_headers(args.header)
    body = _read_body(args)
    state_dir = Path(args.state_dir) if args.state_dir else None
    out_path = Path(args.out_path) if args.out_path else None

    token = CancelToken()
    client = StreamClient(socket_timeout=args.timeout, state_dir=state_dir)
    # M-20: `--out`·`--events`·`--json`이 stdout을 차지하면 텍스트는 stdout으로 나가지 않는다.
    stdout_text = not (args.no_text or args.events or json_mode or out_path)
    matched_text_paths = 0
    missed_text_paths = 0
    broken_pipe = False
    pieces: list[str] = []
    wrote_text = False

    def _lookup(ev: SSEEvent) -> tuple[str | None, bool]:
        if not args.text_path:
            return ev.data, True
        return _extract_by_path(ev.data, args.text_path)

    def _emit_text(txt: str) -> None:
        nonlocal wrote_text
        joiner = args.data_join or ""
        if joiner and wrote_text:
            pieces.append(joiner)
            if stdout_text:
                print(joiner, end="", flush=True)
        wrote_text = True
        pieces.append(txt)
        if stdout_text:
            print(txt, end="", flush=True)

    def _on_ev(ev: SSEEvent) -> None:
        nonlocal broken_pipe
        if not (args.events or stdout_text or out_path):
            return
        try:
            if args.events:
                print(json.dumps(ev.to_dict(), ensure_ascii=False), flush=True)
                # M-20: NDJSON이 stdout을 차지해도 --out 파일에는 텍스트를 모은다.
                if out_path is not None:
                    txt, _ok = _lookup(ev)
                    if txt:
                        _emit_text(txt)
            else:
                txt, _ok = _lookup(ev)
                if txt:
                    _emit_text(txt)
        except BrokenPipeError:
            # | head 처럼 소비자가 먼저 닫았다: 도착분 저장을 위해 취소로 접는다.
            broken_pipe = True
            token.cancel("broken pipe")

    def _extract(ev: SSEEvent) -> str | None:
        nonlocal matched_text_paths, missed_text_paths
        txt, ok = _lookup(ev)
        if args.text_path:
            if ok:
                matched_text_paths += 1
            else:
                missed_text_paths += 1
        return txt

    installed: list[tuple[int, Any]] = []
    try:
        installed = _install_signal_handlers(token)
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
            catch_keyboard=True,
            max_events=args.max_events or None,
            on_event=_on_ev,
            text_extractor=_extract,
        )
    finally:
        for sig, previous in installed:
            try:
                signal.signal(sig, previous)
            except (OSError, ValueError, RuntimeError):
                pass

    if broken_pipe:
        if out_path is not None:
            _write_out_file(out_path, "".join(pieces))
        _silence_stdout()
        return EXIT_SIGINT

    if out_path is not None:
        _write_out_file(out_path, "".join(pieces))
        if not json_mode:
            summary = (
                f"stream-guard: events {res.events} · text {len(''.join(pieces))} chars → {out_path}\n"
            )
            # `--events`의 stdout은 NDJSON 계약이므로 요약 한 줄은 stderr로 보낸다.
            _safe_write(sys.stderr if args.events else sys.stdout, summary)

    if args.text_path and matched_text_paths == 0 and res.events > 0:
        msg = f"SG-J004: --text-path {args.text_path!r} 전량 미스 ({missed_text_paths}건)"
        res.warnings.append(msg)
        if json_mode:
            _safe_write(sys.stdout, json.dumps(res.to_dict(), ensure_ascii=False) + "\n")
        else:
            _safe_write(sys.stderr, msg + "\n")
        return EXIT_PARTIAL_JSON

    if json_mode:
        try:
            print(json.dumps(res.to_dict(), ensure_ascii=False))
        except BrokenPipeError:
            _silence_stdout()
            return EXIT_SIGINT
    else:
        _report_result_error(res)
    return exit_code_for_result(res, allow_partial=args.allow_partial)


def _cmd_parse(args: argparse.Namespace, json_mode: bool) -> int:
    if args.file == "-":
        raw = _read_stdin_bytes()
    else:
        try:
            raw = Path(args.file).read_bytes()
        except OSError as exc:
            raise UsageError(f"--file을 읽을 수 없습니다: {args.file} ({exc})", code="SG-U005", detail=args.file) from exc
    sp = SSEParser()
    evs = sp.feed(raw)
    tail_evs, kind = sp.finish()
    evs.extend(tail_evs)
    if json_mode:
        print(json.dumps({"events": [e.to_dict() for e in evs], "saw_done": sp.saw_done, "tail": kind}, ensure_ascii=False))
    elif args.events:
        for e in evs:
            print(json.dumps(e.to_dict(), ensure_ascii=False))
    else:
        for e in evs:
            print(e.data)
    return EXIT_OK if (sp.saw_done or kind == "empty") else EXIT_EOF


def _cmd_partial_json(args: argparse.Namespace, json_mode: bool) -> int:
    try:
        if args.file == "-":
            raw = _read_stdin_bytes()
        else:
            raw = Path(args.file).read_bytes()
    except OSError as exc:
        raise UsageError(f"--file을 읽을 수 없습니다: {args.file} ({exc})", code="SG-U005", detail=args.file) from exc
    text = raw.decode("utf-8", errors="replace")
    pj = PartialJSONParser()
    pj.feed(text)
    res = pj.finish()
    print(json.dumps(res.to_dict(), ensure_ascii=False))
    return EXIT_OK if res.is_complete else EXIT_PARTIAL_JSON


def _report_result_error(res: StreamResult) -> None:
    """결과로 접힌 실패를 stderr에 한 줄로 남긴다(취소는 조용히, SG-C).

    종료 코드만 남기고 아무 말도 하지 않으면 `--max-events`·프로토콜·전송
    실패를 현장에서 구분할 수 없다. SIGINT/파이프 절단(exit 4·130)은 기존
    계약대로 아무것도 출력하지 않는다.
    """
    error = res.error or {}
    code = str(error.get("code") or "")
    if not code or code.startswith("SG-C") or res.complete:
        return
    message = str(error.get("message") or "스트림이 완료되지 않았습니다")
    _safe_write(sys.stderr, f"error [{code}]: {message}\n")


def _dispatch(args: argparse.Namespace, json_mode: bool) -> int:
    if args.command == "selftest":
        try:
            code, lines = _run_selftest()
        except AssertionError as exc:  # selftest 불일치는 exit 8
            code, lines = EXIT_SELFTEST, [f"SELFTEST FAIL: {exc}"]
        if json_mode:
            print(json.dumps({"ok": code == EXIT_OK, "checks": lines}, ensure_ascii=False))
        else:
            for ln in lines:
                print(ln)
        return code

    if args.command == "doctor":
        state_dir = Path(args.state_dir) if args.state_dir else None
        code, lines = _run_doctor(state_dir)
        if json_mode:
            print(json.dumps({"ok": code == EXIT_OK, "checks": lines}, ensure_ascii=False))
        else:
            for ln in lines:
                print(ln)
        return code

    if args.command == "parse":
        return _cmd_parse(args, json_mode)

    if args.command == "partial-json":
        return _cmd_partial_json(args, json_mode)

    if args.command == "fetch":
        return _cmd_fetch(args, json_mode)

    raise UsageError(f"알 수 없는 명령입니다: {args.command!r}", code="SG-U001")


def main(argv: Sequence[str] | None = None) -> int:
    configure_stdio()
    argv_list = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in argv_list
    try:
        parser = build_parser()
        args = parser.parse_args(argv_list)
        json_mode = bool(getattr(args, "json", False))
        return _dispatch(args, json_mode)
    except StreamGuardError as exc:
        return _report_error(exc, json_mode, exc.exit_code)
    except BrokenPipeError:
        _silence_stdout()
        return EXIT_SIGINT
    except KeyboardInterrupt:
        return _report_error(
            CancelError("사용자 인터럽트로 중단되었습니다", code="SG-C002"), json_mode, EXIT_CANCELLED
        )
    except FileNotFoundError as exc:
        return _report_error(
            UsageError(f"파일을 찾을 수 없습니다: {exc.filename}", code="SG-U005", detail=exc.filename),
            json_mode,
            EXIT_USAGE,
        )
    except PermissionError as exc:
        return _report_error(StoreError(f"권한이 없습니다: {exc}", code="SG-S001"), json_mode, EXIT_STORE)
    except (ValueError, RecursionError) as exc:
        return _report_error(UsageError(f"입력이 올바르지 않습니다: {exc}", code="SG-U001"), json_mode, EXIT_USAGE)
    except OSError as exc:
        return _report_error(StoreError(f"입출력 오류: {exc}", code="SG-S001"), json_mode, EXIT_STORE)
    except Exception as exc:  # noqa: BLE001 - CLI 최후 방어선(SG-03)
        return _report_error(
            StreamGuardError(f"내부 오류: {exc}", code="SG-X001"), json_mode, EXIT_INTERNAL
        )


if __name__ == "__main__":
    raise SystemExit(main())
