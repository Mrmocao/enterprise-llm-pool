"""Exercise the deployed public contract, including the management simulator."""
import json
import socket

import pytest
from fastapi.testclient import TestClient

from hg import auth, main, moderation


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(moderation, "API_KEY", "local-contract-token")
    monkeypatch.setattr(main, "API_KEY", "local-contract-token")
    monkeypatch.setitem(main.app.dependency_overrides, auth.admin,
                        lambda: {"username":"test", "role":"admin", "studio":""})
    return TestClient(main.app)


HEADERS = {"Authorization":"Bearer local-contract-token", "Content-Type":"application/json"}


def test_guard_probe_and_scan(api, monkeypatch):
    monkeypatch.delenv("HG_SIMULATOR_BASE_URL",raising=False)
    model="Qwen/Qwen3Guard-Gen-0.6B"
    payload={"model":model,"messages":[{"role":"user","content":"Hello"}],"temperature":0,"max_tokens":64,"seed":42}
    assert api.get("/v1/models").status_code==401
    assert api.get("/v1/models",headers=HEADERS).json()["data"][0]["id"]==model
    path="/v1/chat/completions"
    assert api.post(path,json=payload).status_code==401
    assert api.post(path,headers=HEADERS,json={**payload,"model":"missing"}).status_code==404
    assert api.post(path,headers=HEADERS,json={**payload,"messages":[]}).status_code==400
    direct=api.post(path,headers=HEADERS,json=payload)
    simulated=api.post("/api/simulator?guard=true",json=payload).json()
    assert direct.status_code==simulated["status"]==200
    for body in (direct.json(),simulated["body"]):
        assert body["model"]==model and body["object"]=="chat.completion"
        assert body["choices"][0]["message"]=={"role":"assistant","content":"Safety: Safe\nCategories: None"}


@pytest.mark.parametrize(("value","count"), [
    ("测试摘要",1), (["第一项","第二项"],2),
    ([{"type":"text","text":"合成样例"},{"type":"image_url","image_url":{"url":"data:image/png;base64,AA=="}}],1)
])
def test_moderation_inputs(api, value, count):
    response = api.post("/v1/moderations", headers=HEADERS, json={"input":value})
    assert response.status_code == 200
    data = response.json()
    assert data["model"] == "omni-moderation-latest"
    assert data["id"].startswith("modr-mock-") and len(data["results"]) == count
    for result in data["results"]:
        assert result["flagged"] is False
        assert set(result["categories"]) == set(result["category_scores"]) == set(moderation.CATEGORIES)
        assert all(v is False for v in result["categories"].values())
        assert all(s == 0 for s in result["category_scores"].values())
    assert api.get("/connection-info").status_code == 200


def test_moderation_rejections(api):
    path = "/v1/moderations"
    assert api.post(path,json={"input":"test"}).status_code == 401
    assert api.post(path,headers={**HEADERS,"Content-Type":"text/plain"},content="plain").status_code == 415
    for invalid in (b"{", b"null", b"{}", b'{"input":[]}',b'{"model":"","input":"a"}',
                    b'{"input":[{"type":"other"}]}', b'{"input":[1,2]}'):
        assert api.post(path,headers=HEADERS,content=invalid).status_code == 400
    assert api.post(path,headers=HEADERS,json={"input":["x"]*2049}).status_code == 413
    assert api.post(path,headers=HEADERS,content=b"X"*(32*1024*1024+1)).status_code == 413


def test_management_request_and_unavailable(api, monkeypatch):
    monkeypatch.delenv("HG_SIMULATOR_BASE_URL",raising=False)
    post = api.post("/api/simulator",json={"input":["A","B"]}).json()
    assert post["status"] == 200 and len(post["body"]["results"]) == 2 and post["elapsed_ms"] >= 0
    # The bound TCP socket deliberately does not accept connections.
    with socket.socket() as unused:
        unused.bind(("127.0.0.1",0))
        monkeypatch.setenv("HG_SIMULATOR_BASE_URL", "http://127.0.0.1:"+str(unused.getsockname()[1]))
        monkeypatch.setenv("NO_PROXY","127.0.0.1")
        assert api.post("/api/simulator",json={"input":"hello"}).status_code == 502
