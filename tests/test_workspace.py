"""Snapshot boundaries and portable, applicable text patches."""

from io import BytesIO
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from swe_agent.workspace import diff_text, immutable_unchanged, make_run, snapshot


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.root = self.base / "repo"
        (self.root / "src").mkdir(parents=True)
        self.source = self.root / "src" / "example.py"
        self.source.write_bytes(b"old\r\n")

    def test_snapshot_and_copy_preserve_bytes_and_ignore_hidden_cache(self):
        for name in (".private", "__pycache__"):
            directory = self.root / name
            directory.mkdir()
            (directory / "ignored.py").write_bytes(b"\xff")
        (self.root / "unsupported.bin").write_bytes(b"\xff")
        expected = {"src/example.py": "old\r\n"}
        self.assertEqual(snapshot(self.root), expected)
        _, workspace, original = make_run(self.root, self.base / "runs")
        self.assertEqual(original, expected)
        self.assertEqual((workspace / "src/example.py").read_bytes(), b"old\r\n")
        self.assertEqual(self.source.read_bytes(), b"old\r\n")

    def test_hardlink_is_rejected_before_a_run_is_created(self):
        outside = self.base / "outside.txt"
        outside.write_text("outside-authored-fixture", encoding="utf-8")
        (self.root / "src" / "linked.py").hardlink_to(outside)
        runs = self.base / "runs"
        with self.assertRaisesRegex(ValueError, "Links"):
            make_run(self.root, runs)
        self.assertFalse(runs.exists())
        self.assertEqual(outside.read_text(encoding="utf-8"), "outside-authored-fixture")

    def test_reparse_attributes_are_rejected_without_new_pathlib_helpers(self):
        blocked = self.root / "src" / "blocked"
        blocked.mkdir()
        (blocked / "secret.py").write_bytes(b"\xff")
        original_lstat = Path.lstat

        def marked_lstat(path):
            info = original_lstat(path)
            if path == blocked:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_nlink=1, st_file_attributes=0x400)
            return info

        with patch.object(Path, "lstat", marked_lstat):
            with self.assertRaisesRegex(ValueError, "Links"):
                snapshot(self.root)

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics")
    def test_real_junction_and_junction_root_are_rejected(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "secret.py").write_text("outside-authored-fixture", encoding="utf-8")
        junction = self.root / "src" / "junction"
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True, timeout=10, shell=False,
        )
        self.assertEqual(created.returncode, 0, created.stderr)
        # Python 3.11 has no Path.is_junction; the lstat check must suffice.
        with patch.object(Path, "is_junction", return_value=False, create=True):
            with self.assertRaisesRegex(ValueError, "Links"):
                snapshot(self.root)
            with self.assertRaisesRegex(ValueError, "root"):
                snapshot(junction)
            with self.assertRaisesRegex(ValueError, "root"):
                make_run(junction, self.base / "runs")

    def test_missing_root_and_walk_errors_cannot_return_empty_snapshot(self):
        with self.assertRaises(OSError):
            snapshot(self.base / "missing")

        def inaccessible(*args, onerror, **kwargs):
            onerror(PermissionError("unreadable directory"))
            return iter(())

        with patch("swe_agent.workspace.os.walk", side_effect=inaccessible):
            with self.assertRaises(PermissionError):
                snapshot(self.root)

    def test_file_growth_is_bounded_after_stat(self):
        class GrowingFile(BytesIO):
            requested = None

            def read(stream, size=-1):
                self.assertGreater(size, 0)
                GrowingFile.requested = size
                return super().read(size)

        with patch.object(Path, "open", return_value=GrowingFile(b"x" * 131073)):
            with self.assertRaisesRegex(ValueError, "size limit"):
                snapshot(self.root)
        self.assertEqual(GrowingFile.requested, 131073)

    def test_entry_limit_counts_empty_directories_and_unsupported_files(self):
        # Model os.walk's first batch to avoid creating thousands of fixtures.
        for directories, files in [(["empty"] * 2001, []), ([], ["ignored.bin"] * 2001)]:
            with self.subTest(kind="directories" if directories else "files"):
                with patch("swe_agent.workspace.os.walk", return_value=iter([
                    (str(self.root), list(directories), list(files)),
                ])), patch("swe_agent.workspace._is_link_or_reparse", return_value=False):
                    with self.assertRaisesRegex(ValueError, "entry limit"):
                        snapshot(self.root)

    def test_invalid_utf8_is_rejected(self):
        self.source.write_bytes(b"\xff")
        with self.assertRaises(UnicodeError):
            snapshot(self.root)

    def test_diff_marks_unterminated_lines_for_git_apply(self):
        self.assertEqual(
            diff_text({"src/example.py": "old\n"}, {"src/example.py": "new"}),
            "--- a/src/example.py\n+++ b/src/example.py\n@@ -1 +1 @@\n"
            "-old\n+new\n\\ No newline at end of file\n",
        )
        both = diff_text({"src/example.py": "old"}, {"src/example.py": "new"})
        self.assertEqual(both.count("\\ No newline at end of file\n"), 2)
        self.assertIn("-old\n\\ No newline at end of file\n+new\n", both)

    def test_diff_preserves_unicode_line_characters_and_crlf(self):
        change = diff_text({"src/example.py": "a\u2028b\r\n"}, {"src/example.py": "c\u2028d\r\n"})
        self.assertIn("@@ -1 +1 @@\n-a\u2028b\r\n+c\u2028d\r\n", change)
        self.assertNotIn("No newline", change)

    def test_readonly_changes_and_new_source_files_fail_immutable_check(self):
        before = {"src/example.py": "old\n", "tests/test_example.py": "test\n", "README.md": "readme\n"}
        self.assertTrue(immutable_unchanged(before, {**before, "src/example.py": "new\n"}))
        for name in ("tests/test_example.py", "README.md", "src/new.py"):
            with self.subTest(path=name):
                self.assertFalse(immutable_unchanged(before, {**before, name: "changed\n"}))
        self.assertFalse(immutable_unchanged(before, {name: text for name, text in before.items() if name != "README.md"}))


if __name__ == "__main__":
    unittest.main()
