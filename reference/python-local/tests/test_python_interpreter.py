"""Python interpreter execution and bounded, non-executing discovery."""

from contextlib import nullcontext
import json
import os
from pathlib import Path, PureWindowsPath
import sys
from types import SimpleNamespace
import venv

import pytest
from pydantic import ValidationError
import yaml

from hookbox import actions, python_discovery as discovery
from hookbox.actions import ActionError, execute_action
from hookbox.config import AppConfig, PluginAction, PluginConfig, load_config
from hookbox.plugins import (
    InterpreterSettings, InterpreterVersion, PLUGIN_REGISTRY, PythonActionSettings,
    PythonSettings, PythonVersion, plugin_metadata, resolve_plugin_paths,
)


def settings(**changes):
    return {"versions": [{"id": "current", "name": "Python", "executable": sys.executable}], **changes}


def action(script="script.py", **changes):
    return PluginAction(plugin="python", settings={"version": "current", "script_path": str(script), **changes})


def run(script, payload=None, plugin=None, **changes):
    return execute_action(action(script, **changes), payload, {"python": PluginConfig(enabled=True, settings=plugin or settings())})


def test_python_metadata_uses_shared_interpreter_layer_and_own_defaults():
    assert issubclass(PythonVersion, InterpreterVersion)
    assert issubclass(PythonSettings, InterpreterSettings)
    providers = {item["id"]: item for item in plugin_metadata()}
    assert providers["python"]["category"] == providers["powershell"]["category"] == "interpreter"
    assert providers["python"]["action_name"] == "Скрипт Python"
    assert providers["python"]["can_discover"]
    assert providers["python"]["default_settings"] == {"versions": [], "arguments": ["-u"], "cwd": None, "env": {}}
    assert providers["powershell"]["default_settings"]["arguments"] == ["-NoProfile", "-NonInteractive"]
    assert "parameters" not in providers["python"]["action_schema"]["properties"]
    assert "arguments" in providers["python"]["action_schema"]["properties"]


@pytest.mark.parametrize("arguments", [
    ["-c", "print('bad')"], ["-m", "module"], ["-"], ["other.py"], ["--"],
    ["-i"], ["-E"], ["-I"], ["-X"], ["-X", "utf8=0"], ["-W"], ["-W", "-c"],
    ["-W", ""], ["-u\x00"], ["-u -B"], ["-X", "arbitrary=value"],
])
def test_python_host_arguments_cannot_replace_script_or_disable_environment(arguments):
    with pytest.raises(ValidationError):
        PythonSettings(arguments=arguments)


def test_python_host_options_accept_explicit_safe_options():
    arguments = ["-u", "-B", "-s", "-S", "-P", "-q", "-O", "-OO", "-W", "ignore::DeprecationWarning", "-X", "utf8=1", "-X", "faulthandler"]
    assert PythonSettings(arguments=arguments).arguments == arguments


@pytest.mark.parametrize("value", ["", "script.ps1", "script.py\x00", "script.pyw", "-"])
def test_python_requires_a_py_script(value):
    with pytest.raises(ValidationError):
        PythonActionSettings(version="current", script_path=value)


@pytest.mark.parametrize("value", [["bad\x00argument"], [3], [True]])
def test_python_script_arguments_are_literal_strings_without_nul(value):
    with pytest.raises(ValidationError):
        PythonActionSettings(version="current", script_path="script.py", arguments=value)


@pytest.mark.parametrize("value", [{"BAD=KEY": "x"}, {"": "x"}, {"KEY": "bad\x00value"}, {"KEY": 4}])
def test_python_environment_validation_matches_command_safety(value):
    with pytest.raises(ValidationError):
        PythonSettings(env=value)
    with pytest.raises(ValidationError):
        PythonActionSettings(version="current", script_path="script.py", env=value)


def test_python_references_are_checked_only_when_enabled():
    data = {"plugins": {"python": {"enabled": True, "settings": settings()}}, "webhook": {
        "script": {"actions": [action(version="removed").model_dump(mode="json")]},
    }, "security": {}}
    with pytest.raises(ValidationError):
        AppConfig.model_validate(data)
    data["plugins"]["python"]["enabled"] = False
    assert not AppConfig.model_validate(data).plugins["python"].enabled
    data["plugins"]["python"]["enabled"] = True
    data["webhook"]["script"]["actions"][0]["enabled"] = False
    assert not AppConfig.model_validate(data).webhook["script"].actions[0].enabled


def test_python_disabled_provider_and_action_do_not_execute(monkeypatch):
    monkeypatch.setattr(actions, "_execute_command", lambda *_args, **_kwargs: pytest.fail("disabled Python executed"))
    disabled = action()
    assert execute_action(disabled, {}, {})["reason"] == "plugin_disabled"
    disabled.enabled = False
    assert execute_action(disabled, {}, {"python": PluginConfig(enabled=True, settings=settings())})["reason"] == "action_disabled"


