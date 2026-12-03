"""Read-only upstream account inventory. Only report fields leave PostgreSQL."""
import json
from datetime import timezone
import math
import re

import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from fastapi import APIRouter, Depends

from .auth import require_menu
from .db import engine, metadata
from . import source

router = APIRouter()
snapshots = sa.Table("hg_account_pool_snapshots", metadata,
    sa.Column("platform_id", sa.String(64), primary_key=True),
    sa.Column("attempt_at", source.stamp, nullable=False),
    sa.Column("updated_at", source.stamp),
    sa.Column("error", sa.String(300)),
    sa.Column("payload", sa.Text().with_variant(mysql.LONGTEXT(), "mysql")))

# Project individual JSON keys in PostgreSQL: credentials also contains sign-in secrets.
QUERY = """
SELECT a.id::text AS id, a.name, a.platform, a.type, a.status, a.schedulable,
       a.concurrency, a.expires_at,
       coalesce(nullif(a.credentials->>'plan_type',''), parent.credentials->>'plan_type') AS plan,
       coalesce(nullif(a.credentials->>'subscription_expires_at',''),parent.credentials->>'subscription_expires_at') AS subscription_end,
       coalesce(nullif(a.credentials->>'subscription_tier',''),a.extra#>>'{grok_billing_snapshot,plan}',
                a.extra#>>'{grok_usage_snapshot,subscription_tier}',a.extra->>'subscription_tier') AS tier,
       a.extra->>'codex_5h_used_percent' AS codex_short, a.extra->>'codex_7d_used_percent' AS codex_week,
       a.extra->>'codex_5h_reset_at' AS short_reset, a.extra->>'codex_7d_reset_at' AS week_reset,
       a.extra->>'codex_usage_updated_at' AS codex_sample,
       a.extra->>'session_window_utilization' AS claude_short, a.extra->>'passive_usage_7d_utilization' AS claude_week,
       a.extra->>'passive_usage_sampled_at' AS claude_sample,
       a.extra->>'grok_sched_utilization' AS grok_used, a.extra->>'grok_sched_usage_updated_at' AS grok_sample,
       a.extra->>'quota_limit' AS total_limit, a.extra->>'quota_used' AS total_used,
       a.extra->>'quota_daily_limit' AS daily_limit, a.extra->>'quota_weekly_limit' AS weekly_limit,
       ARRAY(SELECT g.name FROM public.account_groups ag JOIN public.groups g ON g.id=ag.group_id
             WHERE ag.account_id=a.id AND g.deleted_at IS NULL ORDER BY g.name,g.id) AS groups
FROM public.accounts a LEFT JOIN public.accounts parent ON parent.id=a.parent_account_id AND parent.deleted_at IS NULL
WHERE a.deleted_at IS NULL ORDER BY a.id
"""
OPENAI_PLANS = {
    "free":"Free","go":"Go","plus":"Plus","prolite":"Pro 100","pro":"Pro 200","chatgptpro":"Pro 200",
    "promax":"Pro 500","team":"Business","selfservebusinessusagebased":"Business",
    "selfservebusinessprolite":"Business Premium","business":"Enterprise","enterprise":"Enterprise",
    "ent26":"Enterprise","enterprisecbpusagebased":"Enterprise","enterprisecbpautomation":"Enterprise (Automation)",
    "edu":"Edu","eduplus":"Edu Plus","edupro":"Edu Pro","unknown":"Unknown",
}
GROK_PLANS = {"supergrokheavy":"SuperGrok Heavy","supergrokplus":"SuperGrok Plus","supergroklite":"SuperGrok Lite",
              "supergrok":"SuperGrok","free":"Grok Free","basic":"Grok Free","xbasic":"X Basic"}


def number(value):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) and n >= 0 else None


