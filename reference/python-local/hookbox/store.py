"""Transactional SQLite catalog for hooks and their access rules."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
from typing import Iterator

from pydantic import ValidationError

from .config import AppConfig, CommandAction, ConfigError, GeneralConfig


SCHEMA_VERSION = 2
_LEGACY_TABLES = ("webhooks", "roles", "users", "tokens")
_TABLES = (*_LEGACY_TABLES, "plugins")


class StoreError(ValueError):
    """Database state cannot be used; messages contain no catalog values."""


class StoreConflict(StoreError):
    """Another editor saved a newer catalog revision."""


def catalog_data(config: AppConfig) -> dict:
    """Serialize without turning an omitted HTTP body into an explicit null."""
    return {
        "webhook": {
            name: hook.model_dump(mode="json", exclude_unset=True)
            for name, hook in config.webhook.items()
        },
        "security": {
            kind: {
                name: value.model_dump(mode="json", exclude_unset=True)
                for name, value in getattr(config.security, kind).items()
            }
            for kind in ("roles", "users", "tokens")
        },
        "plugins": {
            name: plugin.model_dump(mode="json", exclude_unset=True)
            for name, plugin in config.plugins.items()
        },
    }


class Store:
    def __init__(self, path: Path, general: GeneralConfig, base_dir: Path | None = None):
        self.path = Path(path).resolve()
        self.general = general.model_copy(deep=True)
        self.base_dir = (Path(base_dir) if base_dir is not None else Path.cwd()).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # New database files contain executable configuration and credential hashes.
        try:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
        self._create_schema()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """A separate connection per operation; commit on success, always close."""
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _create_schema(self) -> None:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            tables = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            if "metadata" in tables:
                row = connection.execute("SELECT value FROM metadata WHERE key = 'schema_version'").fetchone()
                if row is not None and row[0] == "1":
                    if not set(_LEGACY_TABLES) <= tables or "plugins" in tables:
                        raise StoreError("Incomplete or inconsistent database schema")
                    # The plugin catalog is additive; preserve the revision,
                    # hooks, authorization records and administrator sessions.
                    connection.execute("CREATE TABLE plugins (name TEXT PRIMARY KEY, data TEXT NOT NULL)")
                    connection.execute("UPDATE metadata SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION),))
                    tables.add("plugins")
                    row = (str(SCHEMA_VERSION),)
                if row is None or row[0] != str(SCHEMA_VERSION):
                    raise StoreError("Unsupported database schema version")
                if not set(_TABLES) <= tables:
                    raise StoreError("Incomplete database schema")
                return
            if tables:
                raise StoreError("Existing database is not a Hookbox catalog")
            connection.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            for table in _TABLES:
                connection.execute(f"CREATE TABLE {table} (name TEXT PRIMARY KEY, data TEXT NOT NULL)")
            connection.executemany(
                "INSERT INTO metadata(key, value) VALUES (?, ?)",
                (("schema_version", str(SCHEMA_VERSION)), ("revision", "0"), ("initialized", "0")),
            )

    def _validate(self, data: dict) -> AppConfig:
        if not isinstance(data, dict) or set(data) not in ({"webhook", "security"}, {"webhook", "security", "plugins"}):
            raise ConfigError("Catalog must contain webhook, security and optional plugins")
        try:
            return AppConfig.model_validate({"general": self.general, **data})
        except ValidationError as exc:
            issues = "; ".join(
                f"{'.'.join(map(str, error['loc'])) or 'root'}: {error['type']}"
                for error in exc.errors(include_input=False, include_context=False, include_url=False)
            )
            raise ConfigError(f"Invalid catalog ({issues})") from None
        except (RecursionError, ValueError, TypeError):
            raise ConfigError("Invalid catalog") from None

    @staticmethod
    def _metadata(connection: sqlite3.Connection) -> tuple[bool, int]:
        metadata = dict(connection.execute("SELECT key, value FROM metadata"))
        if metadata.get("schema_version") != str(SCHEMA_VERSION):
            raise StoreError("Unsupported database schema version")
        if metadata.get("initialized") not in {"0", "1"}:
            raise StoreError("Invalid database metadata")
        try:
            revision = int(metadata["revision"])
        except (KeyError, ValueError):
            raise StoreError("Invalid database metadata") from None
        if revision < 0:
            raise StoreError("Invalid database metadata")
        return metadata["initialized"] == "1", revision

    @staticmethod
    def _write(connection: sqlite3.Connection, config: AppConfig) -> None:
        data = catalog_data(config)
        for table in _TABLES:
            if table == "webhooks":
                entries = data["webhook"]
            elif table == "plugins":
                entries = data["plugins"]
            else:
                entries = data["security"][table]
            connection.execute(f"DELETE FROM {table}")
            connection.executemany(
                f"INSERT INTO {table}(name, data) VALUES (?, ?)",
                ((name, json.dumps(value, ensure_ascii=True, allow_nan=False)) for name, value in entries.items()),
            )

    def initialize(self, seed: AppConfig) -> bool:
        """Import the initial YAML once, including when that catalog is empty."""
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            initialized, _ = self._metadata(connection)
            if initialized:
                return False
            config = self._validate(catalog_data(seed))
            self._write(connection, config)
            connection.execute("UPDATE metadata SET value = '1' WHERE key = 'initialized'")
            connection.execute("UPDATE metadata SET value = '1' WHERE key = 'revision'")
        return True

    def _resolved(self, config: AppConfig) -> AppConfig:
        from .plugins import resolve_plugin_paths

        for hook in config.webhook.values():
            for action in hook.actions:
                if isinstance(action, CommandAction):
                    action._base_dir = self.base_dir
                    if not isinstance(action.cwd, str):
                        action.cwd = (self.base_dir / action.cwd).resolve() if action.cwd is not None else self.base_dir
        return resolve_plugin_paths(config, self.base_dir)

    def snapshot(self) -> tuple[int, AppConfig]:
        with self.connection() as connection:
            connection.execute("BEGIN")
            initialized, revision = self._metadata(connection)
            if not initialized:
                raise StoreError("Database catalog has not been initialized")
            try:
                objects = {
                    table: {
                        row["name"]: json.loads(row["data"])
                        for row in connection.execute(f"SELECT name, data FROM {table} ORDER BY name")
                    }
                    for table in _TABLES
                }
                config = self._validate({
                    "webhook": objects["webhooks"],
                    "security": {kind: objects[kind] for kind in ("roles", "users", "tokens")},
                    "plugins": objects["plugins"],
                })
            except (ConfigError, ValueError, TypeError, RecursionError):
                raise StoreError("Stored catalog is invalid") from None
        return revision, self._resolved(config)

    def save(self, data: dict, expected_revision: int) -> tuple[int, AppConfig]:
        if type(expected_revision) is not int or expected_revision < 1:
            raise ConfigError("Expected a positive catalog revision")
        # Validate the envelope before acquiring a write transaction. Legacy
        # callers may omit plugins, but must never erase settings they cannot edit.
        if not isinstance(data, dict) or set(data) not in ({"webhook", "security"}, {"webhook", "security", "plugins"}):
            raise ConfigError("Catalog must contain webhook, security and optional plugins")
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            initialized, revision = self._metadata(connection)
            if not initialized:
                raise StoreError("Database catalog has not been initialized")
            if expected_revision != revision:
                raise StoreConflict("Catalog changed; reload before saving")
            if "plugins" not in data or (isinstance(data["plugins"], dict) and "vsphere" in data["plugins"]):
                try:
                    plugins = {row["name"]: json.loads(row["data"]) for row in connection.execute("SELECT name, data FROM plugins")}
                except (ValueError, TypeError, RecursionError):
                    raise StoreError("Stored plugin catalog is invalid") from None
                if "plugins" not in data:
                    data = {**data, "plugins": plugins}
                else:
                    from .vsphere_secrets import restore_passwords
                    data = {**data, "plugins": restore_passwords(data["plugins"], plugins)}
            config = self._validate(data)
            self._write(connection, config)
            revision += 1
            connection.execute("UPDATE metadata SET value = ? WHERE key = 'revision'", (str(revision),))
        return revision, self._resolved(config)
