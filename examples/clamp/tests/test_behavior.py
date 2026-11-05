import unittest
from clamp import clamp

class BehaviorTests(unittest.TestCase):
    def test_low(self):
        self.assertEqual(clamp(*[-1, 0, 10]), 0)
    def test_negative(self):
        self.assertEqual(clamp(*[-20, -10, -2]), -10)
    def test_high(self):
        self.assertEqual(clamp(*[11, 0, 10]), 10)
