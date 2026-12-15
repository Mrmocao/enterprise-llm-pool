from datetime import date,datetime,timedelta
from decimal import Decimal
import sqlalchemy as sa
import pytest
from hg import analytics as a, rollup, source, identity
from hg.db import metadata

ADMIN={"role":"admin","studio":""}
VIEWER={"role":"viewer","studio":"技术组"}
TODAY=date(2026,11,30)

@pytest.fixture
def db(tmp_path,monkeypatch):
    eng=sa.create_engine("sqlite:///"+str(tmp_path/"facts.sqlite"))
    metadata.create_all(eng)
    for module in (a,rollup,source,identity):
        monkeypatch.setattr(module,"engine",eng)
    with eng.begin() as c:
        c.execute(identity.employees.insert(),[dict(emp_no=i,name=i,studio=s) for i,s in [("甲","技术组"),("乙",""),("零","")]])
        c.execute(identity.bindings.insert(),[dict(platform_id=p,kind=k,source_id=i,emp_no=e) for p,k,i,e in
             [("A","account",1,"甲"),("B","account",1,"乙"),("B","key",1,"甲")]])
    return eng

def put(c,p,i,k,m,t,when,duration_ms=None):
    at=when-timedelta(hours=8)
    source.upsert(c,source.usage,[dict(platform_id=p,source_id=i,key_id=k,user_id=1,model=m,
        group_name="组",at=at,duration_ms=duration_ms,tokens=t,cost=Decimal("0.000000000001")*t)])
    source.change_days(c,p,[at.date()])

def report(c,user=ADMIN):
    return a.monthly(c,"2026-11",user,TODAY,["A","B"])

def test_month_boundaries_empty_and_unverified(db):
    with db.begin() as c:
        for i,dt in enumerate(["2026-10-31T23:59:59","2026-11-01T00:00:00","2026-12-01T00:00:00"],1):
            put(c,"C",i,1,"X",10*i,datetime.fromisoformat(dt))
        m=report(c)
        assert m["tokens"]==m["unknown_tokens"]==20 and m["active"]==0
        assert m["verified_days"]==0
        empty=a.monthly(c,"2026-07",ADMIN,TODAY,["C"])
        assert empty["tokens"]==0 and empty["top_model"]=="暂无用量"

def test_short_window_metrics_use_completed_intervals_and_thresholds(db):
    now = datetime(2026, 11, 29, 20)
    with db.begin() as c:
        local_now = now + timedelta(hours=8)
        put(c, "A", 11, 1, "X", 10, local_now - timedelta(minutes=4), 120000)
        put(c, "A", 12, 1, "X", 10, local_now - timedelta(minutes=2), 10000)
        put(c, "A", 13, 1, "X", 10, local_now - timedelta(seconds=30), None)
        metric = a.short_window(c, ADMIN, "A", now=now)
        item = metric[("甲", "A", 1, 1)]
        assert item["requests"] == 3 and item["rpm"] == 0.6
        assert item["avg_ms"] == 65000 and item["p95_ms"] == 120000
        assert item["estimated"] == round((60000 + 10000) / 300000, 3)
        assert item["level"] == "danger"
        viewer = a.short_window(c, VIEWER, "A", now=now)
        assert set(viewer) == set(metric)

def test_peak_by_identity_and_time_window(db):
    now = datetime(2026, 11, 30, 18)
    with db.begin() as c:
        for i in range(21):
            put(c, "A", i, 1, "X", 10, now.replace(hour=17, minute=20, second=15), 15000)
        for i, (pid, kid) in enumerate([("A", 2), ("A", 3), ("A", 3), ("B", 1)], 30):
            put(c, pid, i, kid, "X", 10, now, 10000)
        put(c, "B", 40, 2, "X", 10, now, 10000)
        all_rows = a.short_window(c, ADMIN, now=now-a.OFFSET, include_groups=True)
        person = all_rows[("甲",)]
        assert (person["peak_concurrency"], person["daily_peak_concurrency"]) == (4, 21)
        assert person["daily_peak_at"] == "2026-11-30T17:20:00"
        assert person["peak_at"] == "2026-11-30T17:59:50"
        assert all_rows[("甲", "A", 1)]["peak_concurrency"] == 3
        idle = all_rows[("甲", "A", 1, 1)]
        assert idle["peak_concurrency"] == 0 and idle["daily_peak_concurrency"] == 21
        assert all_rows[("乙",)]["peak_concurrency"] == 1
        scoped = a.short_window(c, VIEWER, "B", now=now-a.OFFSET, include_groups=True)
        assert ("乙",) not in scoped and scoped[("甲",)]["peak_concurrency"] == 1


