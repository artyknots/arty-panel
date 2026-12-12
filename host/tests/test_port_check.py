from __future__ import annotations

import threading
import time
from unittest.mock import patch

from arty_host import autostart, link as link_mod, protocol
from arty_host.link import SerialLink

PANEL_HELLO = b'{"t":"hello","dev":"arty-panel","fw":"0.1.0","proto":1,"w":800,"h":480}\n'


def _wait_for(cond, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


def _fake_serial_class(replies: dict[str, bytes | None], log: list[tuple[str, str]]):
    """Each port answers hello? with replies[port] (None = silent device)."""

    class FakeSerial:
        def __init__(self):
            self.port = None
            self.baudrate = 115200
            self.timeout = 0.2
            self.dtr = False
            self.rts = False
            self.in_waiting = 0
            self.pending = b""

        def open(self):
            log.append(("open", self.port))

        def close(self):
            log.append(("close", self.port))

        def read(self, n=1):
            time.sleep(0.01)
            out, self.pending = self.pending, b""
            return out

        def write(self, data):
            reply = replies.get(self.port)
            if b'"hello?"' in data and reply:
                self.pending += reply
            return len(data)

    return FakeSerial


def test_is_panel_hello():
    assert protocol.is_panel_hello({"t": "hello", "dev": "arty-panel", "fw": "1", "proto": 1})
    assert not protocol.is_panel_hello({"t": "hello", "dev": "other-gadget", "fw": "1", "proto": 1, "w": 1, "h": 1})
    # Firmware from before the dev field.
    assert protocol.is_panel_hello({"t": "hello", "fw": "0.1.0", "proto": 1, "w": 800, "h": 480})
    assert not protocol.is_panel_hello({"t": "hello"})
    assert not protocol.is_panel_hello({"t": "press", "id": "p0b0"})


def test_auto_skips_and_releases_other_devices():
    calls: list[tuple[str, str]] = []
    replies = {
        "COM3": b'{"t":"hello","dev":"other-gadget"}\n',  # JSON speaker, wrong device
        "COM4": None,  # silent device
        "COM5": b"boot noise\r\n" + PANEL_HELLO,
    }
    connected = threading.Event()
    with patch.object(link_mod, "HANDSHAKE_TIMEOUT", 0.3), patch.object(
        link_mod, "candidate_ports", return_value=["COM3", "COM4", "COM5"]
    ), patch("arty_host.link.serial.Serial", side_effect=_fake_serial_class(replies, calls)):
        link = SerialLink("auto", 115200, on_message=lambda m: None, on_connect=connected.set)
        link.start()
        try:
            assert connected.wait(timeout=3.0)
            assert link.active_port == "COM5"
            assert link.panel_info["fw"] == "0.1.0"
            # Both wrong devices were opened, then released again.
            assert ("close", "COM3") in calls and ("close", "COM4") in calls
            assert ("close", "COM5") not in calls
            # ...and are left alone while in their cooldown.
            assert link._ports_to_try() == ["COM5"]
        finally:
            link.stop()


def test_explicit_port_with_wrong_device_never_connects():
    calls: list[tuple[str, str]] = []
    connected = threading.Event()
    with patch.object(link_mod, "HANDSHAKE_TIMEOUT", 0.2), patch(
        "arty_host.link.serial.Serial", side_effect=_fake_serial_class({"COM7": None}, calls)
    ):
        link = SerialLink("COM7", 115200, on_message=lambda m: None, on_connect=connected.set)
        link.start()
        try:
            assert _wait_for(lambda: ("close", "COM7") in calls)
            assert not connected.is_set()
            assert not link.is_connected
        finally:
            link.stop()


def test_autostart_command_uses_windowless_python(tmp_path):
    cfg = tmp_path / "config.yaml"
    cmd = autostart.command(cfg)
    assert "-m arty_host --gui --minimized" in cmd
    assert f'"{cfg.resolve()}"' in cmd
