"""Fresh patch reconstruction, immutable Docker identity, external black-box grading."""
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import time
import platform
import hashlib
from importlib.metadata import version, PackageNotFoundError

from swe_agent.sandbox import DockerSandbox, _docker_env, MAX_LOG_BYTES
from swe_agent.workspace import snapshot, digest, immutable_unchanged
from .contracts import validate, inputs, grade


def pinned_environment(image):
    DockerSandbox(image=image)  # image argument validation before invoking Docker
    result = subprocess.run(["docker", "image", "inspect", "--format", "{{json .}}", image],
                            capture_output=True, text=True, encoding="utf-8", timeout=15, env=_docker_env())
    if result.returncode:
        raise ValueError("Cannot resolve local Docker image identity")
    info = json.loads(result.stdout)
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", info.get("Id", "")):
        raise ValueError("Invalid Docker image ID")
    try:
        sdk = version("openai")
    except PackageNotFoundError:
        sdk = "not-installed"
    from .core import ROOT
    lock = ROOT / "requirements-lock.txt"
    versions = {}
    for line in lock.read_text(encoding="utf-8").splitlines():
        if "==" not in line or line.startswith("#"):
            continue
        package = line.split("==")[0]
        try:
            versions[package] = version(package)
        except PackageNotFoundError:
            versions[package] = "not-installed"
    return {"image_id": info["Id"], "repo_digests": info.get("RepoDigests") or [],
            "os": info["Os"], "architecture": info["Architecture"],
            "host_python": platform.python_version(), "sdk": sdk,
            "dependency_lock_digest": hashlib.sha256(lock.read_bytes()).hexdigest(), "packages": versions}


def materialize(files, folder):
    for name, content in files.items():
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name or not isinstance(content, str):
            raise ValueError("Unsafe snapshot path/content")
        target = folder.joinpath(*path.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))


