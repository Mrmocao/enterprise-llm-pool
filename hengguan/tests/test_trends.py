from datetime import date, datetime, timedelta
from decimal import Decimal
import sqlalchemy as sa
from hg import rollup, source
from hg.db import metadata
from hg.identity import bindings, employees
from hg.trends import series

def test_trend_uses_committed_hours_scopes_and_coverage(tmp_path, monkeypatch):
    engine=sa.create_engine("sqlite:///"+str(tmp_path/"trend.sqlite"))
    metadata.create_all(engine)
    monkeypatch.setattr(rollup,"engine",engine)
    admin={"role":"admin"}
    viewer={"role":"viewer","studio":"甲组"}
    now=datetime(2026,11,26,9,30)
    day=date(2026,11,25)
    with engine.begin() as c:
        for pid,studio in (("A","甲组"),("B","乙组")):
            c.execute(source.platforms.insert().values(id=pid,name=pid))
            c.execute(employees.insert().values(emp_no=pid,name=pid,studio=studio))
            c.execute(bindings.insert().values(platform_id=pid,kind="key",source_id=1,emp_no=pid))
            c.execute(source.source_days.insert().values(platform_id=pid,day=day,checked_at=now,
                matched=True,cost=0,tokens=0,requests=0))
            for i,(stamp,tokens) in enumerate([(datetime(2026,11,24,15),100),
                (datetime(2026,11,24,16),11),(datetime(2026,11,25,15),13),(datetime(2026,11,25,16),20)],1):
                c.execute(source.usage.insert().values(platform_id=pid, source_id=i,user_id=1,key_id=1,
                    model="X",group_name="g",at=stamp,tokens=tokens,cost=Decimal("0.001")*tokens))
                source.change_days(c,pid,[stamp.date()])
    rollup.rebuild()
    with engine.begin() as c:
        def read(grain,user=admin,**options):
            return series(c,user,now,7,grain,day if grain=="hour" else None,**options)
        key=read("hour",platform_id="A",key_id=1,emp_no="A")
        assert len(key["points"])==24
        assert key["previous"]["values"]["tokens"]==100
        assert key["points"][0]["at"]=="2026-11-25T00:00"
        assert key["points"][1]["values"]["requests"]==0
        assert all(p["status"]=="complete" for p in key["points"])
        sums=read("day",viewer)["points"]
        assert sums[-2]["values"]=={"tokens":24,"requests":2,"cost":Decimal("0.024")}
        assert sums[0]["values"] is None
        assert sums[-1]["status"]=="partial"
        assert read("day")["points"][-2]["values"]["tokens"]==48
        assert read("day",viewer,platform_id="B",key_id=1)["points"][-2]["values"] is None
        assert read("hour",platform_id="A",key_id=1,group_name="z")["points"][0]["values"]["tokens"]==0
        # A newly ingested fact invalidates the day. Charts show the last
        # committed rollup with a pending marker, without adding the raw fact.
        c.execute(source.usage.insert().values(platform_id="A",source_id=100,user_id=1,key_id=1,
            model="X",group_name="g",at=datetime(2026,11,24,16),tokens=300,cost=1))
        source.change_days(c,"A",[date(2026,11,24)])
        stale=read("hour",platform_id="A")["points"][0]
        assert stale["status"]=="updating" and stale["values"]["tokens"]==11
    rollup.rebuild()
    with engine.connect() as c:
        fresh=series(c,admin,now,7,"hour",day,platform_id="A")["points"][0]
        assert fresh["status"]=="complete" and fresh["values"]["tokens"]==311
    with engine.begin() as c:
        incomplete=series(c,viewer,now,7,"hour",None,key_id=1,platform_id="A",compare=True)["points"]
        assert incomplete[0]["average"]["values"] is None
        for n in range(1,7):
            c.execute(source.source_days.insert().values(platform_id="A",
                day=day-timedelta(days=n),checked_at=now,matched=True,cost=0,tokens=0,requests=0))
        points=series(c,viewer,now,7,"hour",None,platform_id="A",key_id=1,compare=True)["points"]
        assert len(points)==24 and points[0]["values"]["tokens"]==20
        assert points[0]["yesterday"]["values"]["tokens"]==311
        assert points[0]["average"]["values"]["tokens"]==311/7
        assert points[1]["average"]["values"]["requests"]==0
        assert points[9]["status"]=="partial" and points[10]["status"]=="future"
        assert points[23]["values"] is None and points[23]["average"]["values"]["tokens"]==113/7

