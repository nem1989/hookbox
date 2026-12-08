"""Plugin configuration and literal, bounded PowerShell execution regressions."""

import base64
from pathlib import Path
import shutil
import sys

import pytest
from pydantic import ValidationError
import yaml

from hookbox import actions
from hookbox.actions import ActionError, execute_action
from hookbox.config import AppConfig, CommandAction, PluginAction, PluginConfig, load_config
from hookbox.plugins import (
    ActionPlugin, PLUGIN_REGISTRY, PowerShellActionSettings, PowerShellSettings,
    PowerShellVersion, plugin_metadata, resolve_plugin_paths,
)


def ps_settings(tmp_path, **changes):
    return {"versions": [{"id": "ps7", "name": "PowerShell 7", "executable": str(tmp_path / "pwsh.exe")}], **changes}


def ps_action(**changes):
    return PluginAction(plugin="powershell", settings={"version": "ps7", "script_path": "scripts/test.ps1", **changes})


def config_data(tmp_path, enabled=True):
    return {
        "plugins": {"powershell": {"enabled": enabled, "settings": ps_settings(tmp_path)}},
        "webhook": {"test": {"actions": [ps_action().model_dump(mode="json")]}},
        "security": {},
    }


def test_plugin_defaults_and_metadata_do_not_enable_execution():
    assert AppConfig().plugins == {}
    assert not PluginConfig().enabled
    meta = next(item for item in plugin_metadata() if item["id"] == "powershell")
    assert meta["action_name"] == "Скрипт PowerShell"
    assert meta["default_settings"] == {"versions": [], "arguments": ["-NoProfile", "-NonInteractive"], "cwd": None}
    assert "script_path" in meta["action_schema"]["properties"]
    assert "versions" in meta["settings_schema"]["properties"]


def test_registry_can_add_an_action_provider_without_changing_action_union(tmp_path, monkeypatch):
    def run(action, settings, detail, payload, command):
        return {"answer": payload}

    monkeypatch.setitem(PLUGIN_REGISTRY, "test-provider", ActionPlugin(
        id="test-provider", name="Test", description="Test provider", action_name="Test action",
        settings_model=PowerShellSettings, action_model=PowerShellActionSettings,
        validate_references=lambda *_: None, execute=run,
        resolve_settings=lambda *_: None, resolve_action=lambda *_: None,
    ))
    action = PluginAction(plugin="test-provider", settings={"version": "anything", "script_path": "x.ps1"})
    data = {"plugins": {"test-provider": {"enabled": True}}, "webhook": {"test": {"actions": [action]}}, "security": {}}
    config = AppConfig.model_validate(data)
    assert execute_action(action, {"literal": "payload"}, config.plugins) == {
        "type": "plugin", "plugin": "test-provider", "status": "ok", "answer": {"literal": "payload"},
    }


def test_metadata_is_available_before_required_plugin_settings_are_configured(monkeypatch):
    # This model has required version/script_path fields and no zero-arg ctor.
    provider = PLUGIN_REGISTRY["powershell"]
    monkeypatch.setitem(PLUGIN_REGISTRY, "required-settings", ActionPlugin(
        id="required-settings", name="Required settings", description="Unconfigured provider",
        action_name="Required action", settings_model=PowerShellActionSettings,
        action_model=PowerShellActionSettings, validate_references=provider.validate_references,
        execute=provider.execute, resolve_settings=provider.resolve_settings, resolve_action=provider.resolve_action,
    ))
    metadata = next(item for item in plugin_metadata() if item["id"] == "required-settings")
    assert metadata["default_settings"] == {}
    assert "version" in metadata["settings_schema"]["required"]


def test_enabled_powershell_requires_existing_version_reference(tmp_path):
    data = config_data(tmp_path)
    data["webhook"]["test"]["actions"][0]["settings"]["version"] = "removed"
    with pytest.raises(ValidationError):
        AppConfig.model_validate(data)
    data["plugins"]["powershell"]["enabled"] = False
    assert not AppConfig.model_validate(data).plugins["powershell"].enabled
    data["plugins"].clear()
    assert AppConfig.model_validate(data).plugins == {}


