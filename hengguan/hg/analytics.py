import csv
import io
import heapq
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from .auth import current_user, require_menu, check_menus
from .db import engine
from .identity import employees, ownership
from . import daily as daily_rollup
from . import ops
from .rollup import hour, hourly, read_facts, source_slices, time_range
from .source import platforms, source_keys, source_days, usage

router=APIRouter(prefix="/api")
CST=timezone(timedelta(hours=8))
DAY=timedelta(days=1)
OFFSET=timedelta(hours=8)
ZERO=Decimal(0)
SHORT_WINDOW=timedelta(minutes=5)

def midnight(day):
    return datetime.combine(day, datetime.min.time())-OFFSET


def period_range(days, today, start_day=None, end_day=None):
    """Resolve a quick period or an inclusive Beijing calendar-date range."""
    if (start_day is None) != (end_day is None):
        raise HTTPException(422, "开始日期和结束日期需要同时填写")
    if start_day is None:
        if days not in (7, 14, 30):
            raise HTTPException(422, "周期无效")
        start_day, end_day = today-(days-1)*DAY, today
    elif start_day > end_day:
        raise HTTPException(422, "开始日期不能晚于结束日期")
    elif end_day > today:
        raise HTTPException(422, "结束日期不能晚于今天")
    span = (end_day-start_day).days+1
    if span > 366:
        raise HTTPException(422, "自定义范围不能超过 366 天")
    return start_day, end_day, span

def tally():
    return {"cost":ZERO,"tokens":0,"requests":0}

def add(total,row):
    total["cost"]+=row.cost
    total["tokens"]+=int(row.tokens)
    total["requests"]+=int(row.requests)

def short_level(metric, config):
    requests = metric["requests"]
    concurrent = metric["estimated"]
    p95 = metric["p95_ms"]
    danger = concurrent >= config["short_danger_concurrency"] or p95 >= config["short_danger_p95_ms"]
    warn = danger or requests >= config["short_warn_requests"] or concurrent >= config["short_warn_concurrency"] or p95 >= config["short_warn_p95_ms"]
    return "danger" if danger else "warn" if warn else ""

def percentile(values, fraction):
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[min(len(ordered)-1, max(0, int((len(ordered)-1) * fraction + 0.999999)))]

class _Concurrency:
    """Scan completions newest first. The heap holds overlapping start times."""
    def __init__(self):
        self.starts = []
        self.peak = self.daily_peak = self.requests = self.overlap_ms = 0
        self.peak_at = self.daily_at = None
        self.durations = []

    def feed(self, end, duration, low, midnight_at):
        if end >= low:
            self.requests += 1
            if duration is not None and duration >= 0:
                self.durations.append(duration)
        if not duration or duration < 0:
            return

        # Use integer microseconds relative to midnight. Negating makes the
        # latest start the heap root. Touching [start, end) intervals never overlap.
        elapsed = end - midnight_at
        finish = (elapsed.days * 86400 + elapsed.seconds) * 1000000 + elapsed.microseconds
        # An invalidly large duration must not create an unbounded datetime.
        # Clipping at the earliest requested boundary preserves overlap counts
        # while keeping the heap values within the scanned time range.
        boundary = low if low < midnight_at else midnight_at
        boundary_elapsed = boundary - midnight_at
        boundary_us = (boundary_elapsed.days * 86400 + boundary_elapsed.seconds) * 1000000 + boundary_elapsed.microseconds
        start = max(boundary_us, finish - duration * 1000)
        while self.starts and -self.starts[0] >= finish:
            heapq.heappop(self.starts)
        heapq.heappush(self.starts, -start)
        count = len(self.starts)
        # All active intervals overlap from their latest start up to this end.
        # Equal peaks encountered later in the scan occurred earlier in time.
        if end > midnight_at and count >= self.daily_peak:
            self.daily_peak = count
            self.daily_at = midnight_at + timedelta(microseconds=max(0, -self.starts[0]))
        if end > low:
            self.overlap_ms += min(duration, (end - low).total_seconds() * 1000)
            if count >= self.peak:
                self.peak = count
                self.peak_at = max(low, midnight_at + timedelta(microseconds=-self.starts[0]))

    def summary(self, config):
        def local(t):
            return (t + OFFSET).isoformat(timespec="seconds") if t else None

        metric = dict(requests=self.requests, rpm=self.requests / 5,
                      avg_ms=round(sum(self.durations) / len(self.durations), 1) if self.durations else 0,
                      p95_ms=percentile(self.durations, .95), duration_count=len(self.durations),
                      estimated=round(self.overlap_ms / 300000, 3),
                      peak_concurrency=self.peak, peak_at=local(self.peak_at),
                      daily_peak_concurrency=self.daily_peak, daily_peak_at=local(self.daily_at))
        metric["level"] = short_level(metric, config)
        return metric


