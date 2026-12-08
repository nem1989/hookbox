"""Discovery is authenticated, read-only, and independent of plugin activation."""

from dataclasses import replace

from fastapi.testclient import TestClient
import pytest

from hookbox import admin
from hookbox.app import create_app
from hookbox.config import AppConfig
from hookbox.plugins import PLUGIN_REGISTRY
from hookbox.store import Store, catalog_data


PASSWORD = "discovery-administrator-password"
ENDPOINT = "/admin/api/plugins/powershell/discover"


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "PASSWORD_ITERATIONS", 1000)
    config = AppConfig.model_validate({"plugins": {"powershell": {
        "enabled": False, "settings": {"versions": [{
            "id": "custom", "name": "My PowerShell", "executable": str(tmp_path / "custom.exe"),
        }]},
    }}})
    store = Store(tmp_path / "catalog.sqlite3", config.general, tmp_path)
    store.initialize(config)
    admin.reset_admin_password(store, PASSWORD)
    with TestClient(create_app(config, store)) as client:
        yield client, store


def login(client):
    response = client.post("/admin/api/login", json={"username": "admin", "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["csrf"]}


def provider(monkeypatch, discover):
    monkeypatch.setitem(PLUGIN_REGISTRY, "powershell", replace(PLUGIN_REGISTRY["powershell"], discover=discover))


def test_discovery_requires_admin_session_before_inspecting_machine(runtime, monkeypatch):
    client, _ = runtime
    calls = []
    provider(monkeypatch, lambda: calls.append(True))
    assert client.get(ENDPOINT).status_code == 401
    assert client.get(ENDPOINT, headers={"Authorization": "Bearer webhook-token"}).status_code == 401
    assert client.get("/admin/api/plugins/unknown/discover").status_code == 401
    assert calls == []


def test_discovery_does_not_enable_plugin_save_versions_or_change_revision(runtime, monkeypatch, tmp_path):
    client, store = runtime
    login(client)
    revision, config = store.snapshot()
    before = catalog_data(config)
    found = [{"id": "found", "name": "PowerShell", "executable": str(tmp_path / "pwsh.exe"), "output_encoding": "utf-8"}]
    provider(monkeypatch, lambda: found)
    # GET discovery needs no CSRF because it never changes settings.
    response = client.get(ENDPOINT)
    assert response.status_code == 200, response.text
    assert response.json() == {"versions": found}
    assert response.headers["cache-control"] == "no-store"
    assert store.snapshot()[0] == revision
    assert catalog_data(store.snapshot()[1]) == before
    assert not store.snapshot()[1].plugins["powershell"].enabled


def test_detected_versions_are_saved_only_by_normal_revision_and_csrf_protected_edit(runtime, monkeypatch, tmp_path):
    client, store = runtime
    headers = login(client)
    found = [{"id": "found", "name": "PowerShell 7", "executable": str(tmp_path / "pwsh.exe"), "output_encoding": "utf-8"}]
    provider(monkeypatch, lambda: found)
    response = client.get(ENDPOINT)
    data = client.get("/admin/api/config").json()
    assert data["plugin_catalog"][0]["can_discover"] is True
    data = {key: value for key, value in data.items() if key not in {"general", "plugin_catalog"}}
    data["plugins"]["powershell"]["settings"]["versions"].extend(response.json()["versions"])
    assert client.put("/admin/api/config", json=data).status_code == 403
    response = client.put("/admin/api/config", json=data, headers=headers)
    assert response.status_code == 200, response.text
    versions = store.snapshot()[1].plugins["powershell"].settings["versions"]
    assert [item["id"] for item in versions] == ["custom", "found"]
    assert not store.snapshot()[1].plugins["powershell"].enabled
    assert client.put("/admin/api/config", json=data, headers=headers).status_code == 409


@pytest.mark.parametrize("discover,expected", [(None, 404), (lambda: [], 200)])
def test_unavailable_and_empty_discovery_are_distinct(runtime, monkeypatch, discover, expected):
    client, _ = runtime
    login(client)
    provider(monkeypatch, discover)
    response = client.get(ENDPOINT)
    assert response.status_code == expected
    if expected == 200:
        assert response.json() == {"versions": []}
    assert client.get("/admin/api/plugins/not-installed/discover").status_code == 404


@pytest.mark.parametrize("error", [OSError("secret private path"), RuntimeError("secret environment detail")])
def test_discovery_failures_are_sanitized_and_allow_manual_configuration(runtime, monkeypatch, error):
    client, store = runtime
    login(client)
    before = catalog_data(store.snapshot()[1])
    def fail():
        raise error
    provider(monkeypatch, fail)
    response = client.get(ENDPOINT)
    assert response.status_code == 503
    assert "secret" not in response.text
    assert "manually" in response.json()["detail"]
    assert catalog_data(store.snapshot()[1]) == before
    assert client.get("/admin/api/config").status_code == 200
