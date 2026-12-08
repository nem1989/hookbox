"""Small, non-executing PowerShell discovery must never become a disk search."""

from contextlib import nullcontext
from pathlib import Path, PureWindowsPath
import sys
from types import SimpleNamespace

import pytest

from hookbox import powershell_discovery as discovery
from hookbox.plugins import PLUGIN_REGISTRY, PowerShellSettings, plugin_metadata


def test_windows_defaults_include_both_legacy_hosts_and_known_core_installations(monkeypatch):
    scanned = []
    def directories(root):
        scanned.append(str(root))
        return ["7", "7-preview", "7.5"]
    monkeypatch.setattr(discovery, "_installation_directories", directories)
    env = {"systemroot": "D:/Windows", "ProgramW6432": "D:/Programs", "ProgramFiles": "D:/Programs", "ProgramFiles(x86)": "D:/Programs32"}
    candidates = list(discovery._standard_candidates("win32", env))
    assert str(PureWindowsPath("D:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")) in candidates
    assert str(PureWindowsPath("D:/Windows/SysWOW64/WindowsPowerShell/v1.0/powershell.exe")) in candidates
    assert str(PureWindowsPath("D:/Programs/PowerShell/7/pwsh.exe")) in candidates
    assert str(PureWindowsPath("D:/Programs32/PowerShell/7-preview/pwsh.exe")) in candidates
    assert str(PureWindowsPath("D:/Programs/PowerShell/7.5/pwsh.exe")) in candidates
    assert len(scanned) == 2


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_posix_default_paths_are_explicit_and_never_enumerated(monkeypatch, platform):
    monkeypatch.setattr(discovery.os, "scandir", lambda *_: pytest.fail("POSIX detection must use explicit paths"))
    paths = list(discovery._standard_candidates(platform, {}))
    assert "/usr/bin/pwsh" in paths and "/usr/local/bin/pwsh" in paths
    assert "/opt/microsoft/powershell/7/pwsh" in paths
    assert "/opt/microsoft/powershell/7-preview/pwsh" in paths
    if platform == "darwin":
        assert "/usr/local/microsoft/powershell/7/pwsh" in paths
        assert "/opt/homebrew/bin/pwsh" in paths


def test_windows_without_environment_uses_known_default_roots(monkeypatch):
    monkeypatch.setattr(discovery, "_installation_directories", lambda *_: ["7"])
    paths = list(discovery._standard_candidates("win32", {}))
    assert str(PureWindowsPath("C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")) in paths
    assert str(PureWindowsPath("C:/Program Files/PowerShell/7/pwsh.exe")) in paths


def test_windows_path_ignores_cwd_relative_drive_relative_and_network_locations():
    candidates = list(discovery._path_candidates("win32", {"Path": ';.;relative;C:relative;\\relative;"C:\\PowerShell";\\\\server\\share'}))
    assert candidates == [str(PureWindowsPath("C:/PowerShell") / name) for name in ("pwsh.exe", "powershell.exe", "pwsh-preview.exe")]


def test_posix_path_includes_preview_and_only_absolute_local_directories():
    candidates = list(discovery._path_candidates("linux", {"PATH": ":.:relative:/bin://server/share:/opt/bin"}))
    assert candidates == [directory + "/" + name for directory in ("/bin", "/opt/bin") for name in ("pwsh", "powershell", "pwsh-preview")]


def test_path_directory_count_is_bounded():
    candidates = list(discovery._path_candidates("linux", {"PATH": ":".join(f"/tools/{number}" for number in range(1000))}))
    assert len(candidates) == discovery._MAX_PATH_DIRECTORIES * 3
    assert not any("/tools/64/" in candidate for candidate in candidates)


def test_only_immediate_version_named_install_folders_are_considered(tmp_path, monkeypatch):
    root = tmp_path / "PowerShell"
    for name in ("7.5", "7-preview", "7", "unrelated", "8-malicious"):
        (root / name).mkdir(parents=True)
    (root / "unrelated" / "10").mkdir()
    (root / "9.9").write_text("not a directory")
    monkeypatch.setattr(discovery.os, "walk", lambda *_: pytest.fail("recursive search is forbidden"))
    monkeypatch.setattr(Path, "rglob", lambda *_: pytest.fail("recursive search is forbidden"))
    assert discovery._installation_directories(root) == ["7", "7-lts", "7-preview", "7.5"]


