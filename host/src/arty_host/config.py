from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path
from typing import Annotated, Literal, Union

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


class ObsSceneAction(BaseModel):
    type: Literal["obs.scene"]
    scene: str


PlayMode = Literal["overlap", "restart", "stop", "loop"]


class SoundAction(BaseModel):
    type: Literal["sound"]
    file: Path
    volume: float = Field(1.0, ge=0.0, le=2.0)
    # What a press does while the sound is already playing; "loop" also repeats it.
    mode: PlayMode = "overlap"


class StopSoundsAction(BaseModel):
    type: Literal["sound.stop"]


class TimerResetAction(BaseModel):
    """Drop a timer.set and go back to the saved mission time."""

    type: Literal["timer.reset"]


class TimerSetAction(BaseModel):
    """A temporary target relative to the moment of the press."""

    type: Literal["timer.set"]
    seconds: int = Field(0, ge=0)
    label: str | None = None
    count_down: bool = False  # True: T-0 is `seconds` from now; False: it was `seconds` ago


class FirmwareUploadAction(BaseModel):
    type: Literal["firmware.upload"]


Action = Annotated[
    Union[
        ObsSceneAction,
        SoundAction,
        StopSoundsAction,
        TimerResetAction,
        TimerSetAction,
        FirmwareUploadAction,
    ],
    Field(discriminator="type"),
]


class Button(BaseModel):
    label: str
    color: str = "#2d3a4a"
    action: Action

    @field_validator("color")
    @classmethod
    def _check_color(cls, v: str) -> str:
        if not _HEX_COLOR.match(v):
            raise ValueError(f"color must look like #rrggbb, got {v!r}")
        return v


class Page(BaseModel):
    name: str
    buttons: list[Button] = []


class SerialConfig(BaseModel):
    port: str = "auto"
    baud: int = 115200


class ObsConfig(BaseModel):
    host: str = "localhost"
    port: int = 4455
    password: str | None = None


class AudioConfig(BaseModel):
    device: str | int | None = None
    volume: float = Field(0.8, ge=0.0, le=1.0)
    sample_rate: int = 48000


class GridConfig(BaseModel):
    cols: int = Field(4, ge=1, le=8)
    rows: int = Field(3, ge=1, le=6)


_CLOCK_TIME = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?$")


class MissionTimerConfig(BaseModel):
    label: str = "MISSION"
    mode: Literal["auto", "manual", "obs_stream", "obs_record"] = "auto"
    time: dt.time | None = None  # T-0 on the local clock
    date: dt.date | None = None  # for countdowns over several days
    show_milliseconds: bool | None = None  # None keeps the existing timer-specific default

    @field_validator("time", mode="before")
    @classmethod
    def _parse_time(cls, v: object) -> object:
        if v is None or isinstance(v, dt.time):
            return v
        # YAML reads an unquoted 14:30 as a number, and the wrong one.
        match = _CLOCK_TIME.match(v.strip()) if isinstance(v, str) else None
        if match is None:
            raise ValueError(f'time must be "HH:MM", "HH:MM:SS" or "HH:MM:SS.fff" in quotes, got {v!r}')
        hour, minute, second, fraction = match.groups()
        return dt.time(int(hour), int(minute), int(second or 0), int((fraction or "").ljust(6, "0")))

    @model_validator(mode="after")
    def _date_implies_midnight(self) -> MissionTimerConfig:
        if self.date is not None and self.time is None:
            self.time = dt.time()
        return self


class FirmwareConfig(BaseModel):
    path: Path | None = None
    env: str | None = None
    pio: str | None = None


class ConsoleConfig(BaseModel):
    quiet: bool = False  # hide routine panel/OBS connection messages
    show_retries: bool = False  # log every failed connection attempt
    retry_reminder: float = Field(0, ge=0)  # repeat an unchanged error every N seconds; 0 = never


class Config(BaseModel):
    console: ConsoleConfig = Field(default_factory=ConsoleConfig)
    serial: SerialConfig = SerialConfig()
    obs: ObsConfig = ObsConfig()
    audio: AudioConfig = AudioConfig()
    grid: GridConfig = GridConfig()
    mission_timer: MissionTimerConfig = MissionTimerConfig()
    firmware: FirmwareConfig = FirmwareConfig()
    pages: list[Page] = []

    @model_validator(mode="after")
    def _check_page_sizes(self) -> Config:
        cap = self.grid.cols * self.grid.rows
        for page in self.pages:
            if len(page.buttons) > cap:
                raise ValueError(
                    f"page {page.name!r} has {len(page.buttons)} buttons; grid holds {cap}"
                )
        return self


def load_config(path: str | Path) -> Config:
    path = Path(path).resolve()
    with path.open(encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    cfg = Config.model_validate(raw)

    if not cfg.obs.password:
        cfg.obs.password = os.environ.get("ARTY_OBS_PASSWORD") or None

    # Paths are relative to the config file.
    if cfg.firmware.path is not None and not cfg.firmware.path.is_absolute():
        cfg.firmware.path = (path.parent / cfg.firmware.path).resolve()

    for page in cfg.pages:
        for btn in page.buttons:
            if isinstance(btn.action, SoundAction) and not btn.action.file.is_absolute():
                btn.action.file = (path.parent / btn.action.file).resolve()
    return cfg
