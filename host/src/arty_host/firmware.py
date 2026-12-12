"""Build and upload the ESP32-S3 firmware via PlatformIO."""

from __future__ import annotations

import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from .link import find_port

log = logging.getLogger(__name__)

UPLOAD_STALL_TIMEOUT = 120.0  # flashing reports progress every few seconds


class FirmwareError(RuntimeError):
    """Raised when firmware directory, PlatformIO CLI, build, or upload fails."""


def find_firmware_dir(explicit: str | Path | None = None) -> Path:
    """Locate the PlatformIO firmware directory containing platformio.ini."""
    if explicit is not None:
        candidate = Path(explicit).expanduser().resolve()
        if (candidate / "platformio.ini").is_file():
            return candidate
        raise FirmwareError(f"platformio.ini not found in {candidate}")

    roots = [Path.cwd().resolve(), Path(__file__).resolve().parent]
    seen: set[Path] = set()
    for start in roots:
        for base in (start, *start.parents):
            if base in seen:
                continue
            seen.add(base)
            if (base / "platformio.ini").is_file():
                return base
            fw = base / "firmware"
            if (fw / "platformio.ini").is_file():
                return fw

    raise FirmwareError(
        "Could not locate firmware/platformio.ini; pass --firmware-dir or set firmware.path in config.yaml"
    )


def find_pio(firmware_dir: Path, explicit: str | None = None) -> str:
    """Locate the PlatformIO (`pio`) executable."""
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file():
            return str(p.resolve())
        resolved = shutil.which(explicit)
        if resolved:
            return resolved
        raise FirmwareError(f"PlatformIO executable not found: {explicit}")

    candidates = [
        firmware_dir / ".venv" / "Scripts" / "pio.exe",
        firmware_dir / ".venv" / "bin" / "pio",
        Path.home() / ".platformio" / "penv" / "Scripts" / "pio.exe",
        Path.home() / ".platformio" / "penv" / "bin" / "pio",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    for name in ("pio", "platformio"):
        found = shutil.which(name)
        if found:
            return found

    raise FirmwareError(
        "PlatformIO CLI (`pio`) not found. Install it in firmware/.venv or on PATH, "
        "or set firmware.pio in config.yaml."
    )


def _pio_env() -> dict[str, str]:
    # PlatformIO re-prints esptool's progress bar. Into a pipe, Windows Python
    # defaults to cp1252, which can't encode it: PlatformIO's reader thread dies,
    # the pipe fills up and esptool blocks forever, holding the serial port.
    return {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill pio and everything it started (esptool is what holds the port)."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    proc.kill()


def _log_output(proc: subprocess.Popen, stall_timeout: float | None) -> list[str]:
    """Log output as it arrives; kill the process if it goes silent too long."""
    lines: queue.Queue[str | None] = queue.Queue()

    def read() -> None:
        try:
            for line in proc.stdout:
                lines.put(line.rstrip())
        finally:
            lines.put(None)

    threading.Thread(target=read, name="pio-output", daemon=True).start()
    seen: list[str] = []
    while True:
        try:
            line = lines.get(timeout=stall_timeout)
        except queue.Empty:
            _kill_tree(proc)
            raise FirmwareError(
                f"PlatformIO printed nothing for {stall_timeout:.0f}s and was stopped. "
                "Replug the panel and upload again."
            ) from None
        if line is None:
            return seen
        seen.append(line)
        log.info("pio: %s", line)


def _run_pio(cmd: list[str], cwd: Path, stream_output: bool = True, stall_timeout: float | None = None) -> None:
    log.info("Running: %s (in %s)", " ".join(cmd), cwd)
    try:
        if stream_output:
            done = subprocess.run(cmd, cwd=cwd, env=_pio_env())
            if done.returncode != 0:
                raise FirmwareError(f"PlatformIO exited with code {done.returncode}")
            return

        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=_pio_env(),
            stdin=subprocess.DEVNULL,  # keep keypresses with the terminal UI
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as e:
        raise FirmwareError(f"Failed to launch PlatformIO ({cmd[0]}): {e}") from e

    with proc:
        output = _log_output(proc, stall_timeout)
    if proc.returncode != 0:
        tail = "\n".join(output[-15:])
        detail = f"\n{tail}" if tail else ""
        raise FirmwareError(f"PlatformIO exited with code {proc.returncode}{detail}")


def build_firmware(
    firmware_dir: str | Path | None = None,
    env: str | None = None,
    pio: str | None = None,
    stream_output: bool = True,
) -> Path:
    """Build the firmware project with PlatformIO and return the firmware directory."""
    fw_dir = find_firmware_dir(firmware_dir)
    pio_exe = find_pio(fw_dir, pio)
    cmd = [pio_exe, "run"]
    if env:
        cmd.extend(["-e", env])
    _run_pio(cmd, cwd=fw_dir, stream_output=stream_output)
    return fw_dir


def upload_firmware(
    firmware_dir: str | Path | None = None,
    port: str | None = None,
    env: str | None = None,
    pio: str | None = None,
    stream_output: bool = True,
) -> None:
    """Upload the firmware to the device with PlatformIO."""
    fw_dir = find_firmware_dir(firmware_dir)
    pio_exe = find_pio(fw_dir, pio)

    upload_port = port if port and port != "auto" else find_port()
    cmd = [pio_exe, "run", "-t", "upload"]
    if env:
        cmd.extend(["-e", env])
    if upload_port:
        cmd.extend(["--upload-port", upload_port])

    _run_pio(cmd, cwd=fw_dir, stream_output=stream_output, stall_timeout=UPLOAD_STALL_TIMEOUT)
