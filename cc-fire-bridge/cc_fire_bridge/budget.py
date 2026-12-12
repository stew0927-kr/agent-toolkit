"""budgetctl subprocess 클라이언트 (L4). 계약은 §0.10 실측과 동일하게 둔다."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import money
from .errors import CfbError
from .models import BUDGET_TTL_MAX, BudgetDecision
from .text import redact, SECRET_PATTERNS

_TIMEOUT = 20.0

_DENY_MAP = {
    "BC-D001": "CFB-G004",
    "BC-D002": "CFB-G005",
    "BC-D003": "CFB-G002",
    "BC-D004": "CFB-G002",
    "BC-D005": "CFB-G011",
}


@dataclass(frozen=True)
class SettleResult:
    ok: bool
    state: str
    code: str
    detail: str
    warnings: tuple = ()


def reservation_ttl(config: Any, mode: str) -> int:
    timeout = config.local.timeout_sec if mode == "local" else config.cloud.timeout_sec
    return min(BUDGET_TTL_MAX, max(config.budget.ttl_sec, int(timeout) + 120))


def last_json(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    for line in reversed(text.strip().splitlines()[:200]):
        line = line.strip()
        if not line.startswith("{") or not line.endswith("}"):
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    try:
        value = json.loads(text.strip())
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


class BudgetClient:
    def __init__(self, config: Any, *,
                 runner: Callable[..., subprocess.CompletedProcess] | None = None,
                 timeout_sec: float = _TIMEOUT) -> None:
        self.config = config
        self._runner = runner or subprocess.run
        self.timeout_sec = timeout_sec

    # ── 실행 ─────────────────────────────────────────────────────
    def _argv(self, args: Sequence[str]) -> list[str]:
        cmd = self.config.budget.budgetctl
        argv = [sys.executable, cmd] if cmd.lower().endswith(".py") else [cmd]
        db = self.config.budget.db
        if db:
            argv += ["--db", str(Path(os.path.expanduser(db)))]
        argv.append("--json")
        argv.extend(args)
        return argv

    def _run(self, args: Sequence[str]) -> subprocess.CompletedProcess:
        argv = self._argv(args)
        try:
            return self._runner(argv, capture_output=True, timeout=self.timeout_sec,
                                check=False)
        except FileNotFoundError:
            raise CfbError("CFB-G001", detail=f"budgetctl 없음: {argv[0]}")
        except subprocess.TimeoutExpired:
            raise CfbError("CFB-G001", detail="budgetctl 응답 시간 초과")
        except OSError as exc:
            raise CfbError("CFB-G001", detail=f"budgetctl 실행 실패: {exc}")

    @staticmethod
    def _stdout(proc: subprocess.CompletedProcess) -> str:
        out = proc.stdout or b""
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        return out

    @staticmethod
    def _stderr(proc: subprocess.CompletedProcess) -> str:
        err = proc.stderr or b""
        if isinstance(err, bytes):
            err = err.decode("utf-8", errors="replace")
        redacted, _ = redact(err, SECRET_PATTERNS)
        return redacted[:200]

    # ── API ──────────────────────────────────────────────────────
    def available(self) -> tuple[bool, str]:
        if not self.config.budget.enabled:
            return False, "budget disabled"
        try:
            proc = self._run(["version"])
            if proc.returncode == 0:
                data = last_json(self._stdout(proc))
                if data and data.get("version"):
                    return True, str(data["version"])
                return True, "unknown"
            proc = self._run(["status"])
            if proc.returncode == 0:
                return True, "unknown"
            return False, f"exit {proc.returncode}: {self._stderr(proc)}"
        except CfbError as exc:
            return False, exc.detail or exc.message

    def gate(self, *, task_id: str, est_micros: int, idem_key: str,
             budget_idem_key: str, ttl_sec: int) -> BudgetDecision:
        if not self.config.budget.enabled:
            return BudgetDecision(True, None, "OK", "budget disabled",
                                  int(est_micros), {})
        args = ["gate", "--job", f"cfb:{task_id}",
                "--model", self.config.budget.model,
                "--est-usd", money.micros_to_arg(int(est_micros)),
                "--idem-key", budget_idem_key,
                "--ttl", str(int(ttl_sec))]
        proc = self._run(args)
        data = last_json(self._stdout(proc))
        if proc.returncode == 0:
            if data is None:
                raise CfbError("CFB-G001", detail="gate JSON을 해석할 수 없습니다")
            if data.get("allowed") is False:
                code = _DENY_MAP.get(str(data.get("code")), "CFB-G002")
                return BudgetDecision(False, None, code,
                                      str(data.get("reason") or data.get("code") or "denied"),
                                      int(est_micros), data)
            reservation = data.get("reservation_id")
            if not reservation:
                raise CfbError("CFB-G001", detail="reservation_id가 없습니다")
            return BudgetDecision(True, str(reservation), "OK",
                                  str(data.get("reason") or "allowed"),
                                  int(data.get("est_micros") or est_micros), data)
        if proc.returncode == 3:
            if data is None:
                raise CfbError("CFB-G001", detail="gate 거절 JSON을 해석할 수 없습니다")
            code = _DENY_MAP.get(str(data.get("code")), "CFB-G002")
            detail = f"{data.get('code') or 'denied'}: {data.get('reason') or 'denied'}"
            return BudgetDecision(False, None, code, detail, int(est_micros), data)
        if proc.returncode == 1:
            bc_code = (data or {}).get("error", {}).get("code") if isinstance(
                (data or {}).get("error"), dict) else (data or {}).get("code")
            detail = f"budgetctl exit 1 {bc_code or ''}: {self._stderr(proc)}".strip()
            raise CfbError("CFB-G016", detail=detail[:400])
        raise CfbError("CFB-G001",
                       detail=f"budgetctl exit {proc.returncode}: {self._stderr(proc)}")

    def settle(self, reservation_id: str, micros: int) -> SettleResult:
        if not self.config.budget.enabled:
            return SettleResult(True, "skipped", "OK", "budget disabled")
        proc = self._run(["settle", reservation_id, "--actual-usd",
                          money.micros_to_arg(int(micros))])
        data = last_json(self._stdout(proc))
        if proc.returncode == 0:
            return SettleResult(True, "settled", "OK",
                                str((data or {}).get("state") or "settled"))
        code = _error_code(data)
        return SettleResult(False, "error", code or "CFB-W005",
                            f"settle 실패: {code or proc.returncode} {self._stderr(proc)}",
                            ("CFB-W005",))

    def void(self, reservation_id: str) -> SettleResult:
        if not self.config.budget.enabled:
            return SettleResult(True, "skipped", "OK", "budget disabled")
        proc = self._run(["void", reservation_id])
        data = last_json(self._stdout(proc))
        if proc.returncode == 0:
            return SettleResult(True, "void", "OK",
                                str((data or {}).get("state") or "void"))
        code = _error_code(data)
        return SettleResult(False, "error", code or "CFB-W005",
                            f"void 실패: {code or proc.returncode} {self._stderr(proc)}",
                            ("CFB-W005",))

    def status(self) -> dict[str, Any]:
        proc = self._run(["status"])
        data = last_json(self._stdout(proc))
        if proc.returncode != 0 or data is None:
            raise CfbError("CFB-G001",
                           detail=f"budgetctl status exit {proc.returncode}")
        return data

    def price_models(self) -> tuple[str, ...]:
        try:
            proc = self._run(["price", "list"])
        except CfbError:
            return ()
        data = last_json(self._stdout(proc))
        if proc.returncode != 0 or not data:
            return ()
        models = []
        for item in data.get("prices") or []:
            if isinstance(item, dict) and item.get("model"):
                models.append(str(item["model"]))
        return tuple(models)


def _error_code(data: Mapping[str, Any] | None) -> str | None:
    if not data:
        return None
    error = data.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or "") or None
    code = data.get("code")
    return str(code) if code else None
