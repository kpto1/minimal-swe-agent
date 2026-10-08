"""Run `python -m swe_agent --help` from the extracted project folder."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

from .models import OpenAIModel, ScriptedModel
from .runner import Limits, run_agent
from .sandbox import DockerSandbox
from .workspace import make_run

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL = "gpt-5.4-mini"


def show(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="SWE agent lab: one inspectable Python bug-fixing task")
    parser.add_argument("command", choices=["doctor", "check", "replay", "smoke", "run"])
    parser.add_argument("--model", default=os.environ.get("OPENAI_MODEL", DEFAULT_MODEL))
    parser.add_argument("--image", default="python:3.12-slim")
    parser.add_argument("--max-steps", type=int, default=30)
    parser.add_argument("--max-seconds", type=float, default=300)
    parser.add_argument("--max-tokens", type=int, default=40000)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "runs")
    args = parser.parse_args(argv)
    if min(args.max_steps, args.max_seconds, args.max_tokens) <= 0:
        parser.error("Budgets must be positive")
    sandbox = DockerSandbox(image=args.image)
    if args.command == "doctor":
        result = {"python": sys.version.split()[0], "python_executable": sys.executable,
                  "python_supported": sys.version_info >= (3, 11),
                  "openai_sdk_installed": importlib.util.find_spec("openai") is not None,
                  "api_key_present": bool(os.environ.get("OPENAI_API_KEY", "").strip()),
                  "model": args.model, "docker": sandbox.check()}
        show(result)
        return 0 if result["python_supported"] and result["docker"].get("ok") else 2
    if sys.version_info < (3, 11):
        print("Python 3.11 or newer is required.", file=sys.stderr)
        return 2
    if args.command in {"run", "smoke"}:
        if not os.environ.get("OPENAI_API_KEY", "").strip():
            print("OPENAI_API_KEY is missing. Configure it in your terminal, never in chat.", file=sys.stderr)
            return 2
        try:
            model = OpenAIModel(args.model)
        except Exception as exc:
            print(f"Model initialization failed: {type(exc).__name__}. Install requirements and check API configuration.", file=sys.stderr)
            return 2
        if args.command == "smoke":
            try:
                response = model.client.responses.create(
                    model=args.model, input="Reply with just OK.",
                    max_output_tokens=512, store=False, timeout=45,
                )
                show({"status": response.status, "text": response.output_text,
                      "usage": response.usage.model_dump() if response.usage else {}})
                return 0 if response.status == "completed" and response.output_text.strip() else 2
            except Exception as exc:
                show({"error_type": type(exc).__name__,
                      "http_status": getattr(exc, "status_code", None),
                      "message": "Check credentials, model access, quota, network and SDK version."})
                return 2
    else:
        model = ScriptedModel()
    checked = sandbox.check()
    if not checked.get("ok"):
        show({"status": "environment_error", "docker": checked,
              "next": "Start Docker Desktop (Linux containers), then: docker pull python:3.12-slim"})
        return 2
    run_dir, workspace, original = make_run(ROOT / "examples" / "buggy_repo", args.output_dir)
    sandbox = DockerSandbox(image=args.image, output_dir=run_dir / "test-logs")
    print(f"Run directory: {run_dir}")
    if args.command == "check":
        public = sandbox.run_tests(workspace)
        acceptance = sandbox.run_tests(workspace, acceptance_dir=ROOT / "acceptance")
        show({"public": public, "acceptance": acceptance})
        # The initial demo deliberately fails. Exit 1 is expected in the tutorial.
        return 0 if public.get("status") == acceptance.get("status") == "passed" else 1
    print("Mode: SCRIPTED DEMO, no model calls" if args.command == "replay" else f"Mode: REAL MODEL ({args.model})")
    result = run_agent(model, sandbox, workspace, run_dir, original,
                       (ROOT / "task.txt").read_text(encoding="utf-8"), ROOT / "acceptance",
                       Limits(args.max_steps, args.max_seconds, args.max_tokens))
    show({"status": result["status"], "mode": result["mode"], "reason": result["reason"],
          "steps": result["steps"], "total_tokens": result["total_tokens"], "run_dir": str(run_dir)})
    return 0 if result["status"] == "verified" else 2
