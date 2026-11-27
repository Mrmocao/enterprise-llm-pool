"""Application-owned storage. Source adapters open their own read-only connections."""
import os
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import load_dotenv
from sqlalchemy import MetaData, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy import event

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
url = make_url(os.environ["HG_DATABASE_URL"])
if url.get_backend_name() == "mysql" and not (url.database or "").startswith("hengguan_"):
    raise RuntimeError("HG_DATABASE_URL 必须指向锦鲤AI中控台专用库 hengguan_*")
engine = create_engine(url, pool_pre_ping=True, pool_recycle=900, hide_parameters=True)
if url.get_backend_name() == "sqlite":
    @event.listens_for(engine, "connect")
    def sqlite_config(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=20000")
metadata = MetaData()
secret_box = Fernet(os.environ["HG_SECRET_KEY"].encode())

