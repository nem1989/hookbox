"""Updater regressions use disposable releases; no running installation is changed."""

import importlib.util
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from types import SimpleNamespace
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hookbox_update", ROOT / "scripts" / "update.py")
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


def release_tree(root, version="old"):
    root.mkdir(parents=True, exist_ok=True)
    for name in updater.MARKERS:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {version}: {name}\n", encoding="utf-8")
    (root / ".gitignore").write_text("config.yaml\n.hookbox-token\n.venv/\ndata/\nlogs/\n.env\n", encoding="utf-8")
    return root


def release_zip(tmp_path, *, prefix="hookbox-main", version="new"):
    source = release_tree(tmp_path / (version + "-source"), version)
    archive = tmp_path / (version + ".zip")
    with zipfile.ZipFile(archive, "w") as output:
        for path in source.rglob("*"):
            if path.is_file():
                name = path.relative_to(source).as_posix()
                output.write(path, f"{prefix}/{name}" if prefix else name)
    return archive


@pytest.fixture
def installed(tmp_path):
    root = release_tree(tmp_path / "Hookbox installed")
    (root / "config.yaml").write_bytes(b"# comments stay\ngeneral: {}\n")
    (root / ".hookbox-token").write_text("private-test-token\n", encoding="utf-8")
    (root / ".env").write_text("SECRET=private\n", encoding="utf-8")
    (root / "local-script.py").write_text("print('custom')\n", encoding="utf-8")
    for folder in ("data", "logs", ".venv"):
        (root / folder).mkdir()
        (root / folder / "marker").write_text("old data", encoding="utf-8")
    (root / "hookbox" / "obsolete.py").write_text("old module", encoding="utf-8")
    return root


class FakeService:
    def __init__(self, active=True, fail_start=False):
        self.running = active
        self.fail_start = fail_start
        self.events = []

    def active(self):
        return self.running

    def change(self, action):
        self.events.append(action)
        self.running = action == "start"
        if self.running and self.fail_start:
            raise updater.UpdateError("start failed")


@pytest.mark.parametrize("prefix", ["", "hookbox-release"])
def test_zip_update_preserves_local_files_and_verifies_backup(tmp_path, installed, monkeypatch, prefix):
    archive = release_zip(tmp_path, prefix=prefix)
    before = updater.tree_signature(installed)
    setup_calls = []
    monkeypatch.setattr(updater, "setup", lambda root: setup_calls.append(root))
    service = FakeService()
    updater.update(installed, archive=archive, service=service)
    assert "# new" in (installed / "main.py").read_text()
    assert not (installed / "hookbox" / "obsolete.py").exists()
    backup = installed.with_name(installed.name + ".backup")
    assert updater.tree_signature(backup) == before
    for name in ("config.yaml", ".hookbox-token", ".env", "local-script.py", "data/marker", "logs/marker"):
        assert (installed / name).read_bytes() == (backup / name).read_bytes()
    assert setup_calls == [installed]
    assert service.events == ["stop", "start"]


def test_inactive_service_is_not_started_by_update(tmp_path, installed, monkeypatch):
    service = FakeService(active=False)
    monkeypatch.setattr(updater, "setup", lambda root: None)
    updater.update(installed, archive=release_zip(tmp_path), service=service)
    assert service.events == []


@pytest.mark.parametrize("name", [
    "../escape", "/absolute", "C:/drive", "hookbox/../escape", "hookbox\\escape",
    "hookbox/config.yaml", "hookbox/.hookbox-token", "hookbox/.env", "hookbox/.env.prod",
    "hookbox/.git/config", "hookbox/.venv/marker", "hookbox/data/secret", "hookbox/logs/log",
    "hookbox/scripts/.git/config", "hookbox/CON", "hookbox/trailing.", "hookbox/double//file",
])
def test_unsafe_archive_rejected_before_service_stop_or_backup(tmp_path, installed, name):
    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as output:
        for marker in updater.MARKERS:
            output.writestr("hookbox/" + marker, "valid marker")
        output.writestr(name, "unsafe")
    service = FakeService()
    before = updater.tree_signature(installed)
    with pytest.raises(updater.UpdateError):
        updater.update(installed, archive=archive, service=service)
    assert service.events == []
    assert updater.tree_signature(installed) == before
    assert not installed.with_name(installed.name + ".backup").exists()


