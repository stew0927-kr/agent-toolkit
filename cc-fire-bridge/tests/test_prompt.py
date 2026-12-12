import os
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge.errors import CfbError
from cc_fire_bridge.prompt import assemble
from cc_fire_bridge.task import load_task


class PromptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.repo, cls.cfg_path, cls.config = support.make_env(cls.tmp, "prompt")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def task(self, name="p", **overrides):
        return load_task(support.make_task(self.tmp / f"{name}.json", **overrides))

    def test_pr01_deterministic(self):
        task = self.task("pr01")
        first = assemble(task, head="a" * 40, config=self.config, mode="local")
        second = assemble(task, head="a" * 40, config=self.config, mode="local")
        self.assertEqual(first.text, second.text)
        self.assertEqual(first.sha256, second.sha256)

    def test_pr02_two_tags(self):
        task = self.task("pr02", forbidden_tags=["pay", "delete"])
        prompt = assemble(task, head="a" * 40, config=self.config, mode="local")
        self.assertIn("pay(결제)", prompt.text)
        self.assertIn("delete(삭제)", prompt.text)

    def test_pr03_no_tags_default(self):
        task = self.task("pr03")
        prompt = assemble(task, head="a" * 40, config=self.config, mode="local")
        self.assertIn("커밋·푸시·발송·결제·삭제·서명은 하지 않는다", prompt.text)

    def test_pr04_title_normalized(self):
        task = self.task("pr04", title="  제목  \r\n그대로  ")
        self.assertNotIn("\r", task.title)
        self.assertFalse(task.title.endswith("\n"))

    def test_pr05_sha256_matches(self):
        task = self.task("pr05")
        prompt = assemble(task, head="b" * 40, config=self.config, mode="local")
        from cc_fire_bridge.text import sha256_hex
        self.assertEqual(prompt.sha256, sha256_hex(prompt.text.encode("utf-8")))
        self.assertEqual(prompt.bytes, len(prompt.text.encode("utf-8")))

    def test_pr06_too_large(self):
        task = self.task("pr06", prompt="x" * 32760)
        with self.assertRaises(CfbError) as ctx:
            assemble(task, head="a" * 40, config=self.config, mode="local")
        self.assertEqual(ctx.exception.code, "CFB-E111")

    def test_pr07_mode_line(self):
        task = self.task("pr07")
        prompt = assemble(task, head="a" * 40, config=self.config, mode="cloud")
        self.assertIn("모드: cloud", prompt.text)

    def test_pr08_forbidden_vocab_warning(self):
        task = self.task("pr08", prompt="상품을 결제해 주세요")
        prompt = assemble(task, head="a" * 40, config=self.config, mode="local")
        self.assertIn("CFB-W002", prompt.warnings)

    def test_pr09_notes_not_in_prompt(self):
        task = self.task("pr09", notes="비밀 메모 SECRETNOTE")
        prompt = assemble(task, head="a" * 40, config=self.config, mode="local")
        self.assertNotIn("SECRETNOTE", prompt.text)

    def test_pr10_nfd_title(self):
        nfd = unicodedata.normalize("NFD", "제목")
        task = self.task("pr10", title=nfd)
        self.assertEqual(task.title, unicodedata.normalize("NFC", "제목"))


if __name__ == "__main__":
    unittest.main()
