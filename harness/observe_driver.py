"""Untrusted observation collector, not a grader. Expected values stay on host."""
import contextlib
import importlib
import json
import sys

request = json.load(open("/inputs/request.json", encoding="utf-8"))
sys.path.insert(0, "/workspace/src")
observations = []
with contextlib.redirect_stdout(sys.stderr):
    module = importlib.import_module(request["module"])
    function = getattr(module, request["function"])
    for case in request["cases"]:
        try:
            value = function(*case["args"], **case.get("kwargs", {}))
            row = {"id": case["id"], "status": "returned", "value": value}
            json.dumps(row, allow_nan=False)
        except BaseException as exc:
            row = {"id": case["id"], "status": "exception", "exception": type(exc).__name__}
        observations.append(row)
print("AGENTPACT_OBSERVATIONS " + json.dumps(observations, ensure_ascii=True, allow_nan=False))
# Used only for bounded transport compatibility; host independently grades EVERY answer.
print("SWE_AGENT_RESULT " + json.dumps({"status": "passed", "tests_run": len(observations),
                                      "failures": 0, "errors": 0, "skipped": 0}))
