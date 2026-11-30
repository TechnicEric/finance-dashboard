"""Run the dashboard as a Mac desktop app: Flask in a background thread + a native window.

Launched by the `.app` bundle that `deploy/macos/build_app.sh` builds, which `cd`s into
this repo and runs `.venv/bin/python desktop.py`. The server lives only as long as the
window: closing the window shuts the server down and the process exits.

Unlike `python app.py` (which listens on 0.0.0.0:5001 so an iPhone on the same Wi-Fi
can reach it), this binds to 127.0.0.1 only, on a fixed port (default 5002) so the
page origin - and therefore the projection assumptions `templates/projected.html`
keeps in localStorage - stays the same from one launch to the next.
"""

import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

from werkzeug.serving import make_server

APP_NAME = "Finance Dashboard"
HOST = "127.0.0.1"
DEFAULT_PORT = 5002
REPO_DIR = Path(__file__).resolve().parent


def desktop_port():
    """Port the desktop app serves on (`FINANCE_DESKTOP_PORT`, default 5002)."""
    return int(os.environ.get("FINANCE_DESKTOP_PORT") or DEFAULT_PORT)


def port_in_use(port, host=HOST):
    """True if something is already accepting connections on host:port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def start_server(flask_app, port, host=HOST):
    """Serve `flask_app` on host:port from a daemon thread.

    Returns:
        The werkzeug server; call `.shutdown()` on it to stop serving.
    """
    server = make_server(host, port, flask_app, threaded=True)
    threading.Thread(target=server.serve_forever, name="flask-server", daemon=True).start()
    return server


def _show_alert(message):
    """Show a native macOS alert (best effort; used before any window exists)."""
    script = "on run argv\ndisplay alert (item 1 of argv) message (item 2 of argv)\nend run"
    subprocess.run(["osascript", "-e", script, APP_NAME, message], check=False)


def _log_to_file_when_launched_as_app():
    """Send output to data/desktop.log when started from the .app (no terminal to see it)."""
    if not getattr(sys, "frozen", False):  # py2app sets sys.frozen in the bundle
        return
    log_path = REPO_DIR / "data" / "desktop.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, "a", buffering=1)  # noqa: SIM115 - lives for the process
    sys.stdout = sys.stderr = log_file


def main():
    """Start the server, open the window, and stop the server when the window closes."""
    _log_to_file_when_launched_as_app()
    os.chdir(REPO_DIR)
    port = desktop_port()
    if port_in_use(port):
        _show_alert(f"{APP_NAME} is already running (port {port} is in use).")
        return 1

    import webview

    from app import app as flask_app

    server = start_server(flask_app, port)
    try:
        webview.settings["ALLOW_DOWNLOADS"] = True
        webview.create_window(
            APP_NAME,
            f"http://{HOST}:{port}/",
            width=1400,
            height=900,
            min_size=(900, 600),
        )
        # private_mode defaults to True, which clears WebKit's data store (and so
        # localStorage) on every launch. On macOS the data lives in
        # ~/Library/WebKit/local.finance-dashboard (keyed by the bundle id).
        webview.start(private_mode=False)
    finally:
        server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
