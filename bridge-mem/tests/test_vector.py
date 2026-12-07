"""tests.test_vector — 벡터 20건."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from unittest import mock

from bridge_mem.errors import UsageError, VectorError
from bridge_mem.vector import (cosine, norm, pack_vector, parse_vector, unpack_vector,
                               validate_vector)


def _write(tmp: str, name: str, text: str) -> str:
    path = os.path.join(tmp, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


class TestVector(unittest.TestCase):
    def test_pack_roundtrip(self):
        values = (0.1, -0.5, 2.0)
        back = unpack_vector(pack_vector(values), 3)
        self.assertAlmostEqual(back[0], 0.10000000149011612, places=12)
        self.assertEqual(back[1], -0.5)

    def test_pack_little_endian(self):
        blob = pack_vector((1.0, 0.0))
        self.assertEqual(blob[0], 0x00)
        self.assertEqual(blob[3], 0x3F)
        self.assertEqual(blob[4:8], b"\x00\x00\x00\x00")

    def test_pack_big_endian_byteswap(self):
        little = pack_vector((1.0, 2.0))
        with mock.patch.object(sys, "byteorder", "big"):
            big = pack_vector((1.0, 2.0))
        swapped = b"".join(little[i:i + 4][::-1] for i in range(0, len(little), 4))
        self.assertEqual(big, swapped)

    def test_pack_float32_overflow(self):
        with self.assertRaises(VectorError) as ctx:
            pack_vector((1e39, 0.0))
        self.assertEqual(ctx.exception.code, "BM-E402")

    def test_pack_nan(self):
        with self.assertRaises(VectorError) as ctx:
            pack_vector((float("nan"), 1.0))
        self.assertEqual(ctx.exception.code, "BM-E402")

    def test_pack_dim_zero(self):
        with self.assertRaises(VectorError) as ctx:
            pack_vector(())
        self.assertEqual(ctx.exception.code, "BM-E401")

    def test_pack_dim_too_large(self):
        with self.assertRaises(VectorError) as ctx:
            pack_vector([0.1] * 8193)
        self.assertEqual(ctx.exception.code, "BM-E405")

    def test_pack_zero_norm(self):
        with self.assertRaises(VectorError) as ctx:
            pack_vector((0.0, 0.0))
        self.assertEqual(ctx.exception.code, "BM-E403")

    def test_pack_bool_rejected(self):
        with self.assertRaises(VectorError):
            pack_vector((True, 1.0))

    def test_parse_json_array(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(tmp, "v.json", "[0.1, 0.2, 0.3]")
            self.assertEqual(len(parse_vector(path)), 3)

    def test_parse_json_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(tmp, "v.json", '{"vector": [0.1, 0.2], "dim": 2}')
            self.assertEqual(parse_vector(path), (0.1, 0.2))

    def test_parse_jsonl_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(tmp, "v.jsonl", '{"vector": [1.0, 1.0]}\n{"vector": [2.0, 2.0]}')
            self.assertEqual(len(parse_vector(path)), 2)
            self.assertAlmostEqual(parse_vector(path)[0], 1.0)

    def test_parse_stdin(self):
        with mock.patch.object(sys, "stdin", io.StringIO("[0.5, 0.5]")):
            self.assertEqual(len(parse_vector("-")), 2)

    def test_parse_too_large(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(tmp, "v.json", "[0.1, 0.2]")
            with self.assertRaises(UsageError) as ctx:
                parse_vector(path, max_bytes=4)
            self.assertEqual(ctx.exception.code, "BM-U014")

    def test_parse_nan_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(tmp, "v.json", "[NaN, 1.0]")
            with self.assertRaises(UsageError) as ctx:
                parse_vector(path)
            self.assertEqual(ctx.exception.code, "BM-U014")

    def test_cosine_identical(self):
        self.assertEqual(cosine((1.0, 2.0), (1.0, 2.0)), 1.0)

    def test_cosine_orthogonal(self):
        self.assertEqual(cosine((1.0, 0.0), (0.0, 1.0)), 0.0)

    def test_cosine_clamped(self):
        self.assertEqual(cosine((1.0, 0.0), (1.0, 0.0), norm_a=0.5, norm_b=0.5), 1.0)

    def test_cosine_dim_mismatch(self):
        with self.assertRaises(VectorError) as ctx:
            cosine((1.0,), (1.0, 2.0))
        self.assertEqual(ctx.exception.code, "BM-E401")

    def test_cosine_zero_norm(self):
        with self.assertRaises(VectorError) as ctx:
            cosine((0.0, 0.0), (1.0, 1.0))
        self.assertEqual(ctx.exception.code, "BM-E403")




if __name__ == "__main__":
    unittest.main()
