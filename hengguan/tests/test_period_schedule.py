"""Opt-in period scheduling, restart catch-up, shared generation, and historical permissions."""
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hg import llm_settings, ops, period_audit as periods
from hg.auth import current_user
import hashlib
from hg.prompt_extract import sql_prompts
from hg.prompt_results import backfill_local
from hg.db import metadata
from hg.identity import bindings, employees
from hg.source import audit_events, usage

ADMIN = {"username":"boss","role":"admin","studio":""}
VIEWER = {"username":"alpha","role":"viewer","studio":"甲"}
TODAY = date(2026,11,26)

@pytest.fixture
def state(tmp_path,monkeypatch):
    db=sa.create_engine("sqlite:///"+str(tmp_path/"jobs.sqlite"))
    metadata.create_all(db)
    monkeypatch.setattr(periods,"engine",db)
    config=dict(model="fixture",timeout=30,max_chars=10000,weekly_enabled=False,weekly_since=None,
                monthly_enabled=False,monthly_since=None,skill_hash="original")
    monkeypatch.setattr(llm_settings,"runtime",lambda c: config.copy())
    with db.begin() as c:
        c.execute(employees.insert(),[dict(emp_no="E1",name="甲员",studio="甲"),dict(emp_no="E2",name="乙员",studio="乙")])
        c.execute(bindings.insert().values(platform_id="A",kind="account",source_id=1,emp_no="E1"))
        c.execute(audit_events.insert().values(platform_id="A",source_id=21,user_id=1,key_id=2,
            at=ops.local_day(date(2026,11,16)),**ops.extract_prompt([{"role":"user","content":"校对发布计划"}])))
        c.execute(sql_prompts.insert().values(platform_id="A",source_id=21,user_id=1,key_id=2,
            at=ops.local_day(date(2026,11,16)),username="员工",api_key_name="A",text="校对发布计划",
            digest=hashlib.sha256("校对发布计划".encode()).hexdigest()))
        backfill_local(c)
        c.execute(usage.insert().values(platform_id="A",source_id=30,user_id=1,key_id=2,
            at=ops.local_day(date(2026,10,28)),tokens=100,cost=Decimal("0.3"),model="M"))
    app=FastAPI()
    app.include_router(periods.router)
    app.dependency_overrides[current_user]=lambda: ADMIN
    with TestClient(app) as client:
        yield db,config,client,app
    db.dispose()


def test_activity_pages_and_global_search(state,monkeypatch):
    db,_,client,app=state
    with db.begin() as c:
        c.execute(employees.insert(),[dict(emp_no=f"Z{i:02d}",name=f"员工{i}",studio="甲") for i in range(40)])
    path="/api/activity?period=week&start_day=2026-11-16"
    complete=client.get(path).json()["rows"]
    with monkeypatch.context() as patch:
        from unittest.mock import Mock
        usage_reads=Mock(wraps=periods.overview_rows)
        patch.setattr(periods,"overview_rows",usage_reads)
        pages=[client.get(path+f"&limit=20&offset={offset}").json() for offset in (0,20,40)]
    assert usage_reads.call_count==1
    assert [row for page in pages for row in page["rows"]]==complete
    assert [page["more"] for page in pages]==[True,True,False]
    assert client.get(path+"&limit=20&q=z39").json()["rows"]==complete[-1:]
    app.dependency_overrides[current_user]=lambda: VIEWER
    assert client.get(path+"&limit=20&q=E2").json()["rows"]==[]


def test_prompt_history_combines_models_for_one_deduplicated_question(state):
    db,_,client,_=state
    text="校对发布计划"
    digest=hashlib.sha256(text.encode()).hexdigest()
    with db.begin() as c:
        c.execute(sql_prompts.insert(), [
            dict(platform_id="A",source_id=22,user_id=1,key_id=2,at=ops.local_day(date(2026,11,16))+ops.HOUR,
                 username="员工",api_key_name="A",model="gpt-4o",text=text,digest=digest),
            dict(platform_id="A",source_id=23,user_id=1,key_id=2,at=ops.local_day(date(2026,11,16))+2*ops.HOUR,
                 username="员工",api_key_name="A",model="claude-3-7-sonnet",text=text,digest=digest),
        ])
    result=client.get("/api/activity/E1/prompts",params={"period":"week","start_day":"2026-11-16"}).json()
    row=next(item for item in result["rows"] if item["user_prompt"]==text)
    assert row["used_times"]==3
    assert row["models"]==["claude-3-7-sonnet","gpt-4o"]


