"""Searchable audit records: scoped local evidence and on-demand read-only Sub2 events."""
from datetime import date

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query

from .auth import admin, current_user
from .db import engine
from .identity import employees, ownership
from .prompt_results import results
from .prompt_views import iso
from . import source

router = APIRouter(prefix="/api/audit-records")
PAGE = 25


def grouped_results(user):
    r = results.c
    join, owner, _ = ownership(results)
    groups = sa.select(owner.label("owner"), sa.func.min(r.id).label("id"),
        sa.func.sum(r.repeat_count).label("used_times"), sa.func.min(r.first_at).label("first_at"),
        sa.func.max(r.last_at).label("last_at")).select_from(join).where(employees.c.emp_no.is_not(None))
    if user["role"] != "admin":
        groups = groups.where(employees.c.studio == user["studio"])
    g = groups.group_by(owner, r.identity_hash).subquery()
    return sa.select(g, employees.c.name, r.platform_id, r.username, r.api_key_name, r.text).select_from(
        g.join(results, g.c.id == r.id).join(employees, employees.c.emp_no == g.c.owner)
    ).order_by(g.c.last_at.desc(), g.c.id)


@router.get("/questions")
def questions(q: str = Query("", max_length=160), offset: int = Query(0, ge=0), user=Depends(current_user)):
    stmt = grouped_results(user)
    term = q.strip().casefold()
    if not term:
        stmt = stmt.offset(offset).limit(PAGE+1)
    rows = []
    with engine.connect() as c:
        # Encrypted bodies cannot be searched with LIKE. Decrypt local unique
        # questions in bounded batches and stop after the requested page.
        stream = c.execute(stmt.execution_options(yield_per=32))
        try:
            for row in stream.mappings():
                if term:
                    if not any(term in str(row[k] or "").casefold() for k in
                               ("owner","name","username","api_key_name","text","platform_id")):
                        continue
                    if offset:
                        offset -= 1
                        continue
                rows.append(dict(id=row["id"], employee=row["name"], emp_no=row["owner"],
                    platform=row["platform_id"], username=row["username"], key=row["api_key_name"],
                    first=iso(row["first_at"]), last=iso(row["last_at"]), count=int(row["used_times"]),
                    preview=row["text"][:140]))
                if len(rows)>PAGE:
                    break
        finally:
            stream.close()
    return {"rows":rows[:PAGE],"more":len(rows)>PAGE}


@router.get("/questions/{result_id}")
def question(result_id: str, user=Depends(current_user)):
    join, owner, _ = ownership(results)
    stmt = sa.select(results.c.text).select_from(join).where(results.c.id==result_id, employees.c.emp_no.is_not(None))
    if user["role"]!="admin":
        stmt=stmt.where(employees.c.studio==user["studio"])
    with engine.connect() as c:
        text=c.scalar(stmt)
    if text is None:
        raise HTTPException(404,"提问不存在或不在授权范围")
    return {"text":text}


@router.get("/platforms")
def platforms(user=Depends(admin)):
    with engine.connect() as c:
        rows=c.execute(sa.select(source.platforms.c.id,source.platforms.c.name).order_by(source.platforms.c.name))
        return {"items":[dict(row._mapping) for row in rows]}


@router.get("/raw/{pid}")
def raw_records(pid: str, day: date, q: str = Query("", max_length=160),
                before: int | None = Query(None, gt=0), user=Depends(admin)):
    low,high=source.bounds(day)
    conditions=["created_at >= %(low)s", "created_at < %(high)s"]
    params={"low":low,"high":high,"limit":PAGE+1}
    if before is not None:
        conditions.append("id < %(before)s")
        params["before"]=before
    if q.strip():
        conditions.append("""(id::text = %(term)s OR
            strpos(lower(username_snapshot),lower(%(term)s))>0 OR
            strpos(lower(api_key_name_snapshot),lower(%(term)s))>0 OR
            strpos(lower(full_prompt),lower(%(term)s))>0)""")
        params["term"]=q.strip()
    sql="""SELECT id::text AS id, created_at AS at, username_snapshot AS username,
        api_key_name_snapshot AS key, left(full_prompt,140) AS preview
        FROM public.prompt_audit_events WHERE """+" AND ".join(conditions)+" ORDER BY id DESC LIMIT %(limit)s"
    try:
        with source.open_source(source.get_platform(pid)) as pg:
            pg.execute("SET LOCAL statement_timeout = '12s'")
            rows=pg.execute(sql,params).fetchall()
    except source.SourceError as exc:
        raise HTTPException(exc.code,str(exc)) from exc
    return {"rows":rows[:PAGE],"more":len(rows)>PAGE}


@router.get("/raw/{pid}/{event_id}")
def raw_record(pid: str, event_id: int, user=Depends(admin)):
    try:
        with source.open_source(source.get_platform(pid)) as pg:
            row=pg.execute("""SELECT id::text AS id, user_id, api_key_id, created_at AS at,
                username_snapshot AS username, api_key_name_snapshot AS key, full_prompt AS text
                FROM public.prompt_audit_events WHERE id=%s""",(event_id,)).fetchone()
    except source.SourceError as exc:
        raise HTTPException(exc.code,str(exc)) from exc
    if row is None:
        raise HTTPException(404,"源库中没有这条审计提交")
    return row
