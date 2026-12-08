"""Group grants must compose with direct grants without bypassing token scopes."""

import hashlib

from fastapi.testclient import TestClient
import pytest
import yaml

from hookbox.app import create_app
from hookbox.config import AppConfig, ConfigError, load_config
from hookbox.security import authenticate, is_allowed


def grouped_configuration():
    hooks = {
        name: {"actions": [{"type": "command", "command": ["unused", name]}]}
        for name in ("echo", "health", "deploy", "outsider", "disabled")
    }
    hooks["echo"]["groups"] = ["diagnostics"]
    hooks["health"]["groups"] = ["diagnostics", "overlapping", "echo"]
    hooks["deploy"]["groups"] = ["overlapping"]
    hooks["disabled"]["groups"] = ["diagnostics"]
    hooks["disabled"]["enabled"] = False
    roles = {
        "echo_only": ["echo"],
        "diagnostic": {"groups": ["diagnostics"]},
        "deploy_only": {"webhooks": ["deploy"]},
        "mixed": {"webhooks": ["deploy"], "groups": ["diagnostics"]},
        "empty": {},
        "name_collision": {"groups": ["echo"]},
        "all_hooks": {"webhooks": ["*"]},
    }
    tokens = {}
    for token, scoped_roles in (
        ("full", None), ("scoped", ["echo_only"]), ("group", ["diagnostic"]),
        ("mixed", ["mixed"]), ("empty", ["empty"]),
        ("collision", ["name_collision"]), ("multiple", ["diagnostic", "deploy_only"]),
        ("none", []),
    ):
        tokens[token] = {"user": "alice", "sha256": hashlib.sha256(token.encode()).hexdigest()}
        if scoped_roles is not None:
            tokens[token]["roles"] = scoped_roles
    tokens["admin"] = {"user": "admin", "sha256": hashlib.sha256(b"admin").hexdigest()}
    return {
        "general": {},
        "webhook": hooks,
        "security": {
            "roles": roles,
            "users": {
                "alice": {"roles": [name for name in roles if name != "all_hooks"]},
                "admin": {"roles": ["all_hooks"]},
            },
            "tokens": tokens,
        },
    }


def load_yaml(tmp_path, data):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_config(path)


def test_yaml_loads_legacy_direct_and_structured_group_roles_together(tmp_path):
    config = load_yaml(tmp_path, grouped_configuration())
    assert config.security.roles["echo_only"].webhooks == ["echo"]
    assert config.security.roles["echo_only"].groups == []
    assert config.security.roles["diagnostic"].webhooks == []
    assert config.security.roles["diagnostic"].groups == ["diagnostics"]
    assert config.webhook["echo"].groups == ["diagnostics"]
    assert config.webhook["health"].groups == ["diagnostics", "overlapping", "echo"]
    assert config.webhook["outsider"].groups == []
    assert config.security.roles["empty"].webhooks == []
    assert config.security.roles["empty"].groups == []


@pytest.mark.parametrize("token,allowed", [
    ("scoped", {"echo"}),
    ("group", {"echo", "health", "disabled"}),
    ("mixed", {"echo", "health", "disabled", "deploy"}),
    ("multiple", {"echo", "health", "disabled", "deploy"}),
    ("full", {"echo", "health", "disabled", "deploy"}),
    ("empty", set()), ("none", set()),
    ("collision", {"health"}),
    ("admin", {"echo", "health", "disabled", "deploy", "outsider"}),
])
def test_permission_union_and_token_scoping(token, allowed):
    config = AppConfig.model_validate(grouped_configuration())
    principal = authenticate(config.security, token)
    assert principal is not None
    assert {
        name for name, hook in config.webhook.items()
        if is_allowed(config.security, principal, name, webhook_groups=hook.groups)
    } == allowed


def test_overlapping_groups_do_not_execute_the_same_action_twice(monkeypatch):
    data = grouped_configuration()
    data["security"]["roles"]["diagnostic"]["groups"].append("overlapping")
    calls = []
    monkeypatch.setattr("hookbox.app.execute_action", lambda action, payload: calls.append(action.command[-1]) or {"type": "command", "exit_code": 0})
    with TestClient(create_app(AppConfig.model_validate(data))) as client:
        response = client.post("/hooks/health", headers={"Authorization": "Bearer group"})
    assert response.status_code == 200
    assert calls == ["health"]


