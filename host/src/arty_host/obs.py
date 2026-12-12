"""OBS control over obs-websocket v5 (built into OBS 28+)."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from .config import ConsoleConfig, ObsConfig
from .console import RetryLog
from .obsws import EVENTS_OUTPUTS, EVENTS_SCENES, ObsSocket

log = logging.getLogger(__name__)

RETRY_INTERVAL = 5.0


class ObsUnavailable(RuntimeError):
    pass


class ObsController:
    def __init__(
        self,
        cfg: ObsConfig,
        on_scene: Callable[[str | None], None],
        on_stream: Callable[[bool, int], None] | None = None,
        on_record: Callable[[bool, int], None] | None = None,
        console: ConsoleConfig | None = None,
    ) -> None:
        self._cfg = cfg
        self._retry_log = RetryLog(log, console or ConsoleConfig())
        self._on_scene = on_scene
        self._on_stream = on_stream
        self._on_record = on_record
        self._obs: ObsSocket | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="obs", daemon=True)

    @property
    def connected(self) -> bool:
        return self._obs is not None

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._disconnect()

    def switch_scene(self, scene: str) -> None:
        with self._lock:
            obs = self._obs
        if obs is None:
            raise ObsUnavailable("OBS not connected")
        obs.request("SetCurrentProgramScene", {"sceneName": scene})

    # --- internals -----------------------------------------------------------

    def _run(self) -> None:
        while not self._stop.is_set():
            if self._obs is None:
                try:
                    self._connect()
                    log.info("Connected to OBS at %s:%d", self._cfg.host, self._cfg.port)
                    self._retry_log.reset()
                except Exception as e:
                    self._disconnect()
                    self._retry_log.report(
                        logging.INFO, "OBS not reachable (%s); retrying every %.0fs", e, RETRY_INTERVAL
                    )
            else:
                try:
                    self._obs.request("GetVersion")  # liveness probe
                except Exception as e:
                    log.warning("Lost OBS connection: %s", e)
                    self._disconnect()
                    self._on_scene(None)
                    if self._on_stream:
                        self._on_stream(False, 0)
                    if self._on_record:
                        self._on_record(False, 0)
            self._stop.wait(RETRY_INTERVAL)

    def _connect(self) -> None:
        subscriptions = EVENTS_SCENES
        if self._on_stream or self._on_record:
            subscriptions |= EVENTS_OUTPUTS
        obs = ObsSocket(
            self._cfg.host,
            self._cfg.port,
            self._cfg.password or "",
            subscriptions=subscriptions,
            on_event=self._on_event,
        )
        with self._lock:
            self._obs = obs
        self._on_scene(obs.request("GetCurrentProgramScene")["currentProgramSceneName"])
        for request_type, callback in (
            ("GetStreamStatus", self._on_stream),
            ("GetRecordStatus", self._on_record),
        ):
            if not callback:
                continue
            try:
                status = obs.request(request_type)
                callback(bool(status["outputActive"]), int(status.get("outputDuration", 0) // 1000))
            except Exception:
                pass  # e.g. recording not set up in OBS

    def _disconnect(self) -> None:
        with self._lock:
            obs, self._obs = self._obs, None
        if obs is None:
            return
        try:
            obs.close()
        except Exception:
            pass

    def _on_event(self, event_type: str, data: dict[str, Any]) -> None:
        if event_type == "CurrentProgramSceneChanged":
            self._on_scene(data["sceneName"])
        elif event_type == "StreamStateChanged" and self._on_stream:
            self._on_stream(bool(data.get("outputActive")), 0)
        elif event_type == "RecordStateChanged" and self._on_record:
            self._on_record(bool(data.get("outputActive")), 0)
