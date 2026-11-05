"""Positive/negative controls and repeated multi-task experiments."""
from datetime import datetime, timezone
from pathlib import Path
import math
import tempfile
import uuid

from .core import ROOT, load_task, prepare, execute, atomic_json, read_json
from .verification import materialize, pinned_environment, observe
from .gate import evaluate
from swe_agent.runner import Limits
from .sealing import sign_document, verify_document

BUILTINS = ("slugify", "clamp", "stable_unique")


def mutation_audit(output, image="python:3.12-slim", observer=observe, resolver=pinned_environment):
    env = resolver(image)
    rows = []
    for task_id in BUILTINS:
        task = load_task(ROOT / "tasks", task_id)
        target = "src/" + task["contract_data"]["module"] + ".py"
        controls = [("reference", ROOT / "benchmarks" / task_id / "reference.py")]
        controls += [(p.stem, p) for p in sorted((ROOT / "benchmarks" / task_id / "mutants").glob("*.py"))]
        if len(controls) < 2:
            raise ValueError("Each task needs positive and negative controls")
        for control, source in controls:
            with tempfile.TemporaryDirectory(prefix="agentpact-mutant-") as tmp:
                folder = Path(tmp)
                folder.chmod(0o755)
                files = {**task["source"], target: source.read_text(encoding="utf-8")}
                materialize(files, folder)
                observed = observer(folder, task["contract_data"], env["image_id"],
                                    output.parent / "mutation-logs" / task_id / control)
            expected = "passed" if control == "reference" else "failed"
            rows.append({"task": task_id, "control": control, "expected": expected,
                         "observed": observed["status"], "ok": observed["status"] == expected,
                         "failed_cases": [c["id"] for c in observed.get("cases", []) if not c["passed"]]})
            atomic_json(output, {"status": "running", "environment": env, "controls": rows})
    negatives = [r for r in rows if r["control"] != "reference"]
    result = {"status": "passed" if all(r["ok"] for r in rows) else "failed",
              "environment": env, "controls": rows,
              "positive_controls_passed": sum(r["ok"] for r in rows if r["control"] == "reference"),
              "negative_controls": len(negatives), "detected": sum(r["observed"] == "failed" for r in negatives),
              "environment_errors": sum(r["observed"] not in {"passed", "failed"} for r in rows),
              "scope": "Curated semantic mutants only; not exhaustive mutation coverage or proof against all cheating."}
    result = sign_document(result)
    atomic_json(output, result)
    return result


def wilson(passed, total):
    if not total:
        return None
    z, p = 1.96, passed / total
    denominator = 1 + z*z/total
    middle = (p + z*z/(2*total))/denominator
    half = z * math.sqrt(p*(1-p)/total + z*z/(4*total*total))/denominator
    return [round(max(0, middle-half), 4), round(min(1, middle+half), 4)]


def summarize(rows, planned):
    passed = sum(r["gate"] == "passed" for r in rows)
    return {"planned": planned, "completed": len(rows), "not_run": planned-len(rows),
            "passed": passed, "blocked_or_error": len(rows)-passed,
            "pass_rate_completed": passed/len(rows) if rows else None,
            "binomial_wilson_95": wilson(passed, len(rows)),
            "interval_caveat": "区间仅在独立同分布二项假设下成立；重复任务相关，不能当作通用能力置信区间。",
            "per_task": {task: {"attempts": len(selected := [r for r in rows if r["task"] == task]),
                               "passed": sum(r["gate"] == "passed" for r in selected)}
                         for task in sorted({r["task"] for r in rows})}}


