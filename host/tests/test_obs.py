"""The obs-websocket client against a small in-process fake OBS."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading
import time

import pytest

from arty_host.config import ObsConfig
from arty_host.obs import ObsController
from arty_host.obsws import ObsError, ObsSocket, auth_string

PASSWORD, SALT, CHALLENGE = "hunter2", "salt", "challenge"


class FakeObs:
    """Accepts one client and answers like obs-websocket v5."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict]] = []
        self.identify: dict = {}
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        self._conn: socket.socket | None = None
        self._send_lock = threading.Lock()
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self) -> None:
        self._server.close()
        if self._conn:
            try:
                self._conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._conn.close()

    def event(self, event_type: str, data: dict) -> None:
        self._send(5, {"eventType": event_type, "eventData": data})

    def _serve(self) -> None:
        try:
            self._conn, _ = self._server.accept()
            self._stream = self._conn.makefile("rb")
            self._upgrade()
            self._send(0, {"rpcVersion": 1, "authentication": {"salt": SALT, "challenge": CHALLENGE}})
            self.identify = json.loads(self._read_frame()[1])["d"]
            if self.identify.get("authentication") != auth_string(PASSWORD, SALT, CHALLENGE):
                self._write_frame(8, struct.pack("!H", 4009) + b"Authentication failed.")
                return
            self._send(2, {"negotiatedRpcVersion": 1})
            while True:
                opcode, payload = self._read_frame()
                if opcode == 8:
                    self._write_frame(8, payload)
                    return
                self._answer(json.loads(payload)["d"])
        except OSError:
            pass

    def _answer(self, request: dict) -> None:
        kind = request["requestType"]
        self.requests.append((kind, request.get("requestData", {})))
        response = {
            "GetCurrentProgramScene": {"currentProgramSceneName": "Main"},
            "GetStreamStatus": {"outputActive": True, "outputDuration": 65_400},
        }.get(kind, {})
        status = {"result": kind != "Nope", "code": 100 if kind != "Nope" else 204}
        self._send(
            7,
            {"requestType": kind, "requestId": request["requestId"], "requestStatus": status,
             "responseData": response},
        )

    def _upgrade(self) -> None:
        key = ""
        while (line := self._stream.readline().decode().strip()):
            name, _, value = line.partition(":")
            if name.lower() == "sec-websocket-key":
                key = value.strip()
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode()
        self._conn.sendall(
            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n".encode()
        )

    def _read_exact(self, n: int) -> bytes:
        data = self._stream.read(n)
        if len(data) < n:
            raise OSError("client gone")
        return data

    def _read_frame(self) -> tuple[int, bytes]:
        first, second = self._read_exact(2)
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2))[0]
        mask = self._read_exact(4)  # client frames are always masked
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(self._read_exact(length)))
        return first & 0x0F, payload

    def _write_frame(self, opcode: int, payload: bytes) -> None:
        length = len(payload)
        head = bytes([0x80 | opcode])
        head += bytes([length]) if length < 126 else bytes([126]) + struct.pack("!H", length)
        with self._send_lock:
            self._conn.sendall(head + payload)

    def _send(self, op: int, data: dict) -> None:
        self._write_frame(1, json.dumps({"op": op, "d": data}).encode())


@pytest.fixture
def fake():
    server = FakeObs()
    yield server
    server.close()


def _wait_for(condition, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def test_auth_string():
    secret = base64.b64encode(hashlib.sha256(b"pwsalt").digest())
    expected = base64.b64encode(hashlib.sha256(secret + b"challenge").digest()).decode()
    assert auth_string("pw", "salt", "challenge") == expected


@pytest.mark.parametrize(("password", "message"), [("wrong", "4009"), ("", "requires a password")])
def test_bad_password(fake, password: str, message: str):
    with pytest.raises(ObsError, match=message):
        ObsSocket("127.0.0.1", fake.port, password)


def test_failed_request_and_lost_connection(fake):
    obs = ObsSocket("127.0.0.1", fake.port, PASSWORD)
    with pytest.raises(ObsError, match="Nope failed: code 204"):
        obs.request("Nope")
    fake.close()
    with pytest.raises(ObsError):
        obs.request("GetVersion")
    obs.close()


def test_controller_reports_state_and_switches_scene(fake):
    scenes, streams = [], []
    controller = ObsController(
        ObsConfig(host="127.0.0.1", port=fake.port, password=PASSWORD),
        on_scene=scenes.append,
        on_stream=lambda active, seconds: streams.append((active, seconds)),
    )
    controller.start()
    try:
        _wait_for(lambda: scenes and streams)
        assert scenes == ["Main"]
        assert streams == [(True, 65)]
        assert fake.identify["eventSubscriptions"] == 4 | 64

        controller.switch_scene("BRB")
        assert fake.requests[-1] == ("SetCurrentProgramScene", {"sceneName": "BRB"})

        fake.event("CurrentProgramSceneChanged", {"sceneName": "BRB"})
        fake.event("StreamStateChanged", {"outputActive": False})
        _wait_for(lambda: len(scenes) == 2 and len(streams) == 2)
        assert scenes[-1] == "BRB"
        assert streams[-1] == (False, 0)
    finally:
        controller.stop()
    assert not controller.connected
