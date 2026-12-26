"""The UI test harness never runs (or seeds, or cleans) against a server it did not start.

Regression: with ``UI_TEST_PORT`` set to a port another mock server held, the
harness's own uvicorn failed to bind and exited, but the health check was
answered by the other server, so the whole suite ran against it, and its seed
and cleanup calls (DELETE /api/sweeps/N, DELETE /api/runs) wiped that
server's database.

Regression of that fix: with a fixed ``UI_TEST_PORT``, every test module
after the first in one pytest run errored with "port N is already in use".
Module-scoped servers stop and start back to back, and on Windows the
stopped server's socket went a moment after the launcher process
(``.venv\\Scripts\\python.exe`` starts the real interpreter as a child), so the
next module found its port still busy. The harness now stops the whole
process tree, waits for the port to come free, and gives a busy port a short
grace period before refusing it.

The stand-in "other server" (and the back-to-back servers) listen on
``UI_HARNESS_TEST_PORT`` when set (a port assigned to this run), else on any
free port.

Run explicitly (the default suite ignores tests/e2e):
    python -m pytest tests/e2e/test_ui_harness.py -q -p no:cacheprovider
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ui_harness  # noqa: E402


def _test_port() -> int:
    return int(os.environ.get("UI_HARNESS_TEST_PORT", "0"))


class _OtherMockServer(BaseHTTPRequestHandler):
    """Stands in for another mock backend: healthy, in mock mode; records every request."""

    seen: list = []

    def _answer(self):
        type(self).seen.append(f"{self.command} {self.path}")
        body = json.dumps({"status": "ok", "mode": "mock", "authenticated": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_DELETE = _answer

    def log_message(self, *args):  # quiet
        pass


@pytest.fixture
def other_server():
    """A healthy 'mock' server already listening on a port."""
    _OtherMockServer.seen = []
    httpd = ThreadingHTTPServer(("127.0.0.1", _test_port()), _OtherMockServer)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def test_port_is_free_sees_a_listening_socket():
    with socket.socket() as s:
        s.bind(("127.0.0.1", _test_port()))
        s.listen()
        port = s.getsockname()[1]
        assert not ui_harness.port_is_free(port)
    assert ui_harness.port_is_free(port)  # closed (it never accepted a connection)


def test_a_port_another_server_holds_is_refused_before_anything_runs(other_server, tmp_path, monkeypatch):
    monkeypatch.setenv("UI_TEST_PORT", str(other_server))
    assert ui_harness.free_port() == other_server
    with pytest.raises(RuntimeError, match=f"port {other_server} is already in use"):
        with ui_harness.mock_server(tmp_path, ui_harness.free_port(), grace=1.0):
            pytest.fail("the harness must not run against another server")
    assert _OtherMockServer.seen == []  # not even a health check reached it
    assert not (tmp_path / "server.log").exists()  # no uvicorn was started


def test_a_health_answer_from_another_server_is_not_taken_for_ours(other_server, tmp_path, monkeypatch):
    """Second line of defence (the port taken between the check and the start): our
    uvicorn cannot bind, and the other server's healthy answer is not enough."""
    monkeypatch.setattr(ui_harness, "port_is_free", lambda port: True)
    with pytest.raises(RuntimeError, match="did not start on port"):
        with ui_harness.mock_server(tmp_path, other_server):
            pytest.fail("the harness must not run against another server")
    assert all(line == "GET /api/health" for line in _OtherMockServer.seen), _OtherMockServer.seen
    log = (tmp_path / "server.log").read_text(encoding="utf-8", errors="replace")
    assert "Uvicorn running on" not in log


def test_a_port_released_within_the_grace_period_is_waited_for():
    """A socket still closing (the previous module's server) is not taken for another server."""
    s = socket.socket()
    s.bind(("127.0.0.1", _test_port()))
    s.listen()
    port = s.getsockname()[1]
    assert not ui_harness.wait_port_free(port, 0.5)  # still held: refused after the grace
    threading.Timer(1.0, s.close).start()
    started = time.time()
    assert ui_harness.wait_port_free(port, 15.0)
    assert 0.5 < time.time() - started < 15.0


def test_back_to_back_servers_on_one_port_both_start(tmp_path):
    """Two test modules with the same fixed UI_TEST_PORT: the second server starts right
    after the first one stopped, and the port is free as soon as the first block exits."""
    port = _test_port() or ui_harness.free_port()
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    with ui_harness.mock_server(tmp_path / "a", port) as first:
        assert ui_harness.http("GET", first["base"] + "/api/health")["mode"] == "mock"
    # Before: the launcher had exited but its uvicorn child still held the socket here.
    assert ui_harness.port_is_free(port)
    with ui_harness.mock_server(tmp_path / "b", port, grace=0.0) as second:
        assert ui_harness.http("GET", second["base"] + "/api/health")["mode"] == "mock"
        assert f"Uvicorn running on {second['base']}" in second["log"].read_text(encoding="utf-8", errors="replace")
    assert ui_harness.port_is_free(port)
