"""Retire the legacy YAML catalog after it has been imported into SQLite."""

import os
from pathlib import Path
import stat
import tempfile

import yaml

from .config import ConfigError


def _windows_copy(source: Path, destination: Path) -> None:
    """Copy the snapshot and its explicit DACL, including inheritance protection."""
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CopyFileW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.BOOL)
    api.CopyFileW.restype = wintypes.BOOL
    if not api.CopyFileW(str(source), str(destination), True):
        raise ctypes.WinError(ctypes.get_last_error())
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    security.GetFileSecurityW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID,
                                         wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    security.GetFileSecurityW.restype = wintypes.BOOL
    security.GetSecurityDescriptorControl.argtypes = (wintypes.LPVOID, ctypes.POINTER(wintypes.WORD),
                                                      ctypes.POINTER(wintypes.DWORD))
    security.GetSecurityDescriptorControl.restype = wintypes.BOOL
    security.SetFileSecurityW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID)
    security.SetFileSecurityW.restype = wintypes.BOOL
    needed = wintypes.DWORD()
    security.GetFileSecurityW(str(source), 4, None, 0, ctypes.byref(needed))
    if not needed.value:
        raise ctypes.WinError(ctypes.get_last_error())
    descriptor = ctypes.create_string_buffer(needed.value)
    if not security.GetFileSecurityW(str(source), 4, descriptor, needed, ctypes.byref(needed)):
        raise ctypes.WinError(ctypes.get_last_error())
    control, revision = wintypes.WORD(), wintypes.DWORD()
    if not security.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision)):
        raise ctypes.WinError(ctypes.get_last_error())
    flags = 4 | (0x80000000 if control.value & 0x1000 else 0x20000000)
    if not security.SetFileSecurityW(str(destination), flags, descriptor):
        raise ctypes.WinError(ctypes.get_last_error())


def _preserve_posix_metadata(path: Path, metadata: os.stat_result) -> None:
    if os.name == "posix":
        current = path.stat()
        if (current.st_uid, current.st_gid) != (metadata.st_uid, metadata.st_gid):
            os.chown(path, metadata.st_uid, metadata.st_gid, follow_symlinks=False)
        # chown can clear mode bits, so restore the mode afterwards.
        os.chmod(path, stat.S_IMODE(metadata.st_mode))


def _publish_backup(path: Path, backup: Path, original: bytes, metadata: os.stat_result) -> None:
    """Publish an independent snapshot exclusively, including service permissions."""
    if backup.exists() or backup.is_symlink():
        if backup.is_symlink() or not backup.is_file() or backup.read_bytes() != original:
            raise ConfigError("Migration backup already exists with different content")
        return
    descriptor, name = tempfile.mkstemp(prefix=".hookbox-init-", dir=path.parent)
    snapshot = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            if os.name != "nt":
                handle.write(original)
                handle.flush()
                os.fsync(handle.fileno())
        if os.name == "nt":
            # Copy to a fresh file and preserve the original DACL. Never
            # overwrite another file if it appears at the temporary name.
            snapshot.unlink()
            _windows_copy(path, snapshot)
            if snapshot.read_bytes() != original:
                raise ConfigError("Configuration changed during migration; retry after inspection")
        else:
            _preserve_posix_metadata(snapshot, metadata)
        try:
            os.link(snapshot, backup, follow_symlinks=False)
        except FileExistsError:
            if backup.is_symlink() or not backup.is_file() or backup.read_bytes() != original:
                raise ConfigError("Migration backup already exists with different content") from None
    finally:
        snapshot.unlink(missing_ok=True)


def _replace_preserving_metadata(temporary: Path, path: Path, metadata: os.stat_result, backup: Path) -> None:
    if os.name != "nt":
        _preserve_posix_metadata(temporary, metadata)
        os.replace(temporary, path)
        return
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.ReplaceFileW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID)
    api.ReplaceFileW.restype = wintypes.BOOL
    # No IGNORE_ACL_ERRORS/MERGE_ERRORS: fail instead of losing service access.
    if not api.ReplaceFileW(str(path), str(temporary), None, 0, None, None):
        error = ctypes.WinError(ctypes.get_last_error())
        # Some documented ReplaceFile failures can remove the destination name.
        # Restore it from the verified snapshot without replacing a new writer.
        if not path.exists():
            try:
                os.link(backup, path, follow_symlinks=False)
            except FileExistsError:
                pass
        raise error


def retire_yaml_catalog(path: Path, *, expected_bytes: bytes | None = None) -> Path | None:
    """Keep an exclusive byte-for-byte backup before publishing server-only YAML."""
    path = path.resolve()
    original = path.read_bytes()
    if expected_bytes is not None and original != expected_bytes:
        raise ConfigError("Configuration changed since import; retry after inspection")
    metadata = path.stat()
    try:
        raw = yaml.safe_load(original.decode("utf-8-sig"))
    except (UnicodeError, yaml.YAMLError):
        raise ConfigError("Invalid configuration") from None
    if not isinstance(raw, dict):
        raise ConfigError("Invalid configuration")
    if not ({"webhook", "security", "plugins"} & raw.keys()):
        return None
    backup = path.with_name(path.name + ".pre-sqlite.yaml")
    if path.read_bytes() != original:
        raise ConfigError("Configuration changed during migration; retry after inspection")
    _publish_backup(path, backup, original, metadata)
    # Preserve environment placeholders in startup settings rather than expanding
    # credentials into the replacement YAML. Original comments remain in backup.
    content = "# Hookbox server settings. Manage webhooks and access at /admin.\n"
    content += yaml.safe_dump({"general": raw.get("general", {})}, sort_keys=False, allow_unicode=True)
    descriptor, name = tempfile.mkstemp(prefix=".hookbox-init-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        if path.read_bytes() != original:
            raise ConfigError("Configuration changed during migration; retry after inspection")
        _replace_preserving_metadata(temporary, path, metadata, backup)
    finally:
        temporary.unlink(missing_ok=True)
    return backup
