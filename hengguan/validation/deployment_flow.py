"""Run against a new, disposable MySQL schema. See README for HG_QA_MYSQL_URL."""
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import sqlalchemy as sa
from cryptography.fernet import Fernet
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def server(env, port, expected):
    base = f"http://127.0.0.1:{port}"
    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "hg.main:app",
                                "--port", str(port), "--no-access-log"], cwd=ROOT, env=env)
    try:
        for _ in range(300):
            if process.poll() is not None:
                raise RuntimeError("Web process exited during startup")
            try:
                if httpx.get(base + "/health", timeout=2).json()["status"] == expected:
                    break
            except httpx.RequestError:
                pass
            time.sleep(.2)
        else:
            raise RuntimeError(f"Web never reached {expected}")
        yield base
    finally:
        process.terminate()
        process.wait(timeout=15)


def login(page, password):
    page.get_by_label("用户名", exact=True).fill("qa-admin")
    page.get_by_label("密码", exact=True).fill(password)
    with page.expect_response(lambda r: r.url.endswith("/api/login")) as response:
        page.get_by_role("button", name="登录", exact=True).click()
    assert response.value.ok


def run():
    target = sa.engine.make_url(os.environ["HG_QA_MYSQL_URL"])
    if target.get_backend_name() != "mysql" or not (target.database or "").startswith("hengguan_qa_"):
        raise ValueError("Use an empty disposable MySQL schema named hengguan_qa_*")
    with sa.create_engine(target).connect() as conn:
        if sa.inspect(conn).get_table_names():
            raise ValueError("The test schema must be empty")
    password, rotated = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as runtime:
        env = {k:v for k,v in os.environ.items() if not k.startswith(("HG_", "SUB2_"))}
        env.update(PYTHONUTF8="1", PYTHON_DOTENV_DISABLED="1", HG_DATABASE_URL="", HG_CONFIG_DIR=folder,
                   HG_SECRET_KEY=Fernet.generate_key().decode(), HG_ADMIN_PASSWORD=password,
                   HG_ADMIN_USERNAME="qa-admin", HG_SESSION_COOKIE_NAME="hg_release_qa",
                   HG_INSTANCE_NAME="回归测试", SUB2_MOCK_KEY=secrets.token_urlsafe(32))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        browser = runtime.chromium.launch(executable_path=os.getenv("HG_QA_CHROMIUM") or None)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        with server(env, port, "setup") as base:
            page.goto(base + "/#overview")
            expect(page.get_by_text("首次配置", exact=False)).to_be_visible()
            login(page, password)
            expect(page.get_by_role("heading", name="中控台数据库", exact=True)).to_be_visible()
            expect(page.locator("nav a")).to_have_count(1)
            assert page.request.get(base + "/api/dashboard").status == 503
            for label, value in [("MySQL 主机", target.host), ("端口", str(target.port or 3306)),
                                 ("专用数据库名", target.database), ("数据库用户", target.username)]:
                page.get_by_label(label, exact=True).fill(value)
            page.get_by_role("button", name="测试连接").click()
            expect(page.get_by_role("alert")).to_contain_text("数据库密码")
            page.get_by_label("数据库密码", exact=True).fill(target.password)
            page.get_by_role("button", name="测试连接").click()
            expect(page.get_by_text("连接成功，已核对目标专库。")).to_be_visible()
            page.get_by_role("button", name="保存连接配置").click()
            expect(page.locator("[data-db-state]")).to_contain_text("连接已保存")
            assert target.password.encode() not in (Path(folder) / "mysql.enc").read_bytes()
        with server(env, port, "ok") as base:
            page.reload()
            login(page, password)
            expect(page.get_by_role("heading", name="中控台数据库", exact=True)).to_be_visible()
            expect(page.locator("[data-db-state]")).to_contain_text("正在使用网页保存的连接")
            links = page.locator("nav a")
            names = links.all_text_contents()
            assert len(names) == 13
            for name in names:
                page.get_by_role("link", name=name, exact=True).click()
                expect(page.locator("main h1")).to_have_text(name)
                expect(page.get_by_role("heading", name="正在读取数据")).to_have_count(0, timeout=30000)
                expect(page.get_by_role("heading", name="无法读取页面")).to_have_count(0)
            subprocess.run([sys.executable, "-m", "hg.worker", "--once"], cwd=ROOT, env=env,
                           timeout=90, check=True)
            subprocess.run([sys.executable, "-m", "hg.manage", "qa-admin", "--password-only", "--password-stdin"],
                           input=rotated+"\n", text=True, cwd=ROOT, env=env,
                           capture_output=True, timeout=30, check=True)
            assert page.request.get(base + "/api/me").status == 401
        env["HG_ADMIN_USERNAME"] = "another-bootstrap"
        with server(env, port, "ok") as base:
            for user in ("qa-admin", "another-bootstrap"):
                assert page.request.post(base + "/api/login", data=dict(username=user,password=password)).status == 401
            page.goto(base + "/#overview")
            login(page, rotated)
            expect(page.get_by_role("heading", name="平台总览", exact=True)).to_be_visible()
            page.get_by_role("button", name="退出").click()
            expect(page.get_by_role("heading", name="登录工作空间")).to_be_visible()
            assert page.request.get(base + "/api/me").status == 401
        browser.close()
        assert not errors, errors
        print("PASS setup, MySQL test/save/restart, all 13 menus, worker, rotation, existing users, logout")


if __name__ == "__main__":
    run()