def test_disabled_individual_action_can_keep_removed_version(tmp_path):
    data = config_data(tmp_path)
    data["webhook"]["test"]["actions"][0]["enabled"] = False
    data["plugins"]["powershell"]["settings"]["versions"] = []
    assert not AppConfig.model_validate(data).webhook["test"].actions[0].enabled


def test_unknown_provider_survives_when_disabled_but_cannot_be_enabled():
    data = {"plugins": {"not-installed": {"settings": {"retained": "value"}}}, "webhook": {
        "test": {"actions": [{"type": "plugin", "plugin": "not-installed", "settings": {"retained": True}}]},
    }, "security": {}}
    assert AppConfig.model_validate(data).plugins["not-installed"].settings == {"retained": "value"}
    data["plugins"]["not-installed"]["enabled"] = True
    with pytest.raises(ValidationError):
        AppConfig.model_validate(data)


@pytest.mark.parametrize("identifier", ["", "bad plugin", "../evil", "__invalid"])
def test_invalid_plugin_identifiers_rejected(identifier):
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"plugins": {identifier: {}}})
    with pytest.raises(ValidationError):
        PluginAction(plugin=identifier)


@pytest.mark.parametrize("executable", ["pwsh", "relative/pwsh.exe", "", "\x00invalid", "/tmp/tool.cmd", "/tmp/script.ps1"])
def test_executable_requires_absolute_native_path(executable):
    with pytest.raises(ValidationError):
        PowerShellVersion(id="test", executable=executable)


def test_windows_absolute_executable_can_be_retained_on_other_platforms():
    assert str(PowerShellVersion(id="test", executable=r"C:\Program Files\PowerShell\7\pwsh.exe").executable).endswith("pwsh.exe")


@pytest.mark.parametrize("arguments", [
    ["-Command", "Write-Output bad"], ["-c", "bad"], ["-EncodedCommand", "bad"],
    ["-EncodedArguments", "bad"], ["-File", "other.ps1"], ["-NoExit"],
    ["-InputFormat"], ["-OutputFormat", "XML"], ["-ExecutionPolicy", "invalid"],
    ["-NoProfile -NonInteractive"], ["-NoProfile\x00"], ["other.ps1"],
])
def test_host_arguments_cannot_override_script_or_change_mode(arguments):
    with pytest.raises(ValidationError):
        PowerShellSettings(arguments=arguments)


