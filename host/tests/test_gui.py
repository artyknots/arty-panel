from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import patch

import pytest

tk = pytest.importorskip("tkinter")

from arty_host.app import App  # noqa: E402
from arty_host.config import Config  # noqa: E402


@pytest.fixture
def window(tmp_path: Path):
    from arty_host.gui import HostWindow

    host = App(Config())
    try:
        w = HostWindow(host, tmp_path / "config.yaml", start_hidden=True)
    except tk.TclError as e:
        pytest.skip(f"no display: {e}")
    yield w
    w.root.destroy()


def test_status_and_buttons(window):
    host = window.host
    window._refresh_status()
    assert window.panel_row.text.cget("text") == "not connected"

    host.link.panel_info = {"fw": "9.9.9"}
    with patch.object(type(host.link), "is_connected", new=property(lambda s: True)), patch.object(
        type(host.link), "active_port", new=property(lambda s: "COM5")
    ):
        window._refresh_status()
        assert window.panel_row.text.cget("text") == "arty-panel on COM5 (fw 9.9.9)"

    with patch.object(host, "start_firmware_upload") as upload:
        window.upload_btn.invoke()
        upload.assert_called_once()


def test_log_records_reach_the_window(window):
    window._handler.setFormatter(logging.Formatter("%(message)s"))
    window._handler.emit(logging.LogRecord("x", logging.WARNING, "", 0, "careful <now>", None, None))
    window._drain_log()
    assert "careful <now>" in window.log_text.get("1.0", "end")


def test_calls_from_other_threads_run_on_tick(window):
    ran = []
    window.call_soon(lambda: ran.append(1))
    window._tick()
    assert ran == [1]


def test_mission_tab_drives_the_timer(window):
    tab = window.mission_tab
    assert tab.milliseconds_var.get() is True
    tab.label_var.set("LAUNCH")
    tab.time_var.set("18:30")
    tab.date_var.set("2099-01-02")
    tab.set_btn.invoke()
    assert tab.time_var.get() == "18:30:00"
    assert tab.name_label.cget("text") == "LAUNCH"
    assert tab.value_label.cget("text").startswith("T-")
    assert tab.milliseconds_var.get() is False
    assert not window.host.timer.current_snapshot()["frac"]

    tab.milliseconds_check.invoke()
    assert window.host.cfg.mission_timer.show_milliseconds is True
    assert window.host.timer.current_snapshot()["frac"]

    tab.clear_btn.invoke()
    assert window.host.cfg.mission_timer.time is None
    assert tab.value_label.cget("text") == "00:00:00"


def test_volume_slider(window):
    window.sound_tab.volume_var.set(30)
    window.sound_tab.change_volume()
    assert window.host.sound.volume == pytest.approx(0.3)
    window.sound_tab.flush()


def test_sound_dialog_returns_the_edited_button(window, tmp_path):
    from arty_host.config import Button, SoundAction
    from arty_host.gui_controls import SoundDialog

    file = tmp_path / "beep.wav"
    file.write_bytes(b"")
    original = Button(label="Beep", action=SoundAction(type="sound", file=file))

    dialog = SoundDialog(window.sound_tab, original)
    dialog.label_var.set("Boop")
    dialog.volume_var.set("50")
    dialog.mode_box.set("Loop / stop")
    dialog.accept()
    assert dialog.result.label == "Boop"
    assert dialog.result.action.volume == 0.5
    assert dialog.result.action.mode == "loop"


def test_icon_reflects_connection():
    from arty_host.gui import make_icon

    assert make_icon(True).getpixel((16, 16)) != make_icon(False).getpixel((16, 16))
