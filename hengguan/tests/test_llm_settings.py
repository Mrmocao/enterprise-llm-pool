import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hg import llm_settings as llm
from hg import ops
from hg.auth import current_user


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = sa.create_engine("sqlite:///" + str(tmp_path / "settings.db"))
    ops.settings_table.create(db)
    monkeypatch.setattr(llm, "engine", db)
    monkeypatch.setenv("HG_LLM_BASE_URL", "https://fixture.invalid/v1")
    monkeypatch.setenv("HG_LLM_API_KEY", "env-fixture-key")
    monkeypatch.setenv("HG_LLM_MODEL", "demo-model")
    app = FastAPI()
    app.include_router(llm.router)
    app.dependency_overrides[current_user] = lambda: {"role": "admin"}
    with TestClient(app) as c:
        yield c
    db.dispose()


PATH = "/api/settings/llm"


def draft(config):
    return {k: config[k] for k in llm.ModelSettings.model_fields if k != "api_key"}


def test_endpoint_credential_scope_and_schedules(client, monkeypatch):
    initial = client.get(PATH).json()
    assert initial["has_key"] and not initial["monthly_enabled"] and not initial["weekly_enabled"]
    assert "env-fixture-key" not in str(initial)
    fields = draft(initial) | {"monthly_enabled": True}
    saved = client.put(PATH, json=fields).json()
    assert saved["has_key"] and saved["monthly_since"] and saved["weekly_since"] is None
    assert llm.runtime()["api_key"].get_secret_value() == "env-fixture-key"
    assert "env-fixture-key" not in repr(llm.runtime())
    fields["base_url"] = "https://other.invalid/v1"
    outbound = []
    monkeypatch.setattr(ops, "ask_model", lambda evidence, *, config: outbound.append((evidence, config)))
    response = client.post(PATH + "/test", json=fields)
    assert response.status_code == 200 and not outbound[0][1]["api_key"]
    assert outbound[0][0] == [{"text": "合成测试：整理演示会议的议程。", "count": 1}]
    assert client.get(PATH).json() == saved
    assert not client.put(PATH, json=fields).json()["has_key"]
    fields.update(api_key="fixture-new-key", monthly_enabled=False)
    updated = client.put(PATH, json=fields)
    assert updated.status_code == 200 and updated.json()["monthly_since"] is None
    assert "fixture-new-key" not in updated.text
    with llm.engine.connect() as c:
        stored = llm.read_value(c, llm.CONNECTION)
        assert stored["key_cipher"] and "fixture-new-key" not in str(stored)
    assert llm.runtime()["api_key"].get_secret_value() == "fixture-new-key"


def test_skill_edits_stale_writes_reset_and_access(client):
    initial = client.get(PATH).json()
    payload = {"previous_hash": initial["skill_hash"], "text": initial["skill_text"] + "\n以中文总结。\n"}
    changed = client.put(PATH + "/skill", json=payload)
    assert changed.status_code == 200 and changed.json()["skill_custom"]
    assert llm.runtime()["skill_hash"] == changed.json()["skill_hash"] != initial["skill_hash"]
    assert client.put(PATH + "/skill", json=payload).status_code == 409
    payload = {"previous_hash": changed.json()["skill_hash"], "text": None}
    assert client.put(PATH + "/skill", json=payload).json() == initial
    client.app.dependency_overrides[current_user] = lambda: {"role": "viewer"}
    assert client.get(PATH).status_code == 403
    assert client.put(PATH, json=draft(initial)).status_code == 403
    assert client.put(PATH + "/skill", json=payload).status_code == 403
    assert client.post(PATH + "/test", json=draft(initial)).status_code == 403
