"""Find PowerShell at a bounded set of known locations, without running it."""

from __future__ import annotations

import hashlib
from itertools import islice
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import sys
from typing import Iterator, Mapping


_MAX_PATH_DIRECTORIES = 64
_MAX_INSTALL_ENTRIES = 32
_MAX_RESULTS = 64
_VERSION_DIRECTORY = re.compile(r"^[0-9]+(?:\.[0-9]+)*(?:-(?:preview|lts))?$", re.IGNORECASE)


def _absolute_local(value: str, platform: str) -> bool:
    if not value or "\x00" in value:
        return False
    if platform == "win32":
        path = PureWindowsPath(value)
        return path.is_absolute() and not path.drive.startswith("\\\\")
    return PurePosixPath(value).is_absolute() and not value.startswith("//")


def _installation_directories(root: Path) -> list[str]:
    """Inspect only immediate entries of an explicit PowerShell install folder."""
    names = {"7", "7-lts", "7-preview"}
    try:
        with os.scandir(root) as entries:
            for entry in islice(entries, _MAX_INSTALL_ENTRIES):
                if _VERSION_DIRECTORY.fullmatch(entry.name):
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            names.add(entry.name)
                    except OSError:
                        continue
    except (OSError, ValueError):
        pass
    return sorted(names, key=str.casefold)


def _standard_candidates(platform: str, environ: Mapping[str, str]) -> Iterator[str]:
    if platform == "win32":
        # Environment names are case-insensitive on Windows. Keeping that rule
        # here also makes explicitly supplied environments behave identically.
        env = {key.casefold(): value for key, value in environ.items()}
        windows = env.get("systemroot", env.get("windir", "C:/Windows"))
        if _absolute_local(windows, platform):
            for directory in ("System32", "SysWOW64"):
                yield str(PureWindowsPath(windows) / directory / "WindowsPowerShell/v1.0/powershell.exe")
        roots = [env.get("programw6432"), env.get("programfiles", "C:/Program Files"),
                 env.get("programfiles(x86)", "C:/Program Files (x86)")]
        seen = set()
        for root in roots:
            if root is None or not _absolute_local(root, platform):
                continue
            folder = str(PureWindowsPath(root) / "PowerShell")
            key = folder.casefold()
            if key in seen:
                continue
            seen.add(key)
            for version in _installation_directories(Path(folder)):
                yield str(PureWindowsPath(folder) / version / "pwsh.exe")
    else:
        yield from ("/usr/bin/pwsh", "/usr/local/bin/pwsh")
        for version in ("7", "7-lts", "7-preview"):
            yield f"/opt/microsoft/powershell/{version}/pwsh"
        if platform == "darwin":
            yield "/opt/homebrew/bin/pwsh"
            for version in ("7", "7-lts", "7-preview"):
                yield f"/usr/local/microsoft/powershell/{version}/pwsh"


def _path_candidates(platform: str, environ: Mapping[str, str]) -> Iterator[str]:
    separator = ";" if platform == "win32" else ":"
    names = ("pwsh.exe", "powershell.exe", "pwsh-preview.exe") if platform == "win32" else ("pwsh", "powershell", "pwsh-preview")
    path_value = next((value for key, value in environ.items() if key.casefold() == "path"), "")
    path_type = PureWindowsPath if platform == "win32" else PurePosixPath
    for raw in islice(path_value.split(separator), _MAX_PATH_DIRECTORIES):
        directory = raw.strip().strip('"') if platform == "win32" else raw
        if not _absolute_local(directory, platform):
            continue
        for name in names:
            yield str(path_type(directory) / name)


def _available_executable(candidate: str, platform: str) -> Path | None:
    if not _absolute_local(candidate, platform):
        return None
    try:
        # An explicit absolute filename prevents shutil.which from implicitly
        # checking cwd or selecting a .cmd/.bat wrapper through PATHEXT.
        found = shutil.which(candidate, mode=os.F_OK | os.X_OK)
        if found is None:
            return None
        executable = Path(found).resolve(strict=True)
        if not _absolute_local(str(executable), platform):
            return None
        if not executable.is_file() or not os.access(executable, os.X_OK):
            return None
        if platform == "win32" and executable.suffix.casefold() != ".exe":
            return None
        if executable.suffix.casefold() in {".bat", ".cmd", ".ps1", ".sh"}:
            return None
        return executable
    except (OSError, ValueError, RuntimeError):
        return None


def _display_name(candidate: str, platform: str) -> str:
    path = PureWindowsPath(candidate) if platform == "win32" else PurePosixPath(candidate)
    if path.name.casefold() in {"powershell", "powershell.exe"}:
        if platform != "win32":
            return "PowerShell"
        return "Windows PowerShell (x86)" if "syswow64" in candidate.casefold() else "Windows PowerShell"
    if _VERSION_DIRECTORY.fullmatch(path.parent.name):
        return ("PowerShell " + path.parent.name)[:128]
    return "PowerShell Preview" if "preview" in path.name.casefold() else "PowerShell"


def discover_powershell() -> list[dict]:
    """Return editable suggestions; never change settings or execute a host.

    Labels are inferred from the install directory, not a subprocess version
    query. Only absolute local PATH entries, fixed paths and one installation
    directory level are considered. Missing or inaccessible locations are normal.
    """
    platform = sys.platform
    environ = dict(os.environ)
    discovered = {}
    for candidate in (*_standard_candidates(platform, environ), *_path_candidates(platform, environ)):
        executable = _available_executable(candidate, platform)
        if executable is None:
            continue
        identity = str(executable).casefold() if platform == "win32" else str(executable)
        if identity in discovered:
            continue
        discovered[identity] = {
            "id": "ps-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16],
            "name": _display_name(candidate, platform),
            "executable": str(executable), "output_encoding": "utf-8",
        }
        if len(discovered) == _MAX_RESULTS:
            break
    return [discovered[key] for key in sorted(discovered)]
