"""Run functional checks in an isolated database and capture optional screenshots."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen
from urllib.error import URLError

from playwright.sync_api import sync_playwright, expect

origin = "http://127.0.0.1:8765"
root = Path(__file__).resolve().parents[1]
screens = root / "docs" / "screenshots"
capture = "--screenshots" in sys.argv


def verify(browser):
    context = browser.new_context(viewport={"width": 1240, "height": 780})
    first, second = context.new_page(), context.new_page()
    for page in (first, second):
        page.goto(origin)
        expect(page.get_by_text("Синхронизация активна")).to_be_visible()
    if capture:
        first.screenshot(path=screens / "01-board.png", full_page=True)
    second.locator("#actor").select_option("3")
    first.get_by_role("button", name="Новая задача").click()
    first.locator("#task-dialog").get_by_label("Название").fill("Проверить сборку отчёта")
    first.get_by_label("Описание").fill("Открыть файл и проверить содержание и номера страниц.")
    first.locator('#task-form select[name="priority"]').select_option("high")
    first.get_by_role("button", name="Сохранить").click()
    expect(second.locator('[data-status="todo"]').get_by_text("Проверить сборку отчёта")).to_be_visible()
    print("S1 PASS: создание и доставка во вторую вкладку")
    first.get_by_role("button", name="Проверить сборку отчёта").click()
    second.get_by_role("button", name="Проверить сборку отчёта").click()
    second.locator('#task-form select[name="status"]').select_option("doing")
    second.get_by_role("button", name="Сохранить").click()
    expect(first.get_by_role("alert").filter(has_text="Задача изменилась")).to_be_visible()
    first.get_by_role("button", name="Сохранить").click()
    expect(first.get_by_role("alert").filter(has_text="Задача уже изменилась")).to_be_visible()
    first.get_by_role("button", name="Закрыть").click()
    expect(first.locator('[data-status="doing"]').get_by_text("Проверить сборку отчёта")).to_be_visible()
    print("S2 PASS: смена статуса и отклонение устаревшей версии")
    first.reload()
    first.get_by_role("button", name="Проверить сборку отчёта").click()
    expect(first.get_by_text("Ирина Л. — Изменено: статус")).to_be_visible()
    expect(first.get_by_text("Михаил К. — Создана задача")).to_be_visible()
    if capture:
        first.screenshot(path=screens / "02-task-history.png", full_page=True)
    first.get_by_role("button", name="Закрыть").click()
    first.get_by_role("searchbox").fill("Проверить сборку")
    expect(first.locator(".card")).to_have_count(1)
    first.locator("#filter-priority").select_option("normal")
    expect(first.locator(".card")).to_have_count(0)
    print("S3 PASS: сохранение, история и комбинированная фильтрация")
    first.get_by_role("button", name="Новый проект").click()
    first.locator("#project-dialog").get_by_label("Название").fill("Практикум")
    first.get_by_role("button", name="Создать", exact=True).click()
    expect(first.locator("#project-name")).to_have_text("Практикум")
    expect(first.locator(".card")).to_have_count(0)
    print("S4 PASS: отдельная доска нового проекта")
    request = context.request
    invalid = request.post(origin + "/api/projects/1/tasks", data={"title": "   ", "assignee": 1, "actor": 1})
    missing = request.post(origin + "/api/projects/1/tasks", data={"title": "Черновик", "assignee": 100, "actor": 1})
    assert invalid.status == missing.status == 422
    cross = request.get(origin + "/api/projects/2/tasks/1/history")
    assert cross.status == 404
    print("S5 PASS: проверка ввода и области проекта")
    second.route_web_socket("**/ws/1", lambda ws: ws.close())
    second.reload(wait_until="domcontentloaded")
    expect(second.get_by_text("Переподключение…")).to_be_visible()
    created = request.post(origin + "/api/projects/1/tasks", data={"title": "Задача после разрыва", "assignee": 1, "actor": 1})
    assert created.status == 201
    second.route_web_socket("**/ws/1", lambda ws: ws.connect_to_server())
    expect(second.get_by_text("Синхронизация активна")).to_be_visible(timeout=7000)
    expect(second.get_by_role("button", name="Задача после разрыва")).to_be_visible()
    print("S6 PASS: повторное подключение и актуализация доски")
    mobile = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    mobile.goto(origin)
    expect(mobile.get_by_role("button", name="Новая задача")).to_be_visible()
    assert mobile.evaluate("document.documentElement.scrollWidth === innerWidth")
    if capture:
        mobile.screenshot(path=screens / "03-mobile.png", full_page=True)
    print("S7 PASS: мобильная ширина 390 px без горизонтальной прокрутки")


with tempfile.TemporaryDirectory() as temp:
    env = dict(os.environ, KOMANDA_DB=str(Path(temp) / "test.sqlite3"), PYTHONIOENCODING="utf-8")
    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--port", "8765",
                                "--log-level", "warning"], cwd=root, env=env)
    try:
        for attempt in range(50):
            try:
                with urlopen(origin + "/api/catalog", timeout=1):
                    break
            except URLError:
                if process.poll() is not None or attempt == 49:
                    raise
                time.sleep(.2)
        with sync_playwright() as playwright:
            executable = os.getenv("KOMANDA_BROWSER")
            verify(playwright.chromium.launch(executable_path=executable))
    finally:
        process.terminate()
        process.wait(timeout=10)