def test_group_permission_uses_current_membership():
    config = AppConfig.model_validate(grouped_configuration())
    principal = authenticate(config.security, "group")
    outsider = config.webhook["outsider"]
    echo = config.webhook["echo"]
    assert not is_allowed(config.security, principal, "outsider", webhook_groups=outsider.groups)
    outsider.groups.append("diagnostics")
    assert is_allowed(config.security, principal, "outsider", webhook_groups=outsider.groups)
    echo.groups.remove("diagnostics")
    assert not is_allowed(config.security, principal, "echo", webhook_groups=echo.groups)


@pytest.mark.parametrize("group_name", ["", "*", "bad group", "../group", "_group", "group\n"])
def test_rejects_invalid_group_names(tmp_path, group_name):
    data = grouped_configuration()
    data["webhook"]["echo"]["groups"].append(group_name)
    with pytest.raises(ConfigError):
        load_yaml(tmp_path, data)


@pytest.mark.parametrize("groups", [
    "diagnostics", {"diagnostics": []}, [["diagnostics"]], [None], [1], None,
    ["diagnostics", "diagnostics"],
])
def test_rejects_malformed_hook_groups(tmp_path, groups):
    data = grouped_configuration()
    data["webhook"]["echo"]["groups"] = groups
    with pytest.raises(ConfigError):
        load_yaml(tmp_path, data)


@pytest.mark.parametrize("role", [
    {"groups": ["missing"]}, {"groups": ["*"]}, {"groups": "diagnostics"},
    {"webhooks": ["missing"]}, {"webhooks": "echo"}, {"hooks": ["echo"]},
])
def test_rejects_invalid_structured_role_and_references(tmp_path, role):
    data = grouped_configuration()
    data["security"]["roles"]["invalid"] = role
    with pytest.raises(ConfigError):
        load_yaml(tmp_path, data)


@pytest.mark.parametrize("keep_hook_groups", [False, True])
def test_rejects_legacy_central_groups_even_when_hook_groups_are_present(tmp_path, keep_hook_groups):
    data = grouped_configuration()
    data["security"]["webhook_groups"] = {"diagnostics": ["echo", "health"]}
    if not keep_hook_groups:
        for hook in data["webhook"].values():
            hook.pop("groups", None)
    with pytest.raises(ConfigError, match=r"security\.webhook_groups: extra_forbidden"):
        load_yaml(tmp_path, data)


def test_role_group_must_belong_to_at_least_one_hook(tmp_path):
    data = grouped_configuration()
    for hook in data["webhook"].values():
        if "diagnostics" in hook.get("groups", []):
            hook["groups"].remove("diagnostics")
    with pytest.raises(ConfigError):
        load_yaml(tmp_path, data)


def test_group_declared_only_on_disabled_hook_is_valid(tmp_path):
    data = grouped_configuration()
    data["webhook"]["disabled"]["groups"].append("disabled_only")
    data["security"]["roles"]["disabled_runner"] = {"groups": ["disabled_only"]}
    assert load_yaml(tmp_path, data).security.roles["disabled_runner"].groups == ["disabled_only"]


@pytest.mark.parametrize("group_name", ["maintenance", "Maintenance", "group_1", "group-1", "group.1", "1"])
def test_hook_can_declare_valid_group_without_any_role_reference(tmp_path, group_name):
    data = grouped_configuration()
    data["webhook"]["outsider"]["groups"] = [group_name]
    config = load_yaml(tmp_path, data)
    principal = authenticate(config.security, "full")
    assert config.webhook["outsider"].groups == [group_name]
    assert not is_allowed(config.security, principal, "outsider", webhook_groups=config.webhook["outsider"].groups)


def test_explicit_empty_and_omitted_hook_groups_both_mean_no_membership(tmp_path):
    data = grouped_configuration()
    data["webhook"]["outsider"]["groups"] = []
    del data["webhook"]["deploy"]["groups"]
    config = load_yaml(tmp_path, data)
    assert config.webhook["outsider"].groups == []
    assert config.webhook["deploy"].groups == []
    config.webhook["outsider"].groups.append("diagnostics")
    assert config.webhook["deploy"].groups == []


