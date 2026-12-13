"""Mission time and soundboard tabs of the desktop window."""

from __future__ import annotations

import datetime as dt
import logging
import tkinter as tk
from pathlib import Path
from tkinter import colorchooser, filedialog, messagebox, ttk

from .app import App
from .config import Button, SoundAction
from .sound import output_devices
from .timer import format_time

log = logging.getLogger(__name__)

MODES = {
    "auto": "Auto (mission time, else OBS live / recording)",
    "manual": "Mission time only",
    "obs_stream": "OBS stream time",
    "obs_record": "OBS recording time",
}
MAX_LABEL = 12  # longer names crowd the panel's status bar
READOUT_MS = 47  # odd, so the millisecond digits don't look frozen
SAVE_DELAY_MS = 500
DEFAULT_DEVICE = "System default"
SOUND_TYPES = [("Audio files", "*.wav *.ogg *.flac *.mp3"), ("All files", "*.*")]
NEW_SOUND_COLOR = "#e67e22"
PLAY_MODES = {
    "overlap": "Play on top",
    "restart": "Restart",
    "stop": "Play / stop",
    "loop": "Loop / stop",
}


class MissionTab(ttk.Frame):
    def __init__(self, parent: tk.Misc, host: App) -> None:
        super().__init__(parent, padding=12)
        self.host = host
        cfg = host.cfg.mission_timer

        shown = ttk.Frame(self)
        shown.pack(anchor="w", pady=(0, 12))
        self.name_label = ttk.Label(shown, font=("Segoe UI", 11, "bold"), width=MAX_LABEL + 1)
        self.name_label.pack(side="left")
        self.value_label = ttk.Label(shown, font=("Consolas", 24, "bold"))
        self.value_label.pack(side="left")

        form = ttk.Frame(self)
        form.pack(anchor="w")
        ttk.Label(form, text="Name").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=3)
        self.label_var = tk.StringVar(value=cfg.label)
        check_label = (self.register(lambda text: len(text) <= MAX_LABEL), "%P")
        label_entry = ttk.Entry(
            form, textvariable=self.label_var, width=16, validate="key", validatecommand=check_label
        )
        label_entry.grid(row=0, column=1, sticky="w")

        self.time_var = tk.StringVar(value=_time_text(cfg.time))
        self.date_var = tk.StringVar(value=cfg.date.isoformat() if cfg.date else "")
        self.milliseconds_var = tk.BooleanVar(
            value=(
                cfg.show_milliseconds
                if cfg.show_milliseconds is not None
                else cfg.date is None
            )
        )
        entries = [label_entry]
        for row, title, var, hint in (
            (1, "T-0 time", self.time_var, "HH:MM:SS.fff"),
            (2, "Date", self.date_var, "YYYY-MM-DD"),
        ):
            ttk.Label(form, text=title).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=3)
            line = ttk.Frame(form)
            line.grid(row=row, column=1, sticky="w")
            entries.append(ttk.Entry(line, textvariable=var, width=16))
            entries[-1].pack(side="left")
            ttk.Label(line, text=hint, foreground="#6b7280").pack(side="left", padx=(8, 0))
        for entry in entries:
            entry.bind("<Return>", lambda _e: self.apply())

        self.milliseconds_check = ttk.Checkbutton(
            form,
            text="Show milliseconds",
            variable=self.milliseconds_var,
            command=self.change_milliseconds,
        )
        self.milliseconds_check.grid(row=3, column=1, sticky="w", pady=(6, 0))

        buttons = ttk.Frame(form)
        buttons.grid(row=4, column=1, sticky="w", pady=(6, 12))
        self.set_btn = ttk.Button(buttons, text="Set", command=self.apply)
        self.set_btn.pack(side="left")
        self.clear_btn = ttk.Button(buttons, text="Clear", command=self.clear)
        self.clear_btn.pack(side="left", padx=(6, 0))

        ttk.Label(form, text="Shows").grid(row=5, column=0, sticky="w", padx=(0, 10))
        self.mode_box = ttk.Combobox(form, values=list(MODES.values()), state="readonly", width=40)
        self.mode_box.set(MODES[cfg.mode])
        self.mode_box.grid(row=5, column=1, sticky="w")
        self.mode_box.bind("<<ComboboxSelected>>", lambda _e: self.change_mode())

        self.refresh()
        self._animate()

    def apply(self) -> bool:
        label = self.label_var.get().strip() or "MISSION"
        time = self.time_var.get().strip() or None
        date = self.date_var.get().strip() or None
        try:
            self.host.set_mission(label, time, date)
        except ValueError:
            messagebox.showerror(
                "arty-host",
                "Enter the time as HH:MM, HH:MM:SS or HH:MM:SS.fff, and the date as YYYY-MM-DD.",
                parent=self,
            )
            return False
        cfg = self.host.cfg.mission_timer
        self.label_var.set(label)
        self.time_var.set(_time_text(cfg.time))
        self.date_var.set(cfg.date.isoformat() if cfg.date else "")
        self.milliseconds_var.set(
            cfg.show_milliseconds if cfg.show_milliseconds is not None else cfg.date is None
        )
        self.refresh()
        return True

    def clear(self) -> None:
        self.time_var.set("")
        self.date_var.set("")
        self.apply()

    def change_mode(self) -> None:
        mode = next(k for k, v in MODES.items() if v == self.mode_box.get())
        self.host.set_mission_mode(mode)
        self.refresh()

    def change_milliseconds(self) -> None:
        self.host.set_mission_milliseconds(self.milliseconds_var.get())
        self.refresh()

    def refresh(self) -> None:
        """Show what the panel shows; panel buttons and OBS change it too."""
        snap = self.host.timer.current_snapshot()
        self.name_label.configure(text=snap["label"])
        self.value_label.configure(text=format_time(snap))

    def _animate(self) -> None:
        if self.winfo_viewable():
            self.refresh()
        self.after(READOUT_MS, self._animate)


