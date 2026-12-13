"""Wires the panel link to OBS and the soundboard."""

from __future__ import annotations

import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import console, protocol
from .config import (
    Button,
    Config,
    FirmwareUploadAction,
    MissionTimerConfig,
    ObsSceneAction,
    Page,
    SoundAction,
    StopSoundsAction,
    TimerResetAction,
    TimerSetAction,
)
from .control import ControlServer
from .firmware import FirmwareError, build_firmware, upload_firmware
from .link import SerialLink
from .obs import ObsController, ObsUnavailable
from .settings import Settings, load_settings, save_settings
from .sound import Soundboard
from .timer import MissionTimer

log = logging.getLogger(__name__)

SOUND_PAGE = "Sounds"
PLAYING_POLL = 0.2  # how soon the panel drops a finished sound's highlight


class App:
    def __init__(self, cfg: Config, settings_path: Path | None = None) -> None:
        """settings_path: where UI changes are saved; None keeps them for this run only."""
        self.cfg = cfg
        self._settings_path = settings_path
        self.settings = load_settings(settings_path) if settings_path else Settings()
        config_device = cfg.audio.device
        self._board: Page | None = None  # see _sound_page()
        self._apply_settings()
        self.buttons: dict[str, Button] = dict(protocol.iter_buttons(cfg))
        self.current_scene: str | None = None

        self.timer = MissionTimer(cfg.mission_timer)
        self.link = SerialLink(
            cfg.serial.port,
            cfg.serial.baud,
            on_message=self.on_message,
            on_connect=self.push_all,
            console=cfg.console,
        )
        self.obs = ObsController(
            cfg.obs,
            on_scene=self.on_scene,
            on_stream=self.on_stream,
            on_record=self.on_record,
            console=cfg.console,
        )
        try:
            self.sound = Soundboard(cfg.audio.device, cfg.audio.volume, cfg.audio.sample_rate)
        except Exception as e:
            if self.settings.device is None:
                raise
            # The device picked in the UI may be unplugged today.
            log.warning("Saved audio device %r unavailable (%s)", self.settings.device, e)
            cfg.audio.device = config_device
            self.sound = Soundboard(config_device, cfg.audio.volume, cfg.audio.sample_rate)
        self._upload_lock = threading.Lock()
        self._stop_stdin = threading.Event()
        self._stop_monitor = threading.Event()
        self.control = ControlServer(
            on_pause=self._pause_for_upload,
            on_resume=self._resume_after_upload,
        )

    # --- lifecycle -----------------------------------------------------------

    def start(self) -> None:
        console.apply_log_levels(self.cfg.console)
        for btn in self.buttons.values():
            if isinstance(btn.action, SoundAction):
                self.sound.preload(btn.action.file)

        self.sound.start()
        self.obs.start()
        self.link.start()
        self.control.start()
        threading.Thread(target=self._monitor_sounds, name="sound-monitor", daemon=True).start()

    def stop(self) -> None:
        # All worker threads are daemons, so a second Ctrl+C here still exits.
        self._stop_stdin.set()
        self._stop_monitor.set()
        self.control.stop()
        self.link.stop()
        self.obs.stop()
        self.sound.stop()

    def sync_time(self) -> None:
        self.link.send(protocol.time_sync())
        self.push_timer()  # also corrects drift and a changed PC clock

    @property
    def firmware_busy(self) -> bool:
        return self._upload_lock.locked()

    def run(self) -> None:
        """Run with the line-based console (no full-screen UI)."""
        self.start()
        if sys.stdin is not None and sys.stdin.isatty():
            log.info("arty-host running")
            print(console.HELP, flush=True)
            threading.Thread(target=self._stdin_loop, name="stdin-cmd", daemon=True).start()
        else:
            log.info("arty-host running; Ctrl+C to quit")
        try:
            # Poll rather than block: on Windows an untimed wait() swallows Ctrl+C.
            last_time_sync = time.monotonic()
            while True:
                time.sleep(0.5)
                now = time.monotonic()
                if now - last_time_sync >= 30.0:
                    self.sync_time()
                    last_time_sync = now
        except KeyboardInterrupt:
            log.info("Shutting down...")
        finally:
            self.stop()

    # --- panel -> host -------------------------------------------------------

    def on_message(self, msg: dict[str, Any]) -> None:
        t = msg["t"]
        if t == "hello":
            log.info("Panel says hello: fw=%s proto=%s", msg.get("fw"), msg.get("proto"))
            if msg.get("proto") != protocol.PROTO_VERSION:
                log.warning("Protocol mismatch: panel=%s host=%s", msg.get("proto"), protocol.PROTO_VERSION)
            self.push_all()
        elif t == "press":
            self.on_press(str(msg.get("id", "")))
        elif t == "pong":
            pass
        else:
            log.debug("Unhandled message from panel: %r", msg)

    def on_press(self, bid: str) -> None:
        btn = self.buttons.get(bid)
        if btn is None:
            log.warning("Press for unknown button %r (stale layout?)", bid)
            self.push_all()
            return

        action = btn.action
        log.info("Press: %s (%s)", btn.label, action.type)
        try:
            if isinstance(action, ObsSceneAction):
                self.obs.switch_scene(action.scene)
            elif isinstance(action, SoundAction):
                self.play_sound(btn)
            elif isinstance(action, StopSoundsAction):
                self.stop_sounds()
            elif isinstance(action, TimerResetAction):
                self.timer.reset()
                self.push_timer()
            elif isinstance(action, TimerSetAction):
                self.timer.set_timer(action.seconds, action.label, action.count_down)
                self.push_timer()
            elif isinstance(action, FirmwareUploadAction):
                self.start_firmware_upload()
        except ObsUnavailable:
            self.link.send(protocol.toast("OBS not connected"))
        except Exception as e:
            log.exception("Action for %r failed", btn.label)
            self.link.send(protocol.toast(f"{btn.label}: {e}"))

    # --- host -> panel -------------------------------------------------------

    # --- settings from the UI ------------------------------------------------

    def _apply_settings(self) -> None:
        s, cfg = self.settings, self.cfg
        if s.quiet is not None:
            cfg.console.quiet = s.quiet
        if s.show_retries is not None:
            cfg.console.show_retries = s.show_retries
        if s.volume is not None:
            cfg.audio.volume = s.volume
        if s.device is not None:
            cfg.audio.device = s.device or None
        if s.mission_timer is not None:
            cfg.mission_timer = s.mission_timer
        if s.sounds is not None:
            for btn in s.sounds:
                btn.action.file = self._resolve(btn.action.file)
            self._fill_sound_page(s.sounds)

    def save_settings(self) -> None:
        if self._settings_path is None:
            return
        stored = self.settings
        if stored.sounds is not None:
            stored = stored.model_copy(update={"sounds": [self._portable(b) for b in stored.sounds]})
        save_settings(self._settings_path, stored)

    def _resolve(self, file: Path) -> Path:
        if file.is_absolute() or self._settings_path is None:
            return file
        return (self._settings_path.parent / file).resolve()

    def _portable(self, btn: Button) -> Button:
        """Copy with the file relative to the config folder where possible."""
        out = btn.model_copy(deep=True)
        if self._settings_path is not None:
            base = self._settings_path.parent.resolve()
            if out.action.file.is_relative_to(base):
                out.action.file = out.action.file.relative_to(base)
        return out

    # --- soundboard ----------------------------------------------------------

    def _sound_page(self) -> Page | None:
        """The page the soundboard lives on: the first with a sound, else "Sounds".

        Remembered once found, so removing every sound doesn't move the soundboard.
        """
        if self._board is None:
            with_sounds = (
                p for p in self.cfg.pages if any(isinstance(b.action, SoundAction) for b in p.buttons)
            )
            named = (p for p in self.cfg.pages if p.name.casefold() == SOUND_PAGE.casefold())
            self._board = next(with_sounds, None) or next(named, None)
        return self._board

    def _fill_sound_page(self, sounds: list[Button]) -> None:
        page = self._sound_page()
        if page is None:
            if not sounds:
                return
            page = self._board = Page(name=SOUND_PAGE)
            self.cfg.pages.append(page)
        others = [b for b in page.buttons if not isinstance(b.action, SoundAction)]
        room = max(0, self.sound_capacity())
        if len(sounds) > room:
            log.warning("Page %r holds %d sounds; %d not shown", page.name, room, len(sounds) - room)
        page.buttons = [*sounds[:room], *others]

    def sound_capacity(self) -> int:
        page = self._sound_page()
        others = [b for b in page.buttons if not isinstance(b.action, SoundAction)] if page else []
        return self.cfg.grid.cols * self.cfg.grid.rows - len(others)

    def sounds(self) -> list[Button]:
        if self.settings.sounds is not None:
            return list(self.settings.sounds)
        page = self._sound_page()
        return [b for b in page.buttons if isinstance(b.action, SoundAction)] if page else []

    def set_sounds(self, sounds: list[Button]) -> None:
        """Replace the soundboard, save it and redraw the panel."""
        if len(sounds) > max(self.sound_capacity(), len(self.sounds())):
            raise ValueError(f"the panel page holds {self.sound_capacity()} sounds")
        self.settings.sounds = list(sounds)
        self._fill_sound_page(sounds)
        self.buttons = dict(protocol.iter_buttons(self.cfg))
        for btn in sounds:
            self.sound.preload(btn.action.file)
        self.sound.keep_loops(
            {
                b.action.file
                for b in self.buttons.values()
                if isinstance(b.action, SoundAction) and b.action.mode == "loop"
            }
        )
        self.save_settings()
        self.push_layout()

    def play_sound(self, btn: Button) -> None:
        self.sound.play(btn.action.file, btn.action.volume, btn.action.mode)
        self.push_state()

    def stop_sounds(self) -> None:
        self.sound.stop_all()
        self.push_state()

    def set_volume(self, volume: float) -> None:
        """Takes effect at once; call save_settings() when the slider settles."""
        self.sound.set_volume(volume)
        self.cfg.audio.volume = self.settings.volume = self.sound.volume

    def set_audio_device(self, device: str | None) -> None:
        self.sound.set_device(device)
        self.cfg.audio.device = device
        self.settings.device = device or ""
        self.save_settings()
        self.push_state()

    def _monitor_sounds(self) -> None:
        """Clear the panel's highlight when a sound ends on its own."""
        last: set[Path] = set()
        while not self._stop_monitor.wait(PLAYING_POLL):
            playing = self.sound.playing()
            if playing != last:
                last = playing
                self.push_state()

    # --- mission timer -------------------------------------------------------

    def set_mission(self, label: str, time: str | None, date: str | None = None) -> None:
        """Set T-0 to a clock time (and date); no time clears it. Raises ValueError."""
        self._save_mission(
            MissionTimerConfig(
                label=label,
                mode=self.cfg.mission_timer.mode,
                time=time,
                date=date,
                show_milliseconds=self.cfg.mission_timer.show_milliseconds,
            )
        )
        self.timer.reset()
        self.push_timer()

    def set_mission_milliseconds(self, show: bool) -> None:
        mission = MissionTimerConfig(
            **{**self.cfg.mission_timer.model_dump(), "show_milliseconds": show}
        )
        self._save_mission(mission)
        self.push_timer()

    def set_mission_mode(self, mode: str) -> None:
        self._save_mission(MissionTimerConfig(**{**self.cfg.mission_timer.model_dump(), "mode": mode}))
        self.push_timer()

    def _save_mission(self, mission: MissionTimerConfig) -> None:
        # Updated in place: MissionTimer holds this object.
        for name in MissionTimerConfig.model_fields:
            setattr(self.cfg.mission_timer, name, getattr(mission, name))
        self.settings.mission_timer = mission
        self.save_settings()

    # --- host -> panel (continued) -------------------------------------------

    def push_layout(self) -> None:
        self.link.send(protocol.build_layout(self.cfg))
        self.push_state()

    def push_all(self) -> None:
        self.link.send(protocol.build_layout(self.cfg))
        self.push_state()
        self.link.send(protocol.time_sync())
        self.push_timer()

    def push_timer(self) -> None:
        self.link.send(self.timer.current_snapshot())

    def push_state(self) -> None:
        playing = self.sound.playing()
        active = [
            bid
            for bid, btn in self.buttons.items()
            if (isinstance(btn.action, ObsSceneAction) and btn.action.scene == self.current_scene)
            or (isinstance(btn.action, SoundAction) and btn.action.file in playing)
        ]
        self.link.send(protocol.state(active))

    def on_scene(self, scene: str | None) -> None:
        self.current_scene = scene
        self.push_state()

    def on_stream(self, active: bool, elapsed_sec: int) -> None:
        self.timer.set_obs_stream(active, elapsed_sec)
        self.push_timer()

    def on_record(self, active: bool, elapsed_sec: int) -> None:
        self.timer.set_obs_record(active, elapsed_sec)
        self.push_timer()

    # --- firmware build / upload --------------------------------------------

    def _pause_for_upload(self) -> str | None:
        port = self.link.active_port
        if self.link.is_connected:
            self.link.send(protocol.toast("Uploading firmware..."))
            time.sleep(0.05)
        self.link.pause()
        return port

    def _resume_after_upload(self) -> None:
        self.link.resume()

    def start_firmware_build(self) -> None:
        if not self._upload_lock.acquire(blocking=False):
            log.info("Firmware build/upload already in progress")
            self.link.send(protocol.toast("Upload already running"))
            return
        threading.Thread(
            target=self._run_firmware_build, name="firmware-build", daemon=True
        ).start()

    def start_firmware_upload(self) -> None:
        if not self._upload_lock.acquire(blocking=False):
            log.info("Firmware build/upload already in progress")
            self.link.send(protocol.toast("Upload already running"))
            return
        threading.Thread(
            target=self._run_firmware_upload, name="firmware-upload", daemon=True
        ).start()

    def _run_firmware_build(self) -> None:
        try:
            log.info("Building firmware...")
            self.link.send(protocol.toast("Building firmware..."))
            build_firmware(
                firmware_dir=self.cfg.firmware.path,
                env=self.cfg.firmware.env,
                pio=self.cfg.firmware.pio,
                stream_output=False,
            )
            log.info("Firmware built successfully")
            self.link.send(protocol.toast("Firmware built"))
        except FirmwareError as e:
            log.error("Firmware build failed: %s", e)
            self.link.send(protocol.toast("Firmware build failed"))
        except Exception:
            log.exception("Unexpected error during firmware build")
            self.link.send(protocol.toast("Firmware build failed"))
        finally:
            self._upload_lock.release()

    def _run_firmware_upload(self) -> None:
        try:
            log.info("Building firmware...")
            self.link.send(protocol.toast("Building firmware..."))
            fw_dir = build_firmware(
                firmware_dir=self.cfg.firmware.path,
                env=self.cfg.firmware.env,
                pio=self.cfg.firmware.pio,
                stream_output=False,
            )
            log.info("Pausing serial link for firmware upload...")
            port = self._pause_for_upload()
            try:
                upload_firmware(
                    firmware_dir=fw_dir,
                    port=port or self.cfg.serial.port,
                    env=self.cfg.firmware.env,
                    pio=self.cfg.firmware.pio,
                    stream_output=False,
                )
            finally:
                self._resume_after_upload()
                log.info("Serial link resumed")
            log.info("Firmware uploaded successfully")
        except FirmwareError as e:
            log.error("Firmware upload failed: %s", e)
            self.link.send(protocol.toast("Firmware upload failed"))
        except Exception:
            log.exception("Unexpected error during firmware upload")
            self.link.send(protocol.toast("Firmware upload failed"))
        finally:
            self._upload_lock.release()

    def _stdin_loop(self) -> None:
        while not self._stop_stdin.is_set():
            try:
                line = sys.stdin.readline()
            except (OSError, ValueError):
                break
            if not line:
                break
            self._handle_console_command(line)

    def _handle_console_command(self, line: str) -> None:
        cmd = line.strip().lower()
        if cmd in ("u", "upload"):
            self.start_firmware_upload()
        elif cmd in ("b", "build"):
            self.start_firmware_build()
        elif cmd in ("s", "status"):
            print(self.status_text(), flush=True)
        elif cmd in ("m", "quiet"):
            print(self.toggle_quiet(), flush=True)
        elif cmd in ("r", "retries"):
            print(self.toggle_retries(), flush=True)
        elif cmd in ("?", "h", "help"):
            print(console.HELP, flush=True)
        elif cmd:
            print(f"Unknown command {cmd!r} (h for help)", flush=True)

    def toggle_quiet(self) -> str:
        cfg = self.cfg.console
        cfg.quiet = not cfg.quiet
        self.settings.quiet = cfg.quiet
        self.save_settings()
        console.apply_log_levels(cfg)
        note = " (no effect while running with -v)" if console.is_debug() else ""
        return f"Quiet mode {'on' if cfg.quiet else 'off'}{note}"

    def toggle_retries(self) -> str:
        cfg = self.cfg.console
        cfg.show_retries = not cfg.show_retries
        self.settings.show_retries = cfg.show_retries
        self.save_settings()
        note = " (hidden by quiet mode)" if cfg.show_retries and cfg.quiet else ""
        return f"Retry messages {'on' if cfg.show_retries else 'off'}{note}"

    def panel_status(self) -> str:
        if self.link.is_paused:
            return "released for firmware upload"
        if not self.link.is_connected:
            return "not connected"
        info = self.link.panel_info or {}
        return f"arty-panel on {self.link.active_port} (fw {info.get('fw', '?')})"

    def obs_status(self) -> str:
        if not self.obs.connected:
            return "not connected"
        return f"connected (scene: {self.current_scene})" if self.current_scene else "connected"

    def status_text(self) -> str:
        panel = self.panel_status()
        obs = self.obs_status()
        return (
            f"Panel:    {panel}\n"
            f"OBS:      {obs}\n"
            f"Firmware: {'build/upload running' if self.firmware_busy else 'idle'}\n"
            f"Quiet:    {'on' if self.cfg.console.quiet else 'off'}\n"
            f"Retries:  {'shown' if self.cfg.console.show_retries else 'hidden'}"
        )
