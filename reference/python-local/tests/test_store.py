"""SQLite persistence, first-run imports, and concurrent catalog edits."""

from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import os
import sqlite3
import stat
import threading

import pytest

from hookbox.config import AppConfig, ConfigError, GeneralConfig
from hookbox.store import Store, StoreConflict, StoreError, catalog_data


def seed():
    return AppConfig.model_validate({
        "webhook": {
            "echo": {
                "groups": ["diagnostics"],
                "actions": [{"type": "command", "command": ["unused", "hello"], "cwd": "scripts"}],
            },
        },
        "security": {
            "roles": {"operator": {"groups": ["diagnostics"]}},
            "users": {"alice": {"roles": ["operator"]}},
            "tokens": {"ci": {"user": "alice", "sha256": hashlib.sha256(b"secret").hexdigest()}},
        },
    })


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path / "data" / "hookbox.sqlite3", GeneralConfig(), base_dir=tmp_path)
    assert instance.initialize(seed())
    return instance


def test_catalog_survives_reopen_and_uses_server_configuration(store):
    revision, config = store.snapshot()
    assert revision == 1
    assert config.webhook["echo"].groups == ["diagnostics"]
    assert config.webhook["echo"].actions[0].cwd == store.base_dir / "scripts"
    assert config.security.tokens["ci"].sha256 == hashlib.sha256(b"secret").hexdigest()
    reopened = Store(store.path, GeneralConfig(port=9001), base_dir=store.base_dir)
    assert reopened.snapshot()[1].general.port == 9001
    assert catalog_data(reopened.snapshot()[1]) == catalog_data(config)


def test_save_changes_revision_and_never_reimports_old_yaml(store):
    data = catalog_data(seed())
    data["webhook"]["echo"]["enabled"] = False
    revision, result = store.save(data, expected_revision=1)
    assert revision == 2
    assert not result.webhook["echo"].enabled
    reopened = Store(store.path, store.general)
    assert not reopened.initialize(seed())
    assert not reopened.snapshot()[1].webhook["echo"].enabled


def test_empty_first_import_is_still_initialized(tmp_path):
    store = Store(tmp_path / "empty.sqlite3", GeneralConfig())
    assert store.initialize(AppConfig(webhook={}, security={}))
    assert not store.initialize(seed())
    assert store.snapshot()[1].webhook == {}
    assert store.snapshot()[0] == 1


def test_removing_all_records_is_not_reseeded_on_restart(store):
    store.save({"webhook": {}, "security": {}}, expected_revision=1)
    reopened = Store(store.path, store.general)
    assert not reopened.initialize(seed())
    assert reopened.snapshot()[1].webhook == {}


@pytest.mark.parametrize("change", [
    lambda data: data["webhook"].clear(),
    lambda data: data["security"]["roles"].clear(),
    lambda data: data["security"]["users"].clear(),
    lambda data: data["webhook"]["echo"].update(groups=["unknown"]),
    lambda data: data["security"]["tokens"]["ci"].update(roles=["unknown"]),
    lambda data: data["webhook"]["echo"].update(actions=[]),
])
def test_invalid_edit_preserves_every_table_and_revision(store, change):
    before = catalog_data(store.snapshot()[1])
    data = catalog_data(seed())
    change(data)
    with pytest.raises(ConfigError):
        store.save(data, expected_revision=1)
    assert store.snapshot()[0] == 1
    assert catalog_data(store.snapshot()[1]) == before


@pytest.mark.parametrize("data", [{}, {"webhook": {}}, {"security": {}}, {"webhook": {}, "security": {}, "general": {}}, []])
def test_save_requires_complete_catalog_without_server_edits(store, data):
    with pytest.raises(ConfigError):
        store.save(data, expected_revision=1)
    assert store.snapshot()[0] == 1


@pytest.mark.parametrize("revision", [None, "1", True, 0, -1, 1.0])
def test_invalid_revision_cannot_write(store, revision):
    with pytest.raises(ConfigError):
        store.save(catalog_data(seed()), expected_revision=revision)


