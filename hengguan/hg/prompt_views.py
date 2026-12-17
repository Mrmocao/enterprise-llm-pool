"""Exact identity buckets over the source SQL projection. Body strings stay unnormalised."""
import hashlib
import json
from datetime import timezone,timedelta
import sqlalchemy as sa

from .identity import employees, ownership, identity_filter
from .prompt_extract import sql_prompts as p
from .prompt_results import results, hashed

LOCAL=timezone(timedelta(hours=8))


def iso(at):
    return at.replace(tzinfo=timezone.utc).astimezone(LOCAL).isoformat(timespec="microseconds")


def selected(user,owner=None,low=None,high=None):
    joined,emp,_=ownership(p)
    where=[emp.is_not(None)]
    if user["role"] == "viewer":
        where.append(employees.c.studio==user["studio"])
    if owner is not None:
        where.append(emp==owner)
    if low is not None:
        where.extend((p.c.at>=low,p.c.at<high))
    return joined,emp,where


def groups(c,user,owner=None,low=None,high=None,origins=False,owners=None):
    """Compare Python strings exactly (incl. padding and case), avoiding MySQL PAD SPACE.
    digest is SHA-256 of the exact projected UTF-8. Fetch bodies only for chosen records.
    """
    joined,emp,where=selected(user,owner,low,high)
    if owner is not None:
        where.append(identity_filter(c,p,owner))
    if owners is not None:
        where.append(emp.in_(owners))
    cols=(emp.label("owner"),p.c.platform_id,p.c.source_id,p.c.user_id,p.c.key_id,p.c.username,
          p.c.api_key_name,p.c.model,p.c.digest,p.c.at)
    rows=c.execute(sa.select(*cols).select_from(joined).where(*where))
    unique={}
    for r in rows:
        key=(r.owner,r.platform_id,r.user_id,r.username,r.api_key_name,r.digest)
        g=unique.get(key)
        if g is None:
            g=unique[key]=dict(owner=r.owner,platform=r.platform_id,user_id=r.user_id,username=r.username,
                api_key_name=r.api_key_name,digest=r.digest,event_id=r.source_id,count=0,first=r.at,last=r.at)
            g["models"] = set()
            if origins:
                g["origins"]=[]
        if r.model:
            g["models"].add(r.model)
        g["count"]+=1
        if origins:
            g["origins"].append([r.platform_id,r.source_id])
        g["first"]=min(g["first"],r.at)
        if (r.at,r.source_id)>=(g["last"],g["event_id"]):
            g.update(last=r.at,event_id=r.source_id,key_id=r.key_id)
    result=sorted(unique.values(),key=lambda r:(r["last"],r["platform"],r["event_id"]),reverse=True)
    for r in result:
        r["first"],r["last"]=iso(r["first"]),iso(r["last"])
        r["models"] = sorted(r["models"], key=lambda value: value.casefold())
        if origins:
            r["origins"].sort()
    return result


def bodies(c,rows,preview=False):
    if not rows:
        return rows
    for offset in range(0,len(rows),200):
        part=rows[offset:offset+200]
        ids=[hashed([identity(g),g["key_id"]]) for g in part]
        found=dict(c.execute(sa.select(results.c.id,results.c.text).where(results.c.id.in_(ids))).tuples().all())
        for g, result_id in zip(part,ids):
            text=found[result_id]
            g.update(text=text[:160] if preview else text,has_more_text=preview and len(text)>160,state="ready")
    return rows


def identity(g):
    fields=[g[k] for k in ("platform","user_id","username","api_key_name","digest")]
    return hashlib.sha256(json.dumps(fields,ensure_ascii=False).encode()).hexdigest()


def public(g):
    return dict(platform_id=g["platform"],user_id=g["user_id"],username=g["username"],api_key_name=g["api_key_name"],
        user_prompt=g["text"],first_used=g["first"],last_used=g["last"],used_times=g["count"],
        source_id=g["event_id"],models=g.get("models",[]),has_more_text=g.get("has_more_text",False))


def single(c,user,owner,platform_id,event_id):
    joined,_,where=selected(user,owner)
    return c.execute(sa.select(p.c.text.label("user_prompt"),p.c.username,p.c.api_key_name,p.c.user_id,p.c.model,
        p.c.source_id,p.c.platform_id).select_from(joined).where(*where,p.c.platform_id==platform_id,
        p.c.source_id==event_id)).mappings().first()
