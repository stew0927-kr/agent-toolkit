"""test_render — text 바이트·정렬·색·폭·미리보기·truncated (10)."""
from __future__ import annotations

import unittest

from tests.support import Env, write

from mem_intake import cli


def state(subject="deploy.state.x", claim="배포가 성공했다"):
    return {"subject": subject, "claim": claim, "kind": "state", "layer": "L0",
            "verified_at": "2026-12-11T00:00:00Z"}


class TestRender(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)

    def test_T_REN_01_first_line(self):
        code, out, _ = self.env.cli(["intake", "--subject", "deploy.state.x",
                                     "--claim", "배포가 성공했다", "--kind", "state"])
        self.assertEqual(out.splitlines()[0], "mem-intake 0.1.0  intake")

    def test_T_REN_02_counts_line(self):
        write(self.env.root, "a.jsonl",
              "\n".join([
                  '{"subject":"deploy.state.a","claim":"배포가 성공했다",'
                  '"kind":"state","verified_at":"2026-12-10T12:00:00Z"}',
                  '{"subject":"deploy.state.b","claim":"배포가 실패했다",'
                  '"kind":"state","verified_at":"2026-12-10T12:00:00Z"}',
              ]) + "\n")
        self.env.cli(["intake", "--from-json", "a.jsonl"],
                     now="2026-12-10T12:00:00Z")
        write(self.env.root, "b.jsonl",
              '{"subject":"deploy.state.a","claim":"배포가 멈추었다",'
              '"kind":"state","verified_at":"2026-12-11T00:00:00Z"}\n')
        code, out, _ = self.env.cli(["intake", "--from-json", "b.jsonl"],
                                    now="2026-12-11T00:00:00Z")
        self.assertIn("accepted 1 (new 0 · superseded 1)", out)

    def test_T_REN_03_hash_shortening(self):
        code, out, _ = self.env.cli(["intake", "--subject", "deploy.state.x",
                                     "--claim", "배포가 성공했다", "--kind", "state"])
        self.assertIn("…", out)
        found = [t for t in out.split() if t.endswith("…") and len(t) == 9]
        self.assertTrue(found)

    def test_T_REN_04_commas(self):
        self.assertEqual(cli._commas(1234567), "1,234,567")

    def test_T_REN_05_korean_width(self):
        self.assertEqual(cli._width("가"), 2)
        self.assertEqual(cli._width("ab"), 2)

    def test_T_REN_06_no_color(self):
        code, out, _ = self.env.cli(["intake", "--subject", "deploy.state.x",
                                     "--claim", "배포가 성공했다", "--kind", "state",
                                     "--no-color"])
        self.assertNotIn("\x1b[", out)

    def test_T_REN_07_non_tty_no_color(self):
        code, out, _ = self.env.cli(["intake", "--subject", "deploy.state.x",
                                     "--claim", "배포가 성공했다", "--kind", "state"])
        self.assertNotIn("\x1b[", out)

    def test_T_REN_08_preview_escapes_control(self):
        preview = cli.sanitize_preview("배포\x1b[2J성공")
        self.assertIn("\\x1b", preview)
        self.assertNotIn("\x1b", preview)

    def test_T_REN_09_truncated_marker(self):
        data = {"scanned": 3, "findings": [], "truncated": True, "exit_code": 20}
        text = cli.render_drift(data, g=None, policy=self.env.policy)
        self.assertIn("외", text)

    def test_T_REN_10_markdown_table(self):
        code, data, _ = self.env.json_cli(["intake", "--subject", "deploy.state.x",
                                           "--claim", "배포가 성공했다", "--kind", "state"])
        md = cli.render_markdown("intake", data["data"])
        self.assertIn("| # | decision |", md)
        self.assertNotIn("```", md)


if __name__ == "__main__":
    unittest.main()
