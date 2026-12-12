import json
import os
import random
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge import ledger as ledger_mod
from cc_fire_bridge.errors import CfbError
from cc_fire_bridge.executor import capture_paths, run_local
from cc_fire_bridge.ledger import Ledger
from cc_fire_bridge.paths import resolve_repo
from cc_fire_bridge.task import load_task


class HardeningTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        support.stop_servers()
        self._tmp.cleanup()

    def local_env(self, name, claude_kwargs=None, **overrides):
        claude = support.fake_claude(self.tmp, name=f"claude-{name}.py",
                                     **(claude_kwargs or {}))
        repo, cfg, config = support.make_env(self.tmp, name,
                                             claude_script=claude, **overrides)
        return repo, cfg, config

    def run_capture(self, config, repo, prompt="PROMPT", env=None):
        capture = capture_paths(self.tmp / "cap")
        return run_local(config, prompt, cwd=repo, capture=capture,
                         patterns=config.patterns(), env=env)

    def ledger_env(self, name):
        repo, cfg, config = support.make_env(self.tmp, name)
        support.init_ledger(cfg)
        ledger = Ledger.open(config)
        return repo, cfg, config, ledger

    def test_hd01_stdout_secret(self):
        secret = "sk-ant-" + "A" * 24
        repo, cfg, config = self.local_env(
            "hd01", {"stdout": f"log {secret}\n"})
        outcome = self.run_capture(config, repo)
        stored = Path(outcome.stdout_path).read_text(encoding="utf-8")
        self.assertNotIn(secret, stored)
        self.assertIn("REDACTED", stored)

    def test_hd02_stderr_secret(self):
        secret = "ghp_" + "a" * 30
        repo, cfg, config = self.local_env("hd02", {"stderr": f"err {secret}\n"})
        outcome = self.run_capture(config, repo)
        stored = Path(outcome.stderr_path).read_text(encoding="utf-8")
        self.assertNotIn(secret, stored)

    def test_hd03_env_value(self):
        token = "env-token-value-1234"
        repo, cfg, config = self.local_env(
            "hd03", {"stdout": f"token {token}\n"})
        outcome = self.run_capture(config, repo,
                                   env={"CFB_CLOUD_TOKEN": token})
        stored = Path(outcome.stdout_path).read_text(encoding="utf-8")
        self.assertIn("[REDACTED:env]", stored)
        self.assertNotIn(token, stored)

    def test_hd04_osc52(self):
        repo, cfg, config = self.local_env(
            "hd04", {"raw_stdout": b"\x1b]52;c;ZXZpbA==\x07done\n"})
        outcome = self.run_capture(config, repo)
        stored = Path(outcome.stdout_path).read_text(encoding="utf-8")
        self.assertIn("[OSC52]", stored)
        self.assertNotIn("\x1b", stored)

    def test_hd05_bidi_removed(self):
        from cc_fire_bridge.text import sanitize_controls
        cleaned, count = sanitize_controls("제\u202e목\u200b입니다")
        self.assertEqual(cleaned, "제목입니다")
        self.assertEqual(count, 2)

    def test_hd06_path_escape(self):
        task_path = support.make_task(self.tmp / "hd06.json", acceptance_criteria=[
            {"id": "AC1", "text": "x", "check": {"kind": "grep",
                                                 "path": "../etc",
                                                 "pattern": "x"}}])
        with self.assertRaises(CfbError) as ctx:
            load_task(task_path)
        self.assertEqual(ctx.exception.code, "CFB-E116")

    def test_hd07_link_acceptance(self):
        from cc_fire_bridge.collect import evaluate_acceptance
        repo, cfg, config, ledger = self.ledger_env("hd07")
        try:
            target = repo / "real.txt"
            target.write_text("x", encoding="utf-8")
            link = repo / "link.txt"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("심볼릭 링크 권한 없음")
            task = load_task(support.make_task(
                self.tmp / "hd07.json", acceptance_criteria=[
                    {"id": "AC1", "text": "x",
                     "check": {"kind": "file_exists", "path": "link.txt"}}]))
            acceptance = evaluate_acceptance(task, resolve_repo(repo),
                                             pre_hashes={}, result_text="")
            self.assertEqual(acceptance.overall, "fail")
        finally:
            ledger.close()

    def test_hd08_concurrent_fire(self):
        claude = support.fake_claude(self.tmp, name="claude-hd08.py", sleep=0.6)
        repo, cfg, config = support.make_env(self.tmp, "hd08",
                                             claude_script=claude)
        support.init_ledger(cfg)
        task = support.make_task(self.tmp / "hd08.json")
        results = []

        def fire():
            results.append(support.run_cli(["--config", str(cfg), "fire",
                                            "--task", str(task), "--json"]))

        threads = [threading.Thread(target=fire) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
            self.assertFalse(thread.is_alive(), "hd08 thread hung")
        codes = sorted(result.code for result in results)
        self.assertEqual(codes, [0, 2], [r.out for r in results])
        blocked = [r for r in results if r.code == 2][0]
        self.assertEqual(blocked.error_code(), "CFB-G011")

    def test_hd09_approval_reuse(self):
        from cc_fire_bridge.gate import make_approval
        repo, cfg, config, ledger = self.ledger_env("hd09")
        try:
            task = load_task(support.make_task(self.tmp / "hd09.json",
                                               forbidden_tags=["pay"]))
            approval = make_approval(task, "a" * 64, "", mode="local",
                                     reason="재사용 검사 사유", expires_min=60,
                                     actor="t", now=support.NOW)
            ledger.add_approval(approval)
            first = ledger.insert_planned(
                task=load_task(support.make_task(self.tmp / "hd09b.json")),
                attempt_id=ledger.new_attempt_id(), mode="local",
                idem_key="1" * 64, est_micros=1, approval=None, pre_hashes={},
                actor="t", now=support.NOW)
            self.assertTrue(ledger.use_approval(approval.hash, first.attempt_id))
            second = ledger.insert_planned(
                task=load_task(support.make_task(self.tmp / "hd09c.json")),
                attempt_id=ledger.new_attempt_id(), mode="local",
                idem_key="2" * 64, est_micros=1, approval=None, pre_hashes={},
                actor="t", now=support.NOW)
            self.assertFalse(ledger.use_approval(approval.hash, second.attempt_id))
        finally:
            ledger.close()

    def test_hd10_prompt_changed_after_approval(self):
        from cc_fire_bridge.gate import evaluate_gates, make_approval
        from cc_fire_bridge.prompt import assemble
        repo, cfg, config, ledger = self.ledger_env("hd10")
        try:
            task_v1 = load_task(support.make_task(self.tmp / "hd10a.json",
                                                  forbidden_tags=["pay"],
                                                  prompt="첫 요청"))
            repo_info = resolve_repo(repo)
            prompt = assemble(task_v1, head=repo_info.head, config=config,
                              mode="local")
            approval = make_approval(task_v1, prompt.sha256, repo_info.head,
                                     mode="local", reason="승인 사유 검사",
                                     expires_min=60, actor="t", now=support.NOW)
            ledger.add_approval(approval)
            task_v2 = load_task(support.make_task(self.tmp / "hd10b.json",
                                                  forbidden_tags=["pay"],
                                                  prompt="두 번째 요청"))
            result = evaluate_gates(config, task_v2, ledger, repo_info,
                                    mode="local", approval_hash=approval.hash,
                                    now=support.NOW, env={})
            self.assertEqual(result.denials[0].code, "CFB-G007")
        finally:
            ledger.close()

    def test_hd11_direct_update(self):
        repo, cfg, config, ledger = self.ledger_env("hd11")
        try:
            task = load_task(support.make_task(self.tmp / "hd11.json"))
            ledger.insert_planned(
                task=task, attempt_id=ledger.new_attempt_id(), mode="local",
                idem_key="d" * 64, est_micros=1, approval=None, pre_hashes={},
                actor="t", now=support.NOW)
            con = ledger_mod.connect(config.ledger_db())
            try:
                with self.assertRaises(sqlite3.IntegrityError) as ctx:
                    con.execute("UPDATE attempts SET mode='cloud'")
                self.assertEqual(ledger_mod.map_integrity(ctx.exception).code,
                                 "CFB-D012")
            finally:
                con.close()
        finally:
            ledger.close()

    def test_hd12_event_hash_forgery(self):
        repo, cfg, config, ledger = self.ledger_env("hd12")
        try:
            con = ledger_mod.connect(config.ledger_db())
            con.execute("DROP TRIGGER audit_events_no_update")
            con.execute("UPDATE audit_events SET hash=? WHERE id=1", ("f" * 64,))
            con.close()
            status = ledger.verify_chain()
            self.assertFalse(status.ok)
            self.assertEqual(status.first_bad_id, 1)
        finally:
            ledger.close()

    def test_hd13_last_event_deleted(self):
        repo, cfg, config, ledger = self.ledger_env("hd13")
        try:
            con = ledger_mod.connect(config.ledger_db())
            con.execute("DROP TRIGGER audit_events_no_delete")
            con.execute("DELETE FROM audit_events WHERE id=1")
            con.close()
            status = ledger.verify_chain()
            self.assertFalse(status.ok)
            self.assertEqual(status.anchor_status, "truncated")
        finally:
            ledger.close()

    def test_hd14_ten_mib_stdout(self):
        repo, cfg, config = self.local_env(
            "hd14", {"stdout": "x" * (10 * 1024 * 1024)})
        started = time.monotonic()
        outcome = self.run_capture(config, repo)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 60)
        self.assertLessEqual(Path(outcome.stdout_path).stat().st_size,
                             config.redaction.max_capture_bytes)

    def test_hd15_large_http(self):
        from cc_fire_bridge.executor import fire_cloud
        url, _requests = support.start_fake_server([
            {"status": 202, "body": b"y" * (70 * 1024)}])
        _repo, _cfg, config = support.make_env(
            self.tmp, "hd15", **{"executor.cloud.base_url": url,
                                 "executor.cloud.routine_id": "r",
                                 "executor.cloud.allow_insecure_loopback": True})
        outcome = fire_cloud(config, "p", attempt_id="att-" + "0" * 20,
                             task_id="T", idem_key="i" * 64, patterns=(),
                             env={"CFB_CLOUD_TOKEN": "t" * 12})
        self.assertEqual(outcome.error_code, "CFB-X011")

    def test_hd16_redos_patterns(self):
        patterns = ["(a+)+", "(a*)+", "(a+)*", "(?:x+)+", "(.*)*",
                    "([a-z]+)+", "(\\d+)+", "(a)\\1"]
        for index, pattern in enumerate(patterns):
            task_path = support.make_task(
                self.tmp / f"hd16-{index}.json", acceptance_criteria=[
                    {"id": "AC1", "text": "x",
                     "check": {"kind": "grep", "path": "a.txt",
                               "pattern": pattern}}])
            with self.assertRaises(CfbError) as ctx:
                load_task(task_path)
            self.assertEqual(ctx.exception.code, "CFB-E116", pattern)

    def test_hd17_toml_fuzz(self):
        from cc_fire_bridge import tomlsubset
        base = support.write_config(support.make_root(self.tmp, name="hd17"))
        text = base.read_text(encoding="utf-8")
        rng = random.Random(20261212)
        alphabet = "#[]=\"'\\ 0123456789abc\t\n-_,."
        for _ in range(200):
            chars = list(text)
            for _ in range(3):
                index = rng.randrange(len(chars))
                chars[index] = rng.choice(alphabet)
            mutated = "".join(chars)
            try:
                tomlsubset.parse(mutated)
            except CfbError:
                pass

    def test_hd18_task_fuzz(self):
        path = support.make_task(self.tmp / "hd18.json")
        text = path.read_text(encoding="utf-8")
        rng = random.Random(20261213)
        alphabet = '{}[]",:0123456789abc\n '
        for _ in range(200):
            chars = list(text)
            for _ in range(3):
                index = rng.randrange(len(chars))
                chars[index] = rng.choice(alphabet)
            mutated = self.tmp / "hd18-mut.json"
            mutated.write_text("".join(chars), encoding="utf-8")
            try:
                load_task(mutated)
            except CfbError:
                pass
            except (UnicodeDecodeError, ValueError):
                pass

    def test_hd19_foreign_ledger(self):
        repo, cfg, config = support.make_env(self.tmp, "hd19",
                                             **{"ledger.db": "other.db"})
        config.ledger_dir().mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(config.ledger_db()))
        con.execute("CREATE TABLE price (model TEXT)")
        con.execute("PRAGMA application_id = 999")
        con.commit()
        con.close()
        with self.assertRaises(CfbError) as ctx:
            Ledger.open(config)
        self.assertEqual(ctx.exception.code, "CFB-D003")

    def test_hd20_bad_task_id(self):
        path = support.make_task(self.tmp / "hd20.json", task_id="TASK\n1")
        with self.assertRaises(CfbError) as ctx:
            load_task(path)
        self.assertEqual(ctx.exception.code, "CFB-E115")
        nul = self.tmp / "hd20nul.json"
        nul.write_bytes(b'{"schema":"cfb-task/1", "task_id":"A\x00B"}')
        with self.assertRaises(CfbError) as ctx2:
            load_task(nul)
        self.assertEqual(ctx2.exception.code, "CFB-E113")

    def test_hd21_evidence_secret(self):
        from cc_fire_bridge.collect import write_evidence
        repo, cfg, config = support.make_env(self.tmp, "hd21")
        evidence = {"schema": "cfb-evidence/1",
                    "artifacts": {"result_excerpt": "sk-ant-" + "b" * 24}}
        with self.assertRaises(CfbError) as ctx:
            write_evidence(config, evidence, task_id="T", attempt_id="att-x")
        self.assertEqual(ctx.exception.code, "CFB-X013")

    def test_hd22_threads_write(self):
        repo, cfg, config, ledger = self.ledger_env("hd22")
        ledger.close()
        errors = []

        def worker(index):
            try:
                with Ledger.open(config) as local:
                    for _ in range(5):
                        local.record_call(task_id=f"TH-{index}", attempt_id=None,
                                          mode="local", outcome="fired",
                                          now=support.NOW + index)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
            self.assertFalse(thread.is_alive(), "hd22 thread hung")
        self.assertEqual(errors, [])
        with Ledger.open(config) as check:
            total = check.count_calls(task_id="TH-0", since_ms=0)[1]
            self.assertEqual(total, 40)
            self.assertTrue(check.verify_chain().ok)

    def test_hd23_sqlite_cli_replace(self):
        repo, cfg, config, ledger = self.ledger_env("hd23")
        try:
            task = load_task(support.make_task(self.tmp / "hd23.json"))
            attempt = ledger.insert_planned(
                task=task, attempt_id=ledger.new_attempt_id(), mode="local",
                idem_key="c" * 64, est_micros=1, approval=None, pre_hashes={},
                actor="t", now=support.NOW)
        finally:
            ledger.close()
        con = sqlite3.connect(str(config.ledger_db()), isolation_level=None)
        try:
            row = con.execute("SELECT * FROM attempts WHERE attempt_id=?",
                              (attempt.attempt_id,)).fetchone()
            columns = [d[0] for d in con.execute(
                "SELECT * FROM attempts LIMIT 0").description]
            sql = (f"INSERT OR REPLACE INTO attempts ({', '.join(columns)}) "
                   f"VALUES ({', '.join('?' for _ in columns)})")
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                con.execute(sql, row)
            self.assertEqual(ledger_mod.map_integrity(ctx.exception).code,
                             "CFB-D012")
        finally:
            con.close()

    def test_hd24_chain_rehashed(self):
        repo, cfg, config, ledger = self.ledger_env("hd24")
        try:
            for index in range(3):
                ledger.add_event("report", task_id=None, attempt_id=None,
                                 actor="t", payload={"n": index},
                                 now=support.NOW + index)
            con = ledger_mod.connect(config.ledger_db())
            con.execute("DROP TRIGGER audit_events_no_update")
            row = con.execute("SELECT * FROM audit_events WHERE id=2").fetchone()
            body = {"chain": "cfb-chain/1", "id": int(row["id"]),
                    "at_ms": int(row["at_ms"]), "event_type": row["event_type"],
                    "task_id": row["task_id"], "attempt_id": row["attempt_id"],
                    "actor": row["actor"],
                    "payload_json": '{"tampered":true}',
                    "prev_hash": row["prev_hash"]}
            from cc_fire_bridge.text import canonical_json, sha256_hex
            digest = sha256_hex(canonical_json(body))
            con.execute("UPDATE audit_events SET payload_json=?, hash=? WHERE id=2",
                        ('{"tampered":true}', digest))
            con.close()
            status = ledger.verify_chain()
            self.assertFalse(status.ok)
            self.assertEqual(status.first_bad_id, 3)
        finally:
            ledger.close()

    def test_hd25_journal_reentry(self):
        journal = support.fake_journal(self.tmp, mode="busy",
                                       name="journal-hd25.py")
        claude = support.fake_claude(self.tmp, name="claude-hd25.py")
        repo, cfg, config = support.make_env(
            self.tmp, "hd25", claude_script=claude,
            **{"journal.enabled": True, "journal.command": str(journal),
               "journal.required": True})
        support.init_ledger(cfg)
        task = support.make_task(self.tmp / "hd25.json")
        result = support.run_cli(["--config", str(cfg), "fire", "--task",
                                  str(task), "--json"])
        self.assertEqual(result.code, 2, result.err)
        self.assertEqual(result.error_code(), "CFB-G014")

    # ── v1.2 감사 회귀 ──────────────────────────────────────────────
    def test_hd26_cloud_session_id_redacted(self):
        """서버 응답의 session_id도 비신뢰 출력이다 — 원장·증거로 가기 전에 리다크션."""
        secret = "sk-ant-" + "Z" * 24
        body = json.dumps({"session_id": secret,
                           "session_url": "https://claude.ai/s/1?access_token=" + "q" * 12
                           }).encode("utf-8")
        url, _requests = support.start_fake_server([{"status": 202, "body": body}])
        repo, cfg, config = support.make_env(
            self.tmp, "hd26", **{"executor.cloud.base_url": url,
                                 "executor.cloud.routine_id": "r",
                                 "executor.cloud.allow_insecure_loopback": True})
        support.init_ledger(cfg)
        task = support.make_task(self.tmp / "hd26.json")
        result = support.run_cli(
            ["--config", str(cfg), "fire", "--task", str(task), "--mode", "cloud",
             "--json"],
            env={"CFB_CLOUD_TOKEN": "token-value-1234"})
        self.assertEqual(result.code, 0, result.out + result.err)
        attempt = result.attempt()
        self.assertNotIn(secret, json.dumps(result.data, ensure_ascii=False))
        con = sqlite3.connect(str(config.ledger_db()))
        try:
            for table, column in (("attempts", "session_id"),
                                  ("attempts", "session_url"),
                                  ("audit_events", "payload_json")):
                for (value,) in con.execute(f"SELECT {column} FROM {table}"):
                    if value is None:
                        continue
                    self.assertNotIn(secret, value)
                    self.assertNotIn("access_token", value)
        finally:
            con.close()
        self.assertIn("REDACTED", attempt["session"]["id"])

    def test_hd27_task_path_link_rejected(self):
        """--task는 링크/정션을 따라 읽지 않는다(§16.1)."""
        repo, cfg, config = support.make_env(self.tmp, "hd27")
        support.init_ledger(cfg)
        real = support.make_task(self.tmp / "hd27-real.json")
        link = self.tmp / "hd27-link.json"
        try:
            link.symlink_to(real)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크 권한 없음")
        result = support.run_cli(["--config", str(cfg), "plan", "--task", str(link),
                                  "--json"])
        self.assertEqual(result.code, 3, result.out + result.err)
        self.assertEqual(result.error_code(), "CFB-E119")
        # 평범한 절대 경로는 그대로 통과한다(봉인은 링크만 거절한다).
        ok = support.run_cli(["--config", str(cfg), "plan", "--task", str(real),
                              "--json"])
        self.assertEqual(ok.code, 0, ok.err)

    def test_hd28_ledger_db_link_rejected(self):
        """ledger.db가 링크·디렉터리면 초기화하지 않는다(§15.4 check_db_path)."""
        repo, cfg, config = support.make_env(self.tmp, "hd28")
        victim = self.tmp / "hd28-victim.db"
        victim.write_bytes(b"")
        config.ledger_dir().mkdir(parents=True, exist_ok=True)
        db = config.ledger_db()
        try:
            db.symlink_to(victim)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크 권한 없음")
        result = support.run_cli(["--config", str(cfg), "init", "--json"])
        self.assertEqual(result.code, 3, result.out + result.err)
        self.assertEqual(result.error_code(), "CFB-E119")
        self.assertEqual(victim.read_bytes(), b"")
        db.unlink()
        db.mkdir()
        result = support.run_cli(["--config", str(cfg), "init", "--json"])
        self.assertEqual(result.code, 3, result.out + result.err)
        self.assertEqual(result.error_code(), "CFB-E104")

    def test_hd29_evidence_dir_link_refused(self):
        """evidence/<task>가 링크면 그 너머에 증거를 쓰지 않는다."""
        claude = support.fake_claude(self.tmp, name="claude-hd29.py")
        repo, cfg, config = support.make_env(self.tmp, "hd29", claude_script=claude)
        support.init_ledger(cfg)
        victim = self.tmp / "hd29-victim"
        victim.mkdir()
        task = support.make_task(self.tmp / "hd29.json", task_id="HD29")
        target = config.evidence_dir() / "HD29"
        config.evidence_dir().mkdir(parents=True, exist_ok=True)
        try:
            target.symlink_to(victim, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크 권한 없음")
        result = support.run_cli(["--config", str(cfg), "fire", "--task", str(task),
                                  "--json"])
        self.assertNotEqual(result.code, 0, result.out + result.err)
        self.assertEqual(list(victim.iterdir()), [])

    def test_hd30_extra_patterns_redos_rejected(self):
        """리다크션 패턴은 실행 시간 예산이 없으므로 ReDoS를 설정 단계에서 거절한다."""
        for index, pattern in enumerate(["(a+)+$", "(a|aa)+$", "(a*)*b",
                                        "(x+x+)+y", "(.*a){12}"]):
            root = support.make_root(self.tmp, name=f"hd30-{index}")
            cfg = support.write_config(root, **{"redaction.extra_patterns": [pattern]})
            result = support.run_cli(["--config", str(cfg), "status", "--json"])
            self.assertEqual(result.code, 3, (pattern, result.out, result.err))
            self.assertEqual(result.error_code(), "CFB-E109", pattern)
        root = support.make_root(self.tmp, name="hd30-ok")
        cfg = support.write_config(root, **{"redaction.extra_patterns": ["sk-[a-z0-9]{8,}"]})
        result = support.run_cli(["--config", str(cfg), "status", "--json"])
        self.assertIn(result.code, (0, 5), result.out + result.err)

    def test_hd31_actor_and_reason_controls_stripped(self):
        """--actor·--reason의 제어문자는 원장에 날것으로 남지 않는다(§15.2)."""
        repo, cfg, config = support.make_env(self.tmp, "hd31")
        support.init_ledger(cfg)
        evil = "evil\x1b]52;c;SGk=\x07actor\u202e"
        result = support.run_cli(["--config", str(cfg), "--actor", evil,
                                  "report", "--record", "--json"])
        self.assertEqual(result.code, 0, result.out + result.err)
        task = support.make_task(self.tmp / "hd31.json", task_id="HD31",
                                 forbidden_tags=["pay"])
        reason = "이유\x1b[31m" + "입니다"
        approved = support.run_cli(["--config", str(cfg), "approve", "--task",
                                    str(task), "--reason", reason, "--json"])
        self.assertEqual(approved.code, 0, approved.out + approved.err)
        con = sqlite3.connect(str(config.ledger_db()))
        try:
            actors = [row[0] for row in con.execute("SELECT actor FROM audit_events")]
            reasons = [row[0] for row in con.execute("SELECT reason FROM approvals")]
        finally:
            con.close()
        for value in actors + reasons:
            self.assertNotIn("\x1b", value)
            self.assertNotIn("\x07", value)
            self.assertNotIn("\u202e", value)
        self.assertIn("evil", "".join(actors))
        # 이유·기록자에 붙여넣은 비밀값도 원장에 남지 않는다
        secret = "Bearer abcdefghijklmnopqrstuvwxyz"
        pasted = support.run_cli(["--config", str(cfg), "--actor", secret, "report",
                                  "--record", "--json"])
        self.assertEqual(pasted.code, 0, pasted.out + pasted.err)
        task2 = support.make_task(self.tmp / "hd31b.json", task_id="HD31B",
                                  forbidden_tags=["send"])
        approved2 = support.run_cli(["--config", str(cfg), "approve", "--task",
                                      str(task2), "--reason",
                                      "실수로 토큰을 붙였습니다 " + secret, "--json"])
        self.assertEqual(approved2.code, 0, approved2.out + approved2.err)
        con = sqlite3.connect(str(config.ledger_db()))
        try:
            rows = [row[0] for row in con.execute(
                "SELECT actor FROM audit_events")]
            rows += [row[0] for row in con.execute("SELECT reason FROM approvals")]
        finally:
            con.close()
        for value in rows:
            self.assertNotIn(secret, value)

    def test_hd33_latest_json_refreshed(self):
        """collected 재수집은 원장 acceptance를 고치고 latest.json도 그 뷰를 따라간다(§10.3)."""
        claude = support.fake_claude(self.tmp, name="claude-hd33.py")
        repo, cfg, config = support.make_env(self.tmp, "hd33", claude_script=claude)
        support.init_ledger(cfg)
        task = support.make_task(self.tmp / "hd33.json", task_id="HD33")
        fired = support.run_cli(["--config", str(cfg), "fire", "--task", str(task),
                                 "--json"])
        self.assertEqual(fired.code, 0, fired.out + fired.err)
        attempt = fired.attempt()
        first_evidence = support.read_evidence(config.ledger_dir(), "HD33",
                                               attempt["attempt_id"])
        self.assertEqual(first_evidence["acceptance"]["overall"], "pass")
        latest = config.evidence_dir() / "HD33" / "latest.json"
        first = json.loads(latest.read_text(encoding="utf-8"))
        # 결과 텍스트를 잃은 뒤 재수집 → 원장 판정은 unverified, latest도 같아야 한다
        (config.attempts_dir() / attempt["attempt_id"] / "stdout.log").unlink()
        recollect = support.run_cli(["--config", str(cfg), "collect", "--attempt",
                                     attempt["attempt_id"], "--json"])
        self.assertEqual(recollect.code, 0, recollect.out + recollect.err)
        second = json.loads(latest.read_text(encoding="utf-8"))
        self.assertEqual(second["acceptance"]["overall"], "unverified", second)
        self.assertNotEqual(first["generated_at"], second["generated_at"])
        report = support.run_cli(["--config", str(cfg), "report", "--since", "7d",
                                  "--json"])
        latest_overall = report.payload()["report"]["tasks"][0]["latest"]["acceptance_overall"]
        self.assertEqual(latest_overall, second["acceptance"]["overall"])

    def test_hd34_again_records_override_event(self):
        """--again은 override 이벤트(prior_attempt_id·reason·salt)를 남긴다(§8.2)."""
        claude = support.fake_claude(self.tmp, name="claude-hd34.py")
        repo, cfg, config = support.make_env(self.tmp, "hd34", claude_script=claude)
        support.init_ledger(cfg)
        task = support.make_task(self.tmp / "hd34.json", task_id="HD34")
        first = support.run_cli(["--config", str(cfg), "fire", "--task", str(task),
                                 "--json"])
        self.assertEqual(first.code, 0, first.out + first.err)
        prior = first.attempt()["attempt_id"]
        again = support.run_cli(["--config", str(cfg), "fire", "--task", str(task),
                                 "--again", "--reason", "이중 지출을 감수한 재실행",
                                 "--json"])
        self.assertEqual(again.code, 0, again.out + again.err)
        self.assertEqual(again.payload()["status"], "collected")
        self.assertIn("CFB-W013", again.envelope["warnings"])
        con = sqlite3.connect(str(config.ledger_db()))
        try:
            rows = con.execute(
                "SELECT payload_json FROM audit_events WHERE event_type='override'").fetchall()
        finally:
            con.close()
        self.assertEqual(len(rows), 1, rows)
        payload = json.loads(rows[0][0])
        self.assertEqual(payload["prior_attempt_id"], prior)
        self.assertEqual(payload["reason"], "이중 지출을 감수한 재실행")
        self.assertEqual(payload["salt"], 1)
        # W013은 증거에도 남는다
        evidence = support.read_evidence(config.ledger_dir(), "HD34",
                                         again.attempt()["attempt_id"])
        self.assertIn("CFB-W013", evidence["warnings"])

    def test_hd35_spawn_failure_is_clean_failure(self):
        """실행기를 못 찾으면 내부 오류(X001)가 아니라 failed 시도로 끝난다(§8.3 14단계)."""
        repo, cfg, config = support.make_env(
            self.tmp, "hd35",
            **{"executor.local.command": str(self.tmp / "no-such-cmd")})
        support.init_ledger(cfg)
        task = support.make_task(self.tmp / "hd35.json", task_id="HD35")
        result = support.run_cli(["--config", str(cfg), "fire", "--task", str(task),
                                  "--json"])
        self.assertEqual(result.code, 1, result.out + result.err)
        self.assertEqual(result.payload()["status"], "failed")
        self.assertEqual(result.attempt()["error_code"], "CFB-X002")
        evidence = support.read_evidence(config.ledger_dir(), "HD35",
                                         result.attempt()["attempt_id"])
        self.assertEqual(evidence["status"], "failed")
        self.assertEqual(evidence["error"]["code"], "CFB-X002")

    def test_hd32_guard_rows_not_deletable(self):
        """guard 행 삭제로 REPLACE 방지를 무너뜨릴 수 없다."""
        repo, cfg, config, ledger = self.ledger_env("hd32")
        try:
            task = load_task(support.make_task(self.tmp / "hd32.json"))
            attempt = ledger.insert_planned(
                task=task, attempt_id=ledger.new_attempt_id(), mode="local",
                idem_key="e" * 64, est_micros=1, approval=None, pre_hashes={},
                actor="t", now=support.NOW)
        finally:
            ledger.close()
        con = sqlite3.connect(str(config.ledger_db()))
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("DELETE FROM immutability_guard WHERE kind='attempt'")
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE immutability_guard SET fingerprint='x'")
            row = con.execute("SELECT * FROM attempts WHERE attempt_id=?",
                              (attempt.attempt_id,)).fetchone()
            columns = [d[0] for d in con.execute(
                "SELECT * FROM attempts LIMIT 0").description]
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute(f"INSERT OR REPLACE INTO attempts ({', '.join(columns)})"
                            f" VALUES ({', '.join('?' for _ in columns)})", row)
        finally:
            con.close()
    def test_hd36_conflicting_mode_flags_rejected(self):
        """--wait/--no-wait, --resolve/--dry-run은 모순이다(후자가 조용히 무시되면 안 된다)."""
        claude = support.fake_claude(self.tmp, name="claude-hd36.py")
        repo, cfg, config = support.make_env(self.tmp, "hd36", claude_script=claude)
        support.init_ledger(cfg)
        task = support.make_task(self.tmp / "hd36.json", task_id="HD36")
        both = support.run_cli(["--config", str(cfg), "fire", "--task", str(task),
                                "--wait", "--no-wait", "--json"])
        self.assertEqual(both.code, 3, both.out + both.err)
        self.assertEqual(both.error_code(), "CFB-U002")
        con = sqlite3.connect(str(config.ledger_db()))
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0],
                             0)
        finally:
            con.close()
        fired = support.run_cli(["--config", str(cfg), "fire", "--task", str(task),
                                 "--no-wait", "--json"])
        self.assertEqual(fired.code, 0, fired.out + fired.err)
        attempt = fired.attempt()["attempt_id"]
        resolved = support.run_cli(["--config", str(cfg), "reconcile", "--resolve",
                                    attempt, "--as", "failed", "--reason",
                                    "드라이런과 함께 쓰면 안 됩니다", "--dry-run",
                                    "--json"])
        self.assertEqual(resolved.code, 3, resolved.out + resolved.err)
        self.assertEqual(resolved.error_code(), "CFB-U002")
        con = sqlite3.connect(str(config.ledger_db()))
        try:
            status = con.execute("SELECT status FROM attempts WHERE attempt_id=?",
                                 (attempt,)).fetchone()[0]
        finally:
            con.close()
        self.assertEqual(status, "fired")


if __name__ == "__main__":
    unittest.main()
