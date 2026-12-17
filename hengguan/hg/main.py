import os
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
import httpx
import sqlalchemy as sa
from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from . import analytics, auth, identity, source_api, ops_api, trends, period_audit, llm_settings
from .db import engine, metadata, ROOT, setup_mode
from . import database_api, updates, audit_records, account_pool
from .prompt_results import backfill_local
from .recent_indexes import ensure_indexes
from .moderation import moderate, connection_info, guard_models, guard_chat, guard_key, GUARD_MODEL, API_KEY

migrations = sa.Table("hg_migrations", metadata,sa.Column("version",sa.Integer,primary_key=True),
                      sa.Column("applied",sa.DateTime,nullable=False))

def migrate():
    from .source import upsert, progress
    metadata.create_all(engine)
    with engine.begin() as c:
        if not c.execute(sa.select(migrations.c.version).where(migrations.c.version==1)).first():
            upsert(c,migrations,[dict(version=1,applied=auth.now())])
    with engine.begin() as c:
        if not c.scalar(sa.select(migrations.c.version).where(migrations.c.version==2)):
            if c.dialect.name=="mysql":
                lock="hg-index-"+engine.url.database[:50]
                if not c.scalar(sa.text("SELECT GET_LOCK(:key, 600)"),{"key":lock}):
                    raise RuntimeError("员工用量索引升级正在运行")
            try:
                ensure_indexes(c)
                upsert(c,migrations,[dict(version=2,applied=auth.now())])
            finally:
                if c.dialect.name=="mysql":
                    c.execute(sa.text("SELECT RELEASE_LOCK(:key)"),{"key":lock})
    with engine.begin() as c:
        if c.dialect.name == "sqlite":
            c.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            c.execute(sa.select(migrations.c.version).where(migrations.c.version == 1).with_for_update()).one()
        if not c.scalar(sa.select(migrations.c.version).where(migrations.c.version==3)):
            backfill_local(c)
            upsert(c,migrations,[dict(version=3,applied=auth.now())])
        auth.bootstrap_admin(c)
    duration_added = False
    with engine.begin() as c:
        if not c.scalar(sa.select(migrations.c.version).where(migrations.c.version == 5)):
            columns = {column["name"] for column in sa.inspect(c).get_columns("hg_usage")}
            if "duration_ms" not in columns:
                c.exec_driver_sql("ALTER TABLE hg_usage ADD COLUMN duration_ms BIGINT NULL")
                duration_added = True
            upsert(c, migrations, [dict(version=5, applied=auth.now())])
    model_added = False
    with engine.begin() as c:
        if not c.scalar(sa.select(migrations.c.version).where(migrations.c.version == 6)):
            columns = {column["name"] for column in sa.inspect(c).get_columns("hg_sql_prompts")}
            if "model" not in columns:
                c.exec_driver_sql("ALTER TABLE hg_sql_prompts ADD COLUMN model VARCHAR(255) NULL")
                model_added = True
            # Existing prompt rows were collected before model capture existed.
            # Rewind this stream so the next scheduled/source collection fills
            # the nullable model values from prompt_audit_events.model.
            c.execute(progress.update().where(progress.c.stream == "sql_prompts")
                      .values(cursor=0, watermark=None, status="idle"))
            upsert(c, migrations, [dict(version=6, applied=auth.now())])
    if model_added and engine.dialect.name == "mysql":
        from .schema_comments import synchronize
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            synchronize(c, metadata, apply=True)
    if duration_added and engine.dialect.name == "mysql":
        from .schema_comments import synchronize
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            synchronize(c, metadata, apply=True)
    if engine.dialect.name == "mysql":
        from .schema_comments import synchronize
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            if not c.scalar(sa.select(migrations.c.version).where(migrations.c.version == 4)):
                synchronize(c, metadata, apply=True)
                upsert(c, migrations, [dict(version=4, applied=auth.now())])

@asynccontextmanager
async def lifespan(_):
    if setup_mode:
        metadata.create_all(engine,tables=[auth.users,auth.menu_access,auth.sessions,auth.attempts])
        with engine.begin() as c:
            c.exec_driver_sql("BEGIN IMMEDIATE")
            auth.bootstrap_admin(c)
    else:
        migrate()
    yield

