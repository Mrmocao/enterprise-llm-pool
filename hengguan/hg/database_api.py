"""Administrator-only configuration of the dashboard's own MySQL connection."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr
import sqlalchemy as sa
from sqlalchemy.engine import URL

from . import db
from .auth import require_menu

router = APIRouter(prefix="/api/database", dependencies=[Depends(require_menu("database"))])


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(min_length=1, max_length=255, pattern=r"^[a-zA-Z0-9.:%_-]+$")
    port: int = Field(default=3306, ge=1, le=65535)
    database: str = Field(max_length=64, pattern=r"^hengguan_[A-Za-z0-9_]+$")
    username: str = Field(min_length=1, max_length=128)
    password: SecretStr | None = None


def public(target):
    if target is None or target.get_backend_name() != "mysql":
        return None
    return dict(host=target.host, port=target.port or 3306, database=target.database,
                username=target.username, has_password=bool(target.password))


@router.get("")
def info():
    saved = db.saved_url()
    active = None if db.setup_mode else db.url
    return dict(current=public(active), configured=public(saved or active),
                pending=bool(saved and saved != active), managed=bool(saved), setup=db.setup_mode)


def resolve(data):
    previous = db.saved_url() or db.url
    fields = data.model_dump(exclude={"password"})
    same = public(previous) and all(public(previous)[k] == v for k,v in fields.items())
    password = data.password.get_secret_value() if data.password else ""
    if same:
        # Retain deployment-specific TLS/driver settings and never reuse a
        # stored credential with another host, port, database or login.
        return previous.set(password=password) if password else previous
    if not password:
        raise HTTPException(422, "首次配置或更换连接目标时，请填写该目标的数据库密码")
    return URL.create("mysql+pymysql", password=password, query={"charset":"utf8mb4"}, **fields)


def verify(target):
    probe = sa.create_engine(target, hide_parameters=True, poolclass=sa.pool.NullPool,
                             connect_args={"connect_timeout":6,"read_timeout":12,"write_timeout":12})
    try:
        with probe.connect() as conn:
            if conn.scalar(sa.text("SELECT DATABASE()")) != target.database:
                raise HTTPException(422, "实际连接的数据库与填写的专库名称不一致")
            tables = set(sa.inspect(conn).get_table_names())
            if tables and ("hg_migrations" not in tables or not tables.issubset(db.metadata.tables)):
                raise HTTPException(422, "请选择空的专用库，或已有的锦鲤中控台专用库")
    except sa.exc.SQLAlchemyError:
        raise HTTPException(422, "MySQL 连接失败，请核对地址、端口、专库名、账号及权限") from None
    finally:
        probe.dispose()


@router.post("/test")
def test_connection(data: Connection):
    verify(resolve(data))
    return {"ok":True}


@router.put("")
def save(data: Connection):
    target = resolve(data)
    verify(target)
    try:
        db.store_url(target)
    except OSError:
        raise HTTPException(503, "配置目录无法写入，请检查服务账号权限") from None
    return info()
