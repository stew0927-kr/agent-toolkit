"""실행기 2종: 로컬 headless subprocess·클라우드 /fire POST (L6)."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote, urlsplit

from .config import Config
from .errors import CfbError
from .models import (MAX_HTTP_BYTES, CloudOutcome, ExecOutcome, now_ms)
from .text import (SECRET_PATTERNS, atomic_write_text, canonical_json,
                   neutralize_escapes, redact, redact_env, sanitize_controls,
                   sanitize_url, sha256_hex)


@dataclass(frozen=True)
class CapturePaths:
    stdout: Path
    stderr: Path
    meta: Path

    def make(self) -> "CapturePaths":
        try:
            self.stdout.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CfbError("CFB-X012", detail=f"{self.stdout.parent}: {exc}")
        return self


def capture_paths(attempt_dir: Path) -> CapturePaths:
    attempt_dir = Path(attempt_dir)
    return CapturePaths(stdout=attempt_dir / "stdout.log",
                        stderr=attempt_dir / "stderr.log",
                        meta=attempt_dir / "meta.json")


def env_values(config: Config, env: Mapping[str, str]) -> list[str]:
    values: list[str] = []
    token = env.get(config.cloud.token_env)
    if token and len(token) >= 8:
        values.append(token)
    for name, value in env.items():
        if name.startswith("CFB_SECRET_") and value and len(value) >= 8:
            values.append(value)
    return values


def child_env(base: Mapping[str, str], *, drop_names: Sequence[str]) -> dict[str, str]:
    env = {key: value for key, value in base.items() if key not in set(drop_names)}
    env.setdefault("NO_COLOR", "1")
    env.setdefault("TERM", "dumb")
    env.setdefault("CLICOLOR", "0")
    return env


def argv_for(config: Config, *, prompt: str) -> tuple[list[str], bytes | None]:
    argv = [config.local.command, *config.local.args]
    if config.local.model:
        argv += ["--model", config.local.model]
    if config.local.prompt_arg:
        return argv + [prompt], None
    return argv, prompt.encode("utf-8")


def hash_argv(argv: Sequence[str], stdin_bytes: bytes | None) -> str:
    material: dict[str, Any] = {"argv": list(argv)}
    if stdin_bytes is not None:
        material["stdin_sha256"] = sha256_hex(stdin_bytes)
    return sha256_hex(canonical_json(material))


def kill_tree(proc: "subprocess.Popen[bytes]", *, grace_sec: float = 3.0) -> bool:
    if proc.poll() is not None:
        return True
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            try:
                proc.kill()
            except OSError:
                return False
        try:
            proc.wait(timeout=grace_sec)
        except subprocess.TimeoutExpired:
            return False
        return True
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        pgid = None
    try:
        if pgid is not None:
            os.killpg(pgid, signal.SIGTERM)
        else:
            proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=grace_sec)
        return True
    except subprocess.TimeoutExpired:
        pass
    try:
        if pgid is not None:
            os.killpg(pgid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        return False
    try:
        proc.wait(timeout=grace_sec)
    except subprocess.TimeoutExpired:
        return False
    return True


def _clean(text: str, patterns: Sequence[tuple[str, str]],
           env_vals: Sequence[str]) -> tuple[str, dict[str, int]]:
    stats = {"redactions": 0, "controls_removed": 0, "osc_neutralized": 0,
             "env_secret_matches": 0}
    text, osc = neutralize_escapes(text)
    stats["osc_neutralized"] += osc
    text, controls = sanitize_controls(text)
    stats["controls_removed"] += controls
    text, redactions = redact(text, patterns)
    stats["redactions"] += redactions
    text, env_matches = redact_env(text, env_vals)
    stats["env_secret_matches"] += env_matches
    return text, stats


def run_local(config: Config, prompt: str, *, cwd: Path, capture: CapturePaths,
              patterns: Sequence[tuple[str, str]],
              on_spawn: Callable[[int], None] | None = None,
              env: Mapping[str, str] | None = None,
              timeout_sec: float | None = None) -> ExecOutcome:
    base_env = dict(os.environ) if env is None else dict(env)
    child = child_env(base_env, drop_names=[config.cloud.token_env])
    child.setdefault("PYTHONIOENCODING", "utf-8")
    env_vals = env_values(config, base_env)
    argv, stdin_bytes = argv_for(config, prompt=prompt)
    capture.make()
    args_sha = hash_argv(argv, stdin_bytes)
    kwargs: dict[str, Any] = dict(cwd=str(cwd), stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=child, close_fds=True)
    if stdin_bytes is not None:
        kwargs["stdin"] = subprocess.PIPE
    else:
        kwargs["stdin"] = subprocess.DEVNULL
    if os.name == "nt":
        kwargs["creationflags"] = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                   | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(argv, **kwargs)
    except FileNotFoundError as exc:
        return ExecOutcome(kind="failed", error_code="CFB-X002",
                           stdout_path=str(capture.stdout),
                           stderr_path=str(capture.stderr),
                           warnings=())
    except OSError as exc:
        raise CfbError("CFB-X002", detail=f"{argv[0]}: {exc}")
    started = now_ms()
    if on_spawn is not None:
        try:
            on_spawn(proc.pid)
        except BaseException:
            kill_tree(proc)
            raise
    timed_out = False
    killed = False
    timeout = float(timeout_sec if timeout_sec is not None
                    else config.local.timeout_sec)
    try:
        out, err = proc.communicate(input=stdin_bytes, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        killed = kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out, err = b"", b""
    finished = now_ms()
    raw_out = out or b""
    raw_err = err or b""
    limit = config.redaction.max_capture_bytes
    truncated = len(raw_out) > limit or len(raw_err) > limit
    text_out = raw_out[:limit].decode("utf-8", errors="replace")
    text_err = raw_err[:limit].decode("utf-8", errors="replace")
    text_out = text_out.replace("\r\n", "\n").replace("\r", "\n")
    text_err = text_err.replace("\r\n", "\n").replace("\r", "\n")
    all_patterns = tuple(SECRET_PATTERNS) + tuple(patterns)
    clean_out, stats_out = _clean(text_out, all_patterns, env_vals)
    clean_err, stats_err = _clean(text_err, all_patterns, env_vals)
    data_out = clean_out.encode("utf-8")
    data_err = clean_err.encode("utf-8")
    try:
        atomic_write_text(capture.stdout, clean_out)
        atomic_write_text(capture.stderr, clean_err)
    except CfbError as exc:
        raise CfbError("CFB-X012", detail=exc.detail)
    exit_code = proc.returncode
    warnings: list[str] = []
    if exit_code is not None and exit_code < 0:
        exit_code = -1
        warnings.append("CFB-W019")
    if truncated:
        warnings.append("CFB-W030")
    if timed_out and not killed:
        warnings.append("CFB-W014")
    meta = {
        "argv_sha256": args_sha,
        "cwd": str(cwd),
        "exit_code": exit_code,
        "pid": proc.pid,
        "timed_out": timed_out,
        "killed": killed,
        "started_ms": started,
        "finished_ms": finished,
        "stdout_bytes": len(data_out),
        "stderr_bytes": len(data_err),
        "redactions": stats_out["redactions"] + stats_err["redactions"],
        "controls_removed": (stats_out["controls_removed"]
                             + stats_err["controls_removed"]),
        "osc_neutralized": (stats_out["osc_neutralized"]
                            + stats_err["osc_neutralized"]),
        "env_secret_matches": (stats_out["env_secret_matches"]
                               + stats_err["env_secret_matches"]),
        "truncated": truncated,
    }
    try:
        atomic_write_text(capture.meta, canonical_json(meta) + "\n")
    except CfbError as exc:
        raise CfbError("CFB-X012", detail=exc.detail)
    return ExecOutcome(
        kind="timeout" if timed_out else "spawned",
        exit_code=exit_code, pid=proc.pid, timed_out=timed_out, killed=killed,
        started_ms=started, finished_ms=finished,
        stdout_path=str(capture.stdout), stderr_path=str(capture.stderr),
        stdout_sha256=sha256_hex(data_out), stderr_sha256=sha256_hex(data_err),
        stdout_bytes=len(data_out), stderr_bytes=len(data_err),
        warnings=tuple(warnings), error_code="CFB-X003" if timed_out else None,
        truncated=truncated)


# ── 클라우드 ─────────────────────────────────────────────────────────
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def build_url(config: Config) -> str:
    return (config.cloud.base_url.rstrip("/")
            + "/v1/claude_code/routines/"
            + quote(config.cloud.routine_id, safe="") + "/fire")


def cloud_headers(config: Config, token: str) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "cc-fire-bridge/0.1.0",
    }
    if config.cloud.anthropic_beta:
        headers["anthropic-beta"] = config.cloud.anthropic_beta
    return headers


def build_body(config: Config, prompt: str, *, attempt_id: str, task_id: str,
               idem_key: str) -> bytes:
    body: dict[str, Any] = {
        "prompt": prompt,
        "metadata": {"task_id": task_id, "attempt_id": attempt_id,
                     "idem_key": idem_key, "tool_version": "0.1.0"},
    }
    for key, value in (config.cloud.body_extra or {}).items():
        body[key] = value
    return json.dumps(body, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _post(url: str, headers: Mapping[str, str], body: bytes, *,
          timeout_sec: float, max_bytes: int) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        resp = opener.open(req, timeout=timeout_sec)
    except urllib.error.HTTPError as exc:
        data = exc.read(max_bytes + 1) if exc.fp is not None else b""
        return int(exc.code), dict(exc.headers or {}), data
    try:
        status = int(getattr(resp, "status", 0) or resp.getcode())
        data = resp.read(max_bytes + 1)
        return status, dict(resp.headers or {}), data
    finally:
        resp.close()


def fire_cloud(config: Config, prompt: str, *, attempt_id: str, task_id: str,
               idem_key: str, patterns: Sequence[tuple[str, str]],
               env: Mapping[str, str] | None = None) -> CloudOutcome:
    env = dict(os.environ) if env is None else dict(env)
    url = build_url(config)
    parts = urlsplit(url)
    if parts.scheme != "https":
        if not (parts.scheme == "http" and config.cloud.allow_insecure_loopback
                and (parts.hostname or "") in ("127.0.0.1", "::1", "localhost")):
            return CloudOutcome(kind="failed", error_code="CFB-X010",
                                detail="https가 아닌 base_url")
    token = env.get(config.cloud.token_env)
    if not token:
        return CloudOutcome(kind="blocked", error_code="CFB-G012",
                            detail=f"{config.cloud.token_env} 없음")
    body = build_body(config, prompt, attempt_id=attempt_id, task_id=task_id,
                      idem_key=idem_key)
    headers = cloud_headers(config, token)
    try:
        status, resp_headers, data = _post(
            url, headers, body, timeout_sec=config.cloud.timeout_sec,
            max_bytes=MAX_HTTP_BYTES)
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return CloudOutcome(kind="unconfirmed", error_code="CFB-X006",
                                detail="전송 후 읽기 타임아웃")
        return CloudOutcome(kind="failed", error_code="CFB-X006",
                            detail=f"연결 실패: {reason}"[:300])
    except (socket.timeout, TimeoutError):
        return CloudOutcome(kind="unconfirmed", error_code="CFB-X006",
                            detail="전송 후 읽기 타임아웃")
    except OSError as exc:
        return CloudOutcome(kind="failed", error_code="CFB-X006",
                            detail=f"연결 실패: {exc}"[:300])
    if len(data) > MAX_HTTP_BYTES:
        return CloudOutcome(kind="unconfirmed", http_status=status,
                            error_code="CFB-X011",
                            detail=f"응답 {len(data)} > {MAX_HTTP_BYTES} 바이트")
    if 200 <= status < 300:
        try:
            parsed = json.loads(data.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return CloudOutcome(kind="unconfirmed", http_status=status,
                                error_code="CFB-X009",
                                detail="응답이 JSON이 아닙니다")
        if not isinstance(parsed, dict):
            return CloudOutcome(kind="unconfirmed", http_status=status,
                                error_code="CFB-X009", detail="응답이 객체가 아닙니다")
        warnings: list[str] = []
        session_id = parsed.get("session_id") or parsed.get("id")
        if session_id is not None:
            # 서버 응답은 비신뢰 입력이다 — 원장·증거로 가기 전에 제어문자·비밀값을 지운다.
            session_id = sanitize_controls(str(session_id))[0]
            session_id, _ = redact(session_id, tuple(SECRET_PATTERNS) + tuple(patterns))
            session_id, _ = redact_env(session_id, env_values(config, env))
            session_id = session_id[:200]
        raw_url = parsed.get("session_url") or parsed.get("url")
        session_url = None
        if raw_url:
            session_url, removed = sanitize_url(str(raw_url))
            if removed:
                warnings.append("CFB-W004")
            if not session_url:
                warnings.append("CFB-W004")
        else:
            warnings.append("CFB-W004")
        if not session_id and not session_url:
            warnings.append("CFB-W004")
        return CloudOutcome(kind="fired", http_status=status,
                            session_id=session_id or None,
                            session_url=session_url or None,
                            detail="accepted", warnings=tuple(_dedupe(warnings)))
    if status in (401, 403):
        return CloudOutcome(kind="blocked", http_status=status,
                            error_code="CFB-G012", detail=f"HTTP {status}")
    if status == 429:
        retry = (resp_headers or {}).get("Retry-After") \
            or (resp_headers or {}).get("retry-after")
        try:
            retry_after = int(str(retry).strip())
            if not 0 < retry_after <= 3600:
                retry_after = 60
        except (TypeError, ValueError):
            retry_after = 60
        return CloudOutcome(kind="blocked", http_status=status,
                            error_code="CFB-G009", retry_after=retry_after,
                            detail=f"HTTP 429 (Retry-After {retry_after})",
                            warnings=("CFB-W015",))
    if 300 <= status < 400:
        return CloudOutcome(kind="failed", http_status=status,
                            error_code="CFB-X010", detail=f"HTTP {status} 리다이렉트")
    if 400 <= status < 500:
        return CloudOutcome(kind="blocked", http_status=status,
                            error_code="CFB-X007", detail=f"HTTP {status}")
    return CloudOutcome(kind="unconfirmed", http_status=status,
                        error_code="CFB-X008", detail=f"HTTP {status}")


def _dedupe(items: Sequence[str]) -> list[str]:
    out: list[str] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out