def test_schedule_and_archive(state,monkeypatch):
    db,cfg,client,app=state
    calls=[]
    def llm(evidence,model,instruction="",config=None,heartbeat=None):
        assert model=="fixture" and config["skill_hash"]
        heartbeat()
        calls.append(evidence)
        return [{"theme":"可核实摘要","evidence":["E1"]}]
    monkeypatch.setattr(ops,"ask_model",llm)
    assert periods.run_scheduled(TODAY)==0
    cfg.update(weekly_enabled=True,weekly_since=str(TODAY),monthly_enabled=True,monthly_since=str(TODAY))
    assert periods.run_scheduled(TODAY,limit=1)==1
    assert periods.run_scheduled(TODAY,limit=8)==3
    assert periods.run_scheduled(TODAY,limit=8)==0
    assert len(calls)==2
    archive=client.get("/api/activity/history").json()
    assert archive["total"]==4
    monthly=client.get("/api/activity/history?period=month&owner=E1").json()["rows"][0]
    assert (monthly["start_day"],monthly["end_day"],monthly["basis"])==("2026-10-01","2026-10-31","usage")
    assert {r["basis"] for r in archive["rows"]}=={"none","sql_prompts","usage"}
    weekly=client.get("/api/activity/history?period=week&owner=E1").json()["rows"][0]
    result=client.get("/api/activity/history/"+weekly["id"]).json()
    assert result["refs"][0]["text"]=="校对发布计划"
    assert client.post("/api/activity/E1/generate?period=week&start_day=2026-11-16").json()["id"]==weekly["id"]
    assert len(calls)==2
    cfg["skill_hash"]="changed"
    assert client.post("/api/activity/E1/generate?period=week&start_day=2026-11-16").json()["id"]!=weekly["id"]
    assert len(calls)==3
    app.dependency_overrides[current_user]=lambda: VIEWER
    assert all(r["owner"]=="E1" for r in client.get("/api/activity/history").json()["rows"])
    hidden=next(r for r in archive["rows"] if r["owner"]=="E2")
    assert client.get("/api/activity/history/"+hidden["id"]).status_code==404
    assert client.post("/api/activity/E1/generate?period=week&start_day=2026-11-16").status_code==403
    assert client.get("/api/activity/history/"+weekly["id"]).status_code==200
    with db.begin() as c:
        c.execute(bindings.update().values(emp_no="E2"))
    assert client.get("/api/activity/history/"+weekly["id"]).status_code==404


def test_boundaries_recovery_and_switches(state):
    db,cfg,_,_=state
    cfg.update(weekly_enabled=True,weekly_since="2026-09-30",monthly_enabled=True,monthly_since="2026-09-30")
    with db.begin() as c:
        periods.schedule_jobs(c,date(2026,10,1))
        periods.schedule_jobs(c,date(2026,11,2))
        all_jobs=c.execute(sa.select(periods.jobs.c.period,periods.jobs.c.start_day,periods.jobs.c.owner)).all()
        per_person={(p,str(day)) for p,day,emp in all_jobs if emp=="E1"}
        assert per_person=={("month",d) for d in ("2026-08-01","2026-09-01","2026-10-01")}|{
            ("week",d) for d in ("2026-09-21","2026-09-28","2026-10-05","2026-10-12","2026-10-19","2026-10-26")}
        assert len(all_jobs)==2*len(per_person)
        row,lease=periods.claim_job(c)
        cfg.update(weekly_enabled=False,monthly_enabled=False)
        assert periods.claim_job(c) is None
        c.execute(periods.jobs.update().where(periods.jobs.c.id==row["id"]).values(
            attempts=3,available=datetime(2000,1,1)))
        cfg[row["period"]+"ly_enabled" if row["period"]=="week" else "monthly_enabled"]=True
        retried,new=periods.claim_job(c)
        assert retried["id"]==row["id"] and new!=lease


def test_manual_day_uses_beijing_midnight_and_scoped_evidence(state,monkeypatch):
    db,_,client,app=state
    start=ops.local_day(date(2026,11,16))
    with db.begin() as c:
        for i,at in enumerate((start-ops.HOUR,start+ops.DAY-timedelta(microseconds=1),start+ops.DAY),22):
            text="校对发布计划"
            c.execute(sql_prompts.insert().values(platform_id="A",source_id=i,user_id=1,key_id=2,
                at=at,username="员工",api_key_name="A",text=text,digest=hashlib.sha256(text.encode()).hexdigest()))
            c.execute(usage.insert().values(platform_id="A",source_id=i,user_id=1,key_id=2,at=at,
                tokens=10,cost=1,model="M"))
        backfill_local(c)
    def summarize(rows,model,instruction,**options):
        assert "2026-11-16" in instruction and len(rows)==1 and rows[0]["count"]==2
        return [dict(title="发布计划",theme="校对发布计划",evidence=["E1"])]
    monkeypatch.setattr(ops,"ask_model",summarize)
    path="/api/activity/E1"
    params={"period":"day","start_day":"2026-11-16"}
    result=client.post(path+"/generate",params=params).json()
    assert result["state"]=="generated"
    detail=client.get(path,params=params).json()
    assert detail["first"]==detail["last"]==params["start_day"]
    assert detail["recent"]["requests"]==1 and detail["recent"]["last_used"]["at"].startswith("2026-11-16T23:59")
    assert client.get(path+"/prompts",params={**params,"scope":"period"}).json()["rows"][0]["used_times"]==2
    assert len(client.get(path+"/calls",params=params).json()["rows"])==1
    assert client.get("/api/activity/history",params=params).json()["rows"][0]["id"]==result["id"]
    assert client.get(path,params={**params,"start_day":"2099-01-01"}).status_code==422
    app.dependency_overrides[current_user]=lambda: VIEWER
    assert client.post(path+"/generate",params=params).status_code==403

