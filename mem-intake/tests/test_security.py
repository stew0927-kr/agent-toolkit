"""test_security — 경로 탈출·정션·URI·FTS 주입·상한·미리보기 (20)."""
from __future__ import annotations

import io
import os
import sys
import time
import unittest
from pathlib import Path

from tests.support import Env, default_policy, evaluate_objs, make_root, parse, run_cli, write

from mem_intake import cli, drift, simhash
from mem_intake.models import StoreError, parse_ts


def fact_with(path: str, quote: str = "배포 전에는 반드시 테스트를 실행한다"):
    return {"subject": "deploy.fact.check", "claim": "배포 전 테스트를 실행한다",
            "kind": "fact", "layer": "L1", "verified_at": "2026-12-10T00:00:00Z",
            "ttl_days": 90, "source": {"path": path, "quote": quote}}


class TestSecurity(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)
        self.env.source("s.md", "배포 전에는 반드시 테스트를 실행한다\n")

    def _code(self, path: str) -> str:
        report = evaluate_objs([fact_with(path)])
        return report.verdicts[0].decision_code

    def test_T_SEC_01_absolute_passwd(self):
        self.assertEqual(self._code("/etc/passwd"), "Q303")

    def test_T_SEC_02_dotdot(self):
        self.assertEqual(self._code("../x.md"), "Q303")

    def test_T_SEC_03_backslash_dotdot(self):
        self.assertEqual(self._code("..\\x.md"), "Q303")

    def test_T_SEC_04_drive(self):
        self.assertEqual(self._code("C:\\x.md"), "Q303")

    def test_T_SEC_05_unc(self):
        self.assertEqual(self._code("\\\\srv\\share\\x.md"), "Q303")

    def test_T_SEC_06_symlink_file(self):
        outside = self.env.base / "outside.md"
        outside.write_text("배포 전에는 반드시 테스트를 실행한다\n", encoding="utf-8")
        os.symlink(outside, self.env.root / "link.md")
        with self.assertRaises(StoreError) as ctx:
            drift.resolve_input(self.env.root, "link.md")
        self.assertEqual(ctx.exception.code, "MI-S003")
        self.assertEqual(self._code("link.md"), "Q303")

    def test_T_SEC_07_symlink_dir(self):
        outside_dir = self.env.base / "outdir"
        outside_dir.mkdir()
        (outside_dir / "x.md").write_text("내용\n", encoding="utf-8")
        os.symlink(outside_dir, self.env.root / "dlink")
        with self.assertRaises(StoreError) as ctx:
            drift.resolve_input(self.env.root, "dlink/x.md")
        self.assertEqual(ctx.exception.code, "MI-S003")

    def test_T_SEC_08_db_question_mark(self):
        code, _, err = run_cli(["intake", "--root", str(self.env.root),
                                "--db", "x?mode=rwc", "--subject", "a.b",
                                "--claim", "배포는 화요일이다", "--kind", "state"])
        self.assertEqual(code, 2)
        self.assertIn("MI-S002", err)

    def test_T_SEC_09_db_file_uri(self):
        code, _, err = run_cli(["intake", "--root", str(self.env.root),
                                "--db", "file:y", "--subject", "a.b",
                                "--claim", "배포는 화요일이다", "--kind", "state"])
        self.assertEqual(code, 2)
        self.assertIn("MI-S002", err)

    def test_T_SEC_10_db_memory(self):
        code, _, err = run_cli(["intake", "--root", str(self.env.root),
                                "--db", ":memory:", "--subject", "a.b",
                                "--claim", "배포는 화요일이다", "--kind", "state"])
        self.assertEqual(code, 2)
        self.assertIn("MI-S002", err)

    def test_T_SEC_11_fts_near_injection(self):
        self.env.intake([{"subject": "deploy.state.x", "claim": "배포가 성공했다",
                          "kind": "state", "verified_at": "2026-12-11T00:00:00Z"}])
        code, data, err = self.env.json_cli(["history", "--match", "a NEAR/2 b"])
        self.assertEqual(code, 0)
        self.assertIsNotNone(data)

    def test_T_SEC_12_regex_static(self):
        patterns = ["(?=", "(?!", "(?<", "\\1", "(.*)+"]
        offenders = []
        for path in Path(cli.__file__).parent.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            for pattern in patterns:
                if pattern in text:
                    offenders.append((path.name, pattern))
        self.assertEqual(offenders, [])

    def test_T_SEC_13_query_budget(self):
        text = "가나다 " * (4 * 1024 * 1024 // 10)
        start = time.monotonic()
        simhash.build_match_query(text)
        self.assertLess(time.monotonic() - start, 0.2)

    def test_T_SEC_14_ansi_in_preview(self):
        out = cli.sanitize_preview("배포\x1b[2J성공")
        self.assertIn("\\x1b", out)
        self.assertNotIn("\x1b", out)

    def test_T_SEC_15_bidi_removed(self):
        out = cli.sanitize_preview("배포\u202e성공\u2066")
        self.assertNotIn("\u202e", out)
        self.assertNotIn("\u2066", out)

    def test_T_SEC_16_secret_redacted(self):
        token = "ghp_" + "A" * 30
        self.assertIn("«redacted»", cli.sanitize_preview(token))

    def test_T_SEC_17_raw_json_limit(self):
        obj = fact_with("s.md")
        obj["tags"] = ["t" * 30 for _ in range(3000)]
        with self.assertRaises(Exception) as ctx:
            parse(obj, policy=self.env.policy)
        self.assertEqual(getattr(ctx.exception, "code", ""), "MI-V004")

    def test_T_SEC_18_pipe_broken(self):
        self.env.intake([{"subject": "deploy.state.x", "claim": "배포가 성공했다",
                          "kind": "state", "verified_at": "2026-12-11T00:00:00Z"}])
        before = self.env.count("mem_accepted")

        class Boom:
            def write(self, s):
                raise BrokenPipeError()
            def flush(self):
                pass
            def isatty(self):
                return False

        old = sys.stdout
        sys.stdout = Boom()
        try:
            code = cli.main(["intake", "--root", str(self.env.root),
                             "--db", str(self.env.db), "--subject", "deploy.state.y",
                             "--claim", "배포가 실패했다", "--kind", "state",
                             "--verified-at", "2026-12-11T00:00:00Z"])
        finally:
            sys.stdout = old
        self.assertEqual(code, 1)
        self.assertEqual(self.env.count("mem_accepted"), before + 1)

    def test_T_SEC_19_out_escape(self):
        code, _, err = self.env.cli(["history", "--out", "../../x.md"])
        self.assertEqual(code, 2)
        self.assertIn("MI-S002", err)

    def test_T_SEC_20_no_absolute_paths(self):
        self.env.intake([fact_with("s.md")])
        code, data, _ = self.env.json_cli(["history"])
        self.assertEqual(data["data"]["rows"][0]["source_path"], "s.md")

    # ---- V59~ 감독 감사 회귀 ----
    def test_T_SEC_21_fifo_source_rejected(self):
        pipe = self.env.root / "pipe.md"
        try:
            os.mkfifo(str(pipe))
        except (AttributeError, OSError):
            self.skipTest("mkfifo 불가")
        with self.assertRaises(StoreError) as ctx:
            drift.read_source(self.env.root, "pipe.md", max_bytes=1024)
        self.assertEqual(ctx.exception.code, "MI-S002")
        self.assertEqual(ctx.exception.detail.get("kind"), "not_a_file")
        code, data, _ = self.env.json_cli([
            "intake", "--subject", "deploy.fact.pipe", "--claim", "파이프에서 왔다",
            "--kind", "fact", "--verified-at", "2026-12-10T00:00:00Z",
            "--source", "pipe.md", "--quote", "이것은 충분히 긴 인용 문장입니다"], now="2026-12-11T00:00:00Z")
        self.assertEqual(code, 20)
        self.assertIn("Q303", [v["code"] for v in data["data"]["verdicts"]])

    def test_T_SEC_22_quote_scan_capped(self):
        # 줄이 수백만 개인 원문: 존재만 보고 줄 번호는 생략한다(선형 시간·상수 메모리).
        text = "a\n" * 300000
        start = time.monotonic()
        present, line = drift.locate_quote(text, "없는 문장", max_lines=200000)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 2.0)
        self.assertFalse(present)
        self.assertIsNone(line)
        present, line = drift.locate_quote("a\nb\n", "a b", max_lines=1)
        self.assertTrue(present)
        self.assertIsNone(line)

    def test_T_SEC_23_error_message_is_short(self):
        with self.assertRaises(Exception) as ctx:
            parse_ts("z" * 100000)
        self.assertLess(len(ctx.exception.message), 120)

    def test_T_SEC_24_deep_json_is_input_error(self):
        deep = "[" * 100000 + "]" * 100000
        write(self.env.root, "deep.json", deep)
        code, _, err = self.env.cli(["intake", "--from-json", "deep.json"])
        self.assertEqual(code, 2)
        self.assertIn("MI-V006", err)
        code, _, err = self.env.cli(["intake", "--from-json", "-"],
                                    stdin_text=deep)
        self.assertEqual(code, 2)
        self.assertIn("MI-V006", err)


if __name__ == "__main__":
    unittest.main()
