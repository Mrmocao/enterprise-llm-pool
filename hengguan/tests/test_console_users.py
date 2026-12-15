from fastapi.testclient import TestClient

from hg.auth import save_user
from hg.db import engine
from hg.identity import employees
from hg.main import app


def login(client, name, password="console-test-password"):
    return client.post("/api/login", json={"username": name, "password": password})


def test_menu_user_lifecycle_and_shared_endpoints():
    with TestClient(app) as manager, TestClient(app) as member:
        save_user("menu-manager", "console-test-password", "admin", replace=True)
        login(manager, "menu-manager").raise_for_status()
        new = dict(username="monthly-user", password="console-test-password", menus=["monthly"])
        assert manager.post("/api/consoleUsers", json={**new, "menus":["consoleUsers"]}).status_code == 422
        assert manager.post("/api/consoleUsers", json=new).status_code == 201
        assert manager.post("/api/consoleUsers", json=new).status_code == 409
        listing = manager.get("/api/consoleUsers").json()
        account = next(row for row in listing["users"] if row["username"] == new["username"])
        assert account == dict(username="monthly-user", role="member", menus=["monthly"], studio="")
        with engine.begin() as conn:
            conn.execute(employees.insert(), [dict(emp_no="menu-a", name="甲", studio="甲组"),
                                             dict(emp_no="menu-b", name="乙", studio="乙组")])
        assert login(member, "monthly-user").json()["menus"] == ["monthly"]
        report = member.get("/api/dashboard?section=monthly").json()
        assert {"menu-a", "menu-b"} <= {row["emp_no"] for row in report["monthly"]["employees"]}
        for path in ("dashboard", "dashboard?section=charts", "dashboard?section=users", "dashboard?section=usage",
                     "usage-trend", "export.csv", "audit-records/questions", "activity", "reports", "alerts",
                     "rules", "roster", "settings/llm", "updates", "database", "consoleUsers"):
            assert member.get("/api/"+path).status_code == 403, path
        assert member.post("/api/consoleUsers", json={**new, "role":"admin"}).status_code == 403
        changes = dict(username="monthly-user", menus=["rules"])
        assert member.put("/api/consoleUsers/menus", json=changes).status_code == 403
        manager.put("/api/consoleUsers/menus", json=changes).raise_for_status()
        assert member.get("/api/me").status_code == 401
        assert login(member, "monthly-user").json()["menus"] == ["rules"]
        rules = member.get("/api/rules").json()
        member.put("/api/rules", json=rules).raise_for_status()
        assert member.get("/api/dashboard?section=monthly").status_code == 403


def test_self_service_password_revokes_every_session():
    with TestClient(app) as first, TestClient(app) as second:
        save_user("password-viewer", "console-test-password", "viewer", "甲组", replace=True)
        login(first, "password-viewer").raise_for_status()
        login(second, "password-viewer").raise_for_status()
        change = dict(current_password="console-test-password", new_password="changed-console-password")
        assert first.put("/api/me/password", json={**change, "current_password":"incorrect"}).status_code == 400
        assert first.put("/api/me/password", json={**change, "username":"admin"}).status_code == 422
        assert first.put("/api/me/password", json={**change, "new_password":"short"}).status_code == 422
        assert second.get("/api/me").is_success
        first.put("/api/me/password", json=change).raise_for_status()
        assert first.get("/api/me").status_code == second.get("/api/me").status_code == 401
        assert login(first, "password-viewer").status_code == 401
        assert login(first, "password-viewer", change["new_password"]).json()["studio"] == "甲组"


def test_menu_insert_failure_rolls_back_new_account():
    from sqlalchemy import event, select
    from hg import auth

    # Fail after the account INSERT but before menu grants are saved.
    def fail_grants(conn, cursor, statement, parameters, context, executemany):
        if context.isinsert and context.compiled.statement.table is auth.menu_access:
            raise RuntimeError("simulated grant write failure")

    with TestClient(app, raise_server_exceptions=False) as manager:
        save_user("rollback-manager", "console-test-password", "admin", replace=True)
        login(manager, "rollback-manager").raise_for_status()
        new = dict(username="rollback-member", password="console-test-password", menus=["audit"])
        event.listen(auth.management_db, "before_cursor_execute", fail_grants)
        try:
            assert manager.post("/api/consoleUsers", json=new).status_code == 500
        finally:
            event.remove(auth.management_db, "before_cursor_execute", fail_grants)
        with engine.connect() as conn:
            for table in (auth.users, auth.menu_access):
                assert conn.scalar(select(table.c.username).where(table.c.username == new["username"])) is None
        assert manager.get("/api/me").is_success
        assert manager.post("/api/consoleUsers", json=new).status_code == 201


def test_viewer_creation_requires_and_persists_studio_scope():
    with TestClient(app) as manager, TestClient(app) as viewer:
        save_user("viewer-manager", "console-test-password", "admin", replace=True)
        login(manager, "viewer-manager").raise_for_status()
        payload = {"username":"scoped-viewer", "password":"console-test-password",
                   "role":"viewer", "menus":["monthly"], "studio":"甲组"}
        assert manager.post("/api/consoleUsers", json={**payload, "studio":""}).status_code == 422
        assert manager.post("/api/consoleUsers", json=payload).status_code == 201
        row = next(row for row in manager.get("/api/consoleUsers").json()["users"]
                   if row["username"] == payload["username"])
        assert row == {"username":"scoped-viewer", "role":"viewer", "studio":"甲组", "menus":["monthly"]}
