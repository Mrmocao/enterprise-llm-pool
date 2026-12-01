"""UTC hourly aggregates with fact-level fallback until a day revision is current."""
from datetime import datetime, time, timedelta
import sqlalchemy as sa
from .db import engine, metadata
from .source import usage, day_changes, upsert, money

hourly = sa.Table("hg_hourly", metadata,
    sa.Column("platform_id", sa.String(64), nullable=False), sa.Column("at", sa.DateTime, nullable=False),
    sa.Column("user_id", sa.BigInteger), sa.Column("key_id", sa.BigInteger),
    sa.Column("model", sa.String(255)), sa.Column("group_name", sa.String(128)),
    sa.Column("tokens", sa.BigInteger, nullable=False), sa.Column("cost", money, nullable=False),
    sa.Column("requests", sa.BigInteger, nullable=False),
    sa.Index("ix_hgh_at","at"),sa.Index("ix_hgh_pid_at","platform_id","at"))
built = sa.Table("hg_built", metadata,
    sa.Column("platform_id",sa.String(64),primary_key=True),sa.Column("day",sa.Date,primary_key=True),
    sa.Column("revision",sa.BigInteger,nullable=False))

def hour(c, at):
    return (sa.func.strftime("%Y-%m-%d %H:00:00", at) if c.dialect.name=="sqlite"
            else sa.func.date_format(at,"%Y-%m-%d %H:00:00"))

def time_range(c, table, low, high):
    # SQLite stores strftime-built hours without fractional seconds. Compare in
    # the same format at exact boundaries so midnight neither leaks nor disappears.
    if table is hourly and c.dialect.name == "sqlite":
        low, high = [t.isoformat(sep=" ", timespec="auto") for t in (low,high)]
    return sa.and_(table.c.at>=low,table.c.at<high)

def source_slices(conn, pid, low, high):
    """Yield disjoint indexed ranges, using hourly facts only for current UTC days."""
    d, b = day_changes.c, built.c
    current = set(conn.scalars(sa.select(d.day).join(built,
        sa.and_(d.platform_id==b.platform_id,d.day==b.day,d.revision==b.revision)
    ).where(d.platform_id==pid,d.day.between(low.date(),high.date()))))
    start = low
    while start < high:
        covered = start.date() in current
        end = datetime.combine(start.date()+timedelta(days=1),time.min)
        while end < high and (end.date() in current) == covered:
            end += timedelta(days=1)
        end = min(end,high)
        yield hourly if covered else usage, start, end
        start = end


def rebuild(limit=8):
    d,b=day_changes.c,built.c
    relation=day_changes.outerjoin(built,(d.platform_id==b.platform_id)&(d.day==b.day))
    with engine.connect() as c:
        pending=c.execute(sa.select(d.platform_id,d.day).select_from(relation)
            .where(sa.or_(b.revision.is_(None),b.revision!=d.revision)).order_by(d.day.desc()).limit(limit)).all()
    for pid, day in pending:
        with engine.begin() as c:
            revision=c.execute(sa.select(d.revision).where(d.platform_id==pid,d.day==day).with_for_update()).scalar_one()
            low=datetime.combine(day,time.min)
            high=low+timedelta(days=1)
            def in_range(table):
                return sa.and_(table.c.platform_id==pid,time_range(c,table,low,high))
            c.execute(hourly.delete().where(in_range(hourly)))
            h=hour(c,usage.c.at)
            dims=[usage.c.platform_id,h,usage.c.user_id,usage.c.key_id,usage.c.model,usage.c.group_name]
            aggregates=sa.select(*dims,sa.func.sum(usage.c.tokens),sa.func.sum(usage.c.cost),sa.func.count()).where(in_range(usage)).group_by(*dims)
            c.execute(hourly.insert().from_select(["platform_id","at","user_id","key_id","model","group_name","tokens","cost","requests"],aggregates))
            upsert(c,built,[dict(platform_id=pid,day=day,revision=revision)])
    return len(pending)

def read_facts(c, low, high):
    """Select compacted days and only uncovered raw days in the same DB snapshot."""
    d,b=day_changes.c,built.c
    revisions=c.execute(sa.select(d.platform_id,d.day,d.revision,b.revision).select_from(
        day_changes.outerjoin(built,(d.platform_id==b.platform_id)&(d.day==b.day)))
        .where(d.day>=low.date(),d.day<=high.date())).all()
    columns=["platform_id","at","user_id","key_id","model","group_name","tokens","cost"]
    def ranged(tab):
        return time_range(c,tab,low,high)
    # Inserts through the collector always carry a day revision. The correlated
    # check also handles manually restored/legacy facts without revision rows.
    def covered(tab):
        return sa.exists(sa.select(1).select_from(built.join(day_changes,(d.platform_id==b.platform_id)&(d.day==b.day)&(d.revision==b.revision)))
            .where(b.platform_id==tab.c.platform_id,b.day==sa.func.date(tab.c.at)))
    raw=sa.select(*(usage.c[k] for k in columns),sa.literal(1).label("requests")).where(ranged(usage))
    compact=sa.select(*(hourly.c[k] for k in columns),hourly.c.requests).where(ranged(hourly))
    if revisions and all(row[2]==row[3] for row in revisions):
        return compact.subquery("facts")
    if not any(row[2]==row[3] for row in revisions):
        return raw.subquery("facts")
    return compact.where(covered(hourly)).union_all(raw.where(~covered(usage))).subquery("facts")