app=FastAPI(title="锦鲤AI中控台",version="4.7.2",lifespan=lifespan,docs_url=None,redoc_url=None)

@app.middleware("http")
async def response_policy(request, call_next):
    if setup_mode and request.url.path.startswith(("/api/", "/v1/", "/connection-info")) and request.url.path not in {
        "/api/login", "/api/logout", "/api/me", "/api/database", "/api/database/test", "/api/updates", "/api/updates/check", "/api/updates/install", "/api/updates/auto"
    }:
        return JSONResponse({"detail":"请先配置中控台数据库并重启服务"},status_code=503)
    # Browser mutations must originate at the authenticated dashboard. The external
    # moderation endpoint has its own bearer credential and no session dependency.
    if request.url.path.startswith("/api/") and request.method not in ("GET","HEAD","OPTIONS"):
        origin=request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail":"请求来源无效"},status_code=403)
    response=await call_next(request)
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["Referrer-Policy"]="same-origin"
    if request.url.path.startswith(("/api/","/v1/")):
        response.headers["Cache-Control"]="no-store"
    elif request.method in ("GET", "HEAD"):
        response.headers["Cache-Control"]="no-cache"
    return response

@app.exception_handler(RequestValidationError)
async def invalid_input(_, exc):
    # FastAPI's default validation output echoes submitted passwords.
    return JSONResponse(status_code=422,content={"detail":"参数无效："+"、".join(str(e["loc"][-1]) for e in exc.errors())})

for router in (auth.router,updates.router,database_api.router,identity.router,analytics.router,source_api.router,ops_api.router,trends.router,period_audit.router,llm_settings.router,audit_records.router,account_pool.router):
    app.include_router(router)

app.add_api_route("/v1/moderations",moderate,methods=["POST"])
app.add_api_route("/v1/models",guard_models,methods=["GET"])
app.add_api_route("/v1/chat/completions",guard_chat,methods=["POST"])
app.add_api_route("/connection-info",connection_info,methods=["GET"])

@app.get("/api/simulator")
def simulator_info(request: Request, _=Depends(auth.require_menu("simulator"))):
    base=os.getenv("SUB2_PUBLIC_BASE_URL") or str(request.base_url).rstrip("/")
    base=base.rstrip("/").removesuffix("/v1")
    key_name = "SUB2_GUARD_KEY" if "SUB2_GUARD_KEY" in os.environ else "SUB2_MOCK_KEY"
    return {"base_url":base,"endpoint":base+"/v1/chat/completions","model":GUARD_MODEL,
            "auth":f"填写部署配置中的 {key_name}" if guard_key() else "留空"}

@app.post("/api/simulator")
async def simulator(request: Request, guard: bool=False, _=Depends(auth.require_menu("simulator"))):
    # The default is the actual registered ASGI endpoint. An independently
    # deployed moderation service may instead be exercised over HTTP.
    endpoint=os.getenv("HG_SIMULATOR_BASE_URL","").rstrip("/").removesuffix("/v1")
    transport=None if endpoint else httpx.ASGITransport(app=app)
    started=time.monotonic()
    try:
        async with httpx.AsyncClient(transport=transport,base_url=endpoint or "http://internal",timeout=15) as client:
            path="/v1/chat/completions" if guard else "/v1/moderations"
            key = guard_key() if guard else API_KEY
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = "Bearer " + key
            resp=await client.post(path,content=request.stream(),headers=headers)
            try:
                body=resp.json()
            except ValueError:
                body={"error":"端点返回了非 JSON 响应"}
            return {"status":resp.status_code,"elapsed_ms":round((time.monotonic()-started)*1000),"body":body}
    except httpx.RequestError:
        raise HTTPException(502,"模拟端点不可达")

@app.get("/health")
def health():
    with auth.account_connection("health", auth.session_db) as c:
        c.execute(sa.select(1))
    return {"status":"setup" if setup_mode else "ok", "version":app.version,
            "instance":os.getenv("HG_INSTANCE_NAME") or "", "storage":engine.dialect.name}

app.mount("/",StaticFiles(directory=ROOT/"web",html=True),name="web")




