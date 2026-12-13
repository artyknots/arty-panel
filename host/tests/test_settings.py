from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf

from arty_host.app import App
from arty_host.config import Button, Config, SoundAction
from arty_host.settings import settings_path


def make_config(cols: int = 2, rows: int = 2) -> Config:
    return Config.model_validate(
        {
            "grid": {"cols": cols, "rows": rows},
            "pages": [{"name": "Sounds", "buttons": [{"label": "Stop", "action": {"type": "sound.stop"}}]}],
        }
    )


def make_sound(folder: Path, name: str = "beep") -> Button:
    path = folder / f"{name}.wav"
    sf.write(path, np.zeros(4800, dtype=np.float32), 48000)
    return Button(label=name, action=SoundAction(type="sound", file=path))


def sent(app: App, call) -> list[dict]:
    with patch.object(app.link, "send") as send:
        call()
    return [c.args[0] for c in send.call_args_list]


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return settings_path(tmp_path / "config.yaml")


def test_sounds_reach_the_panel_and_survive_a_restart(tmp_path, path):
    app = App(make_config(), path)
    beep = make_sound(tmp_path)

    messages = sent(app, lambda: app.set_sounds([beep]))
    layout = next(m for m in messages if m["t"] == "layout")
    assert [b["label"] for b in layout["pages"][0]["buttons"]] == ["beep", "Stop"]

    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["sounds"][0]["action"]["file"] == "beep.wav"

    # A later, unrelated save keeps the path relative.
    app.set_volume(0.25)
    app.save_settings()
    assert json.loads(path.read_text(encoding="utf-8"))["sounds"][0]["action"]["file"] == "beep.wav"

    again = App(make_config(), path)
    assert again.sounds()[0].action.file == (tmp_path / "beep.wav").resolve()
    assert again.sound.volume == 0.25
    assert again.buttons["p0b0"].label == "beep"


def test_playing_sound_is_highlighted_until_stopped(tmp_path):
    app = App(make_config())
    app.set_sounds([make_sound(tmp_path)])

    messages = sent(app, lambda: app.on_press("p0b0"))
    assert messages[-1] == {"t": "state", "active": ["p0b0"]}
    messages = sent(app, app.stop_sounds)
    assert messages[-1] == {"t": "state", "active": []}


def mix(app: App, frames: int) -> None:
    """Advance playback as the audio stream would."""
    app.sound._callback(np.zeros((frames, 2), dtype=np.float32), frames, None, None)


@pytest.mark.parametrize(("mode", "voices"), [("overlap", 2), ("restart", 1), ("stop", 0), ("loop", 0)])
def test_second_press_follows_the_play_mode(tmp_path, mode, voices):
    app = App(make_config())
    beep = make_sound(tmp_path)
    beep.action.mode = mode
    app.set_sounds([beep])

    app.on_press("p0b0")
    mix(app, 1000)
    app.on_press("p0b0")

    assert len(app.sound._voices) == voices
    if mode == "restart":
        assert app.sound._voices[0].pos == 0


def test_loop_repeats_until_its_button_stops_looping(tmp_path):
    app = App(make_config())
    beep = make_sound(tmp_path)  # 4800 frames
    beep.action.mode = "loop"
    app.set_sounds([beep])

    app.on_press("p0b0")
    mix(app, 12000)
    assert app.sound._voices[0].pos == 2400

    app.set_sounds([])
    assert app.sound.playing() == set()


def test_soundboard_cannot_outgrow_the_page(tmp_path):
    app = App(make_config())
    beep = make_sound(tmp_path)
    assert app.sound_capacity() == 3
    with pytest.raises(ValueError):
        app.set_sounds([beep] * 4)
    assert app.sounds() == []


def test_mission_time_is_pushed_and_saved(path):
    app = App(make_config(), path)

    messages = sent(app, lambda: app.set_mission("LAUNCH", "18:30:00.5", "2099-01-02"))
    assert messages[-1]["label"] == "LAUNCH"
    assert messages[-1]["ms"] < 0 and messages[-1]["sign"] and not messages[-1]["frac"]
    app.set_mission_mode("manual")

    again = App(make_config(), path)
    mission = again.cfg.mission_timer
    assert (mission.label, mission.mode) == ("LAUNCH", "manual")
    assert mission.time == dt.time(18, 30, 0, 500000) and mission.date == dt.date(2099, 1, 2)

    cleared = sent(again, lambda: again.set_mission("LAUNCH", None))[-1]
    assert cleared["running"] is False and cleared["sign"] is False
    assert App(make_config(), path).cfg.mission_timer.time is None


def test_mission_milliseconds_setting_is_saved_and_pushed(path):
    app = App(make_config(), path)
    app.set_mission("LAUNCH", "18:30")

    messages = sent(app, lambda: app.set_mission_milliseconds(False))
    assert messages[-1]["t"] == "timer" and not messages[-1]["frac"]
    app.set_mission("NEXT", "18:31")
    assert not app.timer.current_snapshot()["frac"]
    assert App(make_config(), path).cfg.mission_timer.show_milliseconds is False


def test_toggles_are_saved(path):
    App(make_config(), path).toggle_quiet()
    assert App(make_config(), path).cfg.console.quiet is True


def test_broken_settings_file_is_set_aside(path):
    path.write_text("{nope", encoding="utf-8")
    app = App(make_config(), path)
    assert app.settings.volume is None
    assert path.with_name(path.name + ".bad").read_text(encoding="utf-8") == "{nope"
