import hashlib
import hmac
import logging
import os
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Table, Column, String, DateTime, Integer, ForeignKey, create_engine, select, delete, insert
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.exc import DBAPIError, IntegrityError, TimeoutError as PoolTimeout

from .db import metadata, engine, setup_mode, json_field

router = APIRouter()
users = Table("hg_users", metadata, Column("username", String(80), primary_key=True),
              Column("password_hash", String(220), nullable=False), Column("role", String(16), nullable=False),
              Column("studio", String(100), nullable=False, default=""))
menu_access = Table("hg_user_menus", metadata,
                    Column("username", String(80), ForeignKey(users.c.username), primary_key=True),
                    Column("menus", json_field, nullable=False))
VIEWER_MENUS = ("overview", "usage", "monthly", "users", "audit", "alerts", "reports")
MEMBER_MENUS = (*VIEWER_MENUS, "accountPool", "platforms", "roster", "simulator", "rules",
                "database", "settings", "updates")
ALL_MENUS = (*MEMBER_MENUS, "consoleUsers")
sessions = Table("hg_sessions", metadata, Column("digest", String(64), primary_key=True),
                 Column("username", String(80), nullable=False, index=True), Column("expires", DateTime, nullable=False))
attempts = Table("hg_login_attempts", metadata, Column("bucket", String(64), primary_key=True), Column("until", DateTime, nullable=False),
                 Column("failures", Integer, nullable=False))
# Cookies are scoped to the hostname, even when two consoles use different ports.
COOKIE = os.getenv("HG_SESSION_COOKIE_NAME") or "hg_session"

def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)

def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**15, r=8, p=1, maxmem=64*1024**2)
    return salt + "." + digest.hex()

def validate_password(password):
    if not 12 <= len(password) <= 1024:
        raise ValueError("密码长度应为 12 到 1024 个字符")


def password_matches(password, stored):
    return hmac.compare_digest(hash_password(password, stored.split(".")[0]), stored)


def effective_menus(role, saved):
    if role == "admin":
        return list(ALL_MENUS)
    allowed = {"viewer": VIEWER_MENUS, "member": MEMBER_MENUS}.get(role, ())
    if saved is None:
        return list(VIEWER_MENUS) if role == "viewer" else []
    return [menu for menu in allowed if menu in saved]


def user_query():
    return select(users.c.username, users.c.role, users.c.studio, menu_access.c.menus).select_from(
        users.outerjoin(menu_access, users.c.username == menu_access.c.username))


def public_user(row):
    return dict(username=row["username"], role=row["role"], studio=row["studio"],
                menus=effective_menus(row["role"], row["menus"]))


def bootstrap_admin(conn):
    if conn.scalar(select(users.c.username).limit(1)) is not None:
        return
    password = os.getenv("HG_ADMIN_PASSWORD", "")
    if not password and not setup_mode:
        return
    validate_password(password)
    username = os.getenv("HG_ADMIN_USERNAME") or "admin"
    conn.execute(users.insert().values(username=username, password_hash=hash_password(password),
                                       role="admin", studio=""))


def rotate_password(username, password):
    validate_password(password)
    with engine.begin() as conn:
        updated = conn.execute(users.update().where(users.c.username == username)
                               .values(password_hash=hash_password(password)))
        if not updated.rowcount:
            raise ValueError("当前数据库中没有这个账号")
        conn.execute(delete(sessions).where(sessions.c.username == username))


def save_user(username, password, role, studio="", replace=False):
    validate_password(password)
    if not username or role not in ("admin", "viewer") or (role == "viewer" and not studio):
        raise ValueError("账号参数无效，密码至少 12 字符，查看者需指定工作室")
    with engine.begin() as c:
        old_role = c.scalar(select(users.c.role).where(users.c.username == username).with_for_update())
        if old_role and not replace:
            return
        values = dict(password_hash=hash_password(password), role=role, studio=studio)
        if old_role:
            c.execute(users.update().where(users.c.username == username).values(**values))
            if old_role != role:
                c.execute(delete(menu_access).where(menu_access.c.username == username))
            c.execute(delete(sessions).where(sessions.c.username == username))
        else:
            c.execute(insert(users).values(username=username, **values))

class Login(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=1024)

def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()

def account_pool(size):
    if engine.dialect.name != "mysql":
        return engine
    # Limit each wait at the driver/server. A browser timeout alone leaves the
    # handler, its connection and possibly an open transaction waiting.
    return create_engine(engine.url, pool_size=size, max_overflow=0, pool_timeout=2,
                         pool_recycle=900, pool_pre_ping=True, hide_parameters=True,
                         isolation_level="READ COMMITTED",
                         connect_args={"connect_timeout": 3, "read_timeout": 8, "write_timeout": 5,
                                       "init_command": "SET SESSION innodb_lock_wait_timeout=3, lock_wait_timeout=3"})


