"""Searchable audit records: scoped local evidence and on-demand read-only Sub2 events."""
from datetime import date
from typing import Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query

from .auth import require_menu
from .db import engine
from .identity import employees, ownership
from .prompt_results import results
from .prompt_views import iso
from . import source

router = APIRouter(prefix="/api/audit-records")
PAGE = 25


def grouped_results(user, username="", key_name=""):
    r = results.c
    join, owner, _ = ownership(results)
    # Admin counts use the source identity. Attribute the group only when all
    # contributing keys belong to the same employee.
    one_owner = sa.case((sa.and_(sa.func.count(owner)==sa.func.count(),
                         sa.func.min(owner)==sa.func.max(owner)),sa.func.min(owner)))
    groups = sa.select(one_owner.label("owner"), sa.func.min(r.id).label("id"),
        sa.func.sum(r.repeat_count).label("used_times"), sa.func.min(r.first_at).label("first_at"),
        sa.func.max(r.last_at).label("last_at")).select_from(join)
    if user["role"] == "viewer":
        groups = groups.where(employees.c.studio == user["studio"])
        groups = groups.group_by(owner)
    for column,value in ((r.username,username),(r.api_key_name,key_name)):
        if value:
            groups = groups.where(column==value)
    g = groups.group_by(r.identity_hash).subquery()
    return sa.select(g, employees.c.name, r.platform_id, r.username, r.api_key_name, r.text).select_from(
        g.join(results, g.c.id == r.id).outerjoin(employees, employees.c.emp_no == g.c.owner)
    ).order_by(g.c.last_at.desc(), g.c.id)


@router.get("/questions")
def questions(q: str = Query("", max_length=160), offset: int = Query(0, ge=0), user=Depends(require_menu("audit")),
              username: str = "", key_name: str = "", limit:int=Query(PAGE,ge=1,le=100)):
    stmt = grouped_results(user,username,key_name)
    term = q.strip().casefold()
    if not term:
        stmt = stmt.offset(offset).limit(limit+1)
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
                rows.append(dict(id=row["id"], employee=row["name"] or "待归属", emp_no=row["owner"] or "",
                    platform=row["platform_id"], username=row["username"], key=row["api_key_name"],
                    first=iso(row["first_at"]), last=iso(row["last_at"]), count=int(row["used_times"]),
                    preview=row["text"][:140], truncated=len(row["text"])>140))
                if len(rows)>limit:
                    break
        finally:
            stream.close()
        if not rows and not any((term,offset,username,key_name)) and user["role"] != "viewer":
            return {"rows":[],"more":False,"empty_reason":"暂未采集到符合提取规则的提问。可在平台管理查看提问采集进度。"}
    return {"rows":rows[:limit],"more":len(rows)>limit}


@router.get("/questions/{result_id}")
def question(result_id: str, user=Depends(require_menu("audit"))):
    join, owner, _ = ownership(results)
    stmt = sa.select(results.c.text).select_from(join).where(results.c.id==result_id)
    if user["role"] == "viewer":
        stmt=stmt.where(employees.c.studio==user["studio"])
    with engine.connect() as c:
        text=c.scalar(stmt)
    if text is None:
        raise HTTPException(404,"提问不存在或不在授权范围")
    return {"text":text}


@router.get("/platforms")
def platforms(user=Depends(require_menu("audit", legacy_readonly=True))):
    with engine.connect() as c:
        rows=c.execute(sa.select(source.platforms.c.id,source.platforms.c.name).order_by(source.platforms.c.name))
        return {"items":[dict(row._mapping) for row in rows]}


@router.get("/raw/{pid}")
def raw_records(pid: str, day: date, q: str = Query("", max_length=160),
                before: int | None = Query(None, gt=0), scope: Literal["all","identity","body"]="all",
                user=Depends(require_menu("audit", legacy_readonly=True)),limit:int=Query(PAGE,ge=1,le=100)):
    low,high=source.bounds(day)
    conditions=["e.created_at >= %(low)s", "e.created_at < %(high)s"]
    params={"low":low,"high":high}
    if before is not None:
        conditions.append("""(e.created_at, e.id) < (SELECT created_at, id
            FROM public.prompt_audit_events WHERE id = %(before)s)""")
        params["before"]=before
    body_search = scope == "body" and bool(q.strip())
    if q.strip():
        params["term"]=q.strip()
        if not body_search:
            matches=["e.id::text = %(term)s","strpos(lower(e.username_snapshot),lower(%(term)s))>0",
                     "strpos(lower(e.api_key_name_snapshot),lower(%(term)s))>0"]
            if scope=="all":
                matches.append("strpos(lower(e.full_prompt),lower(%(term)s))>0")
            conditions.append("("+" OR ".join(matches)+")")
    # Limit index-ordered candidates before touching TOASTed prompt bodies.
    # For a body search the extra candidate signals that another block exists.
    batch_size=max(64,limit) if body_search else limit
    params["limit"]=batch_size+1
    sql="""WITH batch AS MATERIALIZED (
        SELECT e.id, e.created_at, e.username_snapshot, e.api_key_name_snapshot, e.full_prompt
        FROM public.prompt_audit_events e WHERE """+" AND ".join(conditions)+"""
        ORDER BY e.created_at DESC, e.id DESC LIMIT %(limit)s
    ) SELECT b.id::text AS id, b.created_at AS at, b.username_snapshot AS username,
        b.api_key_name_snapshot AS key, left(b.full_prompt,140) AS preview"""
    if body_search:
        sql+=", strpos(lower(b.full_prompt), lower(%(term)s)) > 0 AS matched"
    sql+=" FROM batch b ORDER BY b.created_at DESC, b.id DESC"
    try:
        with source.open_source(source.get_platform(pid)) as pg:
            pg.execute("SET LOCAL statement_timeout = '12s'")
            rows=pg.execute(sql,params).fetchall()
    except source.SourceError as exc:
        if getattr(exc.__cause__, "sqlstate", None)=="57014":
            raise HTTPException(504,"原始提交查询被取消或超时，请稍后重试，或按账号 / Key 检索。") from exc
        raise HTTPException(exc.code,str(exc)) from exc
    if body_search:
        matches=[r for r in rows[:batch_size] if r.pop("matched")]
        more=len(matches)>limit or len(rows)>batch_size
        cursor=None
        if len(matches)>limit:
            cursor=matches[limit-1]["id"]
        elif more:
            cursor=rows[batch_size-1]["id"]
        return {"rows":matches[:limit],"more":more,"next_before":cursor}
    return {"rows":rows[:limit],"more":len(rows)>limit}


@router.get("/raw/{pid}/{event_id}")
def raw_record(pid: str, event_id: int, user=Depends(require_menu("audit", legacy_readonly=True))):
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
