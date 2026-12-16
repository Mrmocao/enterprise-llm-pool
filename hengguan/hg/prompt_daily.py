"""Compact daily question counts. Resolve ownership at read time, including rebindings."""
from datetime import datetime
from time import monotonic

import sqlalchemy as sa

from .daily import DAY, OFFSET, midnight
from .db import metadata
from .identity import employees, ownership
from .prompt_extract import sql_prompts
from .prompt_results import hashed
from .source import CST, upsert

daily = sa.Table("hg_prompt_daily", metadata,
    sa.Column("day", sa.Date, primary_key=True),
    sa.Column("result_id", sa.String(64), primary_key=True),
    sa.Column("identity_hash", sa.String(64), nullable=False),
    sa.Column("platform_id", sa.String(64), nullable=False),
    sa.Column("user_id", sa.BigInteger), sa.Column("key_id", sa.BigInteger),
    sa.Column("n", sa.BigInteger, nullable=False))
days = sa.Table("hg_prompt_days", metadata,
    sa.Column("day", sa.Date, primary_key=True), sa.Column("ready", sa.Boolean, nullable=False))


def invalidate(c, dates):
    # Writers also create missing marks so a concurrent first build cannot miss a change.
    upsert(c, days, [dict(day=d, ready=False) for d in sorted(dates)])


def build_day(c, day):
    # Take the marker lock before the first snapshot read. An ingest committing
    # after this snapshot will mark the day dirty in its own transaction.
    invalidate(c, {day})
    p = sql_prompts.c
    query = sa.select(p.platform_id, p.user_id, p.key_id, p.username, p.api_key_name, p.digest).where(
        p.at >= midnight(day), p.at < midnight(day+DAY))
    groups = {}
    for pid, uid, kid, name, key, digest in c.execute(query.execution_options(yield_per=1000)):
        identity = (pid, uid, name, key, digest)
        bucket = (identity, kid)
        groups[bucket] = groups.get(bucket, 0) + 1
    c.execute(daily.delete().where(daily.c.day == day))
    rows = []
    for (identity, kid), n in groups.items():
        fingerprint = hashed(identity)
        rows.append(dict(day=day, result_id=hashed([fingerprint, kid]), identity_hash=fingerprint,
                         platform_id=identity[0], user_id=identity[1], key_id=kid, n=n))
        if len(rows) == 500:
            c.execute(daily.insert(), rows)
            rows.clear()
    if rows:
        c.execute(daily.insert(), rows)
    c.execute(days.update().where(days.c.day == day).values(ready=True))


def rebuild(engine, limit=8, today=None, time_budget=15):
    today = today or datetime.now(CST).date()
    started = monotonic()
    with engine.connect() as c:
        ready = set(c.scalars(sa.select(days.c.day).where(days.c.ready, days.c.day >= today-59*DAY)))
    done = 0
    for i in range(60):
        day = today-i*DAY
        if day in ready:
            continue
        if done >= limit or (done and monotonic()-started >= time_budget):
            break
        with engine.begin() as c:
            build_day(c, day)
        done += 1
    return done


def counts(c, user, first, last):
    ready = set(c.scalars(sa.select(days.c.day).where(days.c.ready, days.c.day.between(first, last))))
    if not ready:
        return None
    joined, owner, _ = ownership(daily)
    stmt = sa.select(owner, sa.func.count(sa.distinct(daily.c.identity_hash)),
                     sa.func.sum(daily.c.n)).select_from(joined).where(
        daily.c.day.between(first, last), owner.is_not(None)).group_by(owner)
    if user["role"] == "viewer":
        stmt = stmt.where(employees.c.studio == user["studio"])
    if len(ready) == (last-first).days+1:
        return c.execute(stmt)
    # During catch-up, merge only the uncovered dates with published hashes.
    partial = sa.select(owner, daily.c.identity_hash, daily.c.n).select_from(joined).where(
        daily.c.day.in_(sorted(ready)), owner.is_not(None))
    if user["role"] == "viewer":
        partial = partial.where(employees.c.studio == user["studio"])
    identities, totals = {}, {}
    def add(emp, identity, n):
        identities.setdefault(emp, set()).add(identity)
        totals[emp] = totals.get(emp, 0)+n
    for row in c.execute(partial):
        add(*row)
    p = sql_prompts.c
    joined, owner, _ = ownership(sql_prompts)
    missing = [first+i*DAY for i in range((last-first).days+1) if first+i*DAY not in ready]
    query = sa.select(owner, p.platform_id, p.user_id, p.username, p.api_key_name, p.digest).select_from(
        joined).where(owner.is_not(None), sa.or_(*(sa.and_(p.at >= midnight(d), p.at < midnight(d+DAY))
                                                  for d in missing)))
    if user["role"] == "viewer":
        query = query.where(employees.c.studio == user["studio"])
    for emp, *identity in c.execute(query.execution_options(yield_per=1000)):
        add(emp, hashed(identity), 1)
    return [(emp, len(keys), totals[emp]) for emp, keys in identities.items()]
