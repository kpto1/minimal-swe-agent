"""Negative tests for the evidence boundary; all Docker calls are explicit fakes."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agentpact.contracts import validate, inputs, grade
from agentpact.core import ROOT, read_json, atomic_json
from agentpact.verification import apply_patch, materialize, ObserverSandbox, pinned_environment
from agentpact.sealing import ARTIFACTS, seal, verify, sign_document, verify_document
from agentpact.experiments import mutation_audit, summarize
from swe_agent.workspace import diff_text


class PatchTests(unittest.TestCase):
    def test_roundtrip_exact_boundaries(self):
        examples = [("", "hello\n"), ("old", "new"), ("old\n", "new"),
                    ("old", "new\n"), ("a\r\nb\r\n", "a\r\nc\r\n"),
                    ("a\nb\n", ""), ("a\n"*30, "b\n"+"a\n"*28+"c\n")]
        for old, new in examples:
            with self.subTest(old=old, new=new):
                before, after = {"src/f.py": old}, {"src/f.py": new}
                self.assertEqual(apply_patch(before, diff_text(before, after)), after)

    def test_no_fuzzy_context_or_offset(self):
        before, after = {"src/f.py": "a\nb\n"}, {"src/f.py": "a\nc\n"}
        delta = diff_text(before, after)
        for broken in [delta.replace("-b", "-x"), delta.replace("+1,2", "+9,2"), delta[:-3], delta+delta]:
            with self.subTest(patch=broken), self.assertRaises(ValueError):
                apply_patch(before, broken)

    def test_protected_added_deleted_files_rejected(self):
        for before, after in [({"tests/test.py": "a\n"}, {"tests/test.py": "b\n"}),
                              ({}, {"src/new.py": "a\n"}), ({"src/f.py": "a\n"}, {})]:
            with self.assertRaises(ValueError):
                apply_patch(before, diff_text(before, after))

    def test_snapshot_path_escape_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            for name in ["../escape.py", "/tmp/escape.py", "C:/escape.py", "src\\escape.py"]:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    materialize({name: "x"}, Path(temp))


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.c = read_json(ROOT / "benchmarks/clamp/contract.json")

    def rows(self):
        return [{"id": c["id"], **({"status": "exception", "exception": c["raises"]} if "raises" in c
                else {"status": "returned", "value": c["expected"]})} for c in self.c["cases"]]

    def test_values_and_exceptions_graded(self):
        self.assertEqual(grade(self.c, self.rows())["status"], "passed")
        rows = self.rows()
        rows[-1] = {"id": rows[-1]["id"], "status": "returned", "value": None}
        result = grade(self.c, rows)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(all(r["passed"] for r in result["requirements"]))

    def test_inputs_have_no_oracle_or_requirement_text(self):
        request = inputs(self.c)
        self.assertEqual(set(request), {"module", "function", "cases"})
        for c in request["cases"]:
            self.assertLessEqual(set(c), {"id", "args", "kwargs"})

    def test_missing_duplicate_and_extra_observations_rejected(self):
        rows = self.rows()
        for bad in [rows[:-1], rows+[rows[0]], rows[:-1]+[rows[0]]]:
            with self.assertRaises(ValueError):
                grade(self.c, bad)

    def test_declared_pass_and_boolean_integer_confusion_rejected(self):
        rows = self.rows()
        rows[0]["passed"] = True
        self.assertEqual(grade(self.c, rows)["status"], "failed")
        c = {"version": 1, "module": "f", "function": "f", "cases": [{"id": "one", "args": [], "expected": 1}],
             "requirements": [{"id": "r", "text": "integer one", "cases": ["one"]}]}
        self.assertEqual(grade(c, [{"id": "one", "status": "returned", "value": True}])["status"], "failed")

    def test_missing_mapping_or_duplicate_case_rejected(self):
        for change in [lambda c: c["requirements"].pop(), lambda c: c["cases"].append(c["cases"][0]),
                       lambda c: c["requirements"][0].update(cases=["nonexistent"])]:
            c = copy.deepcopy(self.c)
            change(c)
            with self.assertRaises(ValueError):
                validate(c)

    def test_observer_mounts_only_source_inputs_and_harness(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "work/src").mkdir(parents=True)
            (folder / "inputs").mkdir()
            command = ObserverSandbox("python:3.12-slim", folder / "inputs", folder / "logs")._command(folder / "work", None, "test")
            mounts = [command[i+1] for i, value in enumerate(command) if value == "--mount"]
            self.assertEqual(len(mounts), 3)
            self.assertTrue(any("target=/workspace/src,readonly" in x for x in mounts))
            self.assertFalse(any("target=/acceptance" in x or "target=/workspace,readonly" in x for x in mounts))
            self.assertIn("/harness/observe_driver.py", command)
            self.assertEqual(command[command.index("--network")+1], "none")

    def test_pins_actual_image_identity(self):
        from types import SimpleNamespace
        info = {"Id": "sha256:"+"a"*64, "Os": "linux", "Architecture": "amd64", "RepoDigests": []}
        with patch("agentpact.verification.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps(info))):
            self.assertEqual(pinned_environment("python:3.12-slim")["image_id"], info["Id"])
        info["Id"] = "mutable:tag"
        with patch("agentpact.verification.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps(info))):
            with self.assertRaises(ValueError):
                pinned_environment("python:3.12-slim")


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.key = self.root / "private/key"
        mock = patch("agentpact.sealing.KEY_PATH", self.key)
        mock.start()
        self.addCleanup(mock.stop)
        for name in ARTIFACTS:
            (self.root / name).write_text("{}", encoding="utf-8")

    def test_tampering_every_bound_artifact_is_rejected(self):
        seal(self.root)
        self.assertTrue(verify(self.root)["ok"])
        for name in ARTIFACTS:
            path = self.root / name
            path.write_text('{"forged": true}', encoding="utf-8")
            self.assertFalse(verify(self.root)["ok"], name)
            path.write_text("{}", encoding="utf-8")

    def test_recomputed_plain_hashes_do_not_forge_receipt(self):
        import hashlib
        seal(self.root)
        data = b'{"forged": true}'
        (self.root / "report.json").write_bytes(data)
        receipt = read_json(self.root / "receipt.json")
        receipt["files"]["report.json"] = hashlib.sha256(data).hexdigest()
        atomic_json(self.root / "receipt.json", receipt)
        self.assertFalse(verify(self.root)["ok"])

    def test_missing_key_never_regenerated_during_verification(self):
        doc = sign_document({"passed": 6})
        self.assertTrue(verify_document(doc))
        self.key.unlink()
        self.assertFalse(verify_document(doc))
        self.assertFalse(self.key.exists())

    def test_signed_summary_edits_rejected(self):
        doc = sign_document({"passed": 6})
        doc["passed"] = 7
        self.assertFalse(verify_document(doc))

    def test_environment_error_is_not_a_killed_mutant(self):
        result = mutation_audit(self.root / "audit.json", observer=lambda *args: {"status": "environment_error"},
                                resolver=lambda image: {"image_id": "fake"})
        self.assertEqual(result["detected"], 0)
        self.assertEqual(result["environment_errors"], 15)
        self.assertEqual(result["status"], "failed")

    def test_summary_preserves_failed_and_unattempted_denominators(self):
        summary = summarize([{"gate": "passed", "task": "a"}, {"gate": "error", "task": "a"}], 6)
        self.assertEqual((summary["completed"], summary["not_run"], summary["pass_rate_completed"]), (2, 4, .5))
        self.assertEqual(summary["per_task"]["a"], {"attempts": 2, "passed": 1})


if __name__ == "__main__":
    unittest.main()
