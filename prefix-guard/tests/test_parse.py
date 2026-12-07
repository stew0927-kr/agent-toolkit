"""입력 정규화 (§6) 테스트 — P1~P22 엣지 포함."""
from __future__ import annotations

import json
import os
import unittest
from datetime import datetime, timezone
from unittest import mock

from prefix_guard.errors import InputError
from prefix_guard.models import Policy, Provider, SourceRef
from prefix_guard.snapshot import (LineReader, normalize_usage, parse_line, parse_ts,
                                   resolve_tz)
from support import record, temp_dir, usage_record, write_jsonl


def _source(line_no: int = 1) -> SourceRef:
    return SourceRef(origin="test", line_no=line_no, byte_offset=0, line_sha256="")


def _parse(raw: bytes | str, policy: Policy | None = None, **kwargs):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return parse_line(raw, source=_source(), policy=policy or Policy(), **kwargs)


def _raw(data) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


class TestParse(unittest.TestCase):
    def test_valid_minimal(self) -> None:
        snap = _parse(_raw({"ts": "2026-12-08T02:27:57Z", "session_id": "s",
                            "model": "m"}))
        self.assertEqual(snap.session_id, "s")
        self.assertEqual(snap.tools, ())
        self.assertEqual(snap.settings, {})
        self.assertIsNone(snap.usage)

    def test_valid_full(self) -> None:
        snap = _parse(_raw(record()))
        self.assertEqual(len(snap.messages), 4)
        self.assertEqual(snap.usage.input_total, 100)
        self.assertEqual(snap.seq, 0)
        self.assertEqual(snap.ts.tzinfo, timezone.utc)

    def test_bom(self) -> None:
        raw = b"\xef\xbb\xbf" + _raw(record())
        self.assertEqual(_parse(raw).session_id, "s-01")

    def test_crlf(self) -> None:
        path = os.path.join(temp_dir(), "crlf.jsonl")
        write_jsonl(path, [record()])
        with open(path, "rb") as fh:
            data = fh.read().replace(b"\n", b"\r\n")
        with open(path, "wb") as fh:
            fh.write(data)
        with open(path, "rb") as fh:
            rows = list(LineReader(fh, origin=path))
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0][2].endswith(b"\r"))

    def test_blank_lines(self) -> None:
        path = os.path.join(temp_dir(), "blank.jsonl")
        write_jsonl(path, [record(), "", "   ", record()])
        with open(path, "rb") as fh:
            reader = LineReader(fh, origin=path)
            rows = list(reader)
        self.assertEqual(len(rows), 2)
        self.assertEqual(reader.blank_lines, 2)

    def test_duplicate_keys_warn(self) -> None:
        raw = '{"ts":"2026-12-08T02:27:57Z","session_id":"s","model":"m","model":"n"}'
        snap = _parse(raw)
        self.assertIn("PG-W008", snap.warnings)
        self.assertEqual(snap.model, "n")

    def test_nan_rejected(self) -> None:
        with self.assertRaises(InputError) as ctx:
            _parse('{"ts":NaN}')
        self.assertEqual(ctx.exception.code, "PG-I001")

    def test_infinity_rejected(self) -> None:
        with self.assertRaises(InputError) as ctx:
            _parse('{"ts":Infinity}')
        self.assertEqual(ctx.exception.code, "PG-I001")

    def test_bad_utf8(self) -> None:
        with self.assertRaises(InputError) as ctx:
            _parse(b'{"ts":"2026-12-08T02:27:57Z","session_id":"\xff","model":"m"}')
        self.assertEqual(ctx.exception.code, "PG-I016")

    def test_ts_z(self) -> None:
        dt, warn = parse_ts("2026-12-08T02:27:57Z")
        self.assertEqual(dt, datetime(2026, 12, 8, 2, 27, 57, tzinfo=timezone.utc))
        self.assertIsNone(warn)

    def test_ts_offset(self) -> None:
        dt, _ = parse_ts("2026-12-08T11:27:57+09:00")
        self.assertEqual(dt.hour, 2)

    def test_ts_epoch_sec(self) -> None:
        dt, _ = parse_ts(1796696877)
        self.assertEqual(dt, datetime(2026, 12, 8, 2, 27, 57, tzinfo=timezone.utc))

    def test_ts_epoch_ms(self) -> None:
        dt, _ = parse_ts(1796696877000)
        self.assertEqual(dt, datetime(2026, 12, 8, 2, 27, 57, tzinfo=timezone.utc))

    def test_ts_naive_warn(self) -> None:
        dt, warn = parse_ts("2026-12-08T02:27:57")
        self.assertEqual(dt.tzinfo, timezone.utc)
        self.assertEqual(warn, "PG-W002")

    def test_ts_naive_no_tzdata(self) -> None:
        import zoneinfo
        original = zoneinfo.ZoneInfo

        def _boom(name):
            raise zoneinfo.ZoneInfoNotFoundError(name)

        with mock.patch.object(zoneinfo, "ZoneInfo", _boom):
            zone, warn = resolve_tz("Asia/Seoul")
            self.assertEqual(warn, "PG-W002")
            self.assertEqual(zone.utcoffset(None).total_seconds(), 9 * 3600)
            dt, ts_warn = parse_ts("2026-12-08T02:27:57", assume_tz="Asia/Seoul")
            self.assertEqual(ts_warn, "PG-W002")
            self.assertEqual(dt.hour, 17)      # 02:27 +09:00 → 전날 17:27 UTC
        self.assertIs(zoneinfo.ZoneInfo, original)

    def test_ts_out_of_range(self) -> None:
        with self.assertRaises(InputError) as ctx:
            parse_ts("1999-12-31")
        self.assertEqual(ctx.exception.code, "PG-I003")

    def test_session_missing(self) -> None:
        with self.assertRaises(InputError) as ctx:
            _parse(_raw({"ts": "2026-12-08T02:27:57Z", "model": "m"}))
        self.assertEqual(ctx.exception.code, "PG-I005")

    def test_default_session(self) -> None:
        snap = _parse(_raw({"ts": "2026-12-08T02:27:57Z", "model": "m"}),
                      default_session="fallback")
        self.assertEqual(snap.session_id, "fallback")

    def test_alias_table(self) -> None:
        data = {"timestamp": "2026-12-08T02:27:57Z", "conversation_id": "c",
                "model_id": "m", "system_prompt": "s", "functions": [],
                "conversation": [{"role": "user", "content": "u"}],
                "config": {"a": 1}, "token_usage": usage_record(10)}
        snap = _parse(_raw(data))
        self.assertEqual(snap.session_id, "c")
        self.assertEqual(snap.model, "m")
        self.assertEqual(len(snap.messages), 1)
        self.assertEqual(snap.settings, {"a": 1})
        self.assertEqual(snap.usage.cached_read, 10)

    def test_input_alias_ambiguous(self) -> None:
        data = {"ts": "2026-12-08T02:27:57Z", "session_id": "s", "model": "m",
                "input": [{"type": "message", "content": "x"}]}
        snap = _parse(_raw(data))
        self.assertEqual(snap.messages, ())
        self.assertIn("input", snap.extras)
        self.assertIn("PG-W010", snap.warnings)

    def test_tools_type_error(self) -> None:
        with self.assertRaises(InputError) as ctx:
            _parse(_raw(dict(record(), tools={"a": 1})))
        self.assertEqual(ctx.exception.code, "PG-I002")

    def test_message_item_type(self) -> None:
        for item in (1, "x", None):
            with self.assertRaises(InputError) as ctx:
                _parse(_raw(dict(record(), messages=[item])))
            self.assertEqual(ctx.exception.code, "PG-I002")

    def test_max_line_bytes(self) -> None:
        path = os.path.join(temp_dir(), "long.jsonl")
        with open(path, "wb") as fh:
            fh.write(b"x" * 2048 + b"\n")
        with open(path, "rb") as fh:
            with self.assertRaises(InputError) as ctx:
                list(LineReader(fh, origin=path, max_line_bytes=1024))
        self.assertEqual(ctx.exception.code, "PG-I007")

    def test_max_tools_messages(self) -> None:
        from prefix_guard.snapshot import ParseLimits
        tight = ParseLimits(max_tools=2, max_messages=2)
        with self.assertRaises(InputError) as ctx:
            _parse(_raw(dict(record(), tools=[{"name": "t"}] * 3)), limits=tight)
        self.assertEqual(ctx.exception.code, "PG-I010")
        with self.assertRaises(InputError) as ctx2:
            _parse(_raw(dict(record(), messages=[{"role": "user", "content": "x"}] * 3)),
                   limits=tight)
        self.assertEqual(ctx2.exception.code, "PG-I010")
        loose = ParseLimits(max_tools=2, max_messages=2, allow_large=True)
        self.assertEqual(len(_parse(_raw(dict(record(), tools=[{"name": "t"}] * 3)),
                                    limits=loose).tools), 3)

    def test_max_skip(self) -> None:
        from prefix_guard.snapshot import StreamStats, iter_snapshots
        path = os.path.join(temp_dir(), "skip.jsonl")
        write_jsonl(path, [record(), "{bad", "{bad2", record(ts="2026-12-08T02:29:57Z")])
        stats = StreamStats()
        with self.assertRaises(InputError) as ctx:
            list(iter_snapshots(path, policy=Policy(), on_invalid="skip", max_skip=1,
                                stats=stats))
        self.assertEqual(ctx.exception.code, "PG-I009")
        ok_stats = StreamStats()
        rows = list(iter_snapshots(path, policy=Policy(), on_invalid="skip", max_skip=5,
                                   stats=ok_stats))
        self.assertEqual((len(rows), ok_stats.skipped), (2, 2))

    def test_seq_assigned(self) -> None:
        from prefix_guard.snapshot import iter_snapshots
        path = os.path.join(temp_dir(), "seq.jsonl")
        write_jsonl(path, [record(), record(ts="2026-12-08T02:28:57Z")])
        rows = list(iter_snapshots(path, policy=Policy()))
        self.assertEqual([r.seq for r in rows], [0, 0])   # 분석기가 부여한다
        self.assertTrue(all(r.ts.tzinfo is not None for r in rows))

    def test_strict_schema(self) -> None:
        data = {"timestamp": "2026-12-08T02:27:57Z", "session_id": "s", "model": "m"}
        with self.assertRaises(InputError):
            _parse(_raw(data), strict_schema=True)

    def test_usage_normalization_matrix(self) -> None:
        cases = [
            ({"prompt_tokens": 1000, "prompt_tokens_details": {"cached_tokens": 800},
              "completion_tokens": 5}, Provider.OPENAI, (1000, 800)),
            ({"input_tokens": 500, "input_tokens_details": {"cached_tokens": 100},
              "output_tokens": 5}, Provider.OPENAI, (500, 100)),
            ({"input_tokens": 100, "cache_read_input_tokens": 900,
              "cache_creation_input_tokens": 0}, Provider.ANTHROPIC, (1000, 900)),
            ({"input_tokens": 0, "cache_read_input_tokens": 0,
              "cache_creation_input_tokens": 1000}, Provider.ANTHROPIC, (1000, 0)),
        ]
        for raw, provider, expected in cases:
            usage = normalize_usage(raw)
            self.assertIs(usage.provider, provider)
            self.assertEqual((usage.input_total, usage.cached_read), expected)
            self.assertTrue(usage.valid)

    def test_usage_invalid(self) -> None:
        usage = normalize_usage({"prompt_tokens": 10,
                                 "prompt_tokens_details": {"cached_tokens": 50}})
        self.assertFalse(usage.valid)
        self.assertIn("PG-W011", usage.issues)
        self.assertIsNone(usage.hit_rate)
        zero = normalize_usage({"input_tokens": 0, "cache_read_input_tokens": 0,
                                "cache_creation_input_tokens": 0})
        self.assertFalse(zero.valid)

    def test_usage_negative(self) -> None:
        usage = normalize_usage({"prompt_tokens": 100,
                                 "prompt_tokens_details": {"cached_tokens": -5}})
        self.assertFalse(usage.valid)


    def test_normalize_nfc_option(self) -> None:
        decomposed = {"ts": "2026-12-08T02:27:57Z", "session_id": "s", "model": "m",
                      "system": "\u1112\u1161\u11ab"}
        plain = _parse(_raw(decomposed))
        self.assertEqual(len(plain.system), 3)
        nfc = _parse(_raw(decomposed), policy=Policy(normalize_nfc=True))
        self.assertEqual(nfc.system, "한")

    def test_incremental_counts_verify(self) -> None:
        from prefix_guard.models import Policy as P
        from prefix_guard.canon import render
        from prefix_guard.tokens import counts
        rendered = render(_parse(_raw(record())))
        self.assertEqual(counts(rendered.aligned),
                         counts(rendered.aligned[:10]) + counts(rendered.aligned[10:]))


if __name__ == "__main__":
    unittest.main()
