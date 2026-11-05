"""Real Docker acceptance. No API charges unless --real-model is explicitly supplied."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agentpact.core import load_env, reverify, atomic_json
from agentpact.experiments import mutation_audit, suite, BUILTINS, compare_suites
from agentpact.server import RunLock
from swe_agent.runner import Limits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-dir", type=Path, default=ROOT / "runs/reliability")
    parser.add_argument("--real-model", action="store_true", help="Also run six paid real-model trials using .env")
    args = parser.parse_args()
    load_env()
    lock = RunLock(args.runs_dir)
    results = {}
    try:
        audit = mutation_audit(args.runs_dir / "mutation-audit.json")
        results["mutation"] = {k: audit[k] for k in ("status", "positive_controls_passed", "negative_controls", "detected", "environment_errors")}
        reference = suite(args.runs_dir, ROOT / "tasks", list(BUILTINS), 2, "reference", "deepseek", "not-ai", Limits())
        results["reference"] = {k: reference[k] for k in ("status", "summary", "suite_file")}
        if reference["status"] == "passed":
            path = args.runs_dir / reference["trials"][0]["run_id"]
            results["reverify"] = reverify(path)["status"]
            checked = compare_suites(Path(reference["suite_file"]), Path(reference["suite_file"]))
            results["comparison_self_check"] = checked["comparable"] and not checked["regressions"]
        if args.real_model:
            provider = os.getenv("AGENT_PROVIDER", "deepseek")
            model = os.getenv("DEEPSEEK_MODEL", "deepseek-flash") if provider == "deepseek" else os.getenv("OPENAI_MODEL", "gpt-5.4-mini")
            real = suite(args.runs_dir, ROOT / "tasks", list(BUILTINS), 2, "run", provider, model, Limits(20, 300, 30000))
            results["real_model"] = {k: real[k] for k in ("status", "summary", "suite_file")}
        good = (audit["status"] == reference["status"] == results.get("reverify") == "passed"
                and results.get("comparison_self_check") is True)
        if args.real_model:
            good = good and results["real_model"]["status"] == "passed"
        results["status"] = "passed" if good else "failed"
        atomic_json(args.runs_dir / "reliability-summary.json", results)
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0 if good else 1
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