def test_peak_midnight_touching_and_ties(db):
    day = datetime(2026, 11, 30)
    with db.begin() as c:
        for i, (offset, ms) in enumerate([(-180, 1000), (-30, 20000), (-30, 20000),
                                           (10, 40000), (20, 10000), (30, None),
                                           (40, 0), (121, 120000)], 1):
            put(c, "A", i, 1, "X", 10, day+timedelta(seconds=offset), ms)
        metric = a.short_window(c, ADMIN, now=day-a.OFFSET+timedelta(minutes=2))[("甲","A",1,1)]
        assert metric["peak_concurrency"] == 2
        assert metric["peak_at"] == "2026-11-29T23:59:10"
        assert metric["daily_peak_concurrency"] == 1
        assert metric["daily_peak_at"] == "2026-11-30T00:00:00"


def test_peak_matches_direct_overlap_count():
    from random import Random
    rng = Random(21)
    midnight = a.midnight(TODAY)
    for minutes in (2, 5, 10, 50):
        now = midnight + timedelta(minutes=minutes)
        low = now - a.SHORT_WINDOW
        intervals = []
        metric = a._Concurrency()
        for age in sorted(rng.randrange(0, max(300, minutes*60)+1) for _ in range(200)):
            end = now - timedelta(seconds=age)
            duration = rng.randrange(1, 150000)
            intervals.append((end-timedelta(milliseconds=duration), end))
            metric.feed(end, duration, low, midnight)
        for bound, peak, stamp in [(low, metric.peak, metric.peak_at),
                                   (midnight, metric.daily_peak, metric.daily_at)]:
            times = {max(start, bound) for start, end in intervals if end > bound}
            counts = {t: sum(start <= t < end for start, end in intervals) for t in times}
            assert peak == max(counts.values())
            assert stamp == min(t for t in times if counts[t] == peak)


def test_replay_rollup_ownership_filters_import_and_exact_decimal(db):
    dt=datetime(2026,11,30,3)
    def seed(c):
        for p,i,k,m,t in [("A",1,1,"X",100),("A",2,2,"Y",40),("B",1,1,"X",20),("B",2,2,"Y",50)]:
            put(c,p,i,k,m,t,dt)
    with db.begin() as c:
        seed(c)
        seed(c)
        m=report(c)
        assert (m["tokens"],m["top_model"],m["top_tokens"],m["top_percent"],m["active"])==(210,"X",120,57.1,2)
        assert {p["emp_no"]:p["tokens"] for p in m["employees"]}=={"甲":160,"乙":50,"零":0}
        assert report(c,VIEWER)["tokens"]==160
        leaves={p["emp_no"]: [(k["platform_id"], k["key_id"], k["tokens"]) for k in p["keys"]] for p in m["employees"]}
        assert leaves["甲"]==[("A",1,100),("A",2,40),("B",1,20)]
        assert leaves["乙"]==[("B",2,50)] and not leaves["零"]
        assert m["requests"]==4 and not m["unknown_keys"]
    assert rollup.rebuild()==2
    with db.begin() as c:
        assert report(c)["tokens"]==210
        assert not identity.import_csv(c,"工号,工作室\n乙,技术组\n未知,技术组",True)["applied"]
        assert c.scalar(sa.select(identity.employees.c.studio).where(identity.employees.c.emp_no=="乙"))==""
        assert identity.import_csv(c,"工号,工作室\n乙,技术组",True)["applied"]
        assert report(c)["studios"][0]["tokens"]==210
        assert sum(r["tokens"] for r in a.window(c,7,VIEWER,"B","",{},TODAY)["keys"])==70
        assert a.window(c,7,ADMIN,"A","",{},TODAY)["current"]["cost"]==Decimal("0.000000000140")
        put(c,"B",3,2,"Y",30,dt)
        m=report(c)
        assert (m["tokens"],m["top_model"],m["top_percent"])==(240,"X",50.0)
    rollup.rebuild()
    with db.connect() as c:
        assert report(c)["tokens"]==240