def test_python_paths_resolve_relative_to_config_without_rewriting_interpreter(tmp_path):
    executable = str(tmp_path / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
    data = {"plugins": {"python": {"settings": settings(cwd="default")}}, "webhook": {
        "script": {"actions": [action("scripts/test.py", cwd="override").model_dump(mode="json")]},
    }, "security": {}}
    data["plugins"]["python"]["settings"]["versions"][0]["executable"] = executable
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    config = load_config(path)
    assert config.plugins["python"].settings["versions"][0]["executable"] == executable
    assert config.plugins["python"].settings["cwd"] == str(tmp_path / "default")
    detail = config.webhook["script"].actions[0].settings
    assert detail["cwd"] == str(tmp_path / "override")
    assert detail["script_path"] == str(tmp_path / "scripts" / "test.py")
    assert "arguments" not in detail and "env" not in detail
    assert resolve_plugin_paths(config, tmp_path) is config


def test_real_python_receives_literal_arguments_and_unicode_json(tmp_path):
    script = tmp_path / "script with spaces.py"
    script.write_text("import json, sys\nprint(json.dumps({'argv':sys.argv[1:], 'payload':json.load(sys.stdin)}, ensure_ascii=False))", encoding="utf-8")
    marker = tmp_path / "injected"
    arguments = ["", "--", "-c", "a b", 'a "quoted" value', "trailing\\", "Привет 😀", "line one\nline two", f"; echo bad > {marker}", "$(throw 'bad')"]
    payload = {"value": "Привет 😀; shell text", "nested": [None, 1]}
    result = run(script, payload, arguments=arguments, stdin_from_payload=True)
    assert json.loads(result["stdout"]) == {"argv": arguments, "payload": payload}
    assert result["plugin"] == "python" and result["status"] == "ok" and result["exit_code"] == 0
    assert not marker.exists()


def test_real_python_uses_selected_virtual_environment_without_activation(tmp_path):
    environment = tmp_path / "environment with spaces"
    venv.EnvBuilder(with_pip=False).create(environment)
    executable = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    script = tmp_path / "environment.py"
    script.write_text("import json, sys\nprint(json.dumps({'prefix':sys.prefix,'executable':sys.executable}))", encoding="utf-8")
    plugin = {"versions": [{"id": "current", "executable": str(executable)}]}
    result = json.loads(run(script, plugin=plugin)["stdout"])
    assert Path(result["prefix"]) == environment
    assert Path(result["executable"]) == executable


def test_real_python_environment_overrides_working_directory_and_disabled_stdin(tmp_path, monkeypatch):
    monkeypatch.setenv("INHERITED_VALUE", "host")
    script = tmp_path / "env.py"
    script.write_text("import json, os, sys\nprint(json.dumps([os.getcwd(),os.environ['INHERITED_VALUE'],os.environ['GLOBAL_VALUE'],os.environ['OVERRIDE'],sys.stdin.read()]))", encoding="utf-8")
    default = tmp_path / "default"
    override = tmp_path / "override"
    default.mkdir()
    override.mkdir()
    plugin = settings(cwd=str(default), env={"GLOBAL_VALUE": "global", "OVERRIDE": "global"})
    result = json.loads(run(script, {"not": "forwarded"}, plugin=plugin, cwd=str(override), env={"OVERRIDE": "action"})["stdout"])
    assert Path(result[0]) == override
    assert result[1:] == ["host", "global", "action", ""]
    assert Path(json.loads(run(script, plugin=plugin)["stdout"])[0]) == default


@pytest.mark.parametrize("encoding", ["utf-8", "cp866", "cp1251"])
def test_python_configured_codec_and_ascii_json_preserve_unicode(tmp_path, encoding):
    script = tmp_path / "codec.py"
    script.write_text("import json, sys\nbody=json.load(sys.stdin)\nprint(body['value'])", encoding="utf-8")
    plugin = settings()
    plugin["versions"][0]["output_encoding"] = encoding
    assert run(script, {"value": "Привет"}, plugin=plugin, stdin_from_payload=True)["stdout"].strip() == "Привет"


def test_python_runtime_bounds_output_timeout_and_sanitizes_nonzero_exit(tmp_path):
    script = tmp_path / "bounded.py"
    script.write_text("import sys\nsys.stdout.write('x'*10000)", encoding="utf-8")
    item = action(script)
    item.max_output_bytes = 31
    plugins = {"python": PluginConfig(enabled=True, settings=settings())}
    result = execute_action(item, None, plugins)
    assert result["stdout"] == "x" * 31 and result["output_truncated"]
    script.write_text("import sys\nprint('private secret')\nsys.exit(12)", encoding="utf-8")
    with pytest.raises(ActionError) as error:
        execute_action(item, None, plugins)
    assert error.value.code == "command_failed" and "secret" not in str(error.value)
    script.write_text("import time\ntime.sleep(10)", encoding="utf-8")
    item.timeout_seconds = 0.2
    with pytest.raises(ActionError) as error:
        execute_action(item, None, plugins)
    assert error.value.code == "action_timeout"


def test_python_discovery_standard_windows_roots_and_config_virtual_environment(tmp_path, monkeypatch):
    visited = []
    monkeypatch.setattr(discovery, "_install_folders", lambda root, platform: visited.append(root) or iter([]))
    env = {"LOCALAPPDATA": "C:/Local", "ProgramFiles": "C:/Programs", "SystemDrive": "D:"}
    paths = list(discovery._standard_candidates("win32", env, tmp_path))
    assert str(PureWindowsPath(str(tmp_path / ".venv")) / "Scripts/python.exe") in paths
    assert str(PureWindowsPath("C:/Local/Python/bin/python.exe")) in paths
    assert str(PureWindowsPath("C:/Local/Programs/Python")) in visited
    assert "C:/Programs" in visited and "D:/" in visited


def test_python_discovery_only_scans_immediate_python_install_folders(tmp_path, monkeypatch):
    root = tmp_path / "installations"
    for name in ("Python311", "Python 3.14", "unrelated"):
        (root / name).mkdir(parents=True)
    (root / "unrelated" / "Python399").mkdir()
    monkeypatch.setattr(discovery.os, "walk", lambda *_: pytest.fail("recursive discovery forbidden"))
    monkeypatch.setattr(Path, "rglob", lambda *_: pytest.fail("recursive discovery forbidden"))
    paths = list(discovery._install_folders(str(root), "win32"))
    assert paths == [str(PureWindowsPath(str(root)) / name / "python.exe") for name in ("Python 3.14", "Python311")]


def test_python_discovery_bounds_path_and_installation_entries(monkeypatch):
    paths = list(discovery._path_candidates("linux", {"PATH": ":".join(f"/tools/{number}" for number in range(1000))}))
    assert not any("/tools/64/" in path for path in paths)
    assert "/tools/0/python3.14" in paths
    visited = []
    def entries():
        for number in range(1000):
            visited.append(number)
            yield SimpleNamespace(name="Python3" + str(number), is_dir=lambda **_: True)
    monkeypatch.setattr(discovery.os, "scandir", lambda *_: nullcontext(entries()))
    assert len(list(discovery._install_folders("/known", "linux"))) == discovery._MAX_INSTALL_ENTRIES
    assert len(visited) == discovery._MAX_INSTALL_ENTRIES


def test_python_discovery_ignores_relative_network_and_current_directory_path_entries():
    assert list(discovery._path_candidates("linux", {"PATH": ":.:relative://server/share"})) == []
    assert list(discovery._path_candidates("win32", {"PATH": ';.;relative;C:relative;\\\\server\\share'})) == []


@pytest.mark.parametrize("error", [PermissionError("private path"), ValueError("invalid path"), RuntimeError("symlink loop")])
def test_python_discovery_skips_unavailable_paths(monkeypatch, tmp_path, error):
    def unavailable(*_, **__):
        raise error
    monkeypatch.setattr(discovery.shutil, "which", unavailable)
    assert discovery._available_executable(str(tmp_path / "python.exe"), sys.platform) is None


def test_python_discovery_keeps_virtual_environment_path_without_resolving_it(tmp_path, monkeypatch):
    root = tmp_path / ".venv"
    binary = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"never executed")
    binary.chmod(0o700)
    (root / "pyvenv.cfg").write_text("home = base")
    monkeypatch.setattr(discovery.shutil, "which", lambda candidate, **_: candidate)
    monkeypatch.setattr(Path, "resolve", lambda *_args, **_kwargs: Path(sys.executable))
    executable, identity, environment = discovery._available_executable(str(binary), sys.platform)
    assert executable == binary
    assert environment == root
    assert str(root).casefold() in identity.casefold()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink-based virtual environment")
