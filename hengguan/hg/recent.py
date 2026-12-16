"""Recent employee activity from collected application facts."""
import sqlalchemy as sa
from . import ops,prompt_views
from .identity import bindings, ownership
from .source import usage, audit_events as events


def latest_for_bindings(c, table, identities, window=None):
    """Each leaf uses an index backwards and stops after its first owned fact."""
    leaves=[]
    for p,kind,identity in identities:
        field=table.c.key_id if kind=="key" else table.c.user_id
        query=sa.select(table.c.at,table.c.platform_id,table.c.source_id).where(
            table.c.platform_id==p,field==identity)
        if window:
            query=query.where(table.c.at>=window[0],table.c.at<window[1])
        if kind=="account":
            key_overrides=sa.select(1).select_from(bindings).where(bindings.c.platform_id==p,
                bindings.c.kind=="key",bindings.c.source_id==table.c.key_id)
            query=query.where(~sa.exists(key_overrides))
        head=query.order_by(table.c.at.desc(),table.c.source_id.desc()).limit(1).subquery()
        leaves.append(sa.select(head))
    latest=None
    for i in range(0,len(leaves),80):
        candidates=sa.union_all(*leaves[i:i+80]).subquery()
        row=c.execute(sa.select(candidates).order_by(candidates.c.at.desc(),
            candidates.c.source_id.desc(),candidates.c.platform_id).limit(1)).mappings().first()
        if row and (not latest or row["at"]>latest["at"]):
            latest=row
    return latest


def iso(at):
    return (at+8*ops.HOUR).isoformat(timespec="microseconds")+"+08:00"


def recent_summary(c,owner,groups,models,confirmations,window=None,compact=False):
    # The caller has authorized the employee using member() in this transaction.
    identities=c.execute(sa.select(bindings.c.platform_id,bindings.c.kind,bindings.c.source_id)
                         .where(bindings.c.emp_no==owner)).all()
    latest_usage=latest_for_bindings(c,usage,identities,window)
    latest_event=latest_for_bindings(c,events,identities,window)
    stamp,source=(latest_event,"audit") if latest_event and (
        not latest_usage or latest_event["at"]>latest_usage["at"]) else (latest_usage,"usage")
    last_used=(dict(at=iso(stamp["at"]),source=source,platform_id=stamp["platform_id"],
                    source_id=stamp["source_id"]) if stamp else None)
    if compact:
        return dict(last_used=last_used,requests=sum(m["requests"] for m in models))
    def question(g,scope):
        return dict(text=g["text"],last=g["last"],count=g["count"],count_scope=scope,
            platform_id=g["platform"],source_id=g["event_id"],username=g["username"],api_key_name=g["api_key_name"])
    latest=groups[:1] if window else prompt_views.bodies(c,prompt_views.groups(c,{"role":"admin"},owner)[:1])
    return dict(last_used=last_used,requests=sum(m["requests"] for m in models),
        period_questions=[question(g,"period") for g in groups[:3]],
        latest_question=question(latest[0],"period" if window else "history") if latest else None,latest_snapshot=None)
