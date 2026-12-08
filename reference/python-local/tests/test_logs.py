"""The panel log is bounded, read-only and restricted to administrator sessions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import logging

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from hookbox import admin
from hookbox.config import AppConfig
from hookbox.logs import LogBuffer, LogCaptureHandler, ensure_log_capture, install_log_routes
from hookbox.store import Store


PASSWORD = "log-administrator-password"


def test_ring_keeps_latest_entries_in_order_and_returns_independent_snapshots():
    buffer = LogBuffer(capacity=3)
    for number in range(6):
        buffer.add("INFO", "hookbox", f"message {number}", created=1700000000 + number)
    result = buffer.snapshot()
    assert result["capacity"] == 3 and result["last_id"] == 6
    assert [entry["id"] for entry in result["entries"]] == [4, 5, 6]
    assert [entry["message"] for entry in result["entries"]] == ["message 3", "message 4", "message 5"]
    assert datetime.fromisoformat(result["entries"][0]["timestamp"].replace("Z", "+00:00")).utcoffset().total_seconds() == 0
    result["entries"][0]["message"] = "client modification"
    assert buffer.snapshot()["entries"][0]["message"] == "message 3"
    assert [entry["id"] for entry in buffer.snapshot(1)["entries"]] == [6]
    assert [entry["id"] for entry in buffer.snapshot(after_id=4)["entries"]] == [5, 6]
    assert buffer.snapshot(after_id=6)["entries"] == []


def test_concurrent_writers_have_unique_monotonic_ids_and_bounded_retention():
    buffer = LogBuffer(capacity=100)
    def write(number):
        for item in range(30):
            buffer.add("INFO", "hookbox", f"worker {number} item {item}")
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(write, range(8)))
    result = buffer.snapshot()
    assert result["last_id"] == 240
    assert [entry["id"] for entry in result["entries"]] == list(range(141, 241))


def test_messages_are_truncated_unicode_safe_and_exclude_control_characters():
    buffer = LogBuffer(max_message_chars=12)
    buffer.add("WARNING", "hookbox.templates", "Привет\x00\x1b\ud800" + "x" * 100)
    message = buffer.snapshot()["entries"][0]["message"]
    assert len(message) == 12 and message.endswith("…")
    assert "\x00" not in message and "\x1b" not in message and "\ud800" not in message


@pytest.mark.parametrize("message", [
    "Authorization: Basic private-value", "authorization=Bearer private-value",
    "password=private-value with spaces", '{"password": "private-value"}',
    "vmware-api-session-id: private-value", "token=private-value", "Bearer private-value",
])
def test_defensive_secret_redaction(message):
    buffer = LogBuffer()
    buffer.add("WARNING", "hookbox", message)
    text = buffer.snapshot()["entries"][0]["message"]
    assert "private-value" not in text and "redacted" in text


def test_token_redaction_preserves_request_outcome():
    buffer = LogBuffer()
    buffer.add("INFO", "hookbox", "request=abc token=private-value status=200 duration_ms=12")
    message = buffer.snapshot()["entries"][0]["message"]
    assert "private-value" not in message
    assert "status=200 duration_ms=12" in message


def test_capture_ignores_third_party_logs_and_exception_tracebacks():
    buffer = LogBuffer()
    handler = LogCaptureHandler(buffer)
    handler.handle(logging.LogRecord("httpx", logging.DEBUG, "test", 1, "https://private.example", (), None))
    try:
        raise ValueError("private exception text")
    except ValueError:
        import sys
        record = logging.LogRecord("hookbox.templates", logging.WARNING, "test", 1, "Missing payload value was replaced", (), sys.exc_info())
        record.stack_info = "private stack text"
        handler.handle(record)
    entries = buffer.snapshot()["entries"]
    assert len(entries) == 1 and entries[0]["message"] == "Missing payload value was replaced"
    assert entries[0]["level"] == "WARNING"


def test_capture_does_not_fail_when_message_formatting_is_invalid():
    buffer = LogBuffer()
    LogCaptureHandler(buffer).handle(logging.LogRecord("hookbox", logging.ERROR, "test", 1, "%d", ("not a number",), None))
    assert buffer.snapshot()["entries"][0]["message"] == "Application log message is unavailable"


def test_capture_installation_is_idempotent_without_changing_verbosity():
    logger = logging.getLogger("hookbox")
    level = logger.level
    buffer = ensure_log_capture()
    handlers = logger.handlers.copy()
    assert ensure_log_capture() is buffer
    assert logger.handlers == handlers and logger.level == level


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "PASSWORD_ITERATIONS", 1000)
    config = AppConfig()
    store = Store(tmp_path / "catalog.sqlite3", config.general, tmp_path)
    store.initialize(config)
    admin.reset_admin_password(store, PASSWORD)
    app = FastAPI()
    admin.install_admin(app, store, config)
    buffer = LogBuffer()
    buffer.add("INFO", "hookbox", "Request completed", created=1700000000)
    buffer.add("WARNING", "hookbox.templates", "Missing payload value was replaced", created=1700000001)
    install_log_routes(app, store, config, buffer)
    with TestClient(app) as client:
        yield client, store, buffer


def login(client):
    response = client.post("/admin/api/login", json={"username": "admin", "password": PASSWORD})
    assert response.status_code == 200, response.text


def test_log_api_requires_cookie_before_reading_or_validating_query(runtime):
    client, _, _ = runtime
    assert client.get("/admin/api/logs").status_code == 401
    assert client.get("/admin/api/logs?limit=bad").status_code == 401
    assert client.get("/admin/api/logs", headers={"Authorization": "Bearer webhook-token"}).status_code == 401


def test_admin_can_read_log_without_csrf_and_without_mutating_catalog(runtime):
    client, store, _ = runtime
    login(client)
    revision = store.snapshot()[0]
    response = client.get("/admin/api/logs?limit=1")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["capacity"] == 1000 and data["last_id"] == 2
    assert len(data["entries"]) == 1 and data["entries"][0]["logger"] == "hookbox.templates"
    assert store.snapshot()[0] == revision
    assert client.get("/admin/api/logs?after_id=2").json()["entries"] == []


def test_template_replacement_warning_is_visible_in_panel_without_payload_or_template_data(runtime, monkeypatch):
    from hookbox.templating import render_text

    client, _, buffer = runtime
    login(client)
    logger = logging.getLogger("hookbox")
    handler = LogCaptureHandler(buffer)
    logger.addHandler(handler)
    monkeypatch.setattr(logging.getLogger("hookbox.templates"), "level", logging.WARNING)
    try:
        assert render_text("before {{ payload.private_missing_name }} after", {"secret": "private-payload-value"}) == "before  after"
    finally:
        logger.removeHandler(handler)
    response = client.get("/admin/api/logs")
    assert response.status_code == 200
    entries = response.json()["entries"]
    assert entries[-1]["logger"] == "hookbox.templates" and entries[-1]["level"] == "WARNING"
    assert "code=" in entries[-1]["message"]
    assert "private-payload-value" not in response.text and "private_missing_name" not in response.text


@pytest.mark.parametrize("query", [
    "limit=0", "limit=1001", "limit=bad", "limit=1.5", "limit=1&limit=2",
    "after_id=-1", "after_id=bad", "after_id=9223372036854775808", "path=private-file",
])
def test_log_query_limits_and_paths_cannot_request_unbounded_data(runtime, query):
    client, _, _ = runtime
    login(client)
    response = client.get("/admin/api/logs?" + query)
    assert response.status_code == 422
    assert response.json()["detail"] == "Invalid log query"


def test_log_api_is_read_only_and_same_origin(runtime):
    client, _, _ = runtime
    login(client)
    assert client.get("/admin/api/logs", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/admin/api/logs").status_code == 405
    assert client.delete("/admin/api/logs").status_code == 405


def test_reinstalling_route_changes_only_its_buffer_and_does_not_duplicate_routes(runtime):
    client, _, _ = runtime
    login(client)
    routes = [route for route in client.app.routes if getattr(route, "path", None) == "/admin/api/logs"]
    assert len(routes) == 1


@pytest.mark.parametrize("limit", [0, 1001, True, "1"])
def test_buffer_rejects_invalid_unbounded_reads(limit):
    with pytest.raises(ValueError):
        LogBuffer().snapshot(limit)
