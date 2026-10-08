"""Copies and snapshots: the original example is never edited by the agent."""

from __future__ import annotations

import difflib
import hashlib
from io import StringIO
import json
import os
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .tools import MAX_FILE_BYTES, _is_link_or_reparse


def snapshot(root: Path) -> dict[str, str]:
    """Small teaching repositories only: UTF-8 text, no links or hidden files."""
    root = Path(root).absolute()
    if _is_link_or_reparse(root) or not root.is_dir():
        raise ValueError("Snapshot root must be a real directory, not a link/junction.")
    root = root.resolve(strict=True)
    result = {}
    total_bytes = 0
    entries_seen = 0

    def fail_walk(error: OSError) -> None:
        raise error

    # Prune before descending: older Python versions treat Windows junctions
    # as directories even with followlinks=False. Use the tool's lstat check.
    for directory, directories, files in os.walk(root, followlinks=False, onerror=fail_walk):
        parent = Path(directory)
        safe_directories = []
        for name in sorted(directories):
            entries_seen += 1
            if entries_seen > 2000:
                raise ValueError("Teaching repository entry limit exceeded")
            path = parent / name
            if _is_link_or_reparse(path):
                raise ValueError(f"Links are not supported: {path.relative_to(root)}")
            if not name.startswith(".") and name != "__pycache__":
                safe_directories.append(name)
        directories[:] = safe_directories
        for name in sorted(files):
            entries_seen += 1
            if entries_seen > 2000:
                raise ValueError("Teaching repository entry limit exceeded")
            path = parent / name
            rel = path.relative_to(root)
            if _is_link_or_reparse(path):
                raise ValueError(f"Links are not supported: {rel}")
            if name.startswith(".") or path.suffix not in {".py", ".md", ".txt"}:
                continue
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"Only regular text files are supported: {rel}")
            if len(result) >= 500 or info.st_size > MAX_FILE_BYTES:
                raise ValueError("Teaching repository size limit exceeded")
            with path.open("rb") as handle:
                data = handle.read(MAX_FILE_BYTES + 1)
            if len(data) > MAX_FILE_BYTES:
                raise ValueError("Teaching repository size limit exceeded")
            total_bytes += len(data)
            if total_bytes > 2_000_000:
                raise ValueError("Teaching repository total size limit exceeded")
            result[rel.as_posix()] = data.decode("utf-8")
    return result


def digest(files: dict[str, str]) -> str:
    payload = json.dumps(files, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def make_run(source: Path, runs_dir: Path) -> tuple[Path, Path, dict[str, str]]:
    original = snapshot(source)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = runs_dir.resolve() / f"{stamp}-{uuid.uuid4().hex[:8]}"
    workspace = run_dir / "workspace"
    workspace.mkdir(parents=True, exist_ok=False)
    for name, content in original.items():
        target = workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))
    return run_dir, workspace, original


def diff_text(before: dict[str, str], after: dict[str, str]) -> str:
    chunks = []
    for name in sorted(before.keys() | after.keys()):
        if before.get(name) == after.get(name):
            continue
        for line in difflib.unified_diff(
            StringIO(before.get(name, "")).readlines(),
            StringIO(after.get(name, "")).readlines(),
            fromfile=f"a/{name}" if name in before else "/dev/null",
            tofile=f"b/{name}" if name in after else "/dev/null",
        ):
            chunks.append(line)
            if not line.endswith("\n"):
                chunks.append("\n\\ No newline at end of file\n")
    return "".join(chunks)


def immutable_unchanged(before: dict[str, str], after: dict[str, str]) -> bool:
    for name in before.keys() | after.keys():
        editable = name.startswith("src/") and name.endswith(".py") and name in before
        if not editable and before.get(name) != after.get(name):
            return False
    return True
