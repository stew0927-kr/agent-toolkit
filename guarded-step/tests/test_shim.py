import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from guarded_step import shim
from guarded_step._fakes.fake_tool import wrapper_source

FAKE = str(Path(__file__).resolve().parents[1] / "guarded_step" / "_fakes" / "fake_tool.py")

CHILD = ("import json,os,sys,uuid\n"
         "open(os.path.join(sys.argv[1], uuid.uuid4().hex),'w').close()\n"
         "open(os.environ['GS_RESULT_OUT'],'w').write(json.dumps({'effect':'applied','ref':'r'}))\n")


class ShimTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.home = self.dir / "home"
        self.home.mkdir()
        self.markers = self.dir / "markers"
        self.markers.mkdir()
        self.wrapper = self.dir / "run-journal.py"
        self.wrapper.write_text(wrapper_source(FAKE, "run-journal"), encoding="utf-8")
        self.child = self.dir / "child.py"
        self.child.write_text(CHILD, encoding="utf-8")
        self.plan_path = self.dir / "plan.json"
        self.log_path = self.dir / "log.jsonl"
        self.state_path = self.dir / "state.json"
        self.log_path.write_text("", encoding="utf-8")
        os.environ["GS_FAKE_PLAN"] = str(self.plan_path)
        os.environ["GS_FAKE_LOG"] = str(self.log_path)
        os.environ["GS_FAKE_STATE"] = str(self.state_path)
        self.ctx_path = self.home / "ctx" / "r1" / "s1.g1.json"
        self.ctx_path.parent.mkdir(parents=True)

    def tearDown(self):
        for key in ("GS_FAKE_PLAN", "GS_FAKE_LOG", "GS_FAKE_STATE"):
            os.environ.pop(key, None)
        self.tmp.cleanup()

    def ctx(self, *, pure=False, argv=None, intent_code=0):
        self.state_path.write_text("{}", encoding="utf-8")
        self.plan_path.write_text(json.dumps({"run-journal": {
            "intent": [{"code": intent_code, "json": {"intent_state": "INTENT"}}]}}),
            encoding="utf-8")
        paths = {
            "ctx": str(self.ctx_path),
            "child": str(self.home / "ctx" / "r1" / "s1.g1.child.json"),
            "started": str(self.home / "ctx" / "r1" / "s1.g1.started"),
            "usage": str(self.home / "ctx" / "r1" / "s1.g1.usage.jsonl"),
            "result": str(self.home / "ctx" / "r1" / "s1.g1.result.json"),
            "log_out": str(self.home / "logs" / "r1" / "s1.g1.out"),
            "log_err": str(self.home / "logs" / "r1" / "s1.g1.err"),
        }
        payload = {
            "schema": "guarded-step.ctx/1", "run": "r1", "step": "s1",
            "generation": 1, "token": "t" * 32, "external_key": "gs/r1/s1",
            "pure": pure, "kind": "cmd",
            "argv": argv or [sys.executable, str(self.child), str(self.markers)],
            "journal": {"prefix": [sys.executable, str(self.wrapper)],
                        "db": str(self.home / "journal.db"),
                        "anchor": str(self.home / "journal.anchor"),
                        "pythonpath": None, "timeout": 10},
            "paths": paths, "log_limit_bytes": 1 << 20,
            "child_env": {"GS_RUN": "r1", "GS_STEP": "s1",
                          "GS_EXTERNAL_KEY": "gs/r1/s1",
                          "GS_USAGE_OUT": paths["usage"],
                          "GS_RESULT_OUT": paths["result"]},
        }
        self.ctx_path.write_text(json.dumps(payload), encoding="utf-8")
        return payload, paths

    def calls(self):
        return [json.loads(line) for line in self.log_path.read_text().splitlines() if line]

    def test_pure_skips_intent(self):
        payload, paths = self.ctx(pure=True)
        code = shim.exec_main(str(self.ctx_path))
        self.assertEqual(code, 0)
        self.assertEqual(self.calls(), [])
        self.assertEqual(len(list(self.markers.iterdir())), 1)
        child = json.loads(Path(paths["child"]).read_text())
        self.assertEqual(child["phase"], "done")
        self.assertEqual(child["result"]["effect"], "applied")
        self.assertTrue(Path(paths["started"]).exists())

    def test_intent_before_child(self):
        payload, paths = self.ctx(pure=False)
        code = shim.exec_main(str(self.ctx_path))
        self.assertEqual(code, 0)
        calls = self.calls()
        self.assertEqual(calls[0]["sub"], "intent")
        self.assertEqual(calls[0]["argv"][:4], ["--db", payload["journal"]["db"],
                                                "--anchor", payload["journal"]["anchor"]])
        self.assertIn("--external-key", calls[0]["argv"])

    def test_intent_failure_blocks_child(self):
        payload, paths = self.ctx(pure=False, intent_code=3)
        code = shim.exec_main(str(self.ctx_path))
        self.assertEqual(code, 86)
        self.assertEqual(len(list(self.markers.iterdir())), 0)
        child = json.loads(Path(paths["child"]).read_text())
        self.assertEqual(child["phase"], "intent_failed")
        self.assertEqual(child["rj_code"], 3)

    def test_exec_not_found_before_intent(self):
        payload, paths = self.ctx(pure=False, argv=["no-such-binary-xyz"])
        code = shim.exec_main(str(self.ctx_path))
        self.assertEqual(code, 87)
        self.assertEqual(self.calls(), [])
        child = json.loads(Path(paths["child"]).read_text())
        self.assertEqual(child["phase"], "exec_not_found")

    def test_e12_retry_twice_intent_idempotent(self):
        for _ in range(2):
            payload, paths = self.ctx(pure=False)
            shim.exec_main(str(self.ctx_path))
        calls = self.calls()
        self.assertEqual([c["sub"] for c in calls].count("intent"), 2)
        self.assertEqual(len(list(self.markers.iterdir())), 2)


if __name__ == "__main__":
    unittest.main()
