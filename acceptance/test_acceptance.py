"""External task-specific acceptance checks, outside the editable workspace."""

import unittest

from slugify import slugify


class AcceptanceTests(unittest.TestCase):
    def test_underscores_and_whitespace(self):
        self.assertEqual(slugify("  Hello__World  "), "hello-world")

    def test_tabs_and_newlines(self):
        self.assertEqual(slugify("a\tb\nc"), "a-b-c")

    def test_mixed_separators(self):
        self.assertEqual(slugify("__a-- _b__"), "a-b")

    def test_only_separators(self):
        self.assertEqual(slugify("_ -\t\n"), "")

    def test_unicode_and_punctuation(self):
        self.assertEqual(slugify("  中文__API!  "), "中文-api!")

    def test_nonbreaking_space(self):
        self.assertEqual(slugify("A\u00a0B"), "a-b")

    def test_original_behavior(self):
        self.assertEqual(slugify("Hello World"), "hello-world")

    def test_empty(self):
        self.assertEqual(slugify(""), "")


if __name__ == "__main__":
    unittest.main()
