import importlib.util
import json
from pathlib import Path
import time

from fastapi.testclient import TestClient

from hg import updates
from hg.auth import save_user
from hg.main import app


def test_controls_require_admin_and_pin_the_reviewed_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "directory", tmp_path)
    target = "a" * 40
    with TestClient(app) as client:
        assert client.get("/api/updates").status_code == 401
        for role in ("viewer", "admin"):
            login = "update-" + role
            save_user(login, "update-test-password", role, "studio", True)
            client.post("/api/login", json={"username": login, "password": "update-test-password"}).raise_for_status()
            if role == "viewer":
                assert client.post("/api/updates/check", json={}).status_code == 403
        assert client.post("/api/updates/check", json={}).status_code == 503
        updates.write("status", {"seen": time.time(), "latest": target})
        assert client.post("/api/updates/install", json={"target": "b"*40}).status_code == 409
        client.post("/api/updates/install", json={"target": target}).raise_for_status()
        assert updates.controls()["install"]["target"] == target
        client.put("/api/updates/auto", json={"enabled": True}).raise_for_status()
        assert client.get("/api/updates").json()["auto"] is True


def host_module():
    script = Path(__file__).resolve().parents[1] / "scripts" / "online-update.py"
    spec = importlib.util.spec_from_file_location("online_update", script)
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    return host


def test_host_known_failure_and_target_change(monkeypatch):
    host = host_module()
    installed, latest = "a"*40, "b"*40
    controls = {"check": "", "install": "", "auto": True}
    def run(*args, **kwargs):
        if args[-1] == "controls":
            return json.dumps(controls)
        return latest
    monkeypatch.setattr(host, "run", run)
    monkeypatch.setattr(host, "protect_checkout", lambda: None)
    monkeypatch.setattr(host, "revision", lambda service: installed)
    reports, installs = [], []
    monkeypatch.setattr(host, "report", lambda state, msg: reports.append(msg))
    monkeypatch.setattr(host, "install", lambda state, target: installs.append(target))
    state = {"failed": latest}
    host.tick(state)
    assert not installs
    controls["install"] = {"id":"first", "target":installed}
    host.tick(state)
    assert not installs
    controls["install"] = {"id":"retry", "target":latest}
    host.tick(state)
    assert installs == [latest]


def test_interrupted_activation_restores_both_images(tmp_path, monkeypatch):
    host = host_module()
    monkeypatch.setattr(host, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(host, "DATA", tmp_path)
    commands = []
    monkeypatch.setattr(host, "run", lambda *args, **kwargs: commands.append(args))
    state = {"pending":{"project":"hengguan"}, "failed":"a"*40}
    host.rollback(state)
    assert commands[0][-2:] == ("web", "worker")
    assert "--no-build" in commands[0] and "never" in commands[0]
    assert "pending" not in json.loads(host.STATE.read_text())


def test_host_build_precedes_replacement_and_keeps_previous_images(tmp_path, monkeypatch):
    host = host_module()
    monkeypatch.setattr(host, "DATA", tmp_path)
    monkeypatch.setattr(host, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(host, "BASE", tmp_path)
    monkeypatch.setenv("HG_BUILD_REVISION", "")
    (tmp_path / "compose.yml").write_text("services: {}")
    commands = []

    def run(*args, **kwargs):
        commands.append(args)
        if args[:2] == ("docker", "inspect"):
            return "production"
        return ""

    target = "b" * 40
    state = {}
    monkeypatch.setattr(host, "run", run)
    monkeypatch.setattr(host, "health_mode", lambda: "ok mysql")
    monkeypatch.setattr(host, "image", lambda name: "old-" + name)
    monkeypatch.setattr(host, "revision", lambda name: target)
    host.install(state, target)
    build = next(i for i, cmd in enumerate(commands) if "build" in cmd)
    switch = next(i for i, cmd in enumerate(commands) if "up" in cmd)
    assert build < switch
    assert commands.index(("docker", "tag", "old-worker", "hg-update-backup/production-worker:previous")) < build
    assert state["current"] == target and "pending" not in state