@pytest.mark.parametrize("kind", ["symlink", "duplicate", "case_collision", "parent_case_collision", "parent_file", "missing_marker", "missing_powershell_setup", "too_large"])
def test_invalid_release_structures_are_rejected(tmp_path, installed, monkeypatch, kind):
    archive = tmp_path / "invalid.zip"
    with zipfile.ZipFile(archive, "w") as output:
        for marker in updater.MARKERS:
            if kind == "missing_marker" and marker == "main.py":
                continue
            if kind == "missing_powershell_setup" and marker == "scripts/setup-windows.ps1":
                continue
            output.writestr("release/" + marker, "marker")
        if kind == "symlink":
            entry = zipfile.ZipInfo("release/hookbox/link.py")
            entry.create_system = 3
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            output.writestr(entry, "../../external")
        elif kind == "duplicate":
            with pytest.warns(UserWarning):
                output.writestr("release/main.py", "duplicate")
        elif kind == "case_collision":
            output.writestr("release/hookbox/NAME.py", "one")
            output.writestr("release/hookbox/name.py", "two")
        elif kind == "parent_case_collision":
            output.writestr("release/hookbox/Subdir/first.py", "one")
            output.writestr("release/hookbox/subdir/second.py", "two")
        elif kind == "parent_file":
            output.writestr("release/hookbox/parent", "file")
            output.writestr("release/hookbox/parent/child", "child")
    if kind == "too_large":
        monkeypatch.setattr(updater, "MAX_ARCHIVE_BYTES", 2)
    with pytest.raises((updater.UpdateError, OSError)):
        updater.update(installed, archive=archive)


def test_update_failure_keeps_backup_and_stops_service(tmp_path, installed, monkeypatch):
    before = updater.tree_signature(installed)
    service = FakeService()
    def failing_setup(root):
        raise updater.UpdateError("configuration invalid")
    monkeypatch.setattr(updater, "setup", failing_setup)
    with pytest.raises(updater.UpdateError, match="No automatic restore"):
        updater.update(installed, archive=release_zip(tmp_path), service=service)
    assert "# new" in (installed / "main.py").read_text()
    assert updater.tree_signature(installed.with_name(installed.name + ".backup")) == before
    assert service.events == ["stop", "stop"]
    assert not service.running


def test_failed_restart_leaves_service_stopped(tmp_path, installed, monkeypatch):
    monkeypatch.setattr(updater, "setup", lambda root: None)
    service = FakeService(fail_start=True)
    with pytest.raises(updater.UpdateError, match="No automatic restore"):
        updater.update(installed, archive=release_zip(tmp_path), service=service)
    assert service.events == ["stop", "start", "stop"]
    assert not service.running


def test_backup_copy_failure_preserves_previous_backup_and_application(installed, monkeypatch):
    backup = installed.with_name(installed.name + ".backup")
    backup.mkdir()
    (backup / "earlier").write_text("keep")
    before = updater.tree_signature(installed)
    def incomplete_copy(source, destination):
        destination.mkdir()
        (destination / "partial").touch()
        raise updater.UpdateError("disk full")
    monkeypatch.setattr(updater, "copy_verified", incomplete_copy)
    with pytest.raises(updater.UpdateError, match="disk full"):
        updater.create_backup(installed)
    assert (backup / "earlier").read_text() == "keep"
    assert updater.tree_signature(installed) == before
    assert not list(installed.parent.glob(installed.name + ".backup-new-*"))


def test_backup_verification_rejects_changed_source(tmp_path, installed, monkeypatch):
    original = updater.tree_signature
    reads = []
    def signature(path):
        result = original(path)
        reads.append(path)
        if reads.count(installed) > 1:
            result["changed"] = ("file", "new")
        return result
    monkeypatch.setattr(updater, "tree_signature", signature)
    with pytest.raises(updater.UpdateError, match="verification failed"):
        updater.copy_verified(installed, tmp_path / "copy")


