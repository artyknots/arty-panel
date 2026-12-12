"""USB serial link to the panel, with auto-detect and auto-reconnect."""

from __future__ import annotations

from contextlib import contextmanager
import logging
import threading
import time
from typing import Any, Callable, Iterator

import serial
from serial.tools import list_ports

from . import protocol
from .config import ConsoleConfig
from .console import RetryLog

log = logging.getLogger(__name__)

# USB vendor IDs of bridges/chips the panel may enumerate as.
KNOWN_VIDS = {
    0x1A86: "WCH CH34x",
    0x303A: "Espressif native USB",
    0x10C4: "Silicon Labs CP210x",
}

RECONNECT_DELAY = 2.0
PING_INTERVAL = 2.0
HANDSHAKE_TIMEOUT = 4.0  # the panel answers hello? within ms once booted
HANDSHAKE_RETRY = 1.0
REJECT_COOLDOWN = 10.0  # leave a port that failed the check alone this long


class NotPanel(Exception):
    """The device on the port didn't identify itself as an arty-panel."""


def candidate_ports() -> list[str]:
    return [p.device for p in list_ports.comports() if p.vid in KNOWN_VIDS]


def find_port(retry_log: RetryLog | None = None) -> str | None:
    candidates = [p for p in list_ports.comports() if p.vid in KNOWN_VIDS]
    if len(candidates) == 1:
        if retry_log:
            retry_log.reset()
        return candidates[0].device
    if len(candidates) > 1:
        retry_log = retry_log or RetryLog(log, ConsoleConfig())
        retry_log.report(
            logging.WARNING,
            "Several candidate serial ports (%s); set serial.port in config.yaml",
            ", ".join(p.device for p in candidates),
        )
    return None


