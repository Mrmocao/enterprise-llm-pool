"""Beijing-day employee totals. Publish each partition and its source version atomically."""
from collections import defaultdict
from datetime import datetime, time, timedelta
from hashlib import sha256
import json

import sqlalchemy as sa

from .db import metadata
from .identity import bindings, employees, ownership
from .source import CST, day_changes, money, platforms, upsert, usage

DAY = timedelta(days=1)
OFFSET = timedelta(hours=8)
daily = sa.Table("hg_employee_daily", metadata,
    sa.Column("platform_id", sa.String(64), primary_key=True),
    sa.Column("day", sa.Date, primary_key=True),
    sa.Column("emp_no", sa.String(60), primary_key=True),
    sa.Column("group_name", sa.String(128), primary_key=True),
    sa.Column("requests", sa.BigInteger, nullable=False),
    sa.Column("tokens", sa.BigInteger, nullable=False),
    sa.Column("cost", money, nullable=False),
    sa.Index("ix_hged_day", "day"))
built = sa.Table("hg_employee_daily_built", metadata,
    sa.Column("platform_id", sa.String(64), primary_key=True),
    sa.Column("day", sa.Date, primary_key=True),
    sa.Column("previous_revision", sa.BigInteger, nullable=False),
    sa.Column("current_revision", sa.BigInteger, nullable=False),
    sa.Column("binding_hash", sa.String(64), nullable=False))


def midnight(day):
    return datetime.combine(day, time.min) - OFFSET


def consistent_snapshot(conn):
    # SQLite's legacy transaction control otherwise starts only on the first write.
    if conn.dialect.name == "sqlite":
        if not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql("BEGIN")
    else:
        conn.execution_options(isolation_level="REPEATABLE READ")


def versions(conn, first, last, platform_id=""):
    # Include legacy installations whose imported facts predate change tracking.
    ids = [platform_id] if platform_id else list(conn.scalars(
        sa.select(platforms.c.id).union(sa.select(usage.c.platform_id).distinct())))
    changes = day_changes.c
    marks = built.c
    revisions = {(p,d):v for p,d,v in conn.execute(
        sa.select(day_changes).where(changes.platform_id.in_(ids),
            changes.day.between(first-DAY,last)))}
    recorded = {(p,d):(a,b,h) for p,d,a,b,h in conn.execute(
        sa.select(built).where(marks.platform_id.in_(ids), marks.day.between(first,last)))}
    hashes = {p:sha256() for p in ids}
    for p,kind,sid,owner in conn.execute(sa.select(bindings).where(
            bindings.c.platform_id.in_(ids)).order_by(*bindings.primary_key.columns)):
        hashes[p].update(json.dumps([kind,sid,owner],separators=(",",":")).encode()+b"\n")
    expected = {}
    for p in ids:
        digest = hashes[p].hexdigest()
        for i in range((last-first).days+1):
            d = first + i*DAY
            expected[p,d] = (revisions.get((p,d-DAY),0),revisions.get((p,d),0),digest)
    return expected, recorded


def raw_rows(conn, pid, first, last):
    # Filter with the (platform_id, at) index before grouping by local calendar day.
    at = usage.c.at
    day = (sa.func.date(at,"+8 hours") if conn.dialect.name=="sqlite"
           else sa.func.date(sa.func.timestampadd(sa.literal_column("HOUR"),8,at)))
    day = sa.type_coerce(day,sa.Date)
    joined,owner,_ = ownership(usage)
    person = sa.func.coalesce(owner,"")
    group = sa.func.coalesce(usage.c.group_name,"")
    return sa.select(day.label("day"), person.label("emp_no"), group.label("group_name"),
        sa.func.count().label("requests"), sa.func.sum(usage.c.tokens).label("tokens"),
        sa.func.sum(usage.c.cost).label("cost")).select_from(joined).where(
            usage.c.platform_id==pid, at>=midnight(first), at<midnight(last+DAY)
        ).group_by(day,person,group)


def rebuild(engine, limit=8, today=None):
    today = today or datetime.now(CST).date()
    with engine.connect() as conn:
        consistent_snapshot(conn)
        expected, recorded = versions(conn,today-59*DAY,today)
        pending = sorted((k for k,v in expected.items() if recorded.get(k)!=v),
                         key=lambda k:(k[1],k[0]), reverse=True)
    for pid, day in pending[:limit]:
        with engine.connect() as conn:
            consistent_snapshot(conn)
            # Capture versions and facts in the same snapshot. Concurrent updates
            # make this mark stale and readers immediately fall back for that slice.
            current, _ = versions(conn,day,day,pid)
            prev, rev, digest = current[pid,day]
            upsert(conn,built,[dict(platform_id=pid,day=day,previous_revision=prev,
                                    current_revision=rev,binding_hash=digest)])
            rows = [dict(r,platform_id=pid) for r in conn.execute(raw_rows(conn,pid,day,day)).mappings()]
            conn.execute(daily.delete().where(daily.c.platform_id==pid,daily.c.day==day))
            if rows:
                conn.execute(daily.insert(),rows)
            conn.commit()
    return len(pending[:limit])


def overview_rows(conn, first, last, user, platform_id, studio):
    expected, recorded = versions(conn,first,last,platform_id)
    ready = defaultdict(list)
    missing = defaultdict(list)
    for (pid, day), version in expected.items():
        target = ready if recorded.get((pid,day))==version else missing
        target[pid].append(day)
    fields = ["day","emp_no","group_name","requests","tokens","cost"]
    queries = []
    if ready:
        predicates = [sa.and_(daily.c.platform_id==pid,daily.c.day.in_(days))
                      for pid,days in ready.items()]
        queries.append(sa.select(*(daily.c[k] for k in fields)).where(sa.or_(*predicates)))
    for pid, days in missing.items():
        start = end = days[0]
        for day in days[1:]:
            if day != end+DAY:
                queries.append(raw_rows(conn,pid,start,end))
                start = day
            end = day
        queries.append(raw_rows(conn,pid,start,end))
    if not queries:
        return
    # Execute source slices separately to avoid DB limits on UNIONs for many platforms.
    for query in queries:
        facts = query.subquery()
        joined = facts.outerjoin(employees,employees.c.emp_no==facts.c.emp_no)
        scoped = sa.select(facts,employees.c.name,employees.c.studio).select_from(joined)
        if user["role"]!="admin":
            scoped = scoped.where(employees.c.studio==user["studio"])
        if studio:
            scoped = scoped.where(employees.c.studio==("" if studio=="__none__" else studio))
        yield from conn.execute(scoped)