def project(row):
    data = {k:row[k] for k in ("id","name","platform","type","status","schedulable","concurrency",
                                  "groups","subscription_end")}
    data["expires_at"] = row["expires_at"].isoformat() if row["expires_at"] else None
    provider = row["platform"]
    plan = (row["tier"] or row["plan"]) if provider=="grok" else row["plan"]
    key = re.sub(r"[\s_-]+", "", (plan or "").lower())
    labels = OPENAI_PLANS if provider=="openai" else GROK_PLANS if provider=="grok" else {}
    data["plan"] = labels.get(key,plan)
    windows = []
    def window(label, value, sample, reset=None, scale=1):
        used = number(value)
        if used is not None:
            windows.append(dict(label=label, used=used*scale, sampled_at=sample, resets_at=reset))
    if provider=="openai":
        window("5 小时",row["codex_short"],row["codex_sample"],row["short_reset"])
        window("7 天",row["codex_week"],row["codex_sample"],row["week_reset"])
    elif provider=="anthropic":
        window("5 小时",row["claude_short"],row["claude_sample"],scale=100)
        window("7 天",row["claude_week"],row["claude_sample"],scale=100)
    elif provider=="grok":
        window("滚动窗口",row["grok_used"],row["grok_sample"])
    data["windows"] = windows
    data["limits"] = {}
    if row["type"] in ("apikey","bedrock","service_account"):
        for period in ("total","daily","weekly"):
            limit = number(row[period+"_limit"])
            if limit:
                data["limits"][period] = limit
        if "total" in data["limits"]:
            data["limits"]["used"] = number(row["total_used"]) or 0
    return data


def dedupe_accounts(sources):
    """Collapse the same named upstream account across source snapshots.

    Account IDs are local to each source database, so a cross-source account
    cannot be identified by its numeric ID alone. Provider, account type and a
    normalized account name form the stable report key. Every source instance
    remains attached to the merged row for traceability.
    """
    merged = {}
    for source_row in sources:
        source_name = source_row["name"]
        source_id = source_row["id"]
        for account in source_row.get("accounts") or []:
            name = " ".join(str(account.get("name") or "").split())
            if name:
                key = (str(account.get("platform") or "").casefold(),
                       str(account.get("type") or "").casefold(), name.casefold())
            else:
                key = ("anonymous", source_id, str(account.get("id")))
            item = merged.get(key)
            instance = dict(source=source_name, source_id=source_id,
                            account_id=str(account.get("id")),
                            status=account.get("status"),
                            schedulable=bool(account.get("schedulable")))
            if item is None:
                item = dict(account, source=source_name, sourceId=source_id,
                            sourceNames=[source_name], sourceIds=[source_id],
                            accountIds=[str(account.get("id"))],
                            instances=[instance], duplicateCount=1)
                merged[key] = item
                continue
            item["duplicateCount"] += 1
            if source_name not in item["sourceNames"]:
                item["sourceNames"].append(source_name)
            if source_id not in item["sourceIds"]:
                item["sourceIds"].append(source_id)
            if str(account.get("id")) not in item["accountIds"]:
                item["accountIds"].append(str(account.get("id")))
            item["instances"].append(instance)
            item["schedulable"] = bool(item.get("schedulable") or account.get("schedulable"))
            if item.get("status") != "active" and account.get("status") == "active":
                item["status"] = "active"
            if not item.get("plan") and account.get("plan"):
                item["plan"] = account["plan"]
            if not item.get("windows") and account.get("windows"):
                item["windows"] = account["windows"]
            if not item.get("limits") and account.get("limits"):
                item["limits"] = account["limits"]
            for group in account.get("groups") or []:
                if group not in item["groups"]:
                    item["groups"].append(group)
    return list(merged.values())


def refresh(pid):
    attempt = source.now()
    try:
        with source.open_source(source.get_platform(pid)) as pg:
            rows = [project(r) for r in pg.execute(QUERY)]
        update = dict(payload=json.dumps(rows, ensure_ascii=False), updated_at=attempt, error=None)
    except source.SourceError as exc:
        update = dict(error=str(exc))
    with engine.begin() as c:
        # Serialize competing worker updates and retain the last successful snapshot on error.
        c.execute(sa.select(source.platforms.c.id).where(source.platforms.c.id==pid).with_for_update()).one()
        latest = c.scalar(sa.select(snapshots.c.attempt_at).where(snapshots.c.platform_id==pid))
        if latest is None or latest<=attempt:
            source.upsert(c,snapshots,[dict(platform_id=pid,attempt_at=attempt,**update)])


@router.get("/api/accountPool")
def report(user=Depends(require_menu("accountPool"))):
    p, s = source.platforms, snapshots
    stmt = sa.select(p.c.id,p.c.name,p.c.enabled,s.c.updated_at,s.c.error,s.c.payload).select_from(
        p.outerjoin(s,p.c.id==s.c.platform_id)).order_by(p.c.id)
    with engine.connect() as c:
        sources = [dict(id=r.id,name=r.name,enabled=r.enabled,error=r.error,
            updated_at=r.updated_at.replace(tzinfo=timezone.utc).isoformat() if r.updated_at else None,
            accounts=json.loads(r.payload) if r.payload else []) for r in c.execute(stmt)]
        return {"sources":sources,"unique_accounts":dedupe_accounts(sources)}
