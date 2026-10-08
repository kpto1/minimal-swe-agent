"""Small, bounded repository tools for the SWE agent teaching lab.

These checks constrain file tools. They do NOT sandbox arbitrary Python code;
the injected sandbox is responsible for isolating test execution.
"""

from __future__ import annotations

import ntpath
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile
from typing import Any


MAX_FILE_BYTES = 128 * 1024
MAX_FILES = 100
MAX_OUTPUT_CHARS = 24_000
MAX_SEARCH_HITS = 50
MAX_READ_LINES = 200


def _schema(name: str, description: str, properties: dict) -> dict:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


TOOL_SCHEMAS = [
    _schema("list_files", "List readable repository files (at most 100).", {}),
    _schema("read_file", "Read an inclusive, one-based window of at most 200 lines.", {
        "path": {"type": "string", "description": "POSIX repository-relative path."},
        "start_line": {"type": "integer", "minimum": 1},
        "end_line": {"type": "integer", "minimum": 1},
    }),
    _schema("search", "Search readable text files for a literal, case-sensitive string; at most 50 hits.", {
        "query": {"type": "string"},
    }),
    _schema("replace_text", "Replace exactly one occurrence in an existing src/*.py file. Use the file's reported newline sequence for multiline matches. Other paths cannot be edited.", {
        "path": {"type": "string"},
        "old": {"type": "string", "description": "Exact, non-empty existing text, including whitespace."},
        "new": {"type": "string"},
    }),
    _schema("run_tests", "Run the repository test suite in the configured sandbox.", {}),
    _schema("finish", "Request independent final verification. This tool does not declare success.", {
        "summary": {"type": "string", "description": "Describe the change and verification evidence."},
    }),
]


class ToolError(ValueError):
    """Expected, model-readable tool failure."""


