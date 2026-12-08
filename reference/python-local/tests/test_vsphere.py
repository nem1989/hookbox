"""vSphere 8 uses bounded, authenticated REST requests and explicit VM selection."""

import asyncio
import base64
import gzip
import json
import time

import httpx
import pytest
from pydantic import ValidationError

from hookbox.actions import ActionError, execute_action
from hookbox.config import AppConfig, PluginAction, PluginConfig
from hookbox.plugins import plugin_metadata
from hookbox.vsphere import (
    VCenterConfig, VSphereActionSettings, VSphereSettings, _payload_name,
    resolve_vsphere_settings,
)


PASSWORD = "private-vcenter-password"
SESSION = "private-vcenter-session"


def center(**changes):
    return {"id": "production", "name": "Production", "url": "https://vcenter.test",
            "username": "automation@vsphere.local", "password": PASSWORD, **changes}


def action(**changes):
    return PluginAction(plugin="vsphere", settings={"vcenter": "production", "operation": "power_on",
                        "vm_name_source": "manual", "vm_name": "application VM", **changes})


def config(centers=None, enabled=True):
    return {"vsphere": PluginConfig(enabled=enabled, settings={"vcenters": centers or [center()]})}


class Server:
    def __init__(self, *, state="POWERED_OFF", version="8.0.3.00400", name="application VM", host="vcenter.test"):
        self.state = state
        self.version = version
        self.name = name
        self.host = host
        self.calls = []
        self.machines = [{"vm": "vm-42", "name": name, "power_state": state}]
        self.override = None

    async def handle(self, request):
        self.calls.append(request)
        assert request.url.host == self.host
        assert request.headers["accept-encoding"] == "identity"
        assert "/rest/" not in request.url.path
        if request.method == "POST" and request.url.path == "/api/session":
            assert request.headers["authorization"] == "Basic " + base64.b64encode(("automation@vsphere.local:" + PASSWORD).encode()).decode()
            assert "vmware-api-session-id" not in request.headers
        else:
            assert "authorization" not in request.headers
            assert request.headers["vmware-api-session-id"] == SESSION
        if self.override is not None:
            response = await self.override(request)
            if response is not None:
                return response
        if request.method == "POST" and request.url.path == "/api/session":
            return httpx.Response(201, json=SESSION)
        if request.method == "DELETE" and request.url.path == "/api/session":
            return httpx.Response(204)
        if request.url.path == "/api/appliance/system/version":
            return httpx.Response(200, json={"version": self.version, "product": "VMware vCenter Server"})
        if request.url.path == "/api/vcenter/vm":
            assert request.url.params.multi_items() == [("names", self.name)]
            return httpx.Response(200, json=self.machines)
        if request.url.path == "/api/vcenter/vm/vm-42/power":
            if request.method == "GET":
                return httpx.Response(200, json={"state": self.state})
            assert request.method == "POST"
            operation = request.url.params["action"]
            assert operation in {"start", "stop"}
            self.state = "POWERED_ON" if operation == "start" else "POWERED_OFF"
            return httpx.Response(204)
        pytest.fail("Unexpected vSphere request")

    def methods(self):
        return [(request.method, request.url.path) for request in self.calls]


def install(monkeypatch, server):
    original = httpx.AsyncClient
    options = []
    def client(**kwargs):
        options.append(kwargs.copy())
        kwargs["transport"] = httpx.MockTransport(server.handle)
        kwargs["verify"] = True
        return original(**kwargs)
    monkeypatch.setattr(httpx, "AsyncClient", client)
    return options


@pytest.mark.parametrize("operation,initial,desired", [
    ("power_on", "POWERED_OFF", "POWERED_ON"),
    ("power_off", "POWERED_ON", "POWERED_OFF"),
    ("power_on", "SUSPENDED", "POWERED_ON"),
    ("power_off", "SUSPENDED", "POWERED_OFF"),
])
def test_power_operations_use_only_modern_rest_and_confirm_observed_state(monkeypatch, operation, initial, desired):
    server = Server(state=initial)
    options = install(monkeypatch, server)
    result = execute_action(action(operation=operation), {"unrelated": "input"}, config())
    assert result == {"type": "plugin", "plugin": "vsphere", "status": "ok", "operation": operation,
                      "changed": True, "power_state": desired}
    assert server.methods() == [
        ("POST", "/api/session"), ("GET", "/api/appliance/system/version"),
        ("GET", "/api/vcenter/vm"), ("GET", "/api/vcenter/vm/vm-42/power"),
        ("POST", "/api/vcenter/vm/vm-42/power"), ("GET", "/api/vcenter/vm/vm-42/power"),
        ("DELETE", "/api/session"),
    ]
    assert options[0]["verify"] is True
    assert options[0]["trust_env"] is False and options[0]["follow_redirects"] is False
    assert PASSWORD not in json.dumps(result) and SESSION not in json.dumps(result)


