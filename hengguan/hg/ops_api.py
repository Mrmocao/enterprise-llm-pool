"""Authorized views and commands for audit and operations."""
from datetime import date
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import ops
from .auth import check_menus, require_menu
from .db import engine

router = APIRouter(prefix="/api")


class AlertRules(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    spike_factor: float = Field(3, ge=1, le=1000)
    min_requests: int = Field(20, ge=1, le=1_000_000)
    high_cost_factor: float = Field(3, ge=1, le=1000)
    min_cost: float = Field(5, gt=0, le=1e9)
    night_enabled: bool = True
    night_start: int = Field(0, ge=0, le=23)
    night_end: int = Field(6, ge=0, le=23)
    night_hours: int = Field(4, ge=1, le=23)
    short_warn_requests: int = Field(10, ge=1, le=1_000_000)
    short_warn_concurrency: float = Field(2, ge=0, le=1_000_000)
    short_warn_p95_ms: int = Field(30000, ge=0, le=86_400_000)
    short_danger_concurrency: float = Field(5, ge=0, le=1_000_000)
    short_danger_p95_ms: int = Field(60000, ge=0, le=86_400_000)

    def saved_fields(self):
        # Older clients send the full threshold form without the switch.
        return self.model_dump(exclude={"night_enabled"} - self.model_fields_set)

    @model_validator(mode="after")
    def night_range(self):
        if (self.night_end-self.night_start) % 24 < self.night_hours:
            raise ValueError("夜间时段的长度必须达到连续小时数")
        return self


class BudgetSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    budget: float = Field(gt=0, le=1e12)
    email_enabled: bool


class Settings(AlertRules, BudgetSettings):
    pass


class Review(BaseModel):
    reviewed: bool
    version: int | None = Field(None, ge=1)


class Disposition(BaseModel):
    status: Literal["open", "confirmed", "false_positive"]


def target_week(week):
    if week is None:
        return ops.last_week()
    if week.weekday() or week > ops.last_week():
        raise HTTPException(422, "请选择已完整结束的自然周周一")
    return week


@router.get("/settings")
def settings(user=Depends(require_menu("settings"))):
    with engine.connect() as conn:
        values = ops.config(conn)
        if "rules" in user.get("menus", ()) or user["role"] == "admin":
            return values
        return {key: values[key] for key in BudgetSettings.model_fields}


@router.put("/settings")
def put_settings(data: Settings, user=Depends(require_menu("settings"))):
    check_menus(user, "rules")
    with engine.begin() as conn:
        return ops.save_config(conn, data.saved_fields())


@router.get("/rules", response_model=AlertRules)
def alert_rules(_=Depends(require_menu("rules"))):
    with engine.connect() as conn:
        values=ops.config(conn)
        return {k:values[k] for k in AlertRules.model_fields}


@router.put("/rules", response_model=AlertRules)
def put_rules(data: AlertRules, _=Depends(require_menu("rules"))):
    with engine.begin() as conn:
        values=ops.save_config(conn,data.saved_fields())
        return {k:values[k] for k in AlertRules.model_fields}


@router.put("/settings/budget")
def put_budget(data: BudgetSettings, _=Depends(require_menu("settings"))):
    with engine.begin() as conn:
        ops.save_config(conn,data.model_dump())
    return data


@router.get("/audit")
def audit(week: date | None = None, user=Depends(require_menu("audit")),limit:int|None=Query(None,ge=1,le=100),
          after:str="", review:Literal["all","pending","reviewed"]="all"):
    week = target_week(week)
    with engine.connect() as conn:
        if limit is None:
            return {"week": week.isoformat(), "rows": ops.weekly_rows(conn, user, week)}
        from .identity import employees
        query=ops.scope(select(employees.c.emp_no),user)
        if review=="reviewed":
            query=query.join(ops.weekly,ops.weekly.c.emp_no==employees.c.emp_no).where(
                ops.weekly.c.week==week,ops.weekly.c.reviewed_by.is_not(None))
        rows=[]
        while len(rows)<=limit:
            owners=conn.scalars(query.where(employees.c.emp_no>after).order_by(employees.c.emp_no).limit(limit+1)).all()
            if not owners:
                break
            rows.extend(row for row in ops.weekly_rows(conn,user,week,owners=owners)
                        if review=="all" or row["reviewed"]==(review=="reviewed"))
            after=owners[-1]
            if len(owners)<=limit:
                break
        return {"week":week.isoformat(),"rows":rows[:limit],"more":len(rows)>limit}


@router.get("/audit/{emp_no}")
def audit_detail(emp_no: str, week: date | None = None, user=Depends(require_menu("audit"))):
    with engine.connect() as conn:
        result = ops.weekly_rows(conn, user, target_week(week), emp_no)
        if not result:
            raise HTTPException(404, "员工不存在或不在授权范围")
        return result[0]


@router.post("/audit/{emp_no}/generate", status_code=202)
def generate(emp_no: str, background: BackgroundTasks, week: date | None = None, _=Depends(require_menu("audit", legacy_readonly=True))):
    week = target_week(week)
    try:
        with engine.begin() as conn:
            ver = ops.enqueue(conn, week, emp_no, manual=True)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(409, "任务已由另一请求排队，请刷新") from exc
    background.add_task(ops.perform, week, emp_no, ver)
    return {"status": "generating", "version": ver}


@router.post("/audit/{emp_no}/review")
def review(emp_no: str, data: Review, week: date | None = None, user=Depends(require_menu("audit", legacy_readonly=True))):
    week = target_week(week)
    with engine.begin() as conn:
        key = ops.gen_key(week, emp_no)
        old = conn.execute(select(ops.weekly).where(key).with_for_update()).mappings().first()
        if not old:
            raise HTTPException(409, "请先生成周报")
        result = ops.weekly_rows(conn, user, week, emp_no)
        if not result or result[0]["status"] != "generated" or (
                data.version is not None and result[0]["version"] != data.version):
            raise HTTPException(409, "证据或版本已变化，请重新打开最新周报")
        conn.execute(ops.weekly.update().where(key).values(
            reviewed_by=user["username"] if data.reviewed else None,
            reviewed_at=ops.now_utc() if data.reviewed else None))
    return {"reviewed": data.reviewed, "version": old["version"]}


@router.get("/alerts")
def list_alerts(user=Depends(require_menu("alerts"))):
    with engine.connect() as conn:
        return {"rows": ops.alert_rows(conn, user), "email_enabled": ops.config(conn)["email_enabled"]}


@router.post("/alerts/{alert_id}")
def set_alert(alert_id: str, data: Disposition, user=Depends(require_menu("alerts", legacy_readonly=True))):
    with engine.begin() as conn:
        res = conn.execute(ops.alerts.update().where(ops.alerts.c.id == alert_id)
                           .values(status=data.status, processed_by=user["username"]))
        if not res.rowcount:
            raise HTTPException(404, "告警不存在")
    return {"status": data.status}


@router.get("/reports")
def reports(user=Depends(require_menu("reports"))):
    week = ops.last_week()
    with engine.connect() as conn:
        result = ops.forecast(conn, user)
        rows = ops.weekly_rows(conn, user, week)
        return {**result, "week": week.isoformat(), "reviewed": sum(row["reviewed"] for row in rows),
                "total": sum(bool(row["questions"]) for row in rows), "rows": rows}