def _time_text(value: dt.time | None) -> str:
    if value is None:
        return ""
    return value.isoformat(timespec="milliseconds" if value.microsecond else "seconds")


class SoundDialog(tk.Toplevel):
    """Edit one soundboard button. `result` is the new Button, or None if cancelled."""

    def __init__(self, parent: tk.Misc, button: Button) -> None:
        super().__init__(parent)
        self.title("Sound")
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.result: Button | None = None
        self._color = button.color

        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)

        ttk.Label(body, text="Name").grid(row=0, column=0, sticky="w", pady=3)
        self.label_var = tk.StringVar(value=button.label)
        entry = ttk.Entry(body, textvariable=self.label_var, width=40)
        entry.grid(row=0, column=1, columnspan=2, sticky="we")

        ttk.Label(body, text="File").grid(row=1, column=0, sticky="w", pady=3)
        self.file_var = tk.StringVar(value=str(button.action.file))
        ttk.Entry(body, textvariable=self.file_var, width=32).grid(row=1, column=1, sticky="we")
        ttk.Button(body, text="Browse…", command=self._browse).grid(row=1, column=2, padx=(6, 0))

        ttk.Label(body, text="Volume %").grid(row=2, column=0, sticky="w", pady=3)
        self.volume_var = tk.StringVar(value=str(round(button.action.volume * 100)))
        ttk.Spinbox(body, from_=0, to=200, increment=5, textvariable=self.volume_var, width=6).grid(
            row=2, column=1, sticky="w"
        )

        ttk.Label(body, text="Playback").grid(row=3, column=0, sticky="w", pady=3)
        self.mode_box = ttk.Combobox(body, values=list(PLAY_MODES.values()), state="readonly", width=16)
        self.mode_box.set(PLAY_MODES[button.action.mode])
        self.mode_box.grid(row=3, column=1, sticky="w")

        ttk.Label(body, text="Colour").grid(row=4, column=0, sticky="w", pady=3, padx=(0, 10))
        self.swatch = tk.Button(body, width=6, relief="flat", background=self._color, command=self._pick)
        self.swatch.grid(row=4, column=1, sticky="w")

        row = ttk.Frame(body)
        row.grid(row=5, column=0, columnspan=3, sticky="e", pady=(10, 0))
        ttk.Button(row, text="OK", command=self.accept).pack(side="left")
        ttk.Button(row, text="Cancel", command=self.destroy).pack(side="left", padx=(6, 0))
        self.bind("<Return>", lambda _e: self.accept())
        self.bind("<Escape>", lambda _e: self.destroy())
        entry.focus_set()

    def _browse(self) -> None:
        path = filedialog.askopenfilename(parent=self, filetypes=SOUND_TYPES)
        if path:
            self.file_var.set(str(Path(path)))

    def _pick(self) -> None:
        color = colorchooser.askcolor(self._color, parent=self)[1]
        if color:
            self._color = color
            self.swatch.configure(background=color)

    def accept(self) -> None:
        try:
            label = self.label_var.get().strip()
            if not label:
                raise ValueError("Give the sound a name.")
            file = Path(self.file_var.get())
            if not file.is_file():
                raise ValueError(f"No such file: {file}")
            volume = float(self.volume_var.get()) / 100
            if not 0 <= volume <= 2:
                raise ValueError("Volume must be 0 to 200.")
        except ValueError as e:
            messagebox.showerror("arty-host", str(e), parent=self)
            return
        mode = next(k for k, v in PLAY_MODES.items() if v == self.mode_box.get())
        action = SoundAction(type="sound", file=file.resolve(), volume=volume, mode=mode)
        self.result = Button(label=label, color=self._color, action=action)
        self.destroy()


