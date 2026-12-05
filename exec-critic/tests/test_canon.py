import json
import os
import unittest

from exec_critic import canon

import helpers


class CanonTest(unittest.TestCase):
    def test_sorted_compact_and_unicode(self):
        data = {"b": 1, "a": "값"}
        encoded = canon.canonical_json(data)
        self.assertEqual(encoded, '{"a":"값","b":1}'.encode("utf-8"))

    def test_nan_rejected(self):
        with self.assertRaises(ValueError):
            canon.canonical_json({"x": float("nan")})

    def test_strip_volatile_removes_tool_version_and_run_id(self):
        manifest = {"tool": {"name": "exec-critic", "version": "1.0.0"},
                    "created_at": "x", "run_id": "y",
                    "qualification": {"run_id": "z", "counts": {"passed": 1}}}
        stripped = canon.strip_volatile(manifest)
        self.assertNotIn("version", stripped["tool"])
        self.assertNotIn("created_at", stripped)
        self.assertNotIn("run_id", stripped)
        self.assertNotIn("run_id", stripped["qualification"])

    def test_bundle_hash_is_idempotent(self):
        base = {"schema": "exec-critic.frozen/1", "attempt_id": "a",
                "tool": {"name": "exec-critic", "version": "1.0.0"},
                "created_at": "2026-12-05T00:00:00Z",
                "qualification": {"counts": {"passed": 1}}}
        first = canon.bundle_sha256(dict(base))
        second = canon.bundle_sha256(dict(base, created_at="2027-01-01T00:00:00Z",
                                          tool={"name": "exec-critic", "version": "9"}))
        self.assertEqual(first, second)
        self.assertTrue(first.startswith("sha256:"))

    def test_document_limits(self):
        with self.assertRaises(ValueError):
            canon.check_document(b"{" + b" " * (1024 * 1024) + b"}")
        nested = {}
        cursor = nested
        for _ in range(40):
            cursor["a"] = {}
            cursor = cursor["a"]
        with self.assertRaises(ValueError):
            canon.check_document(canon.canonical_json(nested))

    def test_atomic_write_and_read_json(self):
        import shutil
        import tempfile

        root = tempfile.mkdtemp(prefix="ec-canon-")
        self.addCleanup(shutil.rmtree, root, True)
        path = os.path.join(root, "nested", "doc.json")
        canon.atomic_write_json(path, {"a": 1})
        self.assertEqual(canon.read_json(path), {"a": 1})
        self.assertEqual(sorted(os.listdir(os.path.dirname(path))), ["doc.json"])


if __name__ == "__main__":
    unittest.main()
