"""Localhost control server so CLI commands can coordinate serial-port handoff with a running host."""

from __future__ import annotations

import json
import logging
import os
import secrets
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

DEFAULT_STATE_FILE = Path(tempfile.gettempdir()) / "arty-host-control.json"
PAUSE_WATCHDOG_SECONDS = 300.0


class ControlServer:
    """Lightweight 127.0.0.1 HTTP server for pausing/resuming the serial link."""

    def __init__(
        self,
        on_pause: Callable[[], str | None],
        on_resume: Callable[[], None],
        state_file: Path | None = None,
        pause_timeout: float = PAUSE_WATCHDOG_SECONDS,
        on_show: Callable[[], None] | None = None,
    ) -> None:
        self._on_pause = on_pause
        self._on_resume = on_resume
        self.on_show = on_show  # set by the GUI: a second launch brings its window up
        self._state_file = state_file or DEFAULT_STATE_FILE
        self._pause_timeout = pause_timeout
        self._token = secrets.token_hex(16)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._watchdog: threading.Timer | None = None

    @property
    def port(self) -> int | None:
        return self._server.server_address[1] if self._server else None

    def start(self) -> None:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                log.debug("control: " + format, *args)

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self) -> bool:
                return secrets.compare_digest(self.headers.get("X-Arty-Token", ""), outer._token)

            def do_GET(self) -> None:
                if self.path == "/status":
                    self._send_json(200, {"ok": True, "pid": os.getpid()})
                else:
                    self._send_json(404, {"ok": False, "error": "not found"})

            def do_POST(self) -> None:
                if not self._authorized():
                    self._send_json(403, {"ok": False, "error": "forbidden"})
                    return
                if self.path == "/serial/pause":
                    port = outer._handle_pause()
                    self._send_json(200, {"ok": True, "port": port})
                elif self.path == "/serial/resume":
                    outer._handle_resume()
                    self._send_json(200, {"ok": True})
                elif self.path == "/ui/show" and outer.on_show is not None:
                    outer.on_show()
                    self._send_json(200, {"ok": True})
                else:
                    self._send_json(404, {"ok": False, "error": "not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="control-server", daemon=True
        )
        self._thread.start()
        self._write_state()
        log.debug("Control server listening on 127.0.0.1:%d", self.port)

    def stop(self) -> None:
        with self._lock:
            self._cancel_watchdog()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        self._remove_state()

    def _handle_pause(self) -> str | None:
        with self._lock:
            self._cancel_watchdog()
            if self._pause_timeout > 0:
                t = threading.Timer(self._pause_timeout, self._watchdog_resume)
                t.daemon = True
                t.start()
                self._watchdog = t
        return self._on_pause()

    def _handle_resume(self) -> None:
        with self._lock:
            self._cancel_watchdog()
        self._on_resume()

    def _watchdog_resume(self) -> None:
        log.warning("Serial pause watchdog expired after %.0fs; resuming link", self._pause_timeout)
        self._on_resume()

    def _cancel_watchdog(self) -> None:
        if self._watchdog is not None:
            self._watchdog.cancel()
            self._watchdog = None

    def _write_state(self) -> None:
        try:
            self._state_file.write_text(
                json.dumps({"pid": os.getpid(), "port": self.port, "token": self._token}),
                encoding="utf-8",
            )
        except OSError as e:
            log.warning("Could not write control state file %s: %s", self._state_file, e)

    def _remove_state(self) -> None:
        try:
            if not self._state_file.exists():
                return
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            if data.get("pid") == os.getpid():
                self._state_file.unlink(missing_ok=True)
        except Exception:
            pass


def _post(port: int, token: str, path: str, timeout: float = 5.0) -> dict[str, Any]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=b"",
        method="POST",
        headers={"X-Arty-Token": token},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def pause_running_host(
    state_file: Path | None = None, timeout: float = 5.0
) -> tuple[dict[str, Any], str | None] | None:
    """If a local arty-host is running, ask it to release the serial port."""
    path = state_file or DEFAULT_STATE_FILE
    if not path.is_file():
        return None
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        port = int(info["port"])
        token = str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None

    try:
        resp = _post(port, token, "/serial/pause", timeout=timeout)
    except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError):
        return None

    return info, resp.get("port")


def show_running_host(state_file: Path | None = None, timeout: float = 2.0) -> str | None:
    """Ask a running arty-host to show its window.

    Returns "shown" if a GUI host did, "running" if a host without a window
    (terminal mode) is running, or None if no host is running.
    """
    path = state_file or DEFAULT_STATE_FILE
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        port = int(info["port"])
        token = str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    try:
        _post(port, token, "/ui/show", timeout=timeout)
        return "shown"
    except urllib.error.HTTPError:
        return "running"
    except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError):
        return None


def resume_running_host(info: dict[str, Any], timeout: float = 5.0) -> bool:
    """Tell a paused running arty-host to resume its serial link."""
    try:
        _post(int(info["port"]), str(info["token"]), "/serial/resume", timeout=timeout)
        return True
    except (urllib.error.URLError, OSError, TimeoutError, ValueError, KeyError):
        return False
