"""Import the September workbook's unambiguous Key ownership and compare its snapshot."""
import argparse
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
import hashlib
import json
import re
from pathlib import Path
from openpyxl import load_workbook
from sqlalchemy import select

from .db import engine
from .identity import bindings, employees
from .source import open_source, get_platform, upsert, bounds, TOKEN_SQL

def related_keys(keys, staff, confirmed):
    """Recognize another personal provider key on the same confirmed account."""
    by_id = {key["id"]: key for key in keys}
    accounts = {(emp, by_id[k]["user_id"]) for k,emp in confirmed.items()}
    # Match the full personal-key convention; shared/bot suffixes need review.
    providers = {"chatgpt", "claude", "deepseek", "grok", "火山引擎"}
    additions = {}
    for key in keys:
        parts = (key["name"] or "").rsplit("-", 2)
        if len(parts) != 3:
            continue
        name, emp, provider = parts
        if (emp in staff and staff[emp][0] == name and provider.casefold() in providers
                and (emp, key["user_id"]) in accounts and key["id"] not in confirmed):
            additions[key["id"]] = emp
    return additions

def analyze(pid, workbook, apply=False, include_related=False):
    wb=load_workbook(workbook,read_only=True,data_only=True)
    rows=wb.active.values
    heads=next(rows)
    needed={"APIKey名称","工号","工作室","用户Email","请求次数","Token使用量","使用金额USD","统计开始时间","统计结束时间"}
    if not needed.issubset(heads):
        raise ValueError("表头不匹配")
    rows=[dict(zip(heads,r)) for r in rows if any(v is not None for v in r)]
    if any(str(row["统计开始时间"])[:10]!="2026-09-01" or str(row["统计结束时间"])[:10]!="2026-10-01" for row in rows):
        raise ValueError("统计周期与 2026 年 9 月自然月不匹配")
    metrics=("请求次数","Token使用量","使用金额USD")
    old_totals=[sum(Decimal(str(r[k] or 0)) for r in rows) for k in metrics]
    with open_source(get_platform(pid)) as pg:
        keys=pg.execute("SELECT k.id,k.user_id,k.name,u.email FROM public.api_keys k JOIN public.users u ON u.id=k.user_id").fetchall()
        low=bounds(date(2026,9,1))[0]
        high=bounds(date(2026,10,1))[0]
        facts=pg.execute(f"SELECT u.api_key_id AS id,count(*) AS n,sum({TOKEN_SQL}) AS tokens,sum(u.actual_cost) AS usd FROM public.usage_logs u WHERE u.created_at>=%s AND u.created_at<%s GROUP BY u.api_key_id",(low,high)).fetchall()
    by_label=defaultdict(list)
    for k in keys:
        by_label[(k["name"],k["email"])].append(k["id"])
    ids=Counter((r["APIKey名称"],r["用户Email"]) for r in rows)
    staff=defaultdict(set)
    assignments={}
    matched_keys=set()
    for row in rows:
        label,email=row["APIKey名称"],row["用户Email"]
        matches=by_label[(label,email)]
        if len(matches)==1 and ids[(label,email)]==1:
            matched_keys.add(matches[0])
        emp=str(row["工号"]).strip()
        if not re.fullmatch(r"[A-Za-z]{1,4}\d+",emp):
            continue
        prefix,sep,_=label.partition(emp)
        if not sep:
            continue
        name=prefix.rstrip("- _")
        if not name:
            continue
        staff[emp].add((name,(row["工作室"] or "").strip()))
        if len(matches)==1 and ids[(label,email)]==1:
            assignments[matches[0]]=emp
    # Conflicting employee names/studios remain untouched for manual review.
    approved={emp:next(iter(v)) for emp,v in staff.items() if len(v)==1}
    safe={key:emp for key,emp in assignments.items() if emp in approved}
    related = {}
    if include_related:
        with engine.connect() as c:
            existing = {(r.kind,r.source_id):r.emp_no for r in c.execute(
                select(bindings).where(bindings.c.platform_id==pid))}
        anchors = {k:e for k,e in safe.items() if existing.get(("key",k),e)==e}
        related = related_keys(keys,approved,anchors)
        users = {k["id"]:k["user_id"] for k in keys}
        related = {k:e for k,e in related.items() if ("key",k) not in existing
                   and existing.get(("account",users[k]), e)==e}
    if apply:
        with engine.begin() as c:
            for emp,(name,studio) in approved.items():
                # Preserve any subsequent manual roster changes.
                upsert(c,employees,[dict(emp_no=emp,name=name,studio=studio)],updates=[])
            for key,emp in (safe | related).items():
                upsert(c,bindings,[dict(platform_id=pid,kind="key",source_id=key,emp_no=emp)],updates=[])
    live=[sum(r[k] for r in facts) for k in ("n","tokens","usd")]
    unmapped=[r for r in facts if r["id"] not in matched_keys]
    delta=[Decimal(x)-y for x,y in zip(live,old_totals)]
    return dict(workbook_sha256=hashlib.sha256(Path(workbook).read_bytes()).hexdigest(),
        period="2026-09",workbook_rows=len(rows),staff=len(approved),conflicted_staff=len(staff)-len(approved),
        uniquely_matched_keys=len(matched_keys),applied=apply,eligible_key_bindings=len(safe),
        additional_personal_keys=len(related),
        metrics=["requests","tokens","usd"],workbook_totals=list(map(str,old_totals)),
        live_totals=list(map(str,live)),live_minus_workbook=list(map(str,delta)),
        live_outside_unique_matches=[str(sum(r[k] for r in unmapped)) for k in ("n","tokens","usd")])

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("platform");p.add_argument("workbook");p.add_argument("--apply",action="store_true")
    p.add_argument("--output")
    p.add_argument("--include-related",action="store_true",help="匹配同一已确认平台账号下、姓名和工号均吻合的其他个人模型 Key")
    args=p.parse_args()
    report=json.dumps(analyze(args.platform,args.workbook,args.apply,args.include_related),ensure_ascii=False,indent=2)
    if args.output:
        Path(args.output).write_text(report+"\n",encoding="utf8")
    print(report)

