"""PostgreSQL extraction of the user-defined Codex prefix, stored by source event.

Run `python -m hg.prompt_extract PLATFORM` to backfill only this stream.
Every batch commits the fact replacement and resume cursor together.
"""
from __future__ import annotations

import argparse
from datetime import timezone
import hashlib
import json
import sys

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from .db import metadata, secret_box

SEPARATOR = "\n\nYou are Codex"
EXCLUDED = (r"^(you are|# overview|<in-app-browser-context|## memory writing agent|"
            r"analyze this rollout|\.inspect|this block is automatically)")
STREAM = "sql_prompts"
RULE_VERSION = "codex-prefix-1"


class EncryptedPrompt(sa.TypeDecorator):
    """Public SQLAlchemy value is the exact extracted text; storage is authenticated ciphertext."""
    impl = sa.Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return dialect.type_descriptor(mysql.MEDIUMTEXT() if dialect.name == "mysql" else sa.Text())

    def process_bind_param(self, value, dialect):
        return None if value is None else secret_box.encrypt(value.encode("utf-8")).decode("ascii")

    def process_result_value(self, value, dialect):
        return None if value is None else secret_box.decrypt(value.encode("ascii")).decode("utf-8")


sql_prompts = sa.Table("hg_sql_prompts", metadata,
    sa.Column("platform_id", sa.String(64), primary_key=True),
    sa.Column("source_id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("user_id", sa.BigInteger), sa.Column("key_id", sa.BigInteger),
    sa.Column("username", sa.String(255)), sa.Column("api_key_name", sa.String(255)),
    sa.Column("at", sa.DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql"), nullable=False),
    sa.Column("text", EncryptedPrompt(), nullable=False), sa.Column("digest", sa.String(64), nullable=False),
    sa.Index("ix_hgsp_key_at","platform_id","key_id","at"),
    sa.Index("ix_hgsp_user_at","platform_id","user_id","at"),
    sa.Index("ix_hgsp_at","at"), sa.Index("ix_hgsp_digest","digest"))
scopes = sa.Table("hg_sql_prompt_scopes", metadata,
    sa.Column("platform_id", sa.String(64), primary_key=True),
    sa.Column("signature", sa.String(64), nullable=False))

targets = sa.Table("hg_sql_prompt_targets", metadata,
    sa.Column("platform_id", sa.String(64), primary_key=True),
    sa.Column("selector", sa.String(64), primary_key=True),
    sa.Column("username", sa.String(255), nullable=False),
    sa.Column("api_key_name", sa.String(255), nullable=False))

REQUIRED = {"id","user_id","api_key_id","username_snapshot","api_key_name_snapshot","created_at","full_prompt"}


def available(schema):
    return REQUIRED.issubset(schema.get("prompt_audit_events", {}))


def scope(conn, pid):
    from .identity import bindings, employees
    b = bindings
    pairs = list(conn.execute(sa.select(b.c.kind,b.c.source_id)
        .join(employees,employees.c.emp_no == b.c.emp_no)
        .where(b.c.platform_id == pid).order_by(b.c.kind,b.c.source_id)))
    users = [identity for kind,identity in pairs if kind == "account"]
    keys = [identity for kind,identity in pairs if kind == "key"]
    selected = [(r.username,r.api_key_name) for r in conn.execute(sa.select(
        targets.c.username,targets.c.api_key_name).where(targets.c.platform_id==pid)
        .order_by(targets.c.selector))]
    signature = hashlib.sha256(json.dumps([RULE_VERSION,users,keys,selected]).encode()).hexdigest()
    return signature, users, keys, selected


def discover_targets(pg, predicate="TRUE"):
    """Discover recent snapshot pairs without a blocking source-table DISTINCT."""
    rows = list(pg.execute(f"""
        SELECT username_snapshot, api_key_name_snapshot
          FROM public.prompt_audit_events
         WHERE {predicate}
           AND full_prompt <> ''
           AND POSITION(%(sep)s IN full_prompt) > 0
           AND NULLIF(BTRIM(username_snapshot), '') IS NOT NULL
           AND NULLIF(BTRIM(api_key_name_snapshot), '') IS NOT NULL
         ORDER BY id DESC
         LIMIT 5000
    """, {"sep": SEPARATOR}))
    pairs = {(row["username_snapshot"], row["api_key_name_snapshot"]) for row in rows}
    return sorted(pairs)


def prepare_progress(conn,pid,token):
    from . import source as s
    from .prompt_results import results
    s.heartbeat(conn,pid,token)
    signature,users,keys,selected = scope(conn,pid)
    saved = conn.scalar(sa.select(scopes.c.signature).where(scopes.c.platform_id == pid))
    state = s.stream_state(conn,pid,STREAM)
    if saved != signature:
        # Revocations take effect before repopulation; never let previously selected
        # labels remain by accident after same-ID renames or a narrower scope.
        conn.execute(sql_prompts.delete().where(sql_prompts.c.platform_id == pid))
        if results.name in sa.inspect(conn).get_table_names():
            conn.execute(results.delete().where(results.c.platform_id == pid))
        s.upsert(conn,scopes,[{"platform_id":pid,"signature":signature}])
        state.update(cursor=0,watermark=None)
    state.update(status="running",error=None,updated_at=s.now())
    s.upsert(conn,s.progress,[state])
    return state,users,keys,selected


def extracted_query(predicate):
    """Only the eligible prefix leaves PostgreSQL; the original transcript stays on the source."""
    return f"""
      SELECT id AS source_id, user_id, api_key_id AS key_id,
             username_snapshot AS username, api_key_name_snapshot AS api_key_name, created_at AS at,
             user_prompt AS text
        FROM (SELECT e.id,e.user_id,e.api_key_id,e.username_snapshot,e.api_key_name_snapshot,e.created_at,
                     NULLIF(BTRIM(SPLIT_PART(e.full_prompt, %(sep)s, 1)), '') AS user_prompt
                FROM public.prompt_audit_events e
               WHERE {predicate}
                 AND EXISTS (SELECT 1 FROM unnest(%(selected_users)s::text[],%(selected_keys)s::text[])
                      AS chosen(username,key_name) WHERE chosen.username=e.username_snapshot
                      AND chosen.key_name=e.api_key_name_snapshot)
                 AND e.full_prompt <> '' AND POSITION(%(sep)s IN e.full_prompt) > 0
             ) extracted
       WHERE user_prompt !~* %(excluded)s ORDER BY id"""


def sync_range(pg,conn,pid,users,keys,selected,predicate,params,local_range):
    from .prompt_results import rebuild
    condition = (sql_prompts.c.platform_id == pid) & local_range
    # The entire range is replaced in one transaction, including rows that no
    # longer satisfy filters on a day replay.
    changed = set(conn.scalars(sa.select(sql_prompts.c.digest).distinct().where(condition)))
    conn.execute(sql_prompts.delete().where(condition))
    if not selected:
        rebuild(conn, pid, changed)
        return 0
    rows = []
    for record in pg.execute(extracted_query(predicate), {
        **params, "sep":SEPARATOR, "excluded":EXCLUDED, "users":users, "keys":keys,
        "selected_users":[name for name,_ in selected],"selected_keys":[key for _,key in selected]}):
        text = record["text"]
        rows.append({**record, "at":record["at"].astimezone(timezone.utc).replace(tzinfo=None),
                     "platform_id":pid, "digest":hashlib.sha256(text.encode("utf-8")).hexdigest()})
    if rows:
        conn.execute(sql_prompts.insert(),rows)
        changed.update(row["digest"] for row in rows)
    rebuild(conn, pid, changed)
    return len(rows)


def ingest(pg,pid,token,schema,*,day=None,batch_size=1000,max_batches=None):
    from . import source as s
    if not available(schema):
        with s.engine.begin() as conn:
            s.heartbeat(conn,pid,token)
            s.record_state(conn,pid,STREAM,"unavailable")
        return {"matched":0,"scanned":0,"supported":False}
    with s.engine.begin() as conn:
        state,users,keys,selected = prepare_progress(conn,pid,token)
        if not selected:
            discovered = discover_targets(pg)
            if discovered:
                rows = []
                for username, key_name in discovered:
                    selector = hashlib.sha256(json.dumps(
                        [username,key_name], ensure_ascii=False).encode()).hexdigest()
                    rows.append(dict(platform_id=pid, selector=selector,
                                     username=username, api_key_name=key_name))
                s.upsert(conn,targets,rows)
                state,users,keys,selected = prepare_progress(conn,pid,token)
            else:
                s.record_state(conn,pid,STREAM,"not_configured")
                return {"matched":0,"scanned":0,"supported":True,"targets":0}
    after = 0 if day else state["cursor"]
    batches = matched = scanned = 0
    params = {"n":min(batch_size,1000)}
    dates = ""
    if day:
        params["start"],params["end"] = s.bounds(day)
        dates = " AND e.created_at >= %(start)s AND e.created_at < %(end)s"
    while max_batches is None or batches < max_batches:
        params["after"] = after
        window = pg.execute(f"""
            SELECT max(id) AS last_id, max(created_at) AS water, count(*) AS scanned
              FROM (SELECT e.id,e.created_at FROM public.prompt_audit_events e
                     WHERE e.id > %(after)s {dates} ORDER BY e.id LIMIT %(n)s) w""",params).fetchone()
        until = window["last_id"]
        if until is None:
            break
        params["until"] = until
        local = (sql_prompts.c.source_id>after) & (sql_prompts.c.source_id<=until)
        if day:
            local &= (sql_prompts.c.at>=params["start"].replace(tzinfo=None)) & (sql_prompts.c.at<params["end"].replace(tzinfo=None))
        with s.engine.begin() as conn:
            s.heartbeat(conn,pid,token)
            matched += sync_range(pg,conn,pid,users,keys,selected,
                "e.id > %(after)s AND e.id <= %(until)s"+dates,params,local)
            if not day:
                water=window["water"].astimezone(timezone.utc).replace(tzinfo=None)
                state.update(cursor=until,watermark=max(water,state["watermark"] or water),updated_at=s.now())
                s.upsert(conn,s.progress,[state])
        batches += 1
        scanned += window["scanned"]
        after = until
    with s.engine.begin() as conn:
        s.heartbeat(conn,pid,token)
        s.record_state(conn,pid,STREAM,"idle")
    return {"matched":matched,"scanned":scanned,"cursor":after,"supported":True}


def backfill(pid, *, restart=False):
    from . import source as s
    platform,token = s.acquire(pid)
    try:
        if restart:
            with s.engine.begin() as conn:
                s.heartbeat(conn,pid,token)
                state = s.stream_state(conn,pid,STREAM)
                state.update(cursor=0,watermark=None)
                s.upsert(conn,s.progress,[state])
        with s.open_source(platform) as pg:
            return ingest(pg,pid,token,s.inspect_source(pg))
    except Exception:
        with s.engine.begin() as conn:
            if conn.scalar(sa.select(s.platforms.c.lease_token).where(s.platforms.c.id==pid).with_for_update())==token:
                s.record_state(conn,pid,STREAM,"failed","提问回填中断，可从已提交的游标继续")
        raise
    finally:
        with s.engine.begin() as conn:
            conn.execute(s.platforms.update().where(s.platforms.c.id==pid,s.platforms.c.lease_token==token)
                         .values(lease_token=None,lease_until=None))


def main():
    from . import source as s
    parser = argparse.ArgumentParser(description="只回填已绑定身份的 SQL 提问")
    parser.add_argument("platform")
    parser.add_argument("--include",nargs=2,action="append",default=[],metavar=("USERNAME","KEY_NAME"),
                        help="增加精确快照用户名和 Key 昵称组合")
    parser.add_argument("--exclude",nargs=2,action="append",default=[],metavar=("USERNAME","KEY_NAME"),
                        help="移除精确组合并重新同步范围")
    parser.add_argument("--restart",action="store_true",help="从第一个源审计 ID 重新核对")
    args = parser.parse_args()
    s.get_platform(args.platform)
    from .prompt_results import results
    metadata.create_all(s.engine,tables=[sql_prompts,scopes,targets,results])
    with s.engine.begin() as conn:
        for add,pairs in ((True,args.include),(False,args.exclude)):
            for username,key in pairs:
                if not 0<len(username)<=255 or not 0<len(key)<=255:
                    parser.error("快照用户名和 Key 昵称必须为1至255个字符")
                selector=hashlib.sha256(json.dumps([username,key],ensure_ascii=False).encode()).hexdigest()
                if add:
                    s.upsert(conn,targets,[dict(platform_id=args.platform,selector=selector,
                        username=username,api_key_name=key)])
                else:
                    conn.execute(targets.delete().where(targets.c.platform_id==args.platform,
                                                       targets.c.selector==selector))
    print(json.dumps(backfill(args.platform,restart=args.restart),ensure_ascii=False))


if __name__ == "__main__":
    # Import the canonical module once to avoid registering its tables twice
    # when .source is loaded by this CLI.
    sys.modules["hg.prompt_extract"]=sys.modules[__name__]
    main()

