"""Desktop window and tray icon for the host (tkinter + pystray)."""

from __future__ import annotations

import logging
import os
import queue
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from typing import Callable

from . import __version__, autostart
from .app import App
from .gui_controls import MissionTab, SoundTab

log = logging.getLogger(__name__)

MAX_LOG_LINES = 2000
GREEN, AMBER, GREY = "#2ecc71", "#f39c12", "#95a5a6"
_LEVEL_TAGS = {logging.WARNING: "warn", logging.ERROR: "error", logging.CRITICAL: "error"}


class _QueueHandler(logging.Handler):
    """Collect records from any thread; the Tk thread drains them on a timer."""

    def __init__(self) -> None:
        super().__init__()
        self.records: queue.SimpleQueue[logging.LogRecord] = queue.SimpleQueue()

    def emit(self, record: logging.LogRecord) -> None:
        self.records.put(record)


def make_icon(connected: bool, size: int = 64):
    """A 2x2 button grid; the top-left key lights up while the panel is connected."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, size - 1, size - 1), radius=size // 5, fill="#1e2630")
    pad, gap = size // 7, size // 12
    cell = (size - 2 * pad - gap) // 2
    colors = [GREEN if connected else "#55606b", "#3d7bd9", "#d9a23d", "#8e5bd9"]
    for i, color in enumerate(colors):
        x = pad + (i % 2) * (cell + gap)
        y = pad + (i // 2) * (cell + gap)
        d.rounded_rectangle((x, y, x + cell, y + cell), radius=size // 14, fill=color)
    return img


class StatusRow:
    def __init__(self, parent: ttk.Frame, row: int, name: str) -> None:
        self.dot = tk.Canvas(parent, width=12, height=12, highlightthickness=0, bg=_bg(parent))
        self._oval = self.dot.create_oval(1, 1, 11, 11, fill=GREY, outline="")
        self.dot.grid(row=row, column=0, padx=(0, 8), pady=3)
        ttk.Label(parent, text=name, font=("Segoe UI", 10, "bold")).grid(row=row, column=1, sticky="w")
        self.text = ttk.Label(parent, text="", font=("Segoe UI", 10))
        self.text.grid(row=row, column=2, sticky="w", padx=(12, 0))

    def set(self, text: str, color: str) -> None:
        self.text.configure(text=text)
        self.dot.itemconfigure(self._oval, fill=color)


def _bg(widget: tk.Misc) -> str:
    style = ttk.Style(widget)
    return style.lookup("TFrame", "background") or "SystemButtonFace"


class HostWindow:
    def __init__(self, host: App, config_path: Path, start_hidden: bool = False) -> None:
        self.host = host
        self.config_path = config_path
        self._calls: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._handler = _QueueHandler()
        self._saved_handlers: list[logging.Handler] = []
        self._tray = None
        self._tray_connected: bool | None = None
        self._told_about_tray = False

        self.root = tk.Tk()
        self.root.title("arty-host")
        self.root.geometry(host.settings.window or "720x600")
        self.root.minsize(640, 520)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_or_quit)
        self._icon_photos: dict[bool, object] = {}
        self._set_window_icon(False)
        self._build()
        if start_hidden:
            self.root.withdraw()

    # --- layout --------------------------------------------------------------

    def _build(self) -> None:
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)

        head = ttk.Frame(outer)
        head.pack(fill="x")
        ttk.Label(head, text="arty-host", font=("Segoe UI", 14, "bold")).pack(side="left")
        ttk.Label(head, text=f"v{__version__}", foreground=GREY).pack(side="left", padx=(8, 0), pady=(4, 0))

        status = ttk.Frame(outer)
        status.pack(fill="x", pady=(10, 6))
        self.panel_row = StatusRow(status, 0, "Panel")
        self.obs_row = StatusRow(status, 1, "OBS")
        self.fw_row = StatusRow(status, 2, "Firmware")

        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(6, 4))
        self.build_btn = ttk.Button(
            actions, text="Build firmware", command=lambda: self.host.start_firmware_build()
        )
        self.build_btn.pack(side="left")
        self.upload_btn = ttk.Button(
            actions, text="Upload firmware", command=lambda: self.host.start_firmware_upload()
        )
        self.upload_btn.pack(side="left", padx=(6, 0))
        ttk.Button(actions, text="Open config", command=self.open_config).pack(side="left", padx=(6, 0))

        opts = ttk.Frame(outer)
        opts.pack(fill="x", pady=(4, 8))
        self.autostart_var = tk.BooleanVar(value=autostart.is_enabled())
        cb = ttk.Checkbutton(
            opts, text="Start with Windows", variable=self.autostart_var, command=self.toggle_autostart
        )
        cb.pack(side="left")
        if not autostart.supported():
            cb.state(["disabled"])
        self.quiet_var = tk.BooleanVar(value=self.host.cfg.console.quiet)
        ttk.Checkbutton(opts, text="Quiet log", variable=self.quiet_var, command=self.toggle_quiet).pack(
            side="left", padx=(16, 0)
        )
        self.retries_var = tk.BooleanVar(value=self.host.cfg.console.show_retries)
        ttk.Checkbutton(
            opts, text="Show every retry", variable=self.retries_var, command=self.toggle_retries
        ).pack(side="left", padx=(16, 0))

        tabs = ttk.Notebook(outer)
        tabs.pack(fill="both", expand=True)
        self.mission_tab = MissionTab(tabs, self.host)
        tabs.add(self.mission_tab, text="Mission time")
        self.sound_tab = SoundTab(tabs, self.host)
        tabs.add(self.sound_tab, text="Soundboard")
        log_tab = ttk.Frame(tabs, padding=12)
        tabs.add(log_tab, text="Log")

        logbar = ttk.Frame(log_tab)
        logbar.pack(fill="x")
        ttk.Button(logbar, text="Clear", command=self.clear_log, width=8).pack(side="right")
        self.log_text = ScrolledText(
            log_tab, height=12, wrap="word", font=("Consolas", 9), state="disabled", relief="flat",
            background="#1e2630", foreground="#d8dee9", insertbackground="#d8dee9", padx=6, pady=4,
        )
        self.log_text.pack(fill="both", expand=True, pady=(4, 0))
        self.log_text.tag_configure("warn", foreground="#f6c453")
        self.log_text.tag_configure("error", foreground="#ff6b6b")

    def _set_window_icon(self, connected: bool) -> None:
        try:
            from PIL import ImageTk
        except ImportError:
            return
        if connected not in self._icon_photos:
            self._icon_photos[connected] = ImageTk.PhotoImage(make_icon(connected))
        self.root.iconphoto(True, self._icon_photos[connected])

    # --- tray ----------------------------------------------------------------

    def _start_tray(self) -> None:
        try:
            import pystray
        except ImportError:
            log.warning("pystray not installed: closing the window quits instead of hiding to the tray")
            return
        menu = pystray.Menu(
            pystray.MenuItem("Show", lambda: self.call_soon(self.show), default=True),
            pystray.MenuItem("Upload firmware", lambda: self.host.start_firmware_upload()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda: self.call_soon(self.quit)),
        )
        self._tray = pystray.Icon("arty-host", make_icon(False), "arty-host", menu)
        self._tray.run_detached()

    def _update_tray(self, connected: bool) -> None:
        if connected == self._tray_connected:
            return
        self._tray_connected = connected
        self._set_window_icon(connected)
        if self._tray is not None:
            self._tray.icon = make_icon(connected)
            self._tray.title = f"arty-host: panel {'connected' if connected else 'not connected'}"

    # --- thread hand-off -----------------------------------------------------

    def call_soon(self, fn: Callable[[], None]) -> None:
        """Run fn on the Tk thread (safe from any thread)."""
        self._calls.put(fn)

    def _tick(self) -> None:
        while not self._calls.empty():
            try:
                self._calls.get()()
            except Exception:
                log.exception("UI action failed")
        self._drain_log()
        self.root.after(100, self._tick)

    # --- periodic ------------------------------------------------------------

    def _drain_log(self) -> None:
        if self._handler.records.empty():
            return
        t = self.log_text
        at_bottom = t.yview()[1] >= 0.999
        t.configure(state="normal")
        while not self._handler.records.empty():
            record = self._handler.records.get()
            t.insert("end", self._handler.format(record) + "\n", _LEVEL_TAGS.get(record.levelno, ()))
        lines = int(t.index("end-1c").split(".")[0])
        if lines > MAX_LOG_LINES:
            t.delete("1.0", f"{lines - MAX_LOG_LINES}.0")
        t.configure(state="disabled")
        if at_bottom:
            t.see("end")

    def _refresh_status(self) -> None:
        h = self.host
        connected = h.link.is_connected
        panel_color = GREEN if connected else (AMBER if h.link.is_paused else GREY)
        self.panel_row.set(h.panel_status(), panel_color)
        self.obs_row.set(h.obs_status(), GREEN if h.obs.connected else GREY)
        busy = h.firmware_busy
        self.fw_row.set("build/upload running" if busy else "idle", AMBER if busy else GREY)
        for btn in (self.build_btn, self.upload_btn):
            btn.state(["disabled"] if busy else ["!disabled"])
        self._update_tray(connected)
        self.root.after(500, self._refresh_status)

    def _sync_time(self) -> None:
        self.host.sync_time()
        self.root.after(30_000, self._sync_time)

    # --- actions -------------------------------------------------------------

    def toggle_autostart(self) -> None:
        try:
            if self.autostart_var.get():
                autostart.enable(self.config_path)
                log.info("Will start with Windows (hidden in the tray)")
            else:
                autostart.disable()
                log.info("Won't start with Windows")
        except OSError as e:
            log.error("Could not change the startup setting: %s", e)
            self.autostart_var.set(autostart.is_enabled())

    def toggle_quiet(self) -> None:
        log.info(self.host.toggle_quiet())
        self.quiet_var.set(self.host.cfg.console.quiet)

    def toggle_retries(self) -> None:
        log.info(self.host.toggle_retries())
        self.retries_var.set(self.host.cfg.console.show_retries)

    def open_config(self) -> None:
        try:
            os.startfile(self.config_path)  # type: ignore[attr-defined]
            log.info("Opened %s; restart arty-host to apply changes", self.config_path)
        except OSError as e:
            log.error("Could not open %s: %s", self.config_path, e)

    def clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def show(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def remember_window(self) -> None:
        # A window that was never shown reports a 1x1 size.
        if self.root.state() == "normal" and self.root.winfo_width() > 1:
            self.host.settings.window = self.root.geometry()
            self.host.save_settings()

    def hide_or_quit(self) -> None:
        self.remember_window()
        if self._tray is None:
            self.quit()
            return
        self.root.withdraw()
        if not self._told_about_tray:
            self._told_about_tray = True
            try:
                self._tray.notify("Still running in the tray. Right-click the icon to quit.", "arty-host")
            except Exception:
                pass

    def quit(self) -> None:
        # Quitting mid-flash kills PlatformIO's caller and can leave the panel blank.
        if self.host.firmware_busy:
            self.show()
            if not messagebox.askyesno(
                "arty-host", "A firmware build/upload is running. Quit anyway?", parent=self.root
            ):
                return
        self.sound_tab.flush()
        self.remember_window()
        self.root.quit()

    # --- run -----------------------------------------------------------------

    def run(self) -> None:
        root_logger = logging.getLogger()
        self._saved_handlers = root_logger.handlers[:]
        self._handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
        root_logger.handlers = [self._handler]
        try:
            self._start_tray()
            self.host.control.on_show = lambda: self.call_soon(self.show)
            self.host.start()
            log.info("arty-host running; config: %s", self.config_path)
            self._tick()
            self._refresh_status()
            self.root.after(30_000, self._sync_time)
            self.root.mainloop()
        finally:
            if self._tray is not None:
                self._tray.stop()
            root_logger.handlers = self._saved_handlers
            log.info("Shutting down...")
            self.host.stop()
            try:
                self.root.destroy()
            except tk.TclError:
                pass


def _windows_setup() -> None:
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on scaled displays
    except (AttributeError, OSError):
        pass
    try:
        # Own taskbar entry and icon instead of Python's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("arty.host")
    except (AttributeError, OSError):
        pass


def run(host: App, config_path: Path, start_hidden: bool = False) -> None:
    _windows_setup()
    HostWindow(host, config_path, start_hidden=start_hidden).run()


def error_box(text: str) -> None:
    """Report a startup error when there may be no console to print to."""
    _windows_setup()
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror("arty-host", text, parent=root)
    root.destroy()
