"""P2 — JSON Pointer / wildcard paths (PLAN §4.4, §6.2)."""

import unittest

from output_guard import pointer


class PointerTests(unittest.TestCase):
    def test_escape(self):
        self.assertEqual(pointer.escape("a/b~c"), "a~1b~0c")
        self.assertEqual(pointer.unescape("a~1b~0c"), "a/b~c")

    def test_build_parse(self):
        self.assertEqual(pointer.build(["items", "0", "a/b"]), "/items/0/a~1b")
        self.assertEqual(pointer.parse("/items/0/a~1b"), ["items", "0", "a/b"])

    def test_root(self):
        self.assertEqual(pointer.parse(""), [])
        self.assertEqual(pointer.get({"a": 1}, ""), (True, {"a": 1}))

    def test_get_object(self):
        doc = {"a": {"b": [1, 2]}}
        self.assertEqual(pointer.get(doc, "/a/b/1"), (True, 2))
        self.assertEqual(pointer.get(doc, "/a/x"), (False, None))
        self.assertEqual(pointer.get(doc, "/a/b/9"), (False, None))

    def test_get_scalar_below(self):
        self.assertEqual(pointer.get({"a": 1}, "/a/b"), (False, None))

    def test_expand_wildcard_array(self):
        doc = {"items": [{"amount": 1}, {"amount": 2}]}
        self.assertEqual(
            pointer.expand(doc, "/items[*]/amount"),
            [("/items/0/amount", 1), ("/items/1/amount", 2)],
        )

    def test_expand_wildcard_object(self):
        doc = {"meta": {"a": {"value": 1}, "b": {"value": 2}}}
        self.assertEqual(
            pointer.expand(doc, "/meta/*/value"),
            [("/meta/a/value", 1), ("/meta/b/value", 2)],
        )

    def test_expand_missing(self):
        self.assertEqual(pointer.expand({"items": []}, "/items[*]/amount"), [])

    def test_unsupported_path(self):
        with self.assertRaises(pointer.PathError):
            pointer.parse_pattern("/items[0]/amount")

    def test_to_jsonpath(self):
        self.assertEqual(pointer.to_jsonpath("/items/2/unit_price"), "$.items[2].unit_price")
        self.assertEqual(pointer.to_jsonpath("/a b"), "$['a b']".replace("'", "'"))

    def test_leaf_name(self):
        self.assertEqual(pointer.leaf_name("/items/0/unit_price"), "unit_price")
        self.assertEqual(pointer.leaf_name("/total"), "total")


if __name__ == "__main__":
    unittest.main()