@pytest.mark.parametrize("operation,state", [("power_on", "POWERED_ON"), ("power_off", "POWERED_OFF")])
def test_already_desired_state_is_successful_without_mutation(monkeypatch, operation, state):
    server = Server(state=state)
    install(monkeypatch, server)
    result = execute_action(action(operation=operation), None, config())
    assert result["changed"] is False and result["power_state"] == state
    assert [method for method, path in server.methods() if path.endswith("/power")] == ["GET"]
    assert server.methods()[-1] == ("DELETE", "/api/session")


@pytest.mark.parametrize("version", ["7.0.3", "6.7.0", "9.0.0", "8", "8-beta", "8.0.0 private", "unknown", None, 8])
def test_only_actual_major_eight_is_allowed_and_session_is_closed(monkeypatch, version):
    server = Server(version=version)
    install(monkeypatch, server)
    with pytest.raises(ActionError) as error:
        execute_action(action(), {}, config())
    assert error.value.code == "vsphere_version"
    assert server.methods() == [("POST", "/api/session"), ("GET", "/api/appliance/system/version"), ("DELETE", "/api/session")]
    assert "private" not in str(error.value)


def test_multiple_vcenters_select_only_the_configured_center(monkeypatch):
    server = Server(host="second.test")
    install(monkeypatch, server)
    execute_action(action(vcenter="second"), {"vcenter": "production", "operation": "power_off"},
                   config([center(), center(id="second", url="https://second.test")]))
    assert all(request.url.host == "second.test" for request in server.calls)
    assert server.state == "POWERED_ON"


def test_payload_name_is_exact_and_query_escaped_not_interpolated_into_path(monkeypatch):
    name = "folder / VM?name=x&names=other # Привет"
    server = Server(name=name)
    install(monkeypatch, server)
    result = execute_action(action(vm_name_source="payload", vm_name=None, vm_name_pointer="/event/vm"),
                            {"event": {"vm": name}, "url": "https://evil.test"}, config())
    assert result["power_state"] == "POWERED_ON"
    listing = next(request for request in server.calls if request.url.path == "/api/vcenter/vm")
    assert listing.url.params.multi_items() == [("names", name)]
    assert all(request.url.host == "vcenter.test" for request in server.calls)


@pytest.mark.parametrize("pointer,payload,expected", [
    ("/vm/name", {"vm": {"name": "a VM"}}, "a VM"),
    ("/a~1b/~0key", {"a/b": {"~key": "literal"}}, "literal"),
    ("/items/0", {"items": ["first"]}, "first"),
    ("/", {"": "empty key"}, "empty key"),
    ("", "root VM", "root VM"),
])
def test_json_pointer_supports_objects_arrays_escaping_and_root(pointer, payload, expected):
    detail = VSphereActionSettings(vcenter="production", operation="power_on", vm_name_source="payload", vm_name_pointer=pointer)
    assert _payload_name(detail, payload) == expected


@pytest.mark.parametrize("payload,pointer", [
    ({}, "/missing"), ({"vm": None}, "/vm"), ({"vm": 12}, "/vm"),
    ({"vm": True}, "/vm"), ({"vm": ["name"]}, "/vm"), ({"vm": ""}, "/vm"),
    ({"vm": "   "}, "/vm"), ({"vm": "bad\nname"}, "/vm"),
    ({"vm": "x" * 1025}, "/vm"), ({"vm": []}, "/vm/0"),
    ({"vm": ["name"]}, "/vm/-"), ({"vm": ["name"]}, "/vm/00"),
])
def test_bad_payload_fails_before_login_and_without_exposing_values(monkeypatch, payload, pointer):
    server = Server()
    options = install(monkeypatch, server)
    with pytest.raises(ActionError) as error:
        execute_action(action(vm_name_source="payload", vm_name=None, vm_name_pointer=pointer), payload, config())
    assert error.value.code == "vsphere_payload" and error.value.status_code == 422
    assert server.calls == [] and options == []


@pytest.mark.parametrize("machines,code,status", [
    ([], "vsphere_vm_not_found", 404),
    ([{"name": "different", "vm": "vm-42"}], "vsphere_vm_not_found", 404),
    ([{"name": "application VM", "vm": "vm-1"}, {"name": "application VM", "vm": "vm-2"}], "vsphere_vm_ambiguous", 409),
    ([{"name": "application VM", "vm": "../evil?x=1"}], "vsphere_response", 502),
    ([{"name": "application VM", "vm": ".."}], "vsphere_response", 502),
    ([{"name": "application VM", "vm": None}], "vsphere_response", 502),
    ({"unexpected": []}, "vsphere_response", 502),
    (["unexpected"], "vsphere_response", 502),
])
def test_vm_selection_is_unique_exact_and_requires_safe_identifier(monkeypatch, machines, code, status):
    server = Server()
    server.machines = machines
    install(monkeypatch, server)
    with pytest.raises(ActionError) as error:
        execute_action(action(), {}, config())
    assert error.value.code == code and error.value.status_code == status
    assert not any(path.endswith("/power") for _, path in server.methods())
    assert server.methods()[-1] == ("DELETE", "/api/session")


