"""Local administrator credentials, cookie sessions and the management API."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from .config import AppConfig, ConfigError, StrictModel
from .store import Store, StoreConflict, StoreError


STATIC_DIR = Path(__file__).with_name("static")
COOKIE_NAME = "hookbox_admin"
SESSION_SECONDS = 12 * 60 * 60
PASSWORD_ITERATIONS = 600_000
BODY_LIMIT = 1_048_576
LOGIN_LIMIT = 5
LOGIN_WINDOW = 60


def _schema(store: Store) -> None:
    with store.connection() as connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS admin_credentials (
            id INTEGER PRIMARY KEY CHECK (id = 1), salt TEXT NOT NULL,
            digest TEXT NOT NULL, iterations INTEGER NOT NULL)""")
        connection.execute("""CREATE TABLE IF NOT EXISTS admin_sessions (
            digest TEXT PRIMARY KEY, csrf TEXT NOT NULL, expires REAL NOT NULL)""")
        connection.execute("""CREATE TABLE IF NOT EXISTS admin_login_attempts (
            client TEXT PRIMARY KEY, started REAL NOT NULL, attempts INTEGER NOT NULL)""")


def _password_bytes(password: str) -> bytes:
    if not isinstance(password, str) or not 12 <= len(password) <= 1024:
        raise ValueError("Administrator password must contain 12 to 1024 characters")
    try:
        return password.encode("utf-8")
    except UnicodeError:
        raise ValueError("Administrator password contains invalid characters") from None


def _password_record(password: str) -> tuple[str, str, int]:
    encoded = _password_bytes(password)
    salt = secrets.token_hex(32)
    digest = hashlib.pbkdf2_hmac("sha256", encoded, bytes.fromhex(salt), PASSWORD_ITERATIONS).hex()
    return salt, digest, PASSWORD_ITERATIONS


def _matches(password: str, record) -> bool:
    try:
        encoded = _password_bytes(password)
        digest = hashlib.pbkdf2_hmac("sha256", encoded, bytes.fromhex(record[0]), record[2]).hex()
    except (ValueError, TypeError, UnicodeError):
        return False
    return hmac.compare_digest(digest, record[1])


