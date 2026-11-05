"""Trusted local task configuration and reproducible run preparation."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from datetime import datetime, timezone

from swe_agent.cli import ROOT, DEFAULT_MODEL
from swe_agent.models import OpenAIModel, ScriptedModel
from swe_agent.runner import Limits, run_agent
from swe_agent.sandbox import DockerSandbox
from swe_agent.workspace import snapshot, digest, make_run

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".write-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_json(path: Path):
    if path.stat().st_size > 8_000_000:
        raise ValueError("JSON file exceeds 8 MB")
    return json.loads(path.read_text(encoding="utf-8"))


def load_env(path: Path = ROOT / ".env") -> None:
    """Only recognized settings; never evaluate shell syntax or replace host settings."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if separator and key.strip() in {"OPENAI_API_KEY", "OPENAI_MODEL", "AGENT_PROVIDER",
                                        "DEEPSEEK_API_KEY", "DEEPSEEK_MODEL"}:
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def task_catalog(folder: Path) -> list[dict]:
    result = []
    for path in sorted(folder.glob("*.json")):
        if not ID.fullmatch(path.stem):
            continue
        try:
            task = load_task(folder, path.stem)
            result.append({"id": path.stem, "name": task["name"],
                           "description": task["task"], "demo": path.stem == "slugify",
                           "valid": True})
        except (OSError, ValueError, KeyError, TypeError):
            result.append({"id": path.stem, "name": path.stem, "valid": False,
                           "error": "任务配置无效，请检查 JSON、路径及测试目录。"})
    return result


def load_task(folder: Path, task_id: str) -> dict:
    if not isinstance(task_id, str) or not ID.fullmatch(task_id):
        raise ValueError("Invalid task id")
    config = read_json(folder / (task_id + ".json"))
    if not isinstance(config, dict) or set(config) != {"name", "repository", "acceptance", "task_file"}:
        raise ValueError("Task must contain name, repository, acceptance, task_file")
    if any(not isinstance(v, str) or not v.strip() for v in config.values()):
        raise ValueError("Task values must be nonempty strings")
    repo = (folder / config["repository"]).resolve()
    acceptance = (folder / config["acceptance"]).resolve()
    task_file = (folder / config["task_file"]).resolve()
    if not (repo / "src").is_dir() or not (repo / "tests").is_dir():
        raise ValueError("Repository requires src/ and tests/")
    if acceptance == repo or acceptance.is_relative_to(repo):
        raise ValueError("Acceptance must be outside the agent workspace")
    source = snapshot(repo)
    tests = snapshot(acceptance)
    if not any(p.startswith("tests/") and Path(p).name.startswith("test_") and p.endswith(".py") for p in source):
        raise ValueError("No public unittest tests found")
    if not any(Path(p).name.startswith("test_") and p.endswith(".py") for p in tests):
        raise ValueError("No acceptance unittest tests found")
    if task_file.stat().st_size > 32_000:
        raise ValueError("Task description exceeds 32 KB")
    task = task_file.read_text(encoding="utf-8").strip()
    if not task:
        raise ValueError("Task description is empty")
    return {**config, "id": task_id, "repo": repo, "acceptance_path": acceptance,
            "task": task, "source": source, "acceptance_files": tests}


def provenance() -> dict:
    try:
        revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                  capture_output=True, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        revision = ""
    files = {}
    for directory in ("swe_agent", "agentpact", "harness"):
        for path in sorted((ROOT / directory).rglob("*.py")):
            files[path.relative_to(ROOT).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"revision": revision or "unknown", "implementation_digest": digest(files)}


