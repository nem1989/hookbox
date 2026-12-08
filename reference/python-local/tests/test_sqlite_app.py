"""The running service reads edited SQLite hooks and access rules immediately."""

import hashlib
import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
import yaml

import main
from hookbox.app import create_app
from hookbox.config import AppConfig, load_config
from hookbox.migration import retire_yaml_catalog
from hookbox.store import Store, catalog_data


def seed():
    return AppConfig.model_validate({
        "webhook": {"echo": {"groups": ["test"], "actions": [{"type": "command", "command": ["unused"]}]}},
        "security": {
            "roles": {"run": {"groups": ["test"]}},
            "users": {"alice": {"roles": ["run"]}},
            "tokens": {"client": {"user": "alice", "sha256": hashlib.sha256(b"client-token").hexdigest()}},
        },
    })


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    config = seed()
    store = Store(tmp_path / "data" / "hooks.sqlite3", config.general, tmp_path)
    store.initialize(config)
    calls = []
    monkeypatch.setattr("hookbox.app.execute_action", lambda action, payload: calls.append((action.command, payload)) or {"type": "command", "exit_code": 0})
    with TestClient(create_app(config, store)) as client:
        yield client, store, calls


AUTH = {"Authorization": "Bearer client-token"}


def test_live_path_method_and_action_changes(runtime):
    client, store, calls = runtime
    assert client.post("/hooks/echo", headers=AUTH, json={"one": 1}).status_code == 200
    revision, current = store.snapshot()
    data = catalog_data(current)
    data["webhook"]["echo"].update(path="/custom/changed", allowed_methods=["PATCH"])
    data["webhook"]["echo"]["actions"][0]["command"] = ["updated", "argument"]
    store.save(data, revision)
    assert client.post("/hooks/echo", headers=AUTH).status_code == 404
    wrong = client.post("/custom/changed", headers=AUTH)
    assert wrong.status_code == 405 and wrong.headers["allow"] == "PATCH"
    assert client.patch("/custom/changed", headers=AUTH, json=[2]).status_code == 200
    assert calls == [(["unused"], {"one": 1}), (["updated", "argument"], [2])]


def test_new_disabled_and_deleted_hooks_without_restart(runtime):
    client, store, calls = runtime
    revision, current = store.snapshot()
    data = catalog_data(current)
    data["webhook"]["new"] = {"groups": ["test"], "actions": [{"type": "command", "command": ["new"]}]}
    store.save(data, revision)
    assert client.post("/hooks/new", headers=AUTH).status_code == 200
    revision, current = store.snapshot()
    data = catalog_data(current)
    data["webhook"]["new"]["enabled"] = False
    store.save(data, revision)
    assert client.post("/hooks/new", headers=AUTH).status_code == 404
    revision, current = store.snapshot()
    data = catalog_data(current)
    del data["webhook"]["new"]
    store.save(data, revision)
    assert client.post("/hooks/new", headers=AUTH).status_code == 404
    assert len(calls) == 1


@pytest.mark.parametrize("change,expected", [("token", 401), ("user", 401), ("role", 403), ("scope", 403)])
def test_revoked_access_takes_effect_on_next_request(runtime, change, expected):
    client, store, calls = runtime
    assert client.post("/hooks/echo", headers=AUTH).status_code == 200
    revision, current = store.snapshot()
    data = catalog_data(current)
    if change == "token":
        data["security"]["tokens"]["client"]["enabled"] = False
    elif change == "user":
        data["security"]["users"]["alice"]["enabled"] = False
    elif change == "role":
        data["security"]["roles"]["run"] = {}
    else:
        data["security"]["tokens"]["client"]["roles"] = []
    store.save(data, revision)
    assert client.post("/hooks/echo", headers=AUTH).status_code == expected
    assert len(calls) == 1


def test_other_process_store_updates_and_empty_database_do_not_fall_back_to_yaml(runtime):
    client, store, calls = runtime
    other = Store(store.path, store.general, store.base_dir)
    revision, _ = other.snapshot()
    other.save({"webhook": {}, "security": {}}, revision)
    assert client.post("/hooks/echo", headers=AUTH).status_code == 404
    assert client.get("/healthz").status_code == 200
    assert calls == []


def test_root_redirects_to_admin_and_bearer_is_not_admin(runtime):
    client, _, _ = runtime
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 307 and response.headers["location"] == "/admin"
    assert client.get("/admin/api/config", headers=AUTH).status_code == 401


