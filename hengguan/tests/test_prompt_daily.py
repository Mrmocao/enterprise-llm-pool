from datetime import date, timedelta

import sqlalchemy as sa

from hg import ops, period_audit as periods, prompt_daily as daily
from hg.auth import current_user
from hg.identity import bindings
from hg.prompt_extract import sql_prompts
from test_period_schedule import ADMIN, VIEWER, state


def test_daily_matches_period_and_partial_replay(state):
    db, _, client, app = state
    first = date(2026, 11, 16)
    last = first + timedelta(days=1)
    start, end = ops.local_day(first), ops.local_day(last + timedelta(days=1))
    with db.begin() as c:
        base = dict(c.execute(sa.select(sql_prompts)).mappings().one())
        c.execute(sql_prompts.insert(), [
            dict(base, source_id=22, key_id=3, at=end-timedelta(microseconds=1)),
            dict(base, source_id=23, api_key_name="A ", at=start),
            dict(base, source_id=24, api_key_name="a", at=start),
            dict(base, source_id=25, at=end),
        ])
        assert list(periods.raw_counts(c, ADMIN, start, end)) == [("E1", 3, 4)]
        assert daily.counts(c, ADMIN, first, last) is None
    for day in (first, last):
        with db.begin() as c:
            daily.build_day(c, day)
            assert list(daily.counts(c, ADMIN, first, last)) == [("E1", 3, 4)]
    with db.begin() as c:
        c.execute(bindings.insert().values(platform_id="A", kind="key", source_id=3, emp_no="E2"))
        assert list(daily.counts(c, VIEWER, first, last)) == [("E1", 3, 3)]
        c.execute(sql_prompts.delete().where(sql_prompts.c.source_id == 22))
        daily.invalidate(c, {last})
        assert list(daily.counts(c, ADMIN, first, last)) == [("E1", 3, 3)]
    daily.rebuild(db, today=last, limit=1)
    with db.connect() as c:
        assert list(daily.counts(c, ADMIN, first, last)) == [("E1", 3, 3)]


def test_drawer_avoids_full_evidence_and_rechecks_ownership(state, monkeypatch):
    db, _, client, app = state
    url = "/api/activity/E1"
    params = "?period=week&start_day=2026-11-16"
    monkeypatch.setattr(ops, "ask_model", lambda *a, **kw: [dict(theme="主题", evidence=["E1"])])
    report = client.post(url+"/generate"+params).json()
    monkeypatch.setattr(periods.prompt_views, "groups", lambda *a, **kw: 1/0)
    app.dependency_overrides[current_user] = lambda: VIEWER
    response = client.get(url+params+"&compact=true").json()
    assert "logs" not in response and response["report"]["id"] == report["id"]
    with db.begin() as c:
        c.execute(bindings.insert().values(platform_id="A", kind="key", source_id=2, emp_no="E2"))
        base = dict(c.execute(sa.select(sql_prompts)).mappings().one())
        c.execute(sql_prompts.insert().values(**dict(base, source_id=22, key_id=3)))
    assert client.get(url+params+"&compact=true").json()["report"] is None
    assert client.get("/api/activity/E2"+params+"&compact=true").status_code == 404
