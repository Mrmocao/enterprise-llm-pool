"""Interactive usage charts read the application database's committed hourly rollup."""
from datetime import date, datetime, timedelta
from typing import Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException

from .analytics import CST, DAY, OFFSET, midnight, period_range, tally, add
from .auth import check_menus, require_menu
from .db import engine
from .identity import bindings, employees, ownership
from .rollup import hourly, built
from .source import day_changes, platforms, progress, source_days

router = APIRouter(prefix="/api")
HOUR = timedelta(hours=1)


def allowed_platforms(conn, user, platform_id):
    q = sa.select(platforms.c.id)
    if user["role"] == "viewer":
        visible = sa.select(bindings.c.platform_id).join(
            employees, bindings.c.emp_no == employees.c.emp_no
        ).where(employees.c.studio == user["studio"])
        q = q.where(platforms.c.id.in_(visible))
    if platform_id:
        q = q.where(platforms.c.id == platform_id)
    return list(conn.scalars(q))


def coverage(conn, ids, low, high):
    changes = day_changes.c
    versions = built.c
    joined = day_changes.outerjoin(built, (changes.platform_id == versions.platform_id)
                                   & (changes.day == versions.day))
    pending = set(conn.execute(sa.select(changes.platform_id, changes.day).select_from(joined)
        .where(changes.platform_id.in_(ids), changes.day >= low.date(), changes.day <= high.date(),
               sa.or_(versions.revision.is_(None), versions.revision != changes.revision))).tuples())
    days = set(conn.execute(sa.select(source_days.c.platform_id, source_days.c.day)
        .where(source_days.c.platform_id.in_(ids), source_days.c.matched.is_(True),
               source_days.c.day >= (low + OFFSET).date(), source_days.c.day <= (high + OFFSET).date())).tuples())
    clocks = dict(conn.execute(sa.select(progress.c.platform_id, progress.c.watermark)
        .where(progress.c.stream == "usage", progress.c.platform_id.in_(ids))).tuples().all())
    return pending, days, clocks


def compare_hours(points, start_day):
    buckets = {p["at"]: p for p in points}
    result = []
    for hour in range(24):
        local = datetime.combine(start_day, datetime.min.time()) + hour * HOUR
        stamp = local.isoformat(timespec="minutes")
        current = buckets.get(stamp, dict(at=stamp, status="future", values=None))
        prior = [buckets[(local - n * DAY).isoformat(timespec="minutes")] for n in range(1, 8)]
        # A verified empty hour contributes zero. Missing hours cannot supply
        # a seven-day mean, and observed but unverified data stays labelled.
        mean = None
        if all(p["values"] is not None for p in prior):
            mean = {k: sum(p["values"][k] for p in prior) / 7 for k in tally()}
        status = "complete" if all(p["status"] == "complete" for p in prior) else "unverified"
        result.append(dict(**current, yesterday=prior[0], average=dict(values=mean, status=status)))
    return result


def series(conn, user, now, days, grain, day, platform_id="", studio="", emp_no="",
           user_id=None, key_id=None, unassigned=False, group_name=None, without_key=False,
           compare=False, start_day=None, end_day=None):
    today = now.date()
    first, last, _ = period_range(days, today, start_day, end_day)
    if day is not None and (grain != "hour" or not first <= day <= last):
        raise HTTPException(422, "小时明细日期超出所选周期")
    if (user_id is not None or key_id is not None) and not platform_id:
        raise HTTPException(422, "查询指定账号或 Key 时需要平台 ID")
    if compare and grain != "hour":
        raise HTTPException(422, "请选择按小时对比")

    step = HOUR if grain == "hour" else DAY
    start_day = (day or last) if grain == "hour" else first
    start = midnight(start_day)
    end = midnight(start_day + DAY if grain == "hour" else last + DAY)
    # Include one preceding bucket for the first displayed point's delta.
    low = start - (7 * DAY if compare else step)
    current_hour = now.replace(minute=0, second=0, microsecond=0, tzinfo=None) - OFFSET
    high = min(end, current_hour + HOUR)
    ids = allowed_platforms(conn, user, platform_id)
    pending, verified, clocks = coverage(conn, ids, low, high)
    h = hourly.c
    stmt = sa.select(h.at, sa.func.sum(h.tokens).label("tokens"),
                     sa.func.sum(h.cost).label("cost"), sa.func.sum(h.requests).label("requests"))
    if emp_no or unassigned or studio or user["role"] == "viewer":
        joined, owner, _ = ownership(hourly)
        stmt = stmt.select_from(joined)
        if user["role"] == "viewer":
            stmt = stmt.where(employees.c.studio == user["studio"])
        if studio:
            stmt = stmt.where(employees.c.studio == ("" if studio == "__none__" else studio))
        if emp_no:
            stmt = stmt.where(owner == emp_no)
        if unassigned:
            stmt = stmt.where(owner.is_(None))
    if user_id is not None:
        stmt = stmt.where(h.user_id == user_id)
    if key_id is not None:
        stmt = stmt.where(h.key_id == key_id)
    if without_key:
        stmt = stmt.where(h.key_id.is_(None))
    if group_name is not None:
        stmt = stmt.where(sa.func.coalesce(h.group_name, "") == group_name)
    # SQLite's strftime rollup stores whole seconds; SQLAlchemy's DATETIME
    # parameter would append .000000 and exclude a bucket exactly at low.
    lower, upper = low, high
    if conn.dialect.name == "sqlite":
        lower, upper = (v.strftime("%Y-%m-%d %H:%M:%S") for v in (low, high))
    rows = conn.execute(stmt.where(h.platform_id.in_(ids), h.at >= lower, h.at < upper).group_by(h.at))
    by_time = {}
    for row in rows:
        stamp = row.at if grain == "hour" else midnight((row.at + OFFSET).date())
        add(by_time.setdefault(stamp, tally()), row)

    points = []
    stamp = low
    while stamp < high:
        local = stamp + OFFSET
        right = stamp + step
        utc_dates = {stamp.date(), (min(right, high) - timedelta(microseconds=1)).date()}
        stale = any((pid, d) in pending for pid in ids for d in utc_dates)
        complete = bool(ids) and all((pid, local.date()) in verified or
            (local.date() == today and clocks.get(pid) is not None and clocks[pid] >= right) for pid in ids)
        status = ("updating" if stale else "partial" if right > current_hour
                  else "complete" if complete else "unverified")
        observed = by_time.get(stamp)
        values = observed if observed is not None else tally() if status == "complete" else None
        points.append(dict(at=local.isoformat(timespec="minutes"), status=status, values=values))
        stamp = right
    if compare:
        return dict(grain=grain, compare=True, day=start_day, today=today, first=first, last=last,
                    points=compare_hours(points, start_day))
    return dict(grain=grain, day=start_day, first=first, last=last, previous=points[0], points=points[1:])


@router.get("/usage-trend")
def usage_trend(days: int = 7, grain: Literal["day", "hour"] = "day", day: date | None = None,
                platform_id: str = "", studio: str = "", emp_no: str = "", user_id: int | None = None,
                key_id: int | None = None, unassigned: bool = False, group_name: str | None = None, without_key: bool = False,
                compare: bool = False, start_day: date | None = None, end_day: date | None = None,
                user=Depends(require_menu("usage", "users"))):
    if emp_no or user_id is not None or key_id is not None or unassigned or group_name is not None or without_key:
        check_menus(user, "users")
    with engine.connect() as conn:
        return series(conn, user, datetime.now(CST), days, grain, day, platform_id, studio,
                      emp_no, user_id, key_id, unassigned, group_name, without_key, compare,
                      start_day, end_day)