def test_safe_host_options_are_case_insensitive():
    arguments = ["-noprofile", "-NoLogo", "-STA", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", "-InputFormat", "Text", "-OutputFormat", "Text", "-WindowStyle", "Hidden"]
    assert PowerShellSettings(arguments=arguments).arguments == arguments


def test_versions_and_parameters_have_case_insensitive_unique_ids(tmp_path):
    version = {"id": "ps7", "executable": str(tmp_path / "pwsh.exe")}
    with pytest.raises(ValidationError):
        PowerShellSettings(versions=[version, {**version, "id": "PS7"}])
    with pytest.raises(ValidationError):
        PowerShellActionSettings(version="ps7", script_path="x.ps1", parameters=[{"name": "Value", "value": "a"}, {"name": "value", "value": "b"}])


@pytest.mark.parametrize("name,value", [("-Name", "x"), ("Name:bad", "x"), ("Name;bad", "x"), ("", "x"), ("X", "a\x00b"), ("X", 3), ("X", True)])
def test_parameter_names_are_safe_and_values_are_strings(name, value):
    with pytest.raises(ValidationError):
        PowerShellActionSettings(version="ps7", script_path="x.ps1", parameters=[{"name": name, "value": value}])


@pytest.mark.parametrize("script", ["-", "", "test.txt", "path.ps1\x00", "script.psm1"])
def test_action_requires_script_file(script):
    with pytest.raises(ValidationError):
        PowerShellActionSettings(version="ps7", script_path=script)


def test_disabled_plugin_and_disabled_action_never_call_executor(tmp_path, monkeypatch):
    def forbidden(*_, **__):
        pytest.fail("disabled plugin executed")

    monkeypatch.setattr(actions, "_execute_command", forbidden)
    action = PluginAction(plugin="powershell", settings={"not": "valid or runnable"})
    for plugins in (None, {}, {"powershell": PluginConfig(enabled=False)}):
        assert execute_action(action, {}, plugins) == {"type": "plugin", "plugin": "powershell", "status": "skipped", "reason": "plugin_disabled"}
    action.enabled = False
    assert execute_action(action, {}, {"powershell": PluginConfig(enabled=True)})["reason"] == "action_disabled"


def test_command_construction_is_literal_and_reuses_execution_limits(tmp_path, monkeypatch):
    captured = {}
    def capture(action, payload, **kwargs):
        captured.update(action=action, payload=payload, kwargs=kwargs)
        return {"type": "command", "stdout": "done", "exit_code": 0}

    monkeypatch.setattr(actions, "_execute_command", capture)
    action = ps_action(parameters=[{"name": "Name", "value": ' a "quoted" ; $env:PATH & b\\ '}, {"name": "Empty", "value": ""}], cwd="override", stdin_from_payload=True)
    action.timeout_seconds = 2.5
    action.max_output_bytes = 123
    settings = ps_settings(tmp_path, cwd="default", arguments=["-NoProfile"])
    settings["versions"][0]["output_encoding"] = "cp866"
    plugins = {"powershell": PluginConfig(enabled=True, settings=settings)}
    result = execute_action(action, {"payload": "literal"}, plugins)
    prepared = captured["action"]
    assert prepared.command == [str(tmp_path / "pwsh.exe"), "-NoProfile", "-File", str(Path("scripts/test.ps1")), '-Name: a "quoted" ; $env:PATH & b\\ ', "-Empty:"]
    assert prepared.cwd == Path("override")
    assert prepared.stdin_from_payload and prepared.timeout_seconds == 2.5 and prepared.max_output_bytes == 123
    assert captured["kwargs"] == {"output_encoding": "cp866", "ascii_payload": True}
    assert captured["payload"] == {"payload": "literal"}
    assert result == {"type": "plugin", "plugin": "powershell", "status": "ok", "stdout": "done", "exit_code": 0}


def test_default_cwd_is_used_and_payload_is_not_forwarded_by_default(tmp_path, monkeypatch):
    def capture(action, payload, **kwargs):
        assert action.cwd == tmp_path
        assert not action.stdin_from_payload
        return {}
    monkeypatch.setattr(actions, "_execute_command", capture)
    assert execute_action(ps_action(), {}, {"powershell": PluginConfig(enabled=True, settings=ps_settings(tmp_path, cwd=str(tmp_path)))})["status"] == "ok"


def test_yaml_and_snapshot_path_helper_resolve_against_config_directory(tmp_path, monkeypatch):
    data = config_data(tmp_path)
    data["plugins"]["powershell"]["settings"]["cwd"] = "default-dir"
    data["webhook"]["test"]["actions"][0]["settings"]["cwd"] = "action-dir"
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.chdir(tmp_path.parent)
    config = load_config(config_file)
    assert config.plugins["powershell"].settings["cwd"] == str(tmp_path / "default-dir")
    assert config.webhook["test"].actions[0].settings["cwd"] == str(tmp_path / "action-dir")
    assert config.webhook["test"].actions[0].settings["script_path"] == str(tmp_path / "scripts" / "test.ps1")
    assert resolve_plugin_paths(config, tmp_path) is config
    omitted = AppConfig.model_validate(config_data(tmp_path))
    resolve_plugin_paths(omitted, tmp_path)
    assert omitted.plugins["powershell"].settings["cwd"] == str(tmp_path)
    assert "arguments" not in omitted.plugins["powershell"].settings
    assert "parameters" not in omitted.webhook["test"].actions[0].settings


def test_plugin_runtime_configuration_errors_are_sanitized(tmp_path):
    with pytest.raises(ActionError) as error:
        execute_action(ps_action(version="secret-nonexistent"), {}, {"powershell": PluginConfig(enabled=True, settings=ps_settings(tmp_path))})
    assert error.value.code == "plugin_configuration"
    assert "secret" not in error.value.message
    with pytest.raises(ActionError) as error:
        execute_action(PluginAction(plugin="missing"), {}, {"missing": PluginConfig(enabled=True)})
    assert error.value.code == "plugin_unavailable"


def test_missing_powershell_executable_is_sanitized(tmp_path):
    with pytest.raises(ActionError) as error:
        execute_action(ps_action(), {}, {"powershell": PluginConfig(enabled=True, settings=ps_settings(tmp_path))})
    assert error.value.code == "command_failed"
    assert str(tmp_path) not in str(error.value)


@pytest.mark.parametrize("encoding", ["utf-8", "cp866", "cp1251"])
def test_command_capture_can_decode_legacy_powershell_output(encoding):
    expected = "Привет"
    prepared = CommandAction(command=[sys.executable, "-c", f"import sys; sys.stdout.buffer.write({expected.encode(encoding)!r}); sys.stderr.buffer.write({expected.encode(encoding)!r})"], stdin_from_payload=False)
    result = actions._execute_command(prepared, {}, output_encoding=encoding)
    assert result["stdout"] == expected
    assert result["stderr"] == expected


HOSTS = list(dict.fromkeys(path for candidate in ("powershell.exe", "pwsh.exe", "pwsh") if (path := shutil.which(candidate))))


@pytest.mark.parametrize("host", HOSTS or [None])
@pytest.mark.parametrize("value", ["hello world", 'a "quoted" value', '"', "ends with space ", "C:\\folder with spaces\\", "", "-OtherParameter", "--", "$false", "-File", "--%", "Привет мир", 'literal $env:PATH; $(throw "bad") & | > file', "line one\nline two"])
def test_real_powershell_preserves_literal_named_string_parameters(tmp_path, host, value):
    if host is None:
        pytest.skip("PowerShell is not installed")
    script = tmp_path / "script with spaces.ps1"
    script.write_text("param([AllowEmptyString()][string]$Value)\n[Console]::Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Value)))", encoding="utf-8")
    settings = {"versions": [{"id": "installed", "executable": host}], "arguments": ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"], "cwd": str(tmp_path)}
    action = ps_action(version="installed", script_path=str(script), parameters=[{"name": "Value", "value": value}])
    result = execute_action(action, {"cannot": "be interpreted"}, {"powershell": PluginConfig(enabled=True, settings=settings)})
    assert base64.b64decode(result["stdout"]).decode("utf-8") == value
    assert result["stderr"] == ""


@pytest.mark.parametrize("host", HOSTS or [None])
def test_real_powershell_can_read_unicode_json_payload_with_default_input_encoding(tmp_path, host):
    if host is None:
        pytest.skip("PowerShell is not installed")
    script = tmp_path / "stdin.ps1"
    script.write_text("$body = [Console]::In.ReadToEnd()\n$parsed = ConvertFrom-Json -InputObject $body\n[Console]::Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($parsed.value)))", encoding="utf-8")
    plugin = PluginConfig(enabled=True, settings={"versions": [{"id": "installed", "executable": host}], "arguments": ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]})
    action = ps_action(version="installed", script_path=str(script), stdin_from_payload=True)
    expected = "Привет мир 😀 $env:PATH; $(throw 'bad')"
    result = execute_action(action, {"value": expected}, {"powershell": plugin})
    assert base64.b64decode(result["stdout"]).decode("utf-8") == expected
    action.settings["stdin_from_payload"] = False
    script.write_text("[Console]::Write([Console]::In.ReadToEnd().Length)", encoding="utf-8")
    assert execute_action(action, {"value": expected}, {"powershell": plugin})["stdout"] == "0"


@pytest.mark.parametrize("host", HOSTS or [None])
def test_real_powershell_enforces_timeout_output_limit_and_exit_errors(tmp_path, host):
    if host is None:
        pytest.skip("PowerShell is not installed")
    script = tmp_path / "test.ps1"
    plugin = PluginConfig(enabled=True, settings={"versions": [{"id": "installed", "executable": host}], "arguments": ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]})
    action = ps_action(version="installed", script_path=str(script))
    script.write_text("[Console]::Write('x' * 1000)", encoding="utf-8")
    action.max_output_bytes = 32
    result = execute_action(action, {}, {"powershell": plugin})
    assert result["stdout"] == "x" * 32 and result["output_truncated"]
    script.write_text("exit 12", encoding="utf-8")
    with pytest.raises(ActionError) as error:
        execute_action(action, {}, {"powershell": plugin})
    assert error.value.code == "command_failed"
    script.write_text("Start-Sleep -Seconds 10", encoding="utf-8")
    action.timeout_seconds = 0.2
    with pytest.raises(ActionError) as error:
        execute_action(action, {}, {"powershell": plugin})
    assert error.value.code == "action_timeout"
