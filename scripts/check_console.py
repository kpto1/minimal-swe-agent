"""Browser regression with an explicit fake executor, no model/Docker calls."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from playwright.sync_api import sync_playwright, expect
from agentpact.core import atomic_json, read_json
from agentpact.gate import evaluate
from agentpact.server import Store, Server
from swe_agent.models import ScriptedModel
from swe_agent.runner import Limits, run_agent
from test_runner import FakeSandbox
from test_agentpact import attach_fake_assurance


def fixture_executor(folder, cancel):
    atomic_json(folder / "state.json", {"status": "running", "reason": "浏览器测试专用假执行器"})
    if cancel.wait(.7):
        atomic_json(folder / "state.json", {"status": "cancelled", "reason": "浏览器测试已取消"})
        return
    m = read_json(folder / "manifest.json")
    report = run_agent(ScriptedModel(), FakeSandbox(), folder / "workspace", folder,
                       read_json(folder / "original.json"), m["task"], folder / "acceptance",
                       Limits(**m["limits"]), cancelled=cancel.is_set)
    if report["status"] == "verified":
        attach_fake_assurance(folder)
    atomic_json(folder / "gate.json", evaluate(folder))
    atomic_json(folder / "state.json", {"status": report["status"], "reason": report["reason"]})


def main():
    output = ROOT / "test-results"
    output.mkdir(exist_ok=True)
    if (ROOT / ".playwright").is_dir():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".playwright"))
    with tempfile.TemporaryDirectory() as temporary:
        store = Store(Path(temporary), ROOT / "tasks", fixture_executor)
        server = Server(("127.0.0.1", 0), store)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        errors = []
        try:
            with patch("agentpact.server.environment", return_value={
                "docker": {"ok": True}, "sdk": True, "api_key_present": False,
                "deepseek_key_present": False, "model": "unused", "deepseek_model": "deepseek-flash",
                "provider": "deepseek",
            }), patch("agentpact.sealing.KEY_PATH", Path(temporary) / "test-only-key"), sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                context = browser.new_context(viewport={"width": 1440, "height": 1000})
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{server.server_port}")
                expect(page.locator("#health")).to_contain_text("Docker")
                expect(page.locator("#task option")).to_have_count(3)
                page.get_by_role("button", name="开始运行").click()
                expect(page.locator("#detail .detail-head")).to_contain_text("验收通过", timeout=15000)
                expect(page.locator(".gate-row")).to_have_count(14)
                assert page.locator(".gate-row.fail").count() == 0
                expect(page.locator(".requirement-row")).to_have_count(5)
                expect(page.locator("#detail")).to_contain_text("re.sub")
                page.locator(".event summary").first.click()
                first_id = page.locator("#detail .run-id").inner_text()
                page.reload()
                expect(page.locator("#detail .run-id")).to_have_text(first_id)
                with page.expect_download() as downloading:
                    page.get_by_role("link", name="导出证据 ZIP").click()
                artifact = Path(temporary) / "evidence.zip"
                downloading.value.save_as(artifact)
                with zipfile.ZipFile(artifact) as archive:
                    assert "gate.json" in archive.namelist()
                    assert {"contract.json", "recheck.json", "receipt.json"} <= set(archive.namelist())
                    assert not any(name.endswith(".key") for name in archive.namelist())
                    assert json.loads(archive.read("gate.json"))["status"] == "passed"
                    assert not any(".env" in name for name in archive.namelist())
                page.locator(".budget summary").click()
                page.locator("#steps").fill("1")
                page.get_by_role("button", name="开始运行").click()
                expect(page.locator("#detail .detail-head")).to_contain_text("未完成", timeout=15000)
                second_id = page.locator("#detail .run-id").inner_text()
                expect(page.locator("#detail")).to_contain_text("阻止")
                page.locator("#baseline").select_option(first_id)
                page.locator("#candidate").select_option(second_id)
                page.get_by_role("button", name="比较运行").click()
                expect(page.locator("#comparison")).to_contain_text("禁止直接作回归结论")
                page.locator("#steps").fill("30")
                page.get_by_role("button", name="开始运行").click()
                page.get_by_role("button", name="取消运行", exact=True).click()
                expect(page.locator("#detail .detail-head")).to_contain_text("已取消", timeout=15000)
                page.locator("#filter").fill("no-such-run")
                expect(page.locator("#runs")).to_contain_text("没有匹配")
                page.locator("#filter").fill("")
                page.locator('[data-id="' + first_id + '"]').click()
                expect(page.locator("#detail .detail-head")).to_contain_text("验收通过")
                page.screenshot(path=str(output / "console-desktop.png"), full_page=True)
                page.set_viewport_size({"width": 390, "height": 844})
                page.screenshot(path=str(output / "console-mobile.png"), full_page=True)
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                assert not errors, errors
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
            store.close()
            thread.join()
    print("PASS: browser launch, timeline, gate, patch, reload, export, failure, comparison, cancel, filter, mobile. Explicit fake executor.")


if __name__ == "__main__":
    main()
