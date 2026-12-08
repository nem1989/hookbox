"""First-install configuration and token preservation regression coverage."""

import hashlib
import importlib.util
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest
import yaml

from hookbox.config import load_config
from hookbox.security import authenticate, is_allowed


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def initializer():
    spec = importlib.util.spec_from_file_location("hookbox_initializer_tests", ROOT / "scripts/initialize-config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / "Hookbox install with spaces"
    (root / "scripts").mkdir(parents=True)
    (root / "hookbox").mkdir()
    for name in ("config.py", "plugins.py", "vsphere.py", "templating.py", "__init__.py"):
        shutil.copyfile(ROOT / "hookbox" / name, root / "hookbox" / name)
    shutil.copyfile(ROOT / "scripts/initialize-config.py", root / "scripts/initialize-config.py")
    shutil.copyfile(ROOT / "examples/config.legacy.yaml", root / "config.example.yaml")
    return root


@pytest.fixture
def server_installation(installation):
    shutil.copyfile(ROOT / "config.example.yaml", installation / "config.example.yaml")
    return installation


def test_new_server_template_creates_no_credentials_or_database(initializer, server_installation, monkeypatch):
    monkeypatch.delenv("PYTHON_EXECUTABLE", raising=False)
    monkeypatch.delenv("WEBHOOK_TOKEN_SHA256", raising=False)
    assert initializer.initialize_config(server_installation)
    raw = yaml.safe_load((server_installation / "config.yaml").read_text(encoding="utf-8"))
    assert set(raw) == {"general"}
    config = load_config(server_installation / "config.yaml")
    assert config.general.database_path == server_installation / "data/hookbox.sqlite3"
    assert config.webhook == {}
    assert config.security.tokens == {}
    assert (server_installation / "logs").is_dir()
    assert not (server_installation / ".hookbox-token").exists()
    assert not (server_installation / "data").exists()
    assert not list(server_installation.glob(".hookbox-init-*"))


def test_new_template_preserves_old_token_without_importing_it(initializer, server_installation):
    original = b"old token must remain unchanged\r\n"
    token_path = server_installation / ".hookbox-token"
    token_path.write_bytes(original)
    assert initializer.initialize_config(server_installation)
    assert token_path.read_bytes() == original
    assert load_config(server_installation / "config.yaml").security.tokens == {}


def test_new_template_repeated_setup_keeps_settings_byte_for_byte(initializer, server_installation):
    assert initializer.initialize_config(server_installation)
    path = server_installation / "config.yaml"
    content = path.read_bytes() + b"# custom comment\r\n"
    path.write_bytes(content)
    assert not initializer.initialize_config(server_installation)
    assert path.read_bytes() == content
    assert not (server_installation / "data").exists()


@pytest.mark.parametrize("general", [
    {"port": "bad"}, {"database_path": ""}, {"unknown": True},
    {"url": "${PRIVATE_UNRELATED_VALUE}"}, {"database_path": "${PRIVATE_UNRELATED_VALUE}"},
    None,
])
def test_new_template_invalid_server_settings_do_not_publish_files(initializer, server_installation, general):
    (server_installation / "config.example.yaml").write_text(yaml.safe_dump({"general": general}), encoding="utf-8")
    assert initializer.main(["--project-root", str(server_installation)]) == 2
    assert not (server_installation / "config.yaml").exists()
    assert not (server_installation / ".hookbox-token").exists()
    assert not (server_installation / "data").exists()


def test_new_template_cli_explains_first_start_without_generating_password(server_installation, tmp_path):
    result = subprocess.run(
        [sys.executable, "-I", str(server_installation / "scripts/initialize-config.py")],
        cwd=tmp_path, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "Created config.yaml" in result.stdout
    assert "open /admin" in result.stdout
    assert "First server startup" in result.stdout
    assert ".hookbox-admin-password next to the database" in result.stdout
    assert "legacy client bearer token" not in result.stdout
    assert not (server_installation / "data").exists()


def assert_generated_config(root):
    token = (root / ".hookbox-token").read_text(encoding="ascii").strip()
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    config = load_config(root / "config.yaml")
    credential = config.security.tokens["echo_token"]
    assert credential.sha256 == hashlib.sha256(token.encode("ascii")).hexdigest()
    assert config.webhook["echo"].actions[0].command[0] == sys.executable
    assert config.webhook["echo"].actions[0].cwd == root
    principal = authenticate(config.security, token)
    assert principal is not None
    assert config.webhook["echo"].groups == ["integrations"]
    assert config.webhook["forward"].groups == ["integrations"]
    assert is_allowed(config.security, principal, "echo", webhook_groups=config.webhook["echo"].groups)
    assert not is_allowed(config.security, principal, "forward", webhook_groups=config.webhook["forward"].groups)
    assert token not in (root / "config.yaml").read_text(encoding="utf-8")
    assert "${" not in (root / "config.yaml").read_text(encoding="utf-8")
    assert (root / "logs").is_dir()
    return token


def test_initializer_creates_independent_random_credentials_and_literal_config(initializer, installation, tmp_path, monkeypatch):
    monkeypatch.delenv("PYTHON_EXECUTABLE", raising=False)
    monkeypatch.delenv("WEBHOOK_TOKEN_SHA256", raising=False)
    monkeypatch.chdir(tmp_path)
    assert initializer.initialize_config(installation) is True
    first_token = assert_generated_config(installation)
    another = tmp_path / "second install"
    another.mkdir()
    shutil.copyfile(ROOT / "examples/config.legacy.yaml", another / "config.example.yaml")
    assert initializer.initialize_config(another) is True
    assert assert_generated_config(another) != first_token
    assert not list(installation.glob(".hookbox-init-*"))


@pytest.mark.parametrize("has_token", [False, True])
def test_existing_config_preserved_byte_for_byte_without_rotating_token(initializer, installation, has_token):
    content = b"# exact user formatting\r\ncustom: \"do not rewrite\"\r\n"
    (installation / "config.yaml").write_bytes(content)
    if has_token:
        (installation / ".hookbox-token").write_bytes(b"user token must remain untouched\r\n")
    # Existing installs do not depend on the example being present or valid.
    (installation / "config.example.yaml").unlink()
    assert initializer.initialize_config(installation) is False
    assert (installation / "config.yaml").read_bytes() == content
    if has_token:
        assert (installation / ".hookbox-token").read_bytes() == b"user token must remain untouched\r\n"
    else:
        assert not (installation / ".hookbox-token").exists()
    assert (installation / "logs").is_dir()


def test_valid_orphan_token_is_reused(initializer, installation):
    token = "preserved_orphan_" + "x" * 32
    original = (token + "\n").encode("ascii")
    (installation / ".hookbox-token").write_bytes(original)
    assert initializer.initialize_config(installation) is True
    assert (installation / ".hookbox-token").read_bytes() == original
    config = load_config(installation / "config.yaml")
    assert authenticate(config.security, token) is not None


@pytest.mark.parametrize("content", [
    b"short-token\n", b"!" * 43, b"a" * 257,
    b"a" * 32 + b"\n" + b" " * 300 + b"unexpected-tail",
    b"\xff" * 40,
])
def test_malformed_existing_token_is_preserved_and_no_config_published(initializer, installation, content):
    (installation / ".hookbox-token").write_bytes(content)
    assert initializer.main(["--project-root", str(installation)]) == 2
    assert not (installation / "config.yaml").exists()
    assert (installation / ".hookbox-token").read_bytes() == content
    assert not list(installation.glob(".hookbox-init-*"))


@pytest.mark.parametrize("template", [
    "general: [", "[]", "general: {}\nwebhook: {}\n", "!!python/object:evil {}",
    "general: {}\nwebhook: {}\nsecurity: {}\n",
    "general: &loop {nested: *loop}\nwebhook: {}\nsecurity: {}\n",
])
def test_bad_template_cannot_publish_config_or_credentials(initializer, installation, template):
    (installation / "config.example.yaml").write_text(template, encoding="utf-8")
    assert initializer.main(["--project-root", str(installation)]) == 2
    assert not (installation / "config.yaml").exists()
    assert not (installation / ".hookbox-token").exists()


def test_unexpected_environment_placeholder_is_rejected_before_writes(initializer, installation, monkeypatch):
    template = yaml.safe_load((installation / "config.example.yaml").read_text(encoding="utf-8"))
    template["webhook"]["echo"]["actions"][0]["env"]["UNKNOWN"] = "${PRIVATE_UNRELATED_VALUE}"
    monkeypatch.setenv("PRIVATE_UNRELATED_VALUE", "private-value-must-not-be-used")
    (installation / "config.example.yaml").write_text(yaml.safe_dump(template), encoding="utf-8")
    assert initializer.main(["--project-root", str(installation)]) == 2
    assert not (installation / "config.yaml").exists()
    assert not (installation / ".hookbox-token").exists()


@pytest.mark.parametrize("change", ["invalid-port", "unknown-role", "empty-actions"])
def test_semantically_invalid_template_is_rejected_before_writes(initializer, installation, change):
    template = yaml.safe_load((installation / "config.example.yaml").read_text(encoding="utf-8"))
    if change == "invalid-port":
        template["general"]["port"] = "not-a-port"
    elif change == "unknown-role":
        template["security"]["users"]["integration"]["roles"].append("unknown")
    else:
        # Preserve both required placeholders elsewhere so schema checking is exercised.
        template["webhook"]["forward"]["actions"] = []
    (installation / "config.example.yaml").write_text(yaml.safe_dump(template), encoding="utf-8")
    assert initializer.main(["--project-root", str(installation)]) == 2
    assert not (installation / "config.yaml").exists()
    assert not (installation / ".hookbox-token").exists()


def test_concurrent_token_creation_uses_winning_token_hash(initializer, installation, monkeypatch):
    original_mkdir = Path.mkdir
    winner = "concurrent_winner_" + "z" * 32

    def mkdir_with_race(path, *args, **kwargs):
        result = original_mkdir(path, *args, **kwargs)
        if path == installation / "logs":
            (installation / ".hookbox-token").write_text(winner + "\n", encoding="ascii")
        return result

    monkeypatch.setattr(Path, "mkdir", mkdir_with_race)
    assert initializer.initialize_config(installation) is True
    config = load_config(installation / "config.yaml")
    assert authenticate(config.security, winner) is not None
    assert (installation / ".hookbox-token").read_text().strip() == winner


def test_exclusive_publish_preserves_existing_and_racing_files(initializer, installation, monkeypatch):
    existing = installation / "existing.txt"
    existing.write_text("original", encoding="utf-8")
    assert initializer.create_exclusive(installation, existing.name, "replacement", 0o600) is False
    assert existing.read_text() == "original"

    def competing_link(source, destination, **kwargs):
        Path(destination).write_text("another installer won", encoding="utf-8")
        raise FileExistsError

    monkeypatch.setattr(initializer.os, "link", competing_link)
    assert initializer.create_exclusive(installation, "racing.txt", "replacement", 0o600) is False
    assert (installation / "racing.txt").read_text() == "another installer won"
    assert not list(installation.glob(".hookbox-init-*"))


@pytest.mark.parametrize("name", ["config.yaml", ".hookbox-token", "config.example.yaml", "logs"])
def test_initializer_rejects_symlinks_without_touching_targets(initializer, installation, tmp_path, name):
    target = tmp_path / "untouched-target"
    if name == "logs":
        target.mkdir()
    else:
        target.write_text("keep me", encoding="utf-8")
    path = installation / name
    if path.exists():
        path.unlink()
    try:
        path.symlink_to(target, target_is_directory=name == "logs")
    except OSError:
        pytest.skip("Symlink creation is unavailable for this account")
    assert initializer.main(["--project-root", str(installation)]) == 2
    if name == "logs":
        assert list(target.iterdir()) == []
    else:
        assert target.read_text() == "keep me"


def test_checked_path_rejects_windows_reparse_metadata(initializer, installation, monkeypatch):
    original_lstat = Path.lstat

    def lstat(path, *args, **kwargs):
        if path == installation / "config.yaml":
            return SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_file_attributes=0x400)
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(ValueError, match="reparse"):
        initializer.checked_path(installation, "config.yaml")


@pytest.mark.parametrize("name,is_directory", [("config.yaml", True), ("logs", False)])
def test_initializer_rejects_wrong_path_types(initializer, installation, name, is_directory):
    path = installation / name
    if is_directory:
        path.mkdir()
    else:
        path.write_bytes(b"keep")
    assert initializer.main(["--project-root", str(installation)]) == 2
    assert path.is_dir() if is_directory else path.read_bytes() == b"keep"


def test_isolated_cli_works_from_unrelated_directory_and_never_prints_token(installation, tmp_path):
    result = subprocess.run(
        [sys.executable, "-I", str(installation / "scripts/initialize-config.py")],
        cwd=tmp_path, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    token = assert_generated_config(installation)
    assert token not in result.stdout + result.stderr
    assert "Created config.yaml" in result.stdout
    again = subprocess.run(
        [sys.executable, "-I", str(installation / "scripts/initialize-config.py")],
        cwd=tmp_path, capture_output=True, text=True, timeout=15,
    )
    assert again.returncode == 0, again.stderr
    assert "Existing config.yaml preserved" in again.stdout
    assert (installation / ".hookbox-token").read_text().strip() == token
    assert token not in again.stdout + again.stderr


@pytest.mark.skipif(os.name == "nt", reason="POSIX file mode semantics")
def test_new_install_files_have_restricted_posix_modes(initializer, installation):
    assert initializer.initialize_config(installation) is True
    assert stat.S_IMODE((installation / ".hookbox-token").stat().st_mode) == 0o600
    assert stat.S_IMODE((installation / "config.yaml").stat().st_mode) == 0o640
    assert stat.S_IMODE((installation / "logs").stat().st_mode) & 0o007 == 0
