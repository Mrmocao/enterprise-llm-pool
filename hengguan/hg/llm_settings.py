"""Administrator-managed model connection, schedules and summary skill."""
import hashlib
import os
import time
from datetime import datetime

import httpx
import sqlalchemy as sa
import yaml
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from . import ops
from .auth import require_menu
from .db import ROOT, engine, secret_box
from .source import upsert

router = APIRouter(prefix="/api/settings/llm")
CONNECTION, PROMPT = 2, 3
SKILL_PATH = "skills/employee-work-summary/SKILL.md"


class ModelSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    base_url: str = Field(max_length=1024)
    model: str = Field(max_length=150)
    api_key: SecretStr | None = Field(default=None, max_length=4096)
    timeout: int = Field(ge=5, le=300)
    max_chars: int = Field(ge=1024, le=100000)
    weekly_enabled: bool
    monthly_enabled: bool

    @field_validator("base_url")
    @classmethod
    def valid_base(cls, value):
        if not value:
            return value
        try:
            url = httpx.URL(value)
        except httpx.InvalidURL as exc:
            raise ValueError("服务地址无效") from exc
        if (url.scheme not in ("http", "https") or not url.host or url.userinfo
                or "?" in value or "#" in value or "\\" in value or any(ch.isspace() for ch in value)):
            raise ValueError("请填写 HTTP(S) 服务地址，凭据请填写在 API Key 字段")
        return str(url).rstrip("/")


class SkillChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    previous_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    text: str | None = Field(max_length=16000)

    @field_validator("text")
    @classmethod
    def validate_skill(cls, value):
        if value is None:
            return None
        text = value.replace("\r\n", "\n").strip()
        sections = text.split("\n---\n", 1)
        if not text.startswith("---\n") or len(sections) != 2 or not sections[1].strip():
            raise ValueError("请保留 Skill 文件头和提示词正文")
        try:
            header = yaml.safe_load(sections[0][4:])
        except yaml.YAMLError as exc:
            raise ValueError("Skill 文件头格式无效") from exc
        if (not isinstance(header, dict) or header.get("name") != "employee-work-summary"
                or not isinstance(header.get("description"), str) or not header["description"].strip()):
            raise ValueError("Skill 文件头需要有效的 name 和 description")
        return text + "\n"


def read_value(conn, row_id, lock=False):
    table = ops.settings_table
    query = sa.select(table.c.value).where(table.c.id == row_id)
    if lock:
        # Establish even a previously absent singleton before locking its value.
        upsert(conn, table, [dict(id=row_id, value={})], updates=[])
        query = query.with_for_update()
    return conn.scalar(query) or {}


def runtime(conn=None):
    if conn is None:
        with engine.connect() as c:
            return runtime(c)
    saved = read_value(conn, CONNECTION)
    custom = read_value(conn, PROMPT).get("text")
    skill = custom if custom is not None else (ROOT / SKILL_PATH).read_text(encoding="utf-8")
    env_base = os.getenv("HG_LLM_BASE_URL", "").strip().rstrip("/")
    key = os.getenv("HG_LLM_API_KEY", "")
    if saved:
        key = secret_box.decrypt(saved["key_cipher"].encode()).decode() if saved.get("key_cipher") else ""
    return dict(
        base_url=saved.get("base_url", env_base), model=saved.get("model", os.getenv("HG_LLM_MODEL", "")),
        api_key=SecretStr(key), timeout=saved.get("timeout", int(float(os.getenv("HG_LLM_TIMEOUT") or 60))),
        max_chars=saved.get("max_chars", int(os.getenv("HG_LLM_MAX_CHARS") or 80000)),
        weekly_enabled=saved.get("weekly_enabled", False), monthly_enabled=saved.get("monthly_enabled", False),
        weekly_since=saved.get("weekly_since"), monthly_since=saved.get("monthly_since"),
        skill_path=SKILL_PATH, skill_text=skill, skill_custom=custom is not None,
        skill_hash=hashlib.sha256(skill.encode()).hexdigest())


def public(config):
    return {k: v for k, v in config.items() if k != "api_key"} | {"has_key": bool(config["api_key"])}


def proposed(config, data):
    same = data.base_url == config["base_url"]
    key = (data.api_key.get_secret_value().strip() if data.api_key else "") or (
        config["api_key"].get_secret_value() if same else "")
    if key and (not key.isascii() or any(ord(ch) < 33 or ord(ch) == 127 for ch in key)):
        raise HTTPException(422, "API Key 含有无效字符")
    if (data.weekly_enabled or data.monthly_enabled) and not (data.base_url and data.model):
        raise HTTPException(422, "启用定时总结前请填写服务地址和模型名")
    return config | data.model_dump(exclude={"api_key"}) | {"api_key": SecretStr(key)}


@router.get("")
def get_config(_=Depends(require_menu("settings"))):
    return public(runtime())


@router.put("")
def save(data: ModelSettings, _=Depends(require_menu("settings"))):
    with engine.begin() as c:
        read_value(c, CONNECTION, lock=True)
        current = runtime(c)
        config = proposed(current, data)
        row = data.model_dump(exclude={"api_key"})
        key = config["api_key"].get_secret_value()
        row["key_cipher"] = secret_box.encrypt(key.encode()).decode() if key else ""
        for period in ("weekly", "monthly"):
            since = period + "_since"
            config[since] = (current[since] or datetime.now(ops.LOCAL).date().isoformat()) if row[period + "_enabled"] else None
            row[since] = config[since]
        upsert(c, ops.settings_table, [dict(id=CONNECTION, value=row)])
    return public(config)


@router.put("/skill")
def save_skill(data: SkillChange, _=Depends(require_menu("settings"))):
    with engine.begin() as c:
        read_value(c, PROMPT, lock=True)
        if runtime(c)["skill_hash"] != data.previous_hash:
            raise HTTPException(409, "提示词已更新，请重新载入后编辑")
        upsert(c, ops.settings_table, [dict(id=PROMPT, value={"text": data.text})])
        return public(runtime(c))


@router.post("/test")
def test_connection(data: ModelSettings, _=Depends(require_menu("settings"))):
    config = proposed(runtime(), data)
    if not (config["model"] and config["base_url"]):
        raise HTTPException(422, "请填写服务地址和模型名")
    start = time.monotonic()
    try:
        ops.ask_model([{"text": "合成测试：整理演示会议的议程。", "count": 1}], config=config)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"模型服务返回 HTTP {exc.response.status_code}") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "无法连接模型服务或请求超时") from exc
    except ValueError as exc:
        raise HTTPException(502, "模型未能生成带有效引用的总结，请核对模型与提示词") from exc
    return {"ok": True, "model": config["model"], "elapsed_ms": round((time.monotonic()-start)*1000)}