def test_stale_editor_cannot_overwrite_new_catalog(store):
    original = catalog_data(seed())
    changed = copy.deepcopy(original)
    changed["webhook"]["echo"]["enabled"] = False
    store.save(changed, 1)
    with pytest.raises(StoreConflict):
        store.save(original, 1)
    assert not store.snapshot()[1].webhook["echo"].enabled


def test_failed_write_rolls_back_partial_catalog_and_revision(store, monkeypatch):
    before = catalog_data(store.snapshot()[1])

    def fail_after_mutation(connection, config):
        connection.execute("DELETE FROM webhooks")
        connection.execute("DELETE FROM tokens")
        raise sqlite3.OperationalError("simulated write failure")

    monkeypatch.setattr(store, "_write", fail_after_mutation)
    with pytest.raises(sqlite3.OperationalError, match="simulated"):
        store.save(catalog_data(seed()), 1)
    assert store.snapshot()[0] == 1
    assert catalog_data(store.snapshot()[1]) == before


def test_failed_initial_import_can_be_retried_without_partial_data(tmp_path, monkeypatch):
    store = Store(tmp_path / "retry.sqlite3", GeneralConfig())
    original = store._write

    def fail_after_mutation(connection, config):
        connection.execute("INSERT INTO webhooks VALUES ('partial', '{}')")
        raise sqlite3.OperationalError("simulated initialization failure")

    monkeypatch.setattr(store, "_write", fail_after_mutation)
    with pytest.raises(sqlite3.OperationalError):
        store.initialize(seed())
    monkeypatch.setattr(store, "_write", original)
    assert store.initialize(seed())
    assert set(store.snapshot()[1].webhook) == {"echo"}


def test_two_simultaneous_editors_have_exactly_one_winner(store):
    barrier = threading.Barrier(2)

    def save(value):
        editor = Store(store.path, store.general, base_dir=store.base_dir)
        data = catalog_data(seed())
        data["webhook"]["echo"]["actions"][0]["command"][-1] = value
        barrier.wait()
        try:
            editor.save(data, 1)
        except StoreConflict:
            return None
        return value

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(save, ("first", "second")))
    winner = next(value for value in results if value is not None)
    assert results.count(None) == 1
    assert store.snapshot()[0] == 2
    assert store.snapshot()[1].webhook["echo"].actions[0].command[-1] == winner


def test_concurrent_first_import_does_not_merge_catalogs(tmp_path):
    path = tmp_path / "race.sqlite3"
    barrier = threading.Barrier(2)

    def initialize(name):
        store = Store(path, GeneralConfig())
        config = AppConfig(webhook={name: {"actions": [{"type": "command", "command": [name]}]}}, security={})
        barrier.wait()
        return name, store.initialize(config)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(initialize, ("one", "two")))
    winner = next(name for name, created in results if created)
    assert sum(created for _, created in results) == 1
    assert set(Store(path, GeneralConfig()).snapshot()[1].webhook) == {winner}


@pytest.mark.parametrize("extra", [{}, {"body": None}, {"forward_payload": True}, {"body": {"nested": [1, None]}}])
def test_http_body_presence_survives_every_round_trip(tmp_path, extra):
    action = {"type": "http", "url": "https://example.com/webhook", **extra}
    config = AppConfig(webhook={"http": {"actions": [action]}}, security={})
    store = Store(tmp_path / "body.sqlite3", config.general)
    store.initialize(config)
    for revision in (1, 2, 3):
        current_revision, snapshot = store.snapshot()
        assert current_revision == revision
        current_action = snapshot.webhook["http"].actions[0]
        assert ("body" in current_action.model_fields_set) == ("body" in extra)
        assert current_action.forward_payload == extra.get("forward_payload", False)
        assert current_action.body == extra.get("body")
        store.save(catalog_data(snapshot), revision)


