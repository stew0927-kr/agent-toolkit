import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge.errors import CfbError
from cc_fire_bridge.task import load_task, task_fingerprint, with_head


class TaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def write(self, name="task", **overrides):
        return support.make_task(self.tmp / f"{name}.json", **overrides)

    def expect(self, code, path):
        with self.assertRaises(CfbError) as ctx:
            load_task(path)
        self.assertEqual(ctx.exception.code, code, ctx.exception.message)
        return ctx.exception

    def test_tk01_example(self):
        task = load_task(self.write("tk01"))
        self.assertEqual(task.task_id, "TASK-001")
        self.assertEqual(len(task.acceptance), 1)
        self.assertEqual(task.max_cost_micros, 1_000_000)
        self.assertEqual(len(task.sha256), 64)

    def test_tk02_missing(self):
        with self.assertRaises(CfbError) as ctx:
            load_task(self.tmp / "nope.json")
        self.assertEqual(ctx.exception.code, "CFB-E101")

    def test_tk03_duplicate_key(self):
        path = self.tmp / "dup.json"
        path.write_text('{"schema":"cfb-task/1","schema":"cfb-task/1"}',
                        encoding="utf-8")
        self.expect("CFB-E113", path)

    def test_tk04_nan(self):
        path = self.tmp / "nan.json"
        path.write_text('{"max_cost_usd": NaN}', encoding="utf-8")
        self.expect("CFB-E113", path)

    def test_tk05_schema_mismatch(self):
        self.expect("CFB-E114", self.write("tk05", schema="cfb-task/2"))

    def test_tk06_unknown_key(self):
        self.expect("CFB-E114", self.write("tk06", extra="x"))

    def test_tk07_bad_task_id(self):
        self.expect("CFB-E115", self.write("tk07", task_id="a!"))

    def test_tk08_long_title(self):
        self.expect("CFB-E114", self.write("tk08", title="가" * 201))

    def test_tk09_long_prompt(self):
        self.expect("CFB-E111", self.write("tk09", prompt="x" * 32769))

    def test_tk10_too_many_criteria(self):
        criteria = [{"id": f"AC{i}", "text": "x", "check": {"kind": "manual"}}
                    for i in range(21)]
        self.expect("CFB-E116", self.write("tk10", acceptance_criteria=criteria))

    def test_tk11_duplicate_criterion_id(self):
        criteria = [{"id": "AC1", "text": "x", "check": {"kind": "manual"}},
                    {"id": "AC1", "text": "y", "check": {"kind": "manual"}}]
        self.expect("CFB-E116", self.write("tk11", acceptance_criteria=criteria))

    def test_tk12_unknown_kind(self):
        criteria = [{"id": "AC1", "text": "x", "check": {"kind": "shell"}}]
        self.expect("CFB-E116", self.write("tk12", acceptance_criteria=criteria))

    def test_tk13_bad_regex(self):
        criteria = [{"id": "AC1", "text": "x",
                     "check": {"kind": "grep", "path": "a.txt", "pattern": "("}}]
        self.expect("CFB-E116", self.write("tk13", acceptance_criteria=criteria))

    def test_tk14_redos(self):
        criteria = [{"id": "AC1", "text": "x",
                     "check": {"kind": "grep", "path": "a.txt",
                               "pattern": "(a+)+$"}}]
        self.expect("CFB-E116", self.write("tk14", acceptance_criteria=criteria))

    def test_tk15_unknown_tag(self):
        self.expect("CFB-E117", self.write("tk15", forbidden_tags=["deploy"]))

    def test_tk16_bad_repo_head(self):
        self.expect("CFB-E108", self.write("tk16", repo_head="a" * 39))

    def test_tk17_cost_over_cap(self):
        with self.assertRaises(CfbError) as ctx:
            load_task(self.write("tk17", max_cost_usd="9.00"),
                      max_cost_micros=5_000_000)
        self.assertEqual(ctx.exception.code, "CFB-G003")

    def test_tk18_path_escape(self):
        criteria = [{"id": "AC1", "text": "x",
                     "check": {"kind": "file_exists", "path": "../../etc/passwd"}}]
        self.expect("CFB-E116", self.write("tk18", acceptance_criteria=criteria))

    def test_tk19_backslash_path(self):
        criteria = [{"id": "AC1", "text": "x",
                     "check": {"kind": "file_exists", "path": "a\\b.md"}}]
        self.expect("CFB-E116", self.write("tk19", acceptance_criteria=criteria))


if __name__ == "__main__":
    unittest.main()
