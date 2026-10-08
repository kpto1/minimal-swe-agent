"""Check the latest scripted replay report using only the Python standard library.

Usage: python scripts/verify_replay.py [runs_directory]
This checks a report's consistency; it does not execute tests or call a model.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys


def latest_report(runs_dir: Path) -> Path:
    """Ignore directories without reports, such as lessons/tools_demo output."""
    reports = [path for path in runs_dir.glob("*/report.json") if path.is_file()]
    if not reports:
        raise FileNotFoundError(f"No run report found under {runs_dir}. Run replay first.")
    # Use report write time; run names contain only second-resolution timestamps.
    return max(reports, key=lambda path: (path.stat().st_mtime_ns, path.parent.name))


def validate_report(report: object) -> list[str]:
    """Return actionable field-level failures without dumping logs or task text."""
    if not isinstance(report, dict):
        return ["report.json must contain a JSON object"]
    errors = []

    def expect(section: dict, key: str, expected: object, prefix: str = "") -> None:
        value = section.get(key)
        if type(value) is not type(expected) or value != expected:
            errors.append(f"{prefix}{key} must be {expected!r}")

    expect(report, "mode", "scripted_demo")
    expect(report, "status", "verified")
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        expect(report, key, 0)

    baseline = report.get("baseline")
    if not isinstance(baseline, dict):
        errors.append("baseline must contain the initial public test results")
    else:
        for key, value in {"ok": False, "status": "failed", "exit_code": 1,
                           "tests_run": 4, "failures": 2, "errors": 0,
                           "skipped": 0, "timed_out": False}.items():
            expect(baseline, key, value, "baseline.")
        if baseline.get("cleanup_warning"):
            errors.append("baseline container cleanup must be confirmed")

    verification = report.get("verification")
    if not isinstance(verification, dict):
        return errors + ["verification must contain the final test results"]
    expect(verification, "ok", True, "verification.")
    expect(verification, "workspace_unchanged_during_tests", True, "verification.")

    final_digest = report.get("final_digest")
    verified_digest = verification.get("verified_digest")
    initial_digest = report.get("initial_digest")
    if not isinstance(initial_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", initial_digest):
        errors.append("initial_digest must be a SHA-256 hex digest")
    if not isinstance(final_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", final_digest):
        errors.append("final_digest must be a SHA-256 hex digest")
    if initial_digest == final_digest:
        errors.append("scripted replay must change the initial workspace digest")
    if final_digest != verified_digest:
        errors.append("final_digest and verification.verified_digest must match")

    for name, count in (("public", 4), ("acceptance", 8)):
        result = verification.get(name)
        if not isinstance(result, dict):
            errors.append(f"verification.{name} must contain test results")
            continue
        expected_fields = {
            "ok": True, "status": "passed", "exit_code": 0,
            "tests_run": count, "failures": 0, "errors": 0,
            "skipped": 0, "timed_out": False,
        }
        for key, value in expected_fields.items():
            expect(result, key, value, f"verification.{name}.")
        if result.get("cleanup_warning"):
            errors.append(f"verification.{name} container cleanup must be confirmed")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "runs_directory", nargs="?", type=Path,
        default=Path(__file__).resolve().parents[1] / "runs",
        help="output root passed to replay --output-dir (default: repository runs/)",
    )
    args = parser.parse_args(argv)
    try:
        path = latest_report(args.runs_directory.resolve())
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"Replay verification failed: {exc}", file=sys.stderr)
        return 1

    print(f"Replay report: {path}")
    errors = validate_report(report)
    if errors:
        print("Replay verification failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print("PASS: mode=scripted_demo; status=verified; input/output/total tokens=0")
    print("PASS: baseline has 4 tests with 2 expected failures; replay changes the workspace")
    print("PASS: final and verified workspace digests match; workspace unchanged during tests")
    print("PASS: public 4/4; acceptance 8/8; no failures, errors, skips, or timeouts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