# A stalled account edit must not consume the connections used for login or session checks.
session_db = account_pool(5)
management_db = account_pool(2)


@contextmanager
def account_connection(action, database, *, write=False):
    committing = False
    try:
        with database.connect() as conn:
            if write:
                with conn.begin():
                    yield conn
                    committing = True
            else:
                yield conn
    except PoolTimeout as exc:
        raise HTTPException(503, "账号服务繁忙，请稍后重试") from exc
    except DBAPIError as exc:
        code = exc.orig.args[0] if exc.orig.args else None
        if database.dialect.name != "mysql" or isinstance(exc, IntegrityError):
            raise
        logging.getLogger(__name__).warning("Account database error during %s (code %s, committing=%s)",
                                            action, code if isinstance(code, int) else None, committing)
        if committing:
            message = ("未收到创建结果，请恢复连接后刷新用户列表核对用户名" if action == "create_user"
                       else "未收到提交确认，请恢复连接后核对操作结果")
        elif code in (1205, 1213):
            message = "数据库锁等待超时或发生死锁，本次操作已取消，请稍后重试"
        elif code in (1021, 1114):
            message = "数据库存储空间不足，请联系运维检查"
        elif exc.connection_invalidated or code in (1040, 2002, 2003, 2006, 2013):
            message = "暂时无法连接账号数据库，请稍后重试"
        else:
            raise
        raise HTTPException(503, message) from exc


@router.post("/api/login")
def login(data: Login, response: Response, request: Request):
    bucket = token_digest((request.client.host if request.client else "") + ":" + data.username)
    with account_connection("login", session_db, write=True) as c:
        t = now()
        if c.dialect.name == "mysql":
            # Serialize the first attempts for a new bucket as well as later ones.
            stmt = mysql_insert(attempts).values(bucket=bucket, until=t, failures=0)
            c.execute(stmt.on_duplicate_key_update(bucket=stmt.inserted.bucket))
        row = c.execute(select(attempts).where(attempts.c.bucket == bucket).with_for_update()).mappings().first()
        if row and row["until"] > t and row["failures"] >= 8:
            raise HTTPException(429, "登录尝试过多，十分钟后重试")
        # Share the account lock with readers; password changes must still serialize
        # with session issuance so rotation can revoke every old-password session.
        user = c.execute(select(users).where(users.c.username == data.username)
                         .with_for_update(read=True)).mappings().first()
        stored = user["password_hash"] if user else "0"*32 + "." + "0"*128
        valid = password_matches(data.password, stored) and user
        if not valid:
            if row:
                count = row["failures"] + 1 if row["until"] > t else 1
                c.execute(attempts.update().where(attempts.c.bucket == bucket).values(failures=count, until=t+timedelta(minutes=10)))
            else:
                c.execute(attempts.insert().values(bucket=bucket, failures=1, until=t+timedelta(minutes=10)))
        else:
            c.execute(delete(attempts).where(attempts.c.bucket == bucket))
            token = secrets.token_urlsafe(40)
            c.execute(sessions.insert().values(digest=token_digest(token),username=user["username"],expires=t+timedelta(hours=12)))
            profile = public_user(c.execute(user_query().where(users.c.username == user["username"])).mappings().one())
    if not valid:
        raise HTTPException(401,"账号或密码错误")
    response.set_cookie(COOKIE,token,max_age=43200,httponly=True,samesite="strict",secure=os.getenv("HG_SECURE_COOKIE")=="1")
    return {**profile, "setup":setup_mode}

def cleanup_expired_auth():
    cutoff = now()
    for table, key, expiry in ((attempts, attempts.c.bucket, attempts.c.until),
                               (sessions, sessions.c.digest, sessions.c.expires)):
        with account_connection("cleanup", management_db, write=True) as conn:
            expired = conn.scalars(select(key).where(expiry < cutoff).limit(1000)).all()
            if expired:
                conn.execute(delete(table).where(key.in_(expired), expiry < cutoff))


def current_user(request: Request):
    token = request.cookies.get(COOKIE, "")
    if not token:
        raise HTTPException(401, "请先登录")
    with account_connection("current_user", session_db) as c:
        row = c.execute(user_query().join(sessions, sessions.c.username==users.c.username)
                        .where(sessions.c.digest==token_digest(token),sessions.c.expires>now())).mappings().first()
    if not row:
        raise HTTPException(401,"请先登录")
    return public_user(row)


def check_menus(user, *menus):
    allowed = effective_menus(user["role"], user.get("menus"))
    if any(menu not in allowed for menu in menus):
        raise HTTPException(403, "没有此菜单的访问权限")


