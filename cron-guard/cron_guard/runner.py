"""실행 래퍼 — 임의 명령을 감싸 실행하고 원장에 증거를 남긴다.

기록하는 것: 소요시간, exit code, stdout/stderr 전체 바이트 수·sha256·꼬리,
산출물 파일 크기·해시, ``done_line``. 실패는 같은 트랜잭션 계열에서 아웃박스에 적재한다.
"""

from __future__ import annotations

import glob
import os
import signal
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .errors import ConfigError, StateError
from .ledger import Ledger
from .timeutil import humanize_sec, iso, sha256_file, utcnow

#: 타임아웃 시 GNU timeout과 같은 코드
EXIT_TIMEOUT = 124
EXIT_NOT_FOUND = 127
EXIT_NOT_EXECUTABLE = 126
MAX_ARTIFACTS = 200


@dataclass
class RunOutcome:
    run_id: int
    job_id: str
    status: str
    exit_code: int
    duration_ms: int
    stdout_bytes: int
    stderr_bytes: int
    stdout_tail: str = ""
    stderr_tail: str = ""
    error: Optional[str] = None
    done_line: Optional[str] = None
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    summary: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "job_id": self.job_id,
            "status": self.status,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "stdout_bytes": self.stdout_bytes,
            "stderr_bytes": self.stderr_bytes,
            "stdout_tail": self.stdout_tail,
            "stderr_tail": self.stderr_tail,
            "error": self.error,
            "done_line": self.done_line,
            "artifacts": self.artifacts,
            "summary": self.summary,
        }


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    """타임아웃 시 자식과 손자 프로세스를 함께 정리한다."""
    if process.poll() is not None:
        return
    if os.name == "nt":  # pragma: no cover - Windows 전용 경로
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        process.kill()
    except (ProcessLookupError, OSError):
        pass


def execute(
    command: str | Sequence[str],
    *,
    shell: bool = False,
    cwd: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    timeout: Optional[float] = None,
    stdin_data: Optional[bytes] = None,
) -> tuple[Optional[int], bytes, bytes, bool, Optional[str]]:
    """명령 실행. (exit_code, stdout, stderr, timed_out, error)를 돌려준다.

    실행 파일이 없으면 exit_code=127, 실행 권한·기타 OS 오류는 126.
    """
    if isinstance(command, str) and not shell:
        raise ConfigError("문자열 명령은 shell=True로만 실행할 수 있습니다")

    child_env = dict(env) if env is not None else dict(os.environ)
    child_env.setdefault("PYTHONIOENCODING", "utf-8")
    child_env.setdefault("PYTHONUTF8", "1")
    kwargs: dict[str, Any] = {
        "cwd": cwd,
        "env": child_env,
        "stdin": subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "shell": shell,
    }
    if os.name == "posix":
        kwargs["start_new_session"] = True
    elif os.name == "nt":  # pragma: no cover - Windows 전용
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    try:
        process = subprocess.Popen(command, **kwargs)  # type: ignore[arg-type]
    except FileNotFoundError as exc:
        target = command if isinstance(command, str) else command[0]
        return EXIT_NOT_FOUND, b"", str(exc).encode("utf-8", "replace"), False, f"명령 없음: {target}"
    except PermissionError as exc:
        return EXIT_NOT_EXECUTABLE, b"", str(exc).encode("utf-8", "replace"), False, f"실행 권한 없음: {exc}"
    except OSError as exc:
        return EXIT_NOT_EXECUTABLE, b"", str(exc).encode("utf-8", "replace"), False, f"실행 실패: {exc}"

    try:
        stdout, stderr = process.communicate(input=stdin_data, timeout=timeout)
        return process.returncode, stdout or b"", stderr or b"", False, None
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover - 킬 실패는 극단적
            stdout, stderr = b"", b""
        return None, stdout or b"", stderr or b"", True, f"timeout {humanize_sec(timeout)}"