@pytest.mark.parametrize("status,code", [(401, "vsphere_authentication"), (403, "vsphere_permission"), (500, "vsphere_http"), (302, "vsphere_http")])
def test_login_errors_never_expose_upstream_body_or_follow_redirects(monkeypatch, status, code):
    server = Server()
    async def override(request):
        return httpx.Response(status, json={"secret": PASSWORD}, headers={"Location": "https://evil.test"})
    server.override = override
    install(monkeypatch, server)
    with pytest.raises(ActionError) as error:
        execute_action(action(), {}, config())
    assert error.value.code == code
    assert PASSWORD not in str(error.value) and "evil" not in str(error.value)
    assert len(server.calls) == 1


@pytest.mark.parametrize("status,code", [(401, "vsphere_authentication"), (403, "vsphere_permission"), (503, "vsphere_http")])
def test_authenticated_api_errors_close_session_and_do_not_power_vm(monkeypatch, status, code):
    server = Server()
    async def override(request):
        if request.url.path == "/api/appliance/system/version":
            return httpx.Response(status, json={"messages": [PASSWORD]})
    server.override = override
    install(monkeypatch, server)
    with pytest.raises(ActionError) as error:
        execute_action(action(), {}, config())
    assert error.value.code == code
    assert server.methods()[-1] == ("DELETE", "/api/session")
    assert not any(path.endswith("/power") for _, path in server.methods())


def test_racing_already_desired_state_is_verified_without_retrying_power(monkeypatch):
    server = Server()
    async def override(request):
        if request.method == "POST" and request.url.path.endswith("/power"):
            server.state = "POWERED_ON"
            return httpx.Response(400, json={"error_type": "ALREADY_IN_DESIRED_STATE"})
    server.override = override
    install(monkeypatch, server)
    result = execute_action(action(), {}, config())
    assert result["changed"] is False and result["power_state"] == "POWERED_ON"
    assert sum(method == "POST" and path.endswith("/power") for method, path in server.methods()) == 1


def test_post_network_error_is_not_retried_and_logout_failure_does_not_mask_it(monkeypatch):
    server = Server()
    async def override(request):
        if request.method == "POST" and request.url.path.endswith("/power"):
            raise httpx.ReadError("private network details")
        if request.method == "DELETE":
            return httpx.Response(500, json={"secret": SESSION})
    server.override = override
    install(monkeypatch, server)
    with pytest.raises(ActionError) as error:
        execute_action(action(), {}, config())
    assert error.value.code == "vsphere_network" and "private" not in str(error.value)
    assert sum(method == "POST" and path.endswith("/power") for method, path in server.methods()) == 1
    assert server.methods()[-1] == ("DELETE", "/api/session")


def test_confirmation_polling_uses_only_get_and_stays_within_total_deadline(monkeypatch):
    server = Server()
    async def override(request):
        if request.method == "POST" and request.url.path.endswith("/power"):
            return httpx.Response(204)  # The observed state never changes.
    server.override = override
    install(monkeypatch, server)
    prepared = action()
    prepared.timeout_seconds = 0.05
    start = time.monotonic()
    with pytest.raises(ActionError) as error:
        execute_action(prepared, {}, config())
    assert error.value.code == "action_timeout" and error.value.status_code == 504
    assert time.monotonic() - start < 0.5
    assert sum(method == "POST" and path.endswith("/power") for method, path in server.methods()) == 1
    assert server.methods()[-1] == ("DELETE", "/api/session")


def test_slow_response_times_out_and_cleanup_has_a_bounded_budget(monkeypatch):
    server = Server()
    async def override(request):
        if request.url.path == "/api/appliance/system/version" or request.method == "DELETE":
            await asyncio.sleep(5)
    server.override = override
    install(monkeypatch, server)
    prepared = action()
    prepared.timeout_seconds = 0.05
    start = time.monotonic()
    with pytest.raises(ActionError) as error:
        execute_action(prepared, {}, config())
    assert error.value.code == "action_timeout"
    assert time.monotonic() - start < 0.5