def require_menu(*menus, legacy_readonly=False):
    """Shared endpoints may serve any of the listed menus."""
    def authorize(user=Depends(current_user)):
        allowed = effective_menus(user["role"], user.get("menus"))
        if not any(menu in allowed for menu in menus):
            raise HTTPException(403, "没有此菜单的访问权限")
        if legacy_readonly and user["role"] == "viewer":
            raise HTTPException(403, "工作室查看者仅可查看授权数据")
        return user
    return authorize

def admin(user=Depends(current_user)):
    if user["role"] != "admin":
        raise HTTPException(403,"仅管理员可操作")
    return user


class MenuSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=80)
    menus: list[str] = Field(max_length=len(MEMBER_MENUS))


class NewUser(MenuSelection):
    role: Literal["member", "viewer", "admin"] = "member"
    studio: str = Field(default="", max_length=100)
    password: str = Field(min_length=12, max_length=1024)


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=12, max_length=1024)


def validate_menus(role, menus):
    allowed = VIEWER_MENUS if role == "viewer" else MEMBER_MENUS
    if not set(menus).issubset(allowed):
        raise HTTPException(422, "包含不可分配的菜单")
    return [menu for menu in allowed if menu in menus]


@router.get("/api/consoleUsers")
def list_users(_=Depends(admin)):
    with account_connection("list_users", management_db) as conn:
        rows = conn.execute(user_query().order_by(users.c.username)).mappings()
        return {"users": [public_user(row) for row in rows], "assignable": MEMBER_MENUS,
                "viewer_menus": VIEWER_MENUS}


@router.post("/api/consoleUsers", status_code=201)
def create_user(data: NewUser, _=Depends(admin)):
    username = data.username.strip()
    if not username or not username.isprintable():
        raise HTTPException(422, "请输入有效用户名")
    studio = data.studio.strip()
    if data.role == "viewer" and not studio:
        raise HTTPException(422, "工作室查看者必须指定工作室")
    if data.role != "viewer":
        studio = ""
    menus = validate_menus(data.role, data.menus)
    password_hash = hash_password(data.password)
    try:
        with account_connection("create_user", management_db, write=True) as conn:
            conn.execute(users.insert().values(username=username, role=data.role, studio=studio,
                                               password_hash=password_hash))
            if data.role in ("member", "viewer"):
                conn.execute(menu_access.insert().values(username=username, menus=menus))
    except IntegrityError as exc:
        code = exc.orig.args[0] if getattr(exc.orig, "args", ()) else None
        if management_db.dialect.name == "mysql" and code != 1062:
            raise
        raise HTTPException(409, "用户名已存在") from exc
    return {"username": username}


@router.put("/api/consoleUsers/menus")
def edit_menus(data: MenuSelection, _=Depends(admin)):
    with account_connection("edit_menus", management_db, write=True) as conn:
        role = conn.scalar(select(users.c.role).where(users.c.username == data.username).with_for_update())
        if role is None:
            raise HTTPException(404, "用户不存在")
        if role == "admin":
            raise HTTPException(422, "管理员拥有全部菜单权限")
        menus = validate_menus(role, data.menus)
        conn.execute(delete(menu_access).where(menu_access.c.username == data.username))
        conn.execute(menu_access.insert().values(username=data.username, menus=menus))
        conn.execute(delete(sessions).where(sessions.c.username == data.username))
    return {"menus": menus}


@router.put("/api/me/password")
def change_password(data: PasswordChange, response: Response, user=Depends(current_user)):
    account = users.c.username == user["username"]
    with account_connection("change_password", management_db, write=True) as conn:
        stored = conn.scalar(select(users.c.password_hash).where(account).with_for_update())
        if not stored or not password_matches(data.current_password, stored):
            raise HTTPException(400, "当前密码错误")
        if data.current_password == data.new_password:
            raise HTTPException(422, "新密码须与当前密码不同")
        changed = conn.execute(users.update().where(account, users.c.password_hash == stored)
                               .values(password_hash=hash_password(data.new_password)))
        if not changed.rowcount:
            raise HTTPException(409, "密码已更新，请重新登录")
        conn.execute(delete(sessions).where(sessions.c.username == user["username"]))
    response.delete_cookie(COOKIE)
    return {"ok": True}

@router.get("/api/me")
def me(user=Depends(current_user)):
    return {**user, "setup":setup_mode}

@router.post("/api/logout")
def logout(request: Request,response: Response):
    with account_connection("logout", session_db, write=True) as c:
        c.execute(delete(sessions).where(sessions.c.digest==token_digest(request.cookies.get(COOKIE,""))))
    response.delete_cookie(COOKIE)
    return {"ok":True}