class SoundTab(ttk.Frame):
    def __init__(self, parent: tk.Misc, host: App) -> None:
        super().__init__(parent, padding=12)
        self.host = host
        self._save_job: str | None = None

        out = ttk.Frame(self)
        out.pack(fill="x")
        ttk.Label(out, text="Output").pack(side="left")
        try:
            self._devices = dict(output_devices())
        except Exception as e:
            log.warning("Could not list audio devices: %s", e)
            self._devices = {}
        self.device_box = ttk.Combobox(
            out, values=[DEFAULT_DEVICE, *self._devices], state="readonly", width=34
        )
        self.device_box.set(self._device_name())
        self.device_box.pack(side="left", padx=(8, 16))
        self.device_box.bind("<<ComboboxSelected>>", lambda _e: self.change_device())
        ttk.Label(out, text="Volume").pack(side="left")
        self.volume_value = ttk.Label(out, width=5, anchor="e")
        self.volume_value.pack(side="right")
        self.volume_var = tk.DoubleVar(value=host.sound.volume * 100)
        ttk.Scale(out, from_=0, to=100, variable=self.volume_var, command=self.change_volume).pack(
            side="left", fill="x", expand=True, padx=(8, 0)
        )
        self._show_volume()

        row = ttk.Frame(self)
        row.pack(side="bottom", fill="x", pady=(8, 0))
        for text, command in (
            ("Play", self.play),
            ("Stop all", host.stop_sounds),
            ("Add…", self.add),
            ("Edit…", self.edit),
            ("Remove", self.remove),
            ("▲", lambda: self.move(-1)),
            ("▼", lambda: self.move(1)),
        ):
            narrow = text in ("▲", "▼")
            ttk.Button(row, text=text, command=command, width=3 if narrow else 9).pack(
                side="left", padx=(0, 6)
            )

        columns = ("name", "volume", "mode", "file")
        self.tree = ttk.Treeview(self, columns=columns, show="headings", height=6)
        for name, title, width, stretch in (
            ("name", "Name", 130, False),
            ("volume", "Volume", 60, False),
            ("mode", "Playback", 90, False),
            ("file", "File", 190, True),
        ):
            self.tree.heading(name, text=title, anchor="w")
            self.tree.column(name, width=width, stretch=stretch)
        self.tree.pack(fill="both", expand=True, pady=(8, 0))
        self.tree.bind("<Double-1>", lambda _e: self.play())
        self.reload()

    # --- output --------------------------------------------------------------

    def _device_name(self) -> str:
        device = self.host.cfg.audio.device
        if device is None:
            return DEFAULT_DEVICE
        return next((name for name, value in self._devices.items() if value == device), str(device))

    def change_device(self) -> None:
        try:
            self.host.set_audio_device(self._devices.get(self.device_box.get()))
        except Exception as e:
            log.error("Can't use %s: %s", self.device_box.get(), e)
            messagebox.showerror("arty-host", f"Can't use that device:\n{e}", parent=self)
            self.device_box.set(self._device_name())

    def _show_volume(self) -> None:
        self.volume_value.configure(text=f"{round(self.volume_var.get())}%")

    def change_volume(self, _value: str = "") -> None:
        self._show_volume()
        self.host.set_volume(self.volume_var.get() / 100)
        # The slider reports every step of a drag; write the file once it settles.
        if self._save_job is not None:
            self.after_cancel(self._save_job)
        self._save_job = self.after(SAVE_DELAY_MS, self.flush)

    def flush(self) -> None:
        if self._save_job is None:
            return
        self.after_cancel(self._save_job)
        self._save_job = None
        self.host.save_settings()

    # --- sounds --------------------------------------------------------------

    def reload(self, select: int | None = None) -> None:
        self.tree.delete(*self.tree.get_children())
        for i, btn in enumerate(self.host.sounds()):
            name = btn.action.file.name
            if not btn.action.file.is_file():
                name += "  (missing)"
            volume = f"{round(btn.action.volume * 100)}%"
            values = (btn.label, volume, PLAY_MODES[btn.action.mode], name)
            self.tree.insert("", "end", iid=str(i), values=values)
        if select is not None and self.tree.exists(str(select)):
            self.tree.selection_set(str(select))

    def _selected(self) -> int | None:
        selection = self.tree.selection()
        return int(selection[0]) if selection else None

    def play(self) -> None:
        i = self._selected()
        if i is None:
            return
        btn = self.host.sounds()[i]
        try:
            self.host.play_sound(btn)
        except Exception as e:
            log.error("Can't play %s: %s", btn.label, e)

    def _update(self, sounds: list[Button], select: int | None = None) -> None:
        try:
            self.host.set_sounds(sounds)
        except ValueError as e:
            messagebox.showerror("arty-host", f"Can't change the soundboard: {e}.", parent=self)
        self.reload(select)

    def _ask(self, button: Button) -> Button | None:
        dialog = SoundDialog(self, button)
        dialog.grab_set()
        self.wait_window(dialog)
        return dialog.result

    def add(self) -> None:
        sounds = self.host.sounds()
        if len(sounds) >= self.host.sound_capacity():
            messagebox.showinfo(
                "arty-host",
                "The panel page is full. Remove a sound, or enlarge the grid in config.yaml.",
                parent=self,
            )
            return
        paths = filedialog.askopenfilenames(parent=self, filetypes=SOUND_TYPES)
        if not paths:
            return
        room = self.host.sound_capacity() - len(sounds)
        if len(paths) > room:
            log.warning("Only %d of %d sounds fit on the panel page", room, len(paths))
        for path in map(Path, paths[:room]):
            action = SoundAction(type="sound", file=path.resolve())
            label = path.stem.replace("_", " ").replace("-", " ").title()
            sounds.append(Button(label=label, color=NEW_SOUND_COLOR, action=action))
        self._update(sounds, len(sounds) - 1)

    def edit(self) -> None:
        i = self._selected()
        if i is None:
            return
        sounds = self.host.sounds()
        changed = self._ask(sounds[i])
        if changed is not None:
            sounds[i] = changed
            self._update(sounds, i)

    def remove(self) -> None:
        i = self._selected()
        if i is None:
            return
        sounds = self.host.sounds()
        del sounds[i]
        self._update(sounds)

    def move(self, step: int) -> None:
        i = self._selected()
        sounds = self.host.sounds()
        if i is None or not 0 <= i + step < len(sounds):
            return
        sounds[i], sounds[i + step] = sounds[i + step], sounds[i]
        self._update(sounds, i + step)
