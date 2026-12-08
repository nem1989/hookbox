"""Bounded application logs for the authenticated management panel."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import logging
import re
import threading
import time

from fastapi import FastAPI, HTTPException, Request

from .config import AppConfig
from .store import Store


LOG_CAPACITY = 1000
MAX_MESSAGE_CHARS = 8192
_SECRET_MARKER = re.compile(
    r"(?im)\b((?:proxy-)?authorization|password|passwd|secret|vmware-api-session-id|session[_-]id)[\"']?\s*([=:])[^\r\n]*"
)
_TOKEN_VALUE = re.compile(r"(?i)\b(token|csrf)[\"']?\s*([=:])\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)")
_BEARER = re.compile(r"(?i)\bBearer\s+[^\s,;]+")
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _safe_text(value: str, limit: int) -> str:
    # Error records must never return exception tracebacks. Callers also avoid
    # logging payloads and rendered values; this is an extra header/secret guard.
    value = _SECRET_MARKER.sub(lambda match: match.group(1) + match.group(2) + " [redacted]", value)
    value = _TOKEN_VALUE.sub(lambda match: match.group(1) + match.group(2) + "[redacted]", value)
    value = _BEARER.sub("Bearer [redacted]", value)
    value = _CONTROLS.sub("?", value).encode("utf-8", errors="replace").decode("utf-8")
    return value if len(value) <= limit else value[:max(0, limit - 1)] + "…"


class LogBuffer:
    """An in-memory process-local ring with atomic, monotonic sequence IDs."""

    def __init__(self, capacity: int = LOG_CAPACITY, max_message_chars: int = MAX_MESSAGE_CHARS):
        if type(capacity) is not int or not 1 <= capacity <= LOG_CAPACITY:
            raise ValueError("Invalid log capacity")
        if type(max_message_chars) is not int or not 1 <= max_message_chars <= MAX_MESSAGE_CHARS:
            raise ValueError("Invalid log message limit")
        self.capacity = capacity
        self.max_message_chars = max_message_chars
        self._entries: deque[dict] = deque(maxlen=capacity)
        self._last_id = 0
        self._lock = threading.Lock()

    def add(self, level: str, logger: str, message: str, *, created: float | None = None) -> None:
        try:
            timestamp = datetime.fromtimestamp(time.time() if created is None else created, timezone.utc)
        except (ValueError, OverflowError, OSError):
            timestamp = datetime.now(timezone.utc)
        entry = {
            "timestamp": timestamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": _safe_text(str(level), 32),
            "logger": _safe_text(str(logger), 128),
            "message": _safe_text(str(message), self.max_message_chars),
        }
        with self._lock:
            self._last_id += 1
            entry["id"] = self._last_id
            self._entries.append(entry)

    def snapshot(self, limit: int = 200, after_id: int | None = None) -> dict:
        if type(limit) is not int or not 1 <= limit <= LOG_CAPACITY:
            raise ValueError("Invalid log limit")
        if after_id is not None and (type(after_id) is not int or not 0 <= after_id <= 2**63 - 1):
            raise ValueError("Invalid log cursor")
        with self._lock:
            entries = [entry.copy() for entry in self._entries if after_id is None or entry["id"] > after_id]
            return {"entries": entries[-limit:], "last_id": self._last_id, "capacity": self.capacity}


class LogCaptureHandler(logging.Handler):
    """Capture only Hookbox messages; third-party HTTP logs may contain secrets."""

    def __init__(self, buffer: LogBuffer):
        super().__init__(level=logging.DEBUG)
        self.buffer = buffer

    def emit(self, record: logging.LogRecord) -> None:
        if record.name != "hookbox" and not record.name.startswith("hookbox."):
            return
        try:
            message = record.getMessage()
        except Exception:
            message = "Application log message is unavailable"
        # Deliberately use getMessage rather than format: exc_info/stack_info can
        # include private values from a network client or a failed template.
        self.buffer.add(record.levelname, record.name, message, created=record.created)


_BUFFER = LogBuffer()
_HANDLER = LogCaptureHandler(_BUFFER)
_INSTALL_LOCK = threading.Lock()


def ensure_log_capture() -> LogBuffer:
    """Install one handler without changing the configured logging verbosity."""
    with _INSTALL_LOCK:
        logger = logging.getLogger("hookbox")
        if _HANDLER not in logger.handlers:
            logger.addHandler(_HANDLER)
    return _BUFFER


def _query(request: Request) -> tuple[int, int | None]:
    if any(key not in {"limit", "after_id"} for key in request.query_params):
        raise HTTPException(422, "Invalid log query")
    values = {}
    for name, default, maximum in (("limit", 200, LOG_CAPACITY), ("after_id", None, 2**63 - 1)):
        raw = request.query_params.getlist(name)
        if not raw:
            values[name] = default
            continue
        if len(raw) != 1 or not re.fullmatch(r"[0-9]{1,19}", raw[0]):
            raise HTTPException(422, "Invalid log query")
        value = int(raw[0])
        if value > maximum or (name == "limit" and value < 1):
            raise HTTPException(422, "Invalid log query")
        values[name] = value
    return values["limit"], values["after_id"]


def install_log_routes(app: FastAPI, store: Store, config: AppConfig, buffer: LogBuffer | None = None) -> None:
    """Register a read-only log snapshot route behind the administrator session."""
    app.state.hookbox_log_buffer = ensure_log_capture() if buffer is None else buffer
    if getattr(app.state, "hookbox_log_routes_installed", False):
        return
    app.state.hookbox_log_routes_installed = True

    @app.get("/admin/api/logs", include_in_schema=False)
    async def get_logs(request: Request):
        from .admin import _authorized

        # Authenticate first, including for invalid queries. There are no file
        # paths or write/clear operations in the log API.
        await _authorized(request, store, config)
        limit, after_id = _query(request)
        return request.app.state.hookbox_log_buffer.snapshot(limit, after_id)