def test_restore_restores_full_snapshot_and_retains_discarded_tree(tmp_path, installed, monkeypatch):
    backup = updater.create_backup(installed)
    original = updater.tree_signature(backup)
    (installed / "config.yaml").write_text("changed after backup")
    (installed / "data" / "new").write_text("new data")
    modified = updater.tree_signature(installed)
    checks = []
    monkeypatch.setattr(updater, "check_restored_config", lambda root: checks.append(root))
    service = FakeService()
    updater.update(installed, restoring=True, service=service)
    assert updater.tree_signature(installed) == original
    assert updater.tree_signature(backup) == original
    discarded = list(installed.parent.glob(installed.name + ".restore-discard-*"))
    assert len(discarded) == 1
    assert updater.tree_signature(discarded[0]) == modified
    assert service.events == ["stop", "start"]
    assert checks == [installed]


def test_missing_restore_backup_does_not_stop_service(installed):
    service = FakeService()
    with pytest.raises(OSError):
        updater.update(installed, restoring=True, service=service)
    assert service.events == []


@pytest.mark.parametrize("missing", ["main.py", "hookbox", "scripts"])
def test_restore_recovers_an_installation_with_missing_application_files(installed, monkeypatch, missing):
    backup = updater.create_backup(installed)
    original = updater.tree_signature(backup)
    path = installed / missing
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()
    monkeypatch.setattr(updater, "check_restored_config", lambda root: None)
    updater.update(installed, restoring=True)
    assert updater.tree_signature(installed) == original


def test_posix_access_policy_preserves_service_group_and_traversal(tmp_path, monkeypatch):
    root = tmp_path / "code"
    root.mkdir()
    (root / "module.py").write_text("code")
    (root / "subdir").mkdir()
    (root / "subdir" / "script").write_text("script")
    calls = []
    permissions = []
    monkeypatch.setattr(updater.os, "chown", lambda path, uid, gid: calls.append((path, uid, gid)), raising=False)
    monkeypatch.setattr(Path, "chmod", lambda path, mode: permissions.append((path, mode)))
    previous = SimpleNamespace(st_mode=stat.S_IFDIR | 0o750, st_uid=123, st_gid=456)
    updater.apply_access_policy(root, previous, posix=True)
    assert len(calls) == 4
    assert all((uid, gid) == (123, 456) for _, uid, gid in calls)
    for path, mode in permissions:
        assert mode & 0o007 == 0
        assert mode & 0o040
        if path.is_dir():
            assert mode & 0o010


@pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and modes")
def test_posix_backup_restore_retains_owner_group_and_modes(installed, monkeypatch):
    (installed / "config.yaml").chmod(0o640)
    (installed / "hookbox").chmod(0o750)
    updater.create_backup(installed)
    (installed / "config.yaml").chmod(0o600)
    (installed / "hookbox").chmod(0o700)
    monkeypatch.setattr(updater, "check_restored_config", lambda root: None)
    updater.update(installed, restoring=True)
    assert stat.S_IMODE((installed / "config.yaml").stat().st_mode) == 0o640
    assert stat.S_IMODE((installed / "hookbox").stat().st_mode) == 0o750


@pytest.mark.skipif(os.name != "nt", reason="NTFS DACL preservation")
def test_windows_backup_and_restore_preserve_explicit_service_acl(installed, monkeypatch):
    original_root_acl = updater.windows_permissions().read(installed)
    subprocess.run(["icacls.exe", str(installed), "/grant", "*S-1-5-19:(OI)(CI)RX"], check=True, capture_output=True)
    subprocess.run(["icacls.exe", str(installed / "config.yaml"), "/grant", "*S-1-5-19:R"], check=True, capture_output=True)
    assert updater.windows_permissions().read(installed) != original_root_acl
    expected_root_acl = updater.permission_signature(installed)
    expected_config_acl = updater.permission_signature(installed / "config.yaml")
    backup = updater.create_backup(installed)
    assert updater.permission_signature(backup) == expected_root_acl
    assert updater.permission_signature(backup / "config.yaml") == expected_config_acl
    monkeypatch.setattr(updater, "check_restored_config", lambda root: None)
    updater.update(installed, restoring=True)
    assert updater.permission_signature(installed) == expected_root_acl
    assert updater.permission_signature(installed / "config.yaml") == expected_config_acl


