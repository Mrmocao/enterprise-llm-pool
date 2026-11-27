import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import Table, Column, String, DateTime, Integer, select, delete, insert

from .db import metadata, engine, setup_mode

router = APIRouter()
users = Table("hg_users", metadata, Column("username", String(80), primary_key=True),
              Column("password_hash", String(220), nullable=False), Column("role", String(16), nullable=False),
              Column("studio", String(100), nullable=False, default=""))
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
        exists = c.execute(select(users.c.username).where(users.c.username == username)).first()
        if exists and not replace:
            return
        values = dict(password_hash=hash_password(password), role=role, studio=studio)
        if exists:
            c.execute(users.update().where(users.c.username == username).values(**values))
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
        valid = hmac.compare_digest(hash_password(data.password, stored.split(".")[0]), stored) and user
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
    if not valid:
        raise HTTPException(401,"账号或密码错误")
    response.set_cookie(COOKIE,token,max_age=43200,httponly=True,samesite="strict",secure=os.getenv("HG_SECURE_COOKIE")=="1")
    return {**{k:user[k] for k in ("username","role","studio")}, "setup":setup_mode}

def current_user(request: Request):
    token = request.cookies.get(COOKIE, "")
    with engine.connect() as c:
        row = c.execute(select(users.c.username,users.c.role,users.c.studio).join(sessions, sessions.c.username==users.c.username)
                        .where(sessions.c.digest==token_digest(token),sessions.c.expires>now())).mappings().first()
    if not row:
        raise HTTPException(401,"请先登录")
    return dict(row)

def admin(user=Depends(current_user)):
    if user["role"] != "admin":
        raise HTTPException(403,"仅管理员可操作")
    return user

@router.get("/api/me")
def me(user=Depends(current_user)):
    return {**user, "setup":setup_mode}

@router.post("/api/logout")
def logout(request: Request,response: Response):
    with engine.begin() as c:
        c.execute(delete(sessions).where(sessions.c.digest==token_digest(request.cookies.get(COOKIE,""))))
    response.delete_cookie(COOKIE)
    return {"ok":True}

