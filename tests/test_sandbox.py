"""Docker lifecycle, trusted harness, and replay report regression checks."""

import copy
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from swe_agent.sandbox import DockerSandbox, MAX_LOG_BYTES, RESULT_PREFIX
from scripts.verify_replay import latest_report, main as verify_replay, validate_report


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

    def run_mock(self, report=None, exit_code=0, content=b"", polls=None,
                 cleanup_ok=True, kill_error=None, late_output=b""):
        process = Mock()
        process.returncode = exit_code
        process.kill.side_effect = kill_error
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

        def wait(**kwargs):
            if late_output:
                with Path(self.last_kwargs["stdout"].name).open("ab") as stream:
                    stream.write(late_output)

        process.wait.side_effect = wait
        with patch("swe_agent.sandbox.subprocess.Popen", side_effect=start), patch.object(self.sandbox, "_remove_container", return_value=cleanup_ok) as remove:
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

    def test_duplicate_report_outside_output_tail_cannot_pass(self):
        report = {"status": "passed", "tests_run": 2, "failures": 0, "errors": 0, "skipped": 0}
        earlier = (RESULT_PREFIX + json.dumps(report) + "\n").encode() + b"x" * 60_000 + b"\n"
        result, _, _ = self.run_mock(report, content=earlier)
        self.assertEqual(result["status"], "environment_error")
        self.assertIn("Expected one test-driver report", result["stderr"])

    def test_long_ordinary_output_retains_one_valid_report(self):
        result, _, _ = self.run_mock(
            {"status": "passed", "tests_run": 2, "failures": 0, "errors": 0, "skipped": 0},
            content=b"x" * 60_000 + b"\n",
        )
        self.assertTrue(result["ok"])
        self.assertLess(len(result["stdout"]), 13_000)

    def test_unknown_report_status_is_an_environment_error(self):
        for status in ("unknown", None, [], {}):
            with self.subTest(status=status):
                result, _, _ = self.run_mock({"status": status, "tests_run": 2, "failures": 0, "errors": 0, "skipped": 0})
                self.assertEqual(result["status"], "environment_error")

    def test_abnormal_docker_exit_is_an_environment_error(self):
        for code in (2, 125, 126, 127, 137):
            with self.subTest(code=code):
                result, _, _ = self.run_mock(
                    {"status": "passed", "tests_run": 2, "failures": 0, "errors": 0, "skipped": 0}, exit_code=code,
                )
                self.assertEqual(result["status"], "environment_error")

    def test_nonfinite_timeout_is_rejected(self):
        for timeout in (float("nan"), float("inf"), float("-inf"), 0, -1, True, "30"):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                DockerSandbox(timeout=timeout)

    def test_cleanup_failure_cannot_report_passed(self):
        result, _, _ = self.run_mock(
            {"status": "passed", "tests_run": 2, "failures": 0, "errors": 0, "skipped": 0}, cleanup_ok=False,
        )
        self.assertEqual(result["status"], "environment_error")
        self.assertEqual(result["reason"], "cleanup_failed")
        self.assertIn("cleanup_warning", result)

    def test_timeout_cleans_specific_container_and_kills_client(self):
        with patch("swe_agent.sandbox.time.monotonic", side_effect=[100, 131]):
            result, process, remove = self.run_mock(polls=[None, None, 1])
        self.assertEqual(result["status"], "timeout")
        self.assertTrue(result["timed_out"])
        process.kill.assert_called_once()
        name = self.last_command[self.last_command.index("--name") + 1]
        self.assertTrue(name.startswith("swe-agent-"))
        self.assertTrue(all(call.args == (name,) for call in remove.call_args_list))

    def test_client_kill_error_still_attempts_final_container_cleanup(self):
        with patch("swe_agent.sandbox.time.monotonic", side_effect=[100, 131]):
            result, _, remove = self.run_mock(polls=[None, None], kill_error=OSError("kill unavailable"))
        self.assertEqual(result["status"], "timeout")
        self.assertIn("Docker client cleanup failed", result["stderr"])
        self.assertEqual(remove.call_count, 2)

    def test_client_exit_during_kill_is_tolerated(self):
        with patch("swe_agent.sandbox.time.monotonic", side_effect=[100, 131]):
            result, process, remove = self.run_mock(polls=[None, None], kill_error=ProcessLookupError())
        self.assertEqual(result["status"], "timeout")
        process.wait.assert_called_once()
        self.assertEqual(remove.call_count, 2)

    def test_interrupt_removes_container_before_propagating(self):
        process = Mock()
        process.poll.side_effect = [KeyboardInterrupt(), None]
        with patch("swe_agent.sandbox.subprocess.Popen", return_value=process), patch.object(self.sandbox, "_remove_container", return_value=True) as remove:
            with self.assertRaises(KeyboardInterrupt):
                self.sandbox.run_tests(self.repo)
        process.kill.assert_called_once()
        remove.assert_called_once()

    def test_output_limit_stops_process_without_loading_full_log(self):
        result, process, _ = self.run_mock(content=b"x" * (MAX_LOG_BYTES + 1), polls=[None, None, 1])
        self.assertEqual(result["reason"], "output_limit")
        self.assertEqual(result["status"], "environment_error")
        self.assertLess(len(result["stdout"]), 13_000)
        self.assertGreater(Path(result["log_path"]).stat().st_size, MAX_LOG_BYTES)
        process.kill.assert_called_once()

    def test_output_written_after_last_poll_cannot_bypass_limit(self):
        result, _, _ = self.run_mock(
            {"status": "passed", "tests_run": 2, "failures": 0, "errors": 0, "skipped": 0},
            late_output=b"x" * (MAX_LOG_BYTES + 1),
        )
        self.assertEqual(result["status"], "environment_error")
        self.assertEqual(result["reason"], "output_limit")

    def test_remove_container_only_accepts_success_or_missing_container(self):
        for code, stderr, expected in ((0, "", True), (1, "No such container: one", True),
                                      (1, "daemon disconnected", False)):
            with self.subTest(stderr=stderr), patch("swe_agent.sandbox.subprocess.run", return_value=subprocess.CompletedProcess([], code, "", stderr)) as run:
                self.assertEqual(self.sandbox._remove_container("swe-agent-one"), expected)
                self.assertEqual(run.call_args.args[0], ["docker", "rm", "-f", "swe-agent-one"])
                self.assertFalse(run.call_args.kwargs["shell"])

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
            [sys.executable, "-I", "-B", "-S", "-X", "utf8", str(driver),
             "--workspace", str(self.repo), "--tests", str(selected)],
            capture_output=True, text=True, encoding="utf-8", timeout=10, shell=False,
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

    def test_expected_failure_and_unexpected_success_do_not_pass(self):
        target = self.repo / "tests" / "test_expected.py"
        for body, failure_count, skipped_count in (("self.fail('expected')", 0, 1), ("pass", 1, 0)):
            with self.subTest(body=body):
                target.write_text(
                    "import unittest\nclass Expected(unittest.TestCase):\n    @unittest.expectedFailure\n"
                    f"    def test_case(self):\n        {body}\n", encoding="utf-8",
                )
                result, report = self.run_driver(self.repo / "tests")
                self.assertEqual(result.returncode, 1)
                self.assertEqual(report["status"], "failed")
                self.assertEqual(report["failures"], failure_count)
                self.assertEqual(report["skipped"], skipped_count)

    def test_standard_library_is_loaded_before_source_and_unicode_errors_are_readable(self):
        (self.repo / "src" / "unittest.py").write_text("raise RuntimeError('shadowed unittest')\n", encoding="utf-8")
        (self.repo / "tests" / "test_unicode.py").write_text(
            "import unittest\nclass Unicode(unittest.TestCase):\n    def test_failure(self):\n        self.fail('中文错误')\n",
            encoding="utf-8",
        )
        result, report = self.run_driver(self.repo / "tests")
        self.assertEqual(report["failures"], 1)
        self.assertIn("中文错误", result.stderr)
        self.assertNotIn("shadowed unittest", result.stderr)


