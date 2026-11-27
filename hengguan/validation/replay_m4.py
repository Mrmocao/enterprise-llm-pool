"""Replay the frozen M4 fixture through the released FastAPI and Chromium UI.

Run from the project with python validation/replay_m4.py /path/to/frozen/index.html.
Install Playwright and its Chromium with python -m playwright install chromium.
"""
import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from cryptography.fernet import Fernet
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
EXPECTED = {
    "2026-09": (82_266_255, "GPT-5", 34.1, "09/27–09/30"),
    "2026-10": (725_351_349, "GPT-5", 33.6, "10/01–10/31"),
    "2026-11": (566_469_855, "DeepSeek V3", 33.5, "11/01–11/25"),
}


def extract_frozen_fixture(page, source):
    page.goto(source.as_uri() + "#monthly")
    return page.evaluate("""() => ({
      platforms: platforms.map(({id,name}) => ({id,name})),
      employees: people.map(p => ({emp_no:p.employee,name:p.name,studio:p.studio===unmapped?"":p.studio})),
      keys: keys.map(k => ({platform_id:k.source,user_id:k.uid,source_id:k.kid,name:k.name,owner:people[k.owner].employee})),
      usage: facts.map(f => [date(f.d),f.h,f.key.source,f.key.uid,f.key.kid,f.key.model,f.key.group,f.req,f.tok,f.cost])
    })""")


def seed(fixture):
    from hg import identity, main, source
    from hg.db import engine

    main.migrate()
    details = fixture["keys"]
    accounts = {(k["platform_id"], k["user_id"]): k["owner"] for k in details}
    next_id = 1
    with engine.begin() as conn:
        conn.execute(source.platforms.insert(), fixture["platforms"])
        conn.execute(identity.employees.insert(), fixture["employees"])
        conn.execute(source.source_keys.insert(), [{k:v for k,v in key.items() if k != "owner"} for key in details])
        conn.execute(source.accounts.insert(), [
            dict(platform_id=pid, source_id=uid, name=owner) for (pid, uid), owner in accounts.items()
        ])
        conn.execute(identity.bindings.insert(), [
            dict(platform_id=pid, kind="account", source_id=uid, emp_no=owner)
            for (pid, uid), owner in accounts.items()
        ])
        batch = []
        # One frozen row is an hourly bucket. Split it into individual requests so
        # the production usage-fact table also retains the original request count.
        for day, hour, platform, user, key, model, group, requests, tokens, cost in fixture["usage"]:
            at = datetime.fromisoformat(day) + timedelta(hours=hour - 8)
            unit, remainder = divmod(tokens, requests)
            request_cost = Decimal(str(cost)) / requests
            for index in range(requests):
                batch.append(dict(platform_id=platform, source_id=next_id, at=at, user_id=user,
                                  key_id=key, model=model, group_name=group, cost=request_cost,
                                  tokens=unit + int(index < remainder)))
                next_id += 1
            if len(batch) >= 5000:
                conn.execute(source.usage.insert(), batch)
                batch.clear()
        if batch:
            conn.execute(source.usage.insert(), batch)
    engine.dispose()
    return next_id - 1


def run_app(page, base_url, password):
    page.goto(base_url + "/#monthly")
    page.get_by_label("用户名").fill("m4")
    page.get_by_label("密码").fill(password)
    page.get_by_role("button", name="登录").click()
    expect(page.locator(".month-summary strong")).to_be_visible(timeout=30_000)
    checks = []
    for month, (total, model, share, coverage) in EXPECTED.items():
        response = page.request.get(base_url + "/api/dashboard?section=monthly&month=" + month)
        assert response.ok, response.status
        data = response.json()["monthly"]
        assert (data["tokens"], data["top_model"], data["top_percent"]) == (total, model, share)
        assert coverage in data["coverage"]
        assert data["unknown_tokens"] == 0 and data["active"] == 24
        assert sum(r["tokens"] for r in data["employees"]) == sum(r["tokens"] for r in data["studios"]) == total
        page.get_by_label("报告月份").select_option(month)
        expected_label = f"{total/10**8:.2f}亿" if total >= 10**8 else f"{total/10**4:.2f}万"
        expect(page.locator(".month-summary strong")).to_have_text(expected_label)
        expect(page.locator(".month-summary")).to_contain_text(model)
        expect(page.locator(".month-summary")).to_contain_text(f"{share}%")
        expect(page.locator(".month-summary")).to_contain_text(coverage)
        checks.append(dict(month=month,tokens=total,model=model,share=share,coverage=coverage))
    page.get_by_role("button", name="无工作室").click()
    rows = page.locator(".month-staff tbody tr")
    expect(rows).to_have_count(4)
    members = [r for r in data["employees"] if not r["studio"]]
    leaf_sum = sum(r["tokens"] for r in members)
    for row, member in zip(rows.all(), members, strict=True):
        expect(row.locator("td").nth(2)).to_have_text(f"{member['tokens']/10000:.2f}万")
    expected_group = next(r for r in data["studios"] if not r["studio"])
    assert leaf_sum == expected_group["tokens"]
    expect(page.locator(".month-summary strong")).to_have_text("5.66亿")
    return dict(checks=checks, unassigned_members=4, unassigned_tokens=leaf_sum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prototype", type=Path)
    parser.add_argument("--chromium", type=Path, help="Optional installed Chromium executable")
    args = parser.parse_args()
    if not args.prototype.is_file():
        parser.error("Frozen prototype HTML does not exist")
    with tempfile.TemporaryDirectory(prefix="hengguan-m4-") as temp, sync_playwright() as runtime:
        password = secrets.token_urlsafe(24)
        os.environ.update(PYTHON_DOTENV_DISABLED="1", HG_CONFIG_DIR=str(Path(temp) / "config"),
                          HG_DATABASE_URL="sqlite:///" + (Path(temp) / "m4.db").as_posix(),
                          HG_SECRET_KEY=Fernet.generate_key().decode(), HG_ADMIN_USERNAME="m4",
                          HG_ADMIN_PASSWORD=password, HG_SECURE_COOKIE="0", SUB2_MOCK_KEY=secrets.token_urlsafe(24))
        browser = runtime.chromium.launch(headless=True, executable_path=str(args.chromium) if args.chromium else None)
        with browser.new_context() as context:
            fixture = extract_frozen_fixture(context.new_page(), args.prototype.resolve())
        fact_count = seed(fixture)
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        cmd = [sys.executable, "-m", "uvicorn", "hg.main:app", "--host", "127.0.0.1",
               "--port", str(port), "--no-access-log", "--log-level", "warning"]
        process = subprocess.Popen(cmd, cwd=ROOT)
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError("Application startup failed")
                try:
                    with urlopen(base + "/health", timeout=1):
                        break
                except URLError:
                    time.sleep(0.1)
            with browser.new_context() as context:
                page = context.new_page()
                page.set_default_timeout(30_000)
                result = run_app(page, base, password)
            print(json.dumps(dict(request_facts=fact_count, **result), ensure_ascii=False, indent=2))
        finally:
            process.terminate()
            process.wait(timeout=10)
            browser.close()


if __name__ == "__main__":
    main()
