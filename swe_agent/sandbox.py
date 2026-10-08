"""Run repository tests in an already-installed, restricted Docker image.

This teaching sandbox limits the test process, but its JSON report is not a
tamper-proof evaluation protocol for deliberately malicious test code.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid


RESULT_PREFIX = "SWE_AGENT_RESULT "
MAX_LOG_BYTES = 2 * 1024 * 1024
MAX_RETURN_CHARS = 12_000


def _docker_env() -> dict[str, str]:
    """Do not pass model credentials to even the host Docker client."""
    allowed = {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
        "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
        "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH", "XDG_RUNTIME_DIR", "LANG", "LC_ALL",
    }
    return {key: value for key, value in os.environ.items() if key.upper() in allowed}


def _excerpt(path: Path) -> str:
    """Read a bounded tail, never load an unbounded subprocess log in memory."""
    with path.open("rb") as stream:
        size = path.stat().st_size
        stream.seek(max(0, size - MAX_RETURN_CHARS * 4))
        result = stream.read(MAX_RETURN_CHARS * 4).decode("utf-8", errors="replace")
    if len(result) > MAX_RETURN_CHARS or size > MAX_RETURN_CHARS * 4:
        return "[earlier output omitted; see log files]\n" + result[-MAX_RETURN_CHARS:]
    return result


class DockerSandbox:
    def __init__(
        self,
        image: str = "python:3.12-slim",
        timeout: float = 30,
        output_dir: Path | None = None,
    ) -> None:
        if not image or image.startswith("-") or any(char.isspace() for char in image):
            raise ValueError("image must be a Docker image name, not an option")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number")
        self.image = image
        self.timeout = timeout
        self.output_dir = Path(output_dir) if output_dir is not None else None

    def check(self) -> dict:
        if not shutil.which("docker"):
            return {"ok": False, "error": "Docker CLI was not found. Install Docker Desktop.", "image": self.image}
        commands = [
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            ["docker", "image", "inspect", "--format", "{{.Id}}", self.image],
        ]
        for index, command in enumerate(commands):
            try:
                result = subprocess.run(
                    command, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=10, shell=False, env=_docker_env(),
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return {"ok": False, "error": str(exc), "image": self.image}
            if result.returncode != 0:
                hint = (
                    "Docker engine is unavailable. Start Docker Desktop."
                    if index == 0 else
                    f"Image {self.image!r} is not installed; pull it explicitly before running the agent."
                )
                return {"ok": False, "error": hint + "\n" + result.stderr[-2000:], "image": self.image}
        return {"ok": True, "error": None, "image": self.image}

    @staticmethod
    def _directory(path: Path, label: str) -> Path:
        resolved = Path(path).resolve()
        if "," in str(resolved):
            raise ValueError(f"{label} path contains a comma, which Docker --mount cannot safely represent")
        if not resolved.is_dir():
            raise ValueError(f"{label} directory does not exist: {resolved}")
        return resolved

    def _command(self, workspace: Path, acceptance_dir: Path | None, name: str) -> list[str]:
        workspace = self._directory(workspace, "workspace")
        harness = self._directory(Path(__file__).resolve().parents[1] / "harness", "harness")
        if not (harness / "test_driver.py").is_file():
            raise ValueError("Trusted test driver is missing")
        command = [
            "docker", "run", "--rm", "--name", name, "--pull", "never",
            "--network", "none", "--user", "65534:65534", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--cpus", "1", "--memory", "256m", "--pids-limit", "64",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m", "--log-driver", "none",
            "--mount", f"type=bind,source={workspace},target=/workspace,readonly",
            "--mount", f"type=bind,source={harness},target=/harness,readonly",
        ]
        tests_path = "/workspace/tests"
        if acceptance_dir is not None:
            acceptance = self._directory(acceptance_dir, "acceptance")
            command.extend(["--mount", f"type=bind,source={acceptance},target=/acceptance,readonly"])
            tests_path = "/acceptance"
        command.extend([
            "--workdir", "/workspace", "--entrypoint", "python", self.image,
            "-I", "-B", "-S", "/harness/test_driver.py",
            "--workspace", "/workspace", "--tests", tests_path,
        ])
        return command

    @staticmethod
    def _remove_container(name: str) -> bool:
        try:
            result = subprocess.run(
                ["docker", "rm", "-f", name], stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                timeout=10, shell=False, env=_docker_env(),
            )
            # Other exit-1 errors (for example a disconnected daemon) do not
            # confirm cleanup. The name came from uuid, not repository content.
            return result.returncode == 0 or "No such container" in result.stderr
        except (OSError, subprocess.TimeoutExpired):
            return False

    def run_tests(self, workspace: Path, acceptance_dir: Path | None = None) -> dict:
        base = {
            "ok": False, "status": "environment_error", "exit_code": None,
            "stdout": "", "stderr": "", "timed_out": False,
            "tests_run": 0, "failures": 0, "errors": 0, "skipped": 0,
        }
        name = "swe-agent-" + uuid.uuid4().hex
        try:
            command = self._command(workspace, acceptance_dir, name)
            folder = self.output_dir or Path(tempfile.mkdtemp(prefix="swe-agent-logs-"))
            folder = folder.resolve()
            folder.mkdir(parents=True, exist_ok=True)
            stdout_path = folder / f"{name}.stdout.log"
            stderr_path = folder / f"{name}.stderr.log"
        except (OSError, ValueError) as exc:
            return {**base, "stderr": str(exc)}

        base.update({"log_path": str(stdout_path), "stderr_log_path": str(stderr_path)})
        process = None
        stopped = None
        cleanup_ok = True
        execution_error = False
        try:
            with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
                process = subprocess.Popen(
                    command, stdout=out, stderr=err, stdin=subprocess.DEVNULL,
                    shell=False, env=_docker_env(),
                )
                deadline = time.monotonic() + self.timeout
                while True:
                    return_code = process.poll()
                    if stdout_path.stat().st_size + stderr_path.stat().st_size > MAX_LOG_BYTES:
                        stopped = "output_limit"
                        break
                    if return_code is not None:
                        break
                    if time.monotonic() >= deadline:
                        stopped = "timeout"
                        break
                    time.sleep(0.05)
                if stopped:
                    # Stop the container first; the finally block also stops the
                    # client and retries targeted cleanup after the client exits.
                    self._remove_container(name)
        except (OSError, subprocess.TimeoutExpired) as exc:
            execution_error = True
            base["stderr"] = str(exc)
        finally:
            if process is not None:
                try:
                    if process.poll() is None:
                        try:
                            process.kill()
                        except ProcessLookupError:
                            pass  # The client exited between poll() and kill().
                    process.wait(timeout=5)
                    base["exit_code"] = process.returncode
                except (OSError, subprocess.TimeoutExpired) as exc:
                    execution_error = True
                    base["stderr"] += "\nDocker client cleanup failed: " + str(exc)
                finally:
                    # A failed client kill/wait must never bypass container removal.
                    cleanup_ok = self._remove_container(name)

        try:
            base["stdout"] = _excerpt(stdout_path) if stdout_path.exists() else ""
            captured_error = _excerpt(stderr_path) if stderr_path.exists() else ""
            base["stderr"] = (base["stderr"] + "\n" + captured_error).strip()
            # Include bytes written between the last poll and client termination.
            size = sum(path.stat().st_size for path in (stdout_path, stderr_path) if path.exists())
            if size > MAX_LOG_BYTES and stopped is None:
                stopped = "output_limit"
        except OSError as exc:
            execution_error = True
            base["stderr"] += "\nCould not read test logs: " + str(exc)
        if not cleanup_ok:
            base["cleanup_warning"] = f"Could not confirm cleanup; inspect container {name} in Docker Desktop."
        if stopped == "timeout":
            return {**base, "status": "timeout", "timed_out": True, "reason": stopped}
        if stopped == "output_limit":
            return {**base, "reason": stopped, "stderr": base["stderr"] + "\nTest output exceeded the log size limit."}
        if not cleanup_ok or execution_error:
            return {**base, "reason": "cleanup_failed" if not cleanup_ok else "execution_error"}

        try:
            # Parse the bounded full log, not the model-facing tail: otherwise
            # an earlier duplicate sentinel could disappear from validation.
            with stdout_path.open("rb") as stream:
                raw = stream.read(MAX_LOG_BYTES + 1)
            if len(raw) > MAX_LOG_BYTES:
                raise ValueError("Test output exceeded the log size limit.")
            reports = [line[len(RESULT_PREFIX):] for line in raw.decode("utf-8", errors="replace").splitlines()
                       if line.startswith(RESULT_PREFIX)]
            if len(reports) != 1:
                raise ValueError("Expected one test-driver report; Docker or the test process may have failed.")
            report = json.loads(reports[0])
            counts = ("tests_run", "failures", "errors", "skipped")
            if not isinstance(report, dict) or any(type(report.get(key)) is not int or report[key] < 0 for key in counts):
                raise ValueError("Malformed test-driver report")
            if not isinstance(report.get("status"), str) or report["status"] not in {"passed", "failed", "environment_error"}:
                raise ValueError("Unknown test-driver report status")
            base.update({key: report[key] for key in counts})
            if report.get("status") == "environment_error":
                base["stderr"] += "\n" + str(report.get("error", "Test discovery failed."))
                return base
            if base["exit_code"] not in {0, 1}:
                base["stderr"] += f"\nDocker/test process exited unexpectedly: {base['exit_code']}"
                return base
            passed = (
                base["exit_code"] == 0 and report.get("status") == "passed"
                and base["tests_run"] > 0
                and base["failures"] == base["errors"] == base["skipped"] == 0
            )
            return {**base, "ok": passed, "status": "passed" if passed else "failed"}
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            return {**base, "stderr": base["stderr"] + "\n" + str(exc)}
