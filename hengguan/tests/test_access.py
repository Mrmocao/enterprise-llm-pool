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

