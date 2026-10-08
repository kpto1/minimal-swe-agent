"""Execute only the authored demo and a predetermined correction on the host.

These checks validate the exercise fixtures, not Docker isolation or AI ability.
Never use this helper to execute a real model's output on the host.
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from swe_agent.models import ScriptedModel
from swe_agent.tools import WorkspaceTools
from swe_agent.workspace import make_run


ROOT = Path(__file__).resolve().parents[1]


class ExampleFixtureTests(unittest.TestCase):
    def invoke_trusted_fixture(self, workspace, tests):
        result = subprocess.run([
            sys.executable, "-I", "-B", "-S", "-X", "utf8", str(ROOT / "harness/test_driver.py"),
            "--workspace", str(workspace), "--tests", str(tests),
        ], capture_output=True, text=True, encoding="utf-8", timeout=10, shell=False)
        lines = [line for line in result.stdout.splitlines() if line.startswith("SWE_AGENT_RESULT ")]
        self.assertEqual(len(lines), 1, result.stderr)
        return result.returncode, json.loads(lines[0].split(" ", 1)[1])

    def test_buggy_fixture_fails_and_authored_reference_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, workspace, _ = make_run(ROOT / "examples/buggy_repo", Path(tmp))
            code, baseline = self.invoke_trusted_fixture(workspace, workspace / "tests")
            self.assertEqual(code, 1)
            self.assertEqual(baseline["tests_run"], 4)
            self.assertEqual(baseline["failures"], 2)
            code, before_acceptance = self.invoke_trusted_fixture(workspace, ROOT / "acceptance")
            self.assertEqual(code, 1)
            self.assertEqual(before_acceptance["tests_run"], 8)
            self.assertEqual(before_acceptance["failures"], 6)
            name, args = ScriptedModel().actions[4]
            self.assertTrue(WorkspaceTools(workspace, sandbox=None).execute(name, args)["ok"])
            code, public = self.invoke_trusted_fixture(workspace, workspace / "tests")
            self.assertEqual((code, public["status"]), (0, "passed"))
            code, acceptance = self.invoke_trusted_fixture(workspace, ROOT / "acceptance")
            self.assertEqual((code, acceptance["status"]), (0, "passed"))


if __name__ == "__main__":
    unittest.main()
