from __future__ import annotations

import io
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pytest

from arty_host import __main__ as cli
from arty_host import firmware
from arty_host.app import App
from arty_host.config import Config, FirmwareUploadAction
from arty_host.control import ControlServer, pause_running_host, resume_running_host
from arty_host.firmware import FirmwareError, build_firmware, find_firmware_dir, find_pio, upload_firmware
from arty_host.link import SerialLink


class _FakeProc:
    def __init__(self, returncode: int, output: str) -> None:
        self.returncode = returncode
        self.stdout = io.StringIO(output)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _wait_for(cond, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_find_firmware_dir_discovers_repo_firmware():
    fw_dir = find_firmware_dir()
    assert (fw_dir / "platformio.ini").is_file()
    assert fw_dir.name == "firmware"


def test_find_firmware_dir_missing_raises(tmp_path: Path):
    with pytest.raises(FirmwareError):
        find_firmware_dir(tmp_path)


def test_find_pio_prefers_firmware_venv(tmp_path: Path):
    pio_bin = tmp_path / ".venv" / "Scripts" / "pio.exe"
    pio_bin.parent.mkdir(parents=True)
    pio_bin.write_text("", encoding="utf-8")
    assert find_pio(tmp_path) == str(pio_bin)


def test_build_and_upload_firmware_invokes_pio(tmp_path: Path):
    (tmp_path / "platformio.ini").write_text("[env:crowpanel5]\n", encoding="utf-8")
    pio_bin = tmp_path / ".venv" / "Scripts" / "pio.exe"
    pio_bin.parent.mkdir(parents=True)
    pio_bin.write_text("", encoding="utf-8")

    calls: list[tuple[list[str], Path]] = []

    def fake_popen(cmd, cwd=None, **kwargs):
        calls.append((list(cmd), Path(cwd)))
        assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"
        return _FakeProc(0, "")

    with patch("arty_host.firmware.subprocess.Popen", side_effect=fake_popen), patch(
        "arty_host.firmware.find_port", return_value="COM7"
    ):
        build_firmware(tmp_path, env="crowpanel5", stream_output=False)
        upload_firmware(tmp_path, port="auto", env="crowpanel5", stream_output=False)

    assert calls == [
        ([str(pio_bin), "run", "-e", "crowpanel5"], tmp_path.resolve()),
        ([str(pio_bin), "run", "-t", "upload", "-e", "crowpanel5", "--upload-port", "COM7"], tmp_path.resolve()),
    ]


def test_build_firmware_failure_raises(tmp_path: Path):
    (tmp_path / "platformio.ini").write_text("[env:crowpanel5]\n", encoding="utf-8")
    pio_bin = tmp_path / ".venv" / "Scripts" / "pio.exe"
    pio_bin.parent.mkdir(parents=True)
    pio_bin.write_text("", encoding="utf-8")

    with patch("arty_host.firmware.subprocess.Popen", return_value=_FakeProc(1, "compile error\n")):
        with pytest.raises(FirmwareError, match="compile error"):
            build_firmware(tmp_path, stream_output=False)


def test_unicode_output_survives_the_pipe(tmp_path: Path):
    child = "print('Writing ' + chr(0x2501) * 30)"
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    with patch.dict(os.environ, env, clear=True), patch.object(firmware.log, "info") as info:
        firmware._run_pio([sys.executable, "-c", child], tmp_path, stream_output=False)
    assert any(chr(0x2501) * 30 in str(c.args) for c in info.call_args_list)


def test_silent_upload_is_killed(tmp_path: Path):
    started = time.monotonic()
    with pytest.raises(FirmwareError, match="printed nothing"):
        firmware._run_pio(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            tmp_path,
            stream_output=False,
            stall_timeout=0.5,
        )
    assert time.monotonic() - started < 10


def test_serial_link_pause_releases_and_resumes():
    opened = threading.Event()
    closed = threading.Event()
    reopened = threading.Event()
    open_count = 0

    class FakeSerial:
        def __init__(self):
            self.port = None
            self.baudrate = 115200
            self.timeout = 0.2
            self.dtr = False
            self.rts = False
            self.in_waiting = 0
            self.is_open = False
            self.pending = b""

        def open(self):
            nonlocal open_count
            open_count += 1
            self.is_open = True
            if open_count == 1:
                opened.set()
            else:
                reopened.set()

        def read(self, n=1):
            time.sleep(0.02)
            out, self.pending = self.pending, b""
            return out

        def write(self, data):
            if b'"hello?"' in data:
                self.pending += b'{"t":"hello","dev":"arty-panel","fw":"0.1.0","proto":1,"w":800,"h":480}\n'
            return len(data)

        def close(self):
            self.is_open = False
            closed.set()

    with patch("arty_host.link.serial.Serial", side_effect=FakeSerial):
        link = SerialLink("COM9", 115200, on_message=lambda m: None, on_connect=lambda: None)
        link.start()
        try:
            assert opened.wait(timeout=2.0)
            assert _wait_for(lambda: link.is_connected)  # after the port check
            assert link.active_port == "COM9"
            assert link.panel_info["dev"] == "arty-panel"

            assert link.pause(timeout=2.0)
            assert closed.wait(timeout=2.0)
            assert link.is_paused
            assert not link.is_connected

            link.resume()
            assert reopened.wait(timeout=2.0)
            assert _wait_for(lambda: link.is_connected)
            assert not link.is_paused
        finally:
            link.stop()


def test_control_server_pause_resume_and_auth(tmp_path: Path):
    state_file = tmp_path / "arty-host-control.json"
    events: list[str] = []

    def on_pause():
        events.append("pause")
        return "COM5"

    def on_resume():
        events.append("resume")

    srv = ControlServer(on_pause=on_pause, on_resume=on_resume, state_file=state_file)
    srv.start()
    try:
        # Rejects missing/bad token
        req = urllib.request.Request(f"http://127.0.0.1:{srv.port}/serial/pause", data=b"", method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=2.0)
        assert exc_info.value.code == 403

        paused = pause_running_host(state_file=state_file)
        assert paused is not None
        info, port = paused
        assert port == "COM5"
        assert resume_running_host(info)
        assert events == ["pause", "resume"]
    finally:
        srv.stop()

    assert not state_file.exists()
    assert pause_running_host(state_file=state_file) is None


def test_cli_upload_coordinates_with_running_host(tmp_path: Path):
    state_file = tmp_path / "arty-host-control.json"
    events: list[str] = []

    srv = ControlServer(
        on_pause=lambda: (events.append("host_pause"), "COM6")[1],
        on_resume=lambda: events.append("host_resume"),
        state_file=state_file,
    )
    srv.start()
    try:
        with patch("arty_host.control.DEFAULT_STATE_FILE", state_file), patch(
            "arty_host.firmware.build_firmware",
            side_effect=lambda *a, **kw: (events.append("build"), tmp_path)[1],
        ), patch(
            "arty_host.firmware.upload_firmware",
            side_effect=lambda *a, **kw: events.append(f"upload:{kw.get('port')}"),
        ):
            rc = cli.main(["--upload", "-c", str(tmp_path / "missing.yaml")])
        assert rc == 0
        assert events == ["build", "host_pause", "upload:COM6", "host_resume"]
    finally:
        srv.stop()


def test_firmware_upload_button_config():
    cfg = Config.model_validate(
        {
            "pages": [
                {
                    "name": "Admin",
                    "buttons": [{"label": "Flash FW", "action": {"type": "firmware.upload"}}],
                }
            ]
        }
    )
    assert isinstance(cfg.pages[0].buttons[0].action, FirmwareUploadAction)


def test_app_console_upload_pauses_and_resumes_link(tmp_path: Path):
    app = App(Config())
    events: list[str] = []

    with patch.object(app.link, "send"), patch.object(
        app.link, "pause", side_effect=lambda *a, **kw: (events.append("pause"), True)[1]
    ), patch.object(
        app.link, "resume", side_effect=lambda: events.append("resume")
    ), patch(
        "arty_host.app.build_firmware",
        side_effect=lambda *a, **kw: (events.append("build"), tmp_path)[1],
    ), patch(
        "arty_host.app.upload_firmware",
        side_effect=lambda *a, **kw: events.append("upload"),
    ):
        app._handle_console_command("upload\n")
        # Wait for the background upload thread to finish.
        assert app._upload_lock.acquire(timeout=2.0)
        app._upload_lock.release()

    assert events == ["build", "pause", "upload", "resume"]
