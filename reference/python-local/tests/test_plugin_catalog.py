"""Plugin persistence, administrator authorization and live disable semantics."""

import copy
import hashlib
import json
import sqlite3
import sys

from fastapi.testclient import TestClient
import pytest
import yaml

import main
from hookbox import actions, admin
from hookbox.app import create_app
from hookbox.config import AppConfig, ConfigError, GeneralConfig, load_config
from hookbox.store import SCHEMA_VERSION, Store, StoreConflict, StoreError, catalog_data


PASSWORD = "plugin-administrator-password"
TOKEN = "plugin-webhook-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def seed(plugins=None):
    return AppConfig.model_validate({
        "webhook": {"script": {"actions": [
            {"type": "plugin", "plugin": "powershell", "settings": {
                "version": "ps7", "script_path": "scripts/task.ps1",
                "parameters": [{"name": "Name", "value": "literal value"}],
            }},
            {"type": "command", "command": ["unused"]},
        ]}},
        "security": {
            "roles": {"runner": ["script"]},
            "users": {"client": {"roles": ["runner"]}},
            "tokens": {"client": {"user": "client", "sha256": hashlib.sha256(TOKEN.encode()).hexdigest()}},
        },
        "plugins": plugins or {},
    })


def powershell(enabled=False):
    return {"powershell": {"enabled": enabled, "settings": {
        "versions": [{"id": "ps7", "name": "PowerShell 7", "executable": sys.executable}],
        "arguments": ["-NoProfile", "-NonInteractive"], "cwd": "default-work",
    }}}


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path / "catalog.sqlite3", GeneralConfig(), tmp_path)
    instance.initialize(seed(powershell()))
    return instance


@pytest.fixture
def client(store, monkeypatch):
    monkeypatch.setattr(admin, "PASSWORD_ITERATIONS", 1000)
    admin.reset_admin_password(store, PASSWORD)
    with TestClient(create_app(AppConfig(), store)) as client:
        yield client


def login(client):
    response = client.post("/admin/api/login", json={"username": "admin", "password": PASSWORD})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf"]}


def editable(client):
    return {key: value for key, value in client.get("/admin/api/config").json().items()
            if key not in {"general", "plugin_catalog"}}


def test_plugins_survive_reopen_and_token_creation(client, store):
    headers = login(client)
    before = editable(client)
    assert before["plugins"]["powershell"]["enabled"] is False
    metadata = client.get("/admin/api/config").json()["plugin_catalog"]
    assert any(item["id"] == "powershell" and item["action_name"] for item in metadata)
    response = client.post("/admin/api/tokens", headers=headers, json={
        "revision": before["revision"], "name": "new", "user": "client",
    })
    assert response.status_code == 200, response.text
    assert response.json()["plugins"] == before["plugins"]
    reopened = Store(store.path, store.general, store.base_dir)
    assert catalog_data(reopened.snapshot()[1])["plugins"] == catalog_data(store.snapshot()[1])["plugins"]


def test_legacy_save_preserves_plugins_but_explicit_empty_disables(store):
    revision, current = store.snapshot()
    before = catalog_data(current)["plugins"]
    legacy = catalog_data(current)
    legacy.pop("plugins")
    revision, current = store.save(legacy, revision)
    assert catalog_data(current)["plugins"] == before
    legacy["plugins"] = {}
    _, current = store.save(legacy, revision)
    assert current.plugins == {}
    assert current.webhook["script"].actions[0].plugin == "powershell"


def test_plugin_settings_share_revision_and_invalid_edits_rollback(store):
    revision, current = store.snapshot()
    before = catalog_data(current)
    malformed = copy.deepcopy(before)
    malformed["plugins"]["powershell"]["settings"]["arguments"] = ["-Command", "private secret"]
    with pytest.raises(ConfigError) as error:
        store.save(malformed, revision)
    assert "private secret" not in str(error.value)
    assert store.snapshot()[0] == revision
    assert catalog_data(store.snapshot()[1]) == before
    changed = copy.deepcopy(before)
    changed["plugins"]["powershell"]["enabled"] = True
    store.save(changed, revision)
    with pytest.raises(StoreConflict):
        store.save(before, revision)


def test_plugin_mutations_require_session_csrf_and_same_origin(client):
    # Bearer tokens authorize webhook invocation, never executable settings.
    assert client.get("/admin/api/config", headers=AUTH).status_code == 401
    assert client.put("/admin/api/config", headers=AUTH, json={}).status_code == 401
    headers = login(client)
    data = editable(client)
    assert client.put("/admin/api/config", json=data).status_code == 403
    assert client.put("/admin/api/config", json=data, headers={**headers, "Origin": "https://evil.example"}).status_code == 403
    assert editable(client) == data
    assert client.put("/admin/api/config", json={**data, "plugins": None}, headers=headers).status_code == 422


