"""Controller tests with explicit fakes; these do not call a model or Docker."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from swe_agent.models import ScriptedModel
from swe_agent.runner import Limits, run_agent
from swe_agent.workspace import make_run, snapshot


ROOT = Path(__file__).resolve().parents[1]


def test_result(passed=True):
    return {"ok": passed, "status": "passed" if passed else "failed", "tests_run": 4,
            "failures": 0 if passed else 2, "errors": 0, "skipped": 0,
            "exit_code": 0 if passed else 1, "stdout": "FAKE TEST RESULT", "stderr": ""}


class FakeSandbox:
    def __init__(self):
        self.calls = []

    def run_tests(self, workspace, acceptance_dir=None):
        self.calls.append((snapshot(workspace), acceptance_dir))
        # Never execute model-edited code on the host. This is a test double.
        changed = "re.sub" in (workspace / "src/slugify.py").read_text(encoding="utf-8")
        return test_result(changed)


class SequenceModel:
    kind = "test_double"
    model = "not-a-real-model"

    def __init__(self, actions):
        self.actions = iter(actions)
        self.pending_seen = []
        self.counter = 0

    def next(self, pending, remaining_seconds):
        self.pending_seen.append(pending)
        self.counter += 1
        name, args = next(self.actions)
        return {"status": "completed", "usage": {"total_tokens": 5}, "items": [{
            "type": "function_call", "name": name, "call_id": f"fake-{self.counter}",
            "arguments": args if isinstance(args, str) else json.dumps(args),
        }]}


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir, self.workspace, self.original = make_run(ROOT / "examples/buggy_repo", Path(self.tmp.name))
        self.sandbox = FakeSandbox()

    def run_model(self, model, **kwargs):
        return run_agent(model, self.sandbox, self.workspace, self.run_dir, self.original,
                         "Fix slugify", ROOT / "acceptance", Limits(**kwargs))

    def test_scripted_flow_records_patch_and_final_verification(self):
        report = self.run_model(ScriptedModel())
        self.assertEqual(report["status"], "verified")
        self.assertEqual(report["mode"], "scripted_demo")
        self.assertEqual(report["steps"], 7)
        self.assertEqual(len(self.sandbox.calls), 5)  # baseline, two tools, two final checks
        self.assertEqual(snapshot(ROOT / "examples/buggy_repo"), self.original)
        self.assertIn("re.sub", (self.run_dir / "patch.diff").read_text(encoding="utf-8"))
        self.assertEqual(report["final_digest"], report["verification"]["verified_digest"])

    def test_finish_does_not_bypass_failed_checks(self):
        model = SequenceModel([("finish", {"summary": "I am done"})])
        report = self.run_model(model, max_steps=1)
        self.assertEqual(report["status"], "incomplete")
        self.assertFalse(report["verification"]["ok"])

    def test_bad_json_becomes_paired_tool_feedback(self):
        model = SequenceModel([("read_file", "{bad json"), ("list_files", {})])
        report = self.run_model(model, max_steps=2)
        feedback = model.pending_seen[1][0]
        self.assertEqual(feedback["call_id"], "fake-1")
        self.assertFalse(json.loads(feedback["output"])["ok"])
        self.assertEqual(report["reason"], "step_budget_exhausted")

    def test_repetition_stops_without_claiming_success(self):
        report = self.run_model(SequenceModel([("list_files", {})] * 4))
        self.assertEqual(report["reason"], "repeated_action_without_workspace_change")

    def test_token_budget_stops_before_another_request(self):
        for action in [("list_files", {}), ("finish", {"summary": "done"})]:
            with self.subTest(tool=action[0]):
                self.sandbox.calls.clear()
                model = SequenceModel([action] * 3)
                report = self.run_model(model, max_total_tokens=5)
                self.assertEqual(report["reason"], "token_budget_exhausted")
                self.assertEqual(model.counter, 1)
                self.assertEqual(len(self.sandbox.calls), 1)  # only the baseline
                self.assertIsNone(report["verification"])

    def test_baseline_environment_failure_does_not_call_model(self):
        self.sandbox.run_tests = lambda *a, **kw: {"status": "environment_error", "tests_run": 0}
        model = SequenceModel([])
        report = self.run_model(model)
        self.assertEqual(report["status"], "environment_error")
        self.assertEqual(model.counter, 0)

    def test_baseline_interrupt_and_exception_preserve_artifacts(self):
        for failure, reason in [(KeyboardInterrupt, "interrupted_by_user"),
                                (RuntimeError, "runtime_error")]:
            with self.subTest(failure=failure.__name__):
                def fail(*args, **kwargs):
                    raise failure("test baseline failure")
                self.sandbox.run_tests = fail
                model = SequenceModel([])
                report = self.run_model(model)
                self.assertEqual(report["reason"], reason)
                self.assertNotEqual(report["status"], "verified")
                self.assertEqual(model.counter, 0)
                self.assertTrue((self.run_dir / "report.json").exists())
                self.assertTrue((self.run_dir / "patch.diff").exists())
                last_event = json.loads((self.run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()[-1])
                self.assertEqual(last_event["event"], "run_finished")

    def test_plain_text_done_is_not_success(self):
        model = SequenceModel([])
        model.next = lambda *a, **kw: {"status": "completed", "items": [{"type": "message", "content": "Done"}]}
        self.assertEqual(self.run_model(model)["reason"], "expected_exactly_one_tool_call")

    def test_incomplete_model_response_is_not_executed(self):
        model = SequenceModel([])
        model.next = lambda *a, **kw: {"status": "incomplete", "items": []}
        self.assertEqual(self.run_model(model)["reason"], "model_response_incomplete")

    def test_error_preserves_artifacts_without_raw_exception(self):
        model = SequenceModel([])
        report = self.run_model(model)
        self.assertEqual(report["status"], "error")
        self.assertEqual(report["error_type"], "StopIteration")
        self.assertTrue((self.run_dir / "report.json").exists())

    def test_workspace_initialization_failure_preserves_report(self):
        with patch("swe_agent.runner.WorkspaceTools", side_effect=ValueError("invalid workspace")):
            report = self.run_model(SequenceModel([]))
        self.assertEqual(report["reason"], "runtime_error")
        self.assertEqual(self.sandbox.calls, [])
        self.assertTrue((self.run_dir / "report.json").exists())

    def test_snapshot_failure_preserves_failure_report(self):
        with patch("swe_agent.runner.snapshot", side_effect=ValueError("rejected file")):
            report = self.run_model(SequenceModel([("list_files", {})]))
        saved = json.loads((self.run_dir / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "error")
        self.assertEqual(saved["reason"], "workspace_snapshot_error")
        self.assertEqual(saved["artifact_error"]["prior_reason"], "runtime_error")
        self.assertIsNone(saved["final_digest"])
        self.assertEqual(report, saved)
        self.assertEqual((self.run_dir / "patch.diff").read_bytes(), b"")

    def test_test_tool_environment_failure_stops_before_another_model_call(self):
        with patch.object(self.sandbox, "run_tests", side_effect=[
            test_result(False), {"ok": False, "status": "timeout", "tests_run": 0},
        ]):
            model = SequenceModel([("run_tests", {}), ("finish", {"summary": "done"})])
            report = self.run_model(model)
        self.assertEqual(report["reason"], "tool_environment_error")
        self.assertEqual(report["status"], "environment_error")
        self.assertEqual(model.counter, 1)
        self.assertIsNone(report["verification"])

    def test_invalid_test_tool_arguments_remain_recoverable(self):
        model = SequenceModel([("run_tests", {"command": "invalid"}), ("list_files", {})])
        report = self.run_model(model, max_steps=2)
        self.assertEqual(model.counter, 2)
        self.assertFalse(json.loads(model.pending_seen[1][0]["output"])["ok"])
        self.assertEqual(report["reason"], "step_budget_exhausted")

    def test_multiple_tool_calls_execute_neither_action(self):
        model = SequenceModel([])
        model.next = lambda *a, **kw: {"status": "completed", "items": [
            {"type": "function_call", "name": "replace_text", "call_id": f"call-{number}",
             "arguments": json.dumps({"path": "src/slugify.py", "old": "text.lower()", "new": "text.upper()"})}
            for number in (1, 2)
        ]}
        report = self.run_model(model)
        self.assertEqual(report["reason"], "expected_exactly_one_tool_call")
        self.assertEqual(snapshot(self.workspace), self.original)

    def test_duplicate_call_id_does_not_repeat_an_edit(self):
        model = SequenceModel([("list_files", {}), ("replace_text", {
            "path": "src/slugify.py", "old": "text.lower()", "new": "text.upper()",
        })])
        original_next = model.next
        def reused_id(*args, **kwargs):
            response = original_next(*args, **kwargs)
            response["items"][0]["call_id"] = "same-call"
            return response
        model.next = reused_id
        report = self.run_model(model)
        self.assertEqual(report["reason"], "invalid_or_duplicate_call_id")
        self.assertEqual(snapshot(self.workspace), self.original)

    def test_changed_readonly_files_stop_before_final_checks(self):
        (self.workspace / "tests/test_slugify.py").write_text("# tampered fixture\n", encoding="utf-8")
        report = self.run_model(SequenceModel([("finish", {"summary": "done"})]))
        self.assertEqual(report["status"], "rejected")
        self.assertEqual(report["reason"], "read_only_files_changed")
        self.assertEqual(len(self.sandbox.calls), 1)  # baseline only

    def test_public_success_cannot_replace_external_acceptance(self):
        with patch.object(self.sandbox, "run_tests", side_effect=[
            test_result(False), test_result(True), test_result(False),
        ]):
            report = self.run_model(SequenceModel([("finish", {"summary": "done"})]), max_steps=1)
        self.assertNotEqual(report["status"], "verified")
        self.assertFalse(report["verification"]["ok"])
        self.assertTrue(report["verification"]["public"]["ok"])

    def test_public_environment_failure_prevents_launching_acceptance(self):
        with patch.object(self.sandbox, "run_tests", side_effect=[
            test_result(False), {"ok": False, "status": "environment_error", "reason": "cleanup_failed"},
        ]) as execute:
            report = self.run_model(SequenceModel([("finish", {"summary": "done"})]))
        self.assertEqual(report["reason"], "verification_environment_error")
        self.assertEqual(report["status"], "environment_error")
        self.assertEqual(execute.call_count, 2)
        self.assertIsNone(report["verification"]["acceptance"])
        self.assertFalse(report["verification"]["ok"])

    def test_successful_tests_after_deadline_are_not_verified(self):
        with (patch.object(self.sandbox, "run_tests", return_value=test_result(True)),
              patch("swe_agent.runner.time.monotonic", side_effect=[0, 1, 1, 301, 301])):
            report = self.run_model(SequenceModel([("finish", {"summary": "done"})]))
        self.assertEqual(report["reason"], "time_budget_exhausted")
        self.assertNotEqual(report["status"], "verified")


class LimitValidationTests(unittest.TestCase):
    def test_invalid_budgets_are_rejected_before_execution(self):
        for key in ("max_steps", "max_total_tokens"):
            for value in (0, -1, True, 1.5, "10", None):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    Limits(**{key: value})
        for value in (0, -1, True, "10", None, float("nan"), float("inf"), -float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                Limits(max_seconds=value)


if __name__ == "__main__":
    unittest.main()
