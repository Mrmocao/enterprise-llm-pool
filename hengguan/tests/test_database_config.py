from fastapi.testclient import TestClient
from sqlalchemy.engine import URL

from hg import auth, database_api, db
from hg.main import app


def test_database_admin_scope_and_encrypted_profile(tmp_path, monkeypatch):
    target = URL.create("mysql+pymysql", username="svc", password="test@:/?#secret",
                        host="db.local", port=3306, database="hengguan_qa", query={"charset":"utf8mb4"})
    monkeypatch.setattr(db,"config_dir",tmp_path)
    monkeypatch.setattr(db,"profile_path",tmp_path/"mysql.enc")
    verified=[]
    monkeypatch.setattr(database_api,"verify",verified.append)
    from hg.main import migrate
    migrate()
    client=TestClient(app)
    payload=dict(host=target.host,port=3306,username="svc",database=target.database,password=target.password)
    assert client.get("/api/database").status_code==401
    app.dependency_overrides[auth.current_user]=lambda:{"role":"viewer"}
    try:
        assert client.put("/api/database",json=payload).status_code==403
        app.dependency_overrides[auth.current_user]=lambda:{"role":"admin"}
        assert client.post("/api/database/test",json=payload).status_code==200
        assert not db.profile_path.exists()
        reply=client.put("/api/database",json=payload)
        assert reply.status_code==200 and reply.json()["pending"]
        assert target.password not in reply.text and target.password.encode() not in db.profile_path.read_bytes()
        assert db.saved_url()==target
        assert client.post("/api/database/test",json={**payload,"password":""}).status_code==200
        assert verified[-1]==target
        assert client.put("/api/database",json={**payload,"host":"other","password":""}).status_code==422
        assert client.put("/api/database",json={**payload,"database":"other"}).status_code==422
        assert db.saved_url()==target
    finally:
        app.dependency_overrides.pop(auth.current_user,None)