def collect_artifacts(
    patterns: Sequence[str], *, base_dir: Optional[str] = None, limit: int = MAX_ARTIFACTS
) -> list[dict[str, Any]]:
    """glob 패턴의 산출물을 크기·sha256과 함께 모은다. 없는 패턴도 숨기지 않는다."""
    base = Path(base_dir).expanduser().resolve() if base_dir else Path.cwd().resolve()
    collected: list[dict[str, Any]] = []
    seen: set[str] = set()

    for pattern in patterns:
        candidates = _glob(base, pattern)
        if not candidates:
            collected.append({"pattern": pattern, "missing": True})
            continue
        for candidate in candidates:
            path = (base / candidate).resolve() if not os.path.isabs(candidate) else Path(candidate)
            key = str(path)
            if key in seen:
                continue
            seen.add(key)
            if path.is_dir():
                collected.append({"path": _display_path(path, base), "type": "dir"})
                continue
            try:
                size = path.stat().st_size
                digest = sha256_file(path)
            except OSError as exc:
                collected.append(
                    {"path": _display_path(path, base), "error": str(exc), "missing": False}
                )
                continue
            collected.append(
                {
                    "path": _display_path(path, base),
                    "bytes": size,
                    "sha256": digest,
                }
            )
            if len([item for item in collected if "sha256" in item]) >= limit:
                collected.append({"truncated": True, "limit": limit})
                return collected
    return collected


def _glob(base: Path, pattern: str) -> list[str]:
    """base 기준 glob. 절대 경로 패턴도 받는다."""
    if os.path.isabs(pattern):
        matches = glob.glob(pattern, recursive=True)
        return [str(Path(match)) for match in matches]
    return sorted(glob.glob(str(base / pattern), recursive=True))


def _display_path(path: Path, base: Path) -> str:
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return str(path)


def _format_duration(duration_ms: int) -> str:
    if duration_ms < 1000:
        return f"{duration_ms}ms"
    return f"{duration_ms / 1000:.2f}s"