def test_group_grant_without_target_membership_denies_by_default():
    config = AppConfig.model_validate(grouped_configuration())
    principal = authenticate(config.security, "group")
    assert not is_allowed(config.security, principal, "echo")


def test_legacy_role_names_a_hook_not_a_group_with_the_same_name(tmp_path):
    data = grouped_configuration()
    data["security"]["roles"]["legacy"] = ["diagnostics"]
    with pytest.raises(ConfigError):
        load_yaml(tmp_path, data)


def test_token_cannot_acquire_a_group_role_not_assigned_to_user(tmp_path):
    data = grouped_configuration()
    data["security"]["roles"]["foreign_role"] = {"groups": ["diagnostics"]}
    data["security"]["tokens"]["scoped"]["roles"] = ["foreign_role"]
    with pytest.raises(ConfigError):
        load_yaml(tmp_path, data)


@pytest.mark.parametrize("token,successes", [
    ("scoped", {"echo"}), ("group", {"echo", "health"}),
    ("mixed", {"echo", "health", "deploy"}),
])
def test_http_authorization_enforces_direct_group_and_mixed_grants(monkeypatch, token, successes):
    calls = []
    monkeypatch.setattr("hookbox.app.execute_action", lambda action, payload: calls.append(action.command[-1]) or {"type": "command", "exit_code": 0})
    with TestClient(create_app(AppConfig.model_validate(grouped_configuration()))) as client:
        for hook in ("echo", "health", "deploy", "outsider"):
            response = client.post(f"/hooks/{hook}", headers={"Authorization": f"Bearer {token}"}, json={})
            assert response.status_code == (200 if hook in successes else 403)
    assert calls == [hook for hook in ("echo", "health", "deploy", "outsider") if hook in successes]


@pytest.mark.parametrize("disabled", ["user", "token"])
def test_disabled_identity_cannot_use_group_permissions(monkeypatch, disabled):
    data = grouped_configuration()
    if disabled == "user":
        data["security"]["users"]["alice"]["enabled"] = False
    else:
        data["security"]["tokens"]["group"]["enabled"] = False
    monkeypatch.setattr("hookbox.app.execute_action", lambda *args: pytest.fail("Disabled identity executed a hook"))
    with TestClient(create_app(AppConfig.model_validate(data))) as client:
        assert client.post("/hooks/echo", headers={"Authorization": "Bearer group"}).status_code == 401


def test_group_access_does_not_enable_disabled_hook(monkeypatch):
    monkeypatch.setattr("hookbox.app.execute_action", lambda *args: pytest.fail("Disabled hook executed"))
    with TestClient(create_app(AppConfig.model_validate(grouped_configuration()))) as client:
        assert client.post("/hooks/disabled", headers={"Authorization": "Bearer group"}).status_code == 404


def test_request_payload_cannot_supply_group_membership(monkeypatch):
    monkeypatch.setattr("hookbox.app.execute_action", lambda *args: pytest.fail("Payload granted unauthorized access"))
    with TestClient(create_app(AppConfig.model_validate(grouped_configuration()))) as client:
        response = client.post(
            "/hooks/outsider", headers={"Authorization": "Bearer group"},
            json={"groups": ["diagnostics"], "webhook": {"outsider": {"groups": ["diagnostics"]}}},
        )
    assert response.status_code == 403


def test_http_authorization_reads_membership_from_the_target_hook(monkeypatch):
    config = AppConfig.model_validate(grouped_configuration())
    calls = []
    monkeypatch.setattr("hookbox.app.execute_action", lambda action, payload: calls.append(action.command[-1]) or {"type": "command", "exit_code": 0})
    with TestClient(create_app(config)) as client:
        headers = {"Authorization": "Bearer group"}
        assert client.post("/hooks/outsider", headers=headers).status_code == 403
        config.webhook["outsider"].groups.append("diagnostics")
        assert client.post("/hooks/outsider", headers=headers).status_code == 200
        config.webhook["echo"].groups.clear()
        assert client.post("/hooks/echo", headers=headers).status_code == 403
    assert calls == ["outsider"]
