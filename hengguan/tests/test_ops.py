"""A1 and operations acceptance. All fixtures run in a disposable SQLite store."""
import json
import socketserver
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hg import ops, ops_api, source
from hg.auth import current_user
from hg.db import metadata
from hg.prompt_extract import sql_prompts
from hg.prompt_results import backfill_local
from hg.identity import bindings, employees

WEEK = date(2026, 11, 16)
ADMIN = dict(username="reviewer", role="admin", studio="")
VIEWER = dict(username="studio-viewer", role="viewer", studio="甲组")


@pytest.fixture
def db(tmp_path, monkeypatch):
    storage = sa.create_engine("sqlite:///" + str(tmp_path / "ops.db"))
    metadata.create_all(storage)
    monkeypatch.setattr(ops, "engine", storage)
    monkeypatch.setattr(ops_api, "engine", storage)
    with storage.begin() as conn:
        conn.execute(employees.insert(), [
            dict(emp_no="P1", name="甲", studio="甲组"), dict(emp_no="P2", name="乙", studio="乙组")])
        conn.execute(bindings.insert(), [
            dict(platform_id="A", kind="account", source_id=1, emp_no="P1"),
            dict(platform_id="B", kind="account", source_id=1, emp_no="P2")])
    yield storage
    storage.dispose()


def test_extraction_and_redaction():
    candidate = {"text": None, "digest": None, "state": "candidate"}
    assert ops.extract_prompt("user: question\nassistant: reply") == candidate
    assert ops.extract_prompt([dict(role="user", content="<system-reminder>data</system-reminder>")]) == candidate
    assert ops.extract_prompt([dict(role="user", content="历史"), dict(role="tool",content="tools")]) == candidate
    got = ops.extract_prompt({"input":[dict(role="user", content=[
        dict(type="tool_result", text="秘密结果"), dict(type="input_text", text="邮件 a@example.com"),
        dict(type="text", text="密钥=abcd-xyz IP 10.1.2.3")])]})
    assert got["text"] == "邮件 [邮箱] 密钥=[已隐藏] IP [IP]"
    assert ops.extract_prompt([dict(role="user", content=" A　Ｂ  ")])["digest"] == ops.extract_prompt(
        [dict(role="user", content="A B")])["digest"]


def seed_a1(conn):
    first = [dict(role="user", content="整理会议结论")]
    second = first + [dict(role="assistant", content="以下是历史输出"),
                      dict(role="tool", content="不应被采集"),
                      dict(role="user", content="列出负责人")]
    events = [
        ("A", 1, first, 0), ("A", 2, second, 1), ("B", 1, first, 2),
        ("A", 3, "角色混杂内容", 3), ("A", 4, first, 24*7)]
    for platform, source_id, payload, hour in events + [events[1]]:
        row = dict(platform_id=platform,source_id=source_id,user_id=1,key_id=2,
                   at=ops.local_day(WEEK) + timedelta(hours=hour), **ops.extract_prompt(payload))
        source.upsert(conn, source.audit_events, [row])
        if row["state"]=="ready":
            source.upsert(conn,sql_prompts,[{k:v for k,v in row.items() if k!="state"}|{"username":"staff","api_key_name":"Test"}])
    backfill_local(conn)