def test_related_keys_require_confirmed_account_and_personal_label():
    from hg.september import related_keys
    keys=[dict(id=i,user_id=uid,name=n) for i,uid,n in [
        (1,10,"甲-K0123-ChatGpt"),(2,10,"甲-K0123-DeepSeek"),(3,20,"甲-K0123-DeepSeek"),
        (4,10,"乙-K0123-Grok"),(5,10,"甲-K0123-ChatGpt-机器人")]]
    assert related_keys(keys,{"K0123":("甲","A")},{1:"K0123"})=={2:"K0123"}

def test_roster_add_only_round_trip(db):
    content = "工号,姓名,工作室\n新工号,新增人员,新工作室\n新工号,重复,其他\n甲,改名,其他"
    with db.begin() as c:
        preview = identity.import_csv(c, content, False, True)
        assert not preview["errors"] and preview["skipped"] == 2
        assert [row["name"] for row in preview["changes"]] == ["新增人员"]
        assert not identity.import_csv(c, content + "\n坏行", True, True)["applied"]
        assert identity.import_csv(c, content, True, True)["changes"] == preview["changes"]
        assert identity.import_csv(c, content, True, True)["changes"] == []
        assert identity.import_csv(c, "工号,工作室\n甲,其他", True, True)["skipped"] == 1
        assert c.scalar(sa.select(identity.employees.c.studio).where(identity.employees.c.emp_no=="甲")) == "技术组"
    exported = identity.export_roster().body.decode("utf-8-sig")
    with db.begin() as c:
        result = identity.import_csv(c, exported, True, True)
        assert result["applied"] and result["skipped"] == 4 and not result["changes"]
    person = identity.Employee(emp_no="新工号", name="手动编辑", studio="研发")
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as duplicate:
        identity.employee(person, "create")
    assert duplicate.value.status_code == 409
    identity.employee(person, "edit")
    assert "新工号,手动编辑,研发" in identity.export_roster().body.decode("utf-8-sig")
    identity.delete_employee("甲")
    with db.connect() as c:
        assert not c.scalar(sa.select(identity.bindings.c.emp_no).where(identity.bindings.c.emp_no=="甲"))

def test_two_column_add_only_preview_and_retry(db):
    content = "\ufeff工号,工作室\r\n001,研发\r\n001,其他\r\n甲,其他\r\n"
    with db.begin() as c:
        preview = identity.import_csv(c, content, False, True)
        assert preview["changes"] == [dict(action="新增", emp_no="001", name="001", before="", after="研发")]
        assert preview["skipped"] == 2
        assert not c.scalar(sa.select(identity.employees.c.name).where(identity.employees.c.emp_no=="001"))
        assert identity.import_csv(c, content, True, True)["changes"] == preview["changes"]
        assert identity.import_csv(c, content, True, True)["skipped"] == 3

def test_auto_match_bindings_by_unique_employee_number(db):
    with db.begin() as c:
        c.execute(source.source_keys.insert(), [
            dict(platform_id="A", source_id=10, user_id=1, name="甲-E-001-ChatGpt"),
            dict(platform_id="A", source_id=11, user_id=1, name="机器人"),
            dict(platform_id="A", source_id=12, user_id=1, name="甲-E-001-E-002"),
        ])
        c.execute(identity.employees.insert(), dict(emp_no="E-001", name="甲员", studio="甲组"))
        c.execute(identity.employees.insert(), dict(emp_no="E-002", name="乙员", studio="乙组"))
        preview = identity.auto_match_bindings(c, apply=False)
        assert [row["source_id"] for row in preview["changes"]] == [10]
        assert len(preview["ambiguous"]) == 1
        assert not c.scalar(sa.select(sa.func.count()).select_from(identity.bindings).where(identity.bindings.c.source_id == 10))
        result = identity.auto_match_bindings(c, apply=True)
        assert result["applied_count"] == 1
        assert c.scalar(sa.select(identity.bindings.c.emp_no).where(identity.bindings.c.source_id == 10)) == "E-001"
        assert identity.auto_match_bindings(c, apply=True)["applied_count"] == 0

