"""교차검증(A·B) 결함 수정의 회귀 테스트 — 지문·TTL·거짓 0·경로·폭탄·주입.

각 테스트는 `downloads/audit_prefix_guard_impl_{A,B}.md`의 발견 ID를 주석에 남긴다.
"""
from __future__ import annotations

import json
import os
import unittest

from prefix_guard import cli
from prefix_guard.canon import render
from prefix_guard.compare import compare_pair
from prefix_guard.lint import mask
from prefix_guard.models import Cause, Policy
from prefix_guard.pricing import nano_to_usd_text
from prefix_guard.snapshot import LineReader, parse_line
from support import (SYS_STATIC, TempDir, record, run_cli, temp_dir, usage_record,
                     write_jsonl)

BIG = SYS_STATIC


def _jsonl(work: str, name: str, rows) -> str:
    return write_jsonl(os.path.join(work, name), rows)


def _text(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _lines(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _pair(prev_data, cur_data, policy=None):
    from prefix_guard.canon import fingerprints
    from prefix_guard.models import Snapshot, SourceRef
    from prefix_guard.pricing import PriceTable
    policy = policy or Policy()
    prev = parse_line(json.dumps(prev_data).encode(), policy=policy,
                      source=SourceRef("t", 1, 0, ""))
    cur = parse_line(json.dumps(cur_data).encode(), policy=policy,
                     source=SourceRef("t", 2, 0, ""))
    prev = Snapshot(**{**prev.__dict__, "seq": 1})
    cur = Snapshot(**{**cur.__dict__, "seq": 2})
    pr, cr = render(prev), render(cur)
    price = PriceTable.from_seed().resolve(cur.model)
    return compare_pair(prev, cur, policy, pr, cr,
                        fingerprints(prev, pr, policy), fingerprints(cur, cr, policy),
                        price=price, ttl_sec=300)


class TestFingerprintAndTtl(unittest.TestCase):
    def test_cache_shaping_extras_promoted_to_settings(self) -> None:
        # A-01: 최상위 tool_choice/prompt_cache_key가 settings로 승격된다
        data = record(prompt_cache_key="k1", tool_choice="auto")
        snap = parse_line(json.dumps(data).encode(),
                          source=cli.SourceRef("t", 1, 0, ""), policy=Policy())
        self.assertEqual(snap.settings.get("prompt_cache_key"), "k1")
        self.assertEqual(snap.settings.get("tool_choice"), "auto")
        self.assertNotIn("prompt_cache_key", snap.extras)

    def test_unknown_extras_warn(self) -> None:
        # A-01 ②: 무시되는 최상위 키를 경고로 노출
        snap = parse_line(json.dumps(record(trace_blob={"a": 1})).encode(),
                          source=cli.SourceRef("t", 1, 0, ""), policy=Policy())
        self.assertIn("trace_blob", snap.extras)
        self.assertIn("PG-W012", snap.warnings)

    def test_diff_gate_sees_cache_key(self) -> None:
        # B-M1 / A-01: 모델·설정·tool_choice만 바뀌어도 exit 3
        with TempDir() as work:
            base = record(ts="2026-12-08T02:00:00Z")
            a = _jsonl(work, "a.jsonl", [base])
            for name, changed in (
                    ("model", dict(base, model="claude-opus-4-6")),
                    ("settings", dict(base, settings={"effort": "low"})),
                    ("tool_choice", dict(base, tool_choice="none"))):
                b = _jsonl(work, name + ".jsonl", [changed])
                code, out, _err = run_cli(["diff", a, b])
                self.assertEqual(code, 3, name)
                self.assertIn("DIFFERENT", out)

    def test_below_min_blocks_ttl_override(self) -> None:
        # A-02 / X6: 최소 토큰 미만 + TTL 초과 간격 → 손실 0, 미형성 > 0
        tiny = {"input_tokens": 5, "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 20, "output_tokens": 1}
        verdict = _pair(record(ts="2026-12-08T02:00:00Z", system="T",
                               messages=[{"role": "user", "content": "q"}], usage=tiny),
                        record(ts="2026-12-08T02:06:40Z", system="T",
                               messages=[{"role": "user", "content": "q"}], usage=tiny))
        self.assertIs(verdict.cause, Cause.BELOW_MIN_TOKENS)
        self.assertEqual(verdict.lost_tokens, 0)
        self.assertEqual(verdict.lost_nano, 0)
        self.assertGreater(verdict.never_formed_tokens, 0)


class TestNeverFormedWiring(unittest.TestCase):
    def _audit(self, work: str) -> str:
        path = _jsonl(work, "nf.jsonl", [
            record(ts="2026-12-08T02:00:00Z", system="STATIC PROMPT A",
                   messages=[{"role": "user", "content": "q"}],
                   usage=usage_record(0, base_tokens=10, write=1500)),
            record(ts="2026-12-08T02:01:00Z", system="EDITED PROMPT B",
                   messages=[{"role": "user", "content": "q"}],
                   usage=usage_record(0, base_tokens=10, write=1500))])
        audit = os.path.join(work, "nf.audit")
        code, _out, _err = run_cli(["analyze", path, "--audit", audit, "--json",
                                    "--fail-on", "never"])
        self.assertEqual(code, 0)
        return audit

    def test_analyze_never_formed_usd(self) -> None:
        # A-03 / B-M2: 금액이 0으로 붕괴하지 않는다
        with TempDir() as work:
            audit = self._audit(work)
            code, out, _err = run_cli(["analyze", os.path.join(work, "nf.jsonl"),
                                       "--json", "--fail-on", "never"])
            self.assertEqual(code, 0)
            totals = json.loads(out)["totals"]
            self.assertGreater(totals["never_formed_tokens"], 0)
            self.assertNotEqual(totals["never_formed_usd"], "0.000000")
            with open(audit, encoding="utf-8") as fh:
                requests = [json.loads(line) for line in fh
                            if json.loads(line).get("type") == "request"]
            self.assertIn("never_formed", requests[-1])
            self.assertIn("never_formed_nano", requests[-1])

    def test_report_never_formed(self) -> None:
        # A-03 / B-M3: 감사 로그 → report 집계도 같은 값
        with TempDir() as work:
            audit = self._audit(work)
            code, out, _err = run_cli(["report", audit, "--json"])
            self.assertEqual(code, 0)
            totals = json.loads(out)["totals"]
            self.assertGreater(totals["never_formed_tokens"], 0)
            self.assertNotEqual(totals["never_formed_usd"], "0.000000")


class TestUsageAndPricing(unittest.TestCase):
    def test_openai_cached_tokens_string_is_invalid(self) -> None:
        # B-M4: 비정수 cached_tokens를 조용히 0으로 두지 않는다
        from prefix_guard.snapshot import normalize_usage
        usage = normalize_usage({"prompt_tokens": 1000,
                                 "prompt_tokens_details": {"cached_tokens": "800"},
                                 "completion_tokens": 5})
        self.assertIsNotNone(usage)
        self.assertFalse(usage.valid)
        self.assertEqual(usage.cached_read, 0)

    def test_huge_usage_does_not_crash(self) -> None:
        # A-05: 41자리 usage 정수에서도 죽지 않고 run_end가 실제 종료와 맞는다
        with TempDir() as work:
            huge = {"input_tokens": 10, "cache_read_input_tokens": 10 ** 40,
                    "cache_creation_input_tokens": 0, "output_tokens": 1}
            path = _jsonl(work, "huge.jsonl", [
                record(ts="2026-12-08T02:00:00Z", usage=usage_record(0, base_tokens=10)),
                record(ts="2026-12-08T02:01:00Z", usage=huge)])
            audit = os.path.join(work, "huge.audit")
            code, _out, err = run_cli(["analyze", path, "--audit", audit])
            self.assertIn(code, (0, 3), err)
            with open(audit, encoding="utf-8") as fh:
                end = [json.loads(line) for line in fh
                       if json.loads(line).get("type") == "run_end"][-1]
            self.assertEqual(end["status"], "ok")
            self.assertEqual(end["exit_code"], code)

    def test_nano_text_huge(self) -> None:
        self.assertEqual(nano_to_usd_text(10 ** 40), "10000000000000000000000000000000.000000")

    def test_run_end_matches_render_failure(self) -> None:
        # A-05 ③ / N10: 렌더(--out) 실패도 run_end에 남는다
        with TempDir() as work:
            path = _jsonl(work, "one.jsonl", [record()])
            audit = os.path.join(work, "o.audit")
            code, _out, err = run_cli(["analyze", path, "--audit", audit,
                                       "--out", "/no/such/dir/x.txt"])
            self.assertEqual(code, 5, err)
            with open(audit, encoding="utf-8") as fh:
                end = [json.loads(line) for line in fh
                       if json.loads(line).get("type") == "run_end"][-1]
            self.assertEqual(end["status"], "aborted")
            self.assertEqual(end["exit_code"], 5)


class TestJsonBomb(unittest.TestCase):
    def test_huge_integer_is_skippable(self) -> None:
        # A-06: 5,000자리 정수 → PG-I001, --on-invalid skip으로 건너뛴다
        with TempDir() as work:
            path = os.path.join(work, "bomb.jsonl")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(record(ts="2026-12-08T02:00:00Z")) + "\n")
                fh.write('{"ts":%s,"session_id":"s","model":"m","messages":[]}\n'
                         % ("9" * 5000))
            code, out, _err = run_cli(["analyze", path, "--on-invalid", "skip",
                                       "--max-skip", "100"])
            self.assertEqual(code, 0)
            self.assertIn("1 skipped", out)

    def test_huge_exponent_ts(self) -> None:
        # A-06: 10**400 ts → PG-I003 (exit 4), 내부 오류(2) 아님
        with TempDir() as work:
            path = os.path.join(work, "e400.jsonl")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('{"ts":1%s,"session_id":"s","model":"m","messages":[]}\n'
                         % ("0" * 400))
            code, _out, err = run_cli(["analyze", path])
            self.assertEqual(code, 4)
            self.assertIn("PG-I003", err)


class TestPathSafety(unittest.TestCase):
    def test_audit_same_as_input(self) -> None:
        # A-08 / B-M7: 입력 오염 금지
        with TempDir() as work:
            path = _jsonl(work, "self.jsonl", [record()])
            before = _text(path)
            code, _out, err = run_cli(["analyze", path, "--audit", path])
            self.assertEqual(code, 1)
            self.assertIn("PG-U003", err)
            self.assertEqual(_text(path), before)

    def test_audit_same_as_out(self) -> None:
        # A-08: 감사 로그 파괴 금지
        with TempDir() as work:
            path = _jsonl(work, "in.jsonl", [record()])
            both = os.path.join(work, "same.txt")
            code, _out, err = run_cli(["analyze", path, "--out", both, "--audit", both])
            self.assertEqual(code, 1)
            self.assertIn("PG-U003", err)
            self.assertFalse(os.path.exists(both))

    def test_audit_symlink_rejected(self) -> None:
        # A-11: --audit 심링크 추종 금지
        with TempDir() as work:
            victim = os.path.join(work, "victim.txt")
            with open(victim, "w", encoding="utf-8") as fh:
                fh.write("ORIGINAL\n")
            link = os.path.join(work, "link.jsonl")
            try:
                os.symlink(victim, link)
            except (OSError, NotImplementedError):
                self.skipTest("심링크 미지원")
            path = _jsonl(work, "in.jsonl", [record()])
            code, _out, err = run_cli(["analyze", path, "--audit", link, "--no-report"])
            self.assertEqual(code, 1)
            self.assertIn("PG-U003", err)
            self.assertEqual(_text(victim), "ORIGINAL\n")

    def test_report_out_same_as_audit(self) -> None:
        # B-M8: 보고서가 감사 로그를 덮어쓰지 않는다
        with TempDir() as work:
            path = _jsonl(work, "in.jsonl", [record()])
            audit = os.path.join(work, "a.audit")
            run_cli(["analyze", path, "--audit", audit])
            before = _text(audit)
            code, _out, err = run_cli(["report", audit, "--out", audit])
            self.assertEqual(code, 1)
            self.assertIn("PG-U003", err)
            self.assertEqual(_text(audit), before)

    def test_same_file_resolves_relative(self) -> None:
        with TempDir() as work:
            path = os.path.join(work, "x.jsonl")
            open(path, "w", encoding="utf-8").close()
            self.assertTrue(cli._same_file(path, os.path.join(work, ".", "x.jsonl")))
            self.assertFalse(cli._same_file(path, os.path.join(work, "y.jsonl")))
            self.assertFalse(cli._same_file("-", os.path.join(work, "x.jsonl")))


class TestReportValidation(unittest.TestCase):
    def _audit(self, work: str, rows) -> str:
        path = os.path.join(work, "bad.audit")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
        return path

    def _base(self) -> dict:
        return {"type": "request", "v": 1, "run_id": "R", "session": "s",
                "ts": "2026-12-08T02:00:00Z", "model": "m", "cause": "ok",
                "lost": 0, "lost_nano": 0, "saved_nano": 0,
                "usage": {"valid": True, "input_total": 1000, "cached_read": 900}}

    def _run(self, rows):
        work = temp_dir()
        path = self._audit(work, rows)
        head = {"type": "run", "v": 1, "run_id": "R",
                "started_at": "2026-12-08T00:00:00Z"}
        end = {"type": "run_end", "v": 1, "run_id": "R",
               "finished_at": "2026-12-08T03:00:00Z", "status": "ok", "exit_code": 0}
        return run_cli(["report", path, "--json", "--skip-corrupt"])

    def test_non_numeric_lost(self) -> None:
        # A-09: "abc" → 크래시 없이 제외 + 경고
        code, out, _err = self._run([{"type": "run", "v": 1, "run_id": "R",
                                      "started_at": "2026-12-08T00:00:00Z"},
                                     dict(self._base(), lost="abc"),
                                     {"type": "run_end", "v": 1, "run_id": "R",
                                      "finished_at": "2026-12-08T03:00:00Z",
                                      "status": "ok", "exit_code": 0}])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["totals"]["requests"], 0)
        self.assertTrue(any("PG-S004" in w for w in data["warnings"]))

    def test_cached_gt_input_rejected(self) -> None:
        # A-09: cached > input → 500% 히트율을 통과시키지 않는다
        code, out, _err = self._run([{"type": "run", "v": 1, "run_id": "R",
                                      "started_at": "2026-12-08T00:00:00Z"},
                                     dict(self._base(),
                                          usage={"valid": True, "input_total": 1000,
                                                 "cached_read": 5000}),
                                     {"type": "run_end", "v": 1, "run_id": "R",
                                      "finished_at": "2026-12-08T03:00:00Z",
                                      "status": "ok", "exit_code": 0}])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["totals"]["requests"], 0)

    def test_negative_lost_rejected(self) -> None:
        code, out, _err = self._run([{"type": "run", "v": 1, "run_id": "R",
                                      "started_at": "2026-12-08T00:00:00Z"},
                                     dict(self._base(), lost=-5000, lost_nano=1000),
                                     {"type": "run_end", "v": 1, "run_id": "R",
                                      "finished_at": "2026-12-08T03:00:00Z",
                                      "status": "ok", "exit_code": 0}])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["totals"]["lost_tokens"], 0)

    def test_since_uses_parsed_time(self) -> None:
        # A-16 / B-M6: +09:00 표기가 9시간 어긋나지 않는다
        with TempDir() as work:
            path = _jsonl(work, "in.jsonl", [
                record(ts="2026-12-08T02:00:00Z", usage=usage_record(10)),
                record(ts="2026-12-08T03:00:00Z", usage=usage_record(10))])
            audit = os.path.join(work, "s.audit")
            run_cli(["analyze", path, "--audit", audit])
            code, out, _err = run_cli(["report", audit, "--json",
                                       "--since", "2026-12-08T11:30:00+09:00"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["totals"]["requests"], 1)
            code, out, _err = run_cli(["report", audit, "--json",
                                       "--since", "2026-12-08T10:00:00+09:00"])
            self.assertEqual(json.loads(out)["totals"]["requests"], 2)
            code, _out, err = run_cli(["report", audit, "--since", "hello"])
            self.assertEqual(code, 1)
            self.assertIn("PG-U004", err)


class TestGatesAndAuditMeta(unittest.TestCase):
    def test_lint_rejects_loss_gate(self) -> None:
        # B-M5: lint에서 절대 실패할 수 없는 게이트를 광고하지 않는다
        with TempDir() as work:
            path = _jsonl(work, "in.jsonl", [record()])
            code, _out, err = run_cli(["lint", path, "--max-loss-usd", "0.0000001"])
            self.assertEqual(code, 1)
            self.assertIn("PG-U004", err)
            code2, _out2, err2 = run_cli(["lint", path, "--min-hit-rate", "0.9"])
            self.assertEqual(code2, 1)
            self.assertIn("PG-U004", err2)

    def test_rules_file_path_hidden_and_run_id_stable(self) -> None:
        # A-10 / W15: 절대 경로 미기록 + 같은 내용 → 같은 run_id
        with TempDir() as work:
            sub = os.path.join(work, "sub")
            os.mkdir(sub)
            for target in (os.path.join(work, "rules.json"),
                           os.path.join(sub, "rules.json")):
                with open(target, "w", encoding="utf-8") as fh:
                    fh.write("[]")
            path = _jsonl(work, "in.jsonl", [record()])
            ids = []
            texts = []
            for index, rules in enumerate((os.path.join(work, "rules.json"),
                                           os.path.join(sub, "rules.json"))):
                audit = os.path.join(work, "a%d.audit" % index)
                run_cli(["analyze", path, "--audit", audit, "--rules-file", rules])
                with open(audit, encoding="utf-8") as fh:
                    text = fh.read()
                header = json.loads(text.splitlines()[0])
                ids.append(header["run_id"])
                texts.append(text)
                self.assertEqual(header["args"]["rules_file"], "rules.json")
                self.assertNotIn(work, text)
            self.assertEqual(ids[0], ids[1])

    def test_prices_label(self) -> None:
        # A-10: 커스텀 단가표를 "default"로 기록하지 않는다
        with TempDir() as work:
            prices = os.path.join(work, "p.json")
            with open(prices, "w", encoding="utf-8") as fh:
                json.dump({"unit": "usd_per_million_tokens", "version": 1,
                           "models": {"m": {"input": 1.0, "cache_read": 0.1,
                                            "cache_write": 1.25, "output": 2.0}}}, fh)
            path = _jsonl(work, "in.jsonl", [record()])
            audit = os.path.join(work, "p.audit")
            run_cli(["analyze", path, "--audit", audit, "--prices", prices])
            with open(audit, encoding="utf-8") as fh:
                header = json.loads(fh.readline())
            self.assertTrue(header["args"]["prices"].startswith("file:"))


class TestIdentifiersAndMask(unittest.TestCase):
    def test_report_lines_cannot_be_forged(self) -> None:
        # A-04: 개행·ANSI가 판정 줄을 위조하지 못한다
        with TempDir() as work:
            sid = "s1\n  gate: 통과 (FORGED)\n  lost 0 tokens"
            model = "m\x1b[31mRED\x1b[0m\nsecond-line"
            path = _jsonl(work, "inj.jsonl", [
                record(ts="2026-12-08T02:00:00Z", session_id=sid, system="A"),
                record(ts="2026-12-08T02:01:00Z", session_id=sid, model=model,
                       system="A")])
            code, out, err = run_cli(["analyze", path, "--format", "text"])
            self.assertIn(code, (0, 3))
            for text in (out, err):
                self.assertNotIn("\x1b", text)
                self.assertFalse(any(line.strip() == "gate: 통과 (FORGED)"
                                     for line in text.splitlines()))
            code2, md, _err2 = run_cli(["analyze", path, "--format", "md"])
            self.assertNotIn("\x1b", md)

    def test_stderr_error_escaped(self) -> None:
        with TempDir() as work:
            rows = [
                record(ts="2026-12-08T02:01:00Z", session_id="bad\ninject",
                       system="A"),
                record(ts="2026-12-08T02:00:00Z", session_id="bad\ninject",
                       system="A")]
            path = _jsonl(work, "ts.jsonl", rows)
            code, _out, err = run_cli(["analyze", path])
            self.assertEqual(code, 4)
            self.assertIn("PG-I008", err)
            self.assertFalse(any(line.strip() == "inject" for line in err.splitlines()))

    def test_mask_more_secret_formats(self) -> None:
        # A-12: 주요 자격증명 형식과 제어문자
        cases = ["AIzaSyD" + "-1234567890abcdefghijklmnopqrstu",
                 "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789",
                 "xoxb-" + "123456789012-abcdefghijklmnop",
                 "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxIn0.abcdef",
                 "a" * 40 + "0123456789abcdef"]
        for secret in cases:
            self.assertNotIn(secret, mask("key=" + secret, limit=200), secret)
            self.assertIn("<redacted>", mask(secret, limit=200))
        self.assertNotIn("\x1b", mask("x\x1b[2Jy", limit=40))


class TestNumericArgs(unittest.TestCase):
    def test_nan_and_negative_rejected(self) -> None:
        # N7: 사용법 오류는 exit 1 (내부 오류 2가 아니다)
        with TempDir() as work:
            path = _jsonl(work, "in.jsonl", [record()])
            cases = (["analyze", path, "--chars-per-token", "nan"],
                     ["analyze", path, "--chars-per-token", "inf"],
                     ["analyze", path, "--chars-per-token", "-1"],
                     ["analyze", path, "--min-tokens", "-5"],
                     ["analyze", path, "--min-hit-rate", "nan"],
                     ["lint", path, "--chars-per-token", "-1"],
                     ["diff", path, path, "--chars-per-token", "nan"])
            for argv in cases:
                code, _out, err = run_cli(argv)
                self.assertEqual(code, 1, (argv, err))
                self.assertIn("PG-U004", err)


class TestSessionState(unittest.TestCase):
    def test_incomplete_and_skipped(self) -> None:
        # A-14 / N1: 창으로 잘린 세션을 "완전"으로 보고하지 않는다
        with TempDir() as work:
            path = _jsonl(work, "win.jsonl", [
                record(ts="2026-12-08T00:00:00Z"),
                record(ts="2026-12-08T01:00:00Z"),
                record(ts="2026-12-08T02:00:00Z")])
            audit = os.path.join(work, "w.audit")
            run_cli(["analyze", path, "--audit", audit,
                     "--from", "2026-12-08T01:30:00Z"])
            with open(audit, encoding="utf-8") as fh:
                session = [json.loads(line) for line in fh
                           if json.loads(line).get("type") == "session"][0]
            self.assertTrue(session["incomplete"])
            self.assertEqual(session["skipped_in_session"], 2)


class TestLineReaderOffsets(unittest.TestCase):
    def test_offsets_and_blank_lines(self) -> None:
        # A-07: 재작성한 리더가 오프셋·빈 줄·CRLF·BOM을 그대로 지킨다
        with TempDir() as work:
            path = os.path.join(work, "mix.jsonl")
            with open(path, "wb") as fh:
                fh.write(b"\xef\xbb\xbf" + b"a" * 1000 + b"\r\n")
                fh.write(b"\n")
                fh.write(b"b" * 70_000 + b"\n")
                fh.write(b"last")
            with open(path, "rb") as fh:
                reader = LineReader(fh, origin=path)
                rows = list(reader)
            self.assertEqual([len(raw) for _n, _o, raw in rows], [1000, 70_000, 4])
            self.assertEqual(reader.blank_lines, 1)
            with open(path, "rb") as fh:
                data = fh.read()
            for line_no, offset, raw in rows:
                self.assertEqual(data[offset:offset + len(raw)], raw, line_no)

    def test_line_length_limit_reports_limit(self) -> None:
        # A-13: 진단 메시지가 실제 상한을 알려준다
        with TempDir() as work:
            path = os.path.join(work, "long.jsonl")
            with open(path, "wb") as fh:
                fh.write(b"x" * 100 + b"\n")
            code, _out, err = run_cli(["analyze", path, "--max-line-bytes", "50"])
            self.assertEqual(code, 4)
            self.assertIn("상한(50 bytes)", err)


if __name__ == "__main__":
    unittest.main()
