import unittest
from clamp import clamp

class BehaviorTests(unittest.TestCase):
    def test_middle(self):
        self.assertEqual(clamp(*[4, 0, 10]), 4)
    def test_equal_low(self):
        self.assertEqual(clamp(*[0, 0, 10]), 0)
    def test_equal_high(self):
        self.assertEqual(clamp(*[10, 0, 10]), 10)
    def test_single(self):
        self.assertEqual(clamp(*[8, 5, 5]), 5)
    def test_invalid(self):
        with self.assertRaises(ValueError):
            clamp(*[5, 10, 0])
