"""Current-period audit, deduplicated snapshots and evidence-bound LLM summaries."""
from collections import OrderedDict
from threading import Lock
from time import monotonic
from datetime import date, datetime, timedelta
import hashlib
import json
import re
from typing import Literal
from uuid import uuid4

import httpx
import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from . import ops, prompt_views, prompt_daily
from .auth import require_menu
from .daily import overview_rows, consistent_snapshot
from .db import metadata, engine, secret_box
from .identity import bindings, employees, ownership, identity_filter
from .source import audit_events as events, usage
from .prompt_extract import sql_prompts

router = APIRouter(prefix="/api/activity")
Period = Literal["day","week","month"]
confirmations = sa.Table("hg_prompt_confirmations",metadata,
    sa.Column("platform_id",sa.String(64),primary_key=True),
    sa.Column("event_id",sa.BigInteger,primary_key=True,autoincrement=False),
    sa.Column("owner",sa.String(60),nullable=False),
    sa.Column("digest",sa.String(64),nullable=False),sa.Column("text",sa.Text,nullable=False),
    sa.Column("reviewer",sa.String(80),nullable=False),sa.Column("updated",sa.DateTime,nullable=False))


def reviewed_fields(join,emp):
    cf=confirmations.c
    joined=join.outerjoin(confirmations,sa.and_(cf.platform_id==events.c.platform_id,
        cf.event_id==events.c.source_id,cf.owner==emp))
    state=sa.case((cf.event_id.is_not(None),"ready"),else_=events.c.state)
    return joined,state,sa.func.coalesce(cf.digest,events.c.digest),sa.func.coalesce(cf.text,events.c.text)


class VerifiedQuestion(BaseModel):
    platform_id: str = Field(min_length=1,max_length=64)
    event_id: int
    text: str = Field(min_length=1,max_length=4000)
summaries = sa.Table("hg_period_summaries", metadata,
    sa.Column("id", sa.String(64), primary_key=True), sa.Column("owner", sa.String(60), nullable=False),
    sa.Column("start_day", sa.Date, nullable=False), sa.Column("period", sa.String(8), nullable=False),
    sa.Column("model", sa.String(150), nullable=False), sa.Column("state", sa.String(16), nullable=False),
    sa.Column("updated", sa.DateTime, nullable=False), sa.Column("lease", sa.String(32)),
    sa.Column("topics", ops.json_field), sa.Column("error", sa.String(160)))
inputs = sa.Table("hg_period_summary_inputs",metadata,
    sa.Column("id",sa.String(64),primary_key=True),sa.Column("records",ops.json_field,nullable=False),
    sa.Column("basis",sa.String(16),nullable=False))
# Each group is a JSON array. Very long individual records span binary parts.
# The first part also carries reference IDs for authorization without text reads.
input_chunks = sa.Table("hg_summary_input_parts", metadata,
    sa.Column("summary_id",sa.String(64),primary_key=True),
    sa.Column("first_item",sa.Integer,primary_key=True,autoincrement=False),
    sa.Column("part",sa.Integer,primary_key=True,autoincrement=False),
    sa.Column("end_item",sa.Integer,nullable=False),
    sa.Column("data",sa.LargeBinary,nullable=False),sa.Column("origins",ops.json_field))

# Worst-case PyMySQL byte escaping doubles the payload. Leave ample room for
# the INSERT itself and bounded origin metadata within a 128 KiB wire packet.
MAX_CHUNK_BYTES = 48*1024


fragment_origins=sa.Table("hg_fragment_source_groups",metadata,
    sa.Column("summary_id",sa.String(64),primary_key=True),
    sa.Column("sequence",sa.Integer,primary_key=True,autoincrement=False),
    sa.Column("origins",ops.json_field,nullable=False))
fragment_ranges=sa.Table("hg_fragment_ranges",metadata,
    sa.Column("summary_id",sa.String(64),primary_key=True),
    sa.Column("evidence_first",sa.String(48)),
    sa.Column("evidence_last",sa.String(48)))


def fragment_range(items):
    first=min((x["first"] for x in items if x.get("first")),default=None)
    last=max((x["last"] for x in items if x.get("last")),default=None)
    def stamp(value):
        if not value:
            return None
        t=datetime.fromisoformat(value)
        return (t if t.tzinfo else t.replace(tzinfo=ops.LOCAL)).isoformat()
    return dict(evidence_first=stamp(first),evidence_last=stamp(last))


def write_group(c, summary_id, first_item, records, origins, count, encrypt=False):
    payload=b"["+b",".join(records)+b"]"
    # Fernet base64 expands each block. 32 KiB of plaintext fits a MySQL BLOB.
    step=32*1024 if encrypt else MAX_CHUNK_BYTES
    for part, low in enumerate(range(0,len(payload),step)):
        c.execute(input_chunks.insert().values(summary_id=summary_id,first_item=first_item,
            end_item=first_item+count,part=part,data=(b"HG1:"+secret_box.encrypt(payload[low:low+step]) if encrypt else payload[low:low+step]),
            origins=origins if part==0 else None))


