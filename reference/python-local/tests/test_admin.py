"""Administrator sessions and persistence must not widen webhook permissions."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
import os
import sqlite3
import stat
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from hookbox import admin
from hookbox.config import AppConfig, GeneralConfig
from hookbox.security import authenticate, is_allowed
from hookbox.store import Store, StoreError


PASSWORD = "administrator-test-password"


def seed():
    return AppConfig.model_validate({
        "general": {},
        "webhook": {"echo": {"groups": ["diagnostics"], "actions": [{"type": "command", "command": ["unused"]}]}},
        "security": {
            "roles": {"runner": {"groups": ["diagnostics"]}},
            "users": {"integration": {"roles": ["runner"]}},
            "tokens": {"existing": {"user": "integration", "sha256": hashlib.sha256(b"existing-webhook-token").hexdigest()}},
        },
    })


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "PASSWORD_ITERATIONS", 1000)
    store = Store(tmp_path / "data" / "hookbox.sqlite3", GeneralConfig(), tmp_path)
    store.initialize(seed())
    return store


@pytest.fixture
def app(store, tmp_path, monkeypatch):
    static = tmp_path / "static"
    static.mkdir()
    for name, content in (("index.html", "<!doctype html><title>Hookbox</title>"), ("app.js", "'use strict';"), ("style.css", "body { margin: 0; }")):
        (static / name).write_text(content, encoding="utf-8")
    monkeypatch.setattr(admin, "STATIC_DIR", static)
    admin.reset_admin_password(store, PASSWORD)
    app = FastAPI()
    admin.install_admin(app, store, seed())
    return app


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client


def login(client, password=PASSWORD):
    response = client.post("/admin/api/login", json={"username": "admin", "password": password})
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["csrf"]}


def editable(client):
    data = client.get("/admin/api/config").json()
    data.pop("general")
    data.pop("plugin_catalog")
    return data


def test_initial_password_is_private_unique_and_not_recreated(store):
    path = admin.initialize_admin(store)
    assert path == store.path.parent / ".hookbox-admin-password"
    password = path.read_text(encoding="utf-8").strip()
    assert len(password) >= 32
    with store.connection() as connection:
        row = connection.execute("SELECT salt, digest, iterations FROM admin_credentials").fetchone()
    assert password not in row
    assert len(row[0]) == len(row[1]) == 64
    assert admin._matches(password, row)
    original = path.read_bytes()
    assert admin.initialize_admin(store) is None
    assert path.read_bytes() == original


def test_stale_password_file_does_not_create_unknown_credentials(store):
    path = store.path.parent / ".hookbox-admin-password"
    path.write_text("do not replace", encoding="utf-8")
    with pytest.raises(ValueError, match="--set-admin-password"):
        admin.initialize_admin(store)
    assert path.read_text(encoding="utf-8") == "do not replace"
    with store.connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM admin_credentials").fetchone()[0] == 0
    admin.reset_admin_password(store, PASSWORD)
    assert admin.initialize_admin(store) is None


def test_concurrent_bootstrap_creates_one_working_password(store):
    other = Store(store.path, store.general, store.base_dir)
    with ThreadPoolExecutor(max_workers=2) as executor:
        paths = list(executor.map(admin.initialize_admin, (store, other)))
    assert sum(path is not None for path in paths) == 1
    password = (store.path.parent / ".hookbox-admin-password").read_text().strip()
    with store.connection() as connection:
        row = connection.execute("SELECT salt, digest, iterations FROM admin_credentials").fetchone()
    assert admin._matches(password, row)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_initial_password_file_permissions(store):
    path = admin.initialize_admin(store)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_password_hash_uses_production_work_factor(tmp_path):
    store = Store(tmp_path / "db.sqlite3", GeneralConfig(), tmp_path)
    store.initialize(seed())
    admin.reset_admin_password(store, PASSWORD)
    with store.connection() as connection:
        row = connection.execute("SELECT salt, digest, iterations FROM admin_credentials").fetchone()
    assert row[2] == 600_000
    assert admin._matches(PASSWORD, row)


@pytest.mark.parametrize("password", ["short", "x" * 1025, "a" * 12 + "\ud800"])
def test_invalid_password_reset_does_not_replace_credentials(store, password):
    admin.reset_admin_password(store, PASSWORD)
    with pytest.raises(ValueError):
        admin.reset_admin_password(store, password)
    with store.connection() as connection:
        row = connection.execute("SELECT salt, digest, iterations FROM admin_credentials").fetchone()
    assert admin._matches(PASSWORD, row)


@pytest.mark.parametrize("path", ["/admin/api/session", "/admin/api/config"])
def test_admin_routes_require_cookie_not_webhook_bearer(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer existing-webhook-token"}).status_code == 401
    assert client.post("/admin/api/login", json={"username": "admin", "password": "existing-webhook-token"}).status_code == 401


def test_login_session_and_logout(client, store):
    response = client.post("/admin/api/login", json={"username": "admin", "password": PASSWORD})
    assert response.status_code == 200
    csrf = response.json()["csrf"]
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/admin" in cookie
    raw = client.cookies.get(admin.COOKIE_NAME)
    with store.connection() as connection:
        row = connection.execute("SELECT digest FROM admin_sessions").fetchone()
    assert row[0] == hashlib.sha256(raw.encode()).hexdigest()
    assert row[0] != raw
    assert client.get("/admin/api/session").json() == {"authenticated": True, "csrf": csrf}
    assert client.post("/admin/api/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
    assert client.get("/admin/api/session").status_code == 401
    client.cookies.set(admin.COOKIE_NAME, raw, path="/admin")
    assert client.get("/admin/api/session").status_code == 401


def test_https_session_cookie_is_secure(app):
    with TestClient(app, base_url="https://testserver") as client:
        response = client.post("/admin/api/login", json={"username": "admin", "password": PASSWORD})
        assert "Secure" in response.headers["set-cookie"]
        assert client.get("/admin/api/session").status_code == 200


def test_password_reset_during_login_cannot_issue_old_password_session(store, monkeypatch):
    admin.reset_admin_password(store, PASSWORD)
    original = admin._matches
    def reset_during_check(password, record):
        matches = original(password, record)
        admin.reset_admin_password(store, "replacement administrator password")
        return matches
    monkeypatch.setattr(admin, "_matches", reset_during_check)
    with pytest.raises(admin.HTTPException) as exc:
        admin._login(store, "admin", PASSWORD, "test")
    assert exc.value.status_code == 401
    with store.connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM admin_sessions").fetchone()[0] == 0


def test_session_expires(client, store):
    login(client)
    with store.connection() as connection:
        connection.execute("UPDATE admin_sessions SET expires = ?", (time.time() - 1,))
    assert client.get("/admin/api/session").status_code == 401


@pytest.mark.parametrize("path,method", [("/admin/api/config", "put"), ("/admin/api/tokens", "post"), ("/admin/api/password", "post"), ("/admin/api/logout", "post")])
def test_every_mutation_requires_csrf_before_reading_body(client, path, method):
    login(client)
    request = getattr(client, method)
    assert request(path, content="not json").status_code == 403
    assert request(path, headers={"X-CSRF-Token": "wrong"}, json={}).status_code == 403


def test_duplicate_or_non_ascii_csrf_token_is_denied(client):
    headers = login(client)
    assert client.post("/admin/api/logout", headers=[("X-CSRF-Token", headers["X-CSRF-Token"]), ("X-CSRF-Token", "wrong")]).status_code == 403
    assert client.post("/admin/api/logout", headers=[(b"X-CSRF-Token", b"\xff")]).status_code == 403


@pytest.mark.parametrize("headers", [
    {"Origin": "https://attacker.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"},
])
def test_cross_origin_login_is_rejected(client, headers):
    assert client.post("/admin/api/login", json={"username": "admin", "password": PASSWORD}, headers=headers).status_code == 403


def test_same_origin_login_and_mutation_allowed(client):
    response = client.post("/admin/api/login", json={"username": "admin", "password": PASSWORD}, headers={"Origin": "http://testserver"})
    assert response.status_code == 200
    data = editable(client)
    response = client.put("/admin/api/config", json=data, headers={"Origin": "http://testserver", "X-CSRF-Token": response.json()["csrf"]})
    assert response.status_code == 200


def test_cross_origin_mutation_rejected_even_with_csrf(client):
    headers = login(client)
    headers["Origin"] = "http://attacker.example"
    assert client.put("/admin/api/config", json=editable(client), headers=headers).status_code == 403


def test_login_rate_limit_blocks_guessing_and_survives_app_restart(client, store):
    for _ in range(admin.LOGIN_LIMIT):
        assert client.post("/admin/api/login", json={"username": "admin", "password": "incorrect password"}).status_code == 401
    other = FastAPI()
    admin.install_admin(other, store, seed())
    with TestClient(other) as restarted:
        response = restarted.post("/admin/api/login", json={"username": "admin", "password": PASSWORD})
    assert response.status_code == 429
    assert response.headers["retry-after"] == str(admin.LOGIN_WINDOW)
    with store.connection() as connection:
        connection.execute("UPDATE admin_login_attempts SET started = ?", (time.time() - admin.LOGIN_WINDOW - 1,))
    login(client)


def test_catalog_edits_persist_and_old_revision_is_rejected(client, store):
    headers = login(client)
    data = editable(client)
    old_revision = data["revision"]
    data["webhook"]["echo"]["enabled"] = False
    response = client.put("/admin/api/config", json=data, headers=headers)
    assert response.status_code == 200
    assert response.json()["revision"] > old_revision
    assert not store.snapshot()[1].webhook["echo"].enabled
    assert client.put("/admin/api/config", json=data, headers=headers).status_code == 409
    restarted = Store(store.path, GeneralConfig(), store.path.parent.parent)
    assert not restarted.snapshot()[1].webhook["echo"].enabled


def test_invalid_catalog_is_atomic_and_error_does_not_echo_secrets(client):
    headers = login(client)
    original = editable(client)
    changed = json.loads(json.dumps(original))
    changed["webhook"]["echo"]["actions"][0]["command"] = "secret-command-value"
    response = client.put("/admin/api/config", json=changed, headers=headers)
    assert response.status_code == 422
    assert "secret-command-value" not in response.text
    assert editable(client) == original
    changed = json.loads(json.dumps(original))
    del changed["webhook"]["echo"]
    assert client.put("/admin/api/config", json=changed, headers=headers).status_code == 422
    assert editable(client) == original


def test_server_settings_cannot_be_changed_through_catalog(client):
    headers = login(client)
    data = editable(client)
    data["general"] = {"host": "0.0.0.0"}
    assert client.put("/admin/api/config", json=data, headers=headers).status_code == 422


def test_create_and_delete_hook_role_user_with_single_atomic_save(client):
    headers = login(client)
    data = editable(client)
    data["webhook"]["new"] = {"groups": ["new_group"], "actions": [{"type": "http", "url": "https://example.invalid", "forward_payload": True}]}
    data["security"]["roles"]["new_role"] = {"groups": ["new_group"]}
    data["security"]["users"]["new_user"] = {"roles": ["new_role"]}
    response = client.put("/admin/api/config", json=data, headers=headers)
    assert response.status_code == 200
    assert "body" not in response.json()["webhook"]["new"]["actions"][0]
    data = editable(client)
    del data["webhook"]["new"]
    del data["security"]["roles"]["new_role"]
    del data["security"]["users"]["new_user"]
    assert client.put("/admin/api/config", json=data, headers=headers).status_code == 200


def test_token_is_returned_once_hashed_persisted_and_scoped(client, store):
    headers = login(client)
    revision = editable(client)["revision"]
    response = client.post("/admin/api/tokens", json={"revision": revision, "name": "scoped", "user": "integration", "roles": []}, headers=headers)
    assert response.status_code == 200
    result = response.json()
    raw = result["token"]
    assert len(raw) >= 43
    config = store.snapshot()[1]
    assert config.security.tokens["scoped"].sha256 == hashlib.sha256(raw.encode()).hexdigest()
    principal = authenticate(config.security, raw)
    assert principal is not None
    assert not is_allowed(config.security, principal, "echo", webhook_groups=config.webhook["echo"].groups)
    assert raw not in client.get("/admin/api/config").text
    assert client.post("/admin/api/tokens", json={"revision": result["revision"], "name": "scoped", "user": "integration"}, headers=headers).status_code == 409
    assert client.post("/admin/api/tokens", json={"revision": revision, "name": "another", "user": "integration"}, headers=headers).status_code == 409


@pytest.mark.parametrize("fields", [{"user": "missing"}, {"roles": ["foreign"]}, {"name": "bad name"}])
def test_token_creation_validates_user_scope_and_name(client, fields):
    headers = login(client)
    data = editable(client)
    body = {"revision": data["revision"], "name": "new", "user": "integration", **fields}
    assert client.post("/admin/api/tokens", json=body, headers=headers).status_code == 422
    assert editable(client) == data


def test_api_can_disable_then_delete_a_token(client, store):
    headers = login(client)
    data = editable(client)
    data["security"]["tokens"]["existing"]["enabled"] = False
    assert client.put("/admin/api/config", json=data, headers=headers).status_code == 200
    assert authenticate(store.snapshot()[1].security, "existing-webhook-token") is None
    data = editable(client)
    del data["security"]["tokens"]["existing"]
    assert client.put("/admin/api/config", json=data, headers=headers).status_code == 200
    assert "existing" not in store.snapshot()[1].security.tokens


def test_password_change_invalidates_every_session(client, app, store):
    headers = login(client)
    with TestClient(app) as second:
        login(second)
        changed = client.post("/admin/api/password", json={"current_password": PASSWORD, "new_password": "new administrator password"}, headers=headers)
        assert changed.status_code == 204
        assert client.get("/admin/api/session").status_code == 401
        assert second.get("/admin/api/session").status_code == 401
    assert client.post("/admin/api/login", json={"username": "admin", "password": PASSWORD}).status_code == 401
    login(client, "new administrator password")
    admin.reset_admin_password(store, PASSWORD)
    assert client.get("/admin/api/session").status_code == 401


def test_wrong_current_password_cannot_reset_account(client):
    headers = login(client)
    response = client.post("/admin/api/password", json={"current_password": "wrong old password", "new_password": "new administrator password"}, headers=headers)
    assert response.status_code == 401
    assert client.get("/admin/api/session").status_code == 200


@pytest.mark.parametrize("raw,status", [("[]", 422), ("{", 400), ('{"username":"admin","password":"a","password":"b"}', 400), ('{"username":"admin","password":"\\ud800"}', 400), ('{"password":NaN}', 400), ('{"password":1e999}', 400)])
def test_invalid_json_rejected_without_echoing_body(client, raw, status):
    response = client.post("/admin/api/login", content=raw, headers={"Content-Type": "application/json"})
    assert response.status_code == status


def test_login_requires_json_and_limits_body(client):
    assert client.post("/admin/api/login", content="password=secret").status_code == 415
    assert client.post("/admin/api/login", content="{}", headers={"Content-Type": "application/json", "Content-Encoding": "gzip"}).status_code == 415
    assert client.post("/admin/api/login", content="x" * (admin.BODY_LIMIT + 1), headers={"Content-Type": "application/json"}).status_code == 413
    assert client.post("/admin/api/login", content="{}", headers={"Content-Type": "application/json", "Content-Length": "-1"}).status_code == 400
    assert client.post("/admin/api/login", content=iter([b"x" * admin.BODY_LIMIT, b"x"]), headers={"Content-Type": "application/json"}).status_code == 413
    assert client.post("/admin/api/login", content=b"\xff", headers={"Content-Type": "application/json"}).status_code == 400


@pytest.mark.parametrize("path,mime", [("/admin", "text/html"), ("/admin/", "text/html"), ("/admin/static/app.js", "text/javascript"), ("/admin/static/style.css", "text/css")])
def test_static_assets_get_head_and_security_headers(client, path, mime):
    for method in (client.get, client.head):
        response = method(path)
        assert response.status_code == 200
        assert mime in response.headers["content-type"]
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert "unsafe-inline" not in response.headers["content-security-policy"]
    assert client.get("/admin/static/admin.py").status_code == 404
    assert client.get("/admin/static/.hookbox-admin-password").status_code == 404


def test_error_responses_are_not_cached(client):
    response = client.get("/admin/api/config")
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("operation", ["snapshot", "save"])
@pytest.mark.parametrize("error", [StoreError("private-catalog-value"), sqlite3.OperationalError("private-database-path")])
def test_storage_errors_are_sanitized_service_unavailable(client, store, monkeypatch, operation, error):
    headers = login(client)
    data = editable(client)
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(store, operation, fail)
    response = client.get("/admin/api/config") if operation == "snapshot" else client.put("/admin/api/config", json=data, headers=headers)
    assert response.status_code == 503
    assert "private-" not in response.text
    assert response.headers["cache-control"] == "no-store"


def test_admin_storage_error_handling_does_not_intercept_other_routes(app):
    @app.get("/outside")
    def outside():
        raise StoreError("unrelated")
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/outside").status_code == 500
