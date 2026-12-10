import json
import os
import tempfile
import unittest
from pathlib import Path

from guarded_step.contract import (CtxPaths, atomic_write_json, child_env,
                                   make_ids, write_verdict)
from guarded_step.errors import UsageError


class IdsTest(unittest.TestCase):
    def test_keys_are_generation_aware(self):
        ids = make_ids("daily-mail-20261212", "send_mail", None)
        self.assertEqual(ids.external_key, "gs/daily-mail-20261212/send_mail")
        self.assertEqual(ids.idem_key(1), "gs/daily-mail-20261212/send_mail/g1")
        self.assertEqual(ids.idem_key(2), "gs/daily-mail-20261212/send_mail/g2")
        self.assertEqual(ids.journal_key, "gs:daily-mail-20261212/send_mail")
        self.assertEqual(ids.journal_key_arg(), ["--key", "gs:daily-mail-20261212/send_mail"])

    def test_key_input_is_passed_through(self):
        ids = make_ids("r1", "s1", "inputs/a.json")
        self.assertEqual(ids.journal_key_arg(), ["--key-input", "inputs/a.json"])

    def test_bad_run_id(self):
        for value in ("", "-x", "a" * 65, "a b", "a/b"):
            with self.assertRaises(UsageError):
                make_ids(value, "s1", None)

    def test_bad_step_id(self):
        with self.assertRaises(UsageError):
            make_ids("r1", "s/1", None)

    def test_e20_key_length_budget(self):
        with self.assertRaises(UsageError) as ctx:
            make_ids("r" * 60, "s" * 61, None)
        self.assertEqual(ctx.exception.code, "GS-U013")
        # exactly at the budget is fine (3 + 60 + 1 + 60 = 124 > 128? no: 124)
        ids = make_ids("r" * 60, "s" * 60, None)
        self.assertTrue(ids.idem_key(1).startswith("gs/"))

    def test_sse_stream_id_budget(self):
        with self.assertRaises(UsageError) as ctx:
            make_ids("r" * 60, "s" * 10, None, kind="sse")
        self.assertEqual(ctx.exception.code, "GS-U013")
        ids = make_ids("r" * 30, "s" * 10, None, kind="sse")
        self.assertEqual(ids.stream_run_id, "r" * 30 + "." + "s" * 10)

    def test_child_env_has_five_variables(self):
        paths = CtxPaths(Path("/h"), "r1", "s1")
        env = child_env(make_ids("r1", "s1", None), 3, paths)
        self.assertEqual(set(env), {"GS_RUN", "GS_STEP", "GS_EXTERNAL_KEY",
                                    "GS_USAGE_OUT", "GS_RESULT_OUT"})
        self.assertIn("s1.g3.usage.jsonl", env["GS_USAGE_OUT"])
        self.assertIn("s1.g3.result.json", env["GS_RESULT_OUT"])


class ResultOutSchemaTest(unittest.TestCase):
    def test_result_out_schema(self):
        from guarded_step.runner import validate_result
        from guarded_step.runner import Result
        from guarded_step.contract import CtxPaths
        from guarded_step.config import StepCfg

        class Dummy:
            warnings = []

            def warn(self, code):
                self.warnings.append(code)

        dummy = Dummy()
        clean = validate_result({"effect": "applied", "ref": "r1", "extra": 1}, dummy)
        self.assertEqual(clean["effect"], "applied")
        self.assertEqual(clean["ref"], "r1")
        self.assertEqual(clean["extra_keys"], ["extra"])
        self.assertEqual(validate_result(None, dummy), {})
        self.assertIn("GS-W021", dummy.warnings)
        bad = validate_result({"effect": "None", "ref": 300 * "x"}, dummy)
        self.assertIn("GS-W022", dummy.warnings)
        self.assertIn("GS-W023", dummy.warnings)
        self.assertNotIn("effect", bad)


class PathsTest(unittest.TestCase):
    def test_layout(self):
        paths = CtxPaths(Path("/home/x"), "r1", "s1")
        self.assertEqual(paths.ctx(2), Path("/home/x/ctx/r1/s1.g2.json"))
        self.assertEqual(paths.child(2), Path("/home/x/ctx/r1/s1.g2.child.json"))
        self.assertEqual(paths.started(2), Path("/home/x/ctx/r1/s1.g2.started"))
        self.assertEqual(paths.log_out(2), Path("/home/x/logs/r1/s1.g2.out"))
        self.assertEqual(paths.token(2), Path("/home/x/tokens/r1/s1.g2"))

    def test_pre_verdict_names_do_not_collide(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = CtxPaths(Path(tmp), "r1", "s1")
            first = write_verdict(paths, None, {"exit": 20}, "20261211T000000.000Z", os.getpid())
            second = write_verdict(paths, None, {"exit": 20}, "20261211T000000.000Z", os.getpid())
            self.assertNotEqual(first, second)
            self.assertTrue(first.exists() and second.exists())

    def test_atomic_write_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a" / "b.json"
            atomic_write_json(target, {"x": 1})
            self.assertEqual(json.loads(target.read_text()), {"x": 1})


if __name__ == "__main__":
    unittest.main()
