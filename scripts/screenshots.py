"""Скриншоты-доказательства для отчётов: афиша, кабинет, запись, /docs (Swagger UI).

Запуск: .venv/Scripts/python scripts/screenshots.py
Поднимает приложение на временной SQLite и fakeredis, проходит сценарии
в Chromium (Playwright) и складывает PNG в evidence/screenshots/.
"""
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from wsgiref.simple_server import WSGIServer, WSGIRequestHandler, make_server

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fakeredis import FakeRedis
from playwright.sync_api import sync_playwright

from application import create_app
from database import Database
from jobs import QUEUE, deliver, publish_due

OUT = ROOT / "evidence" / "screenshots"
BASE = "http://127.0.0.1:8123"
PASSWORD = "screenshot-password"


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def serve(app):
    server = make_server("127.0.0.1", 8123, app, server_class=WSGIServer, handler_class=Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def shot(page, name):
    page.screenshot(path=str(OUT / name), full_page=False)
    print("saved", name)


def register(page, handle):
    page.fill("#account input[name=handle]", handle)
    page.fill("#account input[name=password]", PASSWORD)
    page.click("#account button[value=register]")
    page.wait_for_selector("#profile:not([hidden])")


def future_local(days=10, hour=18):
    return (datetime.now() + timedelta(days=days)).replace(hour=hour, minute=0).strftime("%Y-%m-%dT%H:%M")


def docs_execute(page, op_id, name, fill=None):
    op = page.locator("#" + op_id)
    op.locator(".opblock-summary").click(force=True)
    if not op.locator(".execute").count():
        op.locator(".try-out__btn").click(force=True)
    if fill:
        for selector, value in fill:
            op.locator(selector).fill(value, force=True)
    op.locator(".execute").click(force=True)
    op.locator(".live-responses-table").wait_for()
    time.sleep(0.4)
    op.screenshot(path=str(OUT / name))
    print("saved", name)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = TemporaryDirectory()
    db = Database("sqlite:///" + (Path(tmp.name) / "shots.db").as_posix())
    queue = FakeRedis(decode_responses=True)
    server = serve(create_app(db, queue))

    with sync_playwright() as p:
        browser = p.chromium.launch()
        view = {"width": 1440, "height": 900}

        # --- Лаба 1-2: афиша и публикация занятия ---
        host_ctx = browser.new_context(viewport=view)
        host = host_ctx.new_page()
        host.goto(BASE + "/")
        host.wait_for_selector("#calendar-note")
        shot(host, "lab01_home.png")

        register(host, "studio_host")
        shot(host, "lab06_cabinet.png")

        host.click("#profile details summary")
        host.fill("#create input[name=title]", "Линогравюра на бумаге")
        host.fill("#create input[name=starts]", future_local())
        host.fill("#create input[name=capacity]", "1")
        host.click("#create button")
        host.wait_for_selector(".card")
        shot(host, "lab02_create_workshop.png")

        # --- Лаба 2/6/10: запись участника и уведомление ---
        guest_ctx = browser.new_context(viewport=view)
        guest = guest_ctx.new_page()
        guest.goto(BASE + "/")
        guest.wait_for_selector(".card")
        register(guest, "guest_user")
        guest.click(".card .booking button")
        guest.wait_for_selector("#mine li span")
        shot(guest, "lab02_booking.png")

        publish_due(db, queue, int(time.time()))
        event_id = queue.blpop(QUEUE, timeout=2)[1]
        assert deliver(db, event_id)
        guest.click("#refresh")
        guest.wait_for_selector("#notices li:has-text('Запись подтверждена')")
        shot(guest, "lab10_notification.png")

        # --- Лаба 3: мест нет для третьего участника ---
        third_ctx = browser.new_context(viewport=view)
        third = third_ctx.new_page()
        third.goto(BASE + "/")
        third.wait_for_selector(".card .booking button[disabled]")
        shot(third, "lab03_no_seats.png")

        # --- Лаба 6: выход из кабинета ---
        host.click("#logout")
        host.wait_for_selector("#account:not([hidden])")
        shot(host, "lab06_logout.png")

        # --- Лаба 2-3: Swagger UI ---
        docs = browser.new_page(viewport=view)
        docs.goto(BASE + "/docs")
        docs.wait_for_selector(".swagger-ui .opblock", timeout=30000)
        time.sleep(1)
        shot(docs, "lab02_docs_overview.png")

        docs_execute(docs, "operations-default-get_api_workshops", "lab02_docs_get_200.png")
        docs_execute(docs, "operations-default-post_api_members", "lab03_docs_validation_422.png",
                     fill=[(".body-param__text", '{"handle":"ab","password":"short"}')])
        docs_execute(docs, "operations-default-get_api_workshops__wid_", "lab03_docs_get_404.png",
                     fill=[("input[placeholder='wid']", "missing")])

        browser.close()
    server.shutdown()
    db.engine.dispose()
    tmp.cleanup()
    print("done ->", OUT)


if __name__ == "__main__":
    main()
