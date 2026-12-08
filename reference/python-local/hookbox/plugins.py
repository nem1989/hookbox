"""Trusted, installed action providers; plugin configuration never loads Python code."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
import re
from typing import Any, Callable, Literal

from pydantic import Field, ValidationError, ValidationInfo, field_validator

from .config import AppConfig, CommandAction, FilePath, PluginAction, PluginConfig, StrictModel, is_template
from .vsphere import (
    VSphereActionSettings, VSphereSettings, execute_vsphere, resolve_vsphere_action,
    resolve_vsphere_settings, validate_vsphere_references,
)


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class InterpreterVersion(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    name: str | None = Field(default=None, min_length=1, max_length=128)
    executable: FilePath
    output_encoding: Literal["utf-8", "cp866", "cp1251"] = "utf-8"

    @field_validator("executable")
    @classmethod
    def absolute_executable(cls, value: Path | str, info: ValidationInfo) -> Path | str:
        if is_template(value, info):
            return value
        # Retain Windows configuration when inspecting a catalog on Linux too.
        if not value.is_absolute() and not PureWindowsPath(str(value)).is_absolute():
            raise ValueError("Interpreter executable must be an absolute path")
        if value.suffix.lower() in {".bat", ".cmd", ".ps1", ".py", ".pyw", ".sh"}:
            raise ValueError("Interpreter executable must be a native executable")
        return value


class PowerShellVersion(InterpreterVersion):
    """Backward-compatible PowerShell interpreter entry."""


class PythonVersion(InterpreterVersion):
    """A Python executable, including an executable inside a virtual environment."""


class InterpreterSettings(StrictModel):
    versions: list[InterpreterVersion] = Field(default_factory=list)
    arguments: list[str] = Field(default_factory=list)
    cwd: FilePath | None = None

    @field_validator("versions")
    @classmethod
    def unique_versions(cls, value: list[InterpreterVersion]) -> list[InterpreterVersion]:
        if len({version.id.casefold() for version in value}) != len(value):
            raise ValueError("Interpreter version identifiers must be unique")
        return value


class PowerShellSettings(InterpreterSettings):
    versions: list[PowerShellVersion] = Field(default_factory=list)
    arguments: list[str] = Field(default_factory=lambda: ["-NoProfile", "-NonInteractive"])

    @field_validator("arguments")
    @classmethod
    def host_arguments(cls, value: list[str], info: ValidationInfo) -> list[str]:
        """Only host options that leave the final -File invocation intact."""
        if any(is_template(item, info) for item in value):
            return value
        flags = {"-nologo", "-noprofile", "-noninteractive", "-sta", "-mta"}
        options = {
            "-executionpolicy": {"allsigned", "bypass", "default", "remotesigned", "restricted", "undefined", "unrestricted"},
            "-inputformat": {"text", "xml"},
            "-outputformat": {"text"},
            "-windowstyle": {"normal", "minimized", "maximized", "hidden"},
        }
        index = 0
        while index < len(value):
            argument = value[index].casefold()
            if argument in flags:
                index += 1
            elif argument in options and index + 1 < len(value) and value[index + 1].casefold() in options[argument]:
                index += 2
            else:
                raise ValueError("Unsupported PowerShell host argument")
        return value


class PythonSettings(InterpreterSettings):
    versions: list[PythonVersion] = Field(default_factory=list)
    arguments: list[str] = Field(default_factory=lambda: ["-u"])
    env: dict[str, str] = Field(default_factory=dict)

    @field_validator("env")
    @classmethod
    def validate_env(cls, value: dict[str, str], info: ValidationInfo) -> dict[str, str]:
        return CommandAction.validate_env(value, info)

    @field_validator("arguments")
    @classmethod
    def host_arguments(cls, value: list[str], info: ValidationInfo) -> list[str]:
        # Execution always selects one .py file. Host options cannot replace it
        # with -c, -m, stdin or an interactive interpreter. -E/-I would ignore
        # the explicitly configured I/O encoding and environment variables.
        if any(is_template(item, info) for item in value):
            return value
        flags = {"-u", "-B", "-s", "-S", "-P", "-q", "-O", "-OO"}
        x_options = {"utf8", "utf8=1", "dev", "faulthandler", "tracemalloc"}
        index = 0
        while index < len(value):
            argument = value[index]
            if argument in flags:
                index += 1
            elif argument == "-W" and index + 1 < len(value):
                warning = value[index + 1]
                if not warning or warning.startswith("-") or "\x00" in warning:
                    raise ValueError("Invalid Python warning filter")
                index += 2
            elif argument == "-X" and index + 1 < len(value) and value[index + 1] in x_options:
                index += 2
            else:
                raise ValueError("Unsupported Python host argument")
        return value


class PowerShellParameter(StrictModel):
    name: str
    value: str

    @field_validator("name")
    @classmethod
    def parameter_name(cls, value: str, info: ValidationInfo) -> str:
        if not is_template(value, info) and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
            raise ValueError("Invalid PowerShell parameter name")
        return value

    @field_validator("value")
    @classmethod
    def literal_value(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("PowerShell parameter values cannot contain NUL")
        return value


class InterpreterActionSettings(StrictModel):
    version: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    script_path: FilePath
    cwd: FilePath | None = None
    stdin_from_payload: bool = False


class PowerShellActionSettings(InterpreterActionSettings):
    parameters: list[PowerShellParameter] = Field(default_factory=list)

    @field_validator("script_path")
    @classmethod
    def script_file(cls, value: Path | str, info: ValidationInfo) -> Path | str:
        if not is_template(value, info) and value.suffix.lower() != ".ps1":
            raise ValueError("PowerShell script must be a .ps1 file")
        return value

    @field_validator("parameters")
    @classmethod
    def unique_parameters(cls, value: list[PowerShellParameter]) -> list[PowerShellParameter]:
        if len({parameter.name.casefold() for parameter in value}) != len(value):
            raise ValueError("PowerShell parameter names must be unique")
        return value


class PythonActionSettings(InterpreterActionSettings):
    arguments: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)

    @field_validator("script_path")
    @classmethod
    def script_file(cls, value: Path | str, info: ValidationInfo) -> Path | str:
        if not is_template(value, info) and value.suffix.lower() != ".py":
            raise ValueError("Python script must be a .py file")
        return value

    @field_validator("arguments")
    @classmethod
    def literal_arguments(cls, value: list[str]) -> list[str]:
        if any("\x00" in item for item in value):
            raise ValueError("Python script arguments cannot contain NUL")
        return value

    @field_validator("env")
    @classmethod
    def validate_env(cls, value: dict[str, str], info: ValidationInfo) -> dict[str, str]:
        return CommandAction.validate_env(value, info)


@dataclass(frozen=True)
class ActionPlugin:
    """A provider supplies its models, reference validation, runner and path resolver.

    Register trusted providers here when shipping them with Hookbox. Runtime
    settings never import modules or install packages. Optional discovery only
    supplies suggestions when requested by the administrator.
    """

    id: str
    name: str
    description: str
    action_name: str
    settings_model: type[StrictModel]
    action_model: type[StrictModel]
    validate_references: Callable[[StrictModel, StrictModel], None]
    execute: Callable[[PluginAction, StrictModel, StrictModel, Any, Callable], dict]
    resolve_settings: Callable[[StrictModel, Path], None]
    resolve_action: Callable[[StrictModel, Path], None]
    discover: Callable[[], list[dict]] | None = None
    category: Literal["action", "interpreter"] = "action"
    discover_context: Callable[[Path], list[dict]] | None = None
    template_scope: Callable[[dict, dict], dict] | None = None


def _discover_powershell() -> list[dict]:
    # Keep ordinary catalog validation independent of the optional detector.
    from .powershell_discovery import discover_powershell
    return discover_powershell()


def _discover_python() -> list[dict]:
    from .python_discovery import discover_python
    return discover_python()


def _discover_python_context(base: Path) -> list[dict]:
    from .python_discovery import discover_python
    return discover_python(base)


def _interpreter_references(settings: InterpreterSettings, action: InterpreterActionSettings) -> None:
    if not any(version.id == action.version for version in settings.versions):
        raise ValueError("Script action refers to an unknown interpreter version")


def _scope_settings(settings: dict, detail: dict, collection: str, selector: str) -> dict:
    """Render only the selected connection/version, leaving stored settings intact."""
    result = deepcopy(settings)
    entries = result.get(collection, [])
    # Keep malformed input intact so the provider's strict model reports it.
    if isinstance(entries, list) and all(isinstance(entry, dict) for entry in entries):
        result[collection] = [entry for entry in entries if entry.get("id") == detail.get(selector)]
    return result


def _interpreter_template_scope(settings: dict, detail: dict) -> dict:
    return _scope_settings(settings, detail, "versions", "version")


def _vsphere_template_scope(settings: dict, detail: dict) -> dict:
    return _scope_settings(settings, detail, "vcenters", "vcenter")


def _powershell_execute(action: PluginAction, settings: PowerShellSettings,
                        detail: PowerShellActionSettings, payload: Any, run_command: Callable) -> dict:
    version = next(version for version in settings.versions if version.id == detail.version)
    command = [str(version.executable), *settings.arguments, "-File", str(detail.script_path)]
    for parameter in detail.parameters:
        # The colon binds even an empty value or the special token "--" to its
        # name. This is still one literal argv value, never PowerShell code.
        command.append("-" + parameter.name + ":" + parameter.value)
    prepared = CommandAction(
        command=command,
        cwd=detail.cwd if detail.cwd is not None else settings.cwd,
        timeout_seconds=action.timeout_seconds,
        max_output_bytes=action.max_output_bytes,
        stdin_from_payload=detail.stdin_from_payload,
    )
    # Windows PowerShell may read stdin using a legacy console encoding.
    # JSON Unicode escapes keep the wire text ASCII and preserve every value.
    return run_command(prepared, payload, output_encoding=version.output_encoding, ascii_payload=True)


def _interpreter_settings_paths(settings: InterpreterSettings, base: Path) -> None:
    if not (isinstance(settings.cwd, str) and is_template(settings.cwd)):
        settings.cwd = (base / settings.cwd).resolve() if settings.cwd is not None else base


def _interpreter_action_paths(action: InterpreterActionSettings, base: Path) -> None:
    if not (isinstance(action.script_path, str) and is_template(action.script_path)):
        action.script_path = (base / action.script_path).resolve()
    if action.cwd is not None and not (isinstance(action.cwd, str) and is_template(action.cwd)):
        action.cwd = (base / action.cwd).resolve()


def _python_execute(action: PluginAction, settings: PythonSettings,
                    detail: PythonActionSettings, payload: Any, run_command: Callable) -> dict:
    version = next(version for version in settings.versions if version.id == detail.version)
    prepared = CommandAction(
        command=[str(version.executable), *settings.arguments, "--", str(detail.script_path), *detail.arguments],
        cwd=detail.cwd if detail.cwd is not None else settings.cwd,
        env={"PYTHONIOENCODING": version.output_encoding, **settings.env, **detail.env},
        timeout_seconds=action.timeout_seconds,
        max_output_bytes=action.max_output_bytes,
        stdin_from_payload=detail.stdin_from_payload,
    )
    # ASCII JSON is safe under any configured input encoding. JSON decoding in
    # the script restores the original Unicode values.
    return run_command(prepared, payload, output_encoding=version.output_encoding, ascii_payload=True)


PLUGIN_REGISTRY: dict[str, ActionPlugin] = {
    "powershell": ActionPlugin(
        id="powershell", name="PowerShell", action_name="Скрипт PowerShell",
        description="Запуск файлов .ps1 выбранной версией PowerShell с именованными параметрами.",
        settings_model=PowerShellSettings, action_model=PowerShellActionSettings,
        validate_references=_interpreter_references, execute=_powershell_execute,
        resolve_settings=_interpreter_settings_paths, resolve_action=_interpreter_action_paths,
        discover=_discover_powershell, category="interpreter", template_scope=_interpreter_template_scope,
    ),
    "python": ActionPlugin(
        id="python", name="Python", action_name="Скрипт Python",
        description="Запуск файлов .py выбранным интерпретатором Python или виртуальным окружением.",
        settings_model=PythonSettings, action_model=PythonActionSettings,
        validate_references=_interpreter_references, execute=_python_execute,
        resolve_settings=_interpreter_settings_paths, resolve_action=_interpreter_action_paths,
        discover=_discover_python, category="interpreter", discover_context=_discover_python_context,
        template_scope=_interpreter_template_scope,
    ),
    "vsphere": ActionPlugin(
        id="vsphere", name="vSphere 8", action_name="Питание ВМ vSphere",
        description="Включение и выключение виртуальных машин через vCenter 8 REST API.",
        settings_model=VSphereSettings, action_model=VSphereActionSettings,
        validate_references=validate_vsphere_references, execute=execute_vsphere,
        resolve_settings=resolve_vsphere_settings, resolve_action=resolve_vsphere_action,
        template_scope=_vsphere_template_scope,
    ),
}


def plugin_metadata() -> list[dict]:
    """Public descriptors for installed plugins, without user configuration."""
    def defaults(provider: ActionPlugin) -> dict:
        # Providers may require settings before first use (e.g. an endpoint).
        # Their descriptor must still be available before they are configured.
        try:
            return provider.settings_model().model_dump(mode="json")
        except ValidationError:
            return {}

    return [{
        "id": provider.id, "name": provider.name, "description": provider.description,
        "action_name": provider.action_name,
        "category": provider.category,
        "can_discover": provider.discover is not None or provider.discover_context is not None,
        "default_settings": defaults(provider),
        "settings_schema": provider.settings_model.model_json_schema(),
        "action_schema": provider.action_model.model_json_schema(),
    } for provider in PLUGIN_REGISTRY.values()]


def validate_plugins(config: AppConfig, *, context=None) -> None:
    """Disabled/missing providers do not require executable references to work."""
    settings = {}
    for name, plugin in config.plugins.items():
        if not _ID.fullmatch(name):
            raise ValueError("Invalid plugin identifier")
        provider = PLUGIN_REGISTRY.get(name)
        if provider is None:
            if plugin.enabled:
                raise ValueError("Enabled plugin is not installed")
            continue
        settings[name] = provider.settings_model.model_validate(plugin.settings, context=context)
    for hook in config.webhook.values():
        for action in hook.actions:
            if not isinstance(action, PluginAction):
                continue
            plugin = config.plugins.get(action.plugin)
            provider = PLUGIN_REGISTRY.get(action.plugin)
            if provider is None:
                if plugin is not None and plugin.enabled and action.enabled:
                    raise ValueError("Enabled action plugin is not installed")
                continue
            detail = provider.action_model.model_validate(action.settings, context=context)
            if plugin is not None and plugin.enabled and action.enabled:
                provider.validate_references(settings[action.plugin], detail)


def resolve_plugin_paths(config: AppConfig, base_dir: Path) -> AppConfig:
    """Resolve runtime paths without changing the catalog stored in SQLite."""
    base = Path(base_dir).resolve()
    for name, plugin in config.plugins.items():
        provider = PLUGIN_REGISTRY.get(name)
        if provider is not None:
            settings = provider.settings_model.model_validate(plugin.settings)
            provider.resolve_settings(settings, base)
            plugin.settings = settings.model_dump(mode="json", exclude_unset=True)
    for hook in config.webhook.values():
        for action in hook.actions:
            if isinstance(action, PluginAction):
                action._base_dir = base
            if isinstance(action, PluginAction) and (provider := PLUGIN_REGISTRY.get(action.plugin)) is not None:
                detail = provider.action_model.model_validate(action.settings)
                provider.resolve_action(detail, base)
                action.settings = detail.model_dump(mode="json", exclude_unset=True)
    return config


def execute_plugin_action(action: PluginAction, payload: Any,
                          plugins: dict[str, PluginConfig] | None, run_command: Callable) -> dict:
    """Use the request's immutable catalog snapshot; never look up live settings."""
    from .actions import ActionError

    result = {"type": "plugin", "plugin": action.plugin}
    if not action.enabled:
        return {**result, "status": "skipped", "reason": "action_disabled"}
    plugin = (plugins or {}).get(action.plugin)
    if plugin is None or not plugin.enabled:
        return {**result, "status": "skipped", "reason": "plugin_disabled"}
    provider = PLUGIN_REGISTRY.get(action.plugin)
    if provider is None:
        raise ActionError("plugin_unavailable", "Action plugin is not installed.")
    try:
        settings = provider.settings_model.model_validate(plugin.settings)
        detail = provider.action_model.model_validate(action.settings)
        provider.validate_references(settings, detail)
    except (ValidationError, ValueError, TypeError):
        raise ActionError("plugin_configuration", "Action plugin configuration is invalid.") from None
    return {**provider.execute(action, settings, detail, payload, run_command), **result, "status": "ok"}
