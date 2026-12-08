"""Templated fields remain raw until one concrete validation before execution."""

from copy import deepcopy
from pathlib import Path

from pydantic import ValidationError
import pytest
import yaml

from hookbox.config import AppConfig, CommandAction, HttpAction, PluginAction, load_config
from hookbox.plugins import (
    PLUGIN_REGISTRY, PowerShellActionSettings, PowerShellSettings, PythonActionSettings,
    PythonSettings, resolve_plugin_paths,
)
from hookbox.vsphere import VCenterConfig, VSphereActionSettings, resolve_vsphere_settings


CONCRETE = {"rendered": True}


def test_template_execution_is_explicit_and_preserves_existing_action_defaults():
    assert not CommandAction(command=["unused"]).templates_enabled
    assert not HttpAction(url="https://example.test").templates_enabled
    assert not PluginAction(plugin="future").templates_enabled
    assert CommandAction(command=["unused"], templates_enabled=True).templates_enabled


def test_http_url_and_header_fields_defer_constraints_only_for_unrendered_text():
    data = {"url": "{{ payload.url }}", "headers": {"{{ payload.header }}": "{{ payload.value }}"}}
    action = HttpAction.model_validate(data)
    assert action.url == data["url"]
    with pytest.raises(ValidationError):
        HttpAction.model_validate(data, context=CONCRETE)
    for headers in ({"Bad key": "literal"}, {"X-Value": "line\nbreak"}, {"X-Value": "Привет"}):
        with pytest.raises(ValidationError):
            HttpAction(url="https://example.test", headers=headers)
    with pytest.raises(ValidationError):
        HttpAction.model_validate({"url": "https://example.test", "headers": {"X": "{{ value }}\r\ninjected"}}, context=CONCRETE)


def test_malformed_template_can_be_saved_for_runtime_warning_and_empty_replacement():
    assert HttpAction(url="{{ payload.").url == "{{ payload."
    assert PowerShellActionSettings(version="ps7", script_path="{{ broken").script_path == "{{ broken"
    assert VCenterConfig(id="vc", url="{{ broken", username="svc", password="secret").url == "{{ broken"


def test_template_paths_preserve_bracket_keys_and_windows_backslashes_verbatim(tmp_path):
    value = r"C:\Scripts\{{ payload['a/b'] }}"
    action = PythonActionSettings(version="py", script_path=value, cwd="{{ payload.cwd }}")
    assert isinstance(action.script_path, str) and action.script_path == value
    assert action.cwd == "{{ payload.cwd }}"
    settings = PythonSettings(versions=[{"id": "py", "executable": "{{ payload.exe }}"}], cwd="{{ payload.default_cwd }}")
    assert settings.versions[0].executable == "{{ payload.exe }}"
    with pytest.raises(ValidationError):
        PythonSettings.model_validate(settings.model_dump(mode="json"), context=CONCRETE)
    concrete = PythonActionSettings.model_validate({"version": "py", "script_path": "literal{{name}}.py"}, context=CONCRETE)
    assert isinstance(concrete.script_path, Path)


def test_template_script_paths_and_powershell_parameter_names_are_concretely_checked():
    action = PowerShellActionSettings(version="ps", script_path="{{ payload.script }}", parameters=[{"name": "{{ payload.parameter }}", "value": "{{ payload.value }}"}])
    assert action.parameters[0].name == "{{ payload.parameter }}"
    with pytest.raises(ValidationError):
        PowerShellActionSettings.model_validate(action.model_dump(mode="json"), context=CONCRETE)
    with pytest.raises(ValidationError):
        PythonActionSettings.model_validate({"version": "py", "script_path": "bad.exe"}, context=CONCRETE)


@pytest.mark.parametrize("model", [PowerShellSettings, PythonSettings])
def test_host_argument_validation_runs_again_after_templates_are_rendered(model):
    assert model(arguments=["{{ payload.option }}"]).arguments == ["{{ payload.option }}"]
    with pytest.raises(ValidationError):
        model.model_validate({"arguments": ["-c"]}, context=CONCRETE)
    with pytest.raises(ValidationError):
        model.model_validate({"arguments": ["{{ payload.option }}"]}, context=CONCRETE)


def test_environment_keys_are_text_fields_but_concrete_invalid_names_are_rejected():
    source = {"{{ payload.key }}": "{{ payload.value }}"}
    assert PythonSettings(env=source).env == source
    assert CommandAction(command=["unused"], env=source).env == source
    with pytest.raises(ValidationError):
        PythonSettings.model_validate({"env": {"bad=name": "value"}}, context=CONCRETE)
    with pytest.raises(ValidationError):
        CommandAction.model_validate({"command": ["unused"], "env": {"": "value"}}, context=CONCRETE)


