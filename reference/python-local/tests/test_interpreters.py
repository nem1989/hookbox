"""Interpreter catalog compatibility, authentication and live execution changes."""

from dataclasses import replace
import hashlib
import sys

from fastapi.testclient import TestClient
import pytest

from hookbox import actions, admin
from hookbox.app import create_app
from hookbox.config import AppConfig
from hookbox.plugins import PLUGIN_REGISTRY
from hookbox.store import Store, catalog_data


PASSWORD = "interpreter-admin-password"
TOKEN = "interpreter-client-token"


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "PASSWORD_ITERATIONS", 1000)
    config = AppConfig.model_validate({
        "plugins": {
            "powershell": {"enabled": False, "settings": {"versions": [{
                "id": "existing-ps", "name": "Existing PS", "executable": sys.executable,
            }]}},
            "python": {"enabled": True, "settings": {"versions": [{
                "id": "venv", "name": "Project venv", "executable": sys.executable,
            }]}},
        },
        "webhook": {"mixed": {"actions": [
            {"type": "plugin", "plugin": "powershell", "settings": {"version": "existing-ps", "script_path": "old.ps1"}},
            {"type": "plugin", "plugin": "python", "settings": {"version": "venv", "script_path": "new.py", "arguments": ["", "a b", "--option"]}},
        ]}},
        "security": {
            "roles": {"run": ["mixed"]}, "users": {"client": {"roles": ["run"]}},
            "tokens": {"client": {"user": "client", "sha256": hashlib.sha256(TOKEN.encode()).hexdigest()}},
        },
    })
    store = Store(tmp_path / "catalog.sqlite3", config.general, tmp_path)
    store.initialize(config)
    admin.reset_admin_password(store, PASSWORD)
    with TestClient(create_app(config, store)) as client:
        yield client, store


def login(client):
    response = client.post("/admin/api/login", json={"username": "admin", "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["csrf"]}


def editable(client):
    return {key: value for key, value in client.get("/admin/api/config").json().items()
            if key not in {"general", "plugin_catalog"}}


def test_interpreter_metadata_preserves_powershell_ids_and_existing_catalog(runtime):
    client, store = runtime
    headers = login(client)
    before = catalog_data(store.snapshot()[1])
    metadata = client.get("/admin/api/config").json()["plugin_catalog"]
    assert {item["id"]: item["category"] for item in metadata if item["category"] == "interpreter"} == {"powershell": "interpreter", "python": "interpreter"}
    assert next(item for item in metadata if item["id"] == "vsphere")["category"] == "action"
    data = editable(client)
    assert data["webhook"]["mixed"]["actions"][0]["plugin"] == "powershell"
    assert data["webhook"]["mixed"]["actions"][0]["settings"]["version"] == "existing-ps"
    response = client.put("/admin/api/config", json=data, headers=headers)
    assert response.status_code == 200, response.text
    assert catalog_data(store.snapshot()[1]) == before
    reopened = Store(store.path, store.general, store.base_dir)
    assert catalog_data(reopened.snapshot()[1]) == before


@pytest.mark.parametrize("interpreter", ["python", "powershell"])
def test_interpreter_discovery_requires_admin_cookie(runtime, interpreter):
    client, _ = runtime
    path = f"/admin/api/interpreters/{interpreter}/discover"
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 401


@pytest.mark.parametrize("prefix", ["plugins", "interpreters"])
def test_python_discovery_uses_config_directory_and_never_saves(runtime, monkeypatch, prefix):
    client, store = runtime
    login(client)
    before = catalog_data(store.snapshot()[1])
    revision = store.snapshot()[0]
    contexts = []
    found = [{"id": "project", "name": "Project Python", "executable": sys.executable}]
    def discover(base):
        contexts.append(base)
        return found
    monkeypatch.setitem(PLUGIN_REGISTRY, "python", replace(PLUGIN_REGISTRY["python"], discover_context=discover))
    response = client.get(f"/admin/api/{prefix}/python/discover")
    assert response.status_code == 200, response.text
    assert response.json() == {"versions": found}
    assert contexts == [store.base_dir]
    assert store.snapshot()[0] == revision
    assert catalog_data(store.snapshot()[1]) == before


def test_action_plugin_discovery_remains_available_outside_interpreters(runtime, monkeypatch):
    client, _ = runtime
    login(client)
    monkeypatch.setitem(PLUGIN_REGISTRY, "service", replace(
        PLUGIN_REGISTRY["powershell"], id="service", category="action", discover=lambda: [],
    ))
    assert client.get("/admin/api/plugins/service/discover").json() == {"versions": []}
    assert client.get("/admin/api/interpreters/service/discover").status_code == 404
    assert client.get("/admin/api/interpreters/unknown/discover").status_code == 404


def test_powershell_discovery_old_and_new_routes_share_noarg_callback(runtime, monkeypatch):
    client, _ = runtime
    login(client)
    calls = []
    monkeypatch.setitem(PLUGIN_REGISTRY, "powershell", replace(PLUGIN_REGISTRY["powershell"], discover=lambda: calls.append(True) or []))
    assert client.get("/admin/api/plugins/powershell/discover").status_code == 200
    assert client.get("/admin/api/interpreters/powershell/discover").status_code == 200
    assert calls == [True, True]


def test_python_toggle_skips_only_its_actions_and_keeps_powershell_configuration(runtime, monkeypatch):
    client, store = runtime
    headers = login(client)
    calls = []
    def command(action, payload, **kwargs):
        calls.append(action)
        return {"type": "command", "exit_code": 0, "stdout": "private", "output_truncated": False}
    monkeypatch.setattr(actions, "_execute_command", command)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    response = client.post("/hooks/mixed", headers=auth)
    assert response.status_code == 200, response.text
    assert response.json()["results"][0]["reason"] == "plugin_disabled"
    assert response.json()["results"][1]["plugin"] == "python"
    assert "stdout" not in response.json()["results"][1]
    assert len(calls) == 1
    data = editable(client)
    preserved = data["plugins"]["powershell"]
    data["plugins"]["python"]["enabled"] = False
    assert client.put("/admin/api/config", json=data, headers=headers).status_code == 200
    response = client.post("/hooks/mixed", headers=auth)
    assert response.status_code == 200
    assert all(item["reason"] == "plugin_disabled" for item in response.json()["results"])
    assert len(calls) == 1
    assert editable(client)["plugins"]["powershell"] == preserved
