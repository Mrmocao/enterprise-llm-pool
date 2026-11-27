import csv
import io
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import Table, Column, String, BigInteger, select, func, and_

from .auth import admin
from .db import metadata, engine
from .source import accounts, source_keys

router = APIRouter(prefix="/api", dependencies=[Depends(admin)])
employees = Table("employees", metadata, Column("emp_no", String(60), primary_key=True),
                  Column("name", String(120), nullable=False), Column("studio", String(100), nullable=False, default=""))
bindings = Table("identity_bindings", metadata, Column("platform_id", String(64), primary_key=True),
                 Column("kind", String(12), primary_key=True), Column("source_id", BigInteger, primary_key=True),
                 Column("emp_no", String(60), nullable=False, index=True))

def ownership(facts):
    """Explicit Key binding takes precedence over the owning platform account."""
    a, k = bindings.alias("account_owner"), bindings.alias("key_owner")
    joined = facts.outerjoin(a, and_(a.c.platform_id==facts.c.platform_id, a.c.kind=="account", a.c.source_id==facts.c.user_id))
    joined = joined.outerjoin(k, and_(k.c.platform_id==facts.c.platform_id,k.c.kind=="key",k.c.source_id==facts.c.key_id))
    owner = func.coalesce(k.c.emp_no, a.c.emp_no)
    return joined.outerjoin(employees, employees.c.emp_no==owner), owner, employees

class Employee(BaseModel):
    emp_no: str = Field(min_length=1,max_length=60)
    name: str = Field(min_length=1,max_length=120)
    studio: str = Field(default="",max_length=100)

class Binding(BaseModel):
    platform_id: str = Field(min_length=1,max_length=64)
    source_id: int
    kind: Literal["account","key"]
    emp_no: str = Field(max_length=60)

@router.post("/employees")
def employee(data: Employee):
    fields = {k:v.strip() for k,v in data.model_dump().items()}
    if not fields["emp_no"] or not fields["name"]:
        raise HTTPException(422,"工号和姓名必填")
    with engine.begin() as c:
        cond = employees.c.emp_no == fields["emp_no"]
        exists = c.execute(select(employees.c.emp_no).where(cond).with_for_update()).first()
        c.execute((employees.update().where(cond) if exists else employees.insert()).values(**fields))
    return {"ok": True}

@router.post("/bindings")
def bind(data: Binding):
    table = accounts if data.kind == "account" else source_keys
    with engine.begin() as c:
        if not c.execute(select(table.c.source_id).where(table.c.platform_id==data.platform_id,
                           table.c.source_id==data.source_id).with_for_update()).first():
            raise HTTPException(422,"来源身份不存在")
        if data.emp_no and not c.execute(select(employees.c.emp_no).where(employees.c.emp_no==data.emp_no)).first():
            raise HTTPException(422,"未知工号")
        c.execute(bindings.delete().where(bindings.c.platform_id==data.platform_id,bindings.c.kind==data.kind,
                                        bindings.c.source_id==data.source_id))
        if data.emp_no:
            c.execute(bindings.insert().values(**data.model_dump()))
    return {"ok": True}

@router.get("/roster")
def roster():
    with engine.connect() as c:
        return {name:c.execute(select(table).order_by(*table.primary_key.columns)).mappings().all() for name,table in
                (("employees",employees),("accounts",accounts),("keys",source_keys),("bindings",bindings))}

@router.get("/roster/template.csv")
def template():
    return Response("\ufeff工号,工作室\r\n",media_type="text/csv",
                    headers={"Content-Disposition":'attachment; filename="roster.csv"'})

class CsvBody(BaseModel):
    csv: str = Field(max_length=2_000_000)

def import_csv(c, content, apply):
    reader = csv.reader(io.StringIO(content.lstrip("\ufeff"), newline=""), strict=True)
    errors, changes, seen = [], [], set()
    members = {r.emp_no:r for r in c.execute(select(employees).order_by(employees.c.emp_no).with_for_update())}
    try:
        if next(reader,None) != ["工号","工作室"]:
            errors.append({"line":1,"reason":"表头应为 工号,工作室"})
        else:
            for fields in reader:
                line = reader.line_num
                if len(fields)!=2:
                    errors.append({"line":line,"reason":"每行需要工号、工作室两列"})
                    continue
                number, studio = (v.strip() for v in fields)
                member = members.get(number)
                problem = None
                if number in seen:
                    problem="重复工号"
                elif not member:
                    problem="未知工号"
                elif not studio or len(studio)>100:
                    problem="工作室为空或超过 100 字"
                seen.add(number)
                if problem:
                    errors.append({"line":line,"reason":problem})
                elif member.studio != studio:
                    changes.append({"emp_no":number,"name":member.name,"before":member.studio,"after":studio})
    except csv.Error:
        errors.append({"line":reader.line_num,"reason":"CSV 格式错误"})
    if apply and not errors:
        for item in changes:
            c.execute(employees.update().where(employees.c.emp_no==item["emp_no"]).values(studio=item["after"]))
    return {"errors":errors,"changes":changes,"applied":apply and not errors}

@router.post("/roster/preview")
def preview(data: CsvBody):
    with engine.begin() as c:
        return import_csv(c,data.csv,False)

@router.post("/roster/apply")
def apply_roster(data: CsvBody):
    with engine.begin() as c:
        return import_csv(c,data.csv,True)

