import argparse
import json
import os
from pathlib import Path
import sys

from swe_agent.runner import Limits
from .core import ROOT, load_env, prepare, execute, environment, task_catalog
from .gate import evaluate, compare


def main(argv=None):
    load_env()
    parser = argparse.ArgumentParser(description="AgentPact CI — local coding-agent console and evidence gates")
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("serve", "run", "replay", "doctor", "tasks", "smoke"):
        p = sub.add_parser(command)
        p.add_argument("--runs-dir", type=Path, default=ROOT / "runs")
        p.add_argument("--tasks-dir", type=Path, default=ROOT / "tasks")
        p.add_argument("--provider", choices=["openai", "deepseek"], default=os.getenv("AGENT_PROVIDER", "openai"))
        p.add_argument("--model")
        if command == "serve":
            p.add_argument("--port", type=int, default=8765)
        if command in {"run", "replay"}:
            p.add_argument("--task", default="slugify")
            p.add_argument("--max-steps", type=int, default=30)
            p.add_argument("--max-seconds", type=float, default=300)
            p.add_argument("--max-tokens", type=int, default=40000)
            p.add_argument("--image", default="python:3.12-slim")
    p = sub.add_parser("gate")
    p.add_argument("run_dir", type=Path)
    p = sub.add_parser("compare")
    p.add_argument("baseline", type=Path)
    p.add_argument("candidate", type=Path)
    p = sub.add_parser("reverify")
    p.add_argument("run_dir", type=Path)
    p = sub.add_parser("mutations")
    p.add_argument("--output", type=Path, default=ROOT / "runs" / "mutation-audit.json")
    p.add_argument("--image", default="python:3.12-slim")
    p = sub.add_parser("suite")
    p.add_argument("--runs-dir", type=Path, default=ROOT / "runs")
    p.add_argument("--tasks-dir", type=Path, default=ROOT / "tasks")
    p.add_argument("--tasks", nargs="+", default=["slugify", "clamp", "stable_unique"])
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--mode", choices=["reference", "run"], default="reference")
    p.add_argument("--provider", choices=["openai", "deepseek"], default=os.getenv("AGENT_PROVIDER", "deepseek"))
    p.add_argument("--model")
    p.add_argument("--max-steps", type=int, default=30)
    p.add_argument("--max-seconds", type=float, default=300)
    p.add_argument("--max-tokens", type=int, default=40000)
    p.add_argument("--image", default="python:3.12-slim")
    p = sub.add_parser("compare-suites")
    p.add_argument("baseline", type=Path)
    p.add_argument("candidate", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            from .server import serve
            serve(args.runs_dir, args.tasks_dir, args.port)
            return 0
        if args.command == "mutations":
            from .experiments import mutation_audit
            result = mutation_audit(args.output, args.image)
            code = 0 if result["status"] == "passed" else 1
        elif args.command == "suite":
            from .experiments import suite
            from .server import RunLock
            model = args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-flash") if args.provider == "deepseek" else args.model or os.getenv("OPENAI_MODEL", "gpt-5.4-mini")
            lock = RunLock(args.runs_dir)
            try:
                result = suite(args.runs_dir, args.tasks_dir, args.tasks, args.repeats, args.mode,
                               args.provider, model, Limits(args.max_steps, args.max_seconds, args.max_tokens), args.image)
            finally:
                lock.close()
            code = 0 if result["status"] == "passed" else 1
        elif args.command == "compare-suites":
            from .experiments import compare_suites
            result = compare_suites(args.baseline, args.candidate)
            code = 2 if not result["comparable"] else 1 if result["regressions"] else 0
        elif args.command == "reverify":
            from .core import reverify
            from .server import RunLock
            lock = RunLock(args.run_dir.resolve().parent)
            try:
                result = reverify(args.run_dir.resolve())
            finally:
                lock.close()
            code = 0 if result["status"] == "passed" else 1
        elif args.command == "gate":
            result = evaluate(args.run_dir)
            code = {"passed": 0, "blocked": 1, "error": 2}[result["status"]]
        elif args.command == "compare":
            result = compare(args.baseline, args.candidate)
            code = 2 if not result["comparable"] else 1 if result["regression"] else 0
        elif args.command == "doctor":
            result = environment()
            code = 0 if result["docker"]["ok"] else 2
        elif args.command == "tasks":
            result, code = task_catalog(args.tasks_dir), 0
        else:
            model = args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-flash") if args.provider == "deepseek" else args.model or os.getenv("OPENAI_MODEL", "gpt-5.4-mini")
            if args.command == "smoke":
                if args.provider == "deepseek":
                    from swe_agent.deepseek import DeepSeekModel
                    adapter = DeepSeekModel(model)
                else:
                    from swe_agent.models import OpenAIModel
                    adapter = OpenAIModel(model)
                response = adapter.next([{"role": "user", "content": "Call list_files exactly once. Do not call any other tool."}], 30)
                calls = [i for i in response["items"] if i.get("type") == "function_call"]
                ok = response["status"] == "completed" and len(calls) == 1 and calls[0]["name"] == "list_files"
                result, code = {"ok": ok, "provider": args.provider, "model": model, "usage": response["usage"]}, 0 if ok else 2
            else:
                from .server import RunLock
                lock = RunLock(args.runs_dir)
                try:
                    path = prepare(args.tasks_dir, args.task, args.runs_dir, args.command, model,
                                   Limits(args.max_steps, args.max_seconds, args.max_tokens), args.image, args.provider)
                    print("Run directory:", path, flush=True)
                    result = execute(path)
                finally:
                    lock.close()
                code = {"passed": 0, "blocked": 1, "error": 2}[result["gate"]["status"]]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return code
    except Exception as exc:
        # Do not print raw SDK exceptions, which can include credential-bearing request data.
        print(json.dumps({"error_type": type(exc).__name__, "http_status": getattr(exc, "status_code", None),
                          "message": "操作失败。检查任务配置、API 余额/模型权限、Docker 和目录权限；参阅 docs/quickstart.md。"}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