def test_relative_working_directory_is_kept_on_disk_and_resolved_at_runtime(store):
    with store.connection() as connection:
        document = json.loads(connection.execute("SELECT data FROM webhooks WHERE name = ?", ("echo",)).fetchone()[0])
    assert document["actions"][0]["cwd"] == "scripts"
    assert store.snapshot()[1].webhook["echo"].actions[0].cwd == store.base_dir / "scripts"
    data = catalog_data(seed())
    del data["webhook"]["echo"]["actions"][0]["cwd"]
    assert store.save(data, 1)[1].webhook["echo"].actions[0].cwd == store.base_dir


def test_database_edits_are_visible_to_other_store_instances(store):
    observer = Store(store.path, store.general)
    assert observer.snapshot()[1].webhook["echo"].enabled
    data = catalog_data(seed())
    data["webhook"]["echo"]["enabled"] = False
    store.save(data, 1)
    assert not observer.snapshot()[1].webhook["echo"].enabled


def test_future_schema_is_rejected_without_rewriting_database(store):
    with store.connection() as connection:
        connection.execute("UPDATE metadata SET value = '999' WHERE key = 'schema_version'")
    before = store.path.read_bytes()
    with pytest.raises(StoreError, match="Unsupported database schema"):
        Store(store.path, store.general)
    assert store.path.read_bytes() == before
    with pytest.raises(StoreError, match="Unsupported database schema"):
        store.snapshot()


def test_unrelated_database_is_not_adopted(tmp_path):
    path = tmp_path / "foreign.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE unrelated (value TEXT)")
    before = path.read_bytes()
    with pytest.raises(StoreError, match="not a Hookbox"):
        Store(path, GeneralConfig())
    assert path.read_bytes() == before


def test_validation_error_does_not_expose_secret_values(store):
    data = catalog_data(seed())
    secret = "do-not-expose-this-secret"
    data["security"]["tokens"]["ci"]["sha256"] = secret
    with pytest.raises(ConfigError) as exc:
        store.save(data, 1)
    assert secret not in str(exc.value)
    assert "security.tokens.ci.sha256" in str(exc.value)


def test_sql_parameter_binding_preserves_action_text(store):
    data = catalog_data(seed())
    payload = "'); DROP TABLE webhooks; --"
    data["webhook"]["echo"]["actions"][0]["command"][-1] = payload
    store.save(data, 1)
    assert store.snapshot()[1].webhook["echo"].actions[0].command[-1] == payload


def test_connection_commits_success_and_rolls_back_failure(store):
    with store.connection() as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        connection.execute("CREATE TABLE extension (name TEXT)")
        connection.execute("INSERT INTO extension VALUES ('persist')")
    with pytest.raises(RuntimeError):
        with store.connection() as connection:
            connection.execute("INSERT INTO extension VALUES ('rollback')")
            raise RuntimeError("abort")
    with store.connection() as connection:
        assert [row[0] for row in connection.execute("SELECT name FROM extension")] == ["persist"]
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def test_snapshot_and_save_require_initialized_catalog(tmp_path):
    store = Store(tmp_path / "empty.sqlite3", GeneralConfig())
    with pytest.raises(StoreError, match="not been initialized"):
        store.snapshot()
    with pytest.raises(StoreError, match="not been initialized"):
        store.save(catalog_data(seed()), 1)


@pytest.mark.parametrize("damaged", ["not json secret-text", json.dumps({"actions": []})])
def test_corrupt_database_is_rejected_without_leaking_values(store, damaged):
    with store.connection() as connection:
        connection.execute("UPDATE webhooks SET data = ?", (damaged,))
    with pytest.raises(StoreError, match="Stored catalog is invalid") as exc:
        store.snapshot()
    assert "secret-text" not in str(exc.value)


@pytest.mark.skipif(os.name == "nt", reason="POSIX database file modes")
def test_new_database_is_private(tmp_path):
    store = Store(tmp_path / "data" / "hookbox.sqlite3", GeneralConfig())
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700
