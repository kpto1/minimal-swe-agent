import unittest
from stable_unique import stable_unique

class BehaviorTests(unittest.TestCase):
    def test_repeated(self):
        self.assertEqual(stable_unique(*[['a', 'a', 'b']]), ['a', 'b'])
    def test_separated(self):
        self.assertEqual(stable_unique(*[['a', 'b', 'a']]), ['a', 'b'])
    def test_order(self):
        self.assertEqual(stable_unique(*[['z', 'a', 'z', 'b']]), ['z', 'a', 'b'])