def apply_patch(original, patch):
    """Apply exact unified diffs to existing src Python files; no fuzzy matching."""
    result = dict(original)
    lines = patch.splitlines(keepends=True)
    i = 0
    touched = set()
    while i < len(lines):
        if not lines[i].startswith("--- a/") or i + 1 >= len(lines) or not lines[i+1].startswith("+++ b/"):
            raise ValueError("Invalid patch headers")
        name = lines[i][6:].rstrip("\r\n")
        if lines[i+1][6:].rstrip("\r\n") != name or name not in original or name in touched:
            raise ValueError("Patch paths do not match an existing source file")
        if not name.startswith("src/") or not name.endswith(".py"):
            raise ValueError("Patch changes a protected file")
        touched.add(name)
        source, output, cursor = original[name].splitlines(keepends=True), [], 0
        i += 2
        hunks = 0
        while i < len(lines) and not lines[i].startswith("--- a/"):
            match = re.fullmatch(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@[^\r\n]*\r?\n?", lines[i])
            if not match:
                raise ValueError("Invalid patch hunk")
            old_start, old_count, new_start, new_count = [int(x) for x in (match[1], match[2] or "1", match[3], match[4] or "1")]
            start = old_start - 1 if old_count else old_start
            if not cursor <= start <= len(source):
                raise ValueError("Overlapping/out-of-range hunk")
            output.extend(source[cursor:start])
            cursor = start
            if len(output) != (new_start - 1 if new_count else new_start):
                raise ValueError("Inconsistent new hunk offset")
            i += 1
            consumed = produced = 0
            while consumed < old_count or produced < new_count:
                if i >= len(lines) or not lines[i] or lines[i][0] not in " +-":
                    raise ValueError("Truncated patch")
                op, value = lines[i][0], lines[i][1:]
                i += 1
                if i < len(lines) and lines[i].startswith("\\ No newline at end of file"):
                    value = value.removesuffix("\n")
                    i += 1
                if op in " -":
                    if cursor >= len(source) or source[cursor] != value:
                        raise ValueError("Patch context mismatch")
                    cursor += 1
                    consumed += 1
                if op in " +":
                    output.append(value)
                    produced += 1
                if consumed > old_count or produced > new_count:
                    raise ValueError("Patch hunk length mismatch")
            hunks += 1
        if not hunks:
            raise ValueError("Patch file contains no hunks")
        output.extend(source[cursor:])
        result[name] = "".join(output)
    return result


class ObserverSandbox(DockerSandbox):
    def __init__(self, image, request_dir, output_dir):
        super().__init__(image=image, output_dir=output_dir)
        self.request_dir = request_dir

    def _command(self, workspace, acceptance_dir, name):
        command = super()._command(workspace, None, name)
        old_mount = f"type=bind,source={workspace.resolve()},target=/workspace,readonly"
        command[command.index(old_mount)] = f"type=bind,source={(workspace / 'src').resolve()},target=/workspace/src,readonly"
        at = command.index("--workdir")
        command[at:at] = ["--mount", f"type=bind,source={self.request_dir.resolve()},target=/inputs,readonly"]
        driver = command.index("/harness/test_driver.py")
        return command[:driver] + ["/harness/observe_driver.py"]


def observe(workspace, contract, image, logs):
    validate(contract)
    with tempfile.TemporaryDirectory(prefix="agentpact-inputs-") as temp:
        folder = Path(temp)
        # Docker's non-root user needs traversal/read permission on Linux.
        folder.chmod(0o755)
        file = folder / "request.json"
        file.write_text(json.dumps(inputs(contract), ensure_ascii=False), encoding="utf-8")
        file.chmod(0o644)
        transport = ObserverSandbox(image, folder, logs).run_tests(workspace)
    if transport.get("status") != "passed":
        return {"status": "environment_error", "transport": transport, "cases": [], "requirements": []}
    try:
        log = Path(transport["log_path"])
        if log.stat().st_size > MAX_LOG_BYTES:
            raise ValueError("Oversized observations")
        reports = [line[len("AGENTPACT_OBSERVATIONS "):] for line in log.read_text(encoding="utf-8").splitlines()
                   if line.startswith("AGENTPACT_OBSERVATIONS ")]
        if len(reports) != 1:
            raise ValueError("Expected exactly one observations envelope")
        return {**grade(contract, json.loads(reports[0])), "transport": transport}
    except (OSError, ValueError, TypeError, KeyError):
        return {"status": "environment_error", "reason": "invalid_observation_protocol",
                "transport": transport, "cases": [], "requirements": []}


def fresh_verify(run_dir, sandbox_factory=DockerSandbox, observer=observe):
    from .core import read_json, atomic_json
    from .gate import passed_test
    started = time.monotonic()
    manifest = read_json(run_dir / "manifest.json")
    original = read_json(run_dir / "original.json")
    contract = validate(read_json(run_dir / "contract.json"))
    after = apply_patch(original, (run_dir / "patch.diff").read_bytes().decode("utf-8"))
    if digest(after) != read_json(run_dir / "report.json").get("final_digest") or not immutable_unchanged(original, after):
        raise ValueError("Reconstructed patch differs from verified files")
    image = manifest["environment"]["image_id"]
    with tempfile.TemporaryDirectory(prefix="fresh-", dir=run_dir) as temp:
        folder = Path(temp)
        folder.chmod(0o755)
        workspace = folder / "workspace"
        workspace.mkdir()
        materialize(after, workspace)
        sandbox = sandbox_factory(image=image, output_dir=run_dir / "test-logs" / "recheck")
        public = sandbox.run_tests(workspace)
        acceptance = sandbox.run_tests(workspace, acceptance_dir=run_dir / "acceptance") if public.get("status") in {"passed", "failed"} else None
        observation = observer(workspace, contract, image, run_dir / "test-logs" / "blackbox") if acceptance and acceptance.get("status") in {"passed", "failed"} else {"status": "environment_error"}
        unchanged = digest(snapshot(workspace)) == digest(after)
    result = {"schema_version": 1, "image_id": image, "patch_digest": __import__("hashlib").sha256((run_dir / "patch.diff").read_bytes()).hexdigest(),
              "reconstructed_digest": digest(after), "workspace_unchanged": unchanged,
              "contract_digest": digest(contract), "public": public, "acceptance": acceptance,
              "observation": observation, "elapsed_seconds": round(time.monotonic() - started, 3)}
    result["status"] = "passed" if passed_test(public) and passed_test(acceptance) and unchanged and observation["status"] == "passed" else "failed"
    atomic_json(run_dir / "recheck.json", result)
    return result
