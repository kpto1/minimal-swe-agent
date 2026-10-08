"""Trusted entry point. Invoked with python -I -B -S inside Docker only."""

# Load the test machinery before adding repository code to the import path.
import argparse
import json
from pathlib import Path
import sys
import traceback
import unittest


RESULT_PREFIX = "SWE_AGENT_RESULT "


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--tests", required=True)
    args = parser.parse_args()
    report = {"status": "environment_error", "tests_run": 0, "failures": 0, "errors": 0, "skipped": 0}
    exit_code = 2
    try:
        workspace = Path(args.workspace).resolve()
        tests = Path(args.tests).resolve()
        if not workspace.is_dir() or not tests.is_dir():
            raise ValueError("Workspace and selected test directory must exist.")
        sys.path.insert(0, str(workspace / "src"))
        sys.path.insert(1, str(workspace))
        suite = unittest.TestLoader().discover(str(tests), pattern="test_*.py", top_level_dir=str(tests))
        result = unittest.TextTestRunner(verbosity=2, stream=sys.stderr).run(suite)
        report.update({
            "tests_run": result.testsRun,
            "failures": len(result.failures) + len(result.unexpectedSuccesses),
            "errors": len(result.errors),
            # Expected failures also do not prove acceptance in this tutorial.
            "skipped": len(result.skipped) + len(result.expectedFailures),
        })
        passed = result.wasSuccessful() and result.testsRun > 0 and report["skipped"] == 0
        report["status"] = "passed" if passed else "failed"
        exit_code = 0 if passed else 1
    except BaseException as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        traceback.print_exc(file=sys.stderr)
    finally:
        print("\n" + RESULT_PREFIX + json.dumps(report, ensure_ascii=True), flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
