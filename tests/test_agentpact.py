"""Gate and HTTP integration tests. Fakes never execute model-edited code."""
import copy
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from unittest.mock import patch
from types import SimpleNamespace

from agentpact.core import ROOT, atomic_json, read_json, prepare, load_task, execute, load_env
from agentpact.gate import evaluate, compare
from agentpact.server import Store, Server
from swe_agent.models import ScriptedModel
from swe_agent.runner import Limits, run_agent
from swe_agent.deepseek import DeepSeekModel
from test_runner import FakeSandbox


def attach_fake_assurance(path):
    """Test fixture only: no Docker/model execution, never used by production."""
    from agentpact.verification import fresh_verify
    from agentpact.contracts import grade
    from agentpact.sealing import seal
    from test_runner import test_result
    manifest = read_json(path / "manifest.json")
    manifest["environment"] = {"image_id": "sha256:" + "a"*64, "os": "linux", "architecture": "fake",
                               "host_python": "test-double", "sdk": "test-double",
                               "dependency_lock_digest": "b"*64, "packages": {"openai": "test-double"}}
    atomic_json(path / "manifest.json", manifest)
    class Factory(FakeSandbox):
        def __init__(self, **kwargs):
            super().__init__()
    def observer(workspace, contract, image, logs):
        rows = [{"id": c["id"], **({"status": "exception", "exception": c["raises"]} if "raises" in c
                else {"status": "returned", "value": c["expected"]})} for c in contract["cases"]]
        return {**grade(contract, rows), "transport": test_result()}
    fresh_verify(path, sandbox_factory=Factory, observer=observer)
    seal(path)


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runs = Path(self.tmp.name)
        self.key_patch = patch("agentpact.sealing.KEY_PATH", self.runs / "test-only-key")
        self.key_patch.start()
        self.addCleanup(self.key_patch.stop)
        self.path = prepare(ROOT / "tasks", "slugify", self.runs, "replay",
                            "not-an-ai", Limits(), "python:3.12-slim")
        self.report = run_agent(ScriptedModel(), FakeSandbox(), self.path / "workspace",
                                self.path, read_json(self.path / "original.json"),
                                read_json(self.path / "manifest.json")["task"], self.path / "acceptance")
        attach_fake_assurance(self.path)

    def save_report(self):
        atomic_json(self.path / "report.json", self.report)

    def test_valid_evidence_passes(self):
        self.assertEqual(evaluate(self.path)["status"], "passed")

    def test_schema_downgrade_cannot_bypass_enhanced_gate(self):
        manifest = read_json(self.path / "manifest.json")
        manifest["schema_version"] = 1
        atomic_json(self.path / "manifest.json", manifest)
        self.assertNotEqual(evaluate(self.path)["status"], "passed")

    def test_trusted_receipt_does_not_replace_external_value_grading(self):
        from agentpact.sealing import seal
        recheck = read_json(self.path / "recheck.json")
        recheck["observation"]["cases"][0]["observed"]["value"] = "WRONG"
        atomic_json(self.path / "recheck.json", recheck)
        seal(self.path)
        result = evaluate(self.path)
        self.assertTrue(any(c["id"] == "external_grader" and c["status"] == "failed" for c in result["checks"]))

    def test_false_success_zero_tests_and_skips_block(self):
        for field, value in [("tests_run", 0), ("skipped", 1), ("failures", 1), ("errors", 1),
                             ("exit_code", 1), ("tests_run", True), ("cleanup_warning", "failed")]:
            with self.subTest(field=field):
                original = copy.deepcopy(self.report)
                self.report["verification"]["acceptance"][field] = value
                self.save_report()
                self.assertNotEqual(evaluate(self.path)["status"], "passed")
                self.report = original
        self.save_report()

    def test_modified_workspace_is_rejected(self):
        with (self.path / "workspace/src/slugify.py").open("a") as f:
            f.write("\n# changed after verification\n")
        result = evaluate(self.path)
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(any(c["id"] == "digest" and c["status"] == "failed" for c in result["checks"]))

    def test_protected_file_change_rejected(self):
        (self.path / "workspace/tests/test_slugify.py").write_text("pass")
        self.assertTrue(any(c["id"] == "scope" and c["status"] == "failed" for c in evaluate(self.path)["checks"]))

    def test_missing_corrupt_and_invalid_evidence_fail_closed(self):
        for data in ["[]", "{", '{"status":"verified","verification":[]}']:
            (self.path / "report.json").write_text(data)
            self.assertNotEqual(evaluate(self.path)["status"], "passed")
        (self.path / "report.json").unlink()
        self.assertEqual(evaluate(self.path)["status"], "error")

    def test_patch_tamper_rejected(self):
        (self.path / "patch.diff").write_text("")
        self.assertEqual(evaluate(self.path)["status"], "blocked")

    def test_acceptance_tamper_rejected(self):
        (self.path / "acceptance/test_acceptance.py").write_text("pass")
        self.assertEqual(evaluate(self.path)["status"], "blocked")

    def test_incomplete_trace_rejected(self):
        path = self.path / "trace.jsonl"
        path.write_text("\n".join(path.read_text(encoding="utf-8").splitlines()[:-1]), encoding="utf-8")
        self.assertEqual(evaluate(self.path)["status"], "blocked")

    def test_budget_and_nonfinite_rejected(self):
        self.report["elapsed_seconds"] = 999
        self.save_report()
        self.assertEqual(evaluate(self.path)["status"], "blocked")
        self.report["elapsed_seconds"] = float("nan")
        (self.path / "report.json").write_text(json.dumps(self.report))
        self.assertEqual(evaluate(self.path)["status"], "blocked")

    def test_comparison_rejects_different_task_and_detects_regression(self):
        other = prepare(ROOT / "tasks", "slugify", self.runs, "replay", "not-an-ai",
                        Limits(), "python:3.12-slim")
        atomic_json(other / "report.json", {"status": "error"})
        m = read_json(other / "manifest.json")
        m["environment"] = read_json(self.path / "manifest.json")["environment"]
        atomic_json(other / "manifest.json", m)
        self.assertTrue(compare(self.path, other)["regression"])
        manifest = read_json(other / "manifest.json")
        manifest["task_digest"] = "different"
        atomic_json(other / "manifest.json", manifest)
        self.assertFalse(compare(self.path, other)["comparable"])

    def test_cancel_stops_before_model_call(self):
        path = prepare(ROOT / "tasks", "slugify", self.runs, "replay", "not-an-ai",
                       Limits(), "python:3.12-slim")
        model = ScriptedModel()
        result = run_agent(model, FakeSandbox(), path / "workspace", path,
                           read_json(path / "original.json"), "task", path / "acceptance",
                           cancelled=lambda: True)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(model.index, 0)

    def test_environment_failure_persists_and_never_passes(self):
        with patch("agentpact.core.DockerSandbox.check", return_value={"ok": False}):
            result = execute(self.path)
        self.assertEqual(result["report"]["status"], "environment_error")
        self.assertNotEqual(result["gate"]["status"], "passed")


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.release = threading.Event()
        def fake_execute(path, cancel):
            atomic_json(path / "state.json", {"status": "running", "reason": "TEST DOUBLE"})
            while not self.release.wait(.01):
                if cancel.is_set():
                    break
            atomic_json(path / "state.json", {"status": "cancelled", "reason": "TEST DOUBLE"})
        self.store = Store(Path(self.tmp.name), ROOT / "tasks", fake_execute)
        self.server = Server(("127.0.0.1", 0), self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:" + str(self.server.server_port)
        self.addCleanup(self.cleanup_server)

    def cleanup_server(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.thread.join()

    def request(self, path, data=None, headers=None):
        h = {"Content-Type": "application/json", "X-AgentPact-Token": self.server.token}
        h.update(headers or {})
        request = Request(self.url + path, data=None if data is None else json.dumps(data).encode(), headers=h)
        return urlopen(request, timeout=5)

    def test_real_http_create_detail_cancel_history(self):
        with self.request("/api/runs", {"mode": "replay"}) as response:
            run_id = json.load(response)["id"]
        with self.request("/api/runs/" + run_id) as response:
            self.assertEqual(json.load(response)["manifest"]["mode"], "replay")
        with self.request("/api/runs/" + run_id + "/cancel", {}) as response:
            self.assertTrue(json.load(response)["requested"])
        self.store.queue.join()
        with self.request("/api/runs") as response:
            self.assertEqual(json.load(response)[0]["status"], "cancelled")

    def test_csrf_and_host_checks(self):
        for headers in [{"X-AgentPact-Token": "wrong"}, {"Origin": "https://evil.example"},
                        {"Host": "evil.example"}]:
            with self.subTest(headers=headers):
                with self.assertRaises(HTTPError) as cm:
                    self.request("/api/runs", {}, headers)
                self.assertEqual(cm.exception.code, 403)
                cm.exception.close()

    def test_rejects_bad_parameters(self):
        for body in [{"task_id": "../x"}, {"mode": "shell"}, {"limits": {"max_steps": 0}},
                     {"limits": {"max_steps": True}}, {"limits": {"max_steps": 101}},
                     {"command": "whoami"}, {"provider": "arbitrary"}]:
            with self.subTest(body=body):
                with self.assertRaises(HTTPError) as cm:
                    self.request("/api/runs", body)
                self.assertEqual(cm.exception.code, 400)
                cm.exception.close()

    def test_static_assets_and_no_traversal(self):
        with self.request("/") as response:
            self.assertIn("AgentPact", response.read().decode())
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        for path in ["/.env", "/../.env", "/api/runs/../download"]:
            with self.assertRaises(HTTPError) as cm:
                self.request(path)
            cm.exception.close()

    def test_second_server_cannot_recover_active_jobs(self):
        with self.assertRaises(ValueError):
            Store(self.store.runs, ROOT / "tasks")


class ConfigurationTests(unittest.TestCase):
    def test_restart_marks_inflight_job_interrupted(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = prepare(ROOT / "tasks", "slugify", folder, "replay", "demo", Limits(), "python:3.12-slim")
            store = Store(folder, ROOT / "tasks")
            try:
                self.assertEqual(read_json(path / "state.json")["status"], "interrupted")
            finally:
                store.close()

    def test_env_does_not_override_process_or_load_unknown_keys(self):
        import os
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"DEEPSEEK_MODEL": "existing"}, clear=True):
            file = Path(tmp) / ".env"
            file.write_text("DEEPSEEK_MODEL=new\nDEEPSEEK_API_KEY=offline-test\nUNTRUSTED_COMMAND=ignored\n", encoding="utf-8")
            load_env(file)
            self.assertEqual(os.environ["DEEPSEEK_MODEL"], "existing")
            self.assertEqual(os.environ["DEEPSEEK_API_KEY"], "offline-test")
            self.assertNotIn("UNTRUSTED_COMMAND", os.environ)

    def test_custom_task_resolves_relative_paths_and_snapshots_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            tasks = folder / "tasks"
            tasks.mkdir()
            repo = folder / "repo"
            (repo / "src").mkdir(parents=True)
            (repo / "tests").mkdir()
            (folder / "acceptance").mkdir()
            (repo / "src/calc.py").write_text("def add(a,b): return a-b\n")
            (repo / "tests/test_calc.py").write_text("import unittest\n")
            (folder / "acceptance/test_calc.py").write_text("import unittest\n")
            (folder / "task.txt").write_text("Fix add")
            atomic_json(tasks / "calc.json", {"name": "calc", "repository": "../repo",
                                            "acceptance": "../acceptance", "task_file": "../task.txt"})
            task = load_task(tasks, "calc")
            self.assertEqual(task["repo"], repo.resolve())
            path = prepare(tasks, "calc", folder / "runs", "run", "deepseek-flash", Limits(), "python:3.12-slim", "deepseek")
            (folder / "acceptance/test_calc.py").write_text("changed")
            self.assertEqual((path / "acceptance/test_calc.py").read_text(), "import unittest\n")
            with self.assertRaises(ValueError):
                prepare(tasks, "calc", folder / "runs", "replay", "demo", Limits(), "python:3.12-slim")

    def test_acceptance_inside_workspace_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            atomic_json(folder / "bad.json", {"name": "bad", "repository": str(ROOT / "examples/buggy_repo"),
                                            "acceptance": str(ROOT / "examples/buggy_repo/tests"),
                                            "task_file": str(ROOT / "task.txt")})
            with self.assertRaises(ValueError):
                load_task(folder, "bad")


class DeepSeekTests(unittest.TestCase):
    def test_multiple_calls_are_serialized_and_usage_counted_once(self):
        from unittest.mock import Mock
        calls = [SimpleNamespace(id="c"+str(i), function=SimpleNamespace(name="list_files", arguments="{}")) for i in range(2)]
        message = SimpleNamespace(tool_calls=calls, model_dump=lambda **kw: {"role": "assistant", "content": None,
            "tool_calls": [{"id": c.id, "type": "function", "function": {"name": "list_files", "arguments": "{}"}} for c in calls]})
        create = Mock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="tool_calls")],
                        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2, total_tokens=12), id="r"))
        model = DeepSeekModel(client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
        first = model.next([{"role": "user", "content": "test"}], 20)
        second = model.next([{"type": "function_call_output", "call_id": "c0", "output": "{}"}], 20)
        self.assertEqual(first["items"][0]["call_id"], "c0")
        self.assertEqual(second["items"][0]["call_id"], "c1")
        self.assertEqual(first["usage"]["total_tokens"] + second["usage"]["total_tokens"], 12)
        self.assertEqual(create.call_count, 1)
        model.next([{"type": "function_call_output", "call_id": "c1", "output": "{}"}], 20)
        self.assertEqual(create.call_count, 2)
        self.assertEqual([x["tool_call_id"] for x in model.history if x["role"] == "tool"], ["c0", "c1"])

    def test_tool_schema_and_exact_call_id_roundtrip(self):
        recorded = []
        call = SimpleNamespace(id="ds-call-1", function=SimpleNamespace(name="list_files", arguments="{}"))
        message = SimpleNamespace(tool_calls=[call], model_dump=lambda **kw: {
            "role": "assistant", "tool_calls": [{"id": call.id, "type": "function",
            "function": {"name": call.function.name, "arguments": "{}"}}]})
        def create(**kwargs):
            recorded.append(copy.deepcopy(kwargs))
            return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="tool_calls")],
                                   usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2, total_tokens=12),
                                   id="ds-response")
        model = DeepSeekModel(client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
        result = model.next([{"role": "user", "content": "test"}], 20)
        model.next([{"type": "function_call_output", "call_id": "ds-call-1", "output": "{}"}], 10)
        self.assertEqual(result["items"][0]["call_id"], "ds-call-1")
        self.assertEqual(result["usage"]["total_tokens"], 12)
        self.assertEqual(recorded[1]["messages"][-1]["tool_call_id"], "ds-call-1")
        self.assertIn("function", recorded[0]["tools"][0])
        self.assertNotIn("strict", recorded[0]["tools"][0]["function"])
        self.assertEqual(recorded[0]["extra_body"]["thinking"]["type"], "disabled")


if __name__ == "__main__":
    unittest.main()
