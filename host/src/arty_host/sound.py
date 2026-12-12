"""Soundboard: a small always-open mixer so clips can overlap."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf

from .config import PlayMode

log = logging.getLogger(__name__)

CHANNELS = 2


@dataclass
class _Voice:
    data: np.ndarray  # (frames, CHANNELS) float32
    gain: float
    path: Path
    pos: int = 0
    loop: bool = False


def output_devices() -> list[tuple[str, str]]:
    """(display name, device string) for the outputs of the default host API.

    Windows lists every device once per host API; the API name in the device
    string keeps the choice unambiguous.
    """
    api_index = sd.default.hostapi
    api = sd.query_hostapis(api_index)["name"]
    return [
        (d["name"], f"{d['name']}, {api}")
        for d in sd.query_devices()
        if d["hostapi"] == api_index and d["max_output_channels"] > 0
    ]


class Soundboard:
    def __init__(self, device: str | int | None, volume: float, sample_rate: int) -> None:
        self._sr = sample_rate
        self._volume = volume
        self._voices: list[_Voice] = []
        self._cache: dict[Path, np.ndarray] = {}
        self._lock = threading.Lock()
        self._started = False
        self._stream = self._new_stream(device)

    def _new_stream(self, device: str | int | None) -> sd.OutputStream:
        return sd.OutputStream(
            samplerate=self._sr,
            channels=CHANNELS,
            dtype="float32",
            device=device,
            callback=self._callback,
        )

    def start(self) -> None:
        self._stream.start()
        self._started = True
        log.info("Audio output: %s", sd.query_devices(self._stream.device)["name"])

    def stop(self) -> None:
        self._started = False
        self._stream.stop()
        self._stream.close()

    def set_device(self, device: str | int | None) -> None:
        """Move playback to another output. Raises, keeping the old one, if it won't open."""
        stream = self._new_stream(device)
        old, self._stream = self._stream, stream
        old.stop()
        old.close()
        if self._started:
            self.start()

    @property
    def volume(self) -> float:
        return self._volume

    def set_volume(self, volume: float) -> None:
        self._volume = max(0.0, min(1.0, volume))

    def playing(self) -> set[Path]:
        with self._lock:
            return {v.path for v in self._voices}

    def preload(self, path: Path) -> bool:
        try:
            self._load(path)
            return True
        except Exception as e:
            log.warning("Can't load sound %s: %s", path, e)
            return False

    def play(self, path: Path, gain: float = 1.0, mode: PlayMode = "overlap") -> None:
        """Press a sound. What happens if `path` is already playing depends on `mode`:

        overlap: another copy starts on top; restart: it starts again from the top;
        stop and loop: it stops, and nothing new starts.
        """
        data = self._load(path)
        with self._lock:
            others = [v for v in self._voices if v.path != path]
            if mode in ("stop", "loop") and len(others) < len(self._voices):
                self._voices = others
                return
            if mode == "restart":
                self._voices = others
            self._voices.append(_Voice(data, gain, path, loop=mode == "loop"))

    def keep_loops(self, paths: set[Path]) -> None:
        """Stop looping sounds other than `paths`: no button is left to stop them."""
        with self._lock:
            self._voices = [v for v in self._voices if not v.loop or v.path in paths]

    def stop_all(self) -> None:
        with self._lock:
            self._voices.clear()

    # --- internals -----------------------------------------------------------

    def _load(self, path: Path) -> np.ndarray:
        if path in self._cache:
            return self._cache[path]
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
        if data.shape[1] == 1:
            data = np.repeat(data, CHANNELS, axis=1)
        elif data.shape[1] > CHANNELS:
            data = data[:, :CHANNELS]
        if sr != self._sr:
            data = _resample(data, sr, self._sr)
        data = np.ascontiguousarray(data, dtype=np.float32)
        self._cache[path] = data
        return data

    def _callback(self, outdata, frames, _time, status) -> None:
        if status:
            log.debug("audio status: %s", status)
        mix = np.zeros((frames, CHANNELS), dtype=np.float32)
        with self._lock:
            alive = []
            for v in self._voices:
                filled = 0
                while filled < frames:
                    chunk = v.data[v.pos : v.pos + frames - filled]
                    mix[filled : filled + len(chunk)] += chunk * v.gain
                    filled += len(chunk)
                    v.pos += len(chunk)
                    if v.pos >= len(v.data):
                        if not v.loop or not len(v.data):
                            break
                        v.pos = 0
                if v.pos < len(v.data):
                    alive.append(v)
            self._voices = alive
        mix *= self._volume
        np.clip(mix, -1.0, 1.0, out=outdata)


def _resample(data: np.ndarray, src: int, dst: int) -> np.ndarray:
    n_out = int(round(len(data) * dst / src))
    x_old = np.arange(len(data)) / src
    x_new = np.arange(n_out) / dst
    return np.stack([np.interp(x_new, x_old, data[:, c]) for c in range(data.shape[1])], axis=1)
