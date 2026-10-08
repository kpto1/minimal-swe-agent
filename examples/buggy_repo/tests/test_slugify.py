import unittest

from slugify import slugify


class SlugifyTests(unittest.TestCase):
    def test_simple_title(self):
        self.assertEqual(slugify("Hello World"), "hello-world")

    def test_empty(self):
        self.assertEqual(slugify(""), "")

    def test_repeated_spaces(self):
        self.assertEqual(slugify("hello   world"), "hello-world")

    def test_trim_separators(self):
        self.assertEqual(slugify("  Hello World  "), "hello-world")


if __name__ == "__main__":
    unittest.main()
