"""Windows/Linux 호환성 (§13) 테스트."""
from __future__ import annotations

import io
import json
import os
import sys
import unittest
import unicodedata
from unittest import mock

from prefix_guard import cli
from prefix_guard.snapshot import resolve_tz
from support import SYS_STATIC, TS1, TS2, record, run_cli, temp_dir, write_jsonl

SORTED = record()["tools"]


def base(**over):
    return record(**over)


class TestPortability(unittest.TestCase):
    def test_crlf_input(self) -> None:
        work = temp_dir()
        path = os.path.join(work, "crlf.jsonl")
        with open(path, "wb") as fh:
            fh.write((json.dumps(base())[:-1] + "}\r\n").encode("utf-8"))
        code, out, _err = run_cli(["analyze", path, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["input"]["records"], 1)

    def test_bom_input(self) -> None:
        work = temp_dir()
        path = os.path.join(work, "bom.jsonl")
        with open(path, "wb") as fh:
            fh.write(b"\xef\xbb\xbf" + json.dumps(base()).encode("utf-8") + b"\n")
        code, out, _err = run_cli(["analyze", path, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["input"]["records"], 1)

    def test_lf_output_bytes(self) -> None:
        work = temp_dir()
        path = write_jsonl(os.path.join(work, "snap.jsonl"), [base()])
        target = os.path.join(work, "out.txt")
        code, _out, _err = run_cli(["analyze", path, "--out", target])
        self.assertEqual(code, 0)
        with open(target, "rb") as fh:
            data = fh.read()
        self.assertNotIn(b"\r", data)
        self.assertIn(b"\n", data)

    def test_utf8_pipe(self) -> None:
        work = temp_dir()
        path = write_jsonl(os.path.join(work, "snap.jsonl"),
                           [base(system=SYS_STATIC + "한글 시스템 😀\n")])
        code, out, _err = run_cli(["analyze", path])
        self.assertEqual(code, 0)
        self.assertIn("prefix-guard", out)
        code2, out2, _err2 = run_cli(["lint", path])
        self.assertIn("도구 순서", out2)

    def test_korean_display_width(self) -> None:
        self.assertEqual(unicodedata.east_asian_width("한"), "W")
        self.assertEqual(unicodedata.east_asian_width("a"), "Na")
        work = temp_dir()
        path = write_jsonl(os.path.join(work, "snap.jsonl"),
                           [base(system=SYS_STATIC + "추가 지시\n")])
        code, out, _err = run_cli(["analyze", path, "--format", "md"])
        self.assertEqual(code, 0)
        self.assertIn("|", out)

    def test_zoneinfo_fallback(self) -> None:
        import zoneinfo
        original = zoneinfo.ZoneInfo
        with mock.patch.object(zoneinfo, "ZoneInfo",
                               side_effect=zoneinfo.ZoneInfoNotFoundError("x")):
            tz, warn = resolve_tz("Asia/Seoul")
        self.assertEqual(warn, "PG-W002")
        self.assertEqual(tz.utcoffset(None).total_seconds(), 9 * 3600)
        self.assertIs(zoneinfo.ZoneInfo, original)

    def test_replace_retry(self) -> None:
        work = temp_dir()
        target = os.path.join(work, "retry.txt")
        calls = {"n": 0}
        real = os.replace

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] < 3:
                raise OSError(32, "sharing violation")
            return real(src, dst)

        with mock.patch("prefix_guard.cli.os.replace", side_effect=flaky):
            cli._atomic_write(target, "hello\n")
        self.assertEqual(calls["n"], 3)
        with open(target, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "hello\n")

    def test_path_join(self) -> None:
        work = temp_dir()
        nested = os.path.join(work, "sub")
        os.makedirs(nested)
        path = write_jsonl(os.path.join(nested, "snap.jsonl"), [base()])
        code, out, _err = run_cli(["analyze", path, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["input"]["name"], "snap.jsonl")

    def test_realpath_compare(self) -> None:
        work = temp_dir()
        path = write_jsonl(os.path.join(work, "same.jsonl"), [base()])
        code, _out, err = run_cli(["analyze", path, "--out", path])
        self.assertEqual(code, 1)
        self.assertIn("PG-U003", err)

    def test_symlink_out_refused(self) -> None:
        work = temp_dir()
        path = write_jsonl(os.path.join(work, "snap.jsonl"), [base()])
        target = os.path.join(work, "real.txt")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("x")
        link = os.path.join(work, "link.txt")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("심링크를 만들 수 없습니다: %s" % exc)
        code, _out, err = run_cli(["analyze", path, "--out", link])
        self.assertEqual(code, 1)
        self.assertIn("PG-U003", err)
        code2, _out2, _err2 = run_cli(["analyze", path, "--out", link,
                                       "--allow-symlink-out"])
        self.assertEqual(code2, 0)

    def test_tmpdir_used(self) -> None:
        work = temp_dir()
        target = os.path.join(work, "out.txt")
        seen = {}
        real = __import__("tempfile").mkstemp

        def spy(*args, **kwargs):
            seen["dir"] = kwargs.get("dir")
            return real(*args, **kwargs)

        with mock.patch("prefix_guard.cli.tempfile.mkstemp", side_effect=spy):
            cli._atomic_write(target, "x\n")
        self.assertEqual(os.path.realpath(seen["dir"]), os.path.realpath(work))

    def test_sigint_exit130(self) -> None:
        with mock.patch("prefix_guard.cli.cmd_analyze",
                        side_effect=KeyboardInterrupt):
            code = cli.main(["analyze", "-"])
        self.assertEqual(code, 130)

    def test_broken_pipe(self) -> None:
        class Boom(io.StringIO):
            def write(self, _text):
                raise BrokenPipeError()

        work = temp_dir()
        path = write_jsonl(os.path.join(work, "snap.jsonl"), [base()])
        with mock.patch("sys.stdout", Boom()):
            code = cli.main(["analyze", path])
        self.assertEqual(code, 0)

    def test_long_line_limit(self) -> None:
        work = temp_dir()
        path = os.path.join(work, "long.jsonl")
        with open(path, "wb") as fh:
            fh.write(b"x" * 4096 + b"\n")
        code, _out, err = run_cli(["analyze", path, "--max-line-bytes", "1024"])
        self.assertEqual(code, 4)
        self.assertIn("PG-I007", err)

    def test_mixed_newlines(self) -> None:
        work = temp_dir()
        path = os.path.join(work, "mixed.jsonl")
        first = json.dumps(base(ts=TS1)).encode("utf-8")
        second = json.dumps(base(ts=TS2)).encode("utf-8")
        with open(path, "wb") as fh:
            fh.write(first + b"\n" + second + b"\r\n")
        code, out, _err = run_cli(["analyze", path, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["input"]["records"], 2)

    def test_case_sensitive_fs(self) -> None:
        # 이 테스트는 대소문자 구분 파일시스템의 전제(다른 파일 → 다른 realpath)를
        # 확인한다. Windows NTFS·macOS 기본 APFS처럼 대소문자를 구분하지 않는
        # 파일시스템에서는 전제 자체가 성립하지 않으므로 건너뛴다.
        work = temp_dir()
        upper = os.path.join(work, "SNAP.jsonl")
        lower = os.path.join(work, "snap.jsonl")
        open(upper, "w", encoding="utf-8").close()
        try:
            os.stat(lower)
        except FileNotFoundError:
            pass
        else:
            self.skipTest("대소문자를 구분하지 않는 파일시스템입니다")
        open(lower, "w", encoding="utf-8").close()
        self.assertNotEqual(os.path.realpath(upper), os.path.realpath(lower))


if __name__ == "__main__":
    unittest.main()
