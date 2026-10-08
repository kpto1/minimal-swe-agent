"""CLI regression tests using stubs: no Docker daemon, SDK, or API calls."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from swe_agent import cli


def test_report(status="failed", tests_run=4):
    return {"status": status, "tests_run": tests_run, "ok": status == "passed"}


class CLITests(unittest.TestCase):
    def setUp(self):
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {}, clear=True).start()
        self.sandbox = Mock()
        self.sandbox.check.return_value = {"ok": True}
        self.sandbox.run_tests.return_value = test_report()
        self.sandbox_type = patch.object(cli, "DockerSandbox", return_value=self.sandbox).start()
        self.make_run = patch.object(cli, "make_run", return_value=(
            Path("stub-run"), Path("stub-run/workspace"), {"README.md": "example"}
        )).start()
        self.runner = patch.object(cli, "run_agent", return_value={
            "status": "verified", "mode": "scripted_demo", "reason": "public_and_acceptance_passed",
            "steps": 7, "total_tokens": 0,
        }).start()

    def invoke(self, args):
        with redirect_stdout(self.stdout), redirect_stderr(self.stderr):
            return cli.main(args)

    def test_rejects_nonfinite_and_nonpositive_budgets_before_execution(self):
        for option, value in [("--max-seconds", "nan"), ("--max-seconds", "inf"),
                              ("--max-seconds", "-inf"), ("--max-seconds", "0"),
                              ("--max-steps", "0"), ("--max-tokens", "-1")]:
            with self.subTest(option=option, value=value):
                with self.assertRaises(SystemExit) as failure:
                    self.invoke(["replay", f"{option}={value}"])
                self.assertEqual(failure.exception.code, 2)
        self.sandbox_type.assert_not_called()
        self.runner.assert_not_called()

    def test_empty_model_name_is_a_configuration_error(self):
        for args, env in [(["smoke", "--model", " "], {}),
                          (["smoke"], {"OPENAI_MODEL": " "})]:
            with self.subTest(args=args), patch.dict(os.environ, env, clear=True):
                with self.assertRaises(SystemExit) as failure:
                    self.invoke(args)
                self.assertEqual(failure.exception.code, 2)
        self.sandbox_type.assert_not_called()

    def test_invalid_image_reports_argument_error_without_traceback(self):
        self.sandbox_type.side_effect = ValueError("image must be a Docker image name, not an option")
        with self.assertRaises(SystemExit) as failure:
            self.invoke(["replay", "--image", "bad image"])
        self.assertEqual(failure.exception.code, 2)
        self.assertIn("image must", self.stderr.getvalue())
        self.assertNotIn("Traceback", self.stderr.getvalue())

    def test_missing_api_key_stops_before_model_or_docker_check(self):
        with patch.object(cli, "OpenAIModel") as model:
            for command in ("run", "smoke"):
                with self.subTest(command=command):
                    self.assertEqual(self.invoke([command]), 2)
            model.assert_not_called()
        self.sandbox.check.assert_not_called()
        self.assertIn("OPENAI_API_KEY is missing", self.stderr.getvalue())

    def test_missing_sdk_returns_actionable_error_without_raw_exception(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only-key"}), \
             patch.object(cli, "OpenAIModel", side_effect=RuntimeError("private client configuration")):
            self.assertEqual(self.invoke(["smoke"]), 2)
        self.assertIn("Install requirements", self.stderr.getvalue())
        self.assertNotIn("private client configuration", self.stderr.getvalue())
        self.sandbox.check.assert_not_called()

    def test_smoke_uses_selected_model_without_docker_or_workspace(self):
        response = SimpleNamespace(status="completed", output_text="OK", usage=None)
        create = Mock(return_value=response)
        model_stub = SimpleNamespace(client=SimpleNamespace(responses=SimpleNamespace(create=create)))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only-key", "OPENAI_MODEL": "env-model"}), \
             patch.object(cli, "OpenAIModel", return_value=model_stub) as model:
            self.assertEqual(self.invoke(["smoke", "--model", "cli-model"]), 0)
            model.assert_called_once_with("cli-model")
        self.assertEqual(create.call_args.kwargs["model"], "cli-model")
        self.assertFalse(create.call_args.kwargs["store"])
        self.assertEqual(json.loads(self.stdout.getvalue())["text"], "OK")
        self.sandbox.check.assert_not_called()
        self.make_run.assert_not_called()
        self.runner.assert_not_called()

    def test_smoke_rejects_empty_or_incomplete_response(self):
        create = Mock()
        stub = SimpleNamespace(client=SimpleNamespace(responses=SimpleNamespace(create=create)))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only-key"}), \
             patch.object(cli, "OpenAIModel", return_value=stub):
            for status, text in [("completed", "  "), ("incomplete", "partial")]:
                with self.subTest(status=status):
                    create.return_value = SimpleNamespace(status=status, output_text=text, usage=None)
                    self.assertEqual(self.invoke(["smoke"]), 2)

    def test_smoke_error_does_not_expose_raw_server_message(self):
        failure = RuntimeError("secret response detail")
        failure.status_code = 429
        create = Mock(side_effect=failure)
        stub = SimpleNamespace(client=SimpleNamespace(responses=SimpleNamespace(create=create)))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only-key"}), \
             patch.object(cli, "OpenAIModel", return_value=stub):
            self.assertEqual(self.invoke(["smoke"]), 2)
        data = json.loads(self.stdout.getvalue())
        self.assertEqual(data["http_status"], 429)
        self.assertNotIn("secret response detail", self.stdout.getvalue())

    def test_doctor_reports_optional_api_prerequisites_without_creating_model(self):
        with patch.object(cli.importlib.util, "find_spec", return_value=None), \
             patch.object(cli, "OpenAIModel") as model:
            self.assertEqual(self.invoke(["doctor"]), 0)
            model.assert_not_called()
        data = json.loads(self.stdout.getvalue())
        self.assertFalse(data["openai_sdk_installed"])
        self.assertFalse(data["api_key_present"])
        self.assertEqual(data["model"], cli.DEFAULT_MODEL)
        self.make_run.assert_not_called()

    def test_doctor_returns_environment_failure_when_docker_is_unavailable(self):
        self.sandbox.check.return_value = {"ok": False, "error": "daemon unavailable"}
        self.assertEqual(self.invoke(["doctor"]), 2)
        self.assertFalse(json.loads(self.stdout.getvalue())["docker"]["ok"])

    def test_unsupported_python_stops_normal_execution_and_is_visible_in_doctor(self):
        with patch.object(cli.sys, "version_info", (3, 10)):
            self.assertEqual(self.invoke(["replay"]), 2)
            self.sandbox.check.assert_not_called()
            self.assertIn("Python 3.11", self.stderr.getvalue())
            self.assertEqual(self.invoke(["doctor"]), 2)
        self.assertFalse(json.loads(self.stdout.getvalue())["python_supported"])
        self.runner.assert_not_called()

    def test_model_environment_default_and_explicit_override(self):
        with patch.dict(os.environ, {"OPENAI_MODEL": "environment-model"}):
            self.assertEqual(self.invoke(["doctor"]), 0)
        self.assertEqual(json.loads(self.stdout.getvalue())["model"], "environment-model")

    def test_run_passes_model_image_output_and_budgets_to_real_interfaces(self):
        model_stub = object()
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only-key"}), \
             patch.object(cli, "OpenAIModel", return_value=model_stub) as model:
            result = self.invoke(["run", "--model", "chosen-model", "--image", "chosen-image:tag",
                                  "--output-dir", "my-output", "--max-steps", "9",
                                  "--max-seconds", "12.5", "--max-tokens", "123"])
        self.assertEqual(result, 0)
        model.assert_called_once_with("chosen-model")
        self.assertEqual(self.make_run.call_args.args[1], Path("my-output"))
        self.assertEqual([call.kwargs["image"] for call in self.sandbox_type.call_args_list],
                         ["chosen-image:tag", "chosen-image:tag"])
        call = self.runner.call_args.args
        self.assertIs(call[0], model_stub)
        self.assertEqual(call[5], (cli.ROOT / "task.txt").read_text(encoding="utf-8"))
        self.assertEqual((call[7].max_steps, call[7].max_seconds, call[7].max_total_tokens),
                         (9, 12.5, 123))

    def test_replay_needs_no_api_key_and_reports_incomplete_as_nonzero(self):
        self.runner.return_value["status"] = "incomplete"
        with patch.object(cli, "OpenAIModel") as model:
            self.assertEqual(self.invoke(["replay"]), 2)
            model.assert_not_called()
        self.assertIsInstance(self.runner.call_args.args[0], cli.ScriptedModel)

    def test_check_distinguishes_expected_failure_from_execution_failure(self):
        cases = [(test_report("passed"), test_report("passed"), 0),
                 (test_report("failed"), test_report("failed"), 1),
                 (test_report("passed"), test_report("environment_error", 0), 2),
                 (test_report("timeout", 0), test_report("failed"), 2),
                 (test_report("failed", 0), test_report("passed"), 2)]
        for public, acceptance, expected in cases:
            with self.subTest(public=public, acceptance=acceptance):
                self.sandbox.run_tests.reset_mock()
                self.sandbox.run_tests.side_effect = [public, acceptance]
                with patch.object(cli, "show") as show:
                    self.assertEqual(self.invoke(["check"]), expected)
                public_valid = public["status"] in {"passed", "failed"} and public["tests_run"] > 0
                self.assertEqual(self.sandbox.run_tests.call_count, 2 if public_valid else 1)
                show.assert_called_once_with({"public": public, "acceptance": acceptance if public_valid else None})
        self.runner.assert_not_called()

    def test_check_stops_after_public_cleanup_failure(self):
        public = {**test_report("environment_error", 0), "reason": "cleanup_failed"}
        self.sandbox.run_tests.side_effect = [public, AssertionError("Acceptance must not run")]
        with patch.object(cli, "show") as show:
            self.assertEqual(self.invoke(["check"]), 2)
        self.sandbox.run_tests.assert_called_once_with(Path("stub-run/workspace"))
        show.assert_called_once_with({"public": public, "acceptance": None})

    def test_workspace_failure_is_actionable_and_does_not_start_runner(self):
        self.make_run.side_effect = PermissionError("private filesystem detail")
        self.assertEqual(self.invoke(["replay"]), 2)
        data = json.loads(self.stdout.getvalue())
        self.assertEqual(data["reason"], "workspace_setup_failed")
        self.assertEqual(data["error_type"], "PermissionError")
        self.assertNotIn("private filesystem detail", self.stdout.getvalue())
        self.runner.assert_not_called()

    def test_missing_task_stops_before_creating_workspace(self):
        with patch.object(Path, "read_text", side_effect=FileNotFoundError("private path detail")):
            self.assertEqual(self.invoke(["replay"]), 2)
        self.assertEqual(json.loads(self.stdout.getvalue())["reason"], "workspace_setup_failed")
        self.make_run.assert_not_called()
        self.runner.assert_not_called()

    def test_missing_docker_hint_uses_configured_image(self):
        self.sandbox.check.return_value = {"ok": False, "error": "image missing"}
        self.assertEqual(self.invoke(["replay", "--image", "custom:tag"]), 2)
        self.assertIn("custom:tag", json.loads(self.stdout.getvalue())["next"])
        self.make_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