@contextmanager
def serving(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_evidence_generation_scope_review_and_retry(db, monkeypatch):
    with db.begin() as conn:
        seed_a1(conn)
    monkeypatch.setattr(ops, "last_week", lambda: WEEK)
    app = FastAPI()
    app.include_router(ops_api.router)
    app.dependency_overrides[current_user] = lambda: VIEWER
    client = TestClient(app)
    assert [r["emp_no"] for r in client.get("/api/audit").json()["rows"]] == ["P1"]
    assert client.get("/api/audit/P2").status_code == 404
    assert client.post("/api/audit/P1/review", json={"reviewed": True}).status_code == 403
    app.dependency_overrides[current_user] = lambda: ADMIN
    detail = client.get("/api/audit/P1").json()
    assert [r["text"] for r in detail["evidence"]] == ["整理会议结论", "列出负责人"]
    assert [r["count"] for r in detail["evidence"]] == [1,1]
    assert detail["candidates"] == 0 and detail["candidate_refs"] == []
    assert client.get("/api/audit/P2").json()["questions"] == 1
    with db.begin() as conn:
        assert ops.weekly_rows(conn, ADMIN, WEEK+7*ops.DAY, "P1")[0]["questions"] == 1

    received = []
    class Llm(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            received.append(json.loads(body["messages"][-1]["content"]))
            if len(received) == 1:
                self.send_response(504)
                self.end_headers()
                return
            topics = {"topics":[{"theme":"会议事项复核","evidence":["E1","E2"]}]}
            response = json.dumps({"choices":[{"message":{"content":json.dumps(topics)}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length",str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with serving(ThreadingHTTPServer(("127.0.0.1",0), Llm)) as port:
        monkeypatch.setenv("HG_LLM_BASE_URL",f"http://127.0.0.1:{port}/v1")
        monkeypatch.setenv("HG_LLM_API_KEY","fixture")
        monkeypatch.setenv("HG_LLM_MODEL","mock-model")
        monkeypatch.setenv("NO_PROXY","127.0.0.1")
        assert client.post("/api/audit/P1/generate").status_code == 202
        assert client.get("/api/audit/P1").json()["status"] == "failed"
        assert client.post("/api/audit/P1/generate").status_code == 202
    detail = client.get("/api/audit/P1").json()
    assert detail["version"] == 2 and detail["status"] == "generated"
    assert received[0] == received[1] and len(received[0]) == 2
    assert detail["evidence"][1]["refs"] == [{"platform_id":"A","source_id":2}]
    assert client.post("/api/audit/P1/review",json={"reviewed":True,"version":1}).status_code == 409
    assert client.post("/api/audit/P1/review",json={"reviewed":True,"version":2}).status_code == 200
    assert client.get("/api/reports").json()["reviewed"] == 1
    assert client.post("/api/audit/P1/review",json={"reviewed":False}).status_code == 200
    assert client.get("/api/reports").json()["reviewed"] == 0
    with db.begin() as conn:
        conn.execute(source.audit_events.insert().values(platform_id="A",source_id=9,user_id=1,
            key_id=2,at=ops.local_day(WEEK)+ops.DAY,**ops.extract_prompt([dict(role="user",content="列出负责人")])))
        q=ops.extract_prompt([dict(role="user",content="列出负责人")])
        conn.execute(sql_prompts.insert().values(platform_id="A",source_id=9,user_id=1,key_id=2,username="staff",api_key_name="Test",
            model="claude-test",at=ops.local_day(WEEK)+ops.DAY,text=q["text"],digest=q["digest"]))
        backfill_local(conn)
    new = client.get("/api/audit/P1").json()
    assert new["status"] == "pending" and new["evidence"][1]["count"] == 2


def test_three_rules_forecast_and_unique_delivery(db, monkeypatch):
    # Local 2026-11-23 00–03 are active; prior Monday supplies baseline.
    start = ops.local_day(date(2026,11,23))
    records = []
    def usage(at, n, price):
        for i in range(n):
            records.append(dict(platform_id="A",source_id=len(records)+1, user_id=1,key_id=2,model="X",
                at=at+timedelta(seconds=i),tokens=1,cost=Decimal(price)))
    for hour in range(4):
        usage(start + hour*ops.HOUR, 4 if hour<2 else 1,"1.00")
        usage(start - 7*ops.DAY + hour*ops.HOUR,1,"0.10")
    with db.begin() as conn:
        conn.execute(source.usage.insert(),records)
        cfg = {**ops.DEFAULTS,"email_enabled":True,"min_requests":2,"min_cost":2}
        ops.save_config(conn,cfg)
        now = start+5*ops.HOUR
        ops.save_config(conn,{"night_enabled":False})
        assert ops.detect(conn,now) == 3
        assert {r["kind"] for r in ops.alert_rows(conn,ADMIN)} == {"cost","requests"}
        ops.save_config(conn,{"night_enabled":True})
        assert ops.detect(conn,now) == 1
        assert ops.detect(conn,now) == 0
        assert {r["kind"] for r in ops.alert_rows(conn,ADMIN)} == {"night","cost","requests"}
        assert ops.alert_rows(conn,{"role":"viewer","studio":"乙组"}) == []
        forecast = ops.forecast(conn,ADMIN,date(2026,11,23))
        assert forecast["spent"] == Decimal("10.4")
        assert forecast["forecast"] == Decimal("20.4")
        ops.save_config(conn,{**cfg,"budget":50.0})
        new = ops.forecast(conn,ADMIN,date(2026,11,23))
        assert new["forecast"] == forecast["forecast"] and new["budget_percent"] > forecast["budget_percent"]
    deliveries = []
    class Smtp(socketserver.StreamRequestHandler):
        def handle(self):
            self.wfile.write(b"220 local smtp\r\n")
            while raw := self.rfile.readline():
                verb = raw.upper().split(None,1)[0]
                if verb == b"DATA":
                    self.wfile.write(b"354 send mail\r\n")
                    data = bytearray()
                    while (line := self.rfile.readline()) not in (b".\r\n",b""):
                        data.extend(line)
                    deliveries.append(bytes(data))
                elif verb == b"QUIT":
                    self.wfile.write(b"221 bye\r\n")
                    break
                self.wfile.write(b"250 OK\r\n")

    with serving(socketserver.ThreadingTCPServer(("127.0.0.1",0), Smtp)) as port:
        for key,value in dict(HOST="127.0.0.1",PORT=str(port),FROM="test@example.test",
                              TO="sink@example.test",MODE="plain",USER="").items():
            monkeypatch.setenv("HG_SMTP_"+key,value)
        ops.notify_pending()
        ops.notify_pending()
    assert len(deliveries) == 4 and len(set(deliveries)) == 4
    with db.connect() as conn:
        rows = ops.alert_rows(conn,ADMIN)
    assert {r["notification"] for r in rows} == {"sent"}
    app = FastAPI()
    app.include_router(ops_api.router)
    app.dependency_overrides[current_user] = lambda: ADMIN
    client = TestClient(app)
    for action,open_count in [("confirmed",3),("false_positive",3),("open",4)]:
        assert client.post("/api/alerts/"+rows[0]["id"],json=dict(status=action)).status_code == 200
        assert sum(r["status"] == "open" for r in client.get("/api/alerts").json()["rows"]) == open_count