@pytest.mark.skipif(os.name != "nt", reason="NTFS DACL preservation")
def test_windows_zip_update_preserves_code_directory_service_acl(tmp_path, installed, monkeypatch):
    subprocess.run(["icacls.exe", str(installed / "hookbox"), "/grant", "*S-1-5-19:(OI)(CI)RX"], check=True, capture_output=True)
    expected = updater.windows_permissions().read(installed / "hookbox")
    monkeypatch.setattr(updater, "setup", lambda root: None)
    updater.update(installed, archive=release_zip(tmp_path))
    assert updater.windows_permissions().read(installed / "hookbox") == expected


@pytest.mark.skipif(os.name != "nt", reason="NTFS DACL preservation")
def test_windows_venv_rebuild_preserves_explicit_service_acl(installed, monkeypatch):
    subprocess.run(["icacls.exe", str(installed / ".venv"), "/grant", "*S-1-5-19:(OI)(CI)RX"], check=True, capture_output=True)
    expected = updater.windows_permissions().read(installed / ".venv")
    def rebuild(arguments, **kwargs):
        (installed / ".venv").mkdir()
        (installed / ".venv" / "python.exe").write_text("placeholder")
        return subprocess.CompletedProcess(arguments, 0)
    monkeypatch.setattr(updater.subprocess, "run", rebuild)
    updater.setup(installed)
    assert updater.windows_permissions().read(installed / ".venv") == expected


def test_lock_prevents_second_updater_and_releases_after_failure(installed):
    with updater.update_lock(installed):
        with pytest.raises(updater.UpdateError, match="Another updater"):
            with updater.update_lock(installed):
                pytest.fail("Second updater acquired the lock")
    with updater.update_lock(installed):
        pass


def test_checked_delete_rejects_escape_and_links(tmp_path, installed):
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(updater.UpdateError, match="outside"):
        updater.checked_remove(outside, installed)
    assert outside.exists()
    link = installed / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation is unavailable")
    with pytest.raises(updater.UpdateError, match="link"):
        updater.checked_remove(link, installed)
    assert outside.exists()


def git(root, *arguments):
    return subprocess.run(["git", "-C", str(root), *arguments], text=True, check=True,
                          capture_output=True).stdout.strip()