def save_input(c, summary_id, items, basis):
    c.execute(inputs.insert().values(id=summary_id, records=[], basis=basis))
    if basis in ("fragments","sql_prompts"):
        c.execute(fragment_ranges.insert().values(summary_id=summary_id,**fragment_range(items)))
        refs=sorted({tuple(ref) for item in items for ref in (item.get("origins") or [[item["platform"],item["event_id"]]])})
        for i in range(0,len(refs),100):
            c.execute(fragment_origins.insert().values(summary_id=summary_id,sequence=i//100,origins=refs[i:i+100]))
    first=0
    records,origins=[],[]
    size=2
    for item in items:
        data=json.dumps(item,ensure_ascii=False,separators=(",",":")).encode("utf8")
        if records and (size+len(data)+1>MAX_CHUNK_BYTES or len(records)>=100):
            write_group(c,summary_id,first,records,origins,len(records),basis=="sql_prompts")
            first+=len(records)
            records,origins=[],[]
            size=2
        records.append(data)
        size+=len(data)+1
        if basis=="questions":
            origins.append([item["platform"],item["event_id"]])
    if records:
        write_group(c,summary_id,first,records,origins,len(records),basis=="sql_prompts")


def input_page(c,summary_id,offset,limit,owner=None,studio=None,basis=None):
    parts=input_chunks.c
    summary=parts.summary_id==summary_id
    total=c.scalar(sa.select(sa.func.max(parts.end_item)).where(summary))
    audit_table=sql_prompts if basis=="sql_prompts" else events
    join,emp,_=ownership(audit_table)
    ids=sa.tuple_(audit_table.c.platform_id,audit_table.c.source_id)

    def verify(origins):
        entries=list(set(tuple(x) for x in origins))
        for i in range(0,len(entries),100):
            chunk=entries[i:i+100]
            count=c.scalar(sa.select(sa.func.count()).select_from(join).where(ids.in_(chunk),
                emp==owner,employees.c.studio==studio))
            if count!=len(chunk):
                raise HTTPException(404,"历史摘要证据归属已变化")

    if total is None:
        records=c.scalar(sa.select(inputs.c.records).where(inputs.c.id==summary_id)) or []
        if owner:
            verify([(r.get("platform"),r.get("event_id")) for r in records])
        return records[offset:offset+limit],len(records)
    if owner:
        if basis in ("fragments","sql_prompts"):
            origins_query=sa.select(fragment_origins.c.origins).where(fragment_origins.c.summary_id==summary_id)
        else:
            origins_query=sa.select(parts.origins).where(summary,parts.part==0)
        for origins in c.scalars(origins_query):
            verify(origins)
    if not limit:
        return [],total
    query=sa.select(parts.first_item,parts.data).where(summary,parts.end_item>offset,
        parts.first_item<offset+limit).order_by(parts.first_item,parts.part)
    from itertools import groupby
    page=[]
    for first, rows in groupby(c.execute(query),key=lambda r:r.first_item):
        records=json.loads(b"".join(secret_box.decrypt(r.data[4:]) if r.data.startswith(b"HG1:") else r.data for r in rows))
        page.extend(records[max(0,offset-first):offset+limit-first])
    return page,total


# An aggregate usage snapshot references models instead of individual fact IDs.
# Pin its identity mapping to the same transaction that captured the model totals.
summary_bindings = sa.Table("hg_period_summary_bindings",metadata,
    sa.Column("summary_id",sa.String(64),primary_key=True),
    sa.Column("digest",sa.String(64),nullable=False))


def binding_fingerprint(c):
    current=c.execute(sa.select(bindings).order_by(*bindings.primary_key.columns))
    digest=hashlib.sha256()
    for row in current:
        digest.update(json.dumps(list(row),ensure_ascii=False,separators=(",",":")).encode("utf8"))
        digest.update(b"\n")
    return digest.hexdigest()


def saved_scope(c,row,user,low,high,bindings_hash,models=None):
    if row["basis"] in ("questions","fragments","sql_prompts"):
        try:
            input_page(c,row["id"],0,0,row["owner"],row["studio"],row["basis"])
        except HTTPException as exc:
            if exc.status_code==404:
                return False
            raise
        return True
    if row["scope_hash"] and row["scope_hash"]==bindings_hash:
        return True
    # Older summaries lack a binding fingerprint. If any mapping changed,
    # expose usage-only material only when the saved aggregates are reproducible.
    if models is None:
        models=usage_by_model(c,user,row["owner"],low,high)
    _,evidence_rows=evidence([],models)
    stored,count=input_page(c,row["id"],0,len(evidence_rows))
    return bool(count) and count==len(evidence_rows) and all(a["text"]==b["text"] for a,b in zip(stored,evidence_rows))


def saved_reports(c,user,period,start_day,owner=None,owners=None):
    joined=summaries.join(inputs,inputs.c.id==summaries.c.id).join(
        employees,employees.c.emp_no==summaries.c.owner).outerjoin(
        summary_bindings,summary_bindings.c.summary_id==summaries.c.id).outerjoin(
        fragment_ranges,fragment_ranges.c.summary_id==summaries.c.id)
    query=ops.scope(sa.select(summaries,inputs.c.basis,employees.c.studio,fragment_ranges.c.evidence_first,fragment_ranges.c.evidence_last,
        summary_bindings.c.digest.label("scope_hash")).select_from(joined).where(
        summaries.c.period==period,summaries.c.start_day==start_day,summaries.c.state=="generated"),user)
    if owner is not None:
        query=query.where(summaries.c.owner==owner)
    if owners is not None:
        query=query.where(summaries.c.owner.in_(owners))
    return c.execute(query.order_by(summaries.c.updated.desc(),summaries.c.id.desc())).mappings().all()


# One durable scheduling record per employee and completed natural period.
jobs = sa.Table("hg_period_jobs", metadata,
    sa.Column("id",sa.String(64),primary_key=True),
    sa.Column("owner",sa.String(60),nullable=False), sa.Column("period",sa.String(8),nullable=False),
    sa.Column("start_day",sa.Date,nullable=False), sa.Column("state",sa.String(16),nullable=False),
    sa.Column("summary_id",sa.String(64)), sa.Column("attempts",sa.Integer,nullable=False),
    sa.Column("available",sa.DateTime,nullable=False), sa.Column("lease",sa.String(32)),
    sa.Column("updated",sa.DateTime,nullable=False), sa.Column("error",sa.String(160)),
    sa.Index("ix_hgp_jobs_ready","period","state","available"))
schedule_cursor = sa.Table("hg_period_schedule",metadata,
    sa.Column("period",sa.String(8),primary_key=True),sa.Column("enabled_since",sa.Date,nullable=False),
    sa.Column("next_start",sa.Date,nullable=False))


def next_period(period, first):
    if period == "day":
        return first + ops.DAY
    if period == "week":
        return first + 7*ops.DAY
    return (first.replace(day=28)+4*ops.DAY).replace(day=1)


def period_start(period, day):
    if period == "day":
        return day
    return day - timedelta(days=day.weekday()) if period == "week" else day.replace(day=1)


def bounds(period, today=None, start_day=None):
    today = today or datetime.now(ops.LOCAL).date()
    first = start_day or period_start(period, today)
    if first > today or period_start(period, first) != first:
        raise HTTPException(422, "请选择已开始的日期，周报从周一开始，月报从月初开始")
    last = min(today, next_period(period, first) - ops.DAY)
    return first, last, ops.local_day(first), ops.local_day(last+ops.DAY)


def scoped(table, user, low, high, owner=None):
    join, emp, _ = ownership(table)
    conditions = [table.c.at >= low, table.c.at < high, emp.is_not(None)]
    if user["role"] == "viewer":
        conditions.append(employees.c.studio == user["studio"])
    if owner is not None:
        conditions.append(emp == owner)
    return join, emp, conditions


def member(conn, user, owner):
    q = ops.scope(sa.select(employees).where(employees.c.emp_no == owner), user)
    found = conn.execute(q).mappings().first()
    if not found:
        raise HTTPException(404, "员工不存在或不在授权范围")
    return dict(found)


_count_cache = OrderedDict()
_count_lock = Lock()


def raw_counts(c, user, low, high):
    joined,owner,where=prompt_views.selected(user,low=low,high=high)
    p=sql_prompts.c
    def exact(col):
        return sa.cast(col,sa.dialects.mysql.BINARY) if c.dialect.name=="mysql" else col
    groups=sa.select(owner.label("owner"),sa.func.count().label("n")).select_from(joined).where(
        *where).group_by(owner,p.platform_id,p.user_id,exact(p.username),exact(p.api_key_name),p.digest).subquery()
    return c.execute(sa.select(groups.c.owner,sa.func.count(),sa.func.sum(groups.c.n)).group_by(groups.c.owner))


def activity_counts(c, first, today, low, high, user, cache_key):
    if cache_key:
        with _count_lock:
            entry = _count_cache.get(cache_key)
            if entry and monotonic() < entry[0]:
                return entry[1]
    counts = {}
    for usage_row in overview_rows(c,first,today,user,"",""):
        counts.setdefault(usage_row.emp_no,[0,0,0])[0]+=int(usage_row.requests)
    rows = prompt_daily.counts(c, user, first, today)
    if rows is None:
        rows = raw_counts(c, user, low, high)
    for emp,n,events_count in rows:
        counts.setdefault(emp,[0,0,0])[1:]=[n,int(events_count)]
    if cache_key:
        with _count_lock:
            _count_cache[cache_key] = (monotonic()+90, counts)
            _count_cache.move_to_end(cache_key)
            if len(_count_cache)>32:
                _count_cache.popitem(last=False)
    return counts


@router.get("")
def overview(period: Period="week", start_day: date | None=None, user=Depends(require_menu("audit")),
             offset:int=Query(0,ge=0), limit:int|None=Query(None,ge=1,le=100), q:str=""):
    first, today, low, high = bounds(period, start_day=start_day)
    with engine.connect() as c:
        consistent_snapshot(c)
        people = c.execute(ops.scope(sa.select(employees).order_by(employees.c.emp_no),user)).mappings().all()
        # Revalidate bindings and visible staff on every page, including a cache hit.
        mapping = binding_fingerprint(c) if limit else None
        key = (c.engine, first, today, user["role"], user.get("studio"), mapping,
               tuple(r["emp_no"] for r in people)) if limit else None
        counts = activity_counts(c,first,today,low,high,user,key)
        roster = {}
        term = q.strip().casefold()
        for person in people:
            if term and not any(term in person[k].casefold() for k in ("name","emp_no","studio")):
                continue
            emp = person["emp_no"]
            requests,questions,events_count = counts.get(emp,(0,0,0))
            roster[emp] = dict(emp_no=emp,name=person["name"],studio=person["studio"],requests=requests,
                events=events_count,questions=questions,snapshots=0,summary_text="",summary_titles=[],
                summary_basis="none",evidence_first=None,evidence_last=None)
        ranked=sorted(roster.values(),key=lambda r:(-r["questions"],-r["requests"],r["emp_no"]))
        page=ranked[offset:offset+limit if limit else None]
        reports=saved_reports(c,user,period,first,owners=[row["emp_no"] for row in page])
        bindings_hash=mapping or (binding_fingerprint(c) if any(r["basis"]=="usage" for r in reports) else None)
        for report in reports:
            employee=roster[report["owner"]]
            if report["basis"] != ("sql_prompts" if employee["questions"] else "usage"):
                continue
            if employee["summary_text"] or not saved_scope(c,report,user,low,high,bindings_hash):
                continue
            text="\n".join(t["theme"] for t in report["topics"] or [] if t.get("theme"))
            if text:
                titles=[t["title"] for t in report["topics"] if t.get("title")]
                employee.update(summary_text=text,summary_titles=titles,summary_basis=report["basis"],evidence_first=report["evidence_first"],evidence_last=report["evidence_last"])
    return dict(first=first,last=today,rows=page,more=offset+len(page)<len(ranked))


@router.get("/{owner}/prompts")
def employee_prompts(owner:str,period:Period="week",scope:Literal["all","period"]="all",
                     start_day:date|None=None,offset:int=Query(0,ge=0),limit:int=Query(30,ge=1,le=100),
                     preview:bool=False,user=Depends(require_menu("audit"))):
    low,high=bounds(period,start_day=start_day)[2:] if scope=="period" else (None,None)
    with engine.connect() as c:
        member(c,user,owner)
        rows=prompt_views.groups(c,user,owner,low,high)
        page=prompt_views.bodies(c,rows[offset:offset+limit],preview)
        return {"rows":[prompt_views.public(r) for r in page],"total":len(rows),"scope":scope,
                "limit":limit,"offset":offset}


@router.get("/{owner}/prompts/{platform_id}/{source_id}")
def employee_prompt(owner:str,platform_id:str,source_id:int,user=Depends(require_menu("audit"))):
    with engine.connect() as c:
        member(c,user,owner)
        row=prompt_views.single(c,user,owner,platform_id,source_id)
        if row is None:
            raise HTTPException(404,"提问不存在或不在授权范围")
        return row


def usage_by_model(c,user,owner,low,high):
    j,_,where=scoped(usage,user,low,high,owner)
    where.append(identity_filter(c,usage,owner))
    q=sa.select(usage.c.model,sa.func.count(),sa.func.sum(usage.c.tokens),
                sa.func.sum(usage.c.cost)).select_from(j).where(*where).group_by(usage.c.model).order_by(usage.c.model)
    return [dict(model=m,requests=int(n),tokens=int(t),cost=str(cost)) for m,n,t,cost in c.execute(q)]


_system_block = re.compile(r"^\s*<(paseo-system|environment_context)(?:\s+[^>]*)?>.*?(?:</\1>|\Z)\s*", re.S)
_agent_stamp = re.compile(r'(?:^|\n)\s*<paseo-message\s+[^>]*\bkind="(?:agent-message|agent-lifecycle)"[^>]*?/?>\s*$', re.S)
_agent_completion = re.compile(r"^Agent [\da-fA-F-]{36}\b[^\n]* finished\.\s*Server:")


def question_body(text):
    # Paseo appends the source-agent stamp to the message it generated.
    # A system envelope may be followed by an actual user question.
    body = text
    while match := _system_block.match(body):
        body = body[match.end():]
    if body.strip() == "</image>" or _agent_stamp.search(body) or _agent_completion.match(body):
        return ""
    return body


def evidence(groups,models):
    if groups:
        unique = {}
        for group in groups:
            text = question_body(group["text"])
            if not text:
                continue
            key = (group["platform"], group["user_id"], group["username"], group["api_key_name"], text)
            if key in unique:
                item = unique[key]
                item["count"] += group["count"]
                item["origins"].extend(group["origins"])
                item["first"] = min(item["first"], group["first"])
                item["last"] = max(item["last"], group["last"])
            else:
                item = {k:group[k] for k in ("count","platform","event_id","username",
                        "api_key_name","user_id","first","last","digest")}
                unique[key] = dict(item, text=text, origins=list(group["origins"]))
        return ("sql_prompts",list(unique.values())) if unique else ("none",[])
    if not models:
        return "none", []
    return "usage",[dict(text=f"模型 {r['model']}，调用 {r['requests']} 次，Token {r['tokens']}，费用 {r['cost']} USD。",
                         count=1,**r) for r in models]


def fingerprint(owner,period,first,basis,items,model,skill_hash):
    return hashlib.sha256(json.dumps(["sql_projection_titles_v2",owner,period,str(first),basis,items,model,skill_hash],
        ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def report_data(c,user,owner,period,start_day=None,ready_only=False):
    from .llm_settings import runtime
    first,last,low,high=bounds(period,start_day=start_day)
    person=member(c,user,owner)
    groups=prompt_views.bodies(c,prompt_views.groups(c,user,owner,low,high,origins=True))
    models=usage_by_model(c,user,owner,low,high)
    basis,items=evidence(groups,models)
    config=runtime(c)
    model=config["model"]
    key=fingerprint(owner,period,first,basis,items,model,config["skill_hash"])
    saved=c.execute(sa.select(summaries).where(summaries.c.id==key)).mappings().first()
    return dict(person=person,first=first,last=last,groups=groups,models=models,basis=basis,items=items,
                model=model,key=key,saved=saved,config=config)


def history_query(user):
    # Backward compatibility: both summaries produced before the scheduler and newly
    # queued jobs appear in the archive. Once linked, each job has one report row.
    common = [summaries.c.id, summaries.c.owner, summaries.c.period, summaries.c.start_day,
              summaries.c.state, summaries.c.model, inputs.c.basis, summaries.c.updated]
    saved = sa.select(*common).select_from(summaries.join(inputs, inputs.c.id == summaries.c.id))
    awaiting = sa.select(jobs.c.id,jobs.c.owner,jobs.c.period,jobs.c.start_day,jobs.c.state,
        sa.literal("").label("model"),sa.literal("none").label("basis"),jobs.c.updated
    ).where(jobs.c.summary_id.is_(None))
    archive = saved.union_all(awaiting).subquery("archive")
    return ops.scope(sa.select(archive,employees.c.name,employees.c.studio).select_from(
        archive.join(employees,employees.c.emp_no==archive.c.owner)),user).subquery()


def history_format(row):
    out = dict(row)
    out["legacy"]=row["basis"] not in ("sql_prompts","usage","none")
    out["end_day"] = min(next_period(row["period"], row["start_day"])-ops.DAY,
                         (row["updated"]+8*ops.HOUR).date())
    out["updated"] = (row["updated"]+8*ops.HOUR).isoformat(timespec="seconds")+"+08:00"
    return out


@router.get("/history")
def history(period:Period|None=None, start_day:date|None=None, owner:str|None=None,
            offset:int=Query(0,ge=0), limit:int=Query(30,ge=1,le=100), user=Depends(require_menu("audit"))):
    archive=history_query(user)
    where=[]
    for key,value in (("period",period),("start_day",start_day),("owner",owner)):
        if value is not None:
            where.append(archive.c[key]==value)
    with engine.connect() as c:
        total=c.scalar(sa.select(sa.func.count()).select_from(archive).where(*where))
        query=sa.select(archive).where(*where).order_by(archive.c.start_day.desc(),archive.c.updated.desc(),
                                                       archive.c.id).offset(offset).limit(limit)
        return dict(rows=[history_format(row) for row in c.execute(query).mappings()],total=total,offset=offset,limit=limit)


@router.get("/history/{report_id}")
def archived_detail(report_id:str,refs_offset:int=Query(0,ge=0),refs_limit:int=Query(30,ge=1,le=100),user=Depends(require_menu("audit"))):
    archive=history_query(user)
    with engine.connect() as c:
        linked=c.scalar(sa.select(jobs.c.summary_id).where(jobs.c.id==report_id))
        report_id=linked or report_id
        row=c.execute(sa.select(archive).where(archive.c.id==report_id)).mappings().first()
        if not row:
            raise HTTPException(404,"该记录不存在或不在授权范围")
        result=history_format(row)
        dates=c.execute(sa.select(fragment_ranges.c.evidence_first,fragment_ranges.c.evidence_last)
                        .where(fragment_ranges.c.summary_id==report_id)).mappings().first()
        result.update(dates or dict(evidence_first=None,evidence_last=None))
        result.update(topics=[],refs=[],refs_total=0,refs_offset=refs_offset,error=None)
        stored=c.execute(sa.select(summaries.c.topics,summaries.c.error).where(summaries.c.id==report_id)).first()
        if stored:
            scoped_refs=row["basis"] in ("questions","fragments","sql_prompts") and user["role"] == "viewer"
            refs,total=input_page(c,report_id,refs_offset,refs_limit,row["owner"] if scoped_refs else None,
                                  user.get("studio"),row["basis"])
            result.update(topics=stored.topics or [],refs=refs,refs_total=total,error=stored.error)
        else:
            result["error"]=c.scalar(sa.select(jobs.c.error).where(jobs.c.id==report_id))
        return result


def drawer_data(c, user, owner, period, start_day):
    first,last,low,high=bounds(period,start_day=start_day)
    person=member(c,user,owner)
    models=usage_by_model(c,user,owner,low,high)
    joined,_,where=prompt_views.selected(user,owner,low,high)
    has_questions=c.scalar(sa.select(1).select_from(joined).where(
        *where,identity_filter(c,sql_prompts,owner)).limit(1))
    basis = "sql_prompts" if has_questions else ("usage" if models else "none")
    return dict(person=person, first=first, last=last, models=models, groups=[], items=[],
                basis=basis, saved=None)


@router.get("/{owner}")
def detail(owner:str,period:Period="week",offset:int=Query(0,ge=0),start_day:date|None=None,
           compact:bool=False,user=Depends(require_menu("audit"))):
    with engine.connect() as c:
        consistent_snapshot(c)
        data=(drawer_data if compact else report_data)(c,user,owner,period,start_day)
        from .recent import recent_summary
        window=(ops.local_day(data["first"]),ops.local_day(data["first"]+ops.DAY)) if period=="day" else None
        recent=recent_summary(c,owner,data["groups"],data["models"],confirmations,window,compact)
        saved=data["saved"]
        stale=False
        # A new call must not hide the most recently generated summary. Inputs
        # tied to questions are only returned if still owned by this employee.
        if not saved:
            prior=saved_reports(c,user,period,data["first"],owner)
            mapping=binding_fingerprint(c) if any(r["basis"]=="usage" for r in prior) else None
            for row in prior:
                if row["basis"]==data["basis"] and saved_scope(c,row,user,ops.local_day(data["first"]),
                        ops.local_day(data["last"]+ops.DAY),mapping,models=data["models"]):
                    saved=row
                    stale=None if compact else True
                    break
        dates=c.execute(sa.select(fragment_ranges.c.evidence_first,fragment_ranges.c.evidence_last)
                .where(fragment_ranges.c.summary_id==saved["id"])).mappings().first() if saved and data["basis"] in ("fragments","sql_prompts") else None
        refs,total_refs=input_page(c,saved["id"],0,30) if saved else ([],0)
    groups=data["groups"]
    extra={} if compact else dict(evidence_count=len(data["items"]),total=len(groups),offset=offset,
        logs=[{k:v for k,v in g.items() if k!="origins"} for g in groups[offset:offset+30]])
    return dict(person=data["person"],first=data["first"],last=data["last"],models=data["models"],
        basis=data["basis"],**extra,recent=recent,report=dict(model=saved["model"],state=saved["state"],topics=saved["topics"],
            error=saved["error"],updated=(saved["updated"]+8*ops.HOUR).isoformat(timespec="seconds"),stale=stale,refs=refs,refs_total=total_refs,id=saved["id"],**(dates or dict(evidence_first=None,evidence_last=None))) if saved else None)


@router.get("/{owner}/calls")
def calls(owner:str,period:Period="week",page:int=Query(0,ge=0),start_day:date|None=None,user=Depends(require_menu("audit"))):
    _,_,low,high=bounds(period,start_day=start_day)
    with engine.connect() as c:
        member(c,user,owner)
        j,_,where=scoped(usage,user,low,high,owner)
        where.append(identity_filter(c,usage,owner))
        q=sa.select(usage.c.platform_id,usage.c.source_id,usage.c.key_id,usage.c.at,
            usage.c.model,usage.c.tokens,usage.c.cost).select_from(j).where(*where).order_by(
            usage.c.at.desc(),usage.c.platform_id,usage.c.source_id.desc()).limit(31).offset(page*30)
        rows=[dict(r) for r in c.execute(q).mappings()]
        for r in rows:
            r["at"]=(r["at"]+8*ops.HOUR).isoformat()
    return dict(rows=rows[:30],more=len(rows)>30)


@router.post("/{owner}/generate")
def generate(owner:str,period:Period="week",start_day:date|None=None,questions_only:bool=False,user=Depends(require_menu("audit", legacy_readonly=True))):
    return generate_for_period(owner,period,start_day,user,questions_only=questions_only)


def generate_for_period(owner,period,start_day,user,job_claim=None,*,questions_only=False):
    with engine.begin() as c:
        data=report_data(c,user,owner,period,start_day,ready_only=True)
        if questions_only and data["basis"] != "sql_prompts":
            return dict(state="no_evidence",topics=[],basis="none")
        dates=fragment_range(data["items"]) if data["basis"] in ("fragments","sql_prompts") else dict(evidence_first=None,evidence_last=None)
        key=data["key"]
        lease=uuid4().hex
        t=ops.now_utc()
        old=c.execute(sa.select(summaries).where(summaries.c.id==key).with_for_update()).mappings().first()
        if old and old["state"] in ("generated","no_evidence"):
            return dict(id=key,state=old["state"],topics=old["topics"] or [],basis=data["basis"],model=old["model"],**dates)
        if old and old["state"]=="running" and (t-old["updated"]).total_seconds()<max(300,2*float(data["config"]["timeout"])):
            raise HTTPException(409,"该摘要正在生成，请稍后刷新")
        no_evidence=not data["items"]
        fields=dict(state="no_evidence" if no_evidence else "running",updated=t,
                    lease=None if no_evidence else lease,error=None)
        try:
            if old:
                c.execute(summaries.update().where(summaries.c.id==key).values(**fields))
            else:
                c.execute(summaries.insert().values(id=key,owner=owner,start_day=data["first"],period=period,
                    model=data["model"],**fields))
                save_input(c,key,data["items"],data["basis"])
                if data["basis"]=="usage":
                    c.execute(summary_bindings.insert().values(summary_id=key,digest=binding_fingerprint(c)))
        except IntegrityError as exc:
            raise HTTPException(409,"该摘要正在生成") from exc
        c.execute(jobs.update().where(jobs.c.owner==owner,jobs.c.period==period,
            jobs.c.start_day==data["first"]).values(summary_id=key))
    if no_evidence:
        return dict(id=key,state="no_evidence",topics=[],basis="none",model=data["model"],**dates)
    messages={
        "sql_prompts":"根据 SQL 提取的完整首段提问按主题归纳。仅陈述有证据的工作内容，不能推断完成情况或评价员工。相同正文在不同来源身份下分别计数。",
        "questions":"总结这个周期内用户主动提问所涉及的工作主题。禁止推断完成情况或绩效。",
        "fragments":("仅列出所给脱敏片段中可辨认的主题线索。角色边界未核实，相同片段不代表完整提问相同。"
                     "陈述以“片段提及”或“可见线索”为主语。禁止声称员工提出、执行或完成了工作，禁止推断绩效、"
                     "意图或周期内其他时间的活动。引用实际支持每项线索的片段编号。"),
        "usage":"只有按模型统计的用量。请简短总结调用和资源消耗，并说明缺少提问正文，无法确认具体工作主题。严禁推测工作内容。"}
    message=messages[data["basis"]]
    if period=="day":
        message+=f" 本次排查日期为北京时间 {data['first']}。仅总结当天所附证据。提问中明确出现的问题、排查动作和结果应引用对应证据，未知的原因或结果不要推断。"
    error=None
    topics=[]
    def renew():
        stamp=ops.now_utc()
        with engine.begin() as c:
            changed=c.execute(summaries.update().where(summaries.c.id==key,summaries.c.lease==lease)
                              .values(updated=stamp))
            if not changed.rowcount:
                raise HTTPException(409,"该版本已有其他生成任务")
            if job_claim:
                job_id, job_lease=job_claim
                lifetime=timedelta(seconds=max(300,2*data["config"]["timeout"]+60))
                alive=c.execute(jobs.update().where(jobs.c.id==job_id,jobs.c.lease==job_lease)
                                .values(updated=stamp,available=stamp+lifetime))
                if not alive.rowcount:
                    raise HTTPException(409,"定时任务已由其他进程接管")
    try:
        topics=ops.ask_model(data["items"],data["model"],instruction=message,config=data["config"],heartbeat=renew)
        for topic in topics:
            cited=[data["items"][int(ref[1:])-1] for ref in topic["evidence"]]
            topic.update(fragment_range(cited))
        if data["basis"]=="fragments":
            topics=[dict(topic,theme="片段主题线索："+topic["theme"]) for topic in topics]
    except httpx.TimeoutException:
        error=f"模型服务请求超时（单次等待 {data['config']['timeout']} 秒）"
    except httpx.HTTPStatusError as exc:
        error=f"模型服务返回 HTTP {exc.response.status_code}"
    except httpx.RequestError as exc:
        error=f"无法完成模型请求（{type(exc).__name__}）"
    except ValueError as exc:
        error=str(exc)[:150]
    with engine.begin() as c:
        final=c.execute(summaries.update().where(summaries.c.id==key,summaries.c.lease==lease).values(
            state="failed" if error else "generated",updated=ops.now_utc(),lease=None,error=error,topics=topics))
        if not final.rowcount:
            raise HTTPException(409,"任务已被其他进程接管，请刷新状态")
    if error:
        raise HTTPException(502,error)
    return dict(id=key,state="generated",topics=topics,basis=data["basis"],model=data["model"],**dates)

def schedule_jobs(c, today):
    """Enqueue the last completed period at activation, then catch up missed boundaries."""
    from .llm_settings import runtime
    from .source import upsert
    config=runtime(c)
    queued=0
    for period,prefix in (("week","weekly"),("month","monthly")):
        if not config[prefix+"_enabled"]:
            continue
        since=date.fromisoformat(str(config[prefix+"_since"] or today))
        since=min(today,since)
        saved=c.execute(sa.select(schedule_cursor).where(schedule_cursor.c.period==period).with_for_update()).mappings().first()
        first=(saved["next_start"] if saved and saved["enabled_since"]==since else
               period_start(period,period_start(period,since)-ops.DAY))
        current=period_start(period,today)
        if first>=current:
            continue
        owners=c.scalars(sa.select(employees.c.emp_no).order_by(employees.c.emp_no)).all()
        timestamp=ops.now_utc()
        # Commit the enqueue and cursor together. Cap per-tick catch-up so a
        # prolonged outage does not require a single large transaction.
        for _ in range(12):
            if first>=current:
                break
            rows=[dict(id=hashlib.sha256(json.dumps([owner,period,str(first)],
                       ensure_ascii=False).encode()).hexdigest(),owner=owner,period=period,
                       start_day=first,state="queued",attempts=0,available=timestamp,updated=timestamp)
                  for owner in owners]
            upsert(c,jobs,rows,updates=[])
            queued+=len(rows)
            first=next_period(period,first)
        upsert(c,schedule_cursor,[dict(period=period,enabled_since=since,next_start=first)])
    return queued


def claim_job(c):
    from .llm_settings import runtime
    config=runtime(c)
    active=[p for p,k in (("week","weekly_enabled"),("month","monthly_enabled")) if config[k]]
    if not active:
        return None
    now=ops.now_utc()
    ready=sa.and_(jobs.c.period.in_(active), jobs.c.state.in_(("queued","running","failed")),
                  jobs.c.available<=now,sa.or_(jobs.c.attempts<3,jobs.c.state=="running"))
    row=c.execute(sa.select(jobs).where(ready).order_by(jobs.c.available,jobs.c.start_day,
        jobs.c.owner,jobs.c.period).limit(1).with_for_update()).mappings().first()
    if not row:
        return None
    lease=uuid4().hex
    update=c.execute(jobs.update().where(jobs.c.id==row["id"],ready).values(state="running",
        attempts=row["attempts"]+1,lease=lease,updated=now,
        available=now+timedelta(seconds=max(300,2*config["timeout"]+60))))
    return (dict(row),lease) if update.rowcount==1 else None


def run_scheduled(today=None, limit=4):
    today=today or datetime.now(ops.LOCAL).date()
    with engine.begin() as c:
        schedule_jobs(c,today)
    count=0
    for _ in range(limit):
        with engine.begin() as c:
            claim=claim_job(c)
        if not claim:
            break
        job,lease=claim
        try:
            result=generate_for_period(job["owner"],job["period"],job["start_day"],{"role":"admin"},
                                       job_claim=(job["id"],lease))
            fields=dict(state=result["state"],summary_id=result["id"],error=None)
        except HTTPException as exc:
            fields=dict(state="failed",error=str(exc.detail)[:150])
        with engine.begin() as c:
            c.execute(jobs.update().where(jobs.c.id==job["id"],jobs.c.lease==lease).values(
                **fields,lease=None,updated=ops.now_utc(),
                available=ops.now_utc()+timedelta(minutes=5*(job["attempts"]+1))))
        count+=1
    return count
