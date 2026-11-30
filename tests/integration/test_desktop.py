"""desktop.py's server lifecycle (the pywebview window itself isn't exercised in CI)."""

import socket
import urllib.request

import desktop


def _free_port():
    with socket.socket() as sock:
        sock.bind((desktop.HOST, 0))
        return sock.getsockname()[1]


def test_start_server_serves_app_until_shutdown(app):
    port = _free_port()
    assert not desktop.port_in_use(port)

    server = desktop.start_server(app, port)
    try:
        assert desktop.port_in_use(port)
        with urllib.request.urlopen(f"http://{desktop.HOST}:{port}/", timeout=5) as resp:
            assert resp.status == 200
    finally:
        server.shutdown()
        server.server_close()

    assert not desktop.port_in_use(port)


def test_desktop_port_env_override(monkeypatch):
    monkeypatch.delenv("FINANCE_DESKTOP_PORT", raising=False)
    assert desktop.desktop_port() == desktop.DEFAULT_PORT
    monkeypatch.setenv("FINANCE_DESKTOP_PORT", "6123")
    assert desktop.desktop_port() == 6123