@pytest.fixture
def git_install(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("Git is not installed")
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git(remote, "init", "--bare", "--initial-branch=main")
    author = release_tree(tmp_path / "author")
    git(author, "init", "--initial-branch=main")
    git(author, "config", "user.name", "Updater regression")
    git(author, "config", "user.email", "test@example.invalid")
    git(author, "add", ".")
    git(author, "commit", "-m", "initial")
    git(author, "remote", "add", "origin", str(remote))
    git(author, "push", "-u", "origin", "main")
    installed = tmp_path / "git installed"
    git(tmp_path, "clone", str(remote), str(installed))
    git(installed, "config", "user.name", "Updater regression")
    git(installed, "config", "user.email", "test@example.invalid")
    (installed / "config.yaml").write_text("private: unchanged\n")
    (installed / "local.txt").write_text("untracked local data")
    (author / "main.py").write_text("# new version\n")
    git(author, "add", "main.py")
    git(author, "commit", "-m", "update")
    git(author, "push")
    return installed, author


def test_git_update_fast_forwards_and_preserves_private_and_untracked_files(git_install, monkeypatch):
    installed, author = git_install
    before = git(installed, "rev-parse", "HEAD")
    monkeypatch.setattr(updater, "setup", lambda root: None)
    updater.update(installed, git=True)
    assert git(installed, "rev-parse", "HEAD") == git(author, "rev-parse", "HEAD")
    backup = installed.with_name(installed.name + ".backup")
    assert git(backup, "rev-parse", "HEAD") == before
    assert (installed / "config.yaml").read_text() == "private: unchanged\n"
    assert (installed / "local.txt").read_text() == "untracked local data"


@pytest.mark.parametrize("problem", ["dirty", "staged", "diverged", "untracked_collision", "private_release"])
def test_git_preflight_rejects_unsafe_update_before_stopping(git_install, problem):
    installed, author = git_install
    if problem in {"dirty", "staged", "diverged"}:
        (installed / "main.py").write_text("# local modification\n")
        if problem != "dirty":
            git(installed, "add", "main.py")
        if problem == "diverged":
            git(installed, "commit", "-m", "local commit")
    else:
        name = "config.yaml" if problem == "private_release" else "hookbox/collision.py"
        (author / name).write_text("incoming")
        git(author, "add", "-f", name)
        git(author, "commit", "-m", "unsafe change")
        git(author, "push")
        if problem == "untracked_collision":
            (installed / name).write_text("untracked local code")
    before = (installed / "main.py").read_bytes()
    service = FakeService()
    with pytest.raises(updater.UpdateError):
        updater.update(installed, git=True, service=service)
    assert service.events == []
    assert (installed / "main.py").read_bytes() == before
    assert not installed.with_name(installed.name + ".backup").exists()


def test_setup_rebuilds_only_venv_and_propagates_failure(installed, monkeypatch):
    calls = []
    def execute(arguments, **kwargs):
        calls.append((arguments, kwargs))
        return subprocess.CompletedProcess(arguments, 7)
    monkeypatch.setattr(updater.subprocess, "run", execute)
    with pytest.raises(updater.UpdateError, match="exit code 7"):
        updater.setup(installed)
    assert not (installed / ".venv").exists()
    assert (installed / "config.yaml").exists()
    assert calls[0][1]["env"]["HOOKBOX_PYTHON"] == sys.executable
    assert calls[0][1]["cwd"] == installed


def test_cli_refuses_virtualenv_before_update(installed, monkeypatch, capsys):
    monkeypatch.setattr(sys, "prefix", "virtual-env")
    monkeypatch.setattr(sys, "base_prefix", "base-python")
    assert updater.main(["--git", "--project-dir", str(installed)]) == 2
    assert "outside" in capsys.readouterr().err
    assert not installed.with_name(installed.name + ".backup").exists()


def test_cli_requires_one_source():
    for arguments in ([], ["--git", "--restore"], ["--zip", "release.zip", "--git"]):
        with pytest.raises(SystemExit) as error:
            updater.main(arguments)
        assert error.value.code == 2


@pytest.mark.parametrize("name", ["", "-bad", "name;command", "../name", "name with spaces"])
def test_service_name_rejects_command_injection(name):
    with pytest.raises(updater.UpdateError):
        updater.Service(name)


@pytest.mark.parametrize("numeric_state,expected", [("1", False), ("4", True)])
def test_windows_service_status_uses_language_independent_number(monkeypatch, numeric_state, expected):
    service = updater.Service("hookbox")
    service.windows = True
    calls = []
    monkeypatch.setattr(updater, "run", lambda args: calls.append(args) or numeric_state)
    assert service.active() is expected
    assert calls[0][0] == "powershell.exe"
    assert "[int]" in calls[0][-1]
    assert "Get-Service" in calls[0][-1]


def test_unknown_windows_service_state_is_not_treated_as_stopped(monkeypatch):
    service = updater.Service("hookbox")
    service.windows = True
    monkeypatch.setattr(updater, "run", lambda args: "2")
    with pytest.raises(updater.UpdateError):
        service.active()


def test_wrapper_help_runs_from_other_directory(tmp_path):
    environment = {**os.environ, "HOOKBOX_PYTHON": sys.executable}
    if os.name == "nt":
        command = ["cmd.exe", "/d", "/c", str(ROOT / "scripts" / "update-windows.bat"), "--help"]
    else:
        command = ["sh", str(ROOT / "scripts" / "update-linux.sh"), "--help"]
    result = subprocess.run(command, cwd=tmp_path, env=environment, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    for option in ("--git", "--zip", "--restore", "--service"):
        assert option in result.stdout


@pytest.mark.skipif(os.name != "nt", reason="Windows source archive launcher")
@pytest.mark.parametrize("arguments,expected", [(["--help"], 0), (["--wrongarg"], 2)])
def test_windows_update_wrapper_accepts_lf_source_archives(tmp_path, arguments, expected):
    scripts = tmp_path / "archive source" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("update-windows.bat", "update-windows.ps1", "update.py"):
        text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        (scripts / name).write_bytes(text.replace("\r\n", "\n").encode("utf-8"))
    result = subprocess.run(["cmd.exe", "/d", "/c", str(scripts / "update-windows.bat"), *arguments],
                            cwd=tmp_path, env={**os.environ, "HOOKBOX_PYTHON": sys.executable},
                            text=True, capture_output=True, timeout=10)
    assert result.returncode == expected, result.stderr
