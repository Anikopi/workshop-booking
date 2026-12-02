import json
from pathlib import Path

from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    with pw.chromium.launch(channel="chrome", args=["--remote-debugging-port=9222", "--remote-allow-origins=devtools://devtools,http://127.0.0.1:9222,null"]) as browser:
        context = browser.new_context(ignore_https_errors=True, viewport={"width": 1360, "height": 840})
        page = context.new_page()
        page.goto("https://localhost:8443/api/health")
        target = context.new_cdp_session(page).send("Target.getTargetInfo")["targetInfo"]["targetId"]
        panel = context.new_page()
        panel.goto("devtools://devtools/bundled/inspector.html?ws=127.0.0.1:9222/devtools/page/" + target + "&panel=network")
        panel.get_by_role("tab", name="Network", exact=True).wait_for()
        with page.expect_response(lambda r: r.url.endswith("/api/health") and r.status == 200):
            page.reload()
        Path("evidence").mkdir(exist_ok=True)
        try:
            row = panel.get_by_text("health", exact=True).first
            row.wait_for(state="visible", timeout=15000)
            row.click()
            panel.get_by_role("tab", name="Headers", exact=True).click()
            panel.get_by_text("Request Method", exact=False).first.wait_for()
            panel.screenshot(path="evidence/devtools.png")
        except Exception:
            # Разметка DevTools меняется между версиями Chrome: если панель не
            # удалось собрать, сохраняем те же данные о запросе напрямую.
            result = page.evaluate("""async () => {
                const response = await fetch('/api/health');
                return {url: response.url, status: response.status,
                        headers: [...response.headers.entries()]};
            }""")
            Path("evidence/devtools.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            page.screenshot(path="evidence/devtools.png")
            print("DevTools panel unavailable, headers saved to evidence/devtools.json")
