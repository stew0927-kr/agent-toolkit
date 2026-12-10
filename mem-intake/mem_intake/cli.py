"""cli.py — argparse·명령 디스패치·파일 경계·렌더·종료 코드."""
from __future__ import annotations

import argparse
import hashlib
import sqlite3
import io
import json
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import __version__
from .models import (
    BatchReport, Candidate, InputError, IntegrityError_, InternalError, LedgerError,
    MIError, PolicyError, Severity, StoreError, UsageError, canonical_json,
    compute_expires_at, now_utc, parse_ts, to_kst, days_between, Decision,
)
from . import drift as drift_mod
from . import gate
from . import ledger
from .simhash import make_key

CLI_SCHEMA = "mi-cli/1"
_NAME = "mem-intake"
_ARGV: list[str] = []                    # main()이 채운다(_fail 은 인자 목록을 모른다)
MAX_CHAIN_LIMIT = 1000000


# ==========================================================================
# 스트림·출력
# ==========================================================================
def _reconfigure_streams() -> None:
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            continue
        reconf = getattr(stream, "reconfigure", None)
        if reconf is None:
            continue
        try:
            reconf(encoding="utf-8", errors="replace")
        except (ValueError, OSError):               # pragma: no cover
            pass


def _color_enabled(a: argparse.Namespace) -> bool:
    if getattr(a, "no_color", False):
        return False
    return bool(getattr(sys.stdout, "isatty", lambda: False)())


def sanitize_preview(text: str, *, limit: int = 160,
                     mask: Sequence[str] = ()) -> str:
    """제어·C1·bidi·zero-width 무력화 + 시크릿 마스킹 + 절단."""
    if text is None:
        return ""
    out: list[str] = []
    for ch in str(text):
        code = ord(ch)
        if code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            if ch == "\n":
                out.append("⏎")
            elif ch == "\t":
                out.append(" ")
            else:
                out.append(f"\\x{code:02x}")
            continue
        if 0x202A <= code <= 0x202E or 0x2066 <= code <= 0x2069:
            continue
        if code in (0x200B, 0x200C, 0x200D, 0xFEFF):
            continue
        out.append(ch)
    s = "".join(out)
    if "secret" in mask or not mask:
        s = re.sub(r"ghp_[A-Za-z0-9]{20,}", "«redacted»", s)
        s = re.sub(r"sk-[A-Za-z0-9]{16,}", "«redacted»", s)
        s = re.sub(r"AKIA[0-9A-Z]{16}", "«redacted»", s)
    if "long_hex" in mask or not mask:
        s = re.sub(r"\b[0-9a-fA-F]{32,}\b", "«redacted»", s)
    if limit and len(s) > limit:
        s = s[: max(0, limit - 1)] + "…"
    return s


def _width(text: str) -> int:
    total = 0
    for ch in text:
        total += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return total


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _width(text))


def _commas(n: Any) -> str:
    try:
        return f"{int(n):,}"
    except (TypeError, ValueError):
        return str(n)


def _h(value: str | None) -> str:
    return (value or "-")[:8] + "…" if value else "-"


