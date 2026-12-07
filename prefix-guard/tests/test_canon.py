"""표준 렌더·정규화 (§4) 테스트."""
from __future__ import annotations

import unittest

from prefix_guard.canon import (canon, content_text, fingerprints, frame, normalize_message,
                                normalize_part, normalize_system, normalize_tool, render)
from prefix_guard.models import Policy
from support import GREP, READ_FILE, snapshot


class TestCanon(unittest.TestCase):
    def test_total_on_weird_values(self) -> None:
        snap = snapshot(system=123, tools=({"name": "a", "schema": {"x": [1, 2]}},),
                        messages=({"role": "user", "content": {"a": 1}},))
        rendered = render(snap)
        self.assertTrue(rendered.canonical_prefix)

    def test_total_on_message_items(self) -> None:
        for item in (1, "x", None):
            snap = snapshot(messages=(item,))
            rendered = render(snap)
            self.assertIn("content", rendered.canonical_messages)
            self.assertTrue(rendered.aligned)

    def test_system_str(self) -> None:
        self.assertEqual(normalize_system("abc"), "abc")
        self.assertEqual(normalize_system(""), "")

    def test_system_blocks(self) -> None:
        value = [{"type": "text", "text": "a"}, "b"]
        self.assertEqual(normalize_system(value), "a\nb")

    def test_system_missing(self) -> None:
        self.assertEqual(normalize_system(None), "")

    def test_tool_openai_shape(self) -> None:
        tool = normalize_tool({"type": "function",
                               "function": {"name": "f", "description": "d",
                                            "parameters": {"type": "object"}}})
        self.assertEqual(tool["name"], "f")
        self.assertEqual(tool["schema"], {"type": "object"})
        self.assertNotIn("type", tool["extra"])

    def test_tool_anthropic_shape(self) -> None:
        tool = normalize_tool({"name": "f", "description": "d", "input_schema": {}})
        self.assertEqual(tool["schema"], {})
        self.assertEqual(tool["extra"], {})

    def test_tool_shapes_equal(self) -> None:
        oai = {"type": "function", "function": {"name": "f", "description": "d",
                                                "parameters": {"type": "object"}}}
        anth = {"name": "f", "description": "d", "input_schema": {"type": "object"}}
        self.assertEqual(canon(normalize_tool(oai)), canon(normalize_tool(anth)))

    def test_tool_type_preserved(self) -> None:
        web = canon(normalize_tool({"type": "web_search"}))
        code = canon(normalize_tool({"type": "code_interpreter"}))
        self.assertNotEqual(web, code)
        flat = {"name": "f", "description": "d", "parameters": {}}
        wrapped = {"type": "function", "function": {"name": "f", "description": "d",
                                                    "parameters": {}}}
        self.assertEqual(canon(normalize_tool(flat)), canon(normalize_tool(wrapped)))

    def test_tool_extra_preserved(self) -> None:
        tool = normalize_tool({"name": "a", "cache_control": {"type": "ephemeral"},
                               "strict": True})
        self.assertIn("cache_control", tool["extra"])
        self.assertIn("strict", tool["extra"])

    def test_message_str_content(self) -> None:
        message = normalize_message({"role": "user", "content": "hello"})
        self.assertEqual(message["content"], "hello")
        self.assertEqual(content_text("hello"), "hello")

    def test_message_parts(self) -> None:
        message = normalize_message({"role": "user", "content": [
            {"type": "text", "text": "hi"}, {"type": "tool_use", "name": "grep",
                                             "input": {"pat": "x"}}]})
        self.assertIsInstance(message["content"], list)
        self.assertEqual(message["content"][0]["text"], "hi")
        self.assertEqual(message["content"][1]["type"], "tool_use")

    def test_image_shrunk(self) -> None:
        big = "A" * 20_000
        part = normalize_part({"type": "image", "source": {"type": "base64",
                                                           "media_type": "image/png",
                                                           "data": big}})
        self.assertIn("sha256", part)
        self.assertEqual(part["bytes"], 20_000)
        self.assertTrue(str(part["source"]["data"]).startswith("<sha256:"))

    def test_image_part_preserved(self) -> None:
        part = normalize_part({"type": "image",
                               "source": {"type": "base64", "media_type": "image/png",
                                          "data": "abc"},
                               "cache_control": {"type": "ephemeral"}})
        self.assertIn("cache_control", part)
        self.assertIn("source", part)
        self.assertEqual(part["source"]["media_type"], "image/png")

    def test_unknown_part(self) -> None:
        part = normalize_part({"type": "video", "url": "x"})
        self.assertEqual(part["type"], "video")
        snap = snapshot(messages=({"role": "user", "content": [{"type": "video",
                                                                "url": "x"}]},))
        self.assertIn("video", render(snap).aligned)

    def test_frames_injective(self) -> None:
        pairs = [(["ab", "c"], ["a", "bc"]), (["", "a"], ["a", ""]),
                 (["a|b", "c"], ["a", "b|c"]), (["a\x00b"], ["a", "b"])]
        for left, right in pairs:
            frame_left = "".join(frame("M", canon(normalize_message({"role": "user",
                                                                "content": item})))
                                 for item in left)
            frame_right = "".join(frame("M", canon(normalize_message({"role": "user",
                                                                 "content": item})))
                                  for item in right)
            self.assertNotEqual(frame_left, frame_right)
        for index in range(16):
            left = ["x" * (index + 1), "y" * index]
            right = ["x" * index, "xy" + "y" * max(0, index - 1)]
            frames_l = [frame("M", canon(normalize_message({"content": i}))) for i in left]
            frames_r = [frame("M", canon(normalize_message({"content": i}))) for i in right]
            self.assertNotEqual(frames_l, frames_r)

    def test_aligned_uses_content_text(self) -> None:
        rendered = render(snapshot())
        for message in ("u1", "a1", "u2", "a2"):
            self.assertIn(message, rendered.aligned)

    def test_aligned_offsets_correct(self) -> None:
        snap = snapshot()
        rendered = render(snap)
        region = rendered.aligned[rendered.aligned_messages_start:]
        for index, start in enumerate(rendered.msg_starts):
            self.assertGreaterEqual(start, 0)
            self.assertLess(start, len(region))
            self.assertEqual(region[start], "\x04", index)

    def test_canonical_block_tags(self) -> None:
        rendered = render(snapshot())
        self.assertTrue(rendered.canonical_prefix.startswith("\x1eT"))
        self.assertIn("\x1eS", rendered.canonical_prefix)
        self.assertIn("\x1eM", rendered.canonical_prefix)

    def test_float_stable(self) -> None:
        self.assertEqual(canon({"a": 0.1}), canon({"a": 0.1}))
        self.assertEqual(canon({"a": 1.0}), canon({"a": 1.0}))
        self.assertNotEqual(canon({"a": 1}), canon({"a": "1"}))

    def test_nfc_nfd_distinct(self) -> None:
        nfc = "한"
        nfd = "한".encode("utf-8").decode("utf-8")
        decomposed = "\u1112\u1161\u11ab"
        policy = Policy()
        a = snapshot(system=nfc)
        b = snapshot(system=decomposed)
        self.assertNotEqual(fingerprints(a, render(a), policy).system,
                            fingerprints(b, render(b), policy).system)

    def test_settings_effective(self) -> None:
        from prefix_guard.canon import settings_effective
        effective = settings_effective({"effort": "high", "stream": True}, Policy())
        self.assertEqual(effective, {"effort": "high"})

    def test_empty_snapshot_render(self) -> None:
        rendered = render(snapshot(tools=(), messages=(), system=""))
        self.assertEqual(rendered.aligned, "")
        self.assertEqual(rendered.msg_starts, ())


if __name__ == "__main__":
    unittest.main()