class ReplayVerifierTests(unittest.TestCase):
    def setUp(self):
        public = {"ok": True, "status": "passed", "exit_code": 0, "tests_run": 4,
                  "failures": 0, "errors": 0, "skipped": 0, "timed_out": False}
        self.report = {
            "mode": "scripted_demo", "status": "verified", "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
            "initial_digest": "a" * 64, "final_digest": "b" * 64,
            "baseline": {**public, "ok": False, "status": "failed", "exit_code": 1, "failures": 2},
            "verification": {"ok": True, "workspace_unchanged_during_tests": True, "verified_digest": "b" * 64,
                             "public": public, "acceptance": {**public, "tests_run": 8}},
        }

    def test_valid_fixed_replay_report(self):
        self.assertEqual(validate_report(self.report), [])

    def test_already_passing_or_unchanged_replay_is_rejected(self):
        passing = copy.deepcopy(self.report)
        passing["baseline"] = passing["verification"]["public"]
        self.assertTrue(validate_report(passing))
        unchanged = copy.deepcopy(self.report)
        unchanged["initial_digest"] = unchanged["final_digest"]
        self.assertTrue(validate_report(unchanged))

    def test_mode_status_tokens_digests_and_missing_sections_are_checked(self):
        for key, value in (("mode", "real_model"), ("status", "incomplete"), ("input_tokens", 1),
                           ("output_tokens", 1), ("total_tokens", False), ("final_digest", "c" * 64),
                           ("initial_digest", ""), ("verification", None), ("baseline", None)):
            with self.subTest(key=key):
                report = copy.deepcopy(self.report)
                report[key] = value
                self.assertTrue(validate_report(report))
        self.assertTrue(validate_report([]))

    def test_test_results_and_cleanup_are_checked(self):
        for section in ("public", "acceptance"):
            for key, value in {"ok": False, "status": "failed", "exit_code": 1, "tests_run": 0,
                               "failures": 1, "errors": 1, "skipped": 1, "timed_out": True,
                               "cleanup_warning": "not removed"}.items():
                with self.subTest(section=section, key=key):
                    report = copy.deepcopy(self.report)
                    report["verification"][section][key] = value
                    self.assertTrue(validate_report(report))

    def test_latest_report_ignores_non_report_folders_and_does_not_fall_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(FileNotFoundError):
                latest_report(root)
            for name in ("older", "newer", "tools_demo"):
                (root / name).mkdir()
            old = root / "older/report.json"
            new = root / "newer/report.json"
            old.write_text(json.dumps(self.report), encoding="utf-8")
            new.write_text(json.dumps(self.report), encoding="utf-8")
            os.utime(old, (100, 100))
            os.utime(new, (200, 200))
            self.assertEqual(latest_report(root), new)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(verify_replay([str(root)]), 0)
                new.write_text("{broken", encoding="utf-8")
                self.assertEqual(verify_replay([str(root)]), 1)


if __name__ == "__main__":
    unittest.main()