def test_vcenter_and_vm_text_fields_accept_templates_without_relaxing_concrete_security():
    value = VCenterConfig(id="vc", url="{{ payload.vcenter }}", username="{{ payload.username }}", password="{{ payload.password }}", ca_file="{{ payload.ca }}")
    assert value.url == "{{ payload.vcenter }}"
    resolve_vsphere_settings(type("Settings", (), {"vcenters": [value]})(), Path.cwd())
    assert value.ca_file == "{{ payload.ca }}"
    with pytest.raises(ValidationError):
        VCenterConfig.model_validate(value.model_dump(mode="json"), context=CONCRETE)
    with pytest.raises(ValidationError):
        VCenterConfig(id="vc", url="http://untrusted.test", username="svc", password="secret")
    assert VSphereActionSettings(vcenter="vc", operation="power_on", vm_name="{{ payload.vm }}").vm_name == "{{ payload.vm }}"
    assert VSphereActionSettings(vcenter="vc", operation="power_off", vm_name_source="payload", vm_name_pointer="{{ payload.pointer }}").vm_name_pointer == "{{ payload.pointer }}"


def test_selectors_and_ids_are_not_template_expressions():
    with pytest.raises(ValidationError):
        PluginAction(plugin="{{ payload.plugin }}")
    with pytest.raises(ValidationError):
        PythonActionSettings(version="{{ payload.version }}", script_path="x.py")
    with pytest.raises(ValidationError):
        VSphereActionSettings(vcenter="{{ payload.center }}", operation="power_on", vm_name="x")
    with pytest.raises(ValidationError):
        VSphereActionSettings(vcenter="vc", operation="{{ payload.operation }}", vm_name="x")


def test_unresolved_paths_survive_yaml_loading_with_execution_directory_metadata(tmp_path):
    path = tmp_path / "config.yaml"
    data = {
        "webhook": {"run": {"actions": [
            {"type": "command", "command": ["unused"], "cwd": "{{ payload.cwd }}"},
            {"type": "plugin", "plugin": "python", "settings": {"version": "py", "script_path": "{{ payload['a/b'] }}", "cwd": "{{ payload.cwd }}"}},
        ]}},
        "security": {},
        "plugins": {"python": {"enabled": False, "settings": {"versions": [{"id": "py", "executable": "{{ payload.exe }}"}], "cwd": "{{ payload.base }}"}}},
    }
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    config = load_config(path)
    actions = config.webhook["run"].actions
    assert actions[0].cwd == "{{ payload.cwd }}" and actions[0]._base_dir == tmp_path
    assert actions[1]._base_dir == tmp_path
    assert actions[1].settings["script_path"] == "{{ payload['a/b'] }}"
    assert config.plugins["python"].settings["cwd"] == "{{ payload.base }}"
    assert resolve_plugin_paths(config, tmp_path) is config
    assert "_base_dir" not in str(config.model_dump())


def test_plain_paths_still_resolve_against_configuration_directory(tmp_path):
    data = {"plugins": {"python": {"settings": {"versions": [{"id": "py", "executable": str(tmp_path / "python.exe")}]}}}, "webhook": {"run": {"actions": [{"type": "plugin", "plugin": "python", "settings": {"version": "py", "script_path": "script.py"}}]}}, "security": {}}
    config = AppConfig.model_validate(data)
    resolve_plugin_paths(config, tmp_path)
    assert config.webhook["run"].actions[0].settings["script_path"] == str(tmp_path / "script.py")


@pytest.mark.parametrize("provider_id,collection,selector", [
    ("powershell", "versions", "version"), ("python", "versions", "version"),
    ("vsphere", "vcenters", "vcenter"),
])
def test_template_scope_keeps_only_selected_record_without_mutating_saved_settings(provider_id, collection, selector):
    settings = {
        collection: [
            {"id": "chosen", "executable": "literal.exe", "env": {"VALUE": "kept"}},
            {"id": "unused", "executable": "{{ payload.missing }}"},
        ],
        "cwd": "{{ payload.cwd }}",
    }
    original = deepcopy(settings)
    scoped = PLUGIN_REGISTRY[provider_id].template_scope(settings, {selector: "chosen"})
    assert [entry["id"] for entry in scoped[collection]] == ["chosen"]
    assert scoped["cwd"] == "{{ payload.cwd }}"
    scoped[collection][0]["env"]["VALUE"] = "changed"
    assert settings == original
