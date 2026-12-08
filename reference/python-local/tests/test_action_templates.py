"""Universal interpolation runs once before concrete validation and effects."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import logging
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest

from hookbox import actions, admin
from hookbox.actions import ActionError, execute_action
from hookbox.app import create_app
from hookbox.config import AppConfig, CommandAction, ConfigError, HttpAction, PluginAction, PluginConfig, StrictModel
from hookbox.plugins import PLUGIN_REGISTRY
from hookbox.store import Store, catalog_data
from hookbox.vsphere_secrets import public_plugins, restore_passwords


def test_command_templates_are_literal_argv_with_empty_errors_and_one_pass(caplog):
    caplog.set_level(logging.WARNING, logger="hookbox.templates")
    action = CommandAction(templates_enabled=True, command=[sys.executable, "-c", "import json,sys; print(json.dumps(sys.argv[1:]))",
        "{{ payload.name }}", "before{{ payload.missing }}after", "{{ payload.run() }}", "{{ payload.literal }}", "{{ payload.empty }}"])
    before = action.model_dump(mode="json")
    payload = {"name": 'literal ; & $() "quoted"', "literal": "{{ payload.name }}", "empty": None}
    result = execute_action(action, payload)
    assert json.loads(result["stdout"]) == [payload["name"], "beforeafter", "", "{{ payload.name }}", ""]
    assert action.model_dump(mode="json") == before
    assert caplog.records
    assert payload["name"] not in caplog.text
    assert "payload.run()" not in caplog.text


def test_existing_actions_keep_double_braces_literal_without_opt_in():
    action = CommandAction(command=[sys.executable, "-c", "import sys; print(sys.argv[1])", "{{ payload.name }}"])
    assert execute_action(action, {"name": "changed"})["stdout"].strip() == "{{ payload.name }}"


def test_http_templates_cover_url_header_names_and_nested_json_values_without_type_changes(monkeypatch):
    captured = []
    async def send(action, payload):
        captured.append(action)
        return {"type": "http", "status_code": 200}
    monkeypatch.setattr(actions, "_execute_http", send)
    action = HttpAction(templates_enabled=True, url="https://{{ payload.host }}/{{ payload.segment | urlencode }}",
                        headers={"X-{{ payload.header }}": "{{ payload.value }}"},
                        body={"{{ payload.key }}": ["{{ payload.value }}", 1, False, None], "missing": "{{ payload.absent }}"})
    original = action.model_dump(mode="json", exclude_unset=True)
    execute_action(action, {"host": "example.test", "segment": "a/b c", "header": "Custom", "key": "dynamic", "value": 'a "quote"'})
    prepared = captured[0]
    assert prepared.url == "https://example.test/a%2Fb%20c"
    assert prepared.headers == {"X-Custom": 'a "quote"'}
    assert prepared.body == {"dynamic": ['a "quote"', 1, False, None], "missing": ""}
    assert action.model_dump(mode="json", exclude_unset=True) == original
    assert not prepared.templates_enabled


@pytest.mark.parametrize("target", ["url", "header"])
def test_invalid_concrete_http_fields_stop_before_network_without_logging_values(monkeypatch, caplog, target):
    called = []
    async def forbidden(*args):
        called.append(True)
        return {}
    monkeypatch.setattr(actions, "_execute_http", forbidden)
    caplog.set_level(logging.WARNING, logger="hookbox.templates")
    action = HttpAction(templates_enabled=True, url="{{ payload.url }}" if target == "url" else "https://example.test",
                        headers={"X-Value": "{{ payload.header }}"})
    with pytest.raises(ActionError) as error:
        execute_action(action, {"url": "file:///private-value", "header": "private-header\r\nInjected: value"})
    assert error.value.code == "template_validation" and error.value.status_code == 422
    assert not called
    assert "private-value" not in caplog.text and "private-header" not in caplog.text


def test_python_templates_resolve_from_config_directory_and_preserve_stored_settings(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "run.py").write_text("import json,sys,os; print(json.dumps([sys.argv[1:],os.getcwd(),os.environ['GLOBAL_KEY'],os.environ['LOCAL'],json.load(sys.stdin)]))", encoding="utf-8")
    config = AppConfig.model_validate({"plugins": {"python": {"enabled": True, "settings": {
        "versions": [{"id": "selected", "executable": "{{ payload.executable }}"}, {"id": "unused", "executable": "{{ payload.not_for_this_action }}"}],
        "arguments": ["{{ payload.flag }}"], "cwd": "{{ payload.cwd }}", "env": {"GLOBAL_{{ payload.key }}": "{{ payload.value }}"},
    }}}, "webhook": {"script": {"actions": [{"type": "plugin", "plugin": "python", "templates_enabled": True, "settings": {
        "version": "selected", "script_path": "{{ payload.script }}", "arguments": ["{{ payload.value }}", "{{ payload.absent }}"],
        "env": {"LOCAL": "{{ payload.value }}"}, "stdin_from_payload": True,
    }}]}}, "security": {}})
    store = Store(tmp_path / "catalog.sqlite3", config.general, tmp_path)
    store.initialize(config)
    _, current = store.snapshot()
    before = catalog_data(current)
    monkeypatch.chdir(tmp_path.parent)
    payload = {"executable": sys.executable, "flag": "-u", "cwd": "work", "key": "KEY", "script": "run.py", "value": "Привет & literal"}
    result = execute_action(current.webhook["script"].actions[0], payload, current.plugins)
    arguments, cwd, global_value, local_value, stdin = json.loads(result["stdout"])
    assert arguments == [payload["value"], ""] and Path(cwd) == work
    assert global_value == local_value == payload["value"] and stdin == payload
    assert catalog_data(current) == before
    assert catalog_data(store.snapshot()[1]) == before


def test_powershell_templates_cover_named_parameters_and_global_argv(tmp_path, monkeypatch):
    captured = []
    monkeypatch.setattr(actions, "_execute_command", lambda action, payload, **kw: captured.append(action) or {"type": "command", "exit_code": 0})
    action = PluginAction(plugin="powershell", templates_enabled=True, settings={"version": "selected", "script_path": "{{ payload.script }}",
        "parameters": [{"name": "{{ payload.parameter }}", "value": "{{ payload.value }}"}]})
    action._base_dir = tmp_path
    plugins = {"powershell": PluginConfig(enabled=True, settings={"versions": [{"id": "selected", "executable": sys.executable}, {"id": "unused", "executable": "{{ payload.not_for_this_action }}"}], "arguments": ["{{ payload.flag }}"]})}
    execute_action(action, {"script": "test.ps1", "parameter": "Target", "value": "-- ; $(literal)", "flag": "-NoProfile"}, plugins)
    assert captured[0].command == [sys.executable, "-NoProfile", "-File", str(tmp_path / "test.ps1"), "-Target:-- ; $(literal)"]


def test_vsphere_templates_render_credentials_and_vm_name_in_isolated_copy(monkeypatch):
    received = []
    def run(action, settings, detail, payload, command):
        received.append((settings.vcenters[0].url, settings.vcenters[0].username, settings.vcenters[0].password, detail.vm_name))
        return {"operation": detail.operation, "changed": False, "power_state": "POWERED_ON"}
    monkeypatch.setitem(PLUGIN_REGISTRY, "vsphere", replace(PLUGIN_REGISTRY["vsphere"], execute=run))
    plugins = {"vsphere": PluginConfig(enabled=True, settings={"vcenters": [
        {"id": "prod", "url": "{{ payload.url }}", "username": "{{ payload.user }}", "password": "{{ payload.secret }}"},
        {"id": "unused", "url": "{{ payload.other_url }}", "username": "{{ payload.other_user }}", "password": "{{ payload.other_secret }}"},
    ]})}
    before = deepcopy(plugins["vsphere"].settings)
    action = PluginAction(plugin="vsphere", templates_enabled=True, settings={"vcenter": "prod", "operation": "power_on", "vm_name": "{{ payload.vm }}"})
    execute_action(action, {"url": "https://vc.example", "user": "service", "secret": "private-secret", "vm": "server-01"}, plugins)
    assert received == [("https://vc.example", "service", "private-secret", "server-01")]
    assert plugins["vsphere"].settings == before


def test_redacted_templated_vcenter_identity_roundtrip_preserves_secret_but_change_requires_new():
    before = {"vsphere": {"enabled": False, "settings": {"vcenters": [{"id": "prod", "url": "{{ payload.url }}", "username": "service", "password": "stored-secret"}]}}}
    public = public_plugins(before)
    assert restore_passwords(public, before) == before
    public["vsphere"]["settings"]["vcenters"][0]["url"] = "{{ payload.other_url }}"
    with pytest.raises(ConfigError):
        restore_passwords(public, before)


def test_disabled_plugin_skips_templates_without_logging_or_execution(caplog):
    action = PluginAction(plugin="python", templates_enabled=True, settings={"version": "missing", "script_path": "{{ missing() }}"})
    caplog.set_level(logging.WARNING, logger="hookbox.templates")
    result = execute_action(action, {}, {"python": PluginConfig(enabled=False)})
    assert result["reason"] == "plugin_disabled"
    assert not caplog.records


def test_future_plugin_text_settings_use_common_renderer_without_dispatcher_changes(monkeypatch):
    class Settings(StrictModel):
        prefix: str
    class Detail(StrictModel):
        text: str
        values: dict[str, str]
    received = []
    def run(action, settings, detail, payload, command):
        received.append((settings.prefix, detail.text, detail.values))
        return {}
    monkeypatch.setitem(PLUGIN_REGISTRY, "future", replace(PLUGIN_REGISTRY["python"], id="future", settings_model=Settings,
        action_model=Detail, execute=run, template_scope=None, validate_references=lambda *_: None,
        resolve_settings=lambda *_: None, resolve_action=lambda *_: None))
    action = PluginAction(plugin="future", templates_enabled=True, settings={"text": "Hello {{ payload.name }}", "values": {"{{ payload.key }}": "{{ payload.missing }}"}})
    execute_action(action, {"name": "world", "key": "dynamic"}, {"future": PluginConfig(enabled=True, settings={"prefix": "{{ payload.name }}"})})
    assert received == [("world", "Hello world", {"dynamic": ""})]


def test_webhook_template_warning_is_visible_only_to_admin_in_panel_log(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "PASSWORD_ITERATIONS", 1000)
    calls = []
    monkeypatch.setattr(actions, "_execute_command", lambda action, payload, **kw: calls.append(action.command) or {"type": "command", "exit_code": 0})
    token = "template-webhook-token"
    config = AppConfig.model_validate({"webhook": {"example": {"actions": [{"type": "command", "templates_enabled": True, "command": ["unused", "{{ payload.missing }}"]}]}},
        "security": {"roles": {"run": ["example"]}, "users": {"caller": {"roles": ["run"]}}, "tokens": {"caller": {"user": "caller", "sha256": hashlib.sha256(token.encode()).hexdigest()}}}})
    store = Store(tmp_path / "catalog.sqlite3", config.general, tmp_path)
    store.initialize(config)
    admin.reset_admin_password(store, "template-admin-password")
    with TestClient(create_app(config, store)) as client:
        assert client.get("/admin/api/logs").status_code == 401
        assert client.post("/hooks/example", json={"private": "payload-secret"}).status_code == 401
        assert not calls
        response = client.post("/hooks/example", headers={"Authorization": f"Bearer {token}"}, json={"private": "payload-secret"})
        assert response.status_code == 200 and calls == [["unused", ""]]
        request_id = response.json()["request_id"]
        assert client.get("/admin/api/logs", headers={"Authorization": f"Bearer {token}"}).status_code == 401
        assert client.post("/admin/api/login", json={"username": "admin", "password": "template-admin-password"}).status_code == 200
        response = client.get("/admin/api/logs?limit=1000")
        assert response.status_code == 200
        assert any(entry["logger"] == "hookbox.templates" and entry["level"] == "WARNING" for entry in response.json()["entries"])
        assert any(request_id in entry["message"] and "webhook.example" in entry["message"] for entry in response.json()["entries"])
        assert "payload-secret" not in response.text and token not in response.text
