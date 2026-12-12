"""Minimal obs-websocket v5 client: requests and events over one connection.

Protocol: https://github.com/obsproject/obs-websocket/blob/master/docs/generated/protocol.md
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import logging
import queue
import struct
import threading
from typing import Any, Callable

import websocket

log = logging.getLogger(__name__)

RPC_VERSION = 1

# Event subscription bits.
EVENTS_SCENES = 1 << 2
EVENTS_OUTPUTS = 1 << 6

_HELLO, _IDENTIFY, _IDENTIFIED, _EVENT, _REQUEST, _RESPONSE = 0, 1, 2, 5, 6, 7


class ObsError(RuntimeError):
    pass


def auth_string(password: str, salt: str, challenge: str) -> str:
    def digest(text: str) -> str:
        return base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()

    return digest(digest(password + salt) + challenge)


class ObsSocket:
    """A connected, authenticated session. Connecting happens in the constructor.

    ``on_event(event_type, event_data)`` runs on the reader thread, so it must not
    call ``request``: the response could never be read.
    """

    def __init__(
        self,
        host: str,
        port: int,
        password: str = "",
        *,
        subscriptions: int = 0,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        timeout: float = 3.0,
    ) -> None:
        self._timeout = timeout
        self._on_event = on_event
        self._ids = itertools.count(1)
        self._pending: dict[str, queue.Queue[dict[str, Any] | None]] = {}
        self._lock = threading.Lock()
        self._closed = False
        self._ws = websocket.create_connection(f"ws://{host}:{port}", timeout=timeout)
        try:
            self._identify(password, subscriptions)
        except BaseException:
            self._ws.shutdown()
            raise
        self._ws.settimeout(None)  # idle is normal; request() has its own timeout
        self._reader = threading.Thread(target=self._read, name="obs-ws", daemon=True)
        self._reader.start()

    def request(self, request_type: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        request_id = str(next(self._ids))
        reply: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=1)
        with self._lock:
            if self._closed:
                raise ObsError("OBS connection closed")
            self._pending[request_id] = reply
        try:
            body: dict[str, Any] = {"requestType": request_type, "requestId": request_id}
            if data:
                body["requestData"] = data
            try:
                self._send(_REQUEST, body)
            except (OSError, websocket.WebSocketException) as e:
                raise ObsError(f"OBS connection lost: {e}") from e
            try:
                response = reply.get(timeout=self._timeout)
            except queue.Empty:
                raise ObsError(f"{request_type}: no response from OBS") from None
        finally:
            with self._lock:
                self._pending.pop(request_id, None)
        if response is None:
            raise ObsError("OBS connection closed")
        status = response.get("requestStatus", {})
        if not status.get("result"):
            reason = status.get("comment") or f"code {status.get('code')}"
            raise ObsError(f"{request_type} failed: {reason}")
        return response.get("responseData") or {}

    def close(self) -> None:
        with self._lock:
            already = self._closed
            self._closed = True
        if not already:
            try:
                self._ws.send_close()
            except (OSError, websocket.WebSocketException):
                pass
            self._reader.join(timeout=1.0)  # ends when OBS answers the close
        self._ws.abort()  # wakes the reader if OBS never answered
        self._ws.shutdown()

    # --- internals -----------------------------------------------------------

    def _send(self, op: int, data: dict[str, Any]) -> None:
        self._ws.send(json.dumps({"op": op, "d": data}))

    def _receive(self, expected_op: int) -> dict[str, Any]:
        """Read one handshake message."""
        opcode, payload = self._ws.recv_data()
        if opcode == websocket.ABNF.OPCODE_CLOSE:
            code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 0
            reason = payload[2:].decode(errors="replace")
            raise ObsError(f"OBS closed the connection: {code} {reason}".rstrip())
        message = json.loads(payload)
        if message.get("op") != expected_op:
            raise ObsError(f"unexpected message from OBS: op {message.get('op')}")
        return message.get("d", {})

    def _identify(self, password: str, subscriptions: int) -> None:
        hello = self._receive(_HELLO)
        identify: dict[str, Any] = {"rpcVersion": RPC_VERSION, "eventSubscriptions": subscriptions}
        auth = hello.get("authentication")
        if auth:
            if not password:
                raise ObsError("OBS requires a password")
            identify["authentication"] = auth_string(password, auth["salt"], auth["challenge"])
        self._send(_IDENTIFY, identify)
        self._receive(_IDENTIFIED)

    def _read(self) -> None:
        try:
            while True:
                text = self._ws.recv()
                if not text:  # close frame
                    break
                self._dispatch(json.loads(text))
        except Exception as e:  # any read failure ends the session
            log.debug("OBS connection ended: %s", e)
        finally:
            with self._lock:
                self._closed = True
                waiting = list(self._pending.values())
            for reply in waiting:
                if reply.empty():
                    reply.put(None)

    def _dispatch(self, message: dict[str, Any]) -> None:
        op, data = message.get("op"), message.get("d", {})
        if op == _RESPONSE:
            with self._lock:
                reply = self._pending.get(data.get("requestId"))
            if reply is not None:
                reply.put(data)
        elif op == _EVENT and self._on_event:
            try:
                self._on_event(data.get("eventType", ""), data.get("eventData") or {})
            except Exception:
                log.exception("Error handling OBS event %s", data.get("eventType"))
