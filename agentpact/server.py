"""Single-user loopback console. No arbitrary paths or commands accepted over HTTP."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import queue
import os
import secrets
import threading
from urllib.parse import urlparse, parse_qs
import zipfile

from swe_agent.runner import Limits
from .core import ROOT, ID, atomic_json, read_json, prepare, execute, task_catalog, environment
from .gate import evaluate, compare

ACTIVE = {"queued", "running", "cancelling"}


class RunLock:
    """OS lock is released on process death; a stale file never blocks restart."""
    def __init__(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        self.file = (folder / ".console.lock").open("a+b")
        try:
            self.file.seek(0)
            if os.name == "nt":
                import msvcrt
                if not self.file.read(1):
                    self.file.write(b"0")
                    self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise ValueError("该运行目录已被另一个控制台或 CLI 占用，请先关闭它。") from None

    def close(self):
        self.file.close()


class Store:
    def __init__(self, runs: Path, tasks: Path, executor=execute):
        self.runs, self.tasks, self.executor = runs.resolve(), tasks.resolve(), executor
        self.runs.mkdir(parents=True, exist_ok=True)
        self.instance_lock = RunLock(self.runs)
        self.lock = threading.Lock()
        self.queue = queue.Queue(maxsize=20)
        self.cancels = {}
        self.stopping = False
        # An interrupted process cannot certify its old active jobs.
        for folder in self.runs.iterdir():
            if folder.is_dir() and not folder.is_symlink():
                try:
                    state = read_json(folder / "state.json")
                    if state.get("status") in ACTIVE:
                        atomic_json(folder / "state.json", {"status": "interrupted",
                                    "reason": "服务重启，原运行未完成。请重新运行。"})
                except (OSError, ValueError, AttributeError):
                    pass
        self.worker = threading.Thread(target=self._work, daemon=True)
        self.worker.start()

    def path(self, run_id):
        if not ID.fullmatch(run_id):
            raise ValueError("Invalid run id")
        path = self.runs / run_id
        if not path.is_dir() or path.is_symlink() or path.resolve().parent != self.runs:
            raise FileNotFoundError("Run not found")
        return path

    def submit(self, payload):
        if not isinstance(payload, dict) or set(payload) - {"task_id", "mode", "model", "provider", "limits"}:
            raise ValueError("Unknown run options")
        limits = Limits(**payload.get("limits", {}))
        if limits.max_steps > 100 or limits.max_seconds > 1800 or limits.max_total_tokens > 200000:
            raise ValueError("控制台上限：100 步、1800 秒、200000 token")
        with self.lock:
            if self.stopping or self.queue.full():
                raise ValueError("队列已满或服务正在关闭")
            path = prepare(self.tasks, payload.get("task_id", "slugify"), self.runs,
                           payload.get("mode", "replay"), payload.get("model", "deepseek-flash"),
                           limits, "python:3.12-slim", payload.get("provider", "deepseek"))
            event = threading.Event()
            self.cancels[path.name] = event
            self.queue.put_nowait((path, event))
        return path.name

    def _work(self):
        while True:
            item = self.queue.get()
            if item is None:
                self.queue.task_done()
                return
            path, event = item
            try:
                if event.is_set():
                    atomic_json(path / "state.json", {"status": "cancelled", "reason": "执行前已取消"})
                else:
                    self.executor(path, event)
            except Exception as exc:
                atomic_json(path / "state.json", {"status": "error", "reason": type(exc).__name__})
            finally:
                with self.lock:
                    self.cancels.pop(path.name, None)
                self.queue.task_done()

    def cancel(self, run_id):
        path = self.path(run_id)
        with self.lock:
            event = self.cancels.get(run_id)
            if event:
                event.set()
        return {"requested": event is not None}

    def state(self, path):
        state = read_json(path / "state.json")
        if state.get("status") == "verified" and evaluate(path)["status"] != "passed":
            return {"status": "blocked", "reason": "当前门控未通过：旧版证据、缺失凭据或文件变化，请查看门控详情并重新运行。"}
        with self.lock:
            event = self.cancels.get(path.name)
            if state.get("status") in ACTIVE and event and event.is_set():
                return {"status": "cancelling", "reason": "取消已请求，将在当前受限操作结束后停止"}
        return state

    def close(self):
        with self.lock:
            self.stopping = True
            for event in self.cancels.values():
                event.set()
        self.queue.join()
        self.queue.put(None)
        self.worker.join(timeout=5)
        self.instance_lock.close()

    def listing(self):
        rows = []
        for path in sorted(self.runs.iterdir(), reverse=True):
            if not path.is_dir() or path.is_symlink():
                continue
            try:
                m, s = read_json(path / "manifest.json"), self.state(path)
                rows.append({"id": path.name, "task_name": m["task_name"], "task_id": m["task_id"],
                             "mode": m["mode"], "model": m["model"], "provider": m.get("provider"),
                             "created_at": m["created_at"], **s})
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return rows

    def detail(self, run_id):
        path = self.path(run_id)
        result = {"id": run_id, "manifest": read_json(path / "manifest.json"),
                  "state": self.state(path), "events": [], "patch": "", "report": None, "gate": None}
        for name in ("report", "progress"):
            try:
                result[name] = read_json(path / (name + ".json"))
            except FileNotFoundError:
                pass
        for name in ("contract", "recheck", "receipt"):
            try:
                result[name] = read_json(path / (name + ".json"))
            except FileNotFoundError:
                result[name] = None
        trace = path / "trace.jsonl"
        if trace.exists():
            # Stream complete lines only; a writer may currently be appending.
            with trace.open(encoding="utf-8") as stream:
                for index, line in enumerate(stream):
                    if index >= 2000:
                        break
                    try:
                        event = json.loads(line)
                        if event.get("event") == "model_response":
                            response = event.get("response", {})
                            event["response"] = {k: response.get(k) for k in ("usage", "status", "response_id")}
                            event["response"]["items"] = [i for i in response.get("items", [])
                                                           if i.get("type") == "function_call"]
                        result["events"].append(event)
                    except json.JSONDecodeError:
                        break
        if (path / "patch.diff").exists():
            result["patch"] = (path / "patch.diff").read_text(encoding="utf-8")
        if result["state"]["status"] not in ACTIVE and result["report"] is not None:
            result["gate"] = evaluate(path)
        return result


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, store):
        super().__init__(address, Handler)
        self.store = store
        self.token = secrets.token_urlsafe(32)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def send(self, status, data, content_type="application/json; charset=utf-8", filename=None):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8") if content_type.startswith("application/json") else data
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        if filename:
            self.send_header("Content-Disposition", 'attachment; filename="' + filename + '"')
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in hosts:
            self.send(403, {"error": "只接受本机地址"})
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in {"http://" + h for h in hosts}:
            self.send(403, {"error": "拒绝跨站请求"})
            return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        try:
            self.get()
        except FileNotFoundError:
            self.send(404, {"error": "记录或文件不存在"})
        except (ValueError, KeyError, TypeError):
            self.send(400, {"error": "参数或记录格式无效"})
        except OSError:
            self.send(500, {"error": "无法读取文件，请检查权限和磁盘空间"})

    def get(self):
        url = urlparse(self.path)
        path = url.path
        store = self.server.store
        if path == "/api/config":
            return self.send(200, {"token": self.server.token, "tasks": task_catalog(store.tasks),
                                  "environment": environment()})
        if path == "/api/runs":
            return self.send(200, store.listing())
        if path == "/api/compare":
            query = parse_qs(url.query)
            return self.send(200, compare(store.path(query["baseline"][0]), store.path(query["candidate"][0])))
        parts = path.strip("/").split("/")
        if len(parts) in {3, 4} and parts[:2] == ["api", "runs"]:
            folder = store.path(parts[2])
            if len(parts) == 3:
                return self.send(200, store.detail(parts[2]))
            if parts[3] == "download":
                if read_json(folder / "state.json")["status"] in ACTIVE:
                    return self.send(409, {"error": "请等待运行结束后导出"})
                output = io.BytesIO()
                # Export only evidence, never .env or source working directories.
                with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
                    for name in ("manifest.json", "report.json", "trace.jsonl", "patch.diff", "contract.json", "recheck.json", "receipt.json"):
                        file = folder / name
                        if file.is_file() and not file.is_symlink():
                            archive.write(file, name)
                    archive.writestr("gate.json", json.dumps(evaluate(folder), ensure_ascii=False, indent=2))
                    for file in sorted((folder / "test-logs").rglob("*.log")):
                        if file.is_file() and not file.is_symlink():
                            archive.write(file, file.relative_to(folder).as_posix())
                return self.send(200, output.getvalue(), "application/zip", folder.name + ".zip")
        if path == "/guide":
            return self.send(200, (ROOT / "docs/quickstart.md").read_bytes(), "text/plain; charset=utf-8")
        assets = {"/": ("index.html", "text/html; charset=utf-8"),
                  "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                  "/style.css": ("style.css", "text/css; charset=utf-8")}
        if path in assets:
            file, mime = assets[path]
            return self.send(200, (Path(__file__).parent / "web" / file).read_bytes(), mime)
        self.send(404, {"error": "不存在的地址"})

    def do_POST(self):
        # Drain bounded request bodies before rejecting authentication. Otherwise
        # closing a Windows socket with unread bytes can reset the 403 response.
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.send(400, {"error": "Content-Length 无效"})
        if not 0 < length <= 16384:
            return self.send(400, {"error": "需要小于 16 KB 的 JSON 请求"})
        raw = self.rfile.read(length)
        if not self.allowed():
            return
        if not secrets.compare_digest(self.headers.get("X-AgentPact-Token", ""), self.server.token):
            return self.send(403, {"error": "会话已失效，请刷新页面"})
        try:
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.send(400, {"error": "需要小于 16 KB 的 JSON 请求"})
            body = json.loads(raw)
            if self.path == "/api/runs":
                run_id = self.server.store.submit(body)
                return self.send(201, {"id": run_id})
            parts = self.path.strip("/").split("/")
            if len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "cancel":
                return self.send(200, self.server.store.cancel(parts[2]))
            self.send(404, {"error": "不存在的操作"})
        except (ValueError, TypeError, KeyError) as exc:
            self.send(400, {"error": str(exc)})
        except FileNotFoundError:
            self.send(404, {"error": "任务或运行记录不存在"})
        except OSError:
            self.send(500, {"error": "无法保存任务，请检查目录权限和磁盘空间"})


def serve(runs, tasks, port=8765):
    store = Store(runs, tasks)
    try:
        server = Server(("127.0.0.1", port), store)
    except Exception:
        store.close()
        raise
    print(f"AgentPact 控制台：http://127.0.0.1:{server.server_port}  按 Ctrl+C 安全停止。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("正在取消队列并等待当前受限操作结束……", flush=True)
    finally:
        server.server_close()
        store.close()
