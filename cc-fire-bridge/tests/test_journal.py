import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge.journal import JournalClient


class JournalTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def env(self, name, journal_mode="ok", required=False, exit_code=0):
        journal = support.fake_journal(self.tmp, mode=journal_mode,
                                       name=f"journal-{name}.py")
        claude = support.fake_claude(self.tmp, name=f"claude-{name}.py",
                                     exit_code=exit_code,
                                     extra="open({!r}, 'w').write('ran')".format(
                                         str(self.tmp / f"ran-{name}")))
        repo, cfg, config = support.make_env(
            self.tmp, name, claude_script=claude,
            **{"journal.enabled": True, "journal.command": str(journal),
               "journal.required": required})
        support.init_ledger(cfg)
        return repo, cfg, config, journal

    def calls(self, journal):
        log = Path(str(journal) + ".calls.jsonl")
        if not log.exists():
            return []
        return [json.loads(line) for line in
                log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_jt01_start_failure_without_required(self):
        repo, cfg, config, _journal = self.env("jt01", journal_mode="no-run")
        task_path = support.make_task(self.tmp / "jt01.json")
        result = support.run_cli(["--config", str(cfg), "fire", "--task",
                                  str(task_path), "--json"])
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.attempt()["status"], "collected")

    def test_jt02_required_start_failure_blocks(self):
        repo, cfg, config, _journal = self.env("jt02", journal_mode="no-run",
                                              required=True)
        task_path = support.make_task(self.tmp / "jt02.json")
        result = support.run_cli(["--config", str(cfg), "fire", "--task",
                                  str(task_path), "--json"])
        self.assertEqual(result.code, 2, result.err)
        self.assertEqual(result.error_code(), "CFB-G014")
        self.assertFalse((self.tmp / "ran-jt02").exists())

    def test_jt03_lease_token_roundtrip(self):
        journal = support.fake_journal(self.tmp, name="journal-jt03.py")
        _repo, _cfg, config = support.make_env(
            self.tmp, "jt03", **{"journal.enabled": True,
                                 "journal.command": str(journal)})
        client = JournalClient(config)
        rc, _ = client.start("cfb:JT03:1")
        self.assertEqual(rc, 0)
        rc, data = client.step("cfb:JT03:1", "K1", 600)
        self.assertEqual(rc, 0)
        self.assertEqual(data["lease_token"], "L1")
        rc, _ = client.intent("cfb:JT03:1", data["lease_token"], "IDEM")
        self.assertEqual(rc, 0)

    def test_jt04_idem_token_rejected(self):
        journal = support.fake_journal(self.tmp, name="journal-jt04.py")
        _repo, _cfg, config = support.make_env(
            self.tmp, "jt04", **{"journal.enabled": True,
                                 "journal.command": str(journal)})
        client = JournalClient(config)
        client.start("cfb:JT04:1")
        client.step("cfb:JT04:1", "K1", 600)
        rc, _ = client.intent("cfb:JT04:1", "IDEM" * 16, "IDEM")
        self.assertEqual(rc, 13)
        _repo2, cfg2, _config2, _journal2 = self.env("jt04b", journal_mode="busy",
                                                     required=True)
        task_path = support.make_task(self.tmp / "jt04b.json")
        result = support.run_cli(["--config", str(cfg2), "fire", "--task",
                                  str(task_path), "--json"])
        self.assertEqual(result.code, 2, result.err)
        self.assertEqual(result.error_code(), "CFB-G014")

    def test_jt05_key_differs_per_attempt(self):
        repo, cfg, config, journal = self.env("jt05")
        first = support.make_task(self.tmp / "jt05a.json", task_id="JT05-A")
        second = support.make_task(self.tmp / "jt05b.json", task_id="JT05-B")
        one = support.run_cli(["--config", str(cfg), "fire", "--task", str(first),
                               "--json"])
        two = support.run_cli(["--config", str(cfg), "fire", "--task", str(second),
                               "--json"])
        self.assertEqual(one.code, 0, one.err)
        self.assertEqual(two.code, 0, two.err)
        keys = [call[call.index("--key") + 1] for call in self.calls(journal)
                if "step" in call]
        self.assertEqual(len(keys), 2, keys)
        self.assertNotEqual(keys[0], keys[1])

    def test_jt06_effect_applied(self):
        repo, cfg, config, journal = self.env("jt06")
        task_path = support.make_task(self.tmp / "jt06.json")
        result = support.run_cli(["--config", str(cfg), "fire", "--task",
                                  str(task_path), "--json"])
        self.assertEqual(result.code, 0, result.err)
        completes = [call for call in self.calls(journal) if "complete" in call]
        self.assertTrue(completes)
        call = completes[0]
        self.assertEqual(call[call.index("--effect") + 1], "applied")

    def test_jt07_complete_failure_keeps_state(self):
        repo, cfg, config, journal = self.env("jt07", journal_mode="complete-fail")
        task_path = support.make_task(self.tmp / "jt07.json")
        result = support.run_cli(["--config", str(cfg), "fire", "--task",
                                  str(task_path), "--json"])
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.attempt()["status"], "collected")
        self.assertTrue([call for call in self.calls(journal)
                         if "complete" in call])

    def test_jt08_duplicate_insert_blocks(self):
        repo, cfg, config, journal = self.env("jt08")
        task_path = support.make_task(self.tmp / "jt08.json")
        first = support.run_cli(["--config", str(cfg), "fire", "--task",
                                 str(task_path), "--json"])
        self.assertEqual(first.code, 0, first.err)
        before = len([c for c in self.calls(journal) if "complete" in c])
        second = support.run_cli(["--config", str(cfg), "fire", "--task",
                                  str(task_path), "--json"])
        self.assertEqual(second.code, 2, second.err)
        self.assertEqual(second.error_code(), "CFB-G011")
        after = len([c for c in self.calls(journal) if "complete" in c])
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