def _is_link_or_reparse(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or (
        stat.S_ISREG(info.st_mode) and info.st_nlink > 1
    ) or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


class WorkspaceTools:
    """Expose only the lab's source, tests, and root README to the model."""

    def __init__(self, root: Path, sandbox: Any):
        candidate = Path(root).absolute()
        if _is_link_or_reparse(candidate) or not candidate.is_dir():
            raise ToolError("Workspace root must be a real directory, not a link/junction.")
        self.root = candidate.resolve(strict=True)
        self.sandbox = sandbox

    def execute(self, name: str, args: dict) -> dict:
        """Validate arguments again at execution time; schemas alone are insufficient."""
        try:
            signatures = {
                "list_files": {},
                "read_file": {"path": str, "start_line": int, "end_line": int},
                "search": {"query": str},
                "replace_text": {"path": str, "old": str, "new": str},
                "run_tests": {},
                "finish": {"summary": str},
            }
            if type(name) is not str or name not in signatures:
                raise ToolError("Unknown tool name.")
            expected = signatures[name]
            if type(args) is not dict or set(args) != set(expected):
                raise ToolError(f"Expected exactly these arguments: {', '.join(expected) or '(none)' }.")
            for key, value_type in expected.items():
                if type(args[key]) is not value_type:
                    raise ToolError(f"{key} must be {value_type.__name__} (booleans are not integers).")
            return getattr(self, name)(**args)
        except (ToolError, OSError, UnicodeError) as exc:
            return {"ok": False, "error": str(exc)[:1000]}

    def _resolve_file(self, path: str, *, write: bool = False) -> Path:
        if not path or not path.strip() or "\\" in path or "\x00" in path:
            raise ToolError("Use a non-empty POSIX repository-relative path without backslashes.")
        pieces = path.split("/")
        if ntpath.splitdrive(path)[0] or PurePosixPath(path).is_absolute():
            raise ToolError("Absolute and drive paths are forbidden.")
        if any(not piece or piece.startswith(".") or ":" in piece for piece in pieces):
            raise ToolError("Empty, hidden, '.', '..', and colon path components are forbidden.")
        allowed_read = path == "README.md" or (
            len(pieces) >= 2 and pieces[0] in {"src", "tests"}
            and PurePosixPath(path).suffix.lower() in {".py", ".md", ".txt"}
        )
        if not allowed_read:
            raise ToolError("Readable files are README.md and .py/.md/.txt under src/ or tests/.")
        if write and not (len(pieces) >= 2 and pieces[0] == "src" and PurePosixPath(path).suffix == ".py"):
            raise ToolError("Edits are limited to existing .py files under src/.")
        current = self.root
        for piece in pieces:
            current = current / piece
            if _is_link_or_reparse(current):
                raise ToolError("Symbolic links, hard links, junctions, and reparse points are forbidden.")
        resolved = current.resolve(strict=True)
        if not resolved.is_relative_to(self.root) or not resolved.is_file():
            raise ToolError("Path must be an existing regular file inside the workspace.")
        if not stat.S_ISREG(resolved.stat().st_mode):
            raise ToolError("Only regular files are readable.")
        if resolved.stat().st_size > MAX_FILE_BYTES:
            raise ToolError(f"File exceeds the {MAX_FILE_BYTES}-byte limit.")
        return resolved

    def _read(self, path: str, *, write: bool = False) -> tuple[Path, str, bytes]:
        resolved = self._resolve_file(path, write=write)
        # Binary I/O prevents Python's universal-newline conversion of CRLF files.
        with resolved.open("rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise ToolError("File grew beyond the size limit.")
        return resolved, raw.decode("utf-8"), raw

    def _files(self) -> tuple[list[str], bool]:
        found: list[str] = []
        entries_seen = 0
        directories_seen = 0
        try:
            self._resolve_file("README.md")
            found.append("README.md")
        except (ToolError, OSError):
            pass
        for top in ("src", "tests"):
            base = self.root / top
            if not base.exists() or _is_link_or_reparse(base) or not base.is_dir():
                continue
            for directory, directories, files in os.walk(base, followlinks=False):
                directories_seen += 1
                if directories_seen > 200:
                    return found[:MAX_FILES], True
                safe_directories = []
                for name in sorted(directories):
                    entries_seen += 1
                    if entries_seen > 2000:
                        return found[:MAX_FILES], True
                    if name.startswith(".") or ":" in name or "\\" in name:
                        continue
                    child = Path(directory) / name
                    try:
                        if not _is_link_or_reparse(child) and child.resolve().is_relative_to(self.root):
                            safe_directories.append(name)
                    except OSError:
                        continue
                directories[:] = safe_directories
                for name in sorted(files):
                    entries_seen += 1
                    if entries_seen > 2000:
                        return found[:MAX_FILES], True
                    relative = (Path(directory) / name).relative_to(self.root).as_posix()
                    try:
                        self._resolve_file(relative)
                    except (ToolError, OSError):
                        continue
                    found.append(relative)
                    if len(found) > MAX_FILES or sum(map(len, found)) > MAX_OUTPUT_CHARS:
                        return found[:-1], True
        return found, False

    def list_files(self) -> dict:
        files, truncated = self._files()
        return {"ok": True, "files": files, "truncated": truncated}

    def read_file(self, path: str, start_line: int, end_line: int) -> dict:
        if start_line < 1 or end_line < start_line or end_line - start_line + 1 > MAX_READ_LINES:
            raise ToolError("Use an inclusive one-based window of 1 to 200 lines.")
        _, content, _ = self._read(path)
        lines = content.splitlines()
        if (lines and start_line > len(lines)) or (not lines and start_line != 1):
            raise ToolError(f"start_line exceeds the file's {len(lines)} lines.")
        numbered = "\n".join(f"{number}: {line}" for number, line in enumerate(
            lines[start_line - 1:end_line], start=start_line
        ))
        return {
            "ok": True,
            "path": path,
            "start_line": start_line,
            "end_line": min(end_line, len(lines)),
            "total_lines": len(lines),
            "newline": "\r\n" if "\r\n" in content and "\n" not in content.replace("\r\n", "") else "\n",
            "content": numbered[:MAX_OUTPUT_CHARS],
            "truncated": len(numbered) > MAX_OUTPUT_CHARS,
        }

    def search(self, query: str) -> dict:
        if not query or len(query) > 500 or "\n" in query or "\r" in query:
            raise ToolError("query must contain 1 to 500 characters on a single line.")
        files, truncated = self._files()
        hits = []
        output_size = 0
        skipped = 0
        for path in files:
            try:
                _, content, _ = self._read(path)
            except (ToolError, OSError, UnicodeError):
                skipped += 1
                continue
            for number, line in enumerate(content.splitlines(), start=1):
                location = line.find(query)
                if location < 0:
                    continue
                start = max(0, location - 120)
                excerpt = line[start:start + 500]
                hit_size = len(path) + len(excerpt) + 80
                if len(hits) >= MAX_SEARCH_HITS or output_size + hit_size > MAX_OUTPUT_CHARS:
                    return {"ok": True, "hits": hits, "truncated": True, "skipped_files": skipped}
                hits.append({"path": path, "line": number, "text": excerpt})
                output_size += hit_size
        return {"ok": True, "hits": hits, "truncated": truncated, "skipped_files": skipped}

    def replace_text(self, path: str, old: str, new: str) -> dict:
        if not old:
            raise ToolError("old must not be empty.")
        if len(old) > MAX_FILE_BYTES or len(new) > MAX_FILE_BYTES:
            raise ToolError("Replacement arguments exceed the file size limit.")
        resolved, content, original = self._read(path, write=True)
        first = content.find(old)
        # Check overlapping occurrences too: "aa" is ambiguous in "aaa".
        if first < 0 or content.find(old, first + 1) >= 0:
            occurrences = "zero" if first < 0 else "multiple"
            raise ToolError(f"Expected one exact occurrence of old; found {occurrences}. File was not changed.")
        updated = content.replace(old, new, 1).encode("utf-8")
        if len(updated) > MAX_FILE_BYTES:
            raise ToolError("Replacement would exceed the file size limit.")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="wb", prefix=".swe-edit-", suffix=".tmp", dir=resolved.parent, delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(updated)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, stat.S_IMODE(resolved.stat().st_mode))
            # Check again immediately before committing the replacement.
            checked, _, latest = self._read(path, write=True)
            if checked != resolved or latest != original:
                raise ToolError("File changed during the edit; replacement cancelled.")
            os.replace(temporary, resolved)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return {"ok": True, "path": path, "replacements": 1, "bytes": len(updated)}

    def run_tests(self) -> dict:
        result = self.sandbox.run_tests(self.root)
        if type(result) is not dict:
            raise ToolError("Sandbox returned an invalid test result.")
        return result

    def finish(self, summary: str) -> dict:
        if not summary.strip() or len(summary) > 4000:
            raise ToolError("summary must contain 1 to 4000 characters.")
        return {"ok": True, "finish_requested": True, "summary": summary}