def initialize_admin(store: Store) -> Path | None:
    """Create one password, saving it privately before making the account usable."""
    _schema(store)
    password_path = store.path.parent / ".hookbox-admin-password"
    with store.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM admin_credentials WHERE id = 1").fetchone():
            return None
        password = secrets.token_urlsafe(24)
        record = _password_record(password)
        try:
            descriptor = os.open(password_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise ValueError("Initial administrator password file already exists; use --set-admin-password to recover access") from None
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(password + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        connection.execute("INSERT INTO admin_credentials VALUES (1, ?, ?, ?)", record)
    return password_path


def reset_admin_password(store: Store, password: str) -> None:
    """Set a password from the local CLI and invalidate all existing sessions."""
    record = _password_record(password)
    _schema(store)
    with store.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("INSERT OR REPLACE INTO admin_credentials VALUES (1, ?, ?, ?)", record)
        connection.execute("DELETE FROM admin_sessions")
        connection.execute("DELETE FROM admin_login_attempts")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _limit_attempts(store: Store, client: str) -> None:
    now = time.time()
    with store.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM admin_login_attempts WHERE started <= ?", (now - LOGIN_WINDOW,))
        for key, limit in (("client:" + client, LOGIN_LIMIT), ("global", LOGIN_LIMIT * 6)):
            row = connection.execute("SELECT attempts FROM admin_login_attempts WHERE client = ?", (key,)).fetchone()
            if row is not None and row[0] >= limit:
                raise HTTPException(429, "Too many login attempts. Try again later.", headers={"Retry-After": str(LOGIN_WINDOW)})
        for key in ("client:" + client, "global"):
            connection.execute(
                "INSERT INTO admin_login_attempts VALUES (?, ?, 1) ON CONFLICT(client) DO UPDATE SET attempts = attempts + 1",
                (key, now),
            )


def _login(store: Store, username: str, password: str, client: str) -> tuple[str, str]:
    _limit_attempts(store, client)
    with store.connection() as connection:
        row = connection.execute("SELECT salt, digest, iterations FROM admin_credentials WHERE id = 1").fetchone()
    if row is None or not _matches(password, row) or username != "admin":
        raise HTTPException(401, "Invalid administrator credentials")
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    with store.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute("SELECT salt, digest, iterations FROM admin_credentials WHERE id = 1").fetchone()
        if current is None or tuple(current) != tuple(row):
            raise HTTPException(401, "Administrator password changed; sign in again")
        connection.execute("DELETE FROM admin_sessions WHERE expires <= ?", (time.time(),))
        connection.execute("INSERT INTO admin_sessions VALUES (?, ?, ?)", (_digest(token), csrf, time.time() + SESSION_SECONDS))
    return token, csrf


def _session(store: Store, token: str | None) -> str:
    if not token or len(token) > 128:
        raise HTTPException(401, "Administrator login required")
    try:
        digest = _digest(token)
    except UnicodeError:
        raise HTTPException(401, "Administrator login required") from None
    with store.connection() as connection:
        row = connection.execute("SELECT csrf, expires FROM admin_sessions WHERE digest = ?", (digest,)).fetchone()
    if row is None or row[1] <= time.time():
        raise HTTPException(401, "Administrator login required")
    return row[0]


def _same_origin(request: Request, config: AppConfig) -> None:
    origins = request.headers.getlist("origin")
    expected = config.general.admin_origin or f"{request.url.scheme}://{request.url.netloc}"
    if origins and (len(origins) != 1 or origins[0] != expected):
        raise HTTPException(403, "Cross-origin administration is not allowed")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Cross-origin administration is not allowed")


async def _authorized(request: Request, store: Store, config: AppConfig, *, mutate: bool = False) -> str:
    _same_origin(request, config)
    csrf = await run_in_threadpool(_session, store, request.cookies.get(COOKIE_NAME))
    if mutate:
        tokens = request.headers.getlist("x-csrf-token")
        if len(tokens) != 1 or not hmac.compare_digest(tokens[0].encode("utf-8"), csrf.encode("ascii")):
            raise HTTPException(403, "Missing or invalid CSRF token")
    return csrf


async def _body(request: Request) -> dict:
    if request.headers.get("content-encoding", "identity").lower() != "identity":
        raise HTTPException(415, "Content-Encoding is not supported")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected application/json")
    length = request.headers.get("content-length")
    if length is not None:
        try:
            size = int(length)
        except ValueError:
            raise HTTPException(400, "Invalid Content-Length") from None
        if size < 0:
            raise HTTPException(400, "Invalid Content-Length")
        if size > BODY_LIMIT:
            raise HTTPException(413, "Request body is too large")

    async def collect() -> bytes:
        result = bytearray()
        async for chunk in request.stream():
            if len(result) + len(chunk) > BODY_LIMIT:
                raise HTTPException(413, "Request body is too large")
            result.extend(chunk)
        return bytes(result)

    def invalid_number(value):
        raise ValueError("Non-finite JSON number")

    def finite_number(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("Non-finite JSON number")
        return result

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    try:
        raw = await asyncio.wait_for(collect(), timeout=30)
        result = json.loads(raw.decode("utf-8"), parse_constant=invalid_number, parse_float=finite_number, object_pairs_hook=unique_pairs)
        # Reject escaped lone surrogates as well as invalid raw UTF-8.
        json.dumps(result, ensure_ascii=False).encode("utf-8")
    except TimeoutError:
        raise HTTPException(408, "Request body timed out") from None
    except ClientDisconnect:
        raise HTTPException(400, "Client disconnected") from None
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid JSON body") from None
    if not isinstance(result, dict):
        raise HTTPException(422, "Expected a JSON object")
    return result


class _Login(StrictModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


class _Catalog(StrictModel):
    revision: int = Field(ge=0)
    webhook: dict
    security: dict
    plugins: dict | None = None


class _Token(StrictModel):
    revision: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=128)
    user: str = Field(min_length=1, max_length=128)
    roles: list[str] | None = None
    enabled: bool = True


class _Password(StrictModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=12, max_length=1024)


def _validate(model, data):
    try:
        return model.model_validate(data)
    except ValidationError:
        raise HTTPException(422, "Invalid fields or values") from None


def _catalog(revision: int, config: AppConfig) -> dict:
    from .plugins import plugin_metadata
    from .vsphere_secrets import public_plugins

    result = config.model_dump(mode="json", exclude_unset=True)
    # Return complete top-level objects even for a brand-new empty database.
    return {"revision": revision, "webhook": result.get("webhook", {}), "security": config.security.model_dump(mode="json", exclude_unset=True), "plugins": public_plugins({name: plugin.model_dump(mode="json") for name, plugin in config.plugins.items()}), "plugin_catalog": plugin_metadata(), "general": config.general.model_dump(mode="json")}


def _save(store: Store, data: dict, revision: int) -> dict:
    try:
        saved_revision, config = store.save(data, revision)
    except StoreConflict:
        raise HTTPException(409, "Settings changed in another session. Reload before saving.") from None
    except StoreError:
        raise
    except (ValidationError, ConfigError, ValueError):
        raise HTTPException(422, "Invalid configuration. Check webhook paths, action fields and permission references.") from None
    return _catalog(saved_revision, config)


def _issue_token(store: Store, body: _Token) -> dict:
    revision, config = store.snapshot()
    if revision != body.revision:
        raise HTTPException(409, "Settings changed in another session. Reload before saving.")
    if body.name in config.security.tokens:
        raise HTTPException(409, "A token with this name already exists")
    data = _catalog(revision, config)
    token = secrets.token_urlsafe(32)
    data["security"].setdefault("tokens", {})[body.name] = {
        "user": body.user, "sha256": _digest(token), "roles": body.roles, "enabled": body.enabled,
    }
    result = _save(store, {"webhook": data["webhook"], "security": data["security"], "plugins": data["plugins"]}, revision)
    result["token"] = token
    return result


def _change_password(store: Store, old_password: str, new_password: str, client: str) -> None:
    _limit_attempts(store, client)
    with store.connection() as connection:
        row = connection.execute("SELECT salt, digest, iterations FROM admin_credentials WHERE id = 1").fetchone()
    if row is None or not _matches(old_password, row):
        raise HTTPException(401, "Current administrator password is incorrect")
    record = _password_record(new_password)
    with store.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute("SELECT salt, digest, iterations FROM admin_credentials WHERE id = 1").fetchone()
        if current is None or tuple(current) != tuple(row):
            raise HTTPException(409, "Administrator password changed in another session")
        connection.execute("UPDATE admin_credentials SET salt = ?, digest = ?, iterations = ? WHERE id = 1", record)
        connection.execute("DELETE FROM admin_sessions")


def install_admin(app: FastAPI, store: Store, config: AppConfig) -> None:
    """Register management routes before the dynamic webhook catch-all."""
    _schema(store)
    from .logs import install_log_routes
    install_log_routes(app, store, config)

    @app.middleware("http")
    async def admin_headers(request: Request, call_next):
        administration = request.url.path == "/admin" or request.url.path.startswith("/admin/")
        try:
            response = await call_next(request)
        except (StoreError, sqlite3.Error):
            if not administration:
                raise
            response = JSONResponse({"detail": "Administrator storage is unavailable. Try again later."}, status_code=503)
        if administration:
            response.headers.update({
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'",
            })
        return response

    @app.api_route("/admin", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/admin/", methods=["GET", "HEAD"], include_in_schema=False)
    async def index():
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html")

    @app.api_route("/admin/static/{asset}", methods=["GET", "HEAD"], include_in_schema=False)
    async def static_asset(asset: str):
        media = {"app.js": "text/javascript", "style.css": "text/css"}
        if asset not in media:
            raise HTTPException(404, "Not found")
        return FileResponse(STATIC_DIR / asset, media_type=media[asset])

    @app.post("/admin/api/login", include_in_schema=False)
    async def login(request: Request):
        _same_origin(request, config)
        body = _validate(_Login, await _body(request))
        token, csrf = await run_in_threadpool(_login, store, body.username, body.password, request.client.host if request.client else "unknown")
        response = JSONResponse({"authenticated": True, "csrf": csrf})
        response.set_cookie(COOKIE_NAME, token, max_age=SESSION_SECONDS, httponly=True,
                            secure=request.url.scheme == "https" or config.general.ssl is not None or (config.general.admin_origin or "").startswith("https://"),
                            samesite="strict", path="/admin")
        return response

    @app.get("/admin/api/session", include_in_schema=False)
    async def session(request: Request):
        return {"authenticated": True, "csrf": await _authorized(request, store, config)}

    @app.post("/admin/api/logout", include_in_schema=False)
    async def logout(request: Request):
        await _authorized(request, store, config, mutate=True)
        def revoke():
            with store.connection() as connection:
                connection.execute("DELETE FROM admin_sessions WHERE digest = ?", (_digest(request.cookies[COOKIE_NAME]),))
        await run_in_threadpool(revoke)
        response = Response(status_code=204)
        response.delete_cookie(COOKIE_NAME, path="/admin")
        return response

    @app.get("/admin/api/config", include_in_schema=False)
    async def get_config(request: Request):
        await _authorized(request, store, config)
        revision, current = await run_in_threadpool(store.snapshot)
        return _catalog(revision, current)

    @app.get("/admin/api/plugins/{plugin_id}/discover", include_in_schema=False)
    @app.get("/admin/api/interpreters/{plugin_id}/discover", include_in_schema=False)
    async def discover_plugin(request: Request, plugin_id: str):
        # Discovery only inspects the server's known installation paths. It
        # neither executes a discovered program nor writes catalog settings.
        await _authorized(request, store, config)
        from .plugins import PLUGIN_REGISTRY

        provider = PLUGIN_REGISTRY.get(plugin_id)
        if (provider is None
                or (provider.discover is None and provider.discover_context is None)
                or (request.url.path.startswith("/admin/api/interpreters/") and provider.category != "interpreter")):
            raise HTTPException(404, "Plugin discovery is not available")
        try:
            if provider.discover_context is not None:
                versions = await run_in_threadpool(provider.discover_context, store.base_dir)
            else:
                versions = await run_in_threadpool(provider.discover)
        except Exception:
            # Paths and environment details belong to the administrator's
            # machine; avoid returning raw filesystem exceptions to the UI.
            raise HTTPException(503, "Discovery is unavailable. Add executable paths manually or try again.") from None
        return {"versions": versions}

    @app.put("/admin/api/config", include_in_schema=False)
    async def put_config(request: Request):
        await _authorized(request, store, config, mutate=True)
        body = _validate(_Catalog, await _body(request))
        if "plugins" in body.model_fields_set and body.plugins is None:
            raise HTTPException(422, "Plugins must be an object")
        data = {"webhook": body.webhook, "security": body.security}
        if body.plugins is not None:
            data["plugins"] = body.plugins
        return await run_in_threadpool(_save, store, data, body.revision)

    @app.post("/admin/api/tokens", include_in_schema=False)
    async def issue_token(request: Request):
        await _authorized(request, store, config, mutate=True)
        body = _validate(_Token, await _body(request))
        return await run_in_threadpool(_issue_token, store, body)

    @app.post("/admin/api/password", include_in_schema=False)
    async def change_password(request: Request):
        await _authorized(request, store, config, mutate=True)
        body = _validate(_Password, await _body(request))
        await run_in_threadpool(_change_password, store, body.current_password, body.new_password, request.client.host if request.client else "unknown")
        response = Response(status_code=204)
        response.delete_cookie(COOKIE_NAME, path="/admin")
        return response
