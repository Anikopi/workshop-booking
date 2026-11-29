import os
from datetime import datetime, timedelta
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright


def run():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        page = browser.new_page(ignore_https_errors=True, viewport={"width": 1280, "height": 900})
        page.set_default_timeout(10000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(os.getenv("STUDIO_URL", "https://localhost:8443"))
        expect(page.locator("#calendar-note")).to_contain_text("пока пусто")
        assert page.locator(".poster-art").evaluate("(img) => img.complete && img.naturalWidth > 0")

        account = page.locator("#account")
        handle = "print_" + uuid4().hex[:8]
        account.get_by_label("Логин").fill(handle)
        account.get_by_label("Пароль").fill("studio-test-2026")
        account.get_by_role("button", name="Создать аккаунт").click()
        expect(page.locator("#who")).to_have_text(handle)

        page.get_by_text("Организовать занятие", exact=True).click()
        form = page.locator("#create")
        form.get_by_label("Название").fill("Линогравюра на бумаге")
        starts = datetime.now() + timedelta(days=3)
        form.get_by_label("Дата и время").fill(starts.strftime("%Y-%m-%dT%H:%M"))
        form.get_by_label("Количество мест").fill("1")
        form.get_by_role("button", name="Опубликовать").click()
        expect(page.locator(".card h3")).to_have_text("Линогравюра на бумаге")
        page.get_by_role("button", name="Записаться", exact=True).click()
        expect(page.locator("#mine")).to_contain_text("Линогравюра на бумаге")
        expect(page.get_by_role("button", name="Вы записаны")).to_be_disabled()
        refresh = page.get_by_role("button", name="Обновить кабинет")
        for _ in range(15):
            refresh.click()
            if "Запись подтверждена" in page.locator("#notices").inner_text():
                break
            page.wait_for_timeout(1000)
        expect(page.locator("#notices")).to_contain_text("Запись подтверждена")
        page.get_by_role("button", name="Отменить").click()
        expect(page.locator("#mine")).to_contain_text("пока никуда")
        expect(page.get_by_role("button", name="Записаться", exact=True)).to_be_enabled()

        for width in (320, 390, 768, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            assert page.locator("#calendar").bounding_box()["width"] > 0
            assert page.locator("#personal").bounding_box()["width"] > 0
        page.get_by_role("button", name="Выйти").click()
        expect(account).to_be_visible()
        expect(page.locator("#who")).to_be_empty()
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    run()
