"""Public credential views and transactional preservation of vCenter passwords."""

from copy import deepcopy
from urllib.parse import urlsplit

from .config import ConfigError
from .templating import contains_template


def public_plugins(plugins: dict) -> dict:
    """Never send stored vCenter passwords back to a management client."""
    result = deepcopy(plugins)
    settings = result.get("vsphere", {}).get("settings", {})
    for center in settings.get("vcenters", []):
        center["password_set"] = bool(center.pop("password", None))
    return result


def _origin(value: object) -> tuple | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            return None
        return (parsed.scheme, parsed.hostname.encode("idna").decode("ascii").casefold(), parsed.port or 443)
    except (ValueError, UnicodeError):
        return None


def _same_destination(saved: dict, incoming: dict) -> bool:
    left, right = saved.get("url"), incoming.get("url")
    if isinstance(left, str) and isinstance(right, str) and (contains_template(left) or contains_template(right)):
        return left == right
    return _origin(left) is not None and _origin(left) == _origin(right)


def restore_passwords(plugins: dict, previous: dict) -> dict:
    """Merge redacted views using the revision-locked stored catalog.

    Omission or an empty field keeps an existing credential only for the same
    stable record, endpoint and account. A different destination/account needs
    an explicitly supplied new password, even when the record ID is reused.
    """
    result = deepcopy(plugins)
    incoming = result.get("vsphere")
    if not isinstance(incoming, dict) or not isinstance(incoming.get("settings"), dict):
        return result
    centers = incoming["settings"].get("vcenters")
    if not isinstance(centers, list):
        return result
    old_plugin = previous.get("vsphere", {})
    old_settings = old_plugin.get("settings", {}) if isinstance(old_plugin, dict) else None
    old_centers = old_settings.get("vcenters", []) if isinstance(old_settings, dict) else None
    if not isinstance(old_centers, list):
        raise ConfigError("Stored vCenter credential settings are unavailable")
    old = {center.get("id"): center for center in old_centers if isinstance(center, dict) and isinstance(center.get("id"), str)}
    for center in centers:
        if not isinstance(center, dict):
            continue  # The provider's strict model will reject the shape.
        if "password_set" in center:
            if type(center["password_set"]) is not bool:
                raise ConfigError("Invalid stored-password indicator")
            del center["password_set"]
        if "password" in center and center["password"] != "":
            continue  # Explicit values are validated by the provider model.
        identifier = center.get("id")
        saved = old.get(identifier) if isinstance(identifier, str) else None
        if (saved is None or not saved.get("password")
                or not _same_destination(saved, center)
                or saved.get("username") != center.get("username")):
            raise ConfigError("A password is required for a new or changed vCenter connection")
        center["password"] = saved["password"]
    return result