def suite(runs, tasks, task_ids, repeats, mode, provider, model, limits, image="python:3.12-slim"):
    if not task_ids or len(task_ids) != len(set(task_ids)) or not 1 <= repeats <= 10 or len(task_ids) > 20:
        raise ValueError("Use 1–20 unique tasks and 1–10 repetitions")
    if mode not in {"reference", "run"}:
        raise ValueError("Suite mode must be reference or run")
    # Validate all tasks before spending API quota.
    fingerprints = {}
    for task_id in task_ids:
        task = load_task(tasks, task_id)
        if task["contract_data"] is None or mode == "reference" and task_id not in BUILTINS:
            raise ValueError("Suite tasks need contracts; reference mode only supports bundled tasks")
    suite_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    output = runs / "suites" / (suite_id + ".json")
    rows = []
    planned = len(task_ids) * repeats
    result = {"id": suite_id, "mode": mode, "provider": provider, "model": model,
              "repeats": repeats, "task_ids": task_ids, "limits": vars(limits), "image": image,
              "trials": rows, "task_fingerprints": fingerprints, "status": "running",
              "summary": summarize(rows, planned)}
    atomic_json(output, result)
    try:
        for repeat in range(repeats):
            for task_id in task_ids:
                path = prepare(tasks, task_id, runs, mode, model, limits, image, provider)
                m = read_json(path / "manifest.json")
                fingerprints[task_id] = m["task_digest"]
                print(f"Trial {len(rows)+1}/{planned}: {task_id} → {path.name}", flush=True)
                outcome = execute(path)
                rows.append({"task": task_id, "repeat": repeat+1, "run_id": path.name,
                             "gate": outcome["gate"]["status"], "status": outcome["report"]["status"],
                             "tokens": outcome["report"].get("total_tokens"),
                             "environment": read_json(path / "manifest.json").get("environment")})
                result["summary"] = summarize(rows, planned)
                atomic_json(output, result)
                if outcome["report"].get("reason") == "interrupted_by_user":
                    raise KeyboardInterrupt
    except KeyboardInterrupt:
        result["status"] = "interrupted"
    except Exception as exc:
        result["status"] = "error"
        result["error_type"] = type(exc).__name__
    else:
        result["status"] = "passed" if all(r["gate"] == "passed" for r in rows) else "failed"
    result["summary"] = summarize(rows, planned)
    result = sign_document(result)
    atomic_json(output, result)
    return {**result, "suite_file": str(output)}


def compare_suites(left_file, right_file):
    a, b = read_json(left_file), read_json(right_file)
    if not verify_document(a) or not verify_document(b):
        raise ValueError("Suite signature is missing or invalid")
    comparable = all(a.get(k) == b.get(k) and a.get(k) is not None
                     for k in ("mode", "repeats", "task_ids", "limits", "task_fingerprints"))
    if not all(x.get("status") in {"passed", "failed"} for x in (a, b)):
        comparable = False
    def refresh(data, source):
        rows = []
        seen = set()
        root = source.parent.parent
        for row in data["trials"]:
            from .core import ID
            if not ID.fullmatch(row["run_id"]):
                raise ValueError("Invalid suite run reference")
            pair = (row["task"], row["repeat"])
            if pair in seen or row["task"] not in data["task_ids"] or not 1 <= row["repeat"] <= data["repeats"]:
                raise ValueError("Duplicate/unexpected trial")
            seen.add(pair)
            folder = root / row["run_id"]
            manifest = read_json(folder / "manifest.json")
            if manifest["task_digest"] != data["task_fingerprints"][row["task"]]:
                raise ValueError("Suite task mismatch")
            rows.append({**row, "gate": evaluate(folder)["status"], "environment": manifest.get("environment")})
        return rows
    ar, br = refresh(a, left_file), refresh(b, right_file)
    comparable = comparable and len(ar) == len(br) == len(a["task_ids"])*a["repeats"]
    comparable = comparable and all(x["environment"] and x["environment"] == y["environment"] for x,y in zip(ar,br))
    asummary, bsummary = summarize(ar, len(ar)), summarize(br, len(br))
    return {"comparable": comparable, "baseline": asummary, "candidate": bsummary,
            "regressions": [task for task in a["task_ids"] if comparable
                            and bsummary["per_task"][task]["passed"] < asummary["per_task"][task]["passed"]],
            "caveat": "重新检查每次运行凭据。少量重复只提供描述性结果，不证明统计显著提升。"}
