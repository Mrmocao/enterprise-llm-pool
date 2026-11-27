"""Operations must produce identical values before and after hourly materialization."""
from datetime import date, timedelta
from decimal import Decimal

import sqlalchemy as sa

from hg import ops, rollup, source
from hg.db import metadata
from hg.identity import bindings, employees


def test_detect_forecast_compacted_days(tmp_path,monkeypatch):
    db=sa.create_engine("sqlite:///"+str(tmp_path/"compacted.db"))
    monkeypatch.setattr(rollup,"engine",db)
    metadata.create_all(db)
    start=ops.local_day(date(2026,11,23))
    history=[start+timedelta(weeks=week,hours=h,seconds=i) for week in (-1,0)
             for h in range(2) for i in range(1 if week<0 else 7)]
    with db.begin() as c:
        c.execute(employees.insert().values(emp_no="E",name="甲",studio="T"))
        c.execute(bindings.insert().values(platform_id="A",kind="account",source_id=1,emp_no="E"))
        c.execute(source.usage.insert(),[dict(platform_id="A",source_id=i+1,at=at,user_id=1,key_id=2,
            model="X",tokens=5,cost=Decimal(".1")) for i,at in enumerate(history)])
        for d in {at.date() for at in history}:
            source.change_days(c,"A",{d})
        ops.save_config(c,{**ops.DEFAULTS,"min_requests":2})
        assert ops.detect(c,now=start+timedelta(hours=3))==1
        raw=ops.forecast(c,{"role":"viewer","studio":"T"},date(2026,11,23))
        c.execute(ops.alerts.delete())
    assert rollup.rebuild()==2
    with db.begin() as c:
        assert c.scalar(sa.select(sa.func.count()).select_from(rollup.hourly))==4
        assert ops.detect(c,now=start+timedelta(hours=3))==1
        assert int(c.scalar(sa.select(ops.alerts.c.observed)))==7
        assert ops.forecast(c,{"role":"viewer","studio":"T"},date(2026,11,23))==raw
    db.dispose()
