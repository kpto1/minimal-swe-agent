"""Copies and snapshots: the original example is never edited by the agent."""

from __future__ import annotations

import difflib
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path


def snapshot(root: Path) -> dict[str, str]:
    """Small teaching repositories only: UTF-8 text, no links or hidden files."""
    result = {}
    total_bytes = 0
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError(f"Links are not supported: {rel}")
        if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
            continue
        if not path.is_file():
            continue
        if path.suffix not in {".py", ".md", ".txt"}:
            continue
        if len(result) >= 500 or path.stat().st_size > 131072:
            raise ValueError("Teaching repository size limit exceeded")
        data = path.read_bytes()
        total_bytes += len(data)
        if total_bytes > 2_000_000:
            raise ValueError("Teaching repository total size limit exceeded")
        result[rel.as_posix()] = data.decode("utf-8")
    return result


def digest(files: dict[str, str]) -> str:
    payload = json.dumps(files, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def make_run(source: Path, runs_dir: Path) -> tuple[Path, Path, dict[str, str]]:
    original = snapshot(source.resolve())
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
        chunks.extend(difflib.unified_diff(
            before.get(name, "").splitlines(keepends=True),
            after.get(name, "").splitlines(keepends=True),
            fromfile=f"a/{name}" if name in before else "/dev/null",
            tofile=f"b/{name}" if name in after else "/dev/null",
        ))
    return "".join(chunks)


def immutable_unchanged(before: dict[str, str], after: dict[str, str]) -> bool:
    for name in before.keys() | after.keys():
        editable = name.startswith("src/") and name.endswith(".py") and name in before
        if not editable and before.get(name) != after.get(name):
            return False
    return True