def test_manual_employee_binding_is_atomic_and_visible_to_roster(db):
    from fastapi import HTTPException
    with db.begin() as c:
        c.execute(source.accounts.insert(), dict(platform_id="A", source_id=99, name="账号 #99"))
        c.execute(source.source_keys.insert(), dict(platform_id="A", source_id=9007199254740993, user_id=1, name="个人 Key"))
        put(c, "A", 90, 9007199254740993, "X", 300, datetime(2026,11,30,8))
    result = identity.employee_and_binding(identity.EmployeeBinding(
        emp_no="E-099", name="手工录入", studio="新工作室", platform_id="A", source_id=99, kind="account"))
    assert result["ok"] is True
    with db.connect() as c:
        employee = c.execute(sa.select(identity.employees).where(identity.employees.c.emp_no == "E-099")).mappings().one()
        binding = c.execute(sa.select(identity.bindings).where(identity.bindings.c.source_id == 99)).mappings().one()
        assert employee["studio"] == "新工作室"
        assert binding["emp_no"] == "E-099"
    with pytest.raises(HTTPException) as duplicate:
        identity.employee_and_binding(identity.EmployeeBinding(
            emp_no="E-100", name="不应创建", studio="研发", platform_id="A", source_id=99, kind="account"))
    assert duplicate.value.status_code == 409
    with db.connect() as c:
        assert not c.scalar(sa.select(identity.employees.c.emp_no).where(identity.employees.c.emp_no == "E-100"))
    with pytest.raises(HTTPException) as missing:
        identity.employee_and_binding(identity.EmployeeBinding(
            emp_no="E-101", name="不应创建", studio="研发", platform_id="A", source_id=404, kind="account"))
    assert missing.value.status_code == 422
    with db.connect() as c:
        assert not c.scalar(sa.select(identity.employees.c.emp_no).where(identity.employees.c.emp_no == "E-101"))
    key = dict(name="新员工", studio="研发", platform_id="A", source_id=9007199254740993, kind="key")
    with pytest.raises(HTTPException) as existing:
        identity.employee_and_binding(identity.EmployeeBinding(emp_no="E-099", **key))
    assert existing.value.status_code == 409
    identity.employee_and_binding(identity.EmployeeBinding(emp_no="E-102", **key))
    roster = identity.roster()
    assert any(b["source_id_text"]=="9007199254740993" and b["emp_no"]=="E-102" for b in roster["bindings"])
    assert any(e["emp_no"]=="E-102" and e["studio"]=="研发" for e in roster["employees"])
    with db.connect() as c:
        row, = a.user_keys(c,7,ADMIN,"A","研发",{},TODAY)
        assert (row["emp_no"], row["key_id_text"], row["tokens"]) == ("E-102", "9007199254740993", 300)
        assert next(e for e in report(c)["employees"] if e["emp_no"]=="E-102")["tokens"]==300

