import unittest

from src.app import add


class AppTests(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(1, 2), 3)

    def test_string_input(self):
        self.assertEqual(add('1', '2'), 3)
