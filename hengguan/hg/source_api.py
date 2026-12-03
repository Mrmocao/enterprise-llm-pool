from datetime import date
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .auth import require_menu
from .source import save_platform, list_platforms, connection_test, collect, reconcile, SourceError

router = APIRouter()
TLSMode = Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"]

class PlatformIn(BaseModel):
    id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=120)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=5432, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=2048)
    sslmode: TLSMode = "prefer"
    enabled: bool = True

class PlatformPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    host: str | None = Field(default=None, min_length=1, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    database: str | None = Field(default=None, min_length=1, max_length=128)
    username: str | None = Field(default=None, min_length=1, max_length=128)
    password: str | None = Field(default=None, min_length=1, max_length=2048)
    sslmode: TLSMode | None = None
    enabled: bool | None = None

class CollectIn(BaseModel):
    day: date | None = None
    batch_size: int = Field(default=3000, ge=1, le=10000)
    max_batches: int = Field(default=1, ge=1, le=200)

def fail(exc):
    if isinstance(exc, SourceError):
        raise HTTPException(exc.code, str(exc))
    raise HTTPException(500, "操作失败")

@router.get("/api/platforms")
def get_platforms(_user=Depends(require_menu("platforms"))):
    return {"items": list_platforms()}

@router.post("/api/platforms")
def create_platform(data: PlatformIn, _user=Depends(require_menu("platforms"))):
    try:
        return {"id": save_platform(data.model_dump(exclude_none=True))}
    except Exception as exc:
        fail(exc)

@router.patch("/api/platforms/{pid}")
def update_platform(pid: str, data: PlatformPatch, _user=Depends(require_menu("platforms"))):
    try:
        save_platform(data.model_dump(exclude_none=True), pid)
        return {"id": pid}
    except Exception as exc:
        fail(exc)

@router.post("/api/platforms/{pid}/test")
def test_platform(pid: str, _user=Depends(require_menu("platforms"))):
    try:
        return connection_test(pid)
    except Exception as exc:
        fail(exc)

@router.post("/api/platforms/{pid}/collect")
def collect_platform(pid: str, data: CollectIn | None = None, _user=Depends(require_menu("platforms"))):
    try:
        args = (data or CollectIn()).model_dump()
        return collect(pid, **args)
    except Exception as exc:
        fail(exc)

@router.get("/api/platforms/{pid}/reconcile")
def reconcile_platform(pid: str, day: date, _user=Depends(require_menu("platforms"))):
    try:
        return reconcile(pid, day)
    except Exception as exc:
        fail(exc)


@router.post("/api/platforms/{pid}/prompt-scope/automatic")
def automatic_prompt_scope(pid: str, _user=Depends(require_menu("platforms"))):
    """Switch a previously selected list of snapshot pairs to automatic collection."""
    from .db import engine
    from .prompt_extract import targets
    from .source import get_platform
    try:
        get_platform(pid)
        with engine.begin() as conn:
            removed = conn.execute(targets.delete().where(targets.c.platform_id==pid)).rowcount
        return {"automatic": True, "removed_selectors": removed}
    except SourceError as exc:
        fail(exc)

