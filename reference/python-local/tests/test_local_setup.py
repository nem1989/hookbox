"""Regressions for a self-contained local setup, without user config or secrets."""

import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import secrets
import shutil
import sys
import threading

import pytest
from fastapi.testclient import TestClient
import yaml

from hookbox.app import create_app
from hookbox.config import load_config


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def local_health_receiver():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append((self.path, self.headers.get("Authorization")))
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/healthz", received
        finally:
            server.shutdown()
            worker.join(timeout=5)
            assert not worker.is_alive()


@pytest.fixture
def local_setup(tmp_path, monkeypatch, local_health_receiver):
    # The actual ignored config.yaml belongs to the user and is never loaded here.
    monkeypatch.delenv("PYTHON_EXECUTABLE", raising=False)
    monkeypatch.delenv("WEBHOOK_TOKEN_SHA256", raising=False)
    token = secrets.token_urlsafe(32)
    install_dir = tmp_path / "local install"
    (install_dir / "examples").mkdir(parents=True)
    shutil.copyfile(ROOT / "examples" / "echo_payload.py", install_dir / "examples" / "echo_payload.py")
    health_url, received = local_health_receiver
    raw = {
        "general": {"host": "127.0.0.1", "port": 8080},
        "webhook": {
            "echo": {"expose_output": True, "actions": [{
                "type": "command", "command": [sys.executable, "examples/echo_payload.py"],
                "cwd": ".", "env": {"PYTHONIOENCODING": "utf-8"},
            }]},
            "health": {"expose_output": True, "actions": [{
                "type": "http", "url": health_url, "method": "GET",
            }]},
        },
        "security": {
            "roles": {"local_runner": ["echo", "health"]},
            "users": {"local": {"roles": ["local_runner"]}},
            "tokens": {"local_test": {"user": "local", "sha256": hashlib.sha256(token.encode()).hexdigest()}},
        },
    }
    config_path = install_dir / "config.yaml"
    config_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    config = load_config(config_path)
    with TestClient(create_app(config)) as client:
        yield client, {"Authorization": f"Bearer {token}"}, received


def test_literal_local_config_runs_relative_echo_without_environment(local_setup):
    client, auth, _ = local_setup
    payload = {"message": "Привет из локальной конфигурации", "nested": [1, None]}
    response = client.post("/hooks/echo", headers=auth, json=payload)
    assert response.status_code == 200
    result = response.json()["results"][0]
    assert result["exit_code"] == 0
    assert json.loads(result["stdout"]) == {"received": payload}


def test_literal_local_config_rejects_invalid_token_before_actions(local_setup, monkeypatch):
    client, _, received = local_setup
    monkeypatch.setattr("hookbox.app.execute_action", lambda *args: pytest.fail("Unauthorized action executed"))
    for path in ("/hooks/echo", "/hooks/health"):
        assert client.post(path, headers={"Authorization": "Bearer invalid-token"}, json={}).status_code == 401
        assert client.post(path, json={}).status_code == 401
    assert received == []
    assert client.get("/healthz").json() == {"status": "ok"}


def test_literal_local_config_executes_loopback_http_without_forwarding_token(local_setup):
    client, auth, received = local_setup
    response = client.post("/hooks/health", headers=auth)
    assert response.status_code == 200
    result = response.json()["results"][0]
    assert result["type"] == "http"
    assert result["status_code"] == 200
    assert json.loads(result["body"]) == {"status": "ok"}
    assert received == [("/healthz", None)]
