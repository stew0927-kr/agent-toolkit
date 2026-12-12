"""run-journal 선택 연동 (L4). 4단계: start → step → intent → complete."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .errors import CfbError

_DEFAULT_TIMEOUT = 20.0


def _last_json(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    for line in reversed(text.strip().splitlines()[:200]):
        line = line.strip()
        if not line.startswith("{") or not line.endswith("}"):
            continue
        import json
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


class JournalClient:
    def __init__(self, config: Any, *,
                 runner: Callable[..., subprocess.CompletedProcess] | None = None,
                 timeout_sec: float | None = None) -> None:
        self.config = config
        self._runner = runner or subprocess.run
        self.timeout_sec = float(timeout_sec or config.journal.timeout_sec)

    def _argv(self, args: Sequence[str], *, json_mode: bool = False) -> list[str]:
        cmd = self.config.journal.command
        argv = [sys.executable, cmd] if cmd.lower().endswith(".py") else [cmd]
        db = self.config.journal.db
        if db:
            argv += ["--db", str(Path(os.path.expanduser(db)))]
        if json_mode:
            argv.append("--json")
        argv.extend(args)
        return argv

    def _run(self, args: Sequence[str], *, json_mode: bool = False
             ) -> tuple[int, dict[str, Any] | None, str]:
        argv = self._argv(args, json_mode=json_mode)
        try:
            proc = self._runner(argv, capture_output=True, timeout=self.timeout_sec,
                                check=False)
        except FileNotFoundError:
            raise CfbError("CFB-G014", detail=f"run-journal 없음: {argv[0]}")
        except subprocess.TimeoutExpired:
            raise CfbError("CFB-G014", detail="run-journal 응답 시간 초과")
        except OSError as exc:
            raise CfbError("CFB-G014", detail=f"run-journal 실행 실패: {exc}")
        out = proc.stdout or b""
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        err = proc.stderr or b""
        if isinstance(err, bytes):
            err = err.decode("utf-8", errors="replace")
        return proc.returncode, _last_json(out), err[:200]

    # ── 4단계 ────────────────────────────────────────────────────
    def start(self, run: str, steps: Sequence[str] = ("fire",)) -> tuple[int, dict | None]:
        rc, data, _ = self._run(["start", "--run", run, "--steps", ",".join(steps)])
        return rc, data

    def step(self, run: str, key: str, ttl: int) -> tuple[int, dict | None]:
        rc, data, _ = self._run(["step", "--run", run, "--step", "fire",
                                 "--key", key, "--ttl", str(int(ttl))],
                                json_mode=True)
        return rc, data

    def intent(self, run: str, token: str, external_key: str) -> tuple[int, dict | None]:
        rc, data, _ = self._run(["intent", "--run", run, "--step", "fire",
                                 "--token", token, "--external-key", external_key])
        return rc, data

    def complete(self, run: str, token: str, effect: str, ref: str
                 ) -> tuple[int, dict | None]:
        rc, data, _ = self._run(["complete", "--run", run, "--step", "fire",
                                 "--token", token, "--effect", effect,
                                 "--ref", ref])
        return rc, data