def write_atomic(path: Path, text: str) -> str:
    """같은 디렉터리 임시 파일 → fsync → os.replace(재시도)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    tmp = p.with_name(p.name + f".tmp{os.getpid()}")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise StoreError("MI-S006", f"임시 파일을 쓸 수 없습니다: {p.name}",
                         hint=str(exc)) from exc
    last: Exception | None = None
    for delay in (0.0, 0.05, 0.15, 0.40):
        if delay:
            time.sleep(delay)
        try:
            os.replace(tmp, p)
            return hashlib.sha256(data).hexdigest()
        except PermissionError as exc:
            last = exc
            continue
    try:
        tmp.unlink()
    except OSError:
        pass
    raise StoreError("MI-S006", f"파일을 교체할 수 없습니다: {p.name}",
                     hint=str(last) if last else "")


def _json_line(obj: Mapping[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# ==========================================================================
# 파서
# ==========================================================================
class _Parser(argparse.ArgumentParser):
    def error(self, message: str):                  # noqa: D401
        raise UsageError("MI-U001", message, hint=f"{_NAME} --help")


def _add_global(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    d = argparse.SUPPRESS if suppress else None
    def default(v):
        return argparse.SUPPRESS if suppress else v
    parser.add_argument("--db", default=default(None), metavar="PATH")
    parser.add_argument("--root", default=default(None), metavar="PATH")
    parser.add_argument("--policy", default=default(None), metavar="PATH")
    parser.add_argument("--set", action="append", dest="set_items",
                        default=default(None), metavar="KEY=VALUE")
    parser.add_argument("--json", action="store_true", default=default(False))
    parser.add_argument("--quiet", action="store_true", default=default(False))
    parser.add_argument("--verbose", action="store_true", default=default(False))
    parser.add_argument("--no-color", action="store_true", default=default(False))
    parser.add_argument("--now", default=default(None), metavar="TS")


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog=_NAME, allow_abbrev=False,
                description="기억 쓰기 입구 게이트 (stdlib only)")
    _add_global(p, suppress=False)
    p.add_argument("--version", action="store_true")
    sub = p.add_subparsers(dest="command", parser_class=_Parser)

    s = sub.add_parser("init", allow_abbrev=False)
    _add_global(s, suppress=True)

    s = sub.add_parser("intake", allow_abbrev=False)
    _add_global(s, suppress=True)
    s.add_argument("--from-json")
    s.add_argument("--subject")
    s.add_argument("--claim")
    s.add_argument("--kind")
    s.add_argument("--layer")
    s.add_argument("--confidence")
    s.add_argument("--ttl-days", dest="ttl_days", type=int)
    s.add_argument("--verified-at", dest="verified_at")
    s.add_argument("--source")
    s.add_argument("--quote")
    s.add_argument("--line", type=int)
    s.add_argument("--sha256")
    s.add_argument("--supersedes")
    s.add_argument("--tag", action="append", dest="tags")
    s.add_argument("--re-readable", dest="re_readable")
    s.add_argument("--unknowns")
    s.add_argument("--note")
    s.add_argument("--batch-id", dest="batch_id")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--strict", action="store_true")
    s.add_argument("--allow-re-readable", action="store_true", dest="allow_re_readable")
    s.add_argument("--allow-coexist", action="store_true", dest="allow_coexist")
    s.add_argument("--reason")
    s.add_argument("--expect-head", dest="expect_head")
    s.add_argument("--expect-policy-sha", dest="expect_policy_sha")
    s.add_argument("--allow-cp949", action="store_true", dest="allow_cp949")
    s.add_argument("--format", choices=("text", "md", "json"), default="text")
    s.add_argument("--out")

    s = sub.add_parser("drift", allow_abbrev=False)
    _add_global(s, suppress=True)
    s.add_argument("--fix-list", dest="fix_list")
    s.add_argument("--only", action="append", dest="only")
    s.add_argument("--reverify-id", dest="reverify_id")
    s.add_argument("--retire", action="store_true")
    s.add_argument("--allow-cp949", action="store_true", dest="allow_cp949")
    s.add_argument("--format", choices=("text", "md", "json"), default="text")
    s.add_argument("--out")

    s = sub.add_parser("gc", allow_abbrev=False)
    _add_global(s, suppress=True)
    s.add_argument("--retire-expired", action="store_true", dest="retire_expired")
    s.add_argument("--apply-promotions", action="store_true", dest="apply_promotions")
    s.add_argument("--dry-run", action="store_true", dest="dry_run")
    s.add_argument("--format", choices=("text", "md", "json"), default="text")
    s.add_argument("--out")

    s = sub.add_parser("history", allow_abbrev=False)
    _add_global(s, suppress=True)
    s.add_argument("--live", action="store_true")
    s.add_argument("--expired", action="store_true")
    s.add_argument("--retired", action="store_true")
    s.add_argument("--all", action="store_true")
    s.add_argument("--subject")
    s.add_argument("--kind")
    s.add_argument("--layer")
    s.add_argument("--decision")
    s.add_argument("--match")
    s.add_argument("--stats", action="store_true")
    s.add_argument("--last", type=int, default=20)
    s.add_argument("--format", choices=("text", "md", "json"), default="text")
    s.add_argument("--out")

    s = sub.add_parser("verify-chain", allow_abbrev=False)
    _add_global(s, suppress=True)
    s.add_argument("--limit", type=int, default=50000)
    s.add_argument("--full", action="store_true")
    s.add_argument("--expect-head", dest="expect_head")

    s = sub.add_parser("export-bridge", allow_abbrev=False)
    _add_global(s, suppress=True)
    s.add_argument("--for", dest="for_")
    s.add_argument("--out")
    s.add_argument("--kinds")
    s.add_argument("--include-state", action="store_true", dest="include_state")
    s.add_argument("--min-layer", dest="min_layer")
    s.add_argument("--since")
    s.add_argument("--no-detail", action="store_true", dest="no_detail")

    s = sub.add_parser("selftest", allow_abbrev=False)
    _add_global(s, suppress=True)
    s.add_argument("--keep", action="store_true")
    s.add_argument("--inject-failure", action="store_true", dest="inject_failure")

    s = sub.add_parser("doctor", allow_abbrev=False)
    _add_global(s, suppress=True)
    s.add_argument("--fix-fts", action="store_true", dest="fix_fts")

    s = sub.add_parser("version", allow_abbrev=False)
    _add_global(s, suppress=True)
    p.set_defaults(command=None)
    return p


@dataclass(frozen=True, slots=True)
class GlobalOptions:
    db: Path | None
    root: Path
    policy: Path | None
    as_json: bool
    quiet: bool
    verbose: bool
    no_color: bool
    now: str
    set_items: tuple[str, ...]


def _resolve_global(a: argparse.Namespace, *,
                    offset_minutes: int = 540) -> GlobalOptions:
    root_arg = getattr(a, "root", None)
    root = drift_mod.resolve_root(Path(root_arg) if root_arg else None)
    now_arg = getattr(a, "now", None)
    if now_arg:
        try:
            now = parse_ts(now_arg, local_offset_minutes=int(offset_minutes))
        except MIError as exc:
            raise UsageError("MI-U008", f"--now 형식이 올바르지 않습니다: {now_arg!r}",
                             hint="2026-12-11T00:00:00Z 또는 2026-12-11",
                             exit_code=2) from exc
    else:
        now = now_utc()
    db = Path(getattr(a, "db", None)) if getattr(a, "db", None) else None
    pol = Path(getattr(a, "policy", None)) if getattr(a, "policy", None) else None
    return GlobalOptions(
        db=db, root=root, policy=pol, as_json=bool(getattr(a, "json", False)),
        quiet=bool(getattr(a, "quiet", False)), verbose=bool(getattr(a, "verbose", False)),
        no_color=bool(getattr(a, "no_color", False)), now=now,
        set_items=tuple(getattr(a, "set_items", None) or ()),
    )


# ==========================================================================
# main
# ==========================================================================
COMMANDS = {
    "init": "cmd_init", "intake": "cmd_intake", "drift": "cmd_drift",
    "gc": "cmd_gc", "history": "cmd_history", "verify-chain": "cmd_verify_chain",
    "export-bridge": "cmd_export_bridge", "selftest": "cmd_selftest",
    "doctor": "cmd_doctor", "version": "cmd_version",
}


def main(argv: Sequence[str] | None = None) -> int:
    _reconfigure_streams()
    global _ARGV
    _ARGV = [str(a) for a in (argv if argv is not None else sys.argv[1:])]
    command = "cli"
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        command = getattr(args, "command", None) or "version"
        if getattr(args, "version", False) and not getattr(args, "command", None):
            return cmd_version(args)
        if command not in COMMANDS:
            return cmd_version(args)
        fn = globals()[COMMANDS[command]]
        return int(fn(args))
    except UsageError as exc:
        return _fail(command, exc)
    except MIError as exc:
        return _fail(command, exc)
    except KeyboardInterrupt:                       # pragma: no cover
        try:
            sys.stderr.write("mem-intake: interrupted\n")
        except Exception:
            pass
        return 130
    except BrokenPipeError:                         # pragma: no cover
        return 1
    except sqlite3.Error as exc:                    # noqa: F821
        return _fail(command, LedgerError("MI-L005", f"원장 오류: {exc}",
                                          hint="mem-intake doctor"))
    except Exception as exc:                        # pragma: no cover - 최후 방어
        if "--verbose" in (argv if argv is not None else sys.argv[1:]):
            import traceback
            traceback.print_exc()
        err = InternalError("MI-X001", f"예상 못 한 오류: {type(exc).__name__}: {exc}")
        return _fail(command, err)


def _fail(command: str, exc: MIError) -> int:
    as_json = "--json" in _ARGV
    if as_json:
        error = {"code": exc.code, "message": exc.message}
        if exc.hint:
            error["hint"] = exc.hint
        if exc.detail:
            error["detail"] = exc.detail.get("public", exc.detail)
            if "line" in exc.detail:
                error["line"] = exc.detail["line"]
        payload = {"ok": False, "command": command, "schema": CLI_SCHEMA,
                   "error": error}
        sys.stdout.write(_json_line(payload) + "\n")
    else:
        sys.stderr.write(f"{_NAME}: {exc.code} {exc.message}\n")
        if exc.hint:
            sys.stderr.write(f"  hint: {exc.hint}\n")
    return int(exc.exit_code)


def _emit(a: argparse.Namespace, command: str,
          data: Mapping[str, Any]) -> None:
    fmt = getattr(a, "format", "text") or "text"
    as_json = bool(getattr(a, "json", False))
    if as_json or fmt == "json":
        clean = {k: v for k, v in data.items() if not str(k).startswith("_")}
        sys.stdout.write(_json_line({"ok": True, "command": command,
                                     "schema": CLI_SCHEMA, "data": clean}) + "\n")
        return
    text = data.get("_text")
    if fmt == "md":
        text = data.get("_md") or render_markdown(command, data)
    if text is None:
        text = render_markdown(command, data)
    out = getattr(a, "out", None)
    if out and out != "-":
        g = _resolve_global(a)
        target = _resolve_out(g.root, out)
        write_atomic(target, text if text.endswith("\n") else text + "\n")
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _g_now(a: argparse.Namespace, g: GlobalOptions, policy) -> GlobalOptions:
    """`--now` 를 정책 `time.local_offset_minutes` 로 다시 해석한다(§3.6·D24)."""
    if not getattr(a, "now", None):
        return g
    return _resolve_global(a, offset_minutes=policy.time.local_offset_minutes)


def _require_ledger(db: Path) -> None:
    """원장이 없거나 비었으면 그 자리에서 멈춘다(MI-L001/MI-L002)."""
    ident = ledger.identify(db)
    if ident.kind == "missing":
        raise LedgerError("MI-L001", "원장 파일이 없습니다", hint="mem-intake init")
    if ident.kind == "empty":
        raise LedgerError("MI-L002", "원장이 비었습니다(0바이트 또는 빈 스키마)",
                          hint="mem-intake init")
    if ident.kind in ("not_ours", "future", "corrupt"):
        raise LedgerError({"not_ours": "MI-L003", "future": "MI-L004",
                           "corrupt": "MI-L005"}[ident.kind],
                          "원장을 사용할 수 없습니다", hint="mem-intake doctor")


def _resolve_out(root: Path, out: str) -> Path:
    p = Path(out).expanduser()
    if not p.is_absolute():
        p = Path(root) / p
    parent = p.parent.resolve()
    import os as _os
    try:
        if _os.path.commonpath([str(parent), str(Path(root).resolve())]) != str(Path(root).resolve()):
            raise StoreError("MI-S002", f"root 밖 경로: {out}")
    except ValueError:
        raise StoreError("MI-S002", f"root 밖 경로: {out}") from None
    return p


# ==========================================================================
# init
# ==========================================================================
def cmd_init(a: argparse.Namespace) -> int:
    if getattr(a, "now", None):
        raise UsageError("MI-U004", "init은 --now를 받지 않습니다")
    g = _resolve_global(a)
    policy = gate.load_policy(path=g.policy, root=g.root, set_items=g.set_items)
    db = ledger.resolve_db_path(g.db, g.root)
    result = ledger.initialize(db, root=g.root, policy=policy)
    data = {
        "db": str(result["path"]), "created": bool(result["created"]),
        "schema_version": result["schema_version"], "root": str(g.root),
        "policy_sha256": result["policy_sha256"], "tables": result["tables"],
        "triggers": result["triggers"], "fts5": result["fts5"],
    }
    try:
        rel = str(Path(data["db"]).relative_to(g.root))
    except ValueError:
        rel = Path(data["db"]).name
    if result["created"]:
        line = f"initialized  {rel}  schema 1  tables 9  fts5 1  triggers 20  policy {policy.sha256[:8]}…"
    else:
        line = f"already initialized  {rel}  schema 1"
    data["_text"] = line
    _emit(a, "init", data)
    return 0


# ==========================================================================
# intake
# ==========================================================================
def _validate_intake(a: argparse.Namespace, *, policy) -> None:
    if a.from_json and (a.subject or a.claim or a.kind):
        raise UsageError("MI-U002", "--from-json과 단건 인자는 함께 쓸 수 없습니다")
    if a.allow_re_readable and a.allow_coexist:
        raise UsageError("MI-U002", "--allow-re-readable과 --allow-coexist는 배타입니다")
    if a.strict and (a.allow_re_readable or a.allow_coexist or a.reason):
        raise UsageError("MI-U002", "--strict는 우회 플래그·사유와 함께 쓸 수 없습니다")
    if not a.from_json:
        missing = [n for n, v in (("--subject", a.subject), ("--claim", a.claim),
                                  ("--kind", a.kind)) if not v]
        if missing:
            raise UsageError("MI-U003", f"단건 intake에 필수가 빠졌습니다: {', '.join(missing)}")
    if a.supersedes and not re.fullmatch(r"[0-9a-f]{16}", a.supersedes.lower()):
        raise UsageError("MI-U007", "--supersedes는 16자 hex 사실 id입니다")
    if a.expect_head is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", a.expect_head):
        raise UsageError("MI-U004", "--expect-head는 64자 hex 체인 머리입니다",
                         hint="verify-chain --json 의 head 값을 그대로 주세요")
    if a.batch_id and not re.fullmatch(r"b-[0-9a-f]{8}", a.batch_id):
        raise UsageError("MI-U009", "--batch-id는 'b-' + 8자 hex입니다")
    if a.allow_coexist and not policy.gate.allow_coexist:
        raise UsageError("MI-U004", "이 정책은 --allow-coexist를 허용하지 않습니다",
                         hint="--set gate.allow_coexist=true 로 켤 수 있습니다")
    if (a.allow_re_readable or a.allow_coexist):
        if not a.reason or len(a.reason.strip()) < 40:
            raise UsageError("MI-U005", "우회에는 --reason 40자 이상이 필요합니다")
    elif a.reason:
        raise UsageError("MI-U004", "--reason은 우회 플래그와 함께만 씁니다")
    if a.kind is not None and a.kind not in gate.KINDS:
        raise UsageError("MI-U004", f"kind 값이 올바르지 않습니다: {a.kind}")
    if a.layer is not None and a.layer not in gate.LAYERS:
        raise UsageError("MI-U004", f"layer 값이 올바르지 않습니다: {a.layer}")
    if a.confidence is not None and a.confidence not in gate.CONFIDENCES:
        raise UsageError("MI-U004", f"confidence 값이 올바르지 않습니다: {a.confidence}")
    if a.ttl_days is not None and not (-10000 <= a.ttl_days <= 10000):
        raise UsageError("MI-U004", "--ttl-days 범위 밖")


def _read_input(a: argparse.Namespace, g: GlobalOptions, policy,
                now: str) -> tuple[tuple[Candidate, ...], str, str]:
    limit = policy.limits.max_json_bytes
    if a.from_json:
        if a.from_json == "-":
            raw = sys.stdin.read()
            form_hint = "auto"
        else:
            path = drift_mod.resolve_input(g.root, a.from_json)
            try:
                data = path.read_bytes()
            except OSError as exc:
                raise InputError("MI-V001", f"입력 파일을 읽을 수 없습니다: {a.from_json}",
                                 hint=str(exc)) from exc
            if len(data) > limit:
                raise InputError("MI-V002", f"입력 {len(data):,}바이트 (최대 {limit:,})")
            try:
                raw = data.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise InputError("MI-V006", "입력이 UTF-8이 아닙니다",
                                 hint="파일을 UTF-8로 저장하세요") from exc
            form_hint = "auto"
        if len(raw.encode("utf-8")) > limit:
            raise InputError("MI-V002", f"입력이 {limit:,}바이트를 넘습니다")
        form = "auto"
        if form_hint == "auto":
            try:
                obj = json.loads(raw)
            except RecursionError as exc:
                raise InputError("MI-V006", "JSON 중첩이 너무 깊습니다",
                                 hint="입력 구조를 평탄하게 만드세요") from exc
            except ValueError:
                form = "jsonl"
            else:
                form = "json" if isinstance(obj, dict) else "jsonl"
        candidates, content_sha = gate.parse_batch(raw, form=form, now=now, policy=policy)
        return candidates, form, content_sha
    obj: dict[str, Any] = {"subject": a.subject, "claim": a.claim, "kind": a.kind}
    if a.layer:
        obj["layer"] = a.layer
    if a.confidence:
        obj["confidence"] = a.confidence
    if a.verified_at:
        obj["verified_at"] = a.verified_at
    if a.ttl_days is not None:
        obj["ttl_days"] = a.ttl_days
    if a.source or a.quote:
        source: dict[str, Any] = {}
        if a.source:
            source["path"] = a.source
        if a.quote:
            source["quote"] = a.quote
        if a.line is not None:
            source["line"] = a.line
        if a.sha256:
            source["sha256"] = a.sha256
        obj["source"] = source
    if a.supersedes:
        obj["supersedes"] = a.supersedes.lower()
    if a.tags:
        obj["tags"] = list(a.tags)
    if a.re_readable:
        obj["re_readable"] = a.re_readable
    if a.unknowns:
        obj["unknowns"] = a.unknowns
    if a.note:
        obj["note"] = a.note
    cand = gate.parse_candidate(obj, seq=1, now=now, policy=policy)
    sha = hashlib.sha256((cand.raw_json + "\n").encode("utf-8")).hexdigest()
    return (cand,), "args", sha


def cmd_intake(a: argparse.Namespace) -> int:
    started = time.monotonic()
    g = _resolve_global(a)
    policy = gate.load_policy(path=g.policy, root=g.root, set_items=g.set_items)
    g = _g_now(a, g, policy)
    _validate_intake(a, policy=policy)
    if a.expect_policy_sha and a.expect_policy_sha != policy.sha256:
        raise PolicyError("MI-P004", "정책 해시가 --expect-policy-sha와 다릅니다",
                          detail={"policy_sha256": policy.sha256})
    now = g.now
    if a.out and a.from_json and a.from_json != "-" and a.out != "-":
        try:
            if _resolve_out(g.root, a.out).resolve() == drift_mod.resolve_input(
                    g.root, a.from_json).resolve():
                raise StoreError("MI-S005", "--out이 입력 파일과 같습니다")
        except StoreError as exc:
            if exc.code == "MI-S005":
                raise
    candidates, form, content_sha = _read_input(a, g, policy, now)
    batch_id = a.batch_id or ("b-" + content_sha[:8])
    db = ledger.resolve_db_path(g.db, g.root)
    warnings: list[str] = []

    ident = ledger.identify(db)
    if ident.kind in ("not_ours", "future", "corrupt"):
        raise LedgerError({"not_ours": "MI-L003", "future": "MI-L004",
                           "corrupt": "MI-L005"}[ident.kind],
                          "원장을 사용할 수 없습니다", hint="mem-intake doctor")
    ledger_missing = ident.kind in ("missing", "empty")
    if ledger_missing and not a.dry_run:
        if ident.kind == "empty":
            raise LedgerError("MI-L002", "원장이 비었습니다(0바이트 또는 빈 스키마)",
                              hint="mem-intake init")
        raise LedgerError("MI-L001", "원장 파일이 없습니다",
                          hint="mem-intake init")

    reader_cache: dict[str, Any] = {}

    def reader(rel: str):
        src = drift_mod.read_source(g.root, rel, max_bytes=policy.drift.max_file_bytes,
                                    allow_cp949=bool(a.allow_cp949))
        if src.encoding == "cp949":
            warnings.append("cp949_fallback")
        reader_cache[src.path] = src
        return src

    subs: dict[str, Any] = {}
    subjects: dict[str, str] = {}
    for cand in candidates:
        key = make_key(cand, policy)
        subs.setdefault(key.fact_id, cand.supersedes)
        subjects.setdefault(key.fact_id, cand.subject)

    if ledger_missing:
        warnings.append("ledger_missing")
        _neighborhood = lambda key, kind: ledger.Neighborhood()
        report = gate.evaluate(candidates, policy=policy, now=now,
                               neighborhood_fn=_neighborhood, reader=reader,
                               strict=a.strict, allow_re_readable=a.allow_re_readable,
                               allow_coexist=a.allow_coexist, reason=a.reason or "",
                               batch_id=batch_id, form=form,
                               elapsed_ms=int((time.monotonic() - started) * 1000))
    else:
        with ledger.connect(db, mode="ro") as con:
            ledger.ensure_schema(con)
            tail = ledger.verify_tail(db, n=policy.limits.chain_verify_tail)
            if not tail.ok:
                raise IntegrityError_("MI-I901", "감사 체인이 깨졌습니다 — 기록을 거부합니다",
                                      hint="verify-chain --json 으로 first_bad_seq 확인",
                                      detail={"first_bad_seq": tail.first_bad_seq})
            if a.expect_head:
                full = ledger.verify_chain(db, full=True)
                if not full.ok:
                    raise IntegrityError_("MI-I901", "감사 체인이 깨졌습니다",
                                          detail={"first_bad_seq": full.first_bad_seq})
                if full.head.lower() != a.expect_head.lower():
                    raise IntegrityError_("MI-L011", "--expect-head와 체인 머리가 다릅니다",
                                          hint="원장이 교체됐을 수 있습니다")
            existing = ledger.find_batch(con, batch_id, content_sha256=content_sha)
            if existing is not None:
                if existing.content_sha256 != content_sha:
                    if a.batch_id:
                        raise InputError(
                            "MI-V007",
                            "--batch-id가 이미 있는 배치와 내용이 다릅니다",
                            hint="다른 --batch-id를 쓰거나 배치를 고치세요")
                    raise InputError("MI-V007", "같은 배치 id에 다른 내용입니다")
                if existing.batch_id != batch_id:
                    warnings.append("batch_id_differs")
                report = ledger.replay_batch(con, existing.batch_id, policy=policy)
                data = report.to_json()
                data["warnings"] = list(dict.fromkeys(list(report.warnings) + warnings))
                data["_text"] = render_intake(report, g=g, policy=policy,
                                              candidates=candidates,
                                              warnings=data["warnings"],
                                              color=_color_enabled(a))
                _emit(a, "intake", data)
                return int(report.exit_code)

            def _nbh(key, kind):
                return ledger.neighborhood(con, key, subject=subjects.get(key.fact_id, ""),
                                           kind=kind, now=now, policy=policy,
                                           explicit_id=subs.get(key.fact_id))
            report = gate.evaluate(candidates, policy=policy, now=now,
                                   neighborhood_fn=_nbh, reader=reader,
                                   strict=a.strict, allow_re_readable=a.allow_re_readable,
                                   allow_coexist=a.allow_coexist, reason=a.reason or "",
                                   batch_id=batch_id, form=form,
                                   elapsed_ms=int((time.monotonic() - started) * 1000))

    if a.dry_run:
        report = replace(report, recorded=False,
                         warnings=tuple(dict.fromkeys(warnings)))
    else:
        keys = [make_key(c, policy) for c in candidates]
        sources = [ledger.SourceMeta(path=p, sha256=s.sha256, bytes_=s.bytes_,
                                     line_count=s.line_count, read=True)
                   for p, s in reader_cache.items()]
        result = ledger.record_batch(
            db, report=report, policy=policy, candidates=candidates,
            verdicts=report.verdicts, source_rows=sources,
            args={"content_sha256": content_sha,
                  "input_path": (a.from_json if a.from_json and a.from_json != "-" else None)},
            elapsed_ms=report.elapsed_ms, dry_run=False, keys=keys,
            verify_tail_n=policy.limits.chain_verify_tail,
            expect_head=(a.expect_head.lower() if a.expect_head else None))
        warnings.extend(result.warnings)
        report = replace(report, recorded=result.recorded,
                         chain_head=result.chain_head or None,
                         audit_seq=result.audit_seq or None,
                         warnings=tuple(dict.fromkeys(warnings)))
    data = report.to_json()
    data["warnings"] = list(report.warnings)
    if a.dry_run:
        data["_text"] = render_intake(report, g=g, policy=policy,
                                      candidates=candidates,
                                      warnings=list(report.warnings),
                                      color=_color_enabled(a))
        _emit(a, "intake", data)
        return int(report.exit_code)
    data["_text"] = render_intake(report, g=g, policy=policy,
                                  candidates=candidates,
                                  warnings=list(report.warnings),
                                  color=_color_enabled(a))
    _emit(a, "intake", data)
    return int(report.exit_code)


# ==========================================================================
# drift
# ==========================================================================
def cmd_drift(a: argparse.Namespace) -> int:
    g = _resolve_global(a)
    policy = gate.load_policy(path=g.policy, root=g.root, set_items=g.set_items)
    g = _g_now(a, g, policy)
    db = ledger.resolve_db_path(g.db, g.root)
    _require_ledger(db)
    only = tuple(a.only or ())
    for code in only:
        if code not in drift_mod.CODES:
            raise UsageError("MI-U004", f"모르는 드리프트 코드입니다: {code}",
                             hint="DR701·DR702·DR703·DR704·DR705")
    reader = drift_mod.reader_for(g.root, max_bytes=policy.drift.max_file_bytes,
                                  allow_cp949=bool(a.allow_cp949))
    warnings: list[str] = []
    with ledger.connect(db, mode="ro") as con:
        ledger.ensure_schema(con)
        if a.reverify_id:
            if not re.fullmatch(r"[0-9a-f]{16}", a.reverify_id.lower()):
                raise UsageError("MI-U004", f"사실 id는 16자 hex입니다: {a.reverify_id}",
                                 hint="history --retired 로 id를 확인하세요")
            fact = ledger.get_fact(con, a.reverify_id)
            if fact is None:
                raise UsageError("MI-U004", f"사실 {a.reverify_id}가 없습니다",
                                 hint="history --retired 로 id를 확인하세요")
            views = tuple(v for v in ledger.all_fact_views(con) if v.id == a.reverify_id)
        else:
            views = ledger.live_facts_for_drift(con, now=g.now,
                                                limit=policy.drift.max_facts)
        findings = drift_mod.scan(views, root=g.root, reader=reader, policy=policy,
                                  now=g.now, only=only)
    block = sum(1 for f in findings if str(f.severity) == "BLOCK")
    warn = sum(1 for f in findings if str(f.severity) == "WARN")
    exit_code = 20 if block else (10 if warn else 0)
    recorded = False
    chain_head = None
    if a.retire and findings:
        targets = [f for f in findings if f.code in ("DR702", "DR703")]
        if targets:
            with ledger.connect(db, mode="rw") as con:
                with ledger.transaction(con) as tx:
                    for f in targets:
                        code = ("SOURCE_QUOTE_GONE" if f.code == "DR702"
                                else "SOURCE_MISSING")
                        ledger.retire_fact(tx, f.fact_id, reason_code=code,
                                           reason=f"{f.code} {f.subject}", at=now_utc())
                    recorded = True
                    chain_head = tx.execute(
                        "SELECT entry_hash FROM audit_events ORDER BY seq DESC LIMIT 1"
                    ).fetchone()[0]
    # §7.2: 바뀜을 관측한 **새 원문 버전**을 mem_sources에 남긴다(관측 이력).
    # 원장을 고치지는 않는다(사실은 그대로). 읽기 전용 매체면 경고만 하고 넘어간다.
    observed = sorted({(f.source_path, f.current_sha) for f in findings
                       if f.code in ("DR701", "DR702") and f.current_sha})
    if observed:
        try:
            with ledger.connect(db, mode="rw") as con:
                with ledger.transaction(con) as tx:
                    for path, sha in observed:
                        src = reader(path)
                        ledger.ensure_source(tx, path=src.path, sha256=src.sha256,
                                             bytes_=src.bytes_, line_count=src.line_count,
                                             at=now_utc())
                    ledger.append_audit(
                        tx, kind="drift", ref_kind="", ref_id="", subject="-",
                        detail={"findings": len(findings), "sources": len(observed)},
                        at=now_utc())
        except (MIError, StoreError, OSError, sqlite3.Error):
            warnings.append("source_record_skipped")
    fix_list_path = None
    truncated = len(findings) > policy.limits.max_fixlist_records
    shown = findings[: policy.limits.max_fixlist_records]
    if a.fix_list:
        text = drift_mod.render_fix_list(shown, now=g.now, policy=policy,
                                         truncated=truncated, source_facts=len(views))
        fix_list_path = str(a.fix_list)
        _write_out(g.root, a.fix_list, text)
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.code] = counts.get(f.code, 0) + 1
    data = {"schema": "mi-drift/1", "scanned": len(views),
            "findings": [f.to_json() for f in shown], "counts": counts,
            "exit_code": exit_code, "fix_list": fix_list_path,
            "recorded": recorded, "chain_head": chain_head,
            "truncated": truncated, "warnings": list(dict.fromkeys(warnings))}
    data["_text"] = render_drift(data, g=g, policy=policy,
                                 color=_color_enabled(a))
    _emit(a, "drift", data)
    return exit_code


def _write_out(root: Path, out: str, text: str) -> None:
    if out == "-":
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
        return
    write_atomic(_resolve_out(root, out), text)


# ==========================================================================
# gc
# ==========================================================================
def cmd_gc(a: argparse.Namespace) -> int:
    g = _resolve_global(a)
    policy = gate.load_policy(path=g.policy, root=g.root, set_items=g.set_items)
    g = _g_now(a, g, policy)
    db = ledger.resolve_db_path(g.db, g.root)
    if a.retire_expired and a.apply_promotions:
        raise UsageError("MI-U002", "--retire-expired와 --apply-promotions는 배타입니다")
    _require_ledger(db)
    reader = drift_mod.reader_for(g.root, max_bytes=policy.drift.max_file_bytes)
    with ledger.connect(db, mode="ro") as con:
        ledger.ensure_schema(con)
        expired = ledger.expired_facts(con, now=g.now)
        grace_candidates = ledger.expired_facts(con, now=g.now,
                                                grace_days=policy.gc.retire_grace_days)
        expiring = ledger.expiring_facts(con, now=g.now,
                                        window_days=policy.gc.expiring_window_days)
        conflicts = ledger.slot_conflicts(con, now=g.now)
        promotes = list(ledger.promotion_candidates(con, now=g.now, policy=policy))
        l2l3 = ledger.current_layer_facts(con, now=g.now, layers=("L2", "L3"))
        drift_findings = drift_mod.scan(l2l3, root=g.root, reader=reader,
                                        policy=policy, now=g.now,
                                        only=("DR702", "DR703"))
        if promotes:
            # §2.6 승격 조건에 "드리프트 없음"이 포함된다: 근거가 사라진 사실은 승격하지 않는다.
            ids = {p["id"] for p in promotes}
            l1 = tuple(v for v in ledger.current_layer_facts(con, now=g.now,
                                                            layers=("L1",)) if v.id in ids)
            drifted = {f.fact_id for f in drift_mod.scan(l1, root=g.root, reader=reader,
                                                        policy=policy, now=g.now)}
            promotes = [p for p in promotes if p["id"] not in drifted]
    demotes = [{"id": f.fact_id, "subject": f.subject, "code": f.code}
               for f in drift_findings]
    exit_code = 20 if conflicts else (10 if (expired or expiring or promotes or demotes) else 0)
    applied: list[dict[str, Any]] = []
    if a.dry_run:
        if a.retire_expired:
            applied = [{"id": r["id"], "action": "retire", "dry_run": True}
                       for r in grace_candidates]
        elif a.apply_promotions:
            applied = ([{"id": p["id"], "action": "promote", "dry_run": True}
                        for p in promotes]
                       + [{"id": d["id"], "action": "demote", "dry_run": True}
                          for d in demotes])
    if not a.dry_run and (a.retire_expired or a.apply_promotions):
        with ledger.connect(db, mode="rw") as con:
            ledger.ensure_schema(con)
            with ledger.transaction(con) as tx:
                policy_id = ledger.ensure_policy(tx, policy, at=now_utc())
                if a.retire_expired:
                    for row in grace_candidates:
                        ledger.retire_fact(tx, row["id"], reason_code="TTL_EXPIRED",
                                           reason=f"expired {row['expires_at']}",
                                           at=now_utc())
                        applied.append({"id": row["id"], "action": "retire"})
                if a.apply_promotions:
                    for p in promotes:
                        new_id = ledger.promote_fact(
                            tx, p["id"], relation="promote", lay="L2",
                            ttl_days=_promote_ttl(p, policy), reason_code="REPEATED",
                            reason=f"{p['writes']} writes · {p['sources']} sources",
                            at=now_utc(), policy_id=policy_id)
                        applied.append({"id": new_id, "from": p["id"],
                                        "action": "promote"})
                    for d in demotes:
                        new_id = ledger.promote_fact(
                            tx, d["id"], relation="demote", lay="L1",
                            ttl_days=int(policy.gc.demote_ttl_days),
                            reason_code=d["code"], reason=f"{d['code']} drift",
                            at=now_utc(), policy_id=policy_id)
                        applied.append({"id": new_id, "from": d["id"],
                                        "action": "demote"})
    data = {"schema": "mi-gc/1", "expired": len(expired),
            "expiring": [dict(r) for r in expiring], "promote": promotes,
            "demote": demotes, "applied": applied, "exit_code": exit_code,
            "slot_conflicts": [dict(r) for r in conflicts],
            "chain_head": None, "dry_run": bool(a.dry_run)}
    data["_text"] = render_gc(data, g=g, policy=policy, color=_color_enabled(a))
    _emit(a, "gc", data)
    return exit_code


def _promote_ttl(p: Mapping[str, Any], policy) -> int:
    base = int(policy.ttl.default_days.get("fact", 90))
    cap = int(policy.ttl.max_days.get("fact", 365))
    return min(cap, base * int(policy.gc.promote_ttl_multiplier))


# ==========================================================================
# history
# ==========================================================================
def cmd_history(a: argparse.Namespace) -> int:
    g = _resolve_global(a)
    policy = gate.load_policy(path=g.policy, root=g.root, set_items=g.set_items)
    g = _g_now(a, g, policy)
    db = ledger.resolve_db_path(g.db, g.root)
    modes = [bool(a.live), bool(a.expired), bool(a.retired), bool(a.all)]
    if sum(modes) > 1:
        raise UsageError("MI-U002", "--live/--expired/--retired/--all은 배타입니다")
    if a.decision and a.match:
        raise UsageError("MI-U002", "--decision과 --match는 배타입니다")
    if a.decision and a.decision.upper() not in ("REJECT", "DUPLICATE"):
        raise UsageError("MI-U004", "--decision은 REJECT 또는 DUPLICATE")
    if a.kind is not None and a.kind not in gate.KINDS:
        raise UsageError("MI-U004", f"모르는 kind: {a.kind}",
                         hint="rule·plan·trap·preference·fact·state")
    if a.layer is not None and a.layer not in gate.LAYERS:
        raise UsageError("MI-U004", f"모르는 layer: {a.layer}", hint="L0·L1·L2·L3")
    if a.last is not None and a.last < 1:
        raise UsageError("MI-U004", "--last는 1 이상")
    last = a.last if a.last is not None else 20
    warnings: list[str] = []
    if last > policy.limits.max_history_last:
        last = int(policy.limits.max_history_last)
        warnings.append("last_clamped")
    _require_ledger(db)
    with ledger.connect(db, mode="ro") as con:
        ledger.ensure_schema(con)
        result = ledger.history(
            con, now=g.now, subject=a.subject, kind=a.kind, layer=a.layer,
            decision=(a.decision.upper() if a.decision else None), match=a.match,
            live=(not a.expired and not a.retired and not a.all),
            expired=bool(a.expired), retired=bool(a.retired), last=last,
            stats=bool(a.stats))
    if a.all:
        with ledger.connect(db, mode="ro") as con:
            live = ledger.history(con, now=g.now, last=last)
            exp = ledger.history(con, now=g.now, last=last, live=False, expired=True)
            ret = ledger.history(con, now=g.now, last=last, retired=True)
        seen = set()
        rows = []
        for r in list(live.rows) + list(exp.rows) + list(ret.rows):
            rid = r.get("id")
            if rid in seen:
                continue
            seen.add(rid)
            rows.append(r)
        result = ledger.HistoryResult(tuple(rows), None, False, False,
                                      tuple(warnings))
    mode = ("rejected" if a.decision else ("match" if a.match else
            "expired" if a.expired else "retired" if a.retired else
            "all" if a.all else "live"))
    data = {"schema": "mi-history/1", "mode": mode,
            "rows": [dict(r) for r in result.rows],
            "stats": result.stats, "partial": result.partial,
            "truncated": result.truncated, "total": len(result.rows),
            "warnings": list(dict.fromkeys(list(result.warnings) + warnings))}
    data["_text"] = render_history(data, g=g, color=_color_enabled(a))
    _emit(a, "history", data)
    return 0


# ==========================================================================
# verify-chain
# ==========================================================================
def cmd_verify_chain(a: argparse.Namespace) -> int:
    if getattr(a, "now", None):
        raise UsageError("MI-U004", "verify-chain은 --now를 받지 않습니다")
    g = _resolve_global(a)
    db = ledger.resolve_db_path(g.db, g.root)
    if a.limit is None or not 1 <= int(a.limit) <= MAX_CHAIN_LIMIT:
        raise UsageError("MI-U004", f"--limit는 1~{MAX_CHAIN_LIMIT:,}입니다",
                         hint="전체를 보려면 --full")
    if a.expect_head is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", a.expect_head):
        raise UsageError("MI-U004", "--expect-head는 64자 hex 체인 머리입니다")
    _require_ledger(db)
    result = ledger.verify_chain(db, limit=int(a.limit), full=bool(a.full))
    if a.expect_head:
        # 손상(21)이 부분 검증(2)보다 먼저다: 깨진 체인에 "--full을 주세요"는 오해를 만든다(V59).
        if not result.ok:
            raise IntegrityError_("MI-I901", "감사 체인이 깨졌습니다",
                                  detail={"first_bad_seq": result.first_bad_seq,
                                          "reason": result.reason})
        if result.partial:
            raise UsageError("MI-U004", "--expect-head는 전체 검증이 필요합니다",
                             hint="--full 을 함께 주세요")
        if result.head.lower() != a.expect_head.lower():
            raise IntegrityError_("MI-L011", "--expect-head와 체인 머리가 다릅니다")
    warnings: list[str] = []
    if result.ok and not result.partial:
        try:
            with ledger.connect(db, mode="rw") as con:
                with ledger.transaction(con) as tx:
                    ledger.append_audit(tx, kind="verify", ref_kind="", ref_id="",
                                        subject="-", detail={"checked": result.checked},
                                        at=now_utc())
        except (LedgerError, StoreError):
            warnings.append("verify_event_skipped")
    data = {"ok": result.ok, "checked": result.checked, "total": result.total,
            "head": result.head, "partial": result.partial,
            "first_bad_seq": result.first_bad_seq, "reason": result.reason,
            "warnings": warnings}
    data["_text"] = (f"chain {result.reason}  checked {_commas(result.checked)}/"
                     f"{_commas(result.total)}  head {_h(result.head)}"
                     + ("" if result.ok else f"  first_bad {result.first_bad_seq}"))
    _emit(a, "verify-chain", data)
    if not result.ok:
        return 21
    return 10 if result.partial else 0


# ==========================================================================
# export-bridge
# ==========================================================================
def cmd_export_bridge(a: argparse.Namespace) -> int:
    g = _resolve_global(a)
    policy = gate.load_policy(path=g.policy, root=g.root, set_items=g.set_items)
    g = _g_now(a, g, policy)
    target_for = a.for_ or policy.export.for_
    if target_for != "bridge-mem":
        raise UsageError("MI-U004", f"지원하지 않는 대상입니다: {target_for}",
                         hint="--for bridge-mem")
    if a.out == "-" and getattr(a, "json", False):
        raise UsageError("MI-U006", "--out - 와 --json은 배타입니다")
    if a.min_layer is not None and a.min_layer not in gate.LAYERS:
        raise UsageError("MI-U004", f"모르는 layer: {a.min_layer}", hint="L0·L1·L2·L3")
    since = None
    if a.since:
        try:
            since = parse_ts(a.since, local_offset_minutes=policy.time.local_offset_minutes)
        except MIError as exc:
            raise UsageError("MI-U004", f"--since 형식이 올바르지 않습니다: {a.since!r}",
                             hint="2026-12-11 또는 2026-12-11T09:30:00Z") from exc
    db = ledger.resolve_db_path(g.db, g.root)
    _require_ledger(db)
    kinds = [k.strip() for k in a.kinds.split(",")] if a.kinds is not None else None
    if kinds is not None:
        if not a.kinds.strip():
            raise UsageError("MI-U004", "--kinds가 비었습니다", hint="rule,plan,fact 처럼 주세요")
        for k in kinds:
            if k not in gate.KINDS:
                raise UsageError("MI-U004", f"모르는 kind: {k}")
    max_records = int(policy.export.max_records)
    lines: list[str] = []
    notes: list[str] = []
    with ledger.connect(db, mode="ro") as con:
        ledger.ensure_schema(con)
        for rec in ledger.export_bridge_rows(
                con, now=g.now, policy=policy, kinds=kinds,
                include_state=bool(a.include_state), since=since,
                min_layer=a.min_layer, with_detail=(False if a.no_detail else None),
                notes=notes):
            if len(lines) >= max_records:
                raise InputError("MI-V002",
                                 f"내보낼 레코드가 {max_records:,}건을 넘습니다",
                                 hint="--since 로 나눠 내보내세요")
            lines.append(_json_line(rec))
        skipped = ledger.export_skipped(con, now=g.now, policy=policy, kinds=kinds,
                                        include_state=bool(a.include_state),
                                        min_layer=a.min_layer)
    text = "".join(line + "\n" for line in lines)
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    warnings: list[str] = list(notes)
    path_out = None
    if a.out and a.out != "-":
        write_atomic(_resolve_out(g.root, a.out), text)
        path_out = a.out
    try:
        with ledger.connect(db, mode="rw") as con:
            with ledger.transaction(con) as tx:
                ledger.append_audit(tx, kind="export", ref_kind="", ref_id="",
                                    subject="-",
                                    detail={"records": len(lines), "sha256": sha,
                                            "for": "bridge-mem"}, at=now_utc())
    except (LedgerError, StoreError):
        warnings.append("verify_event_skipped")
    data = {"path": path_out, "records": len(lines), "sha256": sha,
            "schema": "mi-bridge/1", "for": "bridge-mem", "skipped": skipped,
            "warnings": warnings}
    data["_text"] = (f"exported {_commas(len(lines))} records  sha {sha[:12]}…"
                     + (f"  → {path_out}" if path_out else ""))
    if getattr(a, "json", False):
        _emit(a, "export-bridge", data)
    elif a.out and a.out != "-":
        sys.stdout.write(data["_text"] + "\n")
    else:
        sys.stdout.write(text)
    return 0


# ==========================================================================
# selftest / doctor / version
# ==========================================================================
def cmd_selftest(a: argparse.Namespace) -> int:
    if getattr(a, "now", None):
        raise UsageError("MI-U004", "selftest는 --now를 받지 않습니다")
    from .selftest import run_selftest
    cases = run_selftest(keep=bool(a.keep), inject_failure=bool(a.inject_failure))
    summary = {"total": len(cases), "passed": sum(1 for c in cases if c.ok),
               "failed": sum(1 for c in cases if not c.ok)}
    data = {"cases": [{"id": c.id, "title": c.title, "ok": c.ok,
                       "detail": c.detail} for c in cases],
            "summary": summary}
    lines = [f"{'PASS' if c.ok else 'FAIL'}  {c.id}  {c.title}"
             + (f"  — {c.detail}" if c.detail and not c.ok else "") for c in cases]
    lines.append(f"{summary['passed']}/{summary['total']} passed")
    data["_text"] = "\n".join(lines)
    _emit(a, "selftest", data)
    return 0 if summary["failed"] == 0 else 1


def cmd_doctor(a: argparse.Namespace) -> int:
    if getattr(a, "now", None):
        raise UsageError("MI-U004", "doctor는 --now를 받지 않습니다")
    from .doctor import doctor_exit, render_checks, run_doctor
    g = _resolve_global(a)
    db = ledger.resolve_db_path(g.db, g.root)
    checks = run_doctor(root=g.root, db_path=db, policy_path=g.policy,
                        fix_fts=bool(a.fix_fts))
    exit_code = doctor_exit(checks)
    summary = {"pass": sum(1 for c in checks if c.status == "PASS"),
               "warn": sum(1 for c in checks if c.status == "WARN"),
               "fail": sum(1 for c in checks if c.status == "FAIL"),
               "skip": sum(1 for c in checks if c.status == "SKIP")}
    data = {"checks": [{"id": c.id, "title": c.title, "status": c.status,
                        "detail": c.detail, "hint": c.hint} for c in checks],
            "summary": summary}
    data["_text"] = render_checks(checks, verbose=bool(a.verbose))
    _emit(a, "doctor", data)
    return exit_code


def cmd_version(a: argparse.Namespace) -> int:
    if getattr(a, "json", False):
        sys.stdout.write(_json_line({"ok": True, "command": "version",
                                     "schema": CLI_SCHEMA,
                                     "data": {"version": __version__}}) + "\n")
    else:
        sys.stdout.write(f"{_NAME} {__version__}\n")
    return 0


# ==========================================================================
# 렌더
# ==========================================================================
def _c(text: str, color: bool, code: str) -> str:
    if not color:
        return text
    return f"\x1b[{code}m{text}\x1b[0m"


def _summary_phrase(c: Mapping[str, int]) -> str:
    """§2.2 고정 어휘. 모든 카운트 라인 끝에 한 구절로 붙는다."""
    accepted = int(c.get("accepted", 0)) + int(c.get("superseded", 0))
    duplicates = int(c.get("duplicates", 0))
    rejected = int(c.get("rejected", 0))
    if rejected:
        if accepted == 0 and duplicates == 0:
            return "all rejected"
        return f"partial: {rejected} rejected"
    if int(c.get("superseded", 0)):
        return "accepted with supersede"
    if duplicates and accepted == 0:
        return "duplicates only (unchanged)"
    if int(c.get("warnings", 0)):
        return "accepted with warnings"
    return "all accepted"


def render_intake(report: BatchReport, *, g: GlobalOptions, policy,
                  candidates: Sequence[Candidate] = (),
                  warnings: Sequence[str] = (), color: bool = False) -> str:
    c = report.counts
    by_seq = {cand.seq: cand for cand in candidates}
    head = f"{_NAME} {__version__}  intake"
    try:
        dbl = str(Path(ledger.resolve_db_path(g.db, g.root)).relative_to(g.root))
    except (ValueError, OSError):
        dbl = Path(ledger.resolve_db_path(g.db, g.root)).name
    lines = [head,
             f"root      {g.root}",
             f"db        {dbl}    policy {policy.name}  sha {policy.sha256[:8]}…",
             f"batch     {report.batch_id} ({report.form})    "
             f"candidates {_commas(len(report.verdicts))}    seal on",
             ""]
    for v in report.verdicts:
        label = {Decision.ACCEPT: "ACCEPT", Decision.SUPERSEDE: "SUPERSEDE",
                 Decision.DUPLICATE: "DUP", Decision.REJECT: "REJECT"}[v.decision]
        col = {"ACCEPT": "32", "SUPERSEDE": "33", "DUP": "90", "REJECT": "31"}[label]
        cand = by_seq.get(v.seq)
        subject = cand.subject if cand else ""
        kind = str(cand.kind) if cand else ""
        layer = str(cand.layer) if cand else (v.layer or "-")
        ident = _h(v.id or v.existing_id)
        if v.decision == Decision.SUPERSEDE:
            why = f"{v.decision_code} ← {_h(v.supersedes_id)}"
        elif v.decision == Decision.DUPLICATE:
            why = "identical · unchanged" if v.unchanged else f"{v.decision_code} duplicate"
        elif v.decision == Decision.REJECT:
            why = v.decision_code or (v.findings[0].code if v.findings else "-")
        else:
            why = f"verified {str((cand.verified_at if cand else ''))[:10]}"
        line = (f"{_c(_pad(label, 9), color, col)} "
                f"{_pad(sanitize_preview(subject, limit=34), 34)}  "
                f"{_pad(kind, 10)} {layer:2}  {ident:11} {why}")
        lines.append(line.rstrip())
        if v.decision == Decision.REJECT and v.findings:
            f = next((x for x in v.findings if x.severity == Severity.BLOCK),
                     v.findings[0])
            lines.append(f"          hint  {sanitize_preview(f.hint, limit=120)}")
    lines.append("")
    lines.append(f"accepted {_commas(c['accepted'] + c['superseded'])} "
                 f"(new {_commas(c['accepted'])} · superseded {_commas(c['superseded'])})"
                 f"   duplicates {_commas(c['duplicates'])}   "
                 f"rejected {_commas(c['rejected'])}   warnings {_commas(c['warnings'])}"
                 f"   {_summary_phrase(c)}")
    if report.recorded:
        lines.append(f"chain #{report.audit_seq or 0}  head {_h(report.chain_head)}  "
                     f"exit {report.exit_code}")
    else:
        lines.append(f"chain (not recorded)  exit {report.exit_code}")
    if not g.quiet:
        for w in warnings:
            lines.append(f"warn  {w}")
    return "\n".join(lines) + "\n"


def render_drift(data: Mapping[str, Any], *, g: GlobalOptions, policy,
                 color: bool = False) -> str:
    lines = [f"{_NAME} {__version__}  drift",
             f"policy    {policy.name}  sha {policy.sha256[:8]}…",
             f"scanned   {_commas(data['scanned'])} facts", ""]
    for f in data["findings"][:50]:
        lines.append(f"{f['code']}  {f['subject']}  {f['source_path']}  "
                     f"{'quote gone' if f['code'] == 'DR702' else 'changed'}")
    lines.append("")
    block = sum(1 for f in data["findings"] if f["severity"] == "BLOCK")
    warn = sum(1 for f in data["findings"] if f["severity"] == "WARN")
    if data.get("truncated"):
        lines.append("… 외 N건 (상한에 잘렸습니다)")
    lines.append(f"{_commas(len(data['findings']))} findings "
                 f"({_commas(block)} BLOCK · {_commas(warn)} WARN)   exit {data['exit_code']}")
    return "\n".join(lines) + "\n"


def render_gc(data: Mapping[str, Any], *, g: GlobalOptions, policy,
              color: bool = False) -> str:
    lines = [f"{_NAME} {__version__}  gc",
             f"policy    {policy.name}  sha {policy.sha256[:8]}…",
             f"expired   {_commas(data['expired'])}   "
             f"expiring({policy.gc.expiring_window_days}d) {_commas(len(data['expiring']))}   "
             f"slot conflicts {_commas(len(data.get('slot_conflicts', [])))}", ""]
    for p in data["promote"]:
        lines.append(f"PROMOTE  {p['subject']}    L1 → L2   {p['writes']} writes · "
                     f"{p['sources']} sources")
    if data.get("dry_run"):
        lines.append("dry-run — 아무것도 쓰지 않았습니다")
    lines.append(f"{_commas(len(data['promote']) + len(data['demote']))} suggestion "
                 f"({_commas(len(data['applied']))} applied)   exit {data['exit_code']}")
    return "\n".join(lines) + "\n"


def render_history(data: Mapping[str, Any], *, g: GlobalOptions,
                   color: bool = False) -> str:
    lines = [f"{_NAME} {__version__}  history  {data['mode']}"]
    for r in data["rows"][:200]:
        if "expires_at" in r and "claim" in r:
            lines.append(f"{_pad(str(r.get('subject', '')), 34)} "
                         f"{str(r.get('kind', ''))} {str(r.get('layer', '-'))}  "
                         f"verified {str(r.get('verified_at', ''))[:10]}  "
                         f"expires {(str(r.get('expires_at'))[:10] if r.get('expires_at') else '—')}  "
                         f"{str(r.get('id', ''))}")
        else:
            lines.append(_json_line(r))
    lines.append("")
    lines.append(f"{_commas(len(data['rows']))} rows   exit 0")
    return "\n".join(lines) + "\n"


def render_markdown(command: str, data: Mapping[str, Any]) -> str:
    if command == "intake" and "verdicts" in data:
        rows = data["verdicts"]
        out = ["# mem-intake intake", "",
               f"- batch: `{data['batch_id']}`",
               f"- counts: {data['counts']}",
               f"- exit: `{data['exit_code']}`", "",
               "| # | decision | code | severity | id | expires |",
               "|---|---|---|---|---|---|"]
        for v in rows:
            out.append(f"| {v['seq']} | {v['decision']} | {v['code'] or '-'} | "
                       f"{v['severity']} | {v['id'] or v['existing_id'] or '-'} | "
                       f"{v['expires_at'] or '—'} |")
        return "\n".join(out) + "\n"
    if command == "drift" and "findings" in data:
        out = ["# mem-intake drift", "",
               "| code | subject | source | severity | action |",
               "|---|---|---|---|---|"]
        for f in data["findings"]:
            out.append(f"| {f['code']} | {f['subject']} | {f['source_path']} | "
                       f"{f['severity']} | {f['action']} |")
        return "\n".join(out) + "\n"
    if command == "history" and "rows" in data:
        out = ["# mem-intake history", "",
               "| subject | kind | layer | verified | expires | id |",
               "|---|---|---|---|---|---|"]
        for r in data["rows"]:
            out.append(f"| {r.get('subject', '')} | {r.get('kind', '')} | "
                       f"{r.get('layer', '')} | {r.get('verified_at', '')} | "
                       f"{r.get('expires_at') or '—'} | {r.get('id', '')} |")
        return "\n".join(out) + "\n"
    return "```json\n" + _json_line(data) + "\n```\n"
