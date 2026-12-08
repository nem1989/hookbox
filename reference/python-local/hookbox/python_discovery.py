"""Discover Python executables at known locations without running programs."""

from __future__ import annotations

import hashlib
from itertools import chain, islice
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import sys
from typing import Iterator, Mapping

from .powershell_discovery import _absolute_local


_MAX_PATH_DIRECTORIES = 64
_MAX_INSTALL_ENTRIES = 64
_MAX_RESULTS = 64
_PYTHON_DIRECTORY = re.compile(r"^Python\s*(3(?:\.?[0-9]+)?)(?:[-_](?:32|64|arm64))?$", re.IGNORECASE)
_PYTHON_BINARY = re.compile(r"^python(3(?:\.[0-9]+)?)?(?:\.exe)?$", re.IGNORECASE)


def _environment_executable(root: str, platform: str) -> str:
    path = PureWindowsPath(root) if platform == "win32" else PurePosixPath(root)
    return str(path / ("Scripts/python.exe" if platform == "win32" else "bin/python"))


def _install_folders(root: str, platform: str) -> Iterator[str]:
    """Inspect only one explicitly known install parent, never its descendants."""
    path_type = PureWindowsPath if platform == "win32" else PurePosixPath
    try:
        with os.scandir(root) as entries:
            folders = []
            for entry in islice(entries, _MAX_INSTALL_ENTRIES):
                if not _PYTHON_DIRECTORY.fullmatch(entry.name):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        folders.append(entry.name)
                except OSError:
                    continue
        for name in sorted(folders, key=str.casefold):
            yield str(path_type(root) / name / ("python.exe" if platform == "win32" else "bin/python3"))
    except (OSError, ValueError):
        return


def _standard_candidates(platform: str, environ: Mapping[str, str], base_dir: Path) -> Iterator[str]:
    env = {key.casefold(): value for key, value in environ.items()}
    for name in (".venv", "venv"):
        yield _environment_executable(str(base_dir / name), platform)
    if (active := env.get("virtual_env")) and _absolute_local(active, platform):
        yield _environment_executable(active, platform)
    for executable in (sys.executable, getattr(sys, "_base_executable", None)):
        if executable:
            yield str(executable)
    if platform == "win32":
        path_type = PureWindowsPath
        local = env.get("localappdata")
        if local and _absolute_local(local, platform):
            yield from _install_folders(str(path_type(local) / "Programs/Python"), platform)
            yield str(path_type(local) / "Python/bin/python.exe")
            yield str(path_type(local) / "Python/bin/python3.exe")
        roots = [env.get("programw6432"), env.get("programfiles", "C:/Program Files"),
                 env.get("programfiles(x86)", "C:/Program Files (x86)"),
                 env.get("systemdrive", "C:") + "/"]
        seen = set()
        for root in roots:
            if root and _absolute_local(root, platform) and root.casefold() not in seen:
                seen.add(root.casefold())
                yield from _install_folders(root, platform)
    else:
        yield from ("/usr/bin/python3", "/usr/local/bin/python3")
        if platform == "darwin":
            yield "/opt/homebrew/bin/python3"
            for minor in range(8, 21):
                yield f"/Library/Frameworks/Python.framework/Versions/3.{minor}/bin/python3"


def _path_candidates(platform: str, environ: Mapping[str, str]) -> Iterator[str]:
    separator = ";" if platform == "win32" else ":"
    suffix = ".exe" if platform == "win32" else ""
    names = ["python" + suffix, "python3" + suffix]
    names.extend(f"python3.{minor}{suffix}" for minor in range(8, 21))
    path_type = PureWindowsPath if platform == "win32" else PurePosixPath
    path_value = next((value for key, value in environ.items() if key.casefold() == "path"), "")
    for raw in islice(path_value.split(separator), _MAX_PATH_DIRECTORIES):
        directory = raw.strip().strip('"') if platform == "win32" else raw
        if not _absolute_local(directory, platform):
            continue
        for name in names:
            yield str(path_type(directory) / name)


def _venv_root(executable: Path) -> Path | None:
    # Keep the lexical executable path: resolving bin/python's symlink would
    # silently select the base Python and discard the virtual environment.
    if executable.parent.name.casefold() not in {"bin", "scripts"}:
        return None
    root = executable.parent.parent
    try:
        return root if (root / "pyvenv.cfg").is_file() else None
    except OSError:
        return None


def _available_executable(candidate: str, platform: str) -> tuple[Path, str, Path | None] | None:
    if not _absolute_local(candidate, platform):
        return None
    try:
        found = shutil.which(candidate, mode=os.F_OK | os.X_OK)
        if found is None:
            return None
        lexical = Path(os.path.abspath(found))
        resolved = lexical.resolve(strict=True)
        if not _absolute_local(str(resolved), platform):
            return None
        if not lexical.is_file() or not os.access(lexical, os.X_OK):
            return None
        if platform == "win32" and lexical.suffix.casefold() != ".exe":
            return None
        if not _PYTHON_BINARY.fullmatch(lexical.name):
            return None
        environment = _venv_root(lexical)
        if environment is not None:
            identity = "venv:" + str(environment)
            executable = lexical
        else:
            identity = "python:" + str(resolved)
            executable = resolved
        if platform == "win32":
            identity = identity.casefold()
        return executable, identity, environment
    except (OSError, ValueError, RuntimeError):
        return None


def _display_name(executable: Path, environment: Path | None, platform: str) -> str:
    if environment is not None:
        return ("Python (venv: " + environment.name + ")")[:128]
    path = PureWindowsPath(str(executable)) if platform == "win32" else PurePosixPath(str(executable))
    directory = _PYTHON_DIRECTORY.fullmatch(path.parent.name)
    version = directory.group(1) if directory else ""
    if version and "." not in version and len(version) > 1:
        version = version[0] + "." + version[1:]
    binary = _PYTHON_BINARY.fullmatch(path.name)
    if not version and binary is not None:
        version = binary.group(1) or ""
    return "Python" + (" " + version if version else "")


def discover_python(base_dir: Path | None = None) -> list[dict]:
    """Return editable suggestions using PATH, known roots and local venvs.

    Executables are never launched for introspection. Build numbers and package
    availability are deliberately not probed. Arbitrary environments can always
    be configured manually by selecting their executable.
    """
    platform = sys.platform
    environ = dict(os.environ)
    base = Path(base_dir) if base_dir is not None else Path.cwd()
    base = Path(os.path.abspath(base))
    discovered = {}
    for candidate in chain(_standard_candidates(platform, environ, base), _path_candidates(platform, environ)):
        available = _available_executable(candidate, platform)
        if available is None:
            continue
        executable, identity, environment = available
        if identity in discovered:
            continue
        discovered[identity] = {
            "id": "py-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16],
            "name": _display_name(executable, environment, platform),
            "executable": str(executable), "output_encoding": "utf-8",
        }
        if len(discovered) == _MAX_RESULTS:
            break
    return [discovered[key] for key in sorted(discovered)]
