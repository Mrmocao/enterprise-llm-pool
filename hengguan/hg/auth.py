import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Table, Column, String, DateTime, Integer, ForeignKey, select, delete, insert
from sqlalchemy.exc import IntegrityError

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

@router.post("/api/login")
def login(data: Login, response: Response, request: Request):
    bucket = token_digest((request.client.host if request.client else "") + ":" + data.username)
    with engine.begin() as c:
        t = now()
        row = c.execute(select(attempts).where(attempts.c.bucket == bucket).with_for_update()).mappings().first()
        if row and row["until"] > t and row["failures"] >= 8:
            raise HTTPException(429, "登录尝试过多，十分钟后重试")
        user = c.execute(select(users).where(users.c.username == data.username).with_for_update()).mappings().first()
        stored = user["password_hash"] if user else "0"*32 + "." + "0"*128
        valid = password_matches(data.password, stored) and user
        if not valid:
            if row:
                count = row["failures"] + 1 if row["until"] > t else 1
                c.execute(attempts.update().where(attempts.c.bucket == bucket).values(failures=count, until=t+timedelta(minutes=10)))
            else:
                c.execute(attempts.insert().values(bucket=bucket, failures=1, until=t+timedelta(minutes=10)))
        else:
            c.execute(delete(attempts).where((attempts.c.bucket == bucket) | (attempts.c.until < t)))
            c.execute(delete(sessions).where(sessions.c.expires < t))
            token = secrets.token_urlsafe(40)
            c.execute(sessions.insert().values(digest=token_digest(token),username=user["username"],expires=t+timedelta(hours=12)))
            profile = public_user(c.execute(user_query().where(users.c.username == user["username"])).mappings().one())
    if not valid:
        raise HTTPException(401,"账号或密码错误")
    response.set_cookie(COOKIE,token,max_age=43200,httponly=True,samesite="strict",secure=os.getenv("HG_SECURE_COOKIE")=="1")
    return {**profile, "setup":setup_mode}

def current_user(request: Request):
    token = request.cookies.get(COOKIE, "")
    with engine.connect() as c:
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
    role: Literal["member", "admin"] = "member"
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
    with engine.connect() as conn:
        rows = conn.execute(user_query().order_by(users.c.username)).mappings()
        return {"users": [public_user(row) for row in rows], "assignable": MEMBER_MENUS,
                "viewer_menus": VIEWER_MENUS}


@router.post("/api/consoleUsers", status_code=201)
def create_user(data: NewUser, _=Depends(admin)):
    username = data.username.strip()
    if not username or not username.isprintable():
        raise HTTPException(422, "请输入有效用户名")
    menus = validate_menus(data.role, data.menus)
    try:
        with engine.begin() as conn:
            conn.execute(users.insert().values(username=username, role=data.role, studio="",
                                               password_hash=hash_password(data.password)))
            if data.role == "member":
                conn.execute(menu_access.insert().values(username=username, menus=menus))
    except IntegrityError as exc:
        raise HTTPException(409, "用户名已存在") from exc
    return {"username": username}


@router.put("/api/consoleUsers/menus")
def edit_menus(data: MenuSelection, _=Depends(admin)):
    with engine.begin() as conn:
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
    with engine.begin() as conn:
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
    with engine.begin() as c:
        c.execute(delete(sessions).where(sessions.c.digest==token_digest(request.cookies.get(COOKIE,""))))
    response.delete_cookie(COOKIE)
    return {"ok":True}