class SerialLink:
    def __init__(
        self,
        port: str,
        baud: int,
        on_message: Callable[[dict[str, Any]], None],
        on_connect: Callable[[], None],
        console: ConsoleConfig | None = None,
    ) -> None:
        console = console or ConsoleConfig()
        self._retry_log = RetryLog(log, console)
        self._port_log = RetryLog(log, console)  # separate: alternates with _retry_log
        self._port = port
        self._baud = baud
        self._on_message = on_message
        self._on_connect = on_connect
        self._ser: serial.Serial | None = None
        self._active_port: str | None = None
        self.panel_info: dict[str, Any] | None = None  # the hello that passed the port check
        self._rejected: dict[str, float] = {}  # port -> monotonic time it may be probed again
        self._warned: set[str] = set()  # ports already reported as not-a-panel
        self._wlock = threading.Lock()
        self._stop = threading.Event()
        self._pause_requested = threading.Event()
        self._paused = threading.Event()
        self._wakeup = threading.Event()
        self._thread = threading.Thread(target=self._run, name="serial-link", daemon=True)

    @property
    def is_connected(self) -> bool:
        with self._wlock:
            return self._ser is not None

    @property
    def is_paused(self) -> bool:
        return self._paused.is_set()

    @property
    def active_port(self) -> str | None:
        with self._wlock:
            if self._active_port:
                return self._active_port
        return find_port(self._port_log) if self._port == "auto" else self._port

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wakeup.set()
        self._thread.join(timeout=3)

    def pause(self, timeout: float = 3.0) -> bool:
        """Release the serial port and pause reconnects until resume() is called."""
        self._pause_requested.set()
        self._wakeup.set()
        if not self._thread.is_alive():
            self._paused.set()
            return True
        return self._paused.wait(timeout=timeout)

    def resume(self) -> None:
        """Resume connecting to the serial port after pause()."""
        self._paused.clear()
        self._pause_requested.clear()
        self._wakeup.set()

    @contextmanager
    def paused(self, timeout: float = 3.0) -> Iterator[str | None]:
        """Temporarily release the serial port, yielding the active/detected port."""
        port = self.active_port
        self.pause(timeout=timeout)
        try:
            yield port
        finally:
            self.resume()

    def send(self, msg: dict[str, Any]) -> bool:
        data = protocol.encode(msg)
        if len(data) > protocol.MAX_LINE_BYTES:
            log.error("Message %r is %d bytes; device limit is %d", msg.get("t"), len(data), protocol.MAX_LINE_BYTES)
            return False
        with self._wlock:
            ser = self._ser
            if ser is None:
                return False
            try:
                ser.write(data)
                return True
            except (serial.SerialException, OSError) as e:
                log.debug("write failed: %s", e)
                return False

    # --- internals -----------------------------------------------------------

    def _open(self, port: str) -> serial.Serial:
        ser = serial.Serial()
        ser.port = port
        ser.baudrate = self._baud
        ser.timeout = 0.2
        # The CH340's DTR/RTS lines drive EN/IO0; keep them released so opening
        # the port doesn't reset the panel or drop it into the bootloader.
        ser.dtr = False
        ser.rts = False
        ser.open()
        return ser

    def _wait_if_paused(self) -> None:
        if not self._pause_requested.is_set():
            return
        self._paused.set()
        log.info("Serial link paused; port released")
        while self._pause_requested.is_set() and not self._stop.is_set():
            self._wakeup.wait(0.2)
            self._wakeup.clear()
        self._paused.clear()
        self._retry_log.reset()

    def _sleep_or_wake(self, seconds: float) -> None:
        self._wakeup.wait(seconds)
        self._wakeup.clear()

    def _ports_to_try(self) -> list[str]:
        ports = candidate_ports() if self._port == "auto" else [self._port]
        now = time.monotonic()
        return [p for p in ports if self._rejected.get(p, 0.0) <= now]

    def _connect(self) -> tuple[serial.Serial, str, bytearray] | None:
        """Open the first port whose device passes the check; None if none does."""
        for port in self._ports_to_try():
            if self._stop.is_set() or self._pause_requested.is_set():
                return None
            try:
                ser = self._open(port)
            except (serial.SerialException, OSError) as e:
                if "Access is denied" in str(e) or "PermissionError" in str(e):
                    self._retry_log.report(
                        logging.ERROR,
                        "%s is in use by another program (another arty-host, a serial monitor, "
                        "or a PlatformIO upload). Close it; retrying every %.0fs.",
                        port,
                        RECONNECT_DELAY,
                    )
                else:
                    self._retry_log.report(logging.WARNING, "Can't open %s: %s", port, e)
                continue
            try:
                hello, leftover = self._handshake(ser)
            except NotPanel as e:
                ser.close()
                self._rejected[port] = time.monotonic() + REJECT_COOLDOWN
                # Warn once per port; a second device stays plugged in for good.
                level = logging.DEBUG if port in self._warned else logging.WARNING
                self._warned.add(port)
                log.log(level, "%s is not an arty-panel (%s); released it", port, e)
                continue
            except (serial.SerialException, OSError) as e:
                ser.close()
                self._retry_log.report(logging.WARNING, "Lost %s during the port check: %s", port, e)
                continue
            self._rejected.pop(port, None)
            self._warned.discard(port)
            self.panel_info = hello
            log.info(
                "Connected to arty-panel on %s (fw %s, proto %s)", port, hello.get("fw"), hello.get("proto")
            )
            if hello.get("proto") != protocol.PROTO_VERSION:
                log.warning("Protocol mismatch: panel=%s host=%s", hello.get("proto"), protocol.PROTO_VERSION)
            return ser, port, leftover
        return None

    def _handshake(self, ser: serial.Serial) -> tuple[dict[str, Any], bytearray]:
        """Ask the device who it is. Returns its hello and any bytes read after it."""
        buf = bytearray()
        deadline = time.monotonic() + HANDSHAKE_TIMEOUT
        last_query = 0.0
        while time.monotonic() < deadline:
            if self._stop.is_set() or self._pause_requested.is_set():
                raise NotPanel("check interrupted")
            now = time.monotonic()
            if now - last_query >= HANDSHAKE_RETRY:
                ser.write(protocol.encode(protocol.hello_query()))
                last_query = now
            chunk = ser.read(ser.in_waiting or 1)
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > protocol.MAX_LINE_BYTES * 2:
                buf.clear()
            while (nl := buf.find(b"\n")) >= 0:
                line = bytes(buf[:nl])
                del buf[: nl + 1]
                msg = protocol.decode(line)
                if msg is None:
                    continue
                if protocol.is_panel_hello(msg):
                    return msg, buf
                if msg.get("t") == "hello":
                    raise NotPanel(f"it says it is {msg.get('dev')!r}")
        raise NotPanel(f"no arty-panel hello within {HANDSHAKE_TIMEOUT:.0f}s")

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wait_if_paused()
            if self._stop.is_set():
                break

            conn = self._connect()
            if conn is None:
                if self._port == "auto" and not candidate_ports():
                    self._retry_log.report(logging.INFO, "Waiting for panel on USB...")
                self._sleep_or_wake(RECONNECT_DELAY)
                continue
            ser, port, leftover = conn

            self._retry_log.reset()
            with self._wlock:
                self._ser = ser
                self._active_port = port
            try:
                self._on_connect()
                self._read_loop(ser, leftover)
            except (serial.SerialException, OSError) as e:
                log.warning("Lost panel on %s: %s", port, e)
            finally:
                with self._wlock:
                    self._ser = None
                    self._active_port = None
                self.panel_info = None
                try:
                    ser.close()
                except Exception:
                    pass
            if not self._pause_requested.is_set() and not self._stop.is_set():
                self._sleep_or_wake(RECONNECT_DELAY)

    def _read_loop(self, ser: serial.Serial, buf: bytearray | None = None) -> None:
        buf = buf if buf is not None else bytearray()
        last_ping = 0.0
        while not self._stop.is_set() and not self._pause_requested.is_set():
            now = time.monotonic()
            if now - last_ping >= PING_INTERVAL:
                self.send({"t": "ping"})
                last_ping = now

            chunk = ser.read(ser.in_waiting or 1)
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > protocol.MAX_LINE_BYTES * 2:
                buf.clear()  # runaway garbage with no newline

            while (nl := buf.find(b"\n")) >= 0:
                line = bytes(buf[:nl])
                del buf[: nl + 1]
                msg = protocol.decode(line)
                if msg is None:
                    if line.strip():
                        log.debug("device: %s", line.decode("utf-8", errors="replace").rstrip())
                    continue
                try:
                    self._on_message(msg)
                except Exception:
                    log.exception("Error handling %r", msg)
