"""vSphere credential privacy, authenticated edits and webhook integration."""

from copy import deepcopy
from dataclasses import replace
import hashlib

from fastapi.testclient import TestClient
import pytest

from hookbox import admin
from hookbox.app import create_app
from hookbox.config import AppConfig, ConfigError
from hookbox.plugins import PLUGIN_REGISTRY
from hookbox.store import Store, catalog_data


PASSWORD = "vsphere-administrator-password"
VC_PASSWORD = "private-vcenter-password-one"
VC_PASSWORD_TWO = "private-vcenter-password-two"
TOKEN = "vm-webhook-client-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def center(identifier="prod", **changes):
    return {"id": identifier, "name": identifier, "url": f"https://{identifier}.invalid", "username": "svc@vsphere.local", "password": VC_PASSWORD, **changes}


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "PASSWORD_ITERATIONS", 1000)
    config = AppConfig.model_validate({
        "plugins": {"vsphere": {"enabled": False, "settings": {"vcenters": [center(), center("lab", password=VC_PASSWORD_TWO)]}}},
        "webhook": {"power": {"actions": [{"type": "plugin", "plugin": "vsphere", "settings": {
            "vcenter": "prod", "operation": "power_on", "vm_name_source": "payload", "vm_name_pointer": "/vm/name",
        }}]}},
        "security": {
            "roles": {"run": ["power"]}, "users": {"caller": {"roles": ["run"]}},
            "tokens": {"caller": {"user": "caller", "sha256": hashlib.sha256(TOKEN.encode()).hexdigest()}},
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


def stored_centers(store):
    return store.snapshot()[1].plugins["vsphere"].settings["vcenters"]


def test_admin_responses_redact_all_vcenter_passwords_and_do_not_mutate_storage(runtime):
    client, store = runtime
    headers = login(client)
    response = client.get("/admin/api/config")
    assert VC_PASSWORD not in response.text and VC_PASSWORD_TWO not in response.text
    centers = response.json()["plugins"]["vsphere"]["settings"]["vcenters"]
    assert all(item["password_set"] is True and "password" not in item for item in centers)
    assert [item["password"] for item in stored_centers(store)] == [VC_PASSWORD, VC_PASSWORD_TWO]
    before = catalog_data(store.snapshot()[1])
    response = client.put("/admin/api/config", json=editable(client), headers=headers)
    assert response.status_code == 200, response.text
    assert VC_PASSWORD not in response.text
    assert catalog_data(store.snapshot()[1]) == before
    assert all("password_set" not in item for item in stored_centers(store))


def test_unrelated_token_issue_preserves_secrets_and_never_echoes_them(runtime):
    client, store = runtime
    headers = login(client)
    response = client.post("/admin/api/tokens", json={"revision": store.snapshot()[0], "name": "second", "user": "caller"}, headers=headers)
    assert response.status_code == 200, response.text
    assert VC_PASSWORD not in response.text and VC_PASSWORD_TWO not in response.text
    assert [item["password"] for item in stored_centers(store)] == [VC_PASSWORD, VC_PASSWORD_TWO]


def test_blank_or_omitted_password_preserves_only_same_connection(runtime):
    client, store = runtime
    headers = login(client)
    data = editable(client)
    item = data["plugins"]["vsphere"]["settings"]["vcenters"][0]
    item["password"] = ""
    item["name"] = "Renamed center"
    item["url"] = "https://PROD.invalid:443/"
    response = client.put("/admin/api/config", json=data, headers=headers)
    assert response.status_code == 200, response.text
    assert stored_centers(store)[0]["password"] == VC_PASSWORD


@pytest.mark.parametrize("change", [
    {"url": "https://other.invalid"}, {"username": "different-account"}, {"id": "new-id"},
])
def test_changed_credential_destination_requires_reentry_and_rolls_back(runtime, change):
    client, store = runtime
    headers = login(client)
    before = catalog_data(store.snapshot()[1])
    revision = store.snapshot()[0]
    data = editable(client)
    data["plugins"]["vsphere"]["settings"]["vcenters"][0].update(change)
    response = client.put("/admin/api/config", json=data, headers=headers)
    assert response.status_code == 422
    assert VC_PASSWORD not in response.text
    assert store.snapshot()[0] == revision and catalog_data(store.snapshot()[1]) == before
    data["plugins"]["vsphere"]["settings"]["vcenters"][0]["password"] = "explicit-new-password"
    response = client.put("/admin/api/config", json=data, headers=headers)
    assert response.status_code == 200, response.text  # Disabled action may retain its old center ID.
    assert stored_centers(store)[0]["password"] == "explicit-new-password"
    assert "explicit-new-password" not in response.text


def test_forged_password_indicator_does_not_supply_credentials_for_new_center(runtime):
    client, store = runtime
    headers = login(client)
    data = editable(client)
    data["plugins"]["vsphere"]["settings"]["vcenters"].append({
        "id": "new", "name": "New", "url": "https://new.invalid", "username": "new", "password_set": True,
    })
    assert client.put("/admin/api/config", json=data, headers=headers).status_code == 422
    assert len(stored_centers(store)) == 2


def test_stale_redacted_client_cannot_restore_rotated_password(runtime):
    client, store = runtime
    headers = login(client)
    stale = editable(client)
    changed = deepcopy(stale)
    changed["plugins"]["vsphere"]["settings"]["vcenters"][0]["password"] = "rotated-password"
    assert client.put("/admin/api/config", json=changed, headers=headers).status_code == 200
    assert client.put("/admin/api/config", json=stale, headers=headers).status_code == 409
    assert stored_centers(store)[0]["password"] == "rotated-password"


def test_credential_edits_require_cookie_csrf_and_origin(runtime):
    client, store = runtime
    assert client.get("/admin/api/config", headers=AUTH).status_code == 401
    assert client.put("/admin/api/config", json={}, headers=AUTH).status_code == 401
    headers = login(client)
    data = editable(client)
    revision = store.snapshot()[0]
    assert client.put("/admin/api/config", json=data).status_code == 403
    assert client.put("/admin/api/config", json=data, headers={**headers, "Origin": "https://evil.invalid"}).status_code == 403
    assert store.snapshot()[0] == revision


def test_legacy_client_omission_preserves_credentials_and_explicit_removal_does_not_resurrect(runtime):
    client, store = runtime
    headers = login(client)
    data = editable(client)
    del data["plugins"]
    response = client.put("/admin/api/config", json=data, headers=headers)
    assert response.status_code == 200
    assert stored_centers(store)[0]["password"] == VC_PASSWORD
    data = editable(client)
    data["plugins"]["vsphere"]["settings"]["vcenters"] = []
    assert client.put("/admin/api/config", json=data, headers=headers).status_code == 200
    assert stored_centers(store) == []


def test_disabled_vsphere_skips_before_provider_and_activation_uses_fixed_connection(runtime, monkeypatch):
    client, store = runtime
    calls = []
    def execute(action, settings, detail, payload, command):
        calls.append((detail.vcenter, detail.operation, payload))
        return {"operation": detail.operation, "changed": True, "power_state": "POWERED_ON"}
    monkeypatch.setitem(PLUGIN_REGISTRY, "vsphere", replace(PLUGIN_REGISTRY["vsphere"], execute=execute))
    assert client.post("/hooks/power", headers=AUTH, json={"vm": {"name": "test"}}).json()["results"][0]["reason"] == "plugin_disabled"
    assert calls == []
    headers = login(client)
    data = editable(client)
    data["plugins"]["vsphere"]["enabled"] = True
    assert client.put("/admin/api/config", json=data, headers=headers).status_code == 200
    payload = {"vm": {"name": "test"}, "vcenter": "lab", "operation": "power_off"}
    response = client.post("/hooks/power", headers=AUTH, json=payload)
    assert response.status_code == 200
    assert calls == [("prod", "power_on", payload)]
    assert response.json()["results"][0] == {
        "type": "plugin", "plugin": "vsphere", "status": "ok",
        "operation": "power_on", "changed": True, "power_state": "POWERED_ON",
    }
    assert VC_PASSWORD not in response.text


def test_password_is_preserved_by_direct_store_redacted_save_and_not_merged_into_callers_data(runtime):
    client, store = runtime
    login(client)
    data = editable(client)
    plugins = deepcopy(data["plugins"])
    store.save({"webhook": data["webhook"], "security": data["security"], "plugins": data["plugins"]}, data["revision"])
    assert data["plugins"] == plugins
    assert stored_centers(store)[0]["password"] == VC_PASSWORD
    invalid = catalog_data(store.snapshot()[1])
    invalid["plugins"]["vsphere"]["settings"]["vcenters"][0]["password_set"] = "private-invalid-flag"
    with pytest.raises(ConfigError) as error:
        store.save(invalid, store.snapshot()[0])
    assert "private-invalid-flag" not in str(error.value)
