"""selftest S01~S12 — 임시 디렉터리·네트워크 0(loopback 제외)."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Sequence

from .config import load_config
from .errors import CfbError
from .ledger import Ledger, connect, map_integrity
from .models import SELFTEST_SCHEMA
from .prompt import assemble
from .task import load_task

_PKG_PARENT = Path(__file__).resolve().parent.parent

_FAKE_CLAUDE = '''\
import json, sys
prompt = "" if sys.stdin is None else sys.stdin.read()
payload = {"type": "result", "subtype": "success", "is_error": False,
           "result": "selftest ok SELFTEST", "session_id": "sel-1",
           "total_cost_usd": 0.0042, "num_turns": 1, "duration_ms": 5,
           "prompt_bytes": len(prompt)}
print(json.dumps(payload))
'''

_FAKE_JOURNAL = '''\
#!/usr/bin/env python3
import json, os, sys
state_path = os.environ["CFB_JOURNAL_STATE"]
try:
    state = json.load(open(state_path))
except Exception:
    state = {}
raw = [a for a in sys.argv[1:] if a != "--json"]
cmd = next((a for a in raw if a in ("start", "step", "intent", "complete")), "")
args = raw
def out(obj):
    print(json.dumps(obj))
def save():
    with open(state_path, "w") as fh:
        json.dump(state, fh)
if cmd == "start":
    out({"state": "NEW"}); sys.exit(0)
if cmd == "step":
    if state.get("completed"):
        sys.exit(10)
    if state.get("stepped"):
        sys.exit(13)
    state["stepped"] = True
    save(); out({"lease_token": "T1", "outcome": "leased", "state": "RUNNING"})
    sys.exit(0)
if cmd in ("intent", "complete"):
    token = args[args.index("--token") + 1] if "--token" in args else ""
    if token != "T1":
        sys.exit(13)
    if cmd == "complete":
        state["completed"] = True
        save()
    out({"state": "OK"}); sys.exit(0)
sys.exit(2)
'''


class _Server:
    def __init__(self, status: int, body: bytes) -> None:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(outer.body)))
                self.end_headers()
                self.wfile.write(outer.body)

            def log_message(self, *args):
                pass

        self.status = status
        self.body = body
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        t = threading.Thread(target=self.httpd.shutdown, daemon=True)
        t.start()
        t.join(timeout=2.0)
        self.httpd.server_close()


class _Ctx2:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.repo = tmp / "repo"
        self.cfgdir = tmp / "cfg"
        self.led = tmp / "led"
        self.config_path = self.cfgdir / "bridge.toml"
        self.claude = tmp / "fake_claude.py"
        self.journal = tmp / "fake_journal.py"
        self.journal_state = tmp / "journal_state.json"

    def setup(self) -> None:
        self.repo.mkdir(parents=True, exist_ok=True)
        (self.repo / ".git" / "refs" / "heads").mkdir(parents=True, exist_ok=True)
        (self.repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n",
                                                 encoding="utf-8")
        (self.repo / ".git" / "refs" / "heads" / "main").write_text(
            "b" * 40 + "\n", encoding="utf-8")
        self.cfgdir.mkdir(parents=True, exist_ok=True)
        self.claude.write_text(_FAKE_CLAUDE, encoding="utf-8")
        self.journal.write_text(_FAKE_JOURNAL, encoding="utf-8")
        os.chmod(self.journal, 0o755)
        self.config_path.write_text(self.toml(), encoding="utf-8")

    def toml(self, *, cloud_port: int | None = None) -> str:
        lines = [
            "[bridge]", "version = 1", 'default_mode = "local"',
            "reconcile_after_min = 20", 'actor = "selftest"', "",
            "[repo]", f'path = "{self.repo.as_posix()}"', "allow_dirty = true", "",
            "[ledger]", f'dir = "{self.led.as_posix()}"', 'db = "ledger.db"', "",
            "[executor.local]", f'command = "{Path(sys.executable).as_posix()}"',
            f'args = ["{self.claude.as_posix()}", "-p", "--output-format", "json"]',
            "prompt_arg = false", "timeout_sec = 60", 'model = ""', "",
            "[executor.cloud]",
            f'base_url = "{"https://api.claude.ai" if cloud_port is None else "http://127.0.0.1:" + str(cloud_port)}"',
            'routine_id = "sel-routine"', 'token_env = "CFB_CLOUD_TOKEN"',
            "research_preview = false", 'anthropic_beta = ""', "timeout_sec = 10",
            f"allow_insecure_loopback = {'true' if cloud_port else 'false'}",
            'body_extra_json = ""', "",
            "[limits]", "per_task_per_hour = 30", "per_account_per_hour = 100",
            "window_sec = 3600", "",
            "[budget]", "enabled = false", 'budgetctl = "budgetctl"',
            'db = ""', 'model = "free-local"', 'hard_cap_usd = "5.00"',
            "ttl_sec = 300", "settle_estimate = true", "",
            "[journal]", "enabled = false", 'command = "run-journal"',
            'db = ""', "required = false", 'run_prefix = "cfb"',
            "timeout_sec = 20", "",
            "[redaction]", "extra_patterns = []", "max_capture_bytes = 1048576", "",
        ]
        return "\n".join(lines)

    def write_task(self, *, task_id: str = "SELFTEST-1",
                   tags: Sequence[str] = ()) -> Path:
        path = self.tmp / f"task-{task_id}.json"
        doc = {
            "schema": "cfb-task/1",
            "task_id": task_id,
            "title": "selftest 작업",
            "prompt": "selftest를 실행하고 결과를 보고하라.",
            "acceptance_criteria": [
                {"id": "AC1", "text": "결과에 SELFTEST가 있다",
                 "check": {"kind": "result_contains", "value": "SELFTEST"}},
            ],
            "forbidden_tags": list(tags),
            "repo_head": "",
            "max_cost_usd": "1.00",
            "mode": "",
            "notes": "",
        }
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        return path


def _cli(ctx: _Ctx2, *args: str, env_extra: Mapping[str, str] | None = None,
         timeout: float = 120) -> tuple[int, str, str, dict | None]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(_PKG_PARENT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["NO_COLOR"] = "1"
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, "-m", "cc_fire_bridge", "--config",
         str(ctx.config_path), *args],
        capture_output=True, timeout=timeout, env=env, cwd=str(ctx.tmp))
    out = proc.stdout.decode("utf-8", errors="replace")
    err = proc.stderr.decode("utf-8", errors="replace")
    data = None
    try:
        for line in reversed(out.strip().splitlines()):
            if line.startswith("{"):
                data = json.loads(line)
                break
    except json.JSONDecodeError:
        data = None
    return proc.returncode, out, err, data


def _count(ctx: _Ctx2, sql: str) -> int:
    con = sqlite3.connect(str(ctx.led / "ledger.db"))
    try:
        return int(con.execute(sql).fetchone()[0])
    finally:
        con.close()


def run(*, keep: bool = False) -> dict[str, Any]:
    tmp = Path(tempfile.mkdtemp(prefix="cfb-selftest-"))
    ctx = _Ctx2(tmp)
    cases: list[dict] = []

    def add(cid: str, name: str, fn) -> None:
        try:
            detail = fn()
            cases.append({"id": cid, "name": name, "status": "OK",
                          "detail": str(detail or "ok")})
        except AssertionError as exc:
            cases.append({"id": cid, "name": name, "status": "FAIL",
                          "detail": str(exc)[:300]})
        except Exception as exc:  # noqa: BLE001
            cases.append({"id": cid, "name": name, "status": "FAIL",
                          "detail": f"{type(exc).__name__}: {exc}"[:300]})

    def s01() -> str:
        config = load_config(ctx.config_path)
        assert config.bridge.version == 1
        assert config.local.command
        assert config.budget.enabled is False
        assert config.ledger.db == "ledger.db"
        return f"{config.bridge.default_mode}, {config.local.timeout_sec}s"

    def s02() -> str:
        config = load_config(ctx.config_path)
        task = load_task(ctx.write_task())
        first = assemble(task, head="c" * 40, config=config, mode="local")
        second = assemble(task, head="c" * 40, config=config, mode="local")
        assert first.sha256 == second.sha256
        assert first.text == second.text
        return f"sha {first.sha256[:12]}"

    def s03() -> str:
        code, _out, err, data = _cli(ctx, "init", "--json")
        assert code == 0, (code, err)
        assert data and data["data"]["created"] is True, err
        code, _out, err, data2 = _cli(ctx, "init", "--json")
        assert code == 0 and data2["data"]["created"] is False, err
        assert data2["data"]["chain"]["events"] == data["data"]["chain"]["events"]
        return f"events {data['data']['chain']['events']}"

    def s04() -> str:
        task_path = ctx.write_task(task_id="SELFTEST-PLAN")
        code, _out, err, data = _cli(ctx, "plan", "--task", str(task_path), "--json")
        assert code == 0, (code, err)
        assert _count(ctx, "select count(*) from attempts") == 0
        assert _count(ctx, "select count(*) from audit_events") == 1
        return "attempts 0, events 1"

    def s05() -> str:
        task_path = ctx.write_task(task_id="SELFTEST-RUN")
        code, _out, err, data = _cli(ctx, "fire", "--task", str(task_path), "--json")
        assert code == 0, (code, err, data)
        status = data["data"]["status"]
        assert status == "collected", status
        evidence = Path(data["data"]["evidence_path"])
        assert evidence.is_file(), evidence
        return f"{status} ${data['data']['cost']['usd']}"

    def s06() -> str:
        task_path = ctx.write_task(task_id="SELFTEST-RUN")
        code, _out, _err, data = _cli(ctx, "fire", "--task", str(task_path), "--json")
        assert code == 2, code
        assert data["error"]["code"] == "CFB-G011", data["error"]
        return "G011"

    def s07() -> str:
        task_path = ctx.write_task(task_id="SELFTEST-TAG", tags=["pay"])
        code, _out, _err, data = _cli(ctx, "fire", "--task", str(task_path), "--json")
        assert code == 2 and data["error"]["code"] == "CFB-G006", data
        code, _out, err, data = _cli(ctx, "approve", "--task", str(task_path),
                                     "--reason", "selftest approval reason",
                                     "--json")
        assert code == 0, (code, err, data)
        approval = data["data"]["approval_hash"]
        code, _out, err, data = _cli(ctx, "fire", "--task", str(task_path),
                                     "--approval-hash", approval, "--json")
        assert code == 0, (code, err, data)
        code, _out, _err, data = _cli(ctx, "fire", "--task", str(task_path),
                                      "--approval-hash", approval, "--json")
        assert code == 2 and data["error"]["code"] in ("CFB-G007", "CFB-G011"), data
        return "G006 → approve → pass → G007"

    def s08() -> str:
        body = json.dumps({"session_id": "ses-selftest",
                           "session_url": "https://claude.ai/sessions/x?token=abc"}
                          ).encode("utf-8")
        with _Server(202, body) as server:
            ctx.config_path.write_text(ctx.toml(cloud_port=server.port),
                                       encoding="utf-8")
            task_path = ctx.write_task(task_id="SELFTEST-CLOUD")
            code, _out, err, data = _cli(
                ctx, "fire", "--task", str(task_path), "--mode", "cloud",
                "--allow-preview", "--json",
                env_extra={"CFB_CLOUD_TOKEN": "selftest-token-value"})
            assert code == 0, (code, err, data)
            assert data["data"]["status"] == "fired", data
            assert data["data"]["session"]["id"] == "ses-selftest", data
            ctx.config_path.write_text(ctx.toml(), encoding="utf-8")
            return "202 → fired"

    def s09() -> str:
        body = b'{"error": "boom"}'
        with _Server(500, body) as server:
            ctx.config_path.write_text(ctx.toml(cloud_port=server.port),
                                       encoding="utf-8")
            task_path = ctx.write_task(task_id="SELFTEST-CLOUD-500")
            code, _out, err, data = _cli(
                ctx, "fire", "--task", str(task_path), "--mode", "cloud",
                "--allow-preview", "--json",
                env_extra={"CFB_CLOUD_TOKEN": "selftest-token-value"})
            assert code == 1, (code, err, data)
            assert data["data"]["status"] == "unconfirmed", data
            code, _out, _err, data = _cli(
                ctx, "fire", "--task", str(task_path), "--mode", "cloud",
                "--allow-preview", "--json",
                env_extra={"CFB_CLOUD_TOKEN": "selftest-token-value"})
            assert code == 2 and data["error"]["code"] == "CFB-G011", data
            ctx.config_path.write_text(ctx.toml(), encoding="utf-8")
            return "500 → unconfirmed → G011"

    def s10() -> str:
        config = load_config(ctx.config_path)
        with Ledger.open(config) as ledger:
            try:
                ledger._con.execute(
                    "UPDATE audit_events SET payload_json='{}' WHERE id=1")
                raise AssertionError("UPDATE가 허용되었습니다")
            except sqlite3.IntegrityError as exc:
                mapped = map_integrity(exc)
                assert mapped.code == "CFB-D012", mapped.code
            total = _count(ctx, "select count(*) from audit_events")
            anchor = Path(config.ledger_dir()) / "chain.anchor"
            anchor.write_text(json.dumps({"chain": "cfb-chain/1",
                                          "seq": total + 5,
                                          "head": "0" * 64,
                                          "at_ms": 1}), encoding="utf-8")
            status = ledger.verify_chain()
            assert status.ok is False, status
            assert status.anchor_status == "truncated", status.anchor_status
            ledger._write_anchor()
        return "D012, anchor truncated"

    def s11() -> str:
        config = load_config(ctx.config_path)
        con = connect(config.ledger_db())
        try:
            con.execute("PRAGMA recursive_triggers=OFF")
            row = con.execute(
                "SELECT attempt_id, status FROM attempts LIMIT 1").fetchone()
            assert row is not None, "시도가 없습니다"
            attempt_id = row["attempt_id"]
            values = tuple(row2 for row2 in con.execute(
                "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)
            ).fetchone())
            columns = [d[0] for d in con.execute(
                "SELECT * FROM attempts LIMIT 0").description]
            insert_sql = (
                f"INSERT OR REPLACE INTO attempts ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' for _ in columns)})")
            try:
                con.execute(insert_sql, values)
                raise AssertionError("INSERT OR REPLACE가 허용되었습니다")
            except sqlite3.IntegrityError as exc:
                mapped = map_integrity(exc)
                assert mapped.code == "CFB-D012", mapped.code
            again = con.execute(
                "SELECT status FROM attempts WHERE attempt_id=?",
                (attempt_id,)).fetchone()["status"]
            assert again == row["status"]
        finally:
            con.close()
        return "REPLACE 차단·행 보존"

    def s12() -> str:
        if os.name == "nt":
            return "SKIP: Windows에서는 셸 스크립트 실행기를 쓰지 않습니다"
        config = load_config(ctx.config_path)
        journal_cfg = replace(config.journal, enabled=True,
                              command=str(ctx.journal), db="", required=True)
        config_j = replace(config, journal=journal_cfg)
        env = dict(os.environ)
        env["CFB_JOURNAL_STATE"] = str(ctx.journal_state)
        ctx.journal_state.write_text("{}", encoding="utf-8")
        from .journal import JournalClient
        client = JournalClient(config_j)
        old_env = dict(os.environ)
        os.environ["CFB_JOURNAL_STATE"] = str(ctx.journal_state)
        try:
            rc, _ = client.start("cfb:SELFTEST:1")
            assert rc == 0, rc
            rc, data = client.step("cfb:SELFTEST:1", "K1", 600)
            assert rc == 0 and data and data.get("lease_token") == "T1", (rc, data)
            rc, _ = client.intent("cfb:SELFTEST:1", "T1", "IDEM")
            assert rc == 0, rc
            rc, _ = client.complete("cfb:SELFTEST:1", "T1", "applied", "att-x")
            assert rc == 0, rc
            rc, _ = client.step("cfb:SELFTEST:1", "K2", 600)
            assert rc == 10, rc
        finally:
            os.environ.clear()
            os.environ.update(old_env)
        return "start→step→intent→complete, 재-step 10"

    ctx.setup()
    add("S01", "config 왕복", s01)
    add("S02", "프롬프트 결정성", s02)
    add("S03", "init 멱등", s03)
    add("S04", "plan 부작용 0", s04)
    add("S05", "fire→collected", s05)
    add("S06", "재fire G011", s06)
    add("S07", "승인 게이트", s07)
    add("S08", "클라우드 202", s08)
    add("S09", "클라우드 500", s09)
    add("S10", "체인 변조", s10)
    add("S11", "REPLACE 차단", s11)
    add("S12", "journal 4단계", s12)
    passed = sum(1 for c in cases if c["status"] == "OK")
    failed = sum(1 for c in cases if c["status"] == "FAIL")
    result = {"schema": SELFTEST_SCHEMA, "cases": cases, "passed": passed,
              "failed": failed, "__exit__": 0 if failed == 0 else 6}
    if keep:
        result["tmp"] = str(tmp)
    else:
        shutil.rmtree(tmp, ignore_errors=True)
    return result
