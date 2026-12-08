"""vSphere 8 VM power operations over the current HTTPS /api surface."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import ssl
from typing import Any, Literal
from urllib.parse import quote, urlsplit

from pydantic import Field, ValidationInfo, field_validator, model_validator

from .config import FilePath, PluginAction, StrictModel, is_template


_ID = r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"
_MAX_RESPONSE_BYTES = 1_048_576
_VM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")
_POWER_STATES = {"POWERED_ON", "POWERED_OFF", "SUSPENDED"}


def _name(value: str) -> str:
    if not value.strip() or len(value) > 1024 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("Expected a nonempty VM name without control characters")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError("Invalid VM name") from None
    return value


class VCenterConfig(StrictModel):
    id: str = Field(pattern=_ID, max_length=128)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    url: str
    username: str = Field(min_length=1, max_length=1024, repr=False)
    password: str = Field(min_length=1, max_length=4096, repr=False)
    verify_tls: Literal[True] = True
    ca_file: FilePath | None = None

    @field_validator("url")
    @classmethod
    def https_origin(cls, value: str, info: ValidationInfo) -> str:
        if is_template(value, info):
            return value
        try:
            parsed = urlsplit(value)
            port = parsed.port
            hostname = parsed.hostname
            if (parsed.scheme != "https" or not hostname or port == 0
                    or parsed.username is not None or parsed.password is not None
                    or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
                    or "?" in value or "#" in value or "\\" in value
                    or any(char.isspace() or ord(char) < 32 for char in value)
                    or "%" in hostname):
                raise ValueError("Invalid vCenter HTTPS origin")
            host = f"[{hostname}]" if ":" in hostname else hostname.encode("idna").decode("ascii").lower()
            return "https://" + host + (f":{port}" if port not in {None, 443} else "")
        except (ValueError, UnicodeError):
            raise ValueError("Expected a vCenter HTTPS origin without path or credentials") from None

    @field_validator("username")
    @classmethod
    def valid_username(cls, value: str, info: ValidationInfo) -> str:
        if is_template(value, info):
            return value
        if not value.strip() or ":" in value or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Invalid vCenter username")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ValueError("Invalid vCenter username") from None
        return value

    @field_validator("password")
    @classmethod
    def valid_password(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Invalid vCenter password")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ValueError("Invalid vCenter password") from None
        return value


class VSphereSettings(StrictModel):
    vcenters: list[VCenterConfig] = Field(default_factory=list)

    @field_validator("vcenters")
    @classmethod
    def unique_centers(cls, value: list[VCenterConfig]) -> list[VCenterConfig]:
        if len({center.id.casefold() for center in value}) != len(value):
            raise ValueError("vCenter identifiers must be unique")
        return value


class VSphereActionSettings(StrictModel):
    vcenter: str = Field(pattern=_ID, max_length=128)
    operation: Literal["power_on", "power_off"]
    vm_name_source: Literal["manual", "payload"] = "manual"
    vm_name: str | None = None
    vm_name_pointer: str | None = None

    @field_validator("vm_name")
    @classmethod
    def valid_name(cls, value: str | None, info: ValidationInfo) -> str | None:
        return value if value is None or is_template(value, info) else _name(value)

    @field_validator("vm_name_pointer")
    @classmethod
    def json_pointer(cls, value: str | None, info: ValidationInfo) -> str | None:
        if is_template(value, info):
            return value
        if value is not None and (
            len(value) > 2048 or (value and not value.startswith("/"))
            or len(value.split("/")) > 65 or re.search(r"~(?![01])", value)
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
        ):
            raise ValueError("Expected a JSON Pointer")
        return value

    @model_validator(mode="after")
    def source_fields(self) -> VSphereActionSettings:
        if self.vm_name_source == "manual":
            if self.vm_name is None or self.vm_name_pointer is not None:
                raise ValueError("Manual VM selection requires only a VM name")
        elif self.vm_name is not None or self.vm_name_pointer is None:
            raise ValueError("Payload VM selection requires only a JSON Pointer")
        return self


def validate_vsphere_references(settings: VSphereSettings, action: VSphereActionSettings) -> None:
    if not any(center.id == action.vcenter for center in settings.vcenters):
        raise ValueError("vSphere action refers to an unknown vCenter")


def resolve_vsphere_settings(settings: VSphereSettings, base: Path) -> None:
    for center in settings.vcenters:
        if center.ca_file is not None and not (isinstance(center.ca_file, str) and is_template(center.ca_file)):
            center.ca_file = (base / center.ca_file).resolve()


def resolve_vsphere_action(action: VSphereActionSettings, base: Path) -> None:
    pass


def _payload_name(action: VSphereActionSettings, payload: Any) -> str:
    from .actions import ActionError

    if action.vm_name_source == "manual":
        return action.vm_name
    value = payload
    try:
        for encoded in action.vm_name_pointer.split("/")[1:] if action.vm_name_pointer else []:
            token = encoded.replace("~1", "/").replace("~0", "~")
            if isinstance(value, dict):
                value = value[token]
            elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", token):
                value = value[int(token)]
            else:
                raise ValueError("Invalid payload selection")
        if not isinstance(value, str):
            raise ValueError("VM name is not a string")
        return _name(value)
    except (KeyError, IndexError, ValueError, TypeError):
        raise ActionError("vsphere_payload", "Payload does not contain a valid VM name at the configured path.", 422) from None


def _failure(status: int, login: bool = False):
    from .actions import ActionError

    if status == 401:
        return ActionError("vsphere_authentication", "vCenter authentication failed." if login else "vCenter session is no longer authorized.")
    if status == 403:
        return ActionError("vsphere_permission", "vCenter account does not have the required permission.")
    return ActionError("vsphere_http", "vCenter returned an unsuccessful response.")


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate response key")
        result[key] = value
    return result


def _invalid_number(value):
    raise ValueError("Non-finite JSON number")


async def _request(client, method: str, path: str, limit: int, *, token: str | None = None,
                   auth=None, params=None, success=(200,), allow_already=False):
    """Read bounded identity-encoded JSON, never expose an upstream error body."""
    from .actions import ActionError

    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if token is not None:
        headers["vmware-api-session-id"] = token
    async with client.stream(method, path, headers=headers, auth=auth, params=params) as response:
        if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
            raise ActionError("vsphere_response", "vCenter returned an unsupported response encoding.")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > limit:
                raise ActionError("vsphere_response_limit", "vCenter response exceeded the configured byte limit.")
            body.extend(chunk)
        status = response.status_code
        data = None
        if body:
            try:
                data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_invalid_number)
            except (ValueError, RecursionError):
                if status in success:
                    raise ActionError("vsphere_response", "vCenter returned an invalid JSON response.") from None
        if status not in success:
            if allow_already and status == 400 and isinstance(data, dict) and data.get("error_type") == "ALREADY_IN_DESIRED_STATE":
                return False
            raise _failure(status, login=method == "POST" and path == "/api/session")
        return data


def _power_state(value) -> str:
    from .actions import ActionError

    if not isinstance(value, dict) or not isinstance(value.get("state"), str) or value["state"] not in _POWER_STATES:
        raise ActionError("vsphere_response", "vCenter returned an invalid VM power state.")
    return value["state"]


async def _operate(client, action: PluginAction, detail: VSphereActionSettings, center: VCenterConfig,
                   vm_name: str, limit: int, session: list) -> dict:
    import httpx
    from .actions import ActionError

    token = await _request(client, "POST", "/api/session", limit,
                           auth=httpx.BasicAuth(center.username, center.password), success=(200, 201))
    if not isinstance(token, str) or not token or len(token) > 4096 or any(ord(char) < 33 or ord(char) > 126 for char in token):
        raise ActionError("vsphere_response", "vCenter returned an invalid session token.")
    session.append(token)
    version = await _request(client, "GET", "/api/appliance/system/version", limit, token=token)
    if not isinstance(version, dict) or not isinstance(version.get("version"), str):
        raise ActionError("vsphere_version", "Unable to verify the vCenter version; only vSphere 8 is supported.")
    if not re.fullmatch(r"8\.[0-9]+(?:\.[0-9]+)*", version["version"]):
        raise ActionError("vsphere_version", "Only vSphere 8 is supported.")
    machines = await _request(client, "GET", "/api/vcenter/vm", limit, token=token, params={"names": vm_name})
    if not isinstance(machines, list) or any(not isinstance(vm, dict) for vm in machines):
        raise ActionError("vsphere_response", "vCenter returned an invalid VM list.")
    matches = [vm for vm in machines if vm.get("name") == vm_name]
    if not matches:
        raise ActionError("vsphere_vm_not_found", "No accessible virtual machine has the configured name.", 404)
    if len(matches) != 1:
        raise ActionError("vsphere_vm_ambiguous", "Multiple accessible virtual machines have that name; use a unique name.", 409)
    identifier = matches[0].get("vm")
    if not isinstance(identifier, str) or not _VM_ID.fullmatch(identifier):
        raise ActionError("vsphere_response", "vCenter returned an invalid VM identifier.")
    path = "/api/vcenter/vm/" + quote(identifier, safe="") + "/power"
    desired = "POWERED_ON" if detail.operation == "power_on" else "POWERED_OFF"
    state = _power_state(await _request(client, "GET", path, limit, token=token))
    if state == desired:
        return {"operation": detail.operation, "changed": False, "power_state": state}
    changed = await _request(client, "POST", path, limit, token=token,
                             params={"action": "start" if detail.operation == "power_on" else "stop"},
                             success=(204,), allow_already=True)
    # A successful power call is not a claim that the guest OS is ready. Read
    # the actual vCenter power state and wait only with GETs, never retry POST.
    while True:
        state = _power_state(await _request(client, "GET", path, limit, token=token))
        if state == desired:
            return {"operation": detail.operation, "changed": changed is not False, "power_state": state}
        await asyncio.sleep(0.2)


async def _execute_async(action: PluginAction, settings: VSphereSettings,
                         detail: VSphereActionSettings, vm_name: str) -> dict:
    import httpx
    from .actions import ActionError

    center = next(center for center in settings.vcenters if center.id == detail.vcenter)
    try:
        verify = ssl.create_default_context(cafile=str(center.ca_file)) if center.ca_file is not None else True
    except (OSError, ValueError):
        raise ActionError("vsphere_tls", "The configured vCenter CA certificate cannot be loaded.") from None
    session = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + action.timeout_seconds
    # Reserve a small part of the same deadline for session invalidation even
    # when a power operation times out. Failed logout never masks its result.
    cleanup_reserve = min(1.0, action.timeout_seconds * 0.5)
    limit = min(action.max_output_bytes, _MAX_RESPONSE_BYTES)
    async with httpx.AsyncClient(base_url=center.url, verify=verify, timeout=action.timeout_seconds,
                                 follow_redirects=False, trust_env=False) as client:
        try:
            return await asyncio.wait_for(_operate(client, action, detail, center, vm_name, limit, session),
                                          max(0.000001, action.timeout_seconds - cleanup_reserve))
        except (TimeoutError, httpx.TimeoutException):
            raise ActionError("action_timeout", "vSphere action exceeded its timeout.", 504) from None
        except httpx.HTTPError:
            raise ActionError("vsphere_network", "vCenter request could not be completed.") from None
        finally:
            remaining = deadline - loop.time()
            if session and remaining > 0:
                try:
                    await asyncio.wait_for(_request(client, "DELETE", "/api/session", limit, token=session[0], success=(204,)), remaining)
                except (ActionError, httpx.HTTPError, TimeoutError):
                    pass


def execute_vsphere(action: PluginAction, settings: VSphereSettings,
                    detail: VSphereActionSettings, payload: Any, run_command) -> dict:
    # Resolve all payload data before the first network request. It can select
    # only a VM name, never a vCenter, URL, operation or authentication method.
    return asyncio.run(_execute_async(action, settings, detail, _payload_name(detail, payload)))
