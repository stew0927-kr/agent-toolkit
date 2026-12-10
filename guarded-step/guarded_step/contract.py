"""Correlation keys, state paths and the child environment contract.

The three ledgers (journal, budget, circuit) are joined by these keys, so the
format lives in one module (PLAN §5.2). Length limits come from the receiving
tools:

* run-journal: ids ``^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$`` and idempotency
  keys of at most 128 characters (``_check_key``)  → ``gs:<run>/<step>`` must
  stay ≤ 128, hence ``len(run) + len(step) ≤ 120`` (U01).
* stream-guard: ``_RUN_ID_RE = ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$``  →
  ``<run>.<step>`` must stay ≤ 64 (U02).
* budgetctl: ``--idem-key`` accepts any non-empty string; we keep it inside the
  same 128-character budget because it is the journal key + ``/g<gen>``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .errors import UsageError

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
STEP_ID_RE = RUN_ID_RE
KEY_BUDGET = 120          # len(run) + len(step); gs:<run>/<step> ≤ 128
STREAM_BUDGET = 64        # len(run) + 1 + len(step)


@dataclass(frozen=True)
class Ids:
    run: str
    step: str
    key_input: str | None
    external_key: str
    stream_run_id: str

    @property
    def journal_key(self) -> str:
        return f"gs:{self.run}/{self.step}"

    def journal_key_arg(self) -> list[str]:
        if self.key_input:
            return ["--key-input", self.key_input]
        return ["--key", self.journal_key]

    def idem_key(self, generation: int) -> str:
        return f"gs/{self.run}/{self.step}/g{int(generation)}"


def make_ids(run: str, step: str, key_input: str | None, *, kind: str = "cmd") -> Ids:
    """Validate and freeze the correlation keys (GS-U013 on length overflow)."""
    if not isinstance(run, str) or not RUN_ID_RE.match(run):
        raise UsageError(
            f"run id 형식이 잘못됐다(허용: [A-Za-z0-9][A-Za-z0-9._-]{{0,63}}): {run!r}",
            code="GS-U014")
    if not isinstance(step, str) or not STEP_ID_RE.match(step):
        raise UsageError(
            f"step id 형식이 잘못됐다(설정의 단계 키여야 한다): {step!r}", code="GS-U014")
    if len(run) + len(step) > KEY_BUDGET:
        raise UsageError(
            f"run+step 길이 합 {len(run) + len(step)} > {KEY_BUDGET}: "
            f"run-journal 멱등 키(128자)를 넘는다", code="GS-U013")
    stream_run_id = f"{run}.{step}"
    if len(stream_run_id) > STREAM_BUDGET:
        if kind == "sse":
            raise UsageError(
                f"stream-guard run id '{stream_run_id}' 가 {STREAM_BUDGET}자를 넘는다",
                code="GS-U013")
    return Ids(run=run, step=step, key_input=key_input,
               external_key=f"gs/{run}/{step}", stream_run_id=stream_run_id)


# ---------------------------------------------------------------------------
# state paths under GS_HOME (PLAN §4.4)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CtxPaths:
    home: Path
    run: str
    step: str

    def _ctx_dir(self) -> Path:
        return self.home / "ctx" / self.run

    def ctx(self, gen: int) -> Path:
        return self._ctx_dir() / f"{self.step}.g{int(gen)}.json"

    def child(self, gen: int) -> Path:
        return self._ctx_dir() / f"{self.step}.g{int(gen)}.child.json"

    def started(self, gen: int) -> Path:
        # Kept next to the context but not ending in .json: the marker means
        # "the shim was actually launched", which is the basis of block 40.
        return self._ctx_dir() / f"{self.step}.g{int(gen)}.started"

    def verdict(self, gen: int) -> Path:
        return self._ctx_dir() / f"{self.step}.g{int(gen)}.verdict.json"

    def pre_verdict(self, stamp: str, pid: int, attempt: int = 0) -> Path:
        name = f"{self.step}.pre-{stamp}-{pid}"
        if attempt:
            name += f"-{attempt}"
        return self._ctx_dir() / f"{name}.verdict.json"

    def usage(self, gen: int) -> Path:
        return self._ctx_dir() / f"{self.step}.g{int(gen)}.usage.jsonl"

    def result(self, gen: int) -> Path:
        return self._ctx_dir() / f"{self.step}.g{int(gen)}.result.json"

    def log_out(self, gen: int) -> Path:
        return self.home / "logs" / self.run / f"{self.step}.g{int(gen)}.out"

    def log_err(self, gen: int) -> Path:
        return self.home / "logs" / self.run / f"{self.step}.g{int(gen)}.err"

    def token(self, gen: int) -> Path:
        return self.home / "tokens" / self.run / f"{self.step}.g{int(gen)}"

    def token_pending(self) -> Path:
        return self.home / "tokens" / self.run / f"{self.step}.pending"


def child_env(ids: Ids, generation: int, paths: CtxPaths) -> dict[str, str]:
    """The five variables of PLAN §5.5."""
    return {
        "GS_RUN": ids.run,
        "GS_STEP": ids.step,
        "GS_EXTERNAL_KEY": ids.external_key,
        "GS_USAGE_OUT": str(paths.usage(generation)),
        "GS_RESULT_OUT": str(paths.result(generation)),
    }


def atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".gs-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_verdict(paths: CtxPaths, generation: int | None, payload: dict,
                  stamp: str, pid: int) -> Path:
    """Write the verdict copy atomically; pre-generation names never collide."""
    target = paths.verdict(generation) if generation else None
    if target is not None:
        atomic_write_json(target, payload)
        return target
    for attempt in range(0, 100):
        candidate = paths.pre_verdict(stamp, pid, attempt)
        candidate.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(candidate), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
        return candidate
    raise OSError(f"verdict 파일 이름을 만들 수 없다: {paths.pre_verdict(stamp, pid)}")
