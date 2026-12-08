"""Explicit public origins allow administration through TLS-terminating proxies."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from hookbox import admin
from hookbox.app import create_app
from hookbox.config import AppConfig, GeneralConfig
from hookbox.store import Store


PASSWORD = "reverse-proxy-admin-password"
PUBLIC_ORIGIN = "https://hooks.example.com"


def make_proxy_client(tmp_path, monkeypatch, origin=None):
    monkeypatch.setattr(admin, "PASSWORD_ITERATIONS", 1000)
    general = GeneralConfig(**({"admin_origin": origin} if origin is not None else {}))
    config = AppConfig(general=general)
    store = Store(tmp_path / "hookbox.sqlite3", general, tmp_path)
    store.initialize(config)
    admin.reset_admin_password(store, PASSWORD)
    # The reverse proxy receives HTTPS; its upstream connection is plain HTTP.
    return TestClient(create_app(config, store), base_url="http://internal-proxy-upstream")


def test_explicit_https_origin_accepts_proxy_login_and_sets_secure_cookie(tmp_path, monkeypatch):
    with make_proxy_client(tmp_path, monkeypatch, PUBLIC_ORIGIN) as client:
        response = client.post(
            "/admin/api/login", json={"username": "admin", "password": PASSWORD},
            headers={"Origin": PUBLIC_ORIGIN},
        )
        assert response.status_code == 200
        assert "Secure" in response.headers["set-cookie"]
        assert "HttpOnly" in response.headers["set-cookie"]
        # Simulate the cookie forwarded by the HTTPS-facing proxy. TestClient's
        # HTTP cookie jar correctly refuses to send a Secure cookie on its own.
        cookie = response.headers["set-cookie"].split(";", 1)[0]
        headers = {"Origin": PUBLIC_ORIGIN, "Cookie": cookie, "X-CSRF-Token": response.json()["csrf"]}
        response = client.get("/admin/api/config", headers=headers)
        assert response.status_code == 200
        data = response.json()
        data.pop("general")
        data.pop("plugin_catalog")
        assert client.put("/admin/api/config", json=data, headers=headers).status_code == 200
        assert client.post("/admin/api/logout", headers=headers).status_code == 204


@pytest.mark.parametrize("origin", ["https://attacker.example", "http://hooks.example.com", "http://internal-proxy-upstream"])
def test_configured_origin_rejects_other_browser_origins(tmp_path, monkeypatch, origin):
    with make_proxy_client(tmp_path, monkeypatch, PUBLIC_ORIGIN) as client:
        response = client.post(
            "/admin/api/login", json={"username": "admin", "password": PASSWORD},
            headers={"Origin": origin},
        )
    assert response.status_code == 403
    assert "set-cookie" not in response.headers


def test_forwarded_headers_do_not_enable_proxy_trust_by_themselves(tmp_path, monkeypatch):
    with make_proxy_client(tmp_path, monkeypatch) as client:
        response = client.post(
            "/admin/api/login", json={"username": "admin", "password": PASSWORD},
            headers={"Origin": PUBLIC_ORIGIN, "X-Forwarded-Proto": "https", "X-Forwarded-Host": "hooks.example.com"},
        )
    assert response.status_code == 403


def test_default_same_origin_login_still_works(tmp_path, monkeypatch):
    with make_proxy_client(tmp_path, monkeypatch) as client:
        response = client.post(
            "/admin/api/login", json={"username": "admin", "password": PASSWORD},
            headers={"Origin": "http://internal-proxy-upstream"},
        )
    assert response.status_code == 200
    assert "; Secure" not in response.headers["set-cookie"]


@pytest.mark.parametrize("origin", [
    "https://hooks.example.com/admin", "https://hooks.example.com/?q=1",
    "https://hooks.example.com/#fragment", "https://user:pass@hooks.example.com",
    "ftp://hooks.example.com", "hooks.example.com", "https://", "https://hooks.example.com:0",
    "https://hooks.example.com/",
])
def test_admin_origin_requires_exact_http_origin(origin):
    with pytest.raises(ValidationError):
        GeneralConfig(admin_origin=origin)


@pytest.mark.parametrize("given,canonical", [
    ("HTTPS://HOOKS.EXAMPLE.COM:443", "https://hooks.example.com"),
    ("http://hooks.example.com:80", "http://hooks.example.com"),
    ("https://hooks.example.com:8443", "https://hooks.example.com:8443"),
    ("https://пример.рф", "https://xn--e1afmkfd.xn--p1ai"),
    ("http://[::1]:80", "http://[::1]"),
])
def test_admin_origin_is_canonical_for_browser_origin_comparison(given, canonical):
    assert GeneralConfig(admin_origin=given).admin_origin == canonical


def test_metadata_url_does_not_define_administrator_origin(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "PASSWORD_ITERATIONS", 1000)
    config = AppConfig(general={"url": PUBLIC_ORIGIN})
    store = Store(tmp_path / "db.sqlite3", config.general, tmp_path)
    store.initialize(config)
    admin.reset_admin_password(store, PASSWORD)
    with TestClient(create_app(config, store), base_url="http://internal-proxy-upstream") as client:
        response = client.post(
            "/admin/api/login", json={"username": "admin", "password": PASSWORD},
            headers={"Origin": PUBLIC_ORIGIN},
        )
    assert response.status_code == 403
