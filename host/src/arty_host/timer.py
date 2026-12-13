"""Mission time for the panel's secondary clock: T-/T+ around a moment on the clock."""

from __future__ import annotations

import datetime as dt
import threading
import time
from typing import Any, Callable

from . import protocol
from .config import MissionTimerConfig

WHITE, GREY, RED = "#ffffff", "#808080", "#ff1a1a"
# Without a date, a time this far behind means tomorrow (23:00 setting 00:30).
NEXT_DAY_AFTER = dt.timedelta(hours=12)


def resolve_target(at: dt.time, date: dt.date | None, now: float) -> float:
    """Unix time of the local clock time `at`, on `date` or nearest to now."""
    if date is None:
        current = dt.datetime.fromtimestamp(now)
        date = current.date()
        if current - dt.datetime.combine(date, at) > NEXT_DAY_AFTER:
            date += dt.timedelta(days=1)
    # A naive datetime is local time; timestamp() applies that day's DST offset.
    return dt.datetime.combine(date, at).timestamp()


class MissionTimer:
    """Tracks the time to or since the mission target, or OBS stream/record time."""

    def __init__(
        self,
        cfg: MissionTimerConfig,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._cfg = cfg
        self._clock = clock
        self._wall = wall
        self._lock = threading.Lock()

        self._override: tuple[float, str] | None = None  # timer.set: (target, label)
        self._target: float | None = None
        self.reset()

        self._stream_active = False
        self._stream_base_sec = 0
        self._stream_sync_at = 0.0

        self._record_active = False
        self._record_base_sec = 0
        self._record_sync_at = 0.0

    def reset(self) -> None:
        """Go back to the saved target, resolving its day afresh."""
        with self._lock:
            self._override = None
            cfg = self._cfg
            self._target = None if cfg.time is None else resolve_target(cfg.time, cfg.date, self._wall())

    def set_timer(self, seconds: int, label: str | None = None, count_down: bool = False) -> None:
        """Temporary target `seconds` ahead (count_down) or behind, until reset()."""
        with self._lock:
            offset = max(0, int(seconds))
            target = self._wall() + (offset if count_down else -offset)
            self._override = (target, label if label is not None else self._cfg.label)

    def set_obs_stream(self, active: bool, elapsed_sec: int = 0) -> None:
        with self._lock:
            self._stream_active = active
            self._stream_base_sec = max(0, int(elapsed_sec))
            self._stream_sync_at = self._clock()

    def set_obs_record(self, active: bool, elapsed_sec: int = 0) -> None:
        with self._lock:
            self._record_active = active
            self._record_base_sec = max(0, int(elapsed_sec))
            self._record_sync_at = self._clock()

    def current_snapshot(self) -> dict[str, Any]:
        with self._lock:
            mode = self._cfg.mode
            if mode in ("auto", "manual"):
                if self._override is not None:
                    frac = self._cfg.show_milliseconds
                    return self._countdown_locked(
                        *self._override, frac=True if frac is None else frac
                    )
                if self._target is not None:
                    return self._countdown_locked(
                        self._target,
                        self._cfg.label,
                        frac=(
                            self._cfg.show_milliseconds
                            if self._cfg.show_milliseconds is not None
                            else self._cfg.date is None
                        ),
                    )

            now = self._clock()
            if mode in ("auto", "obs_stream") and self._stream_active:
                ms = self._stream_base_sec * 1000 + int(max(0.0, now - self._stream_sync_at) * 1000)
                return protocol.timer("LIVE", ms, True, color=RED)

            if mode in ("auto", "obs_record") and self._record_active:
                ms = self._record_base_sec * 1000 + int(max(0.0, now - self._record_sync_at) * 1000)
                return protocol.timer("REC", ms, True, color=RED)

            label = {"obs_stream": "LIVE", "obs_record": "REC"}.get(mode, self._cfg.label)
            return protocol.timer(label, 0, False, color=GREY)

    def _countdown_locked(self, target: float, label: str, frac: bool) -> dict[str, Any]:
        ms = round((self._wall() - target) * 1000)
        color = RED if ms >= 0 else WHITE
        return protocol.timer(label, ms, True, sign=True, frac=frac, color=color)


def format_time(snapshot: dict[str, Any]) -> str:
    """The text the panel shows for a timer message (mirrors firmware/src/ui.cpp)."""
    ms, sign, frac = snapshot["ms"], snapshot["sign"], snapshot["frac"]
    before = sign and ms < 0
    rest = abs(ms)
    # Whole seconds count down to T-0: round up, so 00:00:00 isn't shown early.
    if before and not frac:
        rest += 999
    seconds, millis = divmod(rest, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    prefix = ("T-" if before else "T+") if sign else ""
    days = ""
    if sign and not frac and hours >= 24:
        day_count, hours = divmod(hours, 24)
        days = f"{day_count}d "
    text = f"{prefix}{days}{hours:02}:{minutes:02}:{seconds:02}"
    return f"{text}.{millis:03}" if frac else text
