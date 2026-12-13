import datetime as dt
from pathlib import Path

import pytest
from pydantic import ValidationError

from arty_host import protocol
from arty_host.config import Config, MissionTimerConfig, SoundAction, TimerSetAction, load_config
from arty_host.timer import MissionTimer, format_time, resolve_target

EXAMPLE = Path(__file__).resolve().parents[1] / "config.example.yaml"


def test_decode_ignores_boot_noise():
    assert protocol.decode(b"ESP-ROM:esp32s3-20210327\r\n") is None
    assert protocol.decode(b"{not json\n") is None
    assert protocol.decode(b'{"no_type":1}\n') is None
    assert protocol.decode(b'{"t":"press","id":"p0b1"}\r\n') == {"t": "press", "id": "p0b1"}


def test_encode_is_one_line():
    data = protocol.encode({"t": "toast", "text": "a\nb"})
    assert data.endswith(b"\n") and data.count(b"\n") == 1


def test_example_config_loads_and_builds_layout():
    cfg = load_config(EXAMPLE)
    layout = protocol.build_layout(cfg)
    assert layout["t"] == "layout"
    assert layout["pages"][0]["buttons"][0]["id"] == "p0b0"
    assert len(protocol.encode(layout)) < protocol.MAX_LINE_BYTES

    sound = cfg.pages[1].buttons[0].action
    assert isinstance(sound, SoundAction)
    assert sound.file.is_absolute()
    assert sound.file.parent.name == "sounds"


def test_rejects_overfull_page():
    buttons = [{"label": str(i), "action": {"type": "sound.stop"}} for i in range(5)]
    with pytest.raises(ValidationError):
        Config.model_validate({"grid": {"cols": 2, "rows": 2}, "pages": [{"name": "x", "buttons": buttons}]})


def test_rejects_bad_color():
    with pytest.raises(ValidationError):
        Config.model_validate(
            {"pages": [{"name": "x", "buttons": [{"label": "a", "color": "red", "action": {"type": "sound.stop"}}]}]}
        )


def test_time_sync_and_timer_messages():
    t_msg = protocol.time_sync(1700000000, 250)
    assert t_msg == {"t": "time", "epoch": 1700000000, "ms": 250}
    tm = protocol.timer("LIVE", 65000, True, color="#e74c3c")
    assert tm == {
        "t": "timer", "label": "LIVE", "ms": 65000, "running": True,
        "sign": False, "frac": False, "color": "#e74c3c",
    }


def test_mission_timer_target_and_obs_auto():
    now = [100.0]
    wall = [dt.datetime(2026, 12, 12, 14, 0, 0).timestamp()]
    mt = MissionTimer(MissionTimerConfig(mode="auto"), clock=lambda: now[0], wall=lambda: wall[0])

    snap = mt.current_snapshot()
    assert snap["label"] == "MISSION" and snap["running"] is False and format_time(snap) == "00:00:00"

    # OBS stream shows while there is no target
    mt.set_obs_stream(True, 10)
    now[0] = 115.0
    snap = mt.current_snapshot()
    assert snap["label"] == "LIVE" and format_time(snap) == "00:00:25"

    # A timer.set target overrides it
    mt.set_timer(300, label="BREAK", count_down=True)
    wall[0] += 10.5
    snap = mt.current_snapshot()
    assert snap["label"] == "BREAK" and format_time(snap) == "T-00:04:49.500"

    mt.reset()
    assert mt.current_snapshot()["label"] == "LIVE"


def test_countdown_crosses_t_zero_with_milliseconds():
    wall = [dt.datetime(2026, 12, 12, 14, 29, 59).timestamp()]
    mt = MissionTimer(MissionTimerConfig(time="14:30:00.250"), wall=lambda: wall[0])
    assert format_time(mt.current_snapshot()) == "T-00:00:01.250"
    wall[0] += 2
    assert format_time(mt.current_snapshot()) == "T+00:00:00.750"


def test_dated_countdown_shows_days_without_milliseconds():
    wall = [dt.datetime(2026, 12, 12, 14, 0, 0, 500000).timestamp()]
    mt = MissionTimer(MissionTimerConfig(time="18:00", date="2026-12-15"), wall=lambda: wall[0])
    assert format_time(mt.current_snapshot()) == "T-3d 04:00:00"


def test_mission_milliseconds_setting_overrides_defaults():
    wall = [dt.datetime(2026, 12, 12, 14, 0, 0, 500000).timestamp()]
    no_milliseconds = MissionTimer(
        MissionTimerConfig(time="18:00", show_milliseconds=False), wall=lambda: wall[0]
    )
    with_milliseconds = MissionTimer(
        MissionTimerConfig(
            time="18:00", date="2026-12-15", show_milliseconds=True
        ),
        wall=lambda: wall[0],
    )

    assert not no_milliseconds.current_snapshot()["frac"]
    assert format_time(with_milliseconds.current_snapshot()).endswith(".500")


@pytest.mark.parametrize(
    "now, at, day",
    [
        ((12, 8), "22:00", 12),  # later today
        ((12, 23), "22:00", 12),  # an hour ago: T+
        ((12, 23), "00:30", 13),  # past midnight
    ],
)
def test_target_day_without_a_date(now, at, day):
    wall = dt.datetime(2026, 12, *now).timestamp()
    target = resolve_target(MissionTimerConfig(time=at).time, None, wall)
    assert dt.datetime.fromtimestamp(target).day == day


@pytest.mark.parametrize("bad", ["25:00", "noon", 870])
def test_rejects_bad_mission_time(bad):
    with pytest.raises(ValidationError):
        MissionTimerConfig(time=bad)


def test_timer_button_config():
    cfg = Config.model_validate(
        {
            "pages": [
                {
                    "name": "Timers",
                    "buttons": [
                        {"label": "Reset", "action": {"type": "timer.reset"}},
                        {"label": "5m Break", "action": {"type": "timer.set", "seconds": 300, "label": "BREAK", "count_down": True}},
                    ],
                }
            ]
        }
    )
    assert isinstance(cfg.pages[0].buttons[1].action, TimerSetAction)
    assert cfg.pages[0].buttons[1].action.seconds == 300