def test_overview_daily_cold_partial_warm_and_rebind(db):
    from hg import daily
    with db.begin() as c:
        for i,(pid,day) in enumerate([("A",0),("B",0),("B",1),("C",6),("A",7),("B",14),("A",29),("A",59)]):
            put(c,pid,i,1,"X",10+i,datetime.combine(TODAY-timedelta(days=day),datetime.min.time()))
        put(c,"A",22,1,"Y",9,datetime(2026,11,29,23,59,59))
    def check():
        with db.connect() as c:
            for days,user,pid,studio in [(7,ADMIN,"",""),(14,VIEWER,"",""),(30,ADMIN,"A","技术组")]:
                old = a.window(c,days,user,pid,studio,{},TODAY)
                new = a.overview_window(c,days,user,pid,studio,TODAY)
                for k in ("current","previous","studio_rank","group_rank"):
                    assert new[k] == old[k]
                for k in ("trend","prior_trend"):
                    assert new[k] == [{key:v for key,v in row.items() if key!="models"} for row in old[k]]
                assert sum(p["tokens"] for p in new["employee_rank"]) == sum(
                    key["tokens"] for key in old["keys"] if key["emp_no"])
    check()
    assert daily.rebuild(db,2,TODAY)==2
    check()
    daily.rebuild(db,300,TODAY)
    assert daily.rebuild(db,300,TODAY)==0
    check()
    with db.begin() as c:
        c.execute(identity.bindings.update().where(identity.bindings.c.platform_id=="B").values(emp_no="乙"))
        c.execute(identity.employees.update().where(identity.employees.c.emp_no=="甲").values(name="改名",studio="新组"))
        put(c,"A",100,2,"Y",31,datetime(2026,11,30,0))
    check()
    daily.rebuild(db,300,TODAY)
    check()


def test_daily_fallback_mixes_hourly_stale_and_legacy_utc_days(db):
    from hg import daily
    start = TODAY - timedelta(days=2)
    local_midnight = datetime.combine(start, datetime.min.time())
    with db.begin() as c:
        for i, hours in enumerate([-1, 0, 0, 8, 24, 32, 72], 1):
            put(c,"A",i,1,"X",i,local_midnight+timedelta(hours=hours))
    rollup.rebuild(60)
    with db.begin() as c:
        put(c,"A",8,1,"X",8,local_midnight+timedelta(hours=8))
        c.execute(source.day_changes.delete().where(source.day_changes.c.day==start+timedelta(days=1)))
        query = daily.source_rows(c,"A",start,TODAY)
        assert "FROM hg_hourly" in str(query) and "FROM hg_usage" in str(query)
        def result(query):
            return {r.day:(r.emp_no,r.requests,r.tokens,r.cost) for r in c.execute(query)}
        expected = {start:("甲",4,17,Decimal("17e-12")),
                    start+timedelta(days=1):("甲",2,11,Decimal("11e-12"))}
        assert result(query) == expected
    daily.rebuild(db,60,TODAY)
    with db.connect() as c:
        rows = list(daily.overview_rows(c,start,TODAY,VIEWER,"A","技术组"))
        assert {r.day:(r.emp_no,r.requests,r.tokens,r.cost) for r in rows} == expected


def test_page_queries_match_scoped_window_and_key_drilldown(db):
    today=datetime.now(a.CST).date()
    morning=datetime.combine(today,datetime.min.time())
    with db.begin() as c:
        for i in range(9):
            for pid in ("A","B"):
                put(c,pid,i,1 if pid=="A" else 2,"x",i+1,morning-timedelta(hours=3*i))
        put(c,"B",90,1,"y",13,morning-timedelta(days=8))
    rollup.rebuild()
    with db.begin() as c:
        put(c,"A",99,1,"y",17,morning)
        for user,pid,studio in [(ADMIN,"",""),(VIEWER,"",""),(ADMIN,"B","__none__")]:
            old=a.window(c,7,user,pid,studio,{},today)
            charts=a.usage_charts(c,7,user,pid,studio,today)
            for field in ("trend","current","previous","models","studio_rank","group_rank"):
                assert charts[field]==old[field]
            order=lambda row:(row["weekday"],row["hour"])
            assert sorted(old["heat"],key=order)==charts["heat"]
            keys=a.user_keys(c,7,user,pid,studio,{},today)
            assert {(k["platform_id"],k["key_id"],k["tokens"]) for k in keys}=={
                (k["platform_id"],k["key_id"],k["tokens"]) for k in old["keys"]}
    with db.connect() as c:
        sample=a.window(c,7,ADMIN,"A","",{},today)["keys"][0]
    assert a.key_hours("A",7,1,1,"组","",VIEWER)==sample["recent_hours"]
    assert a.key_hours("B",7,1,2,"组","",VIEWER)==[]
