"""The Docker client is mocked; no image or container is needed for these tests."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from swe_agent.sandbox import DockerSandbox, MAX_LOG_BYTES, RESULT_PREFIX


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo with spaces"
        self.repo.mkdir()
        self.acceptance = self.root / "independent-tests"
        self.acceptance.mkdir()
        self.sandbox = DockerSandbox(output_dir=self.root / "logs")

    def run_mock(self, report=None, exit_code=0, content=b"", polls=None):
        process = Mock()
        process.returncode = exit_code
        process.poll.side_effect = polls
        if polls is None:
            process.poll.return_value = exit_code

        def start(command, **kwargs):
            self.last_command = command
            self.last_kwargs = kwargs
            kwargs["stdout"].write(content)
            if report is not None:
                kwargs["stdout"].write((RESULT_PREFIX + json.dumps(report) + "\n").encode())
            kwargs["stdout"].flush()
            return process

        with patch("swe_agent.sandbox.subprocess.Popen", side_effect=start), patch.object(self.sandbox, "_remove_container", return_value=True) as remove:
            result = self.sandbox.run_tests(self.repo)
        return result, process, remove

    def test_restricted_flags_and_separate_acceptance_discovery(self):
        command = self.sandbox._command(self.repo, self.acceptance, "known-container")
        for flag, value in [
            ("--pull", "never"), ("--network", "none"), ("--user", "65534:65534"),
            ("--cap-drop", "ALL"), ("--security-opt", "no-new-privileges"),
            ("--cpus", "1"), ("--memory", "256m"), ("--pids-limit", "64"),
            ("--log-driver", "none"), ("--entrypoint", "python"),
        ]:
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertIn("--read-only", command)
        self.assertIn("--tmpfs", command)
        self.assertEqual(command[-2:], ["--tests", "/acceptance"])
        self.assertTrue(all(item.endswith(",readonly") for item in command if item.startswith("type=bind,")))
        self.assertEqual(command[command.index("python:3.12-slim") + 1:][:3], ["-I", "-B", "-S"])
        self.assertNotIn("--env", command)
        self.assertNotIn("-v", command)

    def test_success_preserves_logs_and_excludes_api_key(self):
        with patch.dict("os.environ", {"OPENAI_API_KEY": "never-forward-this"}):
            result, _, remove = self.run_mock({"status": "passed", "tests_run": 2, "failures": 0, "errors": 0, "skipped": 0})
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "passed")
        self.assertTrue(Path(result["log_path"]).is_file())
        self.assertFalse(self.last_kwargs["shell"])
        self.assertNotIn("OPENAI_API_KEY", self.last_kwargs["env"])
        remove.assert_called_once()

    def test_zero_tests_skips_and_nonzero_exit_cannot_pass(self):
        for count, skipped, code in [(0, 0, 0), (2, 1, 0), (2, 0, 1)]:
            with self.subTest(count=count, skipped=skipped, code=code):
                result, _, _ = self.run_mock({"status": "passed", "tests_run": count, "failures": 0, "errors": 0, "skipped": skipped}, exit_code=code)
                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], "failed")

    def test_missing_or_malformed_report_is_environment_error(self):
        for report in (None, {"status": "passed", "tests_run": True}, {"status": "passed", "tests_run": -1}):
            with self.subTest(report=report):
                result, _, _ = self.run_mock(report)
                self.assertEqual(result["status"], "environment_error")

    def test_timeout_cleans_specific_container_and_kills_client(self):
        with patch("swe_agent.sandbox.time.monotonic", side_effect=[100, 131]):
            result, process, remove = self.run_mock(polls=[None, None, 1])
        self.assertEqual(result["status"], "timeout")
        self.assertTrue(result["timed_out"])
        process.kill.assert_called_once()
        name = self.last_command[self.last_command.index("--name") + 1]
        self.assertTrue(name.startswith("swe-agent-"))
        self.assertTrue(all(call.args == (name,) for call in remove.call_args_list))

    def test_output_limit_stops_process_without_loading_full_log(self):
        result, process, _ = self.run_mock(content=b"x" * (MAX_LOG_BYTES + 1), polls=[None, None, 1])
        self.assertEqual(result["reason"], "output_limit")
        self.assertEqual(result["status"], "environment_error")
        self.assertLess(len(result["stdout"]), 13_000)
        self.assertGreater(Path(result["log_path"]).stat().st_size, MAX_LOG_BYTES)
        process.kill.assert_called_once()

    def test_comma_path_is_rejected_before_docker(self):
        bad = self.root / "repo,comma"
        bad.mkdir()
        with patch("swe_agent.sandbox.subprocess.Popen") as spawn:
            result = self.sandbox.run_tests(bad)
        self.assertIn("comma", result["stderr"])
        spawn.assert_not_called()

    def test_docker_launch_failure_is_reported(self):
        with patch("swe_agent.sandbox.subprocess.Popen", side_effect=FileNotFoundError("docker missing")):
            result = self.sandbox.run_tests(self.repo)
        self.assertEqual(result["status"], "environment_error")
        self.assertIn("docker missing", result["stderr"])

    def test_check_identifies_daemon_and_image_failures(self):
        with patch("swe_agent.sandbox.shutil.which", return_value="docker"), patch("swe_agent.sandbox.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, "", "daemon unavailable")
            self.assertIn("Start Docker Desktop", self.sandbox.check()["error"])
            run.side_effect = [subprocess.CompletedProcess([], 0, "version", ""), subprocess.CompletedProcess([], 1, "", "missing")]
            self.assertIn("not installed", self.sandbox.check()["error"])
            self.assertEqual(run.call_args.kwargs["timeout"], 10)


class TrustedHarnessTests(unittest.TestCase):
    """Only run tiny, explicitly authored fixtures, never a downloaded repo."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / "repo"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "tests").mkdir()
        self.acceptance = Path(self.temp.name) / "acceptance"
        self.acceptance.mkdir()

    def run_driver(self, selected):
        driver = Path(__file__).resolve().parents[1] / "harness" / "test_driver.py"
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", str(driver),
             "--workspace", str(self.repo), "--tests", str(selected)],
            capture_output=True, text=True, timeout=10, shell=False,
        )
        lines = [line[len(RESULT_PREFIX):] for line in result.stdout.splitlines() if line.startswith(RESULT_PREFIX)]
        self.assertEqual(len(lines), 1, result.stderr)
        return result, json.loads(lines[0])

    def test_src_import_and_acceptance_do_not_run_public_tests(self):
        (self.repo / "src" / "safe_math.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (self.repo / "tests" / "test_public.py").write_text(
            "import unittest\nclass Public(unittest.TestCase):\n    def test_public(self):\n        self.fail('public fixture must not run during acceptance')\n", encoding="utf-8",
        )
        (self.acceptance / "test_acceptance.py").write_text(
            "import unittest\nfrom safe_math import add\nclass Acceptance(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n", encoding="utf-8",
        )
        result, report = self.run_driver(self.acceptance)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["tests_run"], 1)
        result, report = self.run_driver(self.repo / "tests")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["failures"], 1)

    def test_empty_suite_does_not_pass(self):
        result, report = self.run_driver(self.repo / "tests")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["tests_run"], 0)

    def test_skipped_test_does_not_pass(self):
        (self.repo / "tests" / "test_skip.py").write_text(
            "import unittest\nclass Skipped(unittest.TestCase):\n    @unittest.skip('fixture')\n    def test_skipped(self):\n        pass\n", encoding="utf-8",
        )
        result, report = self.run_driver(self.repo / "tests")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["skipped"], 1)


if __name__ == "__main__":
    unittest.main()