@pytest.mark.parametrize("response,code", [
    (httpx.Response(201, content=b"x" * 100), "vsphere_response_limit"),
    (httpx.Response(201, content=b"not json"), "vsphere_response"),
    (httpx.Response(201, json={"value": "token"}), "vsphere_response"),
    (httpx.Response(201, json="token\nprivate"), "vsphere_response"),
    (httpx.Response(201, content=gzip.compress(b'"token"'), headers={"Content-Encoding": "gzip"}), "vsphere_response"),
])
def test_login_response_is_bounded_modern_json_and_safe_for_headers(monkeypatch, response, code):
    server = Server()
    async def override(request):
        return response
    server.override = override
    install(monkeypatch, server)
    prepared = action()
    prepared.max_output_bytes = 32
    with pytest.raises(ActionError) as error:
        execute_action(prepared, {}, config())
    assert error.value.code == code


@pytest.mark.parametrize("state", [None, {}, [], 3, "UNKNOWN"])
def test_invalid_power_state_cannot_trigger_mutation(monkeypatch, state):
    server = Server()
    async def override(request):
        if request.url.path.endswith("/power"):
            return httpx.Response(200, json={"state": state})
    server.override = override
    install(monkeypatch, server)
    with pytest.raises(ActionError) as error:
        execute_action(action(), {}, config())
    assert error.value.code == "vsphere_response"
    assert not any(method == "POST" and path.endswith("/power") for method, path in server.methods())


def test_custom_ca_is_resolved_and_applied_without_disabling_tls(monkeypatch, tmp_path):
    from hookbox import vsphere
    settings = VSphereSettings(vcenters=[center(ca_file="certs/root.pem")])
    resolve_vsphere_settings(settings, tmp_path)
    expected = str(tmp_path / "certs" / "root.pem")
    contexts = []
    sentinel = object()
    monkeypatch.setattr(vsphere.ssl, "create_default_context", lambda **kwargs: contexts.append(kwargs) or sentinel)
    server = Server()
    options = install(monkeypatch, server)
    execute_action(action(), {}, config([settings.vcenters[0].model_dump(mode="json")]))
    assert contexts == [{"cafile": expected}]
    assert options[0]["verify"] is sentinel


def test_bad_ca_is_sanitized_before_credentials_are_sent(monkeypatch, tmp_path):
    server = Server()
    options = install(monkeypatch, server)
    with pytest.raises(ActionError) as error:
        execute_action(action(), {}, config([center(ca_file=str(tmp_path / "private-ca.pem"))]))
    assert error.value.code == "vsphere_tls" and "private-ca" not in str(error.value)
    assert options == [] and server.calls == []


@pytest.mark.parametrize("url", [
    "http://vcenter.test", "https://user:password@vcenter.test", "https://vcenter.test/api",
    "https://vcenter.test?x=1", "https://vcenter.test?", "https://vcenter.test#",
    "https://vcenter.test\\evil", "https://vcenter.test:0", "https://", "https://host\nname",
])
def test_vcenter_origin_requires_https_and_cannot_add_credentials_or_api_paths(url):
    with pytest.raises(ValidationError):
        VCenterConfig(**center(url=url))


def test_origin_normalization_and_private_model_repr():
    model = VCenterConfig(**center(url="https://VCENTER.test:443/"))
    assert model.url == "https://vcenter.test"
    assert PASSWORD not in repr(model) and "automation@" not in repr(model)
    with pytest.raises(ValidationError):
        VCenterConfig(**center(verify_tls=False))
    with pytest.raises(ValidationError):
        VSphereSettings(vcenters=[center(), center(id="PRODUCTION")])


@pytest.mark.parametrize("fields", [
    {"vm_name": None}, {"vm_name": ""}, {"vm_name": "bad\x00name"},
    {"vm_name_pointer": "/name"}, {"vm_name_source": "payload"},
    {"vm_name_source": "payload", "vm_name": None, "vm_name_pointer": "$.name"},
    {"vm_name_source": "payload", "vm_name": None, "vm_name_pointer": "/a~2b"},
    {"operation": "shutdown"}, {"operation": "reboot"},
])
def test_action_configuration_requires_exactly_one_valid_name_source(fields):
    with pytest.raises(ValidationError):
        VSphereActionSettings.model_validate(action(**fields).settings)


def test_enabled_reference_validation_and_disabled_plugin_execution(monkeypatch):
    data = {"plugins": {"vsphere": {"enabled": True, "settings": {"vcenters": [center()]}}},
            "webhook": {"power": {"actions": [action(vcenter="missing").model_dump(mode="json")]}}, "security": {}}
    with pytest.raises(ValidationError):
        AppConfig.model_validate(data)
    data["plugins"]["vsphere"]["enabled"] = False
    AppConfig.model_validate(data)
    server = Server()
    options = install(monkeypatch, server)
    result = execute_action(action(), {}, config(enabled=False))
    assert result["reason"] == "plugin_disabled" and server.calls == [] and options == []
    metadata = next(item for item in plugin_metadata() if item["id"] == "vsphere")
    assert metadata["category"] == "action" and metadata["default_settings"] == {"vcenters": []}
    assert not metadata["can_discover"]
