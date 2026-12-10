"""개행·인코딩·경로·시각·원자적 쓰기 (T-PORT-01..16)."""
from __future__ import annotations

import json
import os
import unittest
from unittest import mock

import support
from fetch_sentry import cli
from fetch_sentry import extractor as E
from fetch_sentry import ledger as L
from fetch_sentry.models import InputError, display_ts


def verdict_of(html_bytes: bytes, *, allow_cp949: bool = False):
    contract = support.load_contract()
    text, encoding, warnings = E.decode_body(html_bytes, None, allow_cp949=allow_cp949)
    dom = E.parse_html(text, limits=support.limits())
    raw = support.M.RawDoc(body=html_bytes, sha256=support.M.sha256_hex(html_bytes),
                           mode="html", source="inline", status=200,
                           content_type="text/html")
    return support.judge_raw(
        raw,
        contract=contract), encoding, warnings


class PortabilityTests(unittest.TestCase):
    def test_port01_crlf_same_verdict(self):
        lf = support.list_html(3).encode("utf-8")
        crlf = support.list_html(3).replace("\n", "\r\n").encode("utf-8")
        self.assertEqual(int(verdict_of(lf)[0].exit), int(verdict_of(crlf)[0].exit))

    def test_port02_bom_same_verdict(self):
        body = support.list_html(3).encode("utf-8")
        self.assertEqual(int(verdict_of(body)[0].exit),
                         int(verdict_of(b"\xef\xbb\xbf" + body)[0].exit))

    def test_port03_cp949_refused(self):
        body = ("<p>가격 189,000원</p>").encode("cp949")
        with self.assertRaises(InputError) as ctx:
            E.decode_body(body, None)
        self.assertEqual(ctx.exception.code, "FS-S003")

    def test_port04_cp949_allowed(self):
        body = ("<p>가격 189,000원</p>").encode("cp949")
        text, encoding, warnings = E.decode_body(body, None, allow_cp949=True)
        self.assertEqual(encoding, "cp949")
        self.assertIn("cp949", warnings)
        self.assertIn("가격", text)

    def test_port05_korean_filename(self):
        with support.temp_dir() as tmp:
            path = tmp / "가격목록.html"
            support.write_text(path, support.list_html(3))
            resolved = E.resolve_input(path, tmp)
            self.assertEqual(resolved.name, "가격목록.html")

    def test_port06_space_in_path(self):
        with support.temp_dir() as tmp:
            path = tmp / "my docs" / "list one.html"
            support.write_text(path, support.list_html(3))
            self.assertTrue(E.resolve_input(path, tmp).exists())

    def test_port07_json_keeps_korean(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "p.html",
                               support.build_html([support.item_html("상품", "무료")]))
            _code, out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db", "--json"], cwd=tmp)
            self.assertIn("무료", out)
            self.assertNotIn("\\ubb34", out)

    def test_port08_out_uses_lf(self):
        with support.temp_dir() as tmp:
            target = tmp / "out.txt"
            cli.write_atomic(target, "a\r\nb\rc\n")
            raw = target.read_bytes()
            self.assertNotIn(b"\r", raw)
            self.assertEqual(raw, b"a\nb\nc\n")

    @unittest.skipUnless(os.name == "nt", "Windows reserved names")
    def test_port09_windows_reserved_name(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "CON", "x")
            with self.assertRaises(InputError) as ctx:
                E.resolve_input(tmp / "CON", tmp)
            self.assertEqual(ctx.exception.code, "FS-S005")

    def test_port10_atomic_replace(self):
        with support.temp_dir() as tmp:
            target = tmp / "report.json"
            cli.write_atomic(target, "first")
            cli.write_atomic(target, "second")
            self.assertEqual(target.read_text(encoding="utf-8"), "second")
            self.assertEqual([p.name for p in tmp.iterdir()], ["report.json"])

    def test_port11_long_path_ok(self):
        with support.temp_dir() as tmp:
            name = ("a" * 60 + "-") * 3 + "f.html"
            path_tmp = tmp / name
            support.write_text(path_tmp, support.list_html(2))
            self.assertTrue(E.resolve_input(path_tmp, tmp).exists())
            self.assertGreater(len(str(path_tmp)), 180)

    @unittest.skipUnless(os.name == "nt", "case-insensitive filesystems")
    def test_port12_case_insensitive_root(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "x.html", "<p>x</p>")
            same = str(tmp).upper()
            self.assertTrue(E.resolve_input(tmp / "x.html", support.Path(same)))

    def test_port13_different_drive(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "x.html", "<p>x</p>")
            with mock.patch("os.path.commonpath", side_effect=ValueError("drives")):
                with self.assertRaises(InputError) as ctx:
                    E.resolve_input(tmp / "x.html", tmp)
            self.assertEqual(ctx.exception.code, "FS-S005")

    def test_port14_utc_storage_kst_display(self):
        with support.temp_dir() as tmp:
            prepare = tmp
            support.write_text(prepare / "c.json", json.dumps(support.contract_dict()))
            support.write_text(prepare / "p.html", support.list_html(3))
            support.run_cli(["check", "--target", "t", "--html", "p.html", "--contract",
                             "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
            with L.closing(L.connect(tmp / "l.db", readonly=True)) as conn:
                stamp = conn.execute("SELECT started_at FROM fetch_runs").fetchone()[0]
            self.assertTrue(stamp.endswith("Z"))
            self.assertIn("+09:00", display_ts(stamp))

    @unittest.skipUnless(os.name == "nt", "Windows path components")
    def test_port15_trailing_dot_space(self):
        with support.temp_dir() as tmp:
            with self.assertRaises(InputError):
                E.resolve_input(tmp / "name.", tmp)

    @unittest.skipUnless(os.name == "nt", "UNC prefixes")
    def test_port16_unc_prefix(self):
        with support.temp_dir() as tmp:
            with self.assertRaises(InputError) as ctx:
                E.resolve_input("\\\\?\\C:\\windows\\win.ini", tmp)
            self.assertEqual(ctx.exception.code, "FS-S005")

    def test_port17_cmd_launcher_percent_star_once_outside_block(self):
        """`%*`가 `if (...)` 블록 안에 두 번 있으면 인자에 `)`가 있을 때 블록이 깨진다."""
        raw = (support.ROOT / "bin" / "fetch-sentry.cmd").read_bytes()
        self.assertIn(b"\r\n", raw)
        text = raw.decode("utf-8")
        self.assertEqual(text.count("%*"), 1)
        line = next(item for item in text.splitlines() if "%*" in item)
        self.assertNotIn("(", line)
        self.assertFalse(line.startswith(" "), line)

    def test_port18_reserved_name_guard_is_wired(self):
        """`_bad_component`(CON·PRN·끝점/끝공백)가 `sealed_path`에서 실제로 호출된다(§12.3-5)."""
        source = (support.ROOT / "fetch_sentry" / "extractor.py").read_text(
            encoding="utf-8")
        body = source.split("def sealed_path", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("_bad_component", body)


if __name__ == "__main__":
    unittest.main()