def test_worker_summary_independent_and_single_flight(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from hg import worker
    entered,release=Event(),Event()
    ticks=[]
    calls=[]
    class Finished(Exception):
        pass
    def work():
        calls.append(1)
        entered.set()
        assert release.wait(5)
    def tick(_):
        assert entered.wait(5)
        ticks.append(1)
        if len(ticks)==3:
            release.set()
            raise Finished
    monkeypatch.setattr(worker,"list_platforms",lambda:[])
    monkeypatch.setattr(worker,"run_periodic",lambda:None)
    monkeypatch.setattr(worker,"rebuild",lambda _:None)
    monkeypatch.setattr(worker,"rebuild_daily",lambda *args,**kwargs:None)
    monkeypatch.setattr(worker,"run_scheduled",work)
    monkeypatch.setattr(worker.time,"sleep",tick)
    with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(Finished):
        worker.collection_loop(False,pool)
    assert len(ticks)==3 and calls==[1]
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker.collection_loop(True,pool)
    assert calls==[1,1]

def test_archive_chunk_size_order_page_and_legacy_format(state):
    """A 17 MiB snapshot, including a single long UTF-8 record, can be frozen and paged."""
    db,_,client,_=state
    n=600
    text="中台\"\\\n🙂"*3000
    records=[{"text":f"记录{i} "+text,"count":i+1} for i in range(n)]
    records[222]["text"]=text*6
    assert sum(len(x["text"].encode("utf8")) for x in records)>16*1024*1024
    with db.begin() as c:
        for key in ("large","old"):
            c.execute(periods.summaries.insert().values(id=key,owner="E1",start_day=date(2026,10,1),
                period="month",model="fixture",state="generated",updated=datetime(2026,11,2),topics=[]))
        periods.save_input(c,"large",records,"usage")
        assert c.scalar(sa.select(sa.func.max(sa.func.length(periods.input_chunks.c.data))))<=48*1024
        c.execute(periods.inputs.insert().values(id="old",records=records[:2],basis="usage"))
    for at in (0,221,n-1,n+1):
        result=client.get(f"/api/activity/history/large?refs_offset={at}&refs_limit=2").json()
        assert result["refs_total"]==n and result["refs"]==records[at:at+2]
    legacy=client.get("/api/activity/history/old?refs_offset=1&refs_limit=1").json()
    assert legacy["refs"]==[records[1]] and legacy["refs_total"]==2

def test_summary_filters_automation_and_preserves_user_origins():
    texts = ['<paseo-system version="1" kind="agent-message">任务消息</paseo-system>',
             '核查任务\n\n<paseo-message kind="agent-message" source-agent-id="abc"/>',
             '<environment_context>日期</environment_context>\n如何测试？', '如何测试？']
    groups = [dict(text=text,count=1,platform="A",event_id=i,username="user",api_key_name="key",
                   user_id=1,first="2026-11-30",last="2026-11-30",origins=[["A",i]],digest=str(i))
              for i,text in enumerate(texts)]
    assert periods.evidence(groups[:2],[]) == ("none",[])
    basis, items = periods.evidence(groups,[])
    assert basis == "sql_prompts"
    assert [(r["text"],r["count"],r["origins"]) for r in items] == [("如何测试？",2,[["A",2],["A",3]])]
    assert groups[2]["origins"] == [["A",2]]


def test_selected_period_list_reuses_manual_summary_and_revalidates_ownership(state,monkeypatch):
    db,_,client,app=state
    calls=[]
    def model(evidence,model,instruction="",config=None,heartbeat=None):
        calls.append(evidence)
        return [{"title":"资源用量" if "模型 M" in evidence[0]["text"] else "发布", "theme":"用量统计" if "模型 M" in evidence[0]["text"] else "发布计划",
                 "evidence":["E1"]},{"theme":"第二主题","evidence":["E1"]}]
    monkeypatch.setattr(ops,"ask_model",model)
    week="?period=week&start_day=2026-11-16"
    month="?period=month&start_day=2026-10-01"
    def row(period):
        return client.get("/api/activity"+period).json()["rows"][0]

    for period,basis,first in ((week,"sql_prompts","发布计划"),(month,"usage","用量统计")):
        assert row(period)["summary_text"]==""
        assert row(period)["summary_basis"]=="none"
        assert client.post("/api/activity/E1/generate"+period).status_code==200
        assert row(period)["summary_text"]==first+"\n第二主题"
        assert row(period)["summary_titles"]==(["资源用量"] if basis=="usage" else ["发布"])
        assert row(period)["summary_basis"]==basis
    assert row("?period=week&start_day=2026-11-09")["summary_basis"]=="none"
    app.dependency_overrides[current_user]=lambda: VIEWER
    assert row(week)["summary_text"].startswith("发布计划")
    assert row(month)["summary_basis"]=="usage"
    with db.begin() as c:
        c.execute(usage.insert().values(platform_id="A",source_id=31,user_id=1,key_id=2,
            at=ops.local_day(date(2026,10,29)),tokens=1,cost=1,model="M"))
    assert row(month)["summary_basis"]=="usage"
    with db.begin() as c:
        c.execute(bindings.insert().values(platform_id="A",kind="key",source_id=2,emp_no="E2"))
    for period in (week,month):
        assert row(period)["summary_text"]==""
        assert row(period)["summary_basis"]=="none"
    assert len(calls)==2
def test_projections_ignore_legacy_candidates_verify_all_origins_and_scope(state,monkeypatch):
    db,_,client,app=state
    texts=[]
    def model(rows,*args,**kwargs):
        texts.append([r["text"] for r in rows])
        return [{"theme":"新提问","evidence":["E1"]}]
    monkeypatch.setattr(ops,"ask_model",model)
    month="?period=month&start_day=2026-10-01"
    api="/api/activity/E1"
    original=client.post(api+"/generate"+month).json()
    assert original["basis"]=="usage"
    with db.begin() as c:
        c.execute(audit_events.insert().values(platform_id="A",source_id=100,user_id=1,key_id=2,
            at=ops.local_day(date(2026,10,8)),state="candidate",text="旧预览不应送入模型",digest="obsolete"))
        for n,name,text in ((1,"Key","正文"),(2,"Key","正文"),(3,"Key ","正文"),(4,"key","正文"),(5,"Key","正文 "+"x"*170)):
            c.execute(sql_prompts.insert().values(platform_id="A",source_id=n,user_id=1,key_id=n,username="账号",api_key_name=name,
                at=ops.local_day(date(2026,10,n)),text=text,digest=hashlib.sha256(text.encode()).hexdigest()))
        backfill_local(c)
    report=client.post(api+"/generate"+month).json()
    assert report["basis"]=="sql_prompts" and len(texts[-1])==4 and not any("旧预览" in t for t in texts[-1])
    assert client.get(api+month).json()["report"]["id"]==report["id"]
    listing=client.get(api+"/prompts"+month+"&scope=period&preview=true").json()
    assert listing["total"]==4 and [r["used_times"] for r in listing["rows"]]==[1,1,1,2]
    assert listing["rows"][0]["has_more_text"] and len(listing["rows"][0]["user_prompt"])==160
    assert client.get(api+"/prompts/A/5").json()["user_prompt"]=="正文 "+"x"*170
    assert client.get(api+"/prompts").json()["total"]==5
    app.dependency_overrides[current_user]=lambda:VIEWER
    assert client.get("/api/activity/history/"+report["id"]).status_code==200
    with db.begin() as c:
        c.execute(bindings.insert().values(platform_id="A",kind="key",source_id=1,emp_no="E2"))
    assert client.get("/api/activity/history/"+report["id"]).status_code==404
    assert client.get(api+"/prompts/A/1").status_code==404
    assert client.get("/api/activity/E2/prompts").status_code==404

def test_large_sql_prompt_encrypted_blob_roundtrip(state):
    db,_,_,_=state
    text=("中文\n🙂abc"*25000)+"尾段"
    assert len(text.encode())>300*1024
    row={"text":text,"count":1,"platform":"A","event_id":21,"origins":[["A",21]]}
    with db.begin() as c:
        periods.save_input(c,"oversized",[row],"sql_prompts")
        blocks=c.execute(sa.select(periods.input_chunks.c.data).where(
            periods.input_chunks.c.summary_id=="oversized")).scalars().all()
        assert len(blocks)>8 and all(b.startswith(b"HG1:") and len(b)<=65535 for b in blocks)
        page,total=periods.input_page(c,"oversized",0,1,"E1","甲","sql_prompts")
        assert total==1 and page==[row]
