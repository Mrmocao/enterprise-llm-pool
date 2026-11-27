"""Ensure isolated test defaults even on a machine with a live .env file."""
import os
import tempfile
import sys
from pathlib import Path
from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["PYTHON_DOTENV_DISABLED"]="1"
_testdir=tempfile.TemporaryDirectory(prefix="hengguan-tests-")
os.environ["HG_DATABASE_URL"]="sqlite:///"+str(Path(_testdir.name)/"app.sqlite")
os.environ["HG_CONFIG_DIR"]=str(Path(_testdir.name)/"config")
os.environ["HG_SECRET_KEY"]=Fernet.generate_key().decode()
os.environ["HG_ADMIN_PASSWORD"]="test-local-password"
os.environ["SUB2_MOCK_KEY"]="test-local-moderation"
for name in ("HG_LLM_BASE_URL","HG_LLM_MODEL","HG_LLM_API_KEY","HG_SMTP_HOST"):
    os.environ[name]=""



def pytest_sessionfinish(session, exitstatus):
    from hg.db import engine
    engine.dispose()
    _testdir.cleanup()
