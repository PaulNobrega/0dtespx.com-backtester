"""Mount prefix, CORS origins and repository-relative data paths.

The app is served behind a prefix (production: ``https://host/backtester/``), so
the browser has to resolve its assets against the mount directory (a ``<base>``
tag), the API client has to build absolute URLs from that same tag, and the proxy
only forwards. These tests pin that contract.
"""

from __future__ import annotations

import http.client
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from backend import config

REPO = Path(__file__).resolve().parents[1]
#: The marker frontend/index.html carries where the server writes its <base> tag.
BASE_MARKER = '<base href="{{ base_href }}">'


@pytest.fixture
def fresh_settings(tmp_path, monkeypatch):
    """A settings instance built only from init kwargs (no .env, no inherited env)."""
    for key in ("DATABASE_PATH", "SECRET_KEY_FILE", "MARKET_DATA_DIR", "BASE_PATH", "ALLOWED_ORIGINS", "RELOAD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "_settings", None)

    def build(**kwargs):
        monkeypatch.setattr(config, "_settings", None)
        return config.Settings(_env_file=None, **kwargs)

    return build


def test_base_path_is_normalised_to_one_canonical_form(fresh_settings):
    assert fresh_settings(BASE_PATH="").base_path == ""
    assert fresh_settings(BASE_PATH="/").base_path == "" and fresh_settings(BASE_PATH="/").base_or_root == "/"
    assert fresh_settings(BASE_PATH="/backtester/").base_path == "/backtester"
    assert fresh_settings(BASE_PATH="backtester").base_path == "/backtester"
    assert fresh_settings(BASE_PATH="/backtester").base_or_root == "/backtester/"


def test_allowed_origins_are_split_and_named_not_a_wildcard(fresh_settings):
    assert fresh_settings(ALLOWED_ORIGINS="").allowed_origins_list == []
    assert fresh_settings(ALLOWED_ORIGINS="https://host.example, http://localhost:3000 ,").allowed_origins_list == [
        "https://host.example",
        "http://localhost:3000",
    ]


def test_relative_data_paths_are_anchored_to_the_repository_root(fresh_settings, tmp_path, monkeypatch):
    """Starting from another directory must not create a second database."""
    monkeypatch.chdir(tmp_path)
    builder = fresh_settings
    relative = builder(DATABASE_PATH="data/backtester.db", SECRET_KEY_FILE="data/.secret.key")
    assert relative.database_path == REPO / "data" / "backtester.db"
    assert relative.secret_key_file == REPO / "data" / ".secret.key"
    assert "C:" not in str(relative.database_path)[:1]  # absolute path, not cwd-relative

    explicit = builder(DATABASE_PATH=str(tmp_path / "elsewhere" / "db.sqlite"), SECRET_KEY_FILE=str(tmp_path / "k.key"))
    assert explicit.database_path == tmp_path / "elsewhere" / "db.sqlite"
    assert explicit.secret_key_file == tmp_path / "k.key"


def test_index_html_carries_the_base_marker_for_the_server_to_fill(monkeypatch):
    monkeypatch.chdir(REPO)
    from backend import main

    html = main._index_html()
    assert html.count(BASE_MARKER) == 1
    # The document keeps its absolute /static/... references: the <base> tag is what
    # makes them resolve under the prefix.
    assert 'href="/static/styles.css"' in html
    body = main._index_response().body.decode()
    assert BASE_MARKER not in body
    assert '<base href="/">' in body


def test_prefix_serves_page_assets_api_and_socket_without_rewriting(tmp_path):
    """BASE_PATH publishes the page with <base>, the assets, the API and the socket."""
    pytest.importorskip("uvicorn")
    port = _free_port()
    scratch = tmp_path / "deploy"
    scratch.mkdir()
    env = dict(
        os.environ,
        USE_MOCK="true",
        DATABASE_PATH=str(scratch / "db.sqlite"),
        SECRET_KEY_FILE=str(scratch / "key"),
        MARKET_DATA_DIR=str(scratch / "market_data"),
        MARKET_DATA_AUTO_REFRESH="false",
        BASE_PATH="/backtester",
        ALLOWED_ORIGINS="https://host.example",
        PYTHONUNBUFFERED="1",
    )
    log = scratch / "server.log"
    with log.open("w", encoding="utf-8") as out:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=REPO, env=env, stdout=out, stderr=subprocess.STDOUT,
        )
    try:
        _wait_ready(port, proc, log)
        base = f"http://127.0.0.1:{port}"

        def get(path, headers=None):
            request = urllib.request.Request(base + path, headers=headers or {})
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.headers.get("access-control-allow-origin"), response.read(2_000_000)

        status, _, page = get("/backtester/")
        assert status == 200
        # The page carries its own <base>; a proxy never has to rewrite it.
        assert b'<base href="/backtester/">' in page
        assert b"{{ base_href }}" not in page
        assert get("/backtester/static/js/api.js")[0] == 200
        assert get("/backtester/api/health")[0] == 200
        # The prefixed document route is registered last, so it cannot shadow the API.
        assert get("/backtester/api/strategies")[0] == 200

        _, allowed, _ = get("/backtester/api/health", {"Origin": "https://host.example"})
        assert allowed == "https://host.example"
        _, denied, _ = get("/backtester/api/health", {"Origin": "https://evil.example"})
        assert denied is None

        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request(
            "GET", "/backtester/ws",
            headers={"Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="},
        )
        assert connection.getresponse().status == 101
        connection.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_ready(port: int, proc: subprocess.Popen, log: Path) -> None:
    """Poll the app until it answers, failing with the server log if it exits."""
    import urllib.request

    for _ in range(120):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1)
            return
        except urllib.error.HTTPError:
            return
        except Exception:
            if proc.poll() is not None:
                pytest.fail(log.read_text(encoding="utf-8"))
    pytest.fail("server did not start")
