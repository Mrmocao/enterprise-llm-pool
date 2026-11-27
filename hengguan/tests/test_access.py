from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient
from hg.auth import save_user
from hg.main import app
from hg.identity import employees,bindings
from hg.source import platforms, usage
from hg.db import engine

def test_session_scope_csv_mutations_and_logout():
    with TestClient(app) as client:
        save_user("scoped-test","scoped-test-password","viewer","甲组",True)
        with engine.begin() as c:
            c.execute(platforms.insert(),[dict(id=pid,name=pid) for pid in ("visible","hidden")])
            c.execute(employees.insert(),[dict(emp_no=pid,name=pid,studio=s) for pid,s in (("visible","甲组"),("hidden","乙组"))])
            for pid in ("visible","hidden"):
                c.execute(bindings.insert().values(kind="account",platform_id=pid,emp_no=pid,source_id=1))
                c.execute(usage.insert().values(platform_id=pid,source_id=1,user_id=1,key_id=1,model=pid,tokens=10,
                    at=datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(hours=2),cost=1))
        assert client.get("/api/export.csv").status_code==401
        assert client.post("/api/login",json={"username":"scoped-test","password":"scoped-test-password"}).status_code==200
        assert client.get("/api/me").json()["studio"]=="甲组"
        assert client.get("/api/platforms").status_code==403
        assert client.get("/api/rules").status_code==403
        assert client.put("/api/rules",json={}).status_code==403
        assert client.get("/api/roster").status_code==403
        assert client.post("/api/employees",json={"emp_no":"bad","name":"bad"}).status_code==403
        d=client.get("/api/dashboard?days=7").json()
        assert {p["id"] for p in d["platforms"]}=={"visible"}
        assert [p["emp_no"] for p in d["monthly"]["employees"]]==["visible"]
        assert [row["model"] for row in d["models"]]==["visible"]
        assert d["current"]["requests"]==1
        assert "hidden" not in client.get("/api/export.csv").text
        assert client.get("/api/dashboard?studio=乙组").json()["current"]["requests"]==0
        assert client.post("/api/logout",headers={"Origin":"https://unrelated.invalid"}).status_code==403
        assert client.post("/api/logout").status_code==200
        assert client.get("/api/me").status_code==401


def test_alert_rule_edits_preserve_independent_settings():
    from hg import ops
    from hg.auth import current_user
    app.dependency_overrides[current_user]=lambda:dict(role="admin",username="admin",studio="")
    try:
        with TestClient(app) as client:
            rules=client.get("/api/rules").json()
            assert rules["night_enabled"] is True
            changed={**rules,"min_requests":58,"spike_factor":2.5,"night_start":22,"night_end":4,"night_enabled":False}
            assert client.put("/api/rules",json=changed).json()==changed
            assert client.put("/api/settings/budget",json={"budget":789,"email_enabled":False}).status_code==200
            assert client.get("/api/rules").json()==changed
            legacy={k:v for k,v in changed.items() if k!="night_enabled"}
            assert client.put("/api/rules",json=legacy).json()==changed
            assert client.put("/api/rules",json={**changed,"night_hours":7}).status_code==422
            assert client.put("/api/rules",json=rules).status_code==200
            assert client.get("/api/settings").json()["budget"]==789
    finally:
        app.dependency_overrides.pop(current_user,None)
        with engine.begin() as c:
            ops.save_config(c,ops.DEFAULTS)


def test_password_rotation_preserves_scope_and_revokes_sessions():
    from hg.auth import rotate_password
    with TestClient(app) as client:
        username = "rotation-viewer"
        save_user(username, "old-test-password", "viewer", "测试组", True)
        assert client.post("/api/login", json=dict(username=username, password="old-test-password")).is_success
        rotate_password(username, "new-test-password")
        assert client.get("/api/me").status_code == 401
        assert client.post("/api/login", json=dict(username=username, password="old-test-password")).status_code == 401
        user = client.post("/api/login", json=dict(username=username, password="new-test-password")).json()
        assert (user["role"], user["studio"]) == ("viewer", "测试组")
        assert client.get("/api/database").status_code == 403


def test_session_names_separate_same_host_logins(monkeypatch):
    from hg import auth
    with TestClient(app) as client:
        credentials = dict(username="cookie-viewer", password="cookie-test-password")
        save_user(**credentials, role="viewer", studio="测试组", replace=True)
        for cookie in ("hg_first", "hg_second"):
            monkeypatch.setattr(auth, "COOKIE", cookie)
            assert client.post("/api/login", json=credentials).is_success
            assert client.cookies.get(cookie)
        assert client.post("/api/logout").is_success
        assert client.get("/api/me").status_code == 401
        monkeypatch.setattr(auth, "COOKIE", "hg_first")
        assert client.get("/api/me").is_success

