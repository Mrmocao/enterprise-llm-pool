import csv
import io
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import Table, Column, String, BigInteger, select, func, and_, or_, false
from sqlalchemy.exc import IntegrityError

from .auth import require_menu
from .db import metadata, engine
from .source import accounts, source_keys, platforms

router = APIRouter(prefix="/api", dependencies=[Depends(require_menu("roster"))])
employees = Table("employees", metadata, Column("emp_no", String(60), primary_key=True),
                  Column("name", String(120), nullable=False), Column("studio", String(100), nullable=False, default=""))
bindings = Table("identity_bindings", metadata, Column("platform_id", String(64), primary_key=True),
                 Column("kind", String(12), primary_key=True), Column("source_id", BigInteger, primary_key=True),
                 Column("emp_no", String(60), nullable=False, index=True))

def auto_match_bindings(conn, apply=True):
    """Bind source identities whose label contains exactly one employee number.

    Existing bindings are treated as manual decisions and are preserved. A
    source label is auto-bound only when it contains exactly one employee ID.
    IDs shorter than three characters are ignored to avoid matching ordinary
    name characters or numeric fragments in anonymized labels.
    """
    members = [dict(row) for row in conn.execute(select(employees).order_by(employees.c.emp_no)).mappings()]
    members = [row for row in members if len(row["emp_no"].strip()) >= 3]
    owners = {(row.platform_id, row.kind, row.source_id): row.emp_no
              for row in conn.execute(select(bindings)).mappings()}
    # Account labels are intentionally anonymized to ``账号 #id`` during source
    # ingestion. API Key names retain the operator-provided label and are the
    # reliable source for an employee-number containment match.
    identities = [("key", dict(row)) for row in conn.execute(select(source_keys)).mappings()]
    changes, ambiguous, unmatched = [], [], []
    for kind, source in identities:
        name = str(source.get("name") or "")
        hits = [member for member in members if member["emp_no"].casefold() in name.casefold()]
        key = (source["platform_id"], kind, source["source_id"])
        if len(hits) > 1:
            ambiguous.append({"platform_id": source["platform_id"], "kind": kind,
                              "source_id": str(source["source_id"]), "name": name,
                              "emp_nos": [member["emp_no"] for member in hits]})
        elif not hits:
            unmatched.append({"platform_id": source["platform_id"], "kind": kind,
                              "source_id": str(source["source_id"]), "name": name})
        elif owners.get(key) != hits[0]["emp_no"] and key not in owners:
            changes.append({"platform_id": source["platform_id"], "kind": kind,
                            "source_id": source["source_id"], "name": name,
                            "emp_no": hits[0]["emp_no"]})
    if apply:
        for change in changes:
            conn.execute(bindings.insert().values(platform_id=change["platform_id"],
                         kind=change["kind"], source_id=change["source_id"], emp_no=change["emp_no"]))
    return {"changes": changes, "ambiguous": ambiguous, "unmatched": unmatched,
            "applied": apply, "applied_count": len(changes) if apply else 0}

def identity_filter(conn, facts, owner):
    """Narrow index candidates only. Keep ownership() for explicit Key overrides."""
    rows = conn.execute(select(bindings.c.platform_id, bindings.c.kind, bindings.c.source_id)
                        .where(bindings.c.emp_no == owner))
    ids = {}
    for pid, kind, sid in rows:
        ids.setdefault((pid, kind), []).append(sid)
    return or_(false(), *(and_(facts.c.platform_id == pid,
        (facts.c.key_id if kind == "key" else facts.c.user_id).in_(values))
        for (pid, kind), values in ids.items()))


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

class SourceIdentity(BaseModel):
    platform_id: str = Field(min_length=1,max_length=64)
    source_id: int
    kind: Literal["account","key"]

class Binding(SourceIdentity):
    emp_no: str = Field(max_length=60)

class EmployeeBinding(Employee, SourceIdentity):
    studio: str = Field(min_length=1, max_length=100)

def lock_source(conn, data):
    table = accounts if data.kind == "account" else source_keys
    query = select(table.c.source_id).where(table.c.platform_id == data.platform_id,
                                            table.c.source_id == data.source_id)
    if not conn.execute(query.with_for_update()).first():
        raise HTTPException(422, "来源身份不存在")

@router.post("/employees/bind")
def employee_and_binding(data: EmployeeBinding):
    member = dict(emp_no=data.emp_no.strip(), name=data.name.strip(), studio=data.studio.strip())
    if not all(member.values()):
        raise HTTPException(422, "工号、姓名和工作室必填")
    source = data.model_dump(include={"platform_id", "kind", "source_id"})
    with engine.begin() as c:
        lock_source(c, data)
        try:
            c.execute(employees.insert().values(**member))
        except IntegrityError as exc:
            raise HTTPException(409, "工号已存在，请选择已有员工") from exc
        try:
            c.execute(bindings.insert().values(**source, emp_no=member["emp_no"]))
        except IntegrityError as exc:
            raise HTTPException(409, "该来源身份已有绑定，请刷新后核对归属") from exc
    return {"ok": True}

