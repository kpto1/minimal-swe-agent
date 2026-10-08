"""Safety and behavior checks; run with unittest, no API key required."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from swe_agent.tools import TOOL_SCHEMAS, WorkspaceTools


class FakeSandbox:
    def run_tests(self, root):
        return {"ok": True, "exit_code": 0, "workspace": str(root)}


class ToolsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "src").mkdir()
        (self.root / "tests").mkdir()
        (self.root / "src" / "slugify.py").write_bytes(b"def slugify(text):\r\n    return text\r\n")
        (self.root / "tests" / "test_slugify.py").write_text("assert True\n", encoding="utf-8")
        (self.root / "README.md").write_text("Lab README\n", encoding="utf-8")
        self.tools = WorkspaceTools(self.root, FakeSandbox())

    def tearDown(self):
        self.temporary.cleanup()

    def call(self, name, **args):
        return self.tools.execute(name, args)

    def test_strict_schemas_use_responses_shape(self):
        for schema in TOOL_SCHEMAS:
            self.assertEqual(schema["type"], "function")
            self.assertNotIn("function", schema)
            self.assertIs(schema["strict"], True)
            parameters = schema["parameters"]
            self.assertIs(parameters["additionalProperties"], False)
            self.assertEqual(set(parameters["required"]), set(parameters["properties"]))

    def test_read_window_and_line_numbers(self):
        result = self.call("read_file", path="src/slugify.py", start_line=2, end_line=2)
        self.assertTrue(result["ok"])
        self.assertEqual(result["total_lines"], 2)
        self.assertEqual(result["content"], "2:     return text")
        self.assertEqual(result["newline"], "\r\n")
        for start, end in [(0, 1), (2, 1), (1, 201), (3, 3)]:
            self.assertFalse(self.call("read_file", path="src/slugify.py", start_line=start, end_line=end)["ok"])

    def test_strict_runtime_parameter_validation(self):
        self.assertFalse(self.call("read_file", path="src/slugify.py", start_line=True, end_line=2)["ok"])
        self.assertFalse(self.call("read_file", path="src/slugify.py", start_line=1.0, end_line=2)["ok"])
        self.assertFalse(self.call("search", query=123)["ok"])
        self.assertFalse(self.call("list_files", extra="x")["ok"])
        self.assertFalse(self.tools.execute("search", {})["ok"])
        self.assertFalse(self.tools.execute("search", ["query"])["ok"])
        self.assertFalse(self.call("not_a_tool")["ok"])

    def test_rejects_escaping_and_hidden_paths(self):
        forbidden = ["", "../README.md", "src/../README.md", "/README.md", "C:/README.md", "C:README.md", "src\\slugify.py", "//server/share", "src/.secret.py", "src/./slugify.py", "src//slugify.py", ".git/config", "src/slugify.py:stream"]
        for path in forbidden:
            with self.subTest(path=path):
                self.assertFalse(self.call("read_file", path=path, start_line=1, end_line=10)["ok"])

    def test_replace_preserves_crlf_and_changes_one_match(self):
        result = self.call("replace_text", path="src/slugify.py", old="return text", new="return text.lower()")
        self.assertTrue(result["ok"])
        self.assertEqual((self.root / "src" / "slugify.py").read_bytes(), b"def slugify(text):\r\n    return text.lower()\r\n")

    def test_duplicate_and_missing_matches_leave_file_unchanged(self):
        source = self.root / "src" / "slugify.py"
        before = source.read_bytes()
        for old in ["text", "missing", ""]:
            self.assertFalse(self.call("replace_text", path="src/slugify.py", old=old, new="oops")["ok"])
            self.assertEqual(source.read_bytes(), before)

    def test_overlapping_matches_are_ambiguous(self):
        source = self.root / "src" / "slugify.py"
        source.write_bytes(b"aaa")
        self.assertFalse(self.call("replace_text", path="src/slugify.py", old="aa", new="x")["ok"])
        self.assertEqual(source.read_bytes(), b"aaa")

    def test_only_existing_python_source_is_writable(self):
        (self.root / "src" / "notes.txt").write_text("text", encoding="utf-8")
        for path, old in [("tests/test_slugify.py", "True"), ("README.md", "Lab"), ("src/notes.txt", "text"), ("src/new.py", "text")]:
            self.assertFalse(self.call("replace_text", path=path, old=old, new="oops")["ok"])
        self.assertEqual((self.root / "tests" / "test_slugify.py").read_text(), "assert True\n")

    def test_atomic_write_failure_preserves_file_and_removes_temp(self):
        source = self.root / "src" / "slugify.py"
        before = source.read_bytes()
        with patch("swe_agent.tools.os.replace", side_effect=OSError("injected failure")):
            result = self.call("replace_text", path="src/slugify.py", old="return text", new="return text.lower()")
        self.assertFalse(result["ok"])
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(list(source.parent.glob(".swe-edit-*")), [])

    def test_search_is_literal_and_bounded(self):
        (self.root / "src" / "notes.txt").write_text("literal a.*b\n" * 60, encoding="utf-8")
        result = self.call("search", query="a.*b")
        self.assertEqual(len(result["hits"]), 50)
        self.assertTrue(result["truncated"])
        self.assertEqual(self.call("search", query="a.+b")["hits"], [])
        self.assertFalse(self.call("search", query="")["ok"])

    def test_search_and_listing_skip_hidden_and_out_of_scope(self):
        (self.root / "private").mkdir()
        (self.root / "private" / "secret.txt").write_text("unique-secret", encoding="utf-8")
        (self.root / "src" / ".hidden").mkdir()
        (self.root / "src" / ".hidden" / "secret.py").write_text("unique-secret", encoding="utf-8")
        (self.root / "src" / "payload.bin").write_text("unique-secret", encoding="utf-8")
        self.assertEqual(self.call("search", query="unique-secret")["hits"], [])
        self.assertEqual(set(self.call("list_files")["files"]), {"README.md", "src/slugify.py", "tests/test_slugify.py"})

    def test_oversized_and_invalid_utf8_files(self):
        big = self.root / "src" / "big.py"
        big.write_bytes(b"x" * (128 * 1024 + 1))
        self.assertFalse(self.call("read_file", path="src/big.py", start_line=1, end_line=1)["ok"])
        invalid = self.root / "src" / "invalid.py"
        invalid.write_bytes(b"\xff")
        self.assertFalse(self.call("read_file", path="src/invalid.py", start_line=1, end_line=1)["ok"])
        self.assertNotIn("src/big.py", self.call("list_files")["files"])

    def test_rejects_symlink_without_following_it(self):
        link = self.root / "src" / "linked.py"
        try:
            link.symlink_to(self.root / "tests" / "test_slugify.py")
        except OSError as exc:
            self.skipTest(f"Symlinks unavailable on this host: {exc}")
        self.assertFalse(self.call("read_file", path="src/linked.py", start_line=1, end_line=1)["ok"])
        self.assertNotIn("src/linked.py", self.call("list_files")["files"])

    def test_hardlink_cannot_expose_or_edit_out_of_scope_content(self):
        private = self.root / "private.txt"
        private.write_text("private-authored-fixture", encoding="utf-8")
        linked = self.root / "src" / "linked.py"
        linked.hardlink_to(private)
        self.assertFalse(self.call("read_file", path="src/linked.py", start_line=1, end_line=1)["ok"])
        self.assertFalse(self.call("replace_text", path="src/linked.py", old="private", new="changed")["ok"])
        self.assertEqual(self.call("search", query="private-authored-fixture")["hits"], [])
        self.assertNotIn("src/linked.py", self.call("list_files")["files"])
        self.assertEqual(private.read_text(encoding="utf-8"), "private-authored-fixture")

    def test_reparse_directory_is_pruned_even_without_symlink_privilege(self):
        from swe_agent.tools import _is_link_or_reparse
        # Match the canonical root used by the tool, including when Windows
        # TEMP names the same directory through an 8.3 short-path alias.
        blocked = self.tools.root / "src" / "blocked"
        blocked.mkdir()
        (blocked / "secret.py").write_text("unique-secret", encoding="utf-8")
        def fake_reparse(path):
            return path == blocked or _is_link_or_reparse(path)
        with patch("swe_agent.tools._is_link_or_reparse", side_effect=fake_reparse):
            self.assertFalse(self.call("read_file", path="src/blocked/secret.py", start_line=1, end_line=1)["ok"])
            self.assertEqual(self.call("search", query="unique-secret")["hits"], [])
            self.assertNotIn("src/blocked/secret.py", self.call("list_files")["files"])

    def test_file_listing_and_read_output_are_bounded(self):
        for number in range(105):
            (self.root / "src" / f"file{number}.py").write_text("x", encoding="utf-8")
        result = self.call("list_files")
        self.assertEqual(len(result["files"]), 100)
        self.assertTrue(result["truncated"])
        (self.root / "src" / "long.py").write_text("x" * 30_000, encoding="utf-8")
        result = self.call("read_file", path="src/long.py", start_line=1, end_line=1)
        self.assertLessEqual(len(result["content"]), 24_000)
        self.assertTrue(result["truncated"])

    def test_test_delegation_and_finish_are_not_success_declarations(self):
        result = self.call("run_tests")
        self.assertEqual(result["workspace"], str(self.root.resolve()))
        finish = self.call("finish", summary="Request final verification.")
        self.assertTrue(finish["finish_requested"])
        self.assertNotIn("passed", finish)


if __name__ == "__main__":
    unittest.main()
