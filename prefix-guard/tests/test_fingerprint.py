"""지문 (§4.5) 테스트 — 골든 포함."""
from __future__ import annotations

import unittest

from prefix_guard.canon import fingerprints, render
from prefix_guard.models import Policy
from support import GREP, READ_FILE, WRITE_FILE, SYS_STATIC, snapshot

POLICY = Policy()


def fp(snap):
    return fingerprints(snap, render(snap), POLICY)


class TestFingerprint(unittest.TestCase):
    def test_golden_fixture(self) -> None:
        snap = snapshot(system="You are a coding agent. Follow the repository rules.\n" * 20,
                        tools=(READ_FILE, GREP), messages=({"role": "user", "content": "u1"},
                                                           {"role": "assistant",
                                                            "content": "a1"}),
                        settings={"effort": "high", "stream": True})
        rendered = render(snap)
        values = fp(snap)
        self.assertEqual(values.prefix, "d8e321ad86ab20b4c7035e8ad08dd15d")
        self.assertEqual(values.tools, "b8283086c73ea9d2f2e117dfa17d039c")
        self.assertEqual(values.tools_set, "9378c15b22df0c00c0da969ae8da17c5")
        self.assertEqual(values.system, "390dcbf217ff821570045fe1db14534c")
        self.assertEqual(values.messages, "3ca24b27d4c66bd32919e2b1b521c1c0")
        self.assertEqual(values.settings, "aa6fc9eb11fddd5b7ccadffb2a78e2f6")
        self.assertEqual(values.cache_key, "fdfdf89557482843a204e19ba0c6960d")
        self.assertEqual(values.message_hashes,
                         ("a88a0b799f4464a497935f86d1460bb8",
                          "b300069168fde4b7724e5ae4d17e707e"))
        self.assertEqual((len(rendered.canonical_prefix), len(rendered.aligned)),
                         (1396, 1314))

    def test_stable_across_key_order(self) -> None:
        left = snapshot(settings={"a": 1, "b": {"x": 1, "y": 2}})
        right = snapshot(settings={"b": {"y": 2, "x": 1}, "a": 1})
        self.assertEqual(fp(left).prefix, fp(right).prefix)
        self.assertEqual(fp(left).cache_key, fp(right).cache_key)

    def test_locale_independent(self) -> None:
        left = snapshot(messages=({"role": "user", "content": "가"},))
        right = snapshot(messages=({"role": "user", "content": "가"},))
        self.assertEqual(fp(left).messages, fp(right).messages)

    def test_metadata_does_not_change_prefix(self) -> None:
        base = snapshot()
        other = snapshot(settings={"effort": "low"}, session_id="other")
        self.assertEqual(fp(base).prefix, fp(other).prefix)

    def test_cache_key_includes_model_settings(self) -> None:
        base = snapshot()
        model_changed = snapshot(model="claude-opus-4-6")
        settings_changed = snapshot(settings={"effort": "low"})
        self.assertNotEqual(fp(base).cache_key, fp(model_changed).cache_key)
        self.assertNotEqual(fp(base).cache_key, fp(settings_changed).cache_key)
        self.assertEqual(fp(base).prefix, fp(settings_changed).prefix)

    def test_settings_ignored(self) -> None:
        base = snapshot(settings={"effort": "high"})
        streamed = snapshot(settings={"effort": "high", "stream": True})
        self.assertEqual(fp(base).settings, fp(streamed).settings)
        self.assertEqual(fp(base).cache_key, fp(streamed).cache_key)

    def test_message_hash_position_independent(self) -> None:
        first = snapshot(messages=({"role": "user", "content": "u1"},
                                   {"role": "assistant", "content": "a1"}))
        swapped = snapshot(messages=({"role": "assistant", "content": "a1"},
                                     {"role": "user", "content": "u1"}))
        self.assertEqual(set(fp(first).message_hashes), set(fp(swapped).message_hashes))

    def test_hash_shape(self) -> None:
        values = fp(snapshot())
        for name in ("prefix", "cache_key", "tools", "tools_set", "system",
                     "messages", "settings", "model"):
            value = getattr(values, name)
            self.assertEqual(len(value), 32, name)
            int(value, 16)

    def test_tools_set_order_insensitive(self) -> None:
        left = snapshot(tools=(READ_FILE, GREP, WRITE_FILE))
        right = snapshot(tools=(WRITE_FILE, GREP, READ_FILE))
        self.assertNotEqual(fp(left).tools, fp(right).tools)
        self.assertEqual(fp(left).tools_set, fp(right).tools_set)

    def test_tools_set_detects_definition(self) -> None:
        changed = snapshot(tools=(READ_FILE, dict(GREP, description="검색 v2"), WRITE_FILE))
        base = snapshot()
        self.assertNotEqual(fp(base).tools_set, fp(changed).tools_set)

    def test_prefix_excludes_model(self) -> None:
        base = snapshot()
        other = snapshot(model="gpt-5.6")
        self.assertEqual(fp(base).prefix, fp(other).prefix)
        self.assertNotEqual(fp(base).model, fp(other).model)

    def test_platform_independent(self) -> None:
        windows = snapshot(system=SYS_STATIC.replace("\n", "\r\n"))
        unix = snapshot(system=SYS_STATIC)
        self.assertNotEqual(fp(windows).prefix, fp(unix).prefix)
        self.assertEqual(fp(windows).prefix, fp(snapshot(
            system=SYS_STATIC.replace("\n", "\r\n"))).prefix)


if __name__ == "__main__":
    unittest.main()