@router.post("/employees")
def employee(data: Employee, mode: Literal["create", "edit", "upsert"] = "upsert"):
    fields = {k:v.strip() for k,v in data.model_dump().items()}
    if not fields["emp_no"] or not fields["name"]:
        raise HTTPException(422,"工号和姓名必填")
    with engine.begin() as c:
        cond = employees.c.emp_no == fields["emp_no"]
        exists = c.execute(select(employees.c.emp_no).where(cond).with_for_update()).first()
        if mode == "create" and exists:
            raise HTTPException(409, "工号已存在，可在名册中编辑")
        if mode == "edit" and not exists:
            raise HTTPException(404, "员工已被删除，请刷新名册")
        c.execute((employees.update().where(cond) if exists else employees.insert()).values(**fields))
    return {"ok": True}

@router.delete("/employees")
def delete_employee(emp_no: str):
    emp_no = emp_no.strip()
    if not emp_no:
        raise HTTPException(422, "工号不能为空")
    with engine.begin() as c:
        if not c.execute(select(employees.c.emp_no).where(employees.c.emp_no == emp_no).with_for_update()).first():
            raise HTTPException(404, "员工不存在")
        c.execute(bindings.delete().where(bindings.c.emp_no == emp_no))
        c.execute(employees.delete().where(employees.c.emp_no == emp_no))
    return {"ok": True}

@router.post("/bindings")
def bind(data: Binding):
    with engine.begin() as c:
        lock_source(c, data)
        if data.emp_no and not c.execute(select(employees.c.emp_no).where(employees.c.emp_no==data.emp_no).with_for_update()).first():
            raise HTTPException(422,"未知工号")
        c.execute(bindings.delete().where(bindings.c.platform_id==data.platform_id,bindings.c.kind==data.kind,
                                        bindings.c.source_id==data.source_id))
        if data.emp_no:
            c.execute(bindings.insert().values(**data.model_dump()))
    return {"ok": True}

@router.post("/bindings/auto-match")
def auto_match(apply: bool = True):
    with engine.begin() as c:
        return auto_match_bindings(c, apply=apply)

@router.get("/roster")
def roster():
    with engine.connect() as c:
        data = {name:c.execute(select(table).order_by(*table.primary_key.columns)).mappings().all() for name,table in
                (("employees",employees),("accounts",accounts),("keys",source_keys),("bindings",bindings))}
        data["platform_names"] = dict(c.execute(select(platforms.c.id, platforms.c.name)).all())
        for name in ("accounts", "keys", "bindings"):
            data[name] = [dict(row, source_id_text=str(row["source_id"])) for row in data[name]]
        return data

@router.get("/roster/template.csv")
def template():
    return Response("\ufeff工号,姓名,工作室\r\n",media_type="text/csv",
                    headers={"Content-Disposition":'attachment; filename="roster.csv"'})

