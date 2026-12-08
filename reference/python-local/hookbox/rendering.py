"""Render one request-local action without changing its stored configuration."""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from pydantic import ValidationError

from .config import CommandAction, HttpAction, PluginAction, PluginConfig
from .templating import contains_template, render_value


logger = logging.getLogger("hookbox.templates")
_LOCATION = ContextVar("hookbox_template_location", default="action")


@contextmanager
def template_log_context(request_id: str, webhook: str, index: int):
    """Correlate template warnings without exposing request bodies or headers."""
    token = _LOCATION.set(f"request.{request_id}.webhook.{webhook[:64]}.actions[{index}]")
    try:
        yield
    finally:
        _LOCATION.reset(token)


def prepare_action(action: CommandAction | HttpAction | PluginAction, payload,
                   plugins: dict[str, PluginConfig] | None = None, *, render: bool = True):
    """Interpolate text once, then enforce concrete native field constraints.

    Rendering includes free-form mapping keys, such as environment variables,
    headers and JSON bodies. Model field names and selector values are fixed
    by their original strict schemas. No rendered values return to the store.
    """
    from .actions import ActionError

    base = getattr(action, "_base_dir", None) or Path.cwd()
    bundle = {"action": action.model_dump(mode="python", exclude_unset=True)}
    provider = None
    if isinstance(action, PluginAction):
        from .plugins import PLUGIN_REGISTRY
        provider = PLUGIN_REGISTRY.get(action.plugin)
        if provider is None:
            raise ActionError("plugin_unavailable", "Action plugin is not installed.")
        settings = plugins[action.plugin].settings
        if provider.template_scope is not None:
            settings = provider.template_scope(settings, action.settings)
        bundle["plugin_settings"] = settings
    rendered = render_value(bundle, payload, render_keys=True, field_path=_LOCATION.get()) if render else bundle
    try:
        data = rendered["action"]
        data["templates_enabled"] = False  # A rendered value is never parsed again.
        prepared = type(action).model_validate(data, context={"rendered": True})
        if not isinstance(prepared, HttpAction):
            prepared._base_dir = base
        if isinstance(prepared, CommandAction):
            prepared.cwd = (base / prepared.cwd).resolve() if prepared.cwd is not None else base
        elif isinstance(prepared, PluginAction):
            settings = provider.settings_model.model_validate(rendered["plugin_settings"], context={"rendered": True})
            detail = provider.action_model.model_validate(prepared.settings, context={"rendered": True})
            provider.validate_references(settings, detail)
            provider.resolve_settings(settings, base)
            provider.resolve_action(detail, base)
            prepared.settings = detail.model_dump(mode="json", exclude_unset=True)
            plugins = {**plugins, action.plugin: plugins[action.plugin].model_copy(update={
                "settings": settings.model_dump(mode="json", exclude_unset=True),
            })}
        return prepared, plugins
    except (ValidationError, ValueError, TypeError, KeyError, OSError):
        # Empty interpolation is allowed. A missing executable, invalid URL or
        # malformed header still cannot be handed to an external system.
        logger.warning("template warning code=template_validation field=%s; execution stopped", _LOCATION.get())
        raise ActionError("template_validation", "Rendered action settings are invalid.", 422) from None


def has_action_templates(action, plugins=None) -> bool:
    """Find deferred fields that still need concrete validation in literal mode."""
    def find(value):
        if isinstance(value, (str, Path)):
            return contains_template(value)
        if isinstance(value, dict):
            return any(find(key) or find(item) for key, item in value.items())
        if isinstance(value, list):
            return any(find(item) for item in value)
        return False
    if find(action.model_dump(mode="python", exclude_unset=True)):
        return True
    return isinstance(action, PluginAction) and action.plugin in (plugins or {}) and find(plugins[action.plugin].settings)