def prepare(folder: Path, task_id: str, runs: Path, mode: str, model: str,
            limits: Limits, image: str, provider: str = "openai") -> Path:
    if mode not in {"replay", "run"}:
        raise ValueError("Mode must be replay or run")
    if provider not in {"openai", "deepseek"}:
        raise ValueError("Unsupported provider")
    task = load_task(folder, task_id)
    if mode == "replay" and (task_id != "slugify" or task["source"] != snapshot(ROOT / "examples/buggy_repo")):
        raise ValueError("Scripted replay supports the unchanged bundled slugify task only")
    if not isinstance(model, str) or not model.strip() or len(model) > 160:
        raise ValueError("Model name must contain 1–160 characters")
    DockerSandbox(image=image)
    run_dir, workspace, original = make_run(task["repo"], runs)
    for name, content in task["acceptance_files"].items():
        path = run_dir / "acceptance" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
    atomic_json(run_dir / "original.json", original)
    task_digest = digest({"source": digest(original), "acceptance": digest(task["acceptance_files"]),
                          "task": task["task"]})
    atomic_json(run_dir / "manifest.json", {
        "schema_version": 1, "id": run_dir.name, "task_id": task_id,
        "task_name": task["name"], "task": task["task"], "task_digest": task_digest,
        "acceptance_digest": digest(task["acceptance_files"]),
        "mode": mode, "provider": provider, "model": model.strip(), "image": image, "limits": vars(limits),
        "created_at": datetime.now(timezone.utc).isoformat(), **provenance(),
    })
    atomic_json(run_dir / "state.json", {"status": "queued", "reason": "等待执行"})
    return run_dir


def environment(image="python:3.12-slim") -> dict:
    return {"docker": DockerSandbox(image=image).check(),
            "sdk": importlib.util.find_spec("openai") is not None,
            "api_key_present": bool(os.getenv("OPENAI_API_KEY", "").strip()),
            "model": os.getenv("OPENAI_MODEL", DEFAULT_MODEL),
            "deepseek_key_present": bool(os.getenv("DEEPSEEK_API_KEY", "").strip()),
            "deepseek_model": os.getenv("DEEPSEEK_MODEL", "deepseek-flash"),
            "provider": os.getenv("AGENT_PROVIDER", "openai")}


def execute(run_dir: Path, cancel=None) -> dict:
    from .gate import evaluate
    manifest = read_json(run_dir / "manifest.json")
    atomic_json(run_dir / "state.json", {"status": "running", "reason": "正在检查环境"})
    model = None
    try:
        if cancel and cancel.is_set():
            raise InterruptedError()
        sandbox = DockerSandbox(image=manifest["image"], output_dir=run_dir / "test-logs")
        checked = sandbox.check()
        if not checked["ok"]:
            raise RuntimeError("Docker 检查失败。启动 Linux 容器引擎并拉取配置镜像后重试。")
        if manifest["mode"] == "run":
            key = "DEEPSEEK_API_KEY" if manifest.get("provider") == "deepseek" else "OPENAI_API_KEY"
            if not os.getenv(key, "").strip():
                raise RuntimeError("缺少 " + key + "，请配置项目 .env 后重启控制台。")
            if importlib.util.find_spec("openai") is None:
                raise RuntimeError("缺少模型 SDK，请安装 requirements.txt。")
            if manifest.get("provider") == "deepseek":
                from swe_agent.deepseek import DeepSeekModel
                model = DeepSeekModel(manifest["model"])
            else:
                model = OpenAIModel(manifest["model"])
        else:
            model = ScriptedModel()
        report = run_agent(model, sandbox, run_dir / "workspace", run_dir,
                           read_json(run_dir / "original.json"), manifest["task"],
                           run_dir / "acceptance", Limits(**manifest["limits"]),
                           cancelled=cancel.is_set if cancel else None)
    except Exception as exc:
        reason = ("cancelled_by_user" if isinstance(exc, InterruptedError) else
                  str(exc) if isinstance(exc, RuntimeError) and not isinstance(exc.__cause__, Exception) else
                  "启动失败：" + type(exc).__name__)
        # SDK errors can include request data: expose only their type.
        if not isinstance(exc, (RuntimeError, InterruptedError)):
            reason = "启动失败：" + type(exc).__name__
        report = {"status": "cancelled" if isinstance(exc, InterruptedError) else "environment_error",
                  "reason": reason, "mode": "scripted_demo" if manifest["mode"] == "replay" else "real_model",
                  "steps": 0, "total_tokens": 0}
        atomic_json(run_dir / "report.json", report)
    finally:
        client = getattr(model, "client", None)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
    gate = evaluate(run_dir)
    atomic_json(run_dir / "gate.json", gate)
    atomic_json(run_dir / "state.json", {"status": report["status"], "reason": report["reason"]})
    return {"report": report, "gate": gate}
