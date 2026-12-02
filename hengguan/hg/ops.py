"""Weekly evidence, operational settings and alert processing for 锦鲤AI中控台."""
from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
import smtplib
import ssl
import unicodedata
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from email.message import EmailMessage
from uuid import uuid4

import httpx
import sqlalchemy as sa
from sqlalchemy import Column as C
from sqlalchemy.dialects.mysql import MEDIUMTEXT

from .db import engine, metadata
from .rollup import hour, read_facts

LOCAL = timezone(timedelta(hours=8), "Asia/Shanghai")
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
DEFAULTS = {
    "budget": 5000.0, "email_enabled": False,
    "spike_factor": 3.0, "min_requests": 20,
    "high_cost_factor": 3.0, "min_cost": 5.0,
    "night_enabled": True, "night_start": 0, "night_end": 6, "night_hours": 4,
}


class JsonText(sa.TypeDecorator):
    """SQLAlchemy keeps JSON conversion for MySQL servers predating native JSON."""
    impl = MEDIUMTEXT
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")) if value is not None else None

    def process_result_value(self, value, dialect):
        return json.loads(value) if value is not None else None


json_field = sa.JSON().with_variant(JsonText(), "mysql")
settings_table = sa.Table("ops_settings", metadata,
    C("id", sa.Integer, primary_key=True), C("value", json_field, nullable=False))
weekly = sa.Table("ops_weekly", metadata,
    C("week", sa.Date, primary_key=True), C("emp_no", sa.String(128), primary_key=True),
    C("version", sa.Integer, nullable=False), C("fingerprint", sa.String(64), nullable=False),
    C("status", sa.String(24), nullable=False), C("reviewed_by", sa.String(128)),
    C("reviewed_at", sa.DateTime), C("updated_at", sa.DateTime, nullable=False))
versions = sa.Table("ops_weekly_versions", metadata,
    C("week", sa.Date, primary_key=True), C("emp_no", sa.String(128), primary_key=True),
    C("version", sa.Integer, primary_key=True), C("model", sa.String(255), nullable=False),
    C("evidence", json_field, nullable=False), C("status", sa.String(24), nullable=False),
    C("lease", sa.String(40)), C("summary", sa.Text), C("topics", json_field),
    C("error", sa.String(255)), C("created_at", sa.DateTime, nullable=False))
alerts = sa.Table("ops_alerts", metadata,
    C("id", sa.String(64), primary_key=True), C("kind", sa.String(20), nullable=False),
    C("emp_no", sa.String(128), nullable=False, index=True), C("model", sa.String(255), nullable=False),
    C("at", sa.DateTime, nullable=False, index=True), C("observed", sa.Numeric(24, 10), nullable=False),
    C("baseline", sa.Numeric(24, 10), nullable=False), C("status", sa.String(20), nullable=False),
    C("notification", sa.String(20), nullable=False), C("attempt_at", sa.DateTime),
    C("processed_by", sa.String(128)))
ALERT_KINDS = {
    "requests": ("小时请求量突增", "次"), "cost": ("模型调用费用偏高", "USD"),
    "night": ("夜间持续调用", "小时"),
}


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def local_day(value):
    return datetime.combine(value, time.min) - 8 * HOUR


def last_week(today=None):
    today = today or datetime.now(LOCAL).date()
    return today - timedelta(days=today.weekday() + 7)


def norm(value):
    return " ".join(unicodedata.normalize("NFKC", value).split())