def test_legacy_admin_client_cannot_erase_plugin_settings(client):
    headers = login(client)
    data = editable(client)
    plugins = data.pop("plugins")
    response = client.put("/admin/api/config", json=data, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["plugins"] == plugins


def test_disabled_plugin_is_visible_in_public_results_and_chain_continues(client, monkeypatch):
    calls = []
    def command(action, payload, **kwargs):
        calls.append(action.command)
        return {"type": "command", "exit_code": 0, "stdout": "private", "stderr": "", "output_truncated": False}
    monkeypatch.setattr(actions, "_execute_command", command)
    response = client.post("/hooks/script", headers=AUTH, json={"ignored": "input"})
    assert response.status_code == 200, response.text
    assert response.json()["results"] == [
        {"type": "plugin", "plugin": "powershell", "status": "skipped", "reason": "plugin_disabled"},
        {"type": "command", "exit_code": 0, "output_truncated": False},
    ]
    assert calls == [["unused"]]


def test_plugin_toggle_applies_to_next_request_and_preserves_action(client, store, monkeypatch):
    calls = []
    def command(action, payload, **kwargs):
        calls.append(action.command)
        return {"type": "command", "exit_code": 0, "stdout": "", "stderr": "", "output_truncated": False}
    monkeypatch.setattr(actions, "_execute_command", command)
    assert client.post("/hooks/script", headers=AUTH).status_code == 200
    assert len(calls) == 1
    revision, current = store.snapshot()
    data = catalog_data(current)
    preserved = copy.deepcopy(data["webhook"])
    data["plugins"]["powershell"]["enabled"] = True
    store.save(data, revision)
    response = client.post("/hooks/script", headers=AUTH)
    assert response.status_code == 200, response.text
    assert response.json()["results"][0]["plugin"] == "powershell"
    assert len(calls) == 3
    assert calls[1][0] == sys.executable
    revision, current = store.snapshot()
    data = catalog_data(current)
    data["plugins"]["powershell"]["enabled"] = False
    store.save(data, revision)
    assert client.post("/hooks/script", headers=AUTH).json()["results"][0]["reason"] == "plugin_disabled"
    assert len(calls) == 4
    assert catalog_data(store.snapshot()[1])["webhook"] == preserved


def test_disabled_plugin_does_not_require_missing_version_on_startup(tmp_path):
    config = seed({"powershell": {"enabled": False}})
    store = Store(tmp_path / "catalog.sqlite3", config.general, tmp_path)
    store.initialize(config)
    with TestClient(create_app(config, store)) as client:
        assert client.get("/healthz").status_code == 200
    assert store.snapshot()[1].webhook["script"].actions[0].settings["version"] == "ps7"


def test_action_disable_does_not_disable_plugin_or_other_actions(client, store, monkeypatch):
    revision, current = store.snapshot()
    data = catalog_data(current)
    data["plugins"]["powershell"]["enabled"] = True
    data["webhook"]["script"]["actions"][0]["enabled"] = False
    store.save(data, revision)
    monkeypatch.setattr(actions, "_execute_command", lambda *a, **k: {"type": "command", "exit_code": 0})
    response = client.post("/hooks/script", headers=AUTH)
    assert response.status_code == 200, response.text
    assert response.json()["results"][0]["reason"] == "action_disabled"
    assert store.snapshot()[1].plugins["powershell"].enabled is True


def test_schema_v1_upgrade_preserves_catalog_revision_and_admin_sessions(store, monkeypatch):
    monkeypatch.setattr(admin, "PASSWORD_ITERATIONS", 1000)
    admin.reset_admin_password(store, PASSWORD)
    with TestClient(create_app(AppConfig(), store)) as client:
        login(client)
        with store.connection() as connection:
            connection.execute("DROP TABLE plugins")
            connection.execute("UPDATE metadata SET value = '1' WHERE key = 'schema_version'")
            credentials = tuple(connection.execute("SELECT * FROM admin_credentials").fetchone())
            sessions = [tuple(row) for row in connection.execute("SELECT * FROM admin_sessions")]
        reopened = Store(store.path, store.general, store.base_dir)
        assert reopened.snapshot()[0] == 1
        assert reopened.snapshot()[1].plugins == {}
        assert "script" in reopened.snapshot()[1].webhook
        with reopened.connection() as connection:
            assert connection.execute("SELECT value FROM metadata WHERE key = 'schema_version'").fetchone()[0] == str(SCHEMA_VERSION)
            assert tuple(connection.execute("SELECT * FROM admin_credentials").fetchone()) == credentials
            assert [tuple(row) for row in connection.execute("SELECT * FROM admin_sessions")] == sessions
        assert client.get("/admin/api/session").status_code == 200
        # Reopening a migrated database is idempotent.
        assert Store(store.path, store.general, store.base_dir).snapshot()[0] == 1


def test_incomplete_v1_upgrade_rolls_back(store):
    with store.connection() as connection:
        connection.execute("DROP TABLE plugins")
        connection.execute("DROP TABLE tokens")
        connection.execute("UPDATE metadata SET value = '1' WHERE key = 'schema_version'")
    with pytest.raises(StoreError):
        Store(store.path, store.general, store.base_dir)
    with sqlite3.connect(store.path) as connection:
        assert connection.execute("SELECT value FROM metadata WHERE key = 'schema_version'").fetchone()[0] == "1"
        assert connection.execute("SELECT name FROM sqlite_master WHERE name = 'plugins'").fetchone() is None


def test_plugins_only_yaml_migration_is_imported_once(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"plugins": powershell()}), encoding="utf-8")
    original = path.read_bytes()
    assert main.main(["--config", str(path), "--migrate-config"]) == 0
    assert set(yaml.safe_load(path.read_text(encoding="utf-8"))) == {"general"}
    assert path.with_name("config.yaml.pre-sqlite.yaml").read_bytes() == original
    config = load_config(path)
    store = Store(config.general.database_path, config.general, tmp_path)
    assert "powershell" in store.snapshot()[1].plugins
    assert main.main(["--config", str(path), "--migrate-config"]) == 0
    assert "powershell" in store.snapshot()[1].plugins
