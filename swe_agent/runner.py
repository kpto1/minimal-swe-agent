"""The controller owns execution, accounting, and acceptance decisions."""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .tools import WorkspaceTools
from .workspace import digest, diff_text, immutable_unchanged, snapshot


@dataclass
class Limits:
    max_steps: int = 30
    max_seconds: float = 300
    max_total_tokens: int = 40000

    def __post_init__(self) -> None:
        for name in ("max_steps", "max_total_tokens"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if (type(self.max_seconds) not in (int, float)
                or not math.isfinite(self.max_seconds) or self.max_seconds <= 0):
            raise ValueError("max_seconds must be a finite positive number")


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def run_agent(model, sandbox, workspace: Path, run_dir: Path, original: dict[str, str],
              task: str, acceptance_dir: Path, limits: Limits | None = None,
              cancelled=None) -> dict:
    limits = limits or Limits()
    start = time.monotonic()
    report = {
        "mode": model.kind, "model": model.model, "status": "incomplete",
        "reason": "not_started", "steps": 0, "total_tokens": 0,
        "input_tokens": 0, "output_tokens": 0,
        "workspace": str(workspace), "initial_digest": digest(original),
        "limits": vars(limits), "baseline": None, "verification": None,
    }

    def emit(event: str, **data) -> None:
        entry = {"time": datetime.now(timezone.utc).isoformat(), "event": event, **data}
        with (run_dir / "trace.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def finalize(reason: str, status: str = "incomplete") -> dict:
        patch = ""
        final_digest = None
        try:
            after = snapshot(workspace)
            final_digest = digest(after)
            patch = diff_text(original, after)
        except (OSError, ValueError) as exc:
            # A rejected/unreadable workspace must not prevent the failure report.
            report["artifact_error"] = {"error_type": type(exc).__name__, "prior_reason": reason}
            reason, status = "workspace_snapshot_error", "error"
        report.update(status=status, reason=reason, elapsed_seconds=round(time.monotonic() - start, 3),
                      final_digest=final_digest)
        (run_dir / "patch.diff").write_bytes(patch.encode("utf-8"))
        write_json(run_dir / "report.json", report)
        emit("run_finished", status=status, reason=reason)
        return report

    emit("run_started", mode=model.kind, model=model.model, limits=vars(limits), task=task)
    try:
        tools = WorkspaceTools(workspace, sandbox)
        baseline = sandbox.run_tests(workspace)
        report["baseline"] = baseline
        emit("baseline", result=baseline)
        if baseline.get("status") not in {"passed", "failed"} or baseline.get("tests_run", 0) == 0:
            return finalize("baseline_environment_error", "environment_error")
        pending = [{"role": "user", "content": task + "\nInitial public test baseline:\n" +
                    json.dumps(baseline, ensure_ascii=False)}]
        previous_fingerprint = None
        repeats = 0
        seen_call_ids = set()
        for step in range(1, limits.max_steps + 1):
            if cancelled and cancelled():
                return finalize("cancelled_by_user", "cancelled")
            remaining = limits.max_seconds - (time.monotonic() - start)
            if remaining <= 0:
                return finalize("time_budget_exhausted")
            if report["total_tokens"] >= limits.max_total_tokens:
                return finalize("token_budget_exhausted")
            response = model.next(pending, remaining_seconds=remaining)
            report["steps"] = step
            usage = response.get("usage", {})
            for key in ("input_tokens", "output_tokens", "total_tokens"):
                report[key] += int(usage.get(key, 0) or 0)
            emit("model_response", step=step, response=response)
            if cancelled and cancelled():
                return finalize("cancelled_by_user", "cancelled")
            # Usage is known only after a request returns. Stop before further actions.
            if report["total_tokens"] >= limits.max_total_tokens:
                return finalize("token_budget_exhausted")
            if time.monotonic() - start >= limits.max_seconds:
                return finalize("time_budget_exhausted")
            if response.get("status") != "completed":
                return finalize("model_response_incomplete")
            calls = [item for item in response.get("items", []) if item.get("type") == "function_call"]
            if len(calls) != 1:
                return finalize("expected_exactly_one_tool_call")
            call = calls[0]
            call_id = call.get("call_id")
            if not isinstance(call_id, str) or not call_id or call_id in seen_call_ids:
                return finalize("invalid_or_duplicate_call_id")
            seen_call_ids.add(call_id)
            print(f"[{step:02d}] {call.get('name', '<missing>')}", flush=True)
            current_digest = digest(snapshot(workspace))
            fingerprint = (call.get("name"), call.get("arguments"), current_digest)
            repeats = repeats + 1 if fingerprint == previous_fingerprint else 1
            previous_fingerprint = fingerprint
            if repeats >= 3:
                return finalize("repeated_action_without_workspace_change")
            try:
                args = json.loads(call.get("arguments", ""))
                if not isinstance(args, dict):
                    raise ValueError("Tool arguments must be a JSON object")
                result = tools.execute(call.get("name", ""), args)
            except (ValueError, TypeError) as exc:
                result = {"ok": False, "error": str(exc)}
            if call.get("name") == "finish" and result.get("finish_requested"):
                before_checks = snapshot(workspace)
                if not immutable_unchanged(original, before_checks):
                    return finalize("read_only_files_changed", "rejected")
                public = sandbox.run_tests(workspace)
                # Do not launch another container after an execution/cleanup fault.
                acceptance = (sandbox.run_tests(workspace, acceptance_dir=acceptance_dir)
                              if public.get("status") in {"passed", "failed"} else None)
                after_checks = snapshot(workspace)
                unchanged = digest(before_checks) == digest(after_checks)
                passed = (public.get("status") == "passed" and acceptance is not None
                          and acceptance.get("status") == "passed" and unchanged)
                result = {"ok": passed, "public": public, "acceptance": acceptance,
                          "workspace_unchanged_during_tests": unchanged,
                          "verified_digest": digest(before_checks)}
                report["verification"] = result
                report["agent_summary"] = args["summary"]
                emit("tool_result", call_id=call_id, name="finish", result=result)
                if cancelled and cancelled():
                    return finalize("cancelled_by_user", "cancelled")
                if time.monotonic() - start >= limits.max_seconds:
                    return finalize("time_budget_exhausted")
                if passed:
                    return finalize("public_and_acceptance_passed", "verified")
                if any(r is None or r.get("status") not in {"passed", "failed"} for r in (public, acceptance)):
                    return finalize("verification_environment_error", "environment_error")
            else:
                emit("tool_result", call_id=call_id, name=call.get("name"), result=result)
                if call.get("name") == "run_tests" and "status" in result and result["status"] not in {"passed", "failed"}:
                    return finalize("tool_environment_error", "environment_error")
            # The result is paired with the exact tool call ID from the model.
            pending = [{"type": "function_call_output", "call_id": call_id,
                        "output": json.dumps(result, ensure_ascii=False)}]
            write_json(run_dir / "progress.json", report)
        return finalize("step_budget_exhausted")
    except KeyboardInterrupt:
        return finalize("interrupted_by_user")
    except Exception as exc:
        # Do not put a raw HTTP body, client configuration, or API key in logs.
        emit("run_error", error_type=type(exc).__name__)
        report["error_type"] = type(exc).__name__
        return finalize("runtime_error", "error")