def test_database_failure_is_safe_and_does_not_execute_action(runtime, monkeypatch):
    client, store, calls = runtime
    def failed_read():
        raise sqlite3.OperationalError("secret database path")
    monkeypatch.setattr(store, "snapshot", failed_read)
    response = client.post("/hooks/echo", headers=AUTH)
    assert response.status_code == 503
    assert "secret" not in response.text and calls == []


def test_server_only_yaml_resolves_database_relative_to_config(tmp_path, monkeypatch):
    config_path = tmp_path / "server.yaml"
    config_path.write_text("general:\n  database_path: private/hooks.sqlite3\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path.parent)
    config = load_config(config_path)
    assert config.general.database_path == tmp_path / "private" / "hooks.sqlite3"
    assert config.webhook == {} and config.security.tokens == {}


@pytest.mark.parametrize("path", ["/admin", "/admin/api/config", "/admin/static/app.js"])
def test_admin_namespace_cannot_be_shadowed_by_hook(path):
    data = catalog_data(seed())
    data["webhook"]["echo"]["path"] = path
    with pytest.raises(ValueError):
        AppConfig.model_validate(data)


def test_cli_migration_preserves_original_and_live_catalog_on_repeat(tmp_path, capsys):
    config_path = tmp_path / "config.yaml"
    original = ("# private old config\n" + yaml.safe_dump(catalog_data(seed()), sort_keys=False)).encode()
    config_path.write_bytes(original)
    assert main.main(["--config", str(config_path), "--migrate-config"]) == 0
    config = load_config(config_path)
    assert set(yaml.safe_load(config_path.read_text())) == {"general"}
    assert config_path.with_name("config.yaml.pre-sqlite.yaml").read_bytes() == original
    store = Store(config.general.database_path, config.general, tmp_path)
    revision, current = store.snapshot()
    assert "echo" in current.webhook
    store.save({"webhook": {}, "security": {}}, revision)
    assert main.main(["--config", str(config_path), "--migrate-config"]) == 0
    assert store.snapshot()[1].webhook == {}
    assert "client-token" not in capsys.readouterr().out


def test_migration_preserves_general_environment_placeholders(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("general: {host: '${BIND_HOST}'}\nwebhook: {}\nsecurity: {}\n", encoding="utf-8")
    monkeypatch.setenv("BIND_HOST", "127.0.0.1")
    load_config(path)
    retire_yaml_catalog(path)
    assert yaml.safe_load(path.read_text())["general"]["host"] == "${BIND_HOST}"


def test_migration_refuses_to_replace_a_different_backup(tmp_path):
    path = tmp_path / "config.yaml"
    original = b"general: {}\nwebhook: {}\nsecurity: {}\n"
    path.write_bytes(original)
    backup = path.with_name("config.yaml.pre-sqlite.yaml")
    backup.write_bytes(b"older original")
    with pytest.raises(ValueError):
        retire_yaml_catalog(path)
    assert path.read_bytes() == original and backup.read_bytes() == b"older original"


def test_cli_initialize_without_server_and_readonly_check(tmp_path, capsys):
    path = tmp_path / "config.yaml"
    path.write_text("general: {}\n", encoding="utf-8")
    assert main.main(["--config", str(path), "--check-config"]) == 0
    assert not (tmp_path / "data").exists()
    assert main.main(["--config", str(path), "--initialize-storage"]) == 0
    password = (tmp_path / "data" / ".hookbox-admin-password").read_text().strip()
    assert len(password) >= 24 and password not in capsys.readouterr().out
    assert main.main(["--config", str(path), "--check-config"]) == 0


def test_cli_password_recovery_revokes_old_sessions(tmp_path, monkeypatch):
    from hookbox.admin import initialize_admin
    path = tmp_path / "config.yaml"
    path.write_text("general: {}\n", encoding="utf-8")
    config = load_config(path)
    store = Store(config.general.database_path, config.general, tmp_path)
    store.initialize(config)
    credential = initialize_admin(store)
    old = credential.read_text().strip()
    with TestClient(create_app(config, store)) as client:
        assert client.post("/admin/api/login", json={"username": "admin", "password": old}).status_code == 200
        monkeypatch.setattr("getpass.getpass", lambda _: "replacement-password-123")
        assert main.main(["--config", str(path), "--set-admin-password"]) == 0
        assert client.get("/admin/api/config").status_code == 401
        assert client.post("/admin/api/login", json={"username": "admin", "password": "replacement-password-123"}).status_code == 200
