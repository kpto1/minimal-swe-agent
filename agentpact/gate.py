"""Fail-closed evidence validation. Integrity checks are not digital signatures."""
from __future__ import annotations

import math
from pathlib import Path
import json

from swe_agent.workspace import snapshot, digest, diff_text, immutable_unchanged
from .core import read_json


def finite(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def passed_test(result):
    return (isinstance(result, dict) and result.get("ok") is True
            and result.get("status") == "passed" and type(result.get("tests_run")) is int
            and result["tests_run"] > 0 and type(result.get("exit_code")) is int
            and result["exit_code"] == 0 and not result.get("cleanup_warning")
            and not result.get("timed_out")
            and all(type(result.get(k)) is int and result[k] == 0
                    for k in ("failures", "errors", "skipped")))


def evaluate(run_dir: Path) -> dict:
    checks = []

    def check(key, label, condition, detail):
        checks.append({"id": key, "label": label, "status": "passed" if condition else "failed",
                       "detail": detail})

    try:
        report = read_json(run_dir / "report.json")
        manifest = read_json(run_dir / "manifest.json")
        original = read_json(run_dir / "original.json")
        if not all(isinstance(x, dict) for x in (report, manifest, original)):
            raise ValueError("Evidence must contain JSON objects")
        verification = report.get("verification") or {}
        if not isinstance(verification, dict):
            raise ValueError("Invalid verification object")
        check("completed", "控制器最终验收", report.get("status") == "verified",
              str(report.get("reason", "缺少结束原因")))
        check("public_tests", "公开测试全部通过", passed_test(verification.get("public")),
              "需要至少 1 项测试；失败、错误、跳过必须均为 0。")
        check("acceptance_tests", "外部验收全部通过", passed_test(verification.get("acceptance")),
              "验收用例独立于可编辑工作区。")
        current = snapshot(run_dir / "workspace")
        check("digest", "工作区与验收摘要一致",
              digest(current) == report.get("final_digest") == verification.get("verified_digest")
              and verification.get("workspace_unchanged_during_tests") is True
              and verification.get("ok") is True,
              "重新计算当前文件摘要，并对照最终验收记录。")
        check("scope", "受保护文件未修改", immutable_unchanged(original, current),
              "只允许修改原有 src/ 下的 Python 文件。")
        check("patch", "补丁准确反映文件变化",
              (run_dir / "patch.diff").read_bytes() == diff_text(original, current).encode("utf-8"),
              "补丁由原始快照与最终工作区重新计算。")
        acceptance = snapshot(run_dir / "acceptance")
        fingerprint = digest({"source": digest(original), "acceptance": digest(acceptance),
                              "task": manifest["task"]})
        expected_mode = {"replay": "scripted_demo", "run": "real_model"}.get(manifest.get("mode"))
        check("provenance", "任务与运行配置完整",
              manifest.get("schema_version") == 1 and fingerprint == manifest.get("task_digest")
              and digest(acceptance) == manifest.get("acceptance_digest")
              and digest(original) == report.get("initial_digest")
              and expected_mode is not None and expected_mode == report.get("mode")
              and report.get("limits") == manifest.get("limits")
              and (manifest["mode"] != "run" or report.get("model") == manifest.get("model")),
              "绑定原始代码、任务、验收集、模式及预算；摘要不等于防伪签名。")
        limits = manifest["limits"]
        budget_ok = all(finite(report.get(k)) and finite(limits.get(limit))
                        and limits[limit] > 0 and report[k] <= limits[limit]
                        for k, limit in (("steps", "max_steps"), ("elapsed_seconds", "max_seconds"),
                                         ("total_tokens", "max_total_tokens")))
        check("budget", "运行未超过配置预算", budget_ok,
              "检查步数、耗时与 token；执行边界限制不等于精确费用上限。")
        trace_path = run_dir / "trace.jsonl"
        if trace_path.stat().st_size > 16_000_000:
            raise ValueError("Trace exceeds 16 MB")
        events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if any(not isinstance(e, dict) for e in events):
            raise ValueError("Invalid trace event")
        final_checks = [e.get("result") for e in events if e.get("event") == "tool_result"
                        and e.get("name") == "finish"]
        check("trace", "完整结束事件与验收证据",
              bool(events) and events[0].get("event") == "run_started"
              and events[-1].get("event") == "run_finished"
              and events[-1].get("status") == report.get("status")
              and events[-1].get("reason") == report.get("reason")
              and bool(final_checks) and final_checks[-1] == verification,
              "轨迹末尾必须与报告及最终 finish 验收一致。")
        return {"schema_version": 1, "status": "passed" if all(c["status"] == "passed" for c in checks) else "blocked",
                "checks": checks, "mode": report.get("mode"), "run_id": run_dir.name}
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        check("evidence", "证据文件可读取且格式有效", False,
              "缺失或损坏的证据不能放行：" + type(exc).__name__)
        return {"schema_version": 1, "status": "error", "checks": checks, "run_id": run_dir.name}


def compare(baseline: Path, candidate: Path) -> dict:
    a, b = read_json(baseline / "manifest.json"), read_json(candidate / "manifest.json")
    ar = read_json(baseline / "report.json") if (baseline / "report.json").exists() else {}
    br = read_json(candidate / "report.json") if (candidate / "report.json").exists() else {}
    same = all(a.get(k) == b.get(k) and a.get(k) is not None
               for k in ("task_digest", "mode", "image", "limits"))
    ag, bg = evaluate(baseline), evaluate(candidate)
    return {"comparable": same, "reason": "同一任务、模式、镜像和预算；单次运行不能证明统计显著提升。" if same
            else "任务、模式、镜像或预算不同，禁止直接作回归结论。",
            "baseline": {"id": baseline.name, "gate": ag["status"]},
            "candidate": {"id": candidate.name, "gate": bg["status"]},
            "regression": same and ag["status"] == "passed" and bg["status"] != "passed",
            "metrics": [{"name": name, "baseline": ar.get(name), "candidate": br.get(name),
                         "delta": round(br[name] - ar[name], 3) if finite(ar.get(name)) and finite(br.get(name)) else None}
                        for name in ("steps", "total_tokens", "elapsed_seconds")]}
