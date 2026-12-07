"""Application-owned storage. Source adapters open their own read-only connections."""
import json
import os
from pathlib import Path
import tempfile

from cryptography.fernet import Fernet
from dotenv import load_dotenv
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy import MetaData, create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy import event

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
secret_box = Fernet(os.environ["HG_SECRET_KEY"].encode())
config_dir = Path(os.getenv("HG_CONFIG_DIR") or ROOT / "runtime" / "config")
profile_path = config_dir / "mysql.enc"


def saved_url():
    try:
        encrypted = profile_path.read_bytes()
    except FileNotFoundError:
        return None
    return make_url(secret_box.decrypt(encrypted).decode())


def store_url(target):
    config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    blob = secret_box.encrypt(target.render_as_string(hide_password=False).encode())
    with tempfile.NamedTemporaryFile(dir=config_dir, delete=False) as tmp:
        path = Path(tmp.name)
        try:
            tmp.write(blob)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            path.unlink(missing_ok=True)
            raise
    try:
        os.replace(path, profile_path)
    finally:
        path.unlink(missing_ok=True)


profile = saved_url()
configured_url = profile or os.getenv("HG_DATABASE_URL")
setup_mode = not configured_url
if setup_mode:
    config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    # This store holds only the deployment administrator's setup login.
    url = URL.create("sqlite", database=str(config_dir / "setup.sqlite"))
else:
    url = make_url(configured_url)
if url.get_backend_name() == "mysql" and not (url.database or "").startswith("hengguan_"):
    raise RuntimeError("HG_DATABASE_URL 必须指向锦鲤AI中控台专用库 hengguan_*")
engine = create_engine(url, pool_pre_ping=True, pool_recycle=900, hide_parameters=True)
if url.get_backend_name() == "sqlite":
    @event.listens_for(engine, "connect")
    def sqlite_config(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=20000")
metadata = MetaData()


@event.listens_for(sa.Table, "after_parent_attach")
def describe_application_table(table, parent):
    if parent is metadata:
        from .data_dictionary import SCHEMA
        table.comment, descriptions = SCHEMA[table.name]
        for column in table.c:
            column.comment = descriptions[column.name]



class JsonText(sa.TypeDecorator):
    """SQLAlchemy keeps JSON conversion for MySQL servers predating native JSON."""
    impl = MEDIUMTEXT
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")) if value is not None else None

    def process_result_value(self, value, dialect):
        return json.loads(value) if value is not None else None


json_field = sa.JSON().with_variant(JsonText(), "mysql")