def run_wrapped(
    ledger: Ledger,
    job_id: str,
    argv: Optional[Sequence[str]] = None,
    *,
    shell: bool = False,
    cwd: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    timeout: Optional[float] = None,
    done_line: Optional[str] = None,
    artifact_patterns: Sequence[str] = (),
    trigger: str = "scheduled",
    stdout_tail_bytes: int = 4096,
    stderr_tail_bytes: int = 4096,
    now: Optional[datetime] = None,
    allow_overlap: bool = False,
    reclaim_after_sec: Optional[int] = None,
) -> RunOutcome:
    """작업 실행을 원장에 기록한다. 종료 코드는 감싼 명령의 것을 따른다."""
    job = ledger.require_job(job_id)
    if not job["enabled"]:
        raise StateError(f"비활성 job입니다: {job_id} (enable 먼저)")

    if argv:
        if isinstance(argv, str):
            command: str | Sequence[str] = argv
            use_shell = True
        else:
            command = list(argv)
            use_shell = shell
    elif job["command"]:
        command = job["command"]
        use_shell = True
    else:
        raise ConfigError(f"실행할 명령이 없습니다: {job_id} — wrap에 명령을 주거나 register --command")

    if isinstance(command, str) and not use_shell:
        raise ConfigError("문자열 명령은 --shell과 함께 써야 합니다")

    if timeout is not None and timeout <= 0:
        raise ConfigError("timeout은 0보다 커야 합니다")

    if cwd is not None and not os.path.isdir(cwd):
        # Without this check a missing working directory is reported as
        # "command not found" (exit 127) and pollutes the run ledger.
        raise ConfigError(f"작업 디렉터리가 없습니다: {cwd}")

    start_dt = now or utcnow()
    run_id = ledger.start_run(
        job_id,
        trigger=trigger,
        now=iso(start_dt),
        allow_overlap=allow_overlap,
        reclaim_after_sec=reclaim_after_sec,
    )
    started = time.monotonic()
    exit_code, stdout, stderr, timed_out, error = execute(
        command, shell=use_shell, cwd=cwd, env=env, timeout=timeout
    )
    duration_ms = int((time.monotonic() - started) * 1000)
    # `now=`는 재현 가능한 시계(테스트·이관 점검)다. 종료 시각도 그 시계 위에 놓아야
    # started_at/finished_at/last_success_at이 같은 시간축에 남는다(실제 벽시계와 섞이면
    # run이 며칠 걸린 것처럼 보이고, 그 뒤 check의 침묵 계산이 틀어진다).
    if now is not None:
        finished = iso(start_dt + timedelta(milliseconds=duration_ms))
    else:
        finished = iso(utcnow())

    artifacts = collect_artifacts(artifact_patterns, base_dir=cwd)
    requested_done_line = done_line if done_line is not None else job["done_line"]
    # An expected completion marker is evidence only if the command actually
    # printed it; copying the configured string into the ledger made a run
    # that never printed it look "done".
    output_text = (stdout or b"") + b"\n" + (stderr or b"")
    effective_done_line: Optional[str] = None
    if requested_done_line:
        needle = str(requested_done_line)
        if needle in output_text.decode("utf-8", "replace"):
            effective_done_line = needle

    signal_note: Optional[str] = None
    if exit_code is not None and exit_code < 0:
        # POSIX reports a signal death as -N; the shell convention (and this
        # tool's documented contract) is 128 + N.
        signal_number = -int(exit_code)
        final_exit = 128 + signal_number
        signal_note = f"signal {signal_number}"
    else:
        final_exit = EXIT_TIMEOUT if timed_out else int(exit_code if exit_code is not None else EXIT_NOT_EXECUTABLE)
    status = "success" if (not timed_out and error is None and final_exit == 0) else (
        "error" if (timed_out or error is not None) else "failed"
    )
    summary_bits = [
        f"exit {final_exit}",
        _format_duration(duration_ms),
        f"out {len(stdout)}B",
        f"err {len(stderr)}B",
    ]
    if requested_done_line and effective_done_line is None:
        summary_bits.append("done_line missing from output")
    if signal_note:
        summary_bits.append(f"terminated by {signal_note}")
    if artifacts:
        found = len([item for item in artifacts if "sha256" in item])
        missing = len([item for item in artifacts if item.get("missing")])
        summary_bits.append(f"artifacts {found}" + (f" (missing {missing})" if missing else ""))
    summary = " · ".join(summary_bits)

    run = ledger.finish_run(
        run_id,
        exit_code=final_exit,
        stdout=stdout,
        stderr=stderr,
        artifacts=artifacts,
        done_line=effective_done_line,
        summary=summary,
        error=error if status == "error" else None,
        finished_at=finished,
        duration_ms=duration_ms,
        stdout_tail_bytes=stdout_tail_bytes,
        stderr_tail_bytes=stderr_tail_bytes,
    )

    if status != "success":
        bucket = start_dt.strftime("%Y-%m-%dT%H")
        ledger.enqueue_outbox(
            "run.failed",
            {
                "event": "run.failed",
                "job_id": job_id,
                "run_id": run_id,
                "status": status,
                "exit_code": final_exit,
                "error": error,
                "summary": summary,
                "stderr_tail": run["stderr_tail"],
                "done_line": effective_done_line,
                "started_at": iso(start_dt),
                "finished_at": finished,
            },
            dedupe_key=f"run.failed:{job_id}:{bucket}",
            now=finished,
        )

    return RunOutcome(
        run_id=run_id,
        job_id=job_id,
        status=status,
        exit_code=final_exit,
        duration_ms=duration_ms,
        stdout_bytes=len(stdout),
        stderr_bytes=len(stderr),
        stdout_tail=run["stdout_tail"] or "",
        stderr_tail=run["stderr_tail"] or "",
        error=run["error"],
        done_line=effective_done_line,
        artifacts=artifacts,
        summary=summary,
    )


def format_outcome(outcome: RunOutcome, *, tz: Any = None) -> str:
    """wrap 콘솔 출력 한 덩어리."""
    lines = [
        f"[cron-guard] {outcome.job_id} run#{outcome.run_id} {outcome.status.upper()} "
        f"exit={outcome.exit_code} {_format_duration(outcome.duration_ms)}",
        f"  out {outcome.stdout_bytes}B · err {outcome.stderr_bytes}B"
        + (f" · {outcome.error}" if outcome.error else ""),
    ]
    if outcome.done_line:
        lines.append(f"  done_line: {outcome.done_line}")
    for artifact in outcome.artifacts:
        if artifact.get("missing"):
            lines.append(f"  artifact MISSING: {artifact['pattern']}")
        elif "sha256" in artifact:
            lines.append(
                f"  artifact {artifact['path']} {artifact['bytes']}B {artifact['sha256'][:12]}"
            )
    if outcome.stderr_tail.strip():
        tail = outcome.stderr_tail.strip().splitlines()[-3:]
        lines.extend(f"  stderr| {line}" for line in tail)
    return "\n".join(lines)
