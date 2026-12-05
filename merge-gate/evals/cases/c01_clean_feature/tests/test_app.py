import unittest

from src.app import add


class AppTests(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(1, 2), 3)


class MultiplyTests(unittest.TestCase):
    def test_multiply(self):
        from src.app import multiply

        self.assertEqual(multiply(2, 3), 6)
