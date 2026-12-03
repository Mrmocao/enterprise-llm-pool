"""Administrator controls shared with the CentOS host through the config volume."""
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .auth import require_menu
from .db import config_dir

router = APIRouter(prefix="/api/updates", dependencies=[Depends(require_menu("updates"))])
directory = config_dir / "updates"


def read(name, default):
    try:
        return json.loads((directory / name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write(name, value):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as f:
            path = Path(f.name)
            json.dump(value, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path, directory / name)
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


def controls():
    return {key: read(key, default) for key, default in (("auto", False), ("check", ""), ("install", ""))}


@router.get("")
def info(request: Request):
    status = read("status", {})
    fresh = time.time() - status.get("seen", 0) < 240
    return {**status, "version": request.app.version, "online": fresh, "auto": read("auto", False)}


class Preference(BaseModel):
    enabled: bool


@router.put("/auto")
def automatic(data: Preference):
    write("auto", data.enabled)
    return {"auto": data.enabled}


class InstallChoice(BaseModel):
    target: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")


@router.post("/{action}")
def queue(action: str, choice: InstallChoice | None = None):
    if action not in ("check", "install"):
        raise HTTPException(404)
    status = read("status", {})
    if time.time() - status.get("seen", 0) >= 240:
        raise HTTPException(503, "请先在 CentOS 启用更新任务，或检查任务是否在线。")
    if action == "install" and (not choice or not choice.target or choice.target != status.get("latest")):
        raise HTTPException(409, "版本已变化，请刷新后重新确认")
    # An install approval is bound to the commit displayed to the administrator.
    write(action, {"id": uuid4().hex, "target": status.get("latest")} if action == "install" else uuid4().hex)
    return {"queued": True}


if __name__ == "__main__":
    if sys.argv[1:] == ["controls"]:
        print(json.dumps(controls()))
    elif sys.argv[1:] == ["publish"]:
        write("status", json.load(sys.stdin))
    else:
        sys.exit(2)