def test_installation_scan_is_bounded_and_tolerates_denied_entries(monkeypatch):
    visited = []
    def entries():
        for number in range(1000):
            visited.append(number)
            yield SimpleNamespace(name=str(number), is_dir=lambda **_: True)
    monkeypatch.setattr(discovery.os, "scandir", lambda *_: nullcontext(entries()))
    names = discovery._installation_directories(Path("ignored"))
    assert len(visited) == discovery._MAX_INSTALL_ENTRIES
    assert "31" in names and "32" not in names
    def denied(*_):
        raise PermissionError("private location")
    monkeypatch.setattr(discovery.os, "scandir", denied)
    assert discovery._installation_directories(Path("ignored")) == ["7", "7-lts", "7-preview"]


@pytest.mark.parametrize("exception", [PermissionError("private location"), ValueError("bad path"), RuntimeError("symlink loop")])
def test_unavailable_candidate_is_skipped_without_exposing_filesystem_errors(monkeypatch, tmp_path, exception):
    def unavailable(*_, **__):
        raise exception
    monkeypatch.setattr(discovery.shutil, "which", unavailable)
    assert discovery._available_executable(str(tmp_path / "pwsh.exe"), sys.platform) is None


def test_availability_check_uses_explicit_absolute_filename_and_never_executes(tmp_path, monkeypatch):
    executable = tmp_path / "pwsh.exe"
    executable.write_bytes(b"not executed")
    executable.chmod(0o700)
    calls = []
    def which(candidate, **kwargs):
        calls.append(candidate)
        return candidate
    monkeypatch.setattr(discovery.shutil, "which", which)
    assert discovery._available_executable(str(executable), sys.platform) == executable.resolve()
    assert calls == [str(executable)]
    assert discovery._available_executable("pwsh.exe", sys.platform) is None
    assert calls == [str(executable)]


@pytest.mark.parametrize("suffix", [".cmd", ".bat", ".ps1", ".sh"])
def test_wrappers_are_not_suggested(tmp_path, monkeypatch, suffix):
    wrapper = tmp_path / ("pwsh" + suffix)
    wrapper.write_bytes(b"not executed")
    monkeypatch.setattr(discovery.shutil, "which", lambda *_, **__: str(wrapper))
    monkeypatch.setattr(discovery.os, "access", lambda *_: True)
    assert discovery._available_executable(str(tmp_path / "pwsh.exe"), sys.platform) is None


def test_local_symlink_to_unc_target_is_not_suggested(monkeypatch):
    monkeypatch.setattr(discovery.shutil, "which", lambda *_, **__: "C:/Tools/pwsh.exe")
    monkeypatch.setattr(Path, "resolve", lambda *_, **__: PureWindowsPath("//server/share/pwsh.exe"))
    assert discovery._available_executable("C:/Tools/pwsh.exe", "win32") is None


def test_windows_detection_deduplicates_paths_case_insensitively_and_has_stable_ids(tmp_path, monkeypatch):
    host = str(tmp_path / "PowerShell" / "7" / "pwsh.exe")
    legacy = str(tmp_path / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    monkeypatch.setattr(discovery.sys, "platform", "win32")
    monkeypatch.setattr(discovery, "_standard_candidates", lambda *_: iter([host, legacy]))
    monkeypatch.setattr(discovery, "_path_candidates", lambda *_: iter([host.upper(), host]))
    monkeypatch.setattr(discovery, "_available_executable", lambda candidate, *_: Path(candidate))
    versions = discovery.discover_powershell()
    assert len(versions) == 2
    assert len({item["id"] for item in versions}) == 2
    assert any(item["name"] == "PowerShell 7" for item in versions)
    assert versions == discovery.discover_powershell()
    PowerShellSettings(versions=versions)


def test_missing_installations_return_empty_suggestions_without_changing_settings(monkeypatch):
    monkeypatch.setattr(discovery, "_available_executable", lambda *_: None)
    assert discovery.discover_powershell() == []


def test_discovery_is_optional_and_advertised_only_for_supported_plugins():
    assert callable(PLUGIN_REGISTRY["powershell"].discover)
    assert next(item for item in plugin_metadata() if item["id"] == "powershell")["can_discover"] is True


def test_real_machine_discovery_only_returns_existing_valid_executables():
    versions = discovery.discover_powershell()
    PowerShellSettings(versions=versions)
    for version in versions:
        assert Path(version["executable"]).is_file()
    assert versions == discovery.discover_powershell()
