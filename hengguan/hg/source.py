"""Read-only Sub2API adapter and restartable source-specific fact ingestion."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import re
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import sqlalchemy as sa
from sqlalchemy import Column as C
from sqlalchemy.dialects import mysql, sqlite

from .db import engine, metadata, secret_box
from . import prompt_extract

UTC = timezone.utc
CST = timezone(timedelta(hours=8))
money = sa.Numeric(24, 12)
stamp = sa.DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql")
platforms = sa.Table("hg_platforms", metadata,
    C("id", sa.String(64), primary_key=True), C("name", sa.String(120), nullable=False),
    C("host", sa.String(255)), C("port", sa.Integer), C("database", sa.String(128)),
    C("username", sa.String(128)), C("password_enc", sa.Text),
    C("sslmode", sa.String(24), nullable=False, default="prefer"),
    C("enabled", sa.Boolean, nullable=False, default=True),
    C("lease_token", sa.String(32)), C("lease_until", stamp))
def identity_cols():
    return [C("platform_id", sa.String(64), primary_key=True),
            C("source_id", sa.BigInteger, primary_key=True, autoincrement=False)]
accounts = sa.Table("hg_accounts", metadata, *identity_cols(), C("name", sa.String(160), nullable=False))
source_keys = sa.Table("hg_source_keys", metadata, *identity_cols(),
    C("user_id", sa.BigInteger), C("name", sa.String(160), nullable=False))
usage = sa.Table("hg_usage", metadata, *identity_cols(), C("user_id", sa.BigInteger),
    C("key_id", sa.BigInteger), C("group_name", sa.String(128)), C("model", sa.String(255), nullable=False),
    C("at", stamp, nullable=False), C("duration_ms", sa.BigInteger),
    C("tokens", sa.BigInteger, nullable=False), C("cost", money, nullable=False),
    sa.Index("ix_hgu_platform_at", "platform_id", "at"), sa.Index("ix_hgu_at", "at"))
audit_events = sa.Table("hg_audit_events", metadata, *identity_cols(), C("user_id", sa.BigInteger),
    C("key_id", sa.BigInteger), C("at", stamp, nullable=False), C("text", sa.Text),
    C("digest", sa.String(64)), C("state", sa.String(16), nullable=False),
    sa.Index("ix_hga_platform_at", "platform_id", "at"), sa.Index("ix_hga_at", "at"))
progress = sa.Table("hg_progress", metadata,
    C("platform_id", sa.String(64), primary_key=True), C("stream", sa.String(16), primary_key=True),
    C("cursor", sa.BigInteger, nullable=False, default=0), C("watermark", stamp),
    C("status", sa.String(24), nullable=False, default="idle"), C("error", sa.String(300)),
    C("updated_at", stamp))
day_changes = sa.Table("hg_day_changes", metadata, C("platform_id", sa.String(64), primary_key=True),
    C("day", sa.Date, primary_key=True), C("revision", sa.BigInteger, nullable=False))
source_days = sa.Table("hg_source_days", metadata, C("platform_id", sa.String(64), primary_key=True),
    C("day", sa.Date, primary_key=True), C("checked_at", stamp, nullable=False),
    C("requests", sa.BigInteger, nullable=False), C("tokens", sa.BigInteger, nullable=False),
    C("cost", money, nullable=False), C("matched", sa.Boolean, nullable=False),
    C("audit_jobs", sa.BigInteger), C("audit_events", sa.BigInteger), C("local_events", sa.BigInteger))

REQUIRED = {
    "users": {"id"}, "api_keys": {"id", "user_id", "name"}, "groups": {"id", "name"},
    "usage_logs": {"id","user_id","api_key_id","group_id","model","created_at","input_tokens",
                   "output_tokens","cache_creation_tokens","cache_read_tokens","actual_cost"},
}
AUDIT = {"id", "user_id", "api_key_id", "created_at"}
TOKEN_SQL = "(u.input_tokens::bigint + u.output_tokens + u.cache_creation_tokens + u.cache_read_tokens)"
USAGE_SELECT = f"""SELECT u.id AS source_id,u.user_id,u.api_key_id AS key_id, g.name AS group_name,
 u.model,u.created_at AS at,u.duration_ms, {TOKEN_SQL} AS tokens,u.actual_cost AS cost
 FROM public.usage_logs u LEFT JOIN public.groups g ON g.id=u.group_id"""
BATCH_SIZE = 3000

class SourceError(Exception):
    def __init__(self, message, code=502):
        super().__init__(message)
        self.code = code

def now():
    return datetime.now(UTC).replace(tzinfo=None)

def bounds(day):
    start = datetime.combine(day, time.min, CST).astimezone(UTC)
    return start, start + timedelta(days=1)

def upsert(conn, table, rows, updates=None):
    if not rows:
        return
    keys = [col.name for col in table.primary_key.columns]
    fields = updates if updates is not None else [k for k in rows[0] if k not in keys]
    if conn.dialect.name == "mysql":
        stmt = mysql.insert(table)
        values = {field: stmt.inserted[field] for field in fields}
        stmt = stmt.on_duplicate_key_update(**(values or {keys[0]: stmt.inserted[keys[0]]}))
    else:
        stmt = sqlite.insert(table)
        stmt = (stmt.on_conflict_do_update(index_elements=keys, set_={field: stmt.excluded[field] for field in fields})
                if fields else stmt.on_conflict_do_nothing(index_elements=keys))
    conn.execute(stmt, rows)

def get_platform(pid):
    with engine.connect() as conn:
        row = conn.execute(sa.select(platforms).where(platforms.c.id == pid)).mappings().first()
    if not row:
        raise SourceError("平台不存在", 404)
    return dict(row)

def list_platforms():
    fields = [platforms.c[k] for k in ("id","name","host","port","database","username","sslmode","enabled")]
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(sa.select(*fields).order_by(platforms.c.id)).mappings()]
        streams = conn.execute(sa.select(progress).order_by(progress.c.stream)).mappings().all()
    for row in rows:
        row["progress"] = [dict(s) for s in streams if s["platform_id"] == row["id"]]
    return rows

def save_platform(data, pid=None):
    data = dict(data)
    if "password" in data:
        data["password_enc"] = secret_box.encrypt(data.pop("password").encode()).decode()
    with engine.begin() as conn:
        if pid is None:
            pid = data.pop("id", None) or uuid4().hex
            try:
                conn.execute(platforms.insert().values(id=pid, **data))
            except sa.exc.IntegrityError as exc:
                raise SourceError("平台 ID 已存在", 409) from exc
        else:
            row = conn.execute(sa.select(platforms).where(platforms.c.id==pid).with_for_update()).mappings().first()
            if not row:
                raise SourceError("平台不存在",404)
            if row["lease_token"] and row["lease_until"] > now() and set(data) != {"enabled"}:
                raise SourceError("平台正在采集，请在本批完成后保存连接设置", 409)
            if data:
                conn.execute(platforms.update().where(platforms.c.id==pid).values(**data))
    return pid

@contextmanager
def open_source(platform):
    if not platform["host"]:
        raise SourceError("该平台尚未配置数据库连接", 422)
    try:
        with psycopg.connect(host=platform["host"], port=platform["port"], dbname=platform["database"],
                             user=platform["username"], password=secret_box.decrypt(platform["password_enc"].encode()).decode(),
                             sslmode=platform["sslmode"], connect_timeout=8, row_factory=dict_row,
                             application_name="hengguan_reader",
                             options="-c default_transaction_read_only=on -c timezone=UTC -c statement_timeout=90000") as pg:
            pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            yield pg
    except psycopg.Error as exc:
        # Driver messages can include connection details and query data.
        state = exc.sqlstate or "connection"
        raise SourceError(f"PostgreSQL 读取失败（{state}），请核对连接、权限和超时") from exc

def inspect_source(pg):
    rows = pg.execute("""SELECT table_name,column_name,data_type FROM information_schema.columns
        WHERE table_schema='public' AND table_name=ANY(%s)""",
        (list(REQUIRED)+["prompt_audit_events","prompt_audit_jobs"],)).fetchall()
    schema = {}
    for row in rows:
        schema.setdefault(row["table_name"],{})[row["column_name"]] = row["data_type"]
    for table, fields in REQUIRED.items():
        missing = fields.difference(schema.get(table,{}))
        if missing:
            raise SourceError(f"源表 {table} 缺少字段 {', '.join(sorted(missing))}",422)
    return schema

def usage_select(schema):
    """Build the usage projection while accepting older sources without latency."""
    duration = "u.duration_ms" if "duration_ms" in schema.get("usage_logs", {}) else "NULL AS duration_ms"
    return f"""SELECT u.id AS source_id,u.user_id,u.api_key_id AS key_id, g.name AS group_name,
 u.model,u.created_at AS at,{duration}, {TOKEN_SQL} AS tokens,u.actual_cost AS cost
 FROM public.usage_logs u LEFT JOIN public.groups g ON g.id=u.group_id"""

def connection_test(pid):
    with open_source(get_platform(pid)) as pg:
        schema = inspect_source(pg)
        info = pg.execute("""SELECT current_setting('server_version') AS version,
            current_setting('transaction_read_only') = 'on' AS readonly""").fetchone()
        return {**info,"ok":True,"tables":sorted(schema),
                "audit_available":AUDIT.issubset(schema.get("prompt_audit_events",{})),
                "audit_jobs_available":"created_at" in schema.get("prompt_audit_jobs",{})}

def acquire(pid):
    token = uuid4().hex
    with engine.begin() as conn:
        row = conn.execute(sa.select(platforms).where(platforms.c.id==pid).with_for_update()).mappings().first()
        if not row:
            raise SourceError("平台不存在",404)
        if not row["enabled"]:
            raise SourceError("平台已暂停采集",409)
        if row["lease_token"] and row["lease_until"] > now():
            raise SourceError("该平台正在采集",409)
        conn.execute(platforms.update().where(platforms.c.id==pid).values(
            lease_token=token,lease_until=now()+timedelta(minutes=4)))
    return dict(row),token

def heartbeat(conn, pid, token):
    result = conn.execute(platforms.update().where(platforms.c.id==pid,platforms.c.lease_token==token,
        platforms.c.enabled.is_(True)).values(lease_until=now()+timedelta(minutes=4)))
    if result.rowcount != 1:
        raise SourceError("平台已暂停或采集任务已被接替",409)

def refresh_dimensions(pg, pid, token):
    acc = [{"platform_id":pid,"source_id":r["id"],"name":"账号 #"+str(r["id"])}
           for r in pg.execute("SELECT id FROM public.users")]
    keys = [{"platform_id":pid,"source_id":r["id"],"user_id":r["user_id"],"name":key_label(r["id"],r["name"])}
            for r in pg.execute("SELECT id,user_id,name FROM public.api_keys")]
    with engine.begin() as conn:
        heartbeat(conn,pid,token)
        upsert(conn,accounts,acc)
        upsert(conn,source_keys,keys)
        from .identity import auto_match_bindings
        if {"employees", "identity_bindings"}.issubset(sa.inspect(conn).get_table_names()):
            auto_match_bindings(conn)

_SECRET_LABEL = re.compile(
    r"(?:\b(?:bearer|basic)\s+\S+|(?:sk|rk|pk|ghp|glpat|xox[bpars])[-_][a-z0-9_\-]{8,}"
    r"|(?:secret|password|token|api[_-]?key)\s*[:=]\s*\S+|[A-Za-z0-9_+/=-]{32,})",
    re.I,
)

def key_label(key_id, label):
    safe = " ".join((label or "").split())
    return safe[:160] if safe and not _SECRET_LABEL.search(safe) else f"Key #{key_id}"

def audit_select(schema):
    attrs = schema.get("prompt_audit_events",{})
    if not AUDIT.issubset(attrs):
        return None
    # A string full_prompt is a flattened, unredacted transcript in Sub2API
    # migration 182. This legacy stream stores only role-bearing data or the redacted
    # preview. The separate SQL extraction stream obtains the permitted prefix in PG.
    column = next((key for key in ("messages","request_payload") if attrs.get(key) in ("json","jsonb")), None)
    payload = "u."+column if column else "NULL"
    preview = "left(u.redacted_preview,320)" if "redacted_preview" in attrs else "NULL"
    digest = "u.prompt_hash" if "prompt_hash" in attrs else "NULL"
    return f"SELECT u.id AS source_id,u.user_id,u.api_key_id AS key_id,u.created_at AS at,{payload} AS payload,{preview} AS preview,{digest} AS snapshot_hash FROM public.prompt_audit_events u"

def prepare_rows(rows, pid, stream):
    from .ops import extract_prompt, redact
    for row in rows:
        row["at"] = row["at"].astimezone(UTC).replace(tzinfo=None)
        row["platform_id"] = pid
        if stream == "audit":
            preview = row.pop("preview", None)
            snapshot_hash = row.pop("snapshot_hash", None)
            row.update(extract_prompt(row.pop("payload")))
            if row["state"] == "candidate":
                row["text"] = redact(preview) if preview else None
                row["digest"] = snapshot_hash if re.fullmatch("[a-fA-F0-9]{64}", snapshot_hash or "") else None
    return rows

def change_days(conn,pid,dates):
    for changed in sorted(dates):
        values = {"platform_id":pid,"day":changed,"revision":1}
        if conn.dialect.name == "mysql":
            stmt = mysql.insert(day_changes).values(**values).on_duplicate_key_update(revision=day_changes.c.revision+1)
        else:
            stmt = sqlite.insert(day_changes).values(**values).on_conflict_do_update(
                index_elements=["platform_id","day"],set_={"revision":day_changes.c.revision+1})
        conn.execute(stmt)

def stream_state(conn,pid,stream):
    row = conn.execute(sa.select(progress).where(progress.c.platform_id==pid,progress.c.stream==stream)).mappings().first()
    return dict(row) if row else {"platform_id":pid,"stream":stream,"cursor":0,"watermark":None}

def record_state(conn,pid,stream,status,error=None):
    row = stream_state(conn,pid,stream)
    row.update(status=status,error=error,updated_at=now())
    upsert(conn,progress,[row])
    return row

def ingest_stream(pg, pid, lease, stream, base, day, batch_size, max_batches):
    with engine.begin() as conn:
        heartbeat(conn,pid,lease)
        row = record_state(conn,pid,stream,"running" if base else "unavailable")
    if base is None:
        return 0
    params = []
    if day:
        where = " WHERE u.created_at >= %s AND u.created_at < %s"
        params.extend(bounds(day))
    else:
        where = " WHERE u.id > %s"
        params.append(row["cursor"])
    query = base+where+" ORDER BY u.id"
    if not day:
        query += " LIMIT %s"
        params.append(max_batches*batch_size)
    processed = 0
    with pg.cursor(name=f"hg_{stream}",row_factory=dict_row) as cursor:
        cursor.execute(query,params)
        while batch := cursor.fetchmany(batch_size):
            batch = prepare_rows(batch,pid,stream)
            with engine.begin() as conn:
                heartbeat(conn,pid,lease)
                upsert(conn,usage if stream=="usage" else audit_events,batch)
                if stream=="usage":
                    change_days(conn,pid,{r["at"].date() for r in batch})
                if not day:
                    row["cursor"]=batch[-1]["source_id"]
                    row["watermark"]=max([r["at"] for r in batch]+([row["watermark"]] if row["watermark"] else []))
                    row["updated_at"]=now()
                    upsert(conn,progress,[row])
            processed+=len(batch)
    with engine.begin() as conn:
        heartbeat(conn,pid,lease)
        record_state(conn,pid,stream,"idle")
    return processed

def day_totals(pg, pid, day, schema):
    start,end=bounds(day)
    result=pg.execute(f"""SELECT count(*) AS requests, coalesce(sum({TOKEN_SQL}),0) AS tokens,
       coalesce(sum(u.actual_cost),0) AS cost FROM public.usage_logs u
       WHERE u.created_at >= %s AND u.created_at < %s""",(start,end)).fetchone()
    source = dict(requests=int(result["requests"]),tokens=int(result["tokens"]),cost=Decimal(result["cost"]))
    audit_counts = {}
    for label, table in (("audit_jobs","prompt_audit_jobs"),("audit_events","prompt_audit_events")):
        audit_counts[label] = pg.execute(
            f"SELECT count(*) AS n FROM public.{table} WHERE created_at >= %s AND created_at < %s",
            (start,end)).fetchone()["n"] if "created_at" in schema.get(table,{}) else None
    low,high=start.replace(tzinfo=None),end.replace(tzinfo=None)
    with engine.begin() as conn:
        row=conn.execute(sa.select(sa.func.count().label("requests"),
            sa.func.coalesce(sa.func.sum(usage.c.tokens),0).label("tokens"),
            sa.func.coalesce(sa.func.sum(usage.c.cost),0).label("cost"))
            .where(usage.c.platform_id==pid,usage.c.at>=low,usage.c.at<high)).mappings().one()
        local = dict(requests=int(row["requests"]),tokens=int(row["tokens"]),cost=Decimal(row["cost"]))
        events = conn.scalar(sa.select(sa.func.count()).select_from(audit_events).where(
            audit_events.c.platform_id==pid,audit_events.c.at>=low,audit_events.c.at<high))
        matched=source==local
        upsert(conn,source_days,[dict(platform_id=pid,day=day,checked_at=now(),**source,matched=matched,
                                      local_events=events,**audit_counts)])
    return {"platform_id":pid,"day":day.isoformat(),"matched":matched,
            "source":{**source,"cost":str(source["cost"])},"local":{**local,"cost":str(local["cost"])},
            **audit_counts,"local_events":events}

def reconcile(pid,day):
    with open_source(get_platform(pid)) as pg:
        return day_totals(pg,pid,day,inspect_source(pg))

def collect(pid,day:date|None=None,batch_size=BATCH_SIZE,max_batches=1):
    if not 1<=batch_size<=10000 or not 1<=max_batches<=200:
        raise SourceError("批大小或批数超出允许范围",422)
    platform,token=acquire(pid)
    stream="usage"
    try:
        with open_source(platform) as pg:
            schema=inspect_source(pg)
            refresh_dimensions(pg,pid,token)
            counts={}
            for stream,base in (("usage",usage_select(schema)),("audit",audit_select(schema))):
                counts[stream]=ingest_stream(pg,pid,token,stream,base,day,batch_size,max_batches)
            stream=prompt_extract.STREAM
            counts[stream]=prompt_extract.ingest(pg,pid,token,schema,day=day,
                                                 batch_size=batch_size,max_batches=None if day else max_batches)
            if day:
                counts["reconciliation"]=day_totals(pg,pid,day,schema)
            return {"platform_id":pid,"day":day.isoformat() if day else None,**counts}
    except Exception as exc:
        note=str(exc) if isinstance(exc,SourceError) else "采集写入失败，请检查应用数据库并重试"
        with engine.begin() as conn:
            active=conn.scalar(sa.select(platforms.c.lease_token).where(platforms.c.id==pid).with_for_update())
            if active==token:
                record_state(conn,pid,stream,"failed",note)
        if isinstance(exc,SourceError):
            raise
        raise SourceError(note,500) from exc
    finally:
        with engine.begin() as conn:
            conn.execute(platforms.update().where(platforms.c.id==pid,platforms.c.lease_token==token).values(
                lease_token=None,lease_until=None))