def redact(value):
    value = re.sub(r"(?is)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
                   "[密钥]", value)
    value = re.sub(r"(?i)\b(bearer|basic)\s+[\w.+/=:-]+", "[认证信息]", value)
    value = re.sub(r"""(?ix)(["']?(?:[\w.-]*(?:password|passwd|secret|token|api[_-]?key)|密码|口令|密钥)["']?\s*[:=：]\s*)(?:"[^"]*"|'[^']*'|[^\s,;，}]+)""",
                   r"\1[已隐藏]", value)
    value = re.sub(r"(?i)\b(?:sk-|gh[pousr]_|github_pat_|AKIA)[A-Za-z0-9_-]{8,}", "[密钥]", value)
    value = re.sub(r"(?i)\b[a-z][\w+.-]*://[^\s/@]+:[^\s/@]+@", "[连接凭据]@", value)
    value = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[邮箱]", value)
    value = re.sub(r"(?<!\d)\d{17}[0-9Xx](?!\d)|(?<!\d)1[3-9]\d{9}(?!\d)", "[个人号码]", value)
    return re.sub(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", "[IP]", value)


def extract_prompt(snapshot):
    """Only trust structured protocol roles and the final, new user turn.

    A flattened database preview, or a transcript whose last entry is a tool
    continuation, provides no reliable new employee question.
    """
    candidate = {"text": None, "digest": None, "state": "candidate"}
    if isinstance(snapshot, dict):
        messages = snapshot.get("messages", snapshot.get("input"))
        if messages is None and "role" in snapshot:
            messages = [snapshot]
    else:
        messages = snapshot
    if not isinstance(messages, list) or not messages:
        return candidate
    last = messages[-1]
    if not isinstance(last, dict) or last.get("role") != "user":
        return candidate
    content = last.get("content")
    if isinstance(content, list):
        content = "\n".join(part["text"] for part in content
            if isinstance(part, dict) and part.get("type") in ("text", "input_text")
            and isinstance(part.get("text"), str))
    if not isinstance(content, str) or not (value := norm(content)):
        return candidate
    # Client-injected XML blocks cannot be attributed to the employee.
    if re.search(r"</?(?:system[-_]reminder|environment_context|codex_internal_context|"
                 r"tool_(?:result|response)|conversation_history|context_summary|"
                 r"developer_instructions)(?:\s|/?>)", value, re.I):
        return candidate
    return {"text": redact(value)[:10000], "digest": hashlib.sha256(value.encode()).hexdigest(),
            "state": "ready"}


def config(conn):
    stored = conn.execute(sa.select(settings_table.c.value).where(settings_table.c.id == 1)).scalar()
    return {**DEFAULTS, **(stored or {})}


def save_config(conn, values):
    from .source import upsert
    upsert(conn,settings_table,[dict(id=1,value={})],updates=[])
    row=settings_table.c.id==1
    previous=conn.scalar(sa.select(settings_table.c.value).where(row).with_for_update())
    merged={**DEFAULTS,**(previous or {}),**values}
    conn.execute(settings_table.update().where(row).values(value=merged))
    return merged


def scope(query, user):
    from .identity import employees
    if user["role"] != "admin":
        return query.where(employees.c.studio == user["studio"])
    return query


def evidence_rows(conn, user, week, emp_no=None, owners=None):
    from . import prompt_views
    found=defaultdict(lambda: {"items": {}, "candidates": []})
    start=local_day(week)
    rows=prompt_views.groups(conn,user,emp_no,start,start+7*DAY,origins=True,owners=owners)
    for g in reversed(prompt_views.bodies(conn,rows)):
        found[g["owner"]]["items"][prompt_views.identity(g)]={k:g[k] for k in (
            "text","count","first","last","username","api_key_name","user_id")} | {
            "refs":[{"platform_id":p,"source_id":event} for p,event in g["origins"]]}
    return found


def evidence_signature(items):
    serialized = json.dumps(["sql_projection_v1",items], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def weekly_rows(conn, user, week, emp_no=None, owners=None):
    from .identity import employees as em
    evs = evidence_rows(conn, user, week, emp_no, owners)
    v = versions
    w = weekly
    j = em.outerjoin(w, (w.c.week == week) & (w.c.emp_no == em.c.emp_no)).outerjoin(v,
        (v.c.emp_no == w.c.emp_no) & (v.c.week == w.c.week) & (v.c.version == w.c.version))
    query = scope(sa.select(em.c.emp_no, em.c.name, em.c.studio, w.c.fingerprint, w.c.version,
                           w.c.status, w.c.reviewed_by, v.c.summary, v.c.model, v.c.error,
                           v.c.topics).select_from(j), user)
    if emp_no is not None:
        query = query.where(em.c.emp_no == emp_no)
    if owners is not None:
        query = query.where(em.c.emp_no.in_(owners))
    rows = []
    for row in conn.execute(query.order_by(em.c.emp_no)).mappings():
        evidence = evs[row["emp_no"]]
        items = evidence["items"]
        sig = evidence_signature(items)
        fresh = sig == row["fingerprint"]
        status = row["status"] if fresh else ("pending" if items else "no_evidence")
        entry = dict(emp_no=row["emp_no"], name=row["name"], studio=row["studio"],
                     week=week.isoformat(), status=status, reviewed=bool(fresh and row["reviewed_by"]),
                     summary=(row["summary"] or "") if fresh else "", version=row["version"] if fresh else 0,
                     model=(row["model"] or "") if fresh else "", questions=len(items),
                     candidates=len(evidence["candidates"]))
        if emp_no is not None:
            entry.update(evidence=list(items.values()), candidate_refs=evidence["candidates"],
                         fingerprint=sig, topics=(row["topics"] or []) if fresh else [],
                         error=(row["error"] or "") if fresh else "",
                         reviewed_by=(row["reviewed_by"] or "") if fresh else "")
        rows.append(entry)
    return rows


def model_settings(conn=None):
    from .llm_settings import runtime
    if conn is not None:
        return runtime(conn)
    with engine.connect() as c:
        return runtime(c)


def skill_fingerprint(conn=None):
    return model_settings(conn)["skill_hash"]


def ask_model(evidence, model=None, instruction="", *, config=None, heartbeat=None):
    from .summary_engine import generate
    cfg = config if config is not None else model_settings()
    if model is not None:
        cfg = {**cfg, "model": model}
    return generate(evidence, cfg, instruction, clean=redact, heartbeat=heartbeat)


def gen_key(week, emp):
    return (weekly.c.week == week) & (weekly.c.emp_no == emp)


def enqueue(conn, week, emp, manual=False):
    # Sorting by origin time is shared by UI and LLM references.
    found = weekly_rows(conn, {"role": "admin"}, week, emp)
    if not found:
        raise LookupError("员工不存在")
    row = found[0]
    if not row["questions"]:
        raise ValueError("该周没有可用于生成的用户提问")
    key = gen_key(week, emp)
    old = conn.execute(sa.select(weekly).where(key).with_for_update()).mappings().first()
    same = old and old["fingerprint"] == row["fingerprint"]
    if same and (old["status"] == "generating" or (not manual and old["status"] != "pending")):
        return old["version"]
    ver = (old["version"] if old else 0) + 1
    when = now_utc()
    values = dict(version=ver, status="generating", fingerprint=row["fingerprint"],
                  reviewed_by=None, reviewed_at=None, updated_at=when)
    if old:
        conn.execute(weekly.update().where(key).values(**values))
    else:
        conn.execute(weekly.insert().values(week=week, emp_no=emp, **values))
    # Freeze origin references in the queue. Resolve full SQL bodies only after
    # checking the current ownership/fingerprint at claim time.
    references=[{k:v for k,v in item.items() if k!="text"} for item in row["evidence"]]
    conn.execute(versions.insert().values(week=week, emp_no=emp, version=ver,
                 model=model_settings(conn)["model"], evidence=references, status="queued",
                 created_at=when))
    return ver


def perform(week, emp, ver):
    key = gen_key(week, emp) & (weekly.c.version == ver)
    vk = (versions.c.week == week) & (versions.c.emp_no == emp) & (versions.c.version == ver)
    claim = uuid4().hex
    with engine.begin() as conn:
        row = conn.execute(sa.select(weekly).where(key).with_for_update()).mappings().first()
        if not row or row["status"] != "generating":
            return
        version = conn.execute(sa.select(versions).where(vk)).mappings().one()
        fresh=evidence_rows(conn,{"role":"admin"},week,emp)[emp]["items"]
        if evidence_signature(fresh)!=row["fingerprint"]:
            conn.execute(versions.update().where(vk).values(status="failed",error="提问口径或归属已更新，请重新生成",lease=None))
            conn.execute(weekly.update().where(key).values(status="failed",updated_at=now_utc()))
            return
        model_inputs=list(fresh.values())
        cfg = model_settings(conn)
        timeout = float(cfg["timeout"])
        lease = timedelta(seconds=max(300, timeout*2 + 60))
        if version["status"] == "running" and row["updated_at"] > now_utc() - lease:
            return
        conn.execute(weekly.update().where(key).values(updated_at=now_utc()))
        conn.execute(versions.update().where(vk).values(status="running", lease=claim))
    error = summary = None
    topics = []
    def renew():
        with engine.begin() as conn:
            active = conn.execute(weekly.update().where(key, weekly.c.status == "generating",
                sa.exists(sa.select(1).select_from(versions).where(vk, versions.c.lease == claim))
            ).values(updated_at=now_utc()))
            if not active.rowcount:
                raise ValueError("任务已由新版本接管")

    try:
        topics = ask_model(model_inputs, version["model"], config=cfg, heartbeat=renew)
        summary = "\n".join(t["theme"] + " [" + "、".join(t["evidence"]) + "]" for t in topics)
    except ValueError as exc:
        error = str(exc)[:240]
    except httpx.HTTPStatusError as exc:
        error = f"模型服务返回 HTTP {exc.response.status_code}"
    except httpx.HTTPError as exc:
        error = "模型服务连接失败或超时（" + type(exc).__name__ + "）"
    status = "failed" if error else "generated"
    with engine.begin() as conn:
        modified = conn.execute(versions.update().where(vk, versions.c.lease == claim).values(
            status=status, error=error, topics=topics, summary=summary, lease=None))
        if modified.rowcount:
            conn.execute(weekly.update().where(key).values(status=status, updated_at=now_utc()))

def detect(conn, now=None):
    """Evaluate complete hours using prior matching weekday/hour observations."""
    from .identity import ownership
    until = (now or now_utc()).replace(minute=0, second=0, microsecond=0)
    since = until - 7*DAY
    cfg = config(conn)
    facts = read_facts(conn, since - 29*DAY, until)
    joined, emp, _ = ownership(facts)
    stamp = hour(conn, facts.c.at)
    q = sa.select(emp, stamp, facts.c.model, sa.func.sum(facts.c.requests), sa.func.sum(facts.c.cost)
        ).select_from(joined).where(emp.is_not(None)).group_by(emp, stamp, facts.c.model)
    requests, costs = defaultdict(int), defaultdict(Decimal)
    for employee, raw, model, n, cost in conn.execute(q):
        at = datetime.fromisoformat(raw)
        requests[(employee, at)] += int(n)
        costs[(employee, model, at)] += Decimal(cost or 0)

    events = []
    def add(kind, owner, model, at, value, baseline):
        key = json.dumps([kind, owner, model, at.isoformat()], ensure_ascii=False)
        events.append(dict(id=hashlib.sha256(key.encode()).hexdigest(), kind=kind,
            emp_no=owner, model=model, at=at, observed=value, baseline=baseline,
            status="open", notification="pending" if cfg["email_enabled"] else "off"))

    def baseline(series, ident, at):
        # Exclude absent observations from baselines rather than assuming all
        # unobserved historical slots had complete collection.
        old = [series[(*ident, t)] for i in range(1, 5)
               if (*ident, t := at - i*7*DAY) in series]
        return sum(old) / len(old) if old else None

    elevated = set()
    night_runs = {}
    for (owner, at), n in sorted(requests.items()):
        if at < since - DAY:
            continue
        mean = baseline(requests, (owner,), at)
        if mean and n >= cfg["min_requests"] and n > mean * cfg["spike_factor"]:
            elevated.add((owner, at))
            if at >= since and (owner, at-HOUR) in elevated and (owner, at-2*HOUR) not in elevated:
                add("requests", owner, "", at, n, mean)
        local_hour = (at + 8*HOUR).hour
        a, b = cfg["night_start"], cfg["night_end"]
        night = a <= local_hour < b if a < b else local_hour >= a or local_hour < b
        if cfg["night_enabled"] and night:
            night_runs[(owner, at)] = run = night_runs.get((owner, at-HOUR), 0) + 1
            if run == cfg["night_hours"] and at >= since:
                add("night", owner, "", at, run, cfg["night_hours"] - 1)
    for (owner, model, at), cost in costs.items():
        if at < since or cost < Decimal(str(cfg["min_cost"])):
            continue
        mean = baseline(costs, (owner, model), at)
        if mean and cost > mean * Decimal(str(cfg["high_cost_factor"])):
            add("cost", owner, model, at, cost, mean)
    if not events:
        return 0
    existing = set(conn.execute(sa.select(alerts.c.id).where(alerts.c.at >= since)).scalars())
    fresh = [ev for ev in events if ev["id"] not in existing]
    if fresh:
        # Unique event IDs cover overlapping workers and replay after restart.
        if conn.dialect.name == "mysql":
            from sqlalchemy.dialects.mysql import insert
            stmt = insert(alerts)
            conn.execute(stmt.on_duplicate_key_update(id=stmt.inserted.id), fresh)
        else:
            from sqlalchemy.dialects.sqlite import insert
            conn.execute(insert(alerts).on_conflict_do_nothing(index_elements=["id"]), fresh)
    return len(fresh)


def notify_pending(limit=50):
    """Reserve before delivery. Ambiguous SMTP responses require manual verification."""
    with engine.connect() as conn:
        if not config(conn)["email_enabled"]:
            return
        pending = list(conn.execute(sa.select(alerts.c.id).where(
            alerts.c.notification.in_(("pending", "retry")), sa.or_(alerts.c.attempt_at.is_(None),
            alerts.c.attempt_at < now_utc()-timedelta(minutes=15)),
            alerts.c.status == "open").order_by(alerts.c.at).limit(limit)).scalars())
    smtp_host, sender, recipients = (os.getenv("HG_SMTP_" + k) for k in ("HOST","FROM","TO"))
    if not all((smtp_host, sender, recipients)):
        return
    for alert_id in pending:
        with engine.begin() as conn:
            claimed = conn.execute(alerts.update().where(alerts.c.id == alert_id,
                alerts.c.notification.in_(("pending", "retry")), alerts.c.status == "open")
                .values(notification="sending", attempt_at=now_utc()))
            if not claimed.rowcount:
                continue
            row = conn.execute(sa.select(alerts).where(alerts.c.id == alert_id)).mappings().one()
        attempted = False
        try:
            mail = EmailMessage()
            mail["Subject"] = "锦鲤AI中控台告警 · " + ALERT_KINDS[row["kind"]][0]
            mail["From"], mail["To"] = sender, recipients
            mail["Message-ID"] = "<hg." + alert_id + "@hengguan.local>"
            mail.set_content(f"事件 {alert_id}\n工号 {row['emp_no']}\n"
                f"北京时间 {row['at']+8*HOUR}\n观测 {row['observed']}，参照 {row['baseline']}。")
            mode = os.getenv("HG_SMTP_MODE", "starttls")
            port = int(os.getenv("HG_SMTP_PORT", "465" if mode == "ssl" else "587"))
            if mode == "ssl":
                smtp = smtplib.SMTP_SSL(smtp_host, port, timeout=15, context=ssl.create_default_context())
            elif mode in ("plain", "starttls"):
                smtp = smtplib.SMTP(smtp_host, port, timeout=15)
            else:
                raise ValueError("SMTP 模式无效")
            with smtp:
                if mode == "starttls":
                    smtp.starttls(context=ssl.create_default_context())
                if user := os.getenv("HG_SMTP_USER"):
                    smtp.login(user, os.getenv("HG_SMTP_PASSWORD", ""))
                attempted = True
                refused = smtp.send_message(mail)
                state = "partial" if refused else "sent"
        except (smtplib.SMTPException, OSError, ValueError):
            state = "uncertain" if attempted else "retry"
        with engine.begin() as conn:
            conn.execute(alerts.update().where(alerts.c.id == alert_id).values(notification=state))


def alert_rows(conn, user):
    from .identity import employees as em
    query = sa.select(alerts, em.c.name, em.c.studio).select_from(
        alerts.join(em, alerts.c.emp_no == em.c.emp_no))
    entries = []
    for row in conn.execute(scope(query, user).order_by(alerts.c.at.desc())).mappings():
        entry = dict(row)
        entry.update(label=ALERT_KINDS[row["kind"]][0], unit=ALERT_KINDS[row["kind"]][1],
                     at=(row["at"]+8*HOUR).isoformat()+"+08:00")
        entries.append(entry)
    return entries


def forecast(conn, user, today=None):
    from .identity import ownership
    today = today or datetime.now(LOCAL).date()
    first = local_day(today.replace(day=1))
    recent = local_day(today - 6*DAY)
    until = local_day(today + DAY)
    facts = read_facts(conn, min(first, recent), until)
    joined, _, _ = ownership(facts)
    q = scope(sa.select(
        sa.func.sum(sa.case((facts.c.at >= first, facts.c.cost), else_=0)),
        sa.func.sum(sa.case((facts.c.at >= recent, facts.c.cost), else_=0)),
    ).select_from(joined if user["role"] != "admin" else facts), user)
    spent, trailing = (Decimal(x or 0) for x in conn.execute(q).one())
    daily = trailing / Decimal(7)
    days = calendar.monthrange(today.year,today.month)[1] - today.day
    total = spent + daily * days
    budget = Decimal(str(config(conn)["budget"]))
    return dict(spent=spent, daily_average=daily, remaining_days=days, forecast=total,
                budget=budget, budget_percent=total*100/budget if budget else None)


def run_periodic():
    with engine.begin() as conn:
        detect(conn)
        # A process may exit inside send_message, leaving the SMTP result unknown.
        conn.execute(alerts.update().where(alerts.c.notification == "sending",
            alerts.c.attempt_at < now_utc() - timedelta(minutes=15)).values(notification="uncertain"))
        # Resume previously queued manual weekly reports; periodic generation of
        # new reports belongs to the opt-in week/month employee scheduler.
        work = conn.execute(sa.select(weekly.c.week, weekly.c.emp_no, weekly.c.version)
            .where(weekly.c.status=="generating").order_by(weekly.c.updated_at).limit(8)).all()
    notify_pending()
    for week, employee, version in work:
        perform(week, employee, version)
