"""Retiring YAML preserves imported bytes, service permissions and prior backups."""

import importlib.util
import os
from pathlib import Path
import stat
import subprocess

import pytest
import yaml

from hookbox import migration
from hookbox.config import ConfigError


ORIGINAL = b"# original comments\r\ngeneral: {port: 8080}\r\nwebhook: {}\r\nsecurity: {}\r\n"


@pytest.fixture
def config_path(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_bytes(ORIGINAL)
    return path


def test_expected_import_bytes_mismatch_has_no_side_effects(config_path):
    with pytest.raises(ConfigError, match="since import"):
        migration.retire_yaml_catalog(config_path, expected_bytes=b"another configuration")
    assert config_path.read_bytes() == ORIGINAL
    assert sorted(path.name for path in config_path.parent.iterdir()) == ["config.yaml"]


def test_expected_bytes_are_checked_even_for_server_only_configuration(config_path):
    config_path.write_bytes(b"general: {}\n")
    with pytest.raises(ConfigError, match="since import"):
        migration.retire_yaml_catalog(config_path, expected_bytes=ORIGINAL)
    assert config_path.read_bytes() == b"general: {}\n"


def test_backup_is_independent_of_replacement_and_retains_original_bytes(config_path):
    backup = migration.retire_yaml_catalog(config_path, expected_bytes=ORIGINAL)
    assert backup.read_bytes() == ORIGINAL
    assert yaml.safe_load(config_path.read_text()) == {"general": {"port": 8080}}
    config_path.write_text("general: {port: 9090}", encoding="utf-8")
    assert backup.read_bytes() == ORIGINAL
    assert not list(config_path.parent.glob(".hookbox-init-*"))


def test_concurrent_edit_after_backup_is_preserved_without_mutating_snapshot(config_path, monkeypatch):
    original_publish = migration._publish_backup
    changed = b"general: {port: 9090}\nwebhook: {}\nsecurity: {}\n"
    def edit_after_backup(*args):
        original_publish(*args)
        config_path.write_bytes(changed)
    monkeypatch.setattr(migration, "_publish_backup", edit_after_backup)
    with pytest.raises(ConfigError, match="changed during migration"):
        migration.retire_yaml_catalog(config_path, expected_bytes=ORIGINAL)
    assert config_path.read_bytes() == changed
    assert config_path.with_name("config.yaml.pre-sqlite.yaml").read_bytes() == ORIGINAL
    assert not list(config_path.parent.glob(".hookbox-init-*"))


def test_backup_publication_failure_does_not_rewrite_source(config_path, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("hardlinks unavailable")
    monkeypatch.setattr(migration.os, "link", fail)
    with pytest.raises(OSError):
        migration.retire_yaml_catalog(config_path, expected_bytes=ORIGINAL)
    assert config_path.read_bytes() == ORIGINAL
    assert not config_path.with_name("config.yaml.pre-sqlite.yaml").exists()
    assert not list(config_path.parent.glob(".hookbox-init-*"))


def test_existing_matching_backup_is_reused_without_overwriting(config_path):
    backup = config_path.with_name("config.yaml.pre-sqlite.yaml")
    backup.write_bytes(ORIGINAL)
    before = backup.stat()
    assert migration.retire_yaml_catalog(config_path, expected_bytes=ORIGINAL) == backup
    after = backup.stat()
    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns


@pytest.mark.parametrize("content", [b"old backup", b""])
def test_existing_different_backup_is_never_replaced(config_path, content):
    backup = config_path.with_name("config.yaml.pre-sqlite.yaml")
    backup.write_bytes(content)
    with pytest.raises(ConfigError):
        migration.retire_yaml_catalog(config_path, expected_bytes=ORIGINAL)
    assert config_path.read_bytes() == ORIGINAL
    assert backup.read_bytes() == content


def test_symlink_backup_is_rejected(config_path, tmp_path):
    target = tmp_path / "other.yaml"
    target.write_bytes(ORIGINAL)
    backup = config_path.with_name("config.yaml.pre-sqlite.yaml")
    try:
        backup.symlink_to(target)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ConfigError):
        migration.retire_yaml_catalog(config_path, expected_bytes=ORIGINAL)
    assert target.read_bytes() == config_path.read_bytes() == ORIGINAL


@pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and permissions")
def test_migration_preserves_posix_permissions_and_owner(config_path):
    config_path.chmod(0o640)
    before = config_path.stat()
    backup = migration.retire_yaml_catalog(config_path, expected_bytes=ORIGINAL)
    for path in (config_path, backup):
        metadata = path.stat()
        assert stat.S_IMODE(metadata.st_mode) == 0o640
        assert (metadata.st_uid, metadata.st_gid) == (before.st_uid, before.st_gid)


@pytest.mark.skipif(os.name != "posix", reason="POSIX ownership restoration")
def test_changed_owner_requires_chown_before_chmod(tmp_path, monkeypatch):
    from types import SimpleNamespace
    path = tmp_path / "temp"
    path.write_text("data")
    current = path.stat()
    target = SimpleNamespace(st_uid=current.st_uid + 1, st_gid=current.st_gid + 1, st_mode=0o640)
    calls = []
    monkeypatch.setattr(migration.os, "chown", lambda *args, **kwargs: calls.append(("chown", args, kwargs)))
    monkeypatch.setattr(migration.os, "chmod", lambda *args, **kwargs: calls.append(("chmod", args, kwargs)))
    migration._preserve_posix_metadata(path, target)
    assert [item[0] for item in calls] == ["chown", "chmod"]
    assert calls[0][1][1:] == (target.st_uid, target.st_gid)
    assert calls[1][1][1] == 0o640


@pytest.mark.skipif(os.name != "nt", reason="Windows native DACL preservation")
@pytest.mark.parametrize("protected", [False, True])
def test_migration_preserves_windows_service_dacl(config_path, protected):
    # Use the updater's tested descriptor reader only as an independent assertion.
    spec = importlib.util.spec_from_file_location("migration_permission_probe", Path(__file__).resolve().parents[1] / "scripts" / "update.py")
    updater = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(updater)
    subprocess.run(["icacls.exe", str(config_path), "/grant", "*S-1-5-19:R"], check=True, capture_output=True)
    if protected:
        subprocess.run(["icacls.exe", str(config_path), "/inheritance:d"], check=True, capture_output=True)
    original = updater.permission_signature(config_path)
    backup = migration.retire_yaml_catalog(config_path, expected_bytes=ORIGINAL)
    assert updater.permission_signature(config_path) == original
    assert updater.permission_signature(backup) == original
    assert backup.read_bytes() == ORIGINAL


@pytest.mark.parametrize("raw", [b"[broken yaml", b"\xff", b"[]"])
def test_invalid_yaml_is_rejected_without_backup(config_path, raw):
    config_path.write_bytes(raw)
    with pytest.raises(ConfigError):
        migration.retire_yaml_catalog(config_path)
    assert config_path.read_bytes() == raw
    assert not config_path.with_name("config.yaml.pre-sqlite.yaml").exists()