@router.get("/roster.csv")
def export_roster():
    with engine.connect() as c:
        rows = c.execute(select(employees).order_by(employees.c.emp_no)).mappings().all()
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(["工号", "姓名", "工作室"])
    for row in rows:
        writer.writerow([row["emp_no"], row["name"], row["studio"] or ""])
    return Response("\ufeff" + output.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition":'attachment; filename="roster-full.csv"'})

class CsvBody(BaseModel):
    csv: str = Field(max_length=2_000_000)
    add_only: bool = False

def import_csv(c, content, apply, add_only=False):
    reader = csv.reader(io.StringIO(content.lstrip("\ufeff"), newline=""), strict=True)
    errors, changes, seen = [], [], set()
    skipped = 0
    members = {r.emp_no:r for r in c.execute(select(employees).order_by(employees.c.emp_no).with_for_update())}
    try:
        header = next(reader, None)
        if header not in (["工号", "工作室"], ["工号", "姓名", "工作室"]):
            errors.append({"line":1,"reason":"表头应为 工号,工作室 或 工号,姓名,工作室"})
        else:
            has_name = len(header) == 3
            insert_only = add_only or has_name
            for fields in reader:
                line = reader.line_num
                if len(fields) != len(header):
                    errors.append({"line":line,"reason":f"每行需要 {len(header)} 列，与表头一致"})
                    continue
                if has_name:
                    number, name, studio = (v.strip() for v in fields)
                else:
                    number, studio = (v.strip() for v in fields)
                    name = number
                member = members.get(number)
                if insert_only and (number in seen or member is not None):
                    skipped += 1
                    continue
                problem = None
                if number in seen:
                    problem="重复工号"
                elif not number or len(number) > 60:
                    problem="工号不能为空或超过 60 字"
                elif has_name and (not name or len(name) > 120):
                    problem="姓名不能为空或超过 120 字"
                elif not member and not insert_only:
                    problem="未知工号"
                elif len(studio)>100 or (not insert_only and not studio):
                    problem="工作室超过 100 字或旧模板的工作室为空"
                seen.add(number)
                if problem:
                    errors.append({"line":line,"reason":problem})
                elif not member:
                    changes.append({"action":"新增","emp_no":number,"name":name,"before":"","after":studio})
                elif member.studio != studio:
                    changes.append({"action":"更新","emp_no":number,"name":member.name,
                                    "before":member.studio,"after":studio})
    except csv.Error:
        errors.append({"line":reader.line_num,"reason":"CSV 格式错误"})
    if apply and not errors:
        for item in changes:
            if item["action"] == "新增":
                c.execute(employees.insert().values(emp_no=item["emp_no"], name=item["name"], studio=item["after"]))
            else:
                c.execute(employees.update().where(employees.c.emp_no==item["emp_no"]).values(
                    studio=item["after"]))
    return {"errors":errors,"changes":changes,"skipped":skipped,"applied":apply and not errors}

@router.post("/roster/preview")
def preview(data: CsvBody):
    with engine.begin() as c:
        return import_csv(c,data.csv,False,data.add_only)

@router.post("/roster/apply")
def apply_roster(data: CsvBody):
    with engine.begin() as c:
        return import_csv(c,data.csv,True,data.add_only)


BINDING_HEADER = ["平台ID", "来源类型", "来源ID", "来源名称", "员工工号"]


def binding_catalog(conn, lock=False):
    identities = {}
    for kind, table in (("account", accounts), ("key", source_keys)):
        query = select(table.c.platform_id, table.c.source_id, table.c.name).order_by(*table.primary_key.columns)
        for platform, source_id, name in conn.execute(query.with_for_update() if lock else query):
            identities[platform, kind, source_id] = name
    query = select(bindings).order_by(*bindings.primary_key.columns)
    owners = {(r.platform_id, r.kind, r.source_id): r.emp_no
              for r in conn.execute(query.with_for_update() if lock else query)}
    return identities, owners


@router.get("/bindings.csv")
def export_bindings():
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(BINDING_HEADER)
    with engine.connect() as conn:
        identities, owners = binding_catalog(conn)
        for key, name in identities.items():
            label = "'" + name if name.lstrip().startswith(("=", "+", "-", "@")) else name
            writer.writerow([*key, label, owners.get(key, "")])
    return Response("\ufeff" + output.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="identity-bindings.csv"'})


@router.post("/bindings/{action}")
def import_bindings(action: Literal["preview", "apply"], data: CsvBody):
    from .source import upsert

    apply = action == "apply"
    reader = csv.reader(io.StringIO(data.csv.lstrip("\ufeff"), newline=""), strict=True)
    changes, errors, seen = [], [], set()
    skipped = 0
    with engine.begin() as conn:
        identities, owners = binding_catalog(conn, lock=apply)
        query = select(employees.c.emp_no).order_by(employees.c.emp_no)
        members = set(conn.scalars(query.with_for_update() if apply else query))
        try:
            if next(reader, None) != BINDING_HEADER:
                errors.append(dict(line=1, reason="请使用导出的身份绑定 CSV 表头"))
            else:
                for fields in reader:
                    if len(fields) != len(BINDING_HEADER):
                        errors.append(dict(line=reader.line_num, reason="每行应有五列"))
                        continue
                    platform, kind, raw_id, _, emp_no = (v.strip() for v in fields)
                    if not emp_no:
                        skipped += 1
                        continue
                    if not raw_id.isascii() or not raw_id.isdigit() or len(raw_id) > 19:
                        errors.append(dict(line=reader.line_num, reason="来源 ID 无效"))
                        continue
                    key = platform, kind, int(raw_id)
                    if key not in identities or emp_no not in members:
                        errors.append(dict(line=reader.line_num, reason="来源身份或员工工号不存在"))
                    elif key in seen:
                        errors.append(dict(line=reader.line_num, reason="同一来源身份重复，请只保留一行"))
                    elif owners.get(key) == emp_no:
                        skipped += 1
                    else:
                        changes.append(dict(platform_id=platform, kind=kind, source_id=str(key[2]),
                                            name=identities[key], before=owners.get(key, ""), emp_no=emp_no))
                    seen.add(key)
        except csv.Error:
            errors.append(dict(line=reader.line_num, reason="CSV 格式错误"))
        if apply and not errors:
            upsert(conn, bindings, [dict(platform_id=r["platform_id"], kind=r["kind"],
                   source_id=int(r["source_id"]), emp_no=r["emp_no"]) for r in changes], updates=["emp_no"])
    return dict(changes=changes, errors=errors, skipped=skipped, applied=apply and not errors)

