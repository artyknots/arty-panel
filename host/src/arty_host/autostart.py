"""Start the GUI at Windows sign-in, via the per-user Run registry key."""

from __future__ import annotations

import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "arty-host"


def supported() -> bool:
    return sys.platform == "win32"


def command(config_path: str | Path) -> str:
    """The command line Windows runs at sign-in: windowless Python, GUI hidden in the tray."""
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    if pythonw.is_file():
        exe = pythonw
    config = Path(config_path).resolve()
    return f'"{exe}" -m arty_host --gui --minimized -c "{config}"'


def _open(write: bool):
    import winreg

    access = winreg.KEY_READ | (winreg.KEY_SET_VALUE if write else 0)
    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, access)


def current() -> str | None:
    """The registered command line, or None."""
    if not supported():
        return None
    import winreg

    try:
        with _open(write=False) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
            return str(value)
    except FileNotFoundError:
        return None


def is_enabled() -> bool:
    return current() is not None


def enable(config_path: str | Path) -> None:
    import winreg

    with _open(write=True) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command(config_path))


def disable() -> None:
    import winreg

    try:
        with _open(write=True) as key:
            winreg.DeleteValue(key, VALUE_NAME)
    except FileNotFoundError:
        pass
