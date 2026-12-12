"""테스트 공통 지원: run_cli·임시 저장소·가짜 실행기/서버·픽스처."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Sequence

NOW = 1_800_000_000_000
PKG_PARENT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Result:
    code: int
    out: str
    err: str
    data: dict | None

    @property
    def envelope(self) -> dict:
        return self.data or {}

    def payload(self) -> dict:
        return (self.data or {}).get("data") or {}

    def error_code(self) -> str | None:
        return ((self.data or {}).get("error") or {}).get("code")

    def attempt(self) -> dict:
        return (self.payload().get("attempt") or {})


def run_cli(argv: Sequence[str], *, env: Mapping[str, str] | None = None,
            cwd: Path | None = None, stdin: str | None = None,
            timeout: float = 45) -> Result:
    full_env = dict(os.environ)
    full_env["PYTHONPATH"] = str(PKG_PARENT) + (
        os.pathsep + full_env["PYTHONPATH"] if full_env.get("PYTHONPATH") else "")
    full_env["NO_COLOR"] = "1"
    if env:
        full_env.update({k: v for k, v in env.items() if v is not None})
    proc = subprocess.run(
        [sys.executable, "-m", "cc_fire_bridge", *argv],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=full_env, cwd=str(cwd or PKG_PARENT), input=stdin, timeout=timeout)
    parsed = None
    for line in reversed(proc.stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                parsed = None
            break
    return Result(proc.returncode, proc.stdout, proc.stderr, parsed)


def make_root(tmp: Path, name: str = "repo") -> Path:
    repo = Path(tmp) / name
    git = repo / ".git"
    (git / "refs" / "heads").mkdir(parents=True, exist_ok=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git / "refs" / "heads" / "main").write_text("a" * 40 + "\n", encoding="utf-8")
    return repo


_DEFAULTS: dict[str, Any] = {
    "bridge.version": 1,
    "bridge.default_mode": "local",
    "bridge.reconcile_after_min": 20,
    "bridge.actor": "tester",
    "repo.allow_dirty": True,
    "ledger.db": "ledger.db",
    "executor.local.command": "claude",
    "executor.local.args": ["-p", "--output-format", "json"],
    "executor.local.prompt_arg": False,
    "executor.local.timeout_sec": 60,
    "executor.local.model": "",
    "executor.cloud.base_url": "https://api.claude.ai",
    "executor.cloud.routine_id": "",
    "executor.cloud.token_env": "CFB_CLOUD_TOKEN",
    "executor.cloud.research_preview": False,
    "executor.cloud.anthropic_beta": "",
    "executor.cloud.timeout_sec": 10,
    "executor.cloud.allow_insecure_loopback": False,
    "executor.cloud.body_extra_json": "",
    "limits.per_task_per_hour": 30,
    "limits.per_account_per_hour": 100,
    "limits.window_sec": 3600,
    "budget.enabled": False,
    "budget.budgetctl": "budgetctl",
    "budget.db": "",
    "budget.model": "free-local",
    "budget.hard_cap_usd": "5.00",
    "budget.ttl_sec": 300,
    "budget.settle_estimate": True,
    "journal.enabled": False,
    "journal.command": "run-journal",
    "journal.db": "",
    "journal.required": False,
    "journal.run_prefix": "cfb",
    "journal.timeout_sec": 20,
    "redaction.extra_patterns": [],
    "redaction.max_capture_bytes": 1048576,
}


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_scalar(v) for v in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


def write_config(root: Path, path: Path | None = None, *,
                 ledger_dir: Path | None = None,
                 claude_script: Path | str | None = None,
                 omit: Sequence[str] = (), **overrides: Any) -> Path:
    values = dict(_DEFAULTS)
    values["repo.path"] = str(root)
    values["ledger.dir"] = str(Path(ledger_dir) if ledger_dir is not None
                               else Path(root).parent / "ledger")
    if claude_script is not None:
        values["executor.local.command"] = sys.executable
        values["executor.local.args"] = [str(claude_script), "-p",
                                         "--output-format", "json"]
    values.update(overrides)
    for key in omit:
        values.pop(key, None)
    sections: dict[str, list[str]] = {}
    for dotted, value in values.items():
        parts = dotted.split(".")
        section = ".".join(parts[:-1])
        sections.setdefault(section, []).append(f"{parts[-1]} = {_scalar(value)}")
    text = ["# test bridge.toml"]
    for section in ("bridge", "repo", "ledger", "executor.local",
                    "executor.cloud", "limits", "budget", "journal", "redaction"):
        if section in sections:
            text.append("")
            text.append(f"[{section}]")
            text.extend(sections[section])
    cfg_path = Path(path) if path is not None else Path(root).parent / "bridge.toml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text("\n".join(text) + "\n", encoding="utf-8")
    return cfg_path


def make_task(path: Path, **overrides: Any) -> Path:
    doc: dict[str, Any] = {
        "schema": "cfb-task/1",
        "task_id": "TASK-001",
        "title": "테스트 작업",
        "prompt": "테스트를 실행하고 결과를 보고하라.",
        "acceptance_criteria": [
            {"id": "AC1", "text": "결과에 DONE이 있다",
             "check": {"kind": "result_contains", "value": "DONE"}},
        ],
        "forbidden_tags": [],
        "repo_head": "",
        "max_cost_usd": "1.00",
        "mode": "",
        "notes": "",
    }
    for key, value in overrides.items():
        if value is _REMOVE:
            doc.pop(key, None)
        else:
            doc[key] = value
    path = Path(path)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


class _Remove:
    pass


_REMOVE = _Remove()


def init_ledger(config_path: Path, *, actor: str = "tester") -> Result:
    return run_cli(["--config", str(config_path), "init", "--json"], env={
        "CFB_ACTOR": actor})


_FAKE_CLAUDE = '''#!/usr/bin/env python3
import json, os, sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")
prompt = sys.stdin.read() if sys.stdin is not None else ""
{extra}
exit_code = {exit_code}
if {raw!r}:
    sys.stdout.buffer.write({raw_bytes!r})
else:
    if {stdout!r}:
        sys.stdout.write({stdout!r})
    else:
        sys.stdout.write(json.dumps({{"type": "result", "subtype": "success",
                                     "is_error": False, "result": "DONE ok",
                                     "session_id": "ses-test",
                                     "total_cost_usd": 0.0042,
                                     "num_turns": 1}}) + "\\n")
if {stderr!r}:
    sys.stderr.write({stderr!r})
sys.exit(exit_code)
'''


def fake_claude(tmp: Path, *, exit_code: int = 0, stdout: str = "",
                stderr: str = "", sleep: float = 0.0,
                raw_stdout: bytes | None = None, name: str = "fake_claude.py",
                extra: str = "") -> Path:
    path = Path(tmp) / name
    extra_code = extra or (f"import time\ntime.sleep({sleep})" if sleep else "")
    body = _FAKE_CLAUDE.format(exit_code=int(exit_code), stdout=stdout,
                               stderr=stderr, extra=extra_code,
                               raw=(raw_stdout is not None),
                               raw_bytes=(raw_stdout or b""))
    path.write_text(body, encoding="utf-8")
    return path


_FAKE_BUDGET = '''#!/usr/bin/env python3
import json, sys
LOG = __LOG__
MODE = __MODE__
args = sys.argv[1:]
with open(LOG, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args, ensure_ascii=False) + "\\n")
def out(obj, code=0):
    print(json.dumps(obj))
    sys.exit(code)
cmd = next((a for a in args if a in ("version", "status", "price", "gate",
                                     "settle", "void")), "")
if cmd == "version":
    out({"version": "0.1.0"})
if cmd == "status":
    out({"kill_switches": {}, "active_cooldowns": {}})
if cmd == "price":
    out({"prices": [{"model": "free-local"}]})
if cmd == "gate":
    if MODE == "kill":
        out({"allowed": False, "code": "BC-D001", "reason": "kill"}, 3)
    if MODE == "cooldown":
        out({"allowed": False, "code": "BC-D002", "reason": "cooldown"}, 3)
    if MODE == "deny":
        out({"allowed": False, "code": "BC-D003", "reason": "limit"}, 3)
    if MODE == "settled-idem":
        out({"allowed": False, "code": "BC-D005", "reason": "settled idem"}, 3)
    if MODE == "usage-error":
        out({"error": {"code": "BC-E201", "message": "price not registered"}}, 1)
    if MODE == "bad-json":
        print("this is not json")
        sys.exit(0)
    out({"allowed": True, "reservation_id": "res-1", "est_micros": 1000000,
         "reason": "ok", "idempotent_hit": MODE == "idem-hit"})
if cmd == "settle":
    if MODE == "settle-error":
        out({"error": {"code": "BC-E301", "message": "no reservation"}}, 4)
    if MODE == "settle-amount":
        out({"error": {"code": "BC-E302", "message": "amount mismatch"}}, 4)
    out({"id": "res-1", "state": "settled", "idempotent": False})
if cmd == "void":
    out({"id": "res-1", "state": "void", "idempotent": True})
out({"error": {"code": "BC-U001", "message": "usage"}}, 1)
'''


def fake_budgetctl(tmp: Path, *, mode: str = "ok", name: str = "fake_budgetctl.py") -> Path:
    path = Path(tmp) / name
    log = Path(tmp) / f"{name}.calls.jsonl"
    log.write_text("", encoding="utf-8")
    path.write_text(_FAKE_BUDGET.replace("__LOG__", json.dumps(str(log)))
                    .replace("__MODE__", json.dumps(mode)), encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def budget_calls(script: Path) -> list[list[str]]:
    log = Path(str(script) + ".calls.jsonl")
    if not log.exists():
        return []
    out = []
    for line in log.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


_FAKE_JOURNAL = '''#!/usr/bin/env python3
import json, os, sys
MODE = __MODE__
STATE = __STATE__
LOG = __LOG__
raw = [a for a in sys.argv[1:] if a != "--json"]
with open(LOG, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(raw, ensure_ascii=False) + "\\n")
cmd = next((a for a in raw if a in ("start", "step", "intent", "complete")), "")
run = raw[raw.index("--run") + 1] if "--run" in raw else ""
try:
    state = json.load(open(STATE))
except Exception:
    state = {}
def save():
    with open(STATE, "w") as fh:
        json.dump(state, fh)
def out(obj, code=0):
    print(json.dumps(obj))
    sys.exit(code)
if cmd == "start":
    if MODE == "no-run":
        sys.exit(5)
    out({"state": "NEW"})
if cmd == "step":
    if MODE == "no-run":
        sys.exit(5)
    if MODE == "done":
        sys.exit(10)
    if MODE == "busy":
        sys.exit(13)
    if MODE == "unknown":
        sys.exit(14)
    if state.get("completed") == run:
        sys.exit(10)
    state["stepped"] = state.get("stepped", 0) + 1
    save()
    out({"lease_token": "L1", "outcome": "leased", "state": "RUNNING"})
if cmd in ("intent", "complete"):
    token = raw[raw.index("--token") + 1] if "--token" in raw else ""
    if token != "L1":
        sys.exit(13)
    if cmd == "complete":
        if MODE == "complete-fail":
            sys.exit(2)
        state["completed"] = run
        save()
    out({"state": "OK"})
sys.exit(2)
'''


def fake_journal(tmp: Path, *, mode: str = "ok", name: str = "fake_journal.py") -> Path:
    path = Path(tmp) / name
    state = Path(tmp) / f"{name}.state.json"
    state.write_text("{}", encoding="utf-8")
    log = Path(tmp) / f"{name}.calls.jsonl"
    log.write_text("", encoding="utf-8")
    path.write_text(_FAKE_JOURNAL.replace("__MODE__", json.dumps(mode))
                    .replace("__STATE__", json.dumps(str(state)))
                    .replace("__LOG__", json.dumps(str(log))), encoding="utf-8")
    os.chmod(path, 0o755)
    return path


_servers: list[ThreadingHTTPServer] = []


def start_fake_server(routes: Sequence[Mapping[str, Any]] | None = None,
                      *, delay: float = 0.0) -> tuple[str, list[dict]]:
    route_list = list(routes or [{"status": 202,
                                  "body": b'{"session_id": "ses-1", '
                                          b'"session_url": "https://claude.ai/s/1"}'}])
    requests: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            requests.append({"path": self.path, "headers": dict(self.headers),
                             "body": body})
            route = route_list[0]
            for candidate in route_list:
                if candidate.get("path") and candidate["path"] == self.path:
                    route = candidate
                    break
            if delay:
                time.sleep(delay)
            status = int(route.get("status", 200))
            data = route.get("body", b"{}")
            if isinstance(data, str):
                data = data.encode("utf-8")
            self.send_response(status)
            for key, value in (route.get("headers") or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    _servers.append(httpd)
    return f"http://127.0.0.1:{httpd.server_address[1]}", requests


def stop_servers() -> None:
    while _servers:
        httpd = _servers.pop()
        try:
            t = threading.Thread(target=httpd.shutdown, daemon=True)
            t.start()
            t.join(timeout=2.0)
            httpd.server_close()
        except Exception:
            pass


def read_evidence(ledger_dir: Path, task_id: str, attempt_id: str) -> dict:
    path = Path(ledger_dir) / "evidence" / task_id / f"{attempt_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def read_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def make_env(tmp: Path, name: str = "env", **overrides):
    """(repo, config_path, Config) — 테스트 픽스처."""
    from cc_fire_bridge.config import load_config

    repo = make_root(tmp, name=f"repo-{name}")
    cfg = write_config(repo, ledger_dir=Path(tmp) / f"ledger-{name}", **overrides)
    return repo, cfg, load_config(cfg)
