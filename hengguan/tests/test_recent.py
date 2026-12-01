"""History and selected-period evidence, current bindings and studio scope."""
from datetime import date,datetime,timedelta

import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hg import ops, period_audit as pa
from hg.auth import current_user
from hg.identity import employees,bindings
from hg.source import usage,audit_events
from hg.db import metadata
from hg.prompt_extract import sql_prompts
from hg.prompt_results import backfill_local
import hashlib

def test_recent_scoped_evidence_and_latest_use(tmp_path,monkeypatch):
    db=sa.create_engine("sqlite:///"+str(tmp_path/"recent.db"))
    metadata.create_all(db)
    monkeypatch.setattr(pa,"engine",db)
    from hg import llm_settings
    monkeypatch.setattr(llm_settings,"runtime",lambda c:{"model":"fixture","skill_hash":"fixture"})
    app=FastAPI()
    app.include_router(pa.router)
    viewer={"role":"viewer","studio":"A"}
    app.dependency_overrides[current_user]=lambda:viewer
    start=ops.local_day(date(2026,11,16))
    secret="别组问题"
    with db.begin() as c:
        c.execute(employees.insert(),[dict(emp_no=x,name=x,studio=studio) for x,studio in
            (("one","A"),("two","B"),("idle","A"),("snap","A"))])
        c.execute(bindings.insert(),[dict(platform_id="p",source_id=i,kind=kind,emp_no=owner)
            for i,kind,owner in ((2,"account","one"),(3,"key","two"),(9,"key","snap"))])
        def event(id,day,key,question,ready):
            payload=ops.extract_prompt([{"role":"user","content":question}])
            return dict(platform_id="p",source_id=id,user_id=2,key_id=key,
                at=start+timedelta(days=day,microseconds=id),**(payload if ready else {
                "text":question,"digest":payload["digest"] if question else None,"state":"candidate"}))
        c.execute(audit_events.insert(),[event(1,-14,2,"一",True),event(2,1,2,"一",True),
            event(3,2,2,"二",True),event(4,3,2,"三",True),event(5,4,2,"三",True),
            event(6,9,2,"",False),event(7,10,3,secret,True),event(8,8,9,"已脱敏片段",False),
            event(9,10,9,"",False),event(10,11,2,"",False)])
        for n,d,k,q in ((1,-14,2,"一"),(2,1,2,"一"),(3,2,2,"二"),(4,3,2,"三"),(5,4,2,"三"),(6,9,2,"一"),(7,10,3,secret)):
            c.execute(sql_prompts.insert().values(platform_id="p",source_id=n,user_id=2,key_id=k,username="账号",api_key_name="key",
                at=start+timedelta(days=d,microseconds=n),text=q,digest=hashlib.sha256(q.encode()).hexdigest()))
        backfill_local(c)
        c.execute(pa.confirmations.insert().values(platform_id="p",event_id=6,owner="one",
            reviewer="admin",updated=datetime(2026,11,26),text="一",digest=ops.extract_prompt(
                [{"role":"user","content":"一"}])["digest"]))
        c.execute(usage.insert(),[dict(platform_id="p",source_id=i,user_id=2,key_id=k,
            at=start+timedelta(days=day,microseconds=i),model="m",tokens=10,cost=1)
            for i,k,day in ((1,2,2),(2,2,3),(3,3,1),(4,2,12))])
    with TestClient(app) as client:
        url="/api/activity/one?period=week&start_day=2026-11-16"
        recent=client.get(url).json()["recent"]
        assert recent["requests"]==2 and recent["last_used"]["source"]=="usage"
        assert recent["last_used"]["at"]=="2026-11-28T00:00:00.000004+08:00"
        assert recent["latest_question"]["source_id"]==6 and recent["latest_question"]["count"]==3
        assert recent["latest_question"]["count_scope"]=="history" and recent["latest_snapshot"] is None
        assert [(x["text"],x["count"]) for x in recent["period_questions"]]==[("三",2),("二",1),("一",1)]
        roster=client.get("/api/activity?period=week&start_day=2026-11-16").json()["rows"]
        assert [r["emp_no"] for r in roster]==["one","idle","snap"]
        assert client.get("/api/activity/two").status_code==404
        snap=client.get("/api/activity/snap").json()["recent"]
        assert snap["latest_question"] is None and snap["latest_snapshot"] is None
        assert snap["last_used"]["source"]=="audit"
        with db.begin() as c:
            c.execute(bindings.update().where(bindings.c.kind=="account").values(emp_no="two"))
        assert client.get(url).json()["recent"]["latest_question"] is None
    db.dispose()
