from contextlib import contextmanager
from datetime import datetime, timezone

import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hg import audit_records as records, source
from hg.auth import current_user
from hg.db import metadata
from hg.identity import bindings, employees
from hg.prompt_extract import sql_prompts
from hg.prompt_results import backfill_local


def test_record_search_and_visibility(tmp_path, monkeypatch):
    db = sa.create_engine("sqlite:///"+str(tmp_path/"records.sqlite"))
    metadata.create_all(db)
    monkeypatch.setattr(records,"engine",db)
    with db.begin() as c:
        c.execute(employees.insert(),[dict(emp_no=n,name=n,studio=n) for n in ("A","B")])
        for key in (1,2,3):
            owner="A" if key<3 else "B"
            c.execute(bindings.insert().values(platform_id="p",kind="key",source_id=key,emp_no=owner))
            c.execute(sql_prompts.insert().values(platform_id="p",source_id=key,key_id=key,user_id=1,
                username="account",api_key_name="same",text="预算计划",digest="exact",at=datetime(2026,11,key)))
        backfill_local(c)
        # The result browser can operate without even the local event projection.
        c.execute(sql_prompts.delete())
    app=FastAPI()
    app.include_router(records.router)
    viewer={"role":"viewer","studio":"A"}
    app.dependency_overrides[current_user]=lambda:viewer
    with TestClient(app) as client:
        base="/api/audit-records"
        matches=client.get(base+"/questions",params={"q":"计划"}).json()["rows"]
        assert len(matches)==1 and matches[0]["count"]==2
        detail=base+"/questions/"+matches[0]["id"]
        assert client.get(detail).json()["text"]=="预算计划"
        assert not client.get(base+"/questions",params={"q":"不存在"}).json()["rows"]
        assert client.get(base+"/raw/p/1").status_code==403
        assert client.get(base+"/raw/p?day=2026-11-01").status_code==403
        viewer["studio"]="B"
        assert client.get(detail).status_code==404
    db.dispose()


def test_raw_list_is_paginated_and_full_prompt_on_demand(monkeypatch):
    app=FastAPI()
    app.include_router(records.router)
    app.dependency_overrides[current_user]=lambda:{"role":"admin"}
    queries=[]
    class Response:
        def fetchall(self):
            return [dict(id=str(i),preview="短预览") for i in range(30,4,-1)]
        def fetchone(self):
            return {"id":"10","text":"完整提交"}
    class Reader:
        def execute(self,sql,args=None):
            queries.append((sql,args))
            return Response()
    @contextmanager
    def reader(platform):
        yield Reader()
    monkeypatch.setattr(source,"open_source",reader)
    monkeypatch.setattr(source,"get_platform",lambda pid:pid)
    with TestClient(app) as client:
        response=client.get("/api/audit-records/raw/p",params=dict(day="2026-11-20",before=35,q="'%_"))
        page=response.json()
        assert len(page["rows"])==25 and page["more"]
        sql,args=queries[-1]
        assert "'%_" not in sql and args["term"]=="'%_" and args["before"]==35
        assert args["low"]==datetime(2026,11,19,16,tzinfo=timezone.utc)
        assert client.get("/api/audit-records/raw/p/10").json()["text"]=="完整提交"
