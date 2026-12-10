"""test_portability — 개행·인코딩·BOM·경로·시각·런처·핸들 (14)."""
from __future__ import annotations

import json
import os
import unicodedata
import unittest
from pathlib import Path

from tests.support import Env, make_root, run_cli, write, write_bytes

from mem_intake import drift, ledger
from mem_intake.models import to_kst


def state(subject="deploy.state.x", claim="배포가 성공했다"):
    return {"subject": subject, "claim": claim, "kind": "state", "layer": "L0",
            "verified_at": "2026-12-11T00:00:00Z"}


class TestPortability(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)

    def test_T_PORT_01_crlf_input(self):
        line = json.dumps(state(), ensure_ascii=False)
        write_bytes(self.env.root, "a.jsonl", line.encode("utf-8").replace(b"\n", b"\r\n") + b"\r\n")
        code, data, _ = self.env.json_cli(["intake", "--from-json", "a.jsonl"])
        self.assertEqual(code, 0, data)

    def test_T_PORT_02_cp949_input(self):
        line = json.dumps(state(), ensure_ascii=False)
        write_bytes(self.env.root, "c.jsonl", line.encode("cp949"))
        code, _, err = self.env.cli(["intake", "--from-json", "c.jsonl"])
        self.assertEqual(code, 2)
        self.assertIn("MI-V006", err)
        self.assertIn("UTF-8", err)

    def test_T_PORT_03_bom_json(self):
        line = json.dumps(state(), ensure_ascii=False)
        write_bytes(self.env.root, "b.json", b"\xef\xbb\xbf" + line.encode("utf-8"))
        code, data, _ = self.env.json_cli(["intake", "--from-json", "b.json"])
        self.assertEqual(code, 0, data)

    def test_T_PORT_04_backslash_path_posix(self):
        write(self.env.root, "sub/f.md", "배포 전에는 반드시 테스트를 실행한다\n")
        self.env.intake([{"subject": "deploy.fact.check", "claim": "배포 전 테스트를 실행한다",
                          "kind": "fact", "layer": "L1",
                          "verified_at": "2026-12-11T00:00:00Z", "ttl_days": 90,
                          "source": {"path": "sub\\f.md",
                                     "quote": "배포 전에는 반드시 테스트를 실행한다"}}])
        path = self.env.scalar("SELECT source_path FROM mem_accepted LIMIT 1")
        self.assertEqual(path, "sub/f.md")

    def test_T_PORT_05_kst_display(self):
        text = to_kst("2026-12-11T00:00:00Z")
        self.assertIn("09:00", text)
        self.assertIn("KST", text)

    def test_T_PORT_06_cmd_launcher(self):
        launcher = Path(__file__).resolve().parents[1] / "bin" / "mem-intake.cmd"
        data = launcher.read_bytes()
        self.assertIn(b"-X utf8", data)
        self.assertIn(b"%*", data)
        self.assertIn(b"\r\n", data)
        # CRLF 만: 짝이 없는 LF(유닉스 저장)가 없어야 cmd.exe 가 줄을 잃지 않는다.
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))
        # `%*` 는 **블록 밖에서 한 번**: 블록 안에서 확장하면 인자가 다시 파싱된다.
        self.assertEqual(data.count(b"%*"), 1)
        pos = data.index(b"%*")
        before = data[:pos]
        depth = before.count(b"(") - before.count(b")")
        self.assertEqual(depth, 0)
        self.assertIn(b"setlocal", data)

    def test_T_PORT_07_reparse_point(self):
        target = self.env.base / "t.md"
        target.write_text("x", encoding="utf-8")
        link = self.env.root / "l.md"
        os.symlink(target, link)
        self.assertTrue(drift.is_reparse_point(link))

    def test_T_PORT_08_db_delete_after_close(self):
        with ledger.connect(self.env.db, mode="rw") as con:
            con.execute("SELECT 1").fetchone()
        os.unlink(self.env.db)
        self.assertFalse(self.env.db.exists())

    def test_T_PORT_09_other_drive(self):
        with self.assertRaises(Exception) as ctx:
            drift.resolve_input(self.env.root, "D:\\x.md")
        self.assertEqual(getattr(ctx.exception, "code", ""), "MI-S002")

    def test_T_PORT_10_short_name(self):
        write(self.env.root, "PROGRA~1/f.md", "내용\n")
        target = drift.resolve_input(self.env.root, "PROGRA~1/f.md")
        self.assertTrue(target.exists())

    def test_T_PORT_11_case_subject_same_slot(self):
        self.env.intake([state("Deploy.State.X")])
        self.env.intake([state("deploy.state.x")])
        self.assertEqual(self.env.count("mem_accepted"), 1)

    def test_T_PORT_12_nfd_filename(self):
        nfc = "배포노트.md"
        write(self.env.root, nfc, "배포 전에는 반드시 테스트를 실행한다\n")
        nfd = unicodedata.normalize("NFD", nfc)
        src = drift.read_source(self.env.root, nfd, max_bytes=1024 * 1024)
        self.assertIn("배포", src.text)

    def test_T_PORT_13_no_color_pipe(self):
        code, out, _ = self.env.cli(["history", "--no-color"])
        self.assertNotIn("\x1b[", out)

    def test_T_PORT_14_init_file_mode(self):
        if os.name == "nt":
            self.skipTest("POSIX 권한 아님")
        mode = os.stat(self.env.db).st_mode & 0o777
        self.assertEqual(mode, 0o600)


if __name__ == "__main__":
    unittest.main()