def short_window(c, user, platform_id="", studio="", now=None, include_groups=False):
    """Five-minute statistics and today's peaks from completed usage logs (UTC)."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    low = now - SHORT_WINDOW
    daily_low = midnight((now + OFFSET).date())
    joined, owner, _ = ownership(usage)
    query = sa.select(usage.c.platform_id, usage.c.user_id, usage.c.key_id, usage.c.at,
                      usage.c.duration_ms, owner).select_from(joined).where(
                          usage.c.at >= min(low, daily_low), usage.c.at <= now)
    if platform_id:
        query = query.where(usage.c.platform_id == platform_id)
    query = studio_scope(query, user, studio).order_by(usage.c.at.desc())
    config = ops.config(c)
    groups = defaultdict(_Concurrency)
    with c.execute(query.execution_options(yield_per=2000)) as rows:
        for pid, uid, kid, end, duration, emp in rows:
            account = (emp or "", pid, uid)
            groups[account + (kid,)].feed(end, duration, low, daily_low)
            if include_groups:
                groups[account].feed(end, duration, low, daily_low)
                if emp:
                    groups[(emp,)].feed(end, duration, low, daily_low)
    return {key: metric.summary(config) for key, metric in groups.items()}

def model_list(collection):
    return [dict(model=k,**v) for k,v in sorted(collection.items(),key=lambda x:(-x[1]["tokens"],x[0]))]

def query_rows(c,low,high,user,platform_id="",studio="",period=True):
    f=read_facts(c,low,high)
    joined,emp,_=ownership(f)
    dims=[emp.label("emp_no"),employees.c.studio,employees.c.name,f.c.model]
    if period:
        joined=joined.outerjoin(source_keys,(source_keys.c.platform_id==f.c.platform_id)&(source_keys.c.source_id==f.c.key_id))
        dims.extend([hour(c,f.c.at).label("stamp"), f.c.platform_id,f.c.user_id,f.c.key_id,source_keys.c.name.label("key_name"),f.c.group_name])
    else:
        dims.extend([f.c.platform_id,f.c.user_id,f.c.key_id])
    query=sa.select(*dims,sa.func.sum(f.c.requests).label("requests"),sa.func.sum(f.c.tokens).label("tokens"),sa.func.sum(f.c.cost).label("cost")).select_from(joined)
    if user["role"] == "viewer":
        query=query.where(employees.c.studio==user["studio"])
    if platform_id:
        query=query.where(f.c.platform_id==platform_id)
    if studio:
        query=query.where(employees.c.studio==("" if studio=="__none__" else studio))
    return c.execute(query.group_by(*dims))

def window(c,days,user,platform_id,studio,platform_names,today):
    start=today-(days-1)*DAY
    prior=start-days*DAY
    totals=[tally(),tally()]
    active=[set(),set()]
    by_day={prior+i*DAY:tally() for i in range(2*days)}
    day_members=defaultdict(set)
    day_models=defaultdict(lambda:defaultdict(tally))
    models=defaultdict(tally)
    heat=defaultdict(lambda:defaultdict(tally))
    studios,groups=defaultdict(Decimal),defaultdict(Decimal)
    leaves, hours={},defaultdict(lambda:defaultdict(tally))
    for r in query_rows(c,midnight(prior),midnight(today+DAY),user,platform_id,studio):
        local=datetime.fromisoformat(r.stamp)+OFFSET
        d=local.date()
        index=int(d>=start)
        add(totals[index],r)
        add(by_day[d],r)
        add(day_models[d][r.model],r)
        if r.emp_no:
            active[index].add(r.emp_no)
            day_members[d].add(r.emp_no)
        if not index:
            continue
        add(models[r.model],r)
        add(heat[(d.weekday(),local.hour)][r.model],r)
        studios[(r.studio or "待分配") if r.emp_no else "未识别账号"]+=r.cost
        groups[r.group_name or "未分组"]+=r.cost
        key=(r.emp_no,r.platform_id,r.user_id,r.key_id,r.group_name)
        if key not in leaves:
            leaves[key]=dict(emp_no=r.emp_no or "",name=r.name or "未识别账号",studio=r.studio or "",
                platform_id=r.platform_id,platform_name=platform_names.get(r.platform_id,r.platform_id),
                user_id=r.user_id,key_id=r.key_id,key_name=r.key_name or f"Key #{r.key_id}",group_name=r.group_name or "",**tally())
        add(leaves[key],r)
        add(hours[key][local],r)
    for key,leaf in leaves.items():
        leaf["recent_hours"]=[dict(hour=h.strftime("%Y-%m-%d %H:00"),**hours[key][h]) for h in sorted(hours[key],reverse=True)[:5]]
    def trend(first):
        return [dict(day=d.isoformat(),active=len(day_members[d]),models=model_list(day_models[d]),**by_day[d])
                for d in (first+i*DAY for i in range(days))]
    def rank(values):
        return [dict(name=k,cost=v) for k,v in sorted(values.items(),key=lambda x:(-x[1],x[0]))]
    return dict(current=dict(active=len(active[1]),**totals[1]),previous=dict(active=len(active[0]),**totals[0]),
        trend=trend(start),prior_trend=trend(prior),studio_rank=rank(studios),group_rank=rank(groups), models=model_list(models),
        heat=[dict(weekday=w,hour=h,requests=sum(x["requests"] for x in values.values()),models=model_list(values))
              for (w,h),values in heat.items()],keys=list(leaves.values()))

def month_window(month):
    try:
        first=date.fromisoformat(month+"-01")
        end=(first.replace(day=28)+4*DAY).replace(day=1)
    except (ValueError,OverflowError):
        raise HTTPException(422,"月份格式应为 YYYY-MM")
    return first,end

def monthly(c,month,user,today,platform_ids):
    first,end=month_window(month)
    member_query=sa.select(employees)
    if user["role"] == "viewer":
        member_query=member_query.where(employees.c.studio==user["studio"])
    people={r.emp_no:dict(emp_no=r.emp_no,name=r.name,studio=r.studio,keys=[],**tally()) for r in c.execute(member_query)}
    total=unknown=0
    key_totals={}
    models=defaultdict(int)
    for r in query_rows(c,midnight(first),midnight(end),user,period=False):
        tokens=int(r.tokens)
        total+=tokens
        models[r.model]+=tokens
        key=(r.emp_no,r.platform_id,r.user_id,r.key_id)
        if key not in key_totals:
            key_totals[key]=dict(platform_id=r.platform_id,user_id=r.user_id,key_id=r.key_id,**tally())
        add(key_totals[key],r)
        if r.emp_no:
            add(people[r.emp_no],r)
        else:
            unknown+=tokens
    # Bind labels only to leaves already selected by the user's permission and month.
    ids={key_id for _,_,_,key_id in key_totals if key_id is not None}
    label_query=sa.select(source_keys.c.platform_id,source_keys.c.source_id,source_keys.c.name).where(source_keys.c.source_id.in_(ids))
    labels={(r.platform_id,r.source_id):r.name for r in c.execute(label_query)}
    unknown_keys=[]
    for (owner,pid,uid,kid),leaf in sorted(key_totals.items(),key=lambda item:-item[1]["tokens"]):
        leaf["key_name"]=labels.get((pid,kid),f"Key #{kid}" if kid is not None else "无 Key ID")
        (people[owner]["keys"] if owner else unknown_keys).append(leaf)
    best=min(models,key=lambda m:(-models[m],m)) if total else None
    best_tokens=models[best] if best else 0
    groups={}
    for p in people.values():
        g=groups.setdefault(p["studio"],dict(studio=p["studio"],tokens=0,active=0))
        g["active"]+=int(p["requests"]>0)
        g["tokens"]+=p["tokens"]
    expected=max(0,(min(end,today+DAY)-first).days)
    checks=c.execute(sa.select(source_days.c.platform_id,source_days.c.day,source_days.c.matched,source_days.c.checked_at)
                     .where(source_days.c.day>=first,source_days.c.day<end)).all()
    checked={(r.platform_id,r.day) for r in checks if r.matched}
    verified=sum(all((pid,first+i*DAY) in checked for pid in platform_ids) for i in range(expected)) if platform_ids else 0
    # Report the observed date span AND days reconciled, including zero-traffic days.
    time_range=sa.select(sa.func.min(usage.c.at),sa.func.max(usage.c.at)).where(usage.c.at>=midnight(first),usage.c.at<midnight(end))
    if user["role"] == "viewer":
        f,_,_=ownership(usage)
        time_range=time_range.select_from(f).where(employees.c.studio==user["studio"])
    early,late=c.execute(time_range).one()
    span=(f"{(early+OFFSET):%m/%d}–{(late+OFFSET):%m/%d}" if early else "暂无用量记录")
    coverage=f"{span} · 已核对 {verified}/{expected} 天"
    if month==today.strftime("%Y-%m"):
        coverage+=" · 当月进行中"
    elif verified<expected:
        coverage+=" · 存在待核对日期"
    return dict(month=month,coverage=coverage,last_usage=(late+OFFSET).isoformat(timespec="seconds") if late else None,
        requests=sum(row["requests"] for row in key_totals.values()),unknown_keys=unknown_keys,
        verified_days=verified,expected_days=expected,tokens=total,active=sum(p["requests"]>0 for p in people.values()),
        top_model=best or "暂无用量",top_tokens=best_tokens,top_percent=round(best_tokens*100/total,1) if total else 0,
        unknown_tokens=unknown,studios=sorted(groups.values(),key=lambda x:(-x["tokens"],x["studio"])),
        employees=sorted(people.values(),key=lambda p:(-p["tokens"],p["emp_no"])))

def list_months(c,user):
    q=sa.select(sa.func.min(usage.c.at),sa.func.max(usage.c.at))
    if user["role"] == "viewer":
        j,_,_=ownership(usage)
        q=q.select_from(j).where(employees.c.studio==user["studio"])
    lo,hi=c.execute(q).one()
    months=[]
    if lo:
        d=(lo+OFFSET).date().replace(day=1)
        while d<=(hi+OFFSET).date():
            months.append(d.strftime("%Y-%m"))
            d=(d.replace(day=28)+4*DAY).replace(day=1)
    return list(reversed(months))

def overview_window(conn, days, user, platform_id, studio, today):
    start = today - (days-1)*DAY
    first = start - days*DAY
    totals = [tally(), tally()]
    active = [set(), set()]
    day_totals = defaultdict(tally)
    members = defaultdict(set)
    studios, groups = defaultdict(Decimal), defaultdict(Decimal)
    people = {}
    for row in daily_rollup.overview_rows(conn, first, today, user, platform_id, studio):
        current = int(row.day >= start)
        add(totals[current], row)
        add(day_totals[row.day], row)
        if row.emp_no:
            active[current].add(row.emp_no)
            members[row.day].add(row.emp_no)
        if current:
            studios[(row.studio or "待分配") if row.emp_no else "未识别账号"] += row.cost
            groups[row.group_name or "未分组"] += row.cost
            if row.emp_no:
                person = people.setdefault(row.emp_no, dict(emp_no=row.emp_no, name=row.name,
                    studio=row.studio or "", **tally()))
                add(person, row)

    def trend(begin):
        result = []
        for i in range(days):
            day = begin + i*DAY
            result.append(dict(day=day.isoformat(), active=len(members[day]), **day_totals[day]))
        return result

    def rank(costs):
        return [dict(name=k,cost=v) for k,v in sorted(costs.items(),key=lambda item:(-item[1],item[0]))]

    return dict(current=dict(active=len(active[1]), **totals[1]),
                previous=dict(active=len(active[0]), **totals[0]),
                trend=trend(start), prior_trend=trend(first), studio_rank=rank(studios),
                group_rank=rank(groups), employee_rank=sorted(people.values(),
                    key=lambda person:(-person["cost"],person["emp_no"]))[:5])


def page_slices(conn, low, high, platform_id):
    ids = [platform_id] if platform_id else conn.scalars(
        sa.select(usage.c.platform_id).distinct()).all()
    for pid in ids:
        for table, start, end in source_slices(conn,pid,low,high):
            yield pid, table, sa.and_(table.c.platform_id==pid,time_range(conn,table,start,end))


def aggregate(table, dims, within):
    count = sa.func.sum(table.c.requests) if table is hourly else sa.func.count()
    return sa.select(*dims,count.label("requests"),sa.func.sum(table.c.tokens).label("tokens"),
        sa.func.sum(table.c.cost).label("cost")).where(within).group_by(*dims)


def studio_scope(query, user, studio):
    if user["role"] == "viewer":
        query = query.where(employees.c.studio==user["studio"])
    if studio:
        query = query.where(employees.c.studio==("" if studio=="__none__" else studio))
    return query


def usage_charts(conn, days, user, platform_id, studio, today):
    result = overview_window(conn,days,user,platform_id,studio,today)
    result.pop("employee_rank")
    models = defaultdict(tally)
    by_day = defaultdict(lambda:defaultdict(tally))
    heat = defaultdict(lambda:defaultdict(tally))
    for _,table,within in page_slices(conn,midnight(today-(days-1)*DAY),midnight(today+DAY),platform_id):
        stamp = table.c.at if table is hourly else hour(conn,table.c.at)
        query = aggregate(table,[stamp.label("stamp"),table.c.model],within)
        if user["role"] == "viewer" or studio:
            joined,_,_ = ownership(table)
            query = studio_scope(query.select_from(joined),user,studio)
        for row in conn.execute(query):
            utc = row.stamp if isinstance(row.stamp,datetime) else datetime.fromisoformat(row.stamp)
            local = utc+OFFSET
            add(models[row.model],row)
            add(by_day[local.date().isoformat()][row.model],row)
            add(heat[local.weekday(),local.hour][row.model],row)
    for item in result["trend"]:
        item["models"] = model_list(by_day[item["day"]])
    result["models"] = model_list(models)
    result["heat"] = [dict(weekday=w,hour=h,requests=sum(m["requests"] for m in values.values()),
                           models=model_list(values)) for (w,h),values in sorted(heat.items())]
    return result


def user_keys(conn, days, user, platform_id, studio, names, today):
    leaves = {}
    for pid,table,within in page_slices(conn,midnight(today-(days-1)*DAY),midnight(today+DAY),platform_id):
        dims = [table.c.platform_id,table.c.user_id,table.c.key_id,table.c.group_name]
        facts = aggregate(table,dims,within).subquery()
        joined,owner,_ = ownership(facts)
        joined = joined.outerjoin(source_keys,sa.and_(source_keys.c.platform_id==facts.c.platform_id,
                                                      source_keys.c.source_id==facts.c.key_id))
        query = sa.select(facts,owner.label("owner"),employees.c.name,employees.c.studio,
                          source_keys.c.name.label("key_name")).select_from(joined)
        for r in conn.execute(studio_scope(query,user,studio)):
            key = (pid,r.user_id,r.key_id,r.group_name)
            if key not in leaves:
                leaves[key] = dict(platform_id=pid,platform_name=names.get(pid,pid),user_id=r.user_id,
                    user_id_text=str(r.user_id) if r.user_id is not None else None,
                    key_id_text=str(r.key_id) if r.key_id is not None else None,
                    key_id=r.key_id,key_name=r.key_name or f"Key #{r.key_id}",group_name=r.group_name or "",
                    null_group=r.group_name is None,emp_no=r.owner or "",name=r.name or "未识别账号",
                    studio=r.studio or "",**tally())
            add(leaves[key],r)
    if not leaves:
        return []
    metrics = short_window(conn, user, platform_id, studio, include_groups=True)
    empty = _Concurrency().summary(ops.DEFAULTS)
    for leaf in leaves.values():
        account = (leaf["emp_no"], leaf["platform_id"], leaf["user_id"])
        employee = (leaf["emp_no"],) if leaf["emp_no"] else account
        leaf["short_window"] = metrics.get(account + (leaf["key_id"],), empty)
        leaf["short_window_account"] = metrics.get(account, empty)
        leaf["short_window_employee"] = metrics.get(employee, empty)
    return list(leaves.values())


@router.get("/dashboard/key-hours")
def key_hours(platform_id:str, days:int=7, user_id:int|None=None, key_id:int|None=None,
              group_name:str|None=None, studio:str="", user=Depends(require_menu("users")),
              start_day:date|None=None, end_day:date|None=None):
    if not platform_id:
        raise HTTPException(422,"平台或周期无效")
    today = datetime.now(CST).date()
    first, last, _ = period_range(days, today, start_day, end_day)
    recent = {}
    with engine.connect() as conn:
        daily_rollup.consistent_snapshot(conn)
        for _,table,within in page_slices(conn,midnight(first),midnight(last+DAY),platform_id):
            stamp = table.c.at if table is hourly else hour(conn,table.c.at)
            joined,_,_ = ownership(table)
            query = aggregate(table,[stamp.label("stamp")],within).select_from(joined).where(
                table.c.platform_id==platform_id,table.c.user_id==user_id,table.c.key_id==key_id,
                table.c.group_name==group_name)
            for r in conn.execute(studio_scope(query,user,studio).order_by(stamp.desc()).limit(5)):
                utc = r.stamp if isinstance(r.stamp,datetime) else datetime.fromisoformat(r.stamp)
                recent[utc] = dict(hour=(utc+OFFSET).strftime("%Y-%m-%d %H:00"),requests=int(r.requests),
                                   tokens=int(r.tokens),cost=r.cost)
    return [recent[h] for h in sorted(recent,reverse=True)[:5]]


@router.get("/dashboard/day-models")
def day_models(day:date, platform_id:str="", studio:str="", user=Depends(require_menu("overview", "usage"))):
    with engine.connect() as conn:
        models = defaultdict(tally)
        for row in query_rows(conn,midnight(day),midnight(day+DAY),user,platform_id,studio,period=False):
            add(models[row.model],row)
        return model_list(models)


@router.get("/dashboard")
def dashboard(days:int=7,platform_id:str="",studio:str="",month:str="",
              section:Literal["all","overview","usage","monthly","charts","users"]="all",
              start_day:date|None=None,end_day:date|None=None,user=Depends(current_user)):
    # Legacy aggregate sections also return individual Key details.
    required = {"all": ("overview", "usage", "monthly", "users"), "usage": ("usage", "users"),
                "charts": ("usage",)}.get(section, (section,))
    check_menus(user, *required)
    actual_today=datetime.now(CST).date()
    first_day,last_day,days=period_range(days,actual_today,start_day,end_day)
    today=last_day
    with engine.connect() as c:
        if section in ("overview","charts","users"):
            daily_rollup.consistent_snapshot(c)
        pquery=sa.select(platforms.c.id,platforms.c.name)
        if user["role"] == "viewer":
            from .identity import bindings
            pquery=pquery.where(platforms.c.id.in_(sa.select(bindings.c.platform_id).join(employees,bindings.c.emp_no==employees.c.emp_no).where(employees.c.studio==user["studio"])))
        names=dict(c.execute(pquery).tuples().all())
        studios=(list(c.execute(sa.select(employees.c.studio).distinct().order_by(employees.c.studio)).scalars()) if user["role"] != "viewer" else [user["studio"]])
        out=dict(platforms=[dict(id=k,name=v) for k,v in names.items()],studios=studios,
                 date_range=dict(start=first_day.isoformat(),end=last_day.isoformat(),days=days,
                                 today=actual_today.isoformat(),custom=start_day is not None))
        if section=="overview":
            out.update(overview_window(c,days,user,platform_id,studio,today))
        elif section=="charts":
            out.update(usage_charts(c,days,user,platform_id,studio,today))
        elif section=="users":
            out["keys"] = user_keys(c,days,user,platform_id,studio,names,today)
        elif section!="monthly":
            out.update(window(c,days,user,platform_id,studio,names,today))
        if section in ("monthly","all"):
            out["months"]=list_months(c,user)
            selected=month or next(iter(out["months"]),today.strftime("%Y-%m"))
            out["monthly"]=monthly(c,selected,user,actual_today,list(names))
    return out

def csv_row(writer, values):
    writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v for v in values])


@router.get("/export.csv")
def export(days:int=Query(7),platform_id:str="",studio:str="",start_day:date|None=None,
           end_day:date|None=None,user=Depends(require_menu("users"))):
    entries=dashboard(days,platform_id,studio,section="users",start_day=start_day,end_day=end_day,user=user)["keys"]
    buf=io.StringIO(newline="")
    writer=csv.writer(buf)
    writer.writerow(["工号","员工","工作室","平台ID","平台","账号ID","Key ID","Key 名称","分组","请求","Token","费用 USD"])
    for row in entries:
        values=[row[k] for k in ("emp_no","name","studio","platform_id","platform_name","user_id","key_id","key_name","group_name","requests","tokens","cost")]
        csv_row(writer,values)
    return Response("\ufeff"+buf.getvalue(),media_type="text/csv",headers={"Content-Disposition":'attachment; filename="hengguan-keys.csv"'})


@router.get("/monthly.csv")
def monthly_export(month:str=Query(...),user=Depends(require_menu("monthly"))):
    """Download the selected month's per-Key usage rows used by the report."""
    report=dashboard(7,month=month,section="monthly",user=user)
    names={row["id"]:row["name"] for row in report["platforms"]}
    monthly_data=report["monthly"]
    buf=io.StringIO(newline="")
    writer=csv.writer(buf)
    writer.writerow(["月份","工号","员工","工作室","平台","账号ID","Key ID","Key 名称","请求次数","Token","费用 USD"])
    unknown=dict(emp_no="",name="未识别账号",studio="",keys=monthly_data["unknown_keys"])
    for employee in [*monthly_data["employees"],unknown]:
        for key in employee["keys"]:
            pid=key["platform_id"]
            csv_row(writer,[month,employee["emp_no"],employee["name"],employee["studio"] or "待分配",
                            names.get(pid,pid),key["user_id"],key["key_id"],key["key_name"],
                            key["requests"],key["tokens"],key["cost"]])
    safe_month=month.replace("-", "")
    return Response("\ufeff"+buf.getvalue(),media_type="text/csv",
                    headers={"Content-Disposition":f'attachment; filename="hengguan-monthly-{safe_month}.csv"'})