def test_python_discovery_distinguishes_symlinked_venv_from_base_python(tmp_path):
    environment = tmp_path / ".venv"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)
    venv_executable = environment / "bin/python"
    virtual = discovery._available_executable(str(venv_executable), sys.platform)
    base = discovery._available_executable(str(Path(sys.executable).resolve()), sys.platform)
    assert virtual[0] == venv_executable
    assert virtual[1] != base[1]


def test_python_discovery_stable_unique_results_and_context_callback(tmp_path, monkeypatch):
    exe = Path(sys.executable)
    monkeypatch.setattr(discovery, "_standard_candidates", lambda platform, environ, base: iter([str(exe), str(exe)]))
    monkeypatch.setattr(discovery, "_path_candidates", lambda *_: iter([]))
    versions = discovery.discover_python(tmp_path)
    assert len(versions) == 1
    assert versions == discovery.discover_python(tmp_path)
    PythonSettings(versions=versions)
    calls = []
    monkeypatch.setattr(discovery, "discover_python", lambda base=None: calls.append(base) or [])
    assert PLUGIN_REGISTRY["python"].discover_context(tmp_path) == []
    assert calls == [tmp_path]


def test_real_python_discovery_finds_running_environment_and_only_existing_executables(tmp_path):
    versions = discovery.discover_python(tmp_path)
    PythonSettings(versions=versions)
    assert any(os.path.samefile(item["executable"], sys.executable) for item in versions)
    assert all(Path(item["executable"]).is_file() for item in versions)
