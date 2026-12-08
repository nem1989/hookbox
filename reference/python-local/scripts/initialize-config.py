"""Prepare first-run configuration without replacing an existing installation."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile

import yaml

# -I isolates the interpreter from user-supplied Python paths. Load the schema
# explicitly from this installer's application directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hookbox.config import AppConfig


def checked_path(root: Path, name: str, *, directory: bool = False) -> Path:
    path = root / name
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return path
    if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"Path must not be a link or reparse point: {name}")
    if directory and not stat.S_ISDIR(metadata.st_mode):
        raise ValueError(f"Expected directory: {name}")
    if not directory and not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"Expected regular file: {name}")
    return path


def create_exclusive(root: Path, name: str, content: str, mode: int) -> bool:
    """Publish a complete file atomically, never overwriting a concurrent writer."""
    destination = checked_path(root, name)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".hookbox-init-", dir=root)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        checked_path(root, name)
        try:
            os.link(temporary, destination, follow_symlinks=False)
        except FileExistsError:
            checked_path(root, name)
            return False
        return True
    finally:
        temporary.unlink()


def read_token(root: Path) -> str:
    path = checked_path(root, ".hookbox-token")
    with path.open(encoding="ascii") as handle:
        content = handle.read(258)
    if len(content) > 257 or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}\n?", content):
        raise ValueError("Existing .hookbox-token is invalid; preserve it and inspect manually")
    return content.rstrip("\n")


def initialize_config(project_root: Path) -> bool:
    original = project_root.absolute()
    metadata = original.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & 0x400:
        raise ValueError("Project root must be an existing real directory")
    root = original.resolve(strict=True)
    config_path = checked_path(root, "config.yaml")
    logs = checked_path(root, "logs", directory=True)
    if config_path.exists():
        logs.mkdir(mode=0o750, exist_ok=True)
        return False

    template_path = checked_path(root, "config.example.yaml")
    try:
        template = yaml.safe_load(template_path.read_text(encoding="utf-8-sig"))
    except (yaml.YAMLError, UnicodeError):
        raise ValueError("Invalid config.example.yaml") from None
    if not isinstance(template, dict) or "general" not in template:
        raise ValueError("Template must contain general settings")

    if set(template) == {"general"}:
        # New installations keep only server settings in YAML. The application
        # initializes SQLite and administrator access on its first startup.
        text = yaml.safe_dump(template, sort_keys=False, allow_unicode=True)
        if re.search(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", text):
            raise ValueError("Unexpected environment placeholder in config.example.yaml")
        AppConfig.model_validate(template)
        logs.mkdir(mode=0o750, exist_ok=True)
        return create_exclusive(
            root, "config.yaml",
            "# Hookbox server settings. Manage hooks and access in /admin.\n" + text,
            0o640,
        )

    if not {"general", "webhook", "security"} <= template.keys():
        raise ValueError("Legacy template must contain general, webhook and security")

    token_path = checked_path(root, ".hookbox-token")
    token_exists = token_path.exists()
    token = read_token(root) if token_exists else secrets.token_urlsafe(32)

    def render(token_value: str) -> str:
        variables = {
            "PYTHON_EXECUTABLE": sys.executable,
            "WEBHOOK_TOKEN_SHA256": hashlib.sha256(token_value.encode("ascii")).hexdigest(),
        }
        used = set()

        def replace(match: re.Match) -> str:
            name = match.group(1)
            if name not in variables:
                raise ValueError("Unexpected environment placeholder in config.example.yaml")
            used.add(name)
            return variables[name]

        def expand(value):
            if isinstance(value, str):
                return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", replace, value)
            if isinstance(value, list):
                return [expand(item) for item in value]
            if isinstance(value, dict):
                return {key: expand(item) for key, item in value.items()}
            return value

        document = expand(template)
        if used != variables.keys():
            raise ValueError("Template must contain Python executable and token hash placeholders")
        AppConfig.model_validate(document)
        return "# Created by Hookbox setup. Local settings are preserved on repeated setup.\n" + yaml.safe_dump(document, sort_keys=False, allow_unicode=True)

    config_text = render(token)  # Validate the template before the first write.
    logs.mkdir(mode=0o750, exist_ok=True)
    if not token_exists and not create_exclusive(root, ".hookbox-token", token + "\n", 0o600):
        token = read_token(root)
        config_text = render(token)
    return create_exclusive(root, "config.yaml", config_text, 0o640)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    try:
        created = initialize_config(args.project_root)
    except (OSError, ValueError, RecursionError):
        print("Configuration initialization failed. Check project paths, template and permissions; existing files were not overwritten.", file=sys.stderr)
        return 2
    if created:
        print("Created config.yaml. Start Hookbox and open /admin to configure hooks and access.")
        print("First server startup creates the administrator password in .hookbox-admin-password next to the database.")
        if (args.project_root / ".hookbox-token").is_file():
            print("A legacy client bearer token is stored in .hookbox-token; keep it private.")
    else:
        print("Existing config.yaml preserved. Its settings and tokens were not changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
