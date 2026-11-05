import unittest
from stable_unique import stable_unique

class BehaviorTests(unittest.TestCase):
    def test_case(self):
        self.assertEqual(stable_unique(*[['A', 'a', 'A']]), ['A', 'a'])
    def test_unicode(self):
        self.assertEqual(stable_unique(*[['中文', '😊', '中文']]), ['中文', '😊'])
    def test_empty(self):
        self.assertEqual(stable_unique(*[[]]), [])
    def test_empty_string(self):
        self.assertEqual(stable_unique(*[['', 'a', '']]), ['', 'a'])
