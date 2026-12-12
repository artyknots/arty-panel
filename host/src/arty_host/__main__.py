from __future__ import annotations

import argparse
import logging
import sys

from . import __version__


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="arty-host", description="arty-panel PC agent")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("-c", "--config", default="config.yaml", help="path to config.yaml")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging (incl. device output)")
    p.add_argument("--plain", action="store_true", help="scrolling log output instead of the full-screen interface")
    p.add_argument("--gui", action="store_true", help="desktop window with a tray icon (default under pythonw)")
    p.add_argument("--minimized", action="store_true", help="with --gui: start hidden in the tray")
    p.add_argument("--list-ports",action="store_true", help="list serial ports and exit")
    p.add_argument("--list-audio-devices", action="store_true", help="list audio devices and exit")
    p.add_argument("--build", action="store_true", help="build the firmware with PlatformIO and exit")
    p.add_argument(
        "--upload",
        action="store_true",
        help="build and upload firmware (temporarily pausing a running arty-host) and exit",
    )
    p.add_argument("--port", default=None, help="serial port for --upload (overrides config.yaml)")
    p.add_argument("--firmware-dir", default=None, help="path to firmware directory (with platformio.ini)")
    p.add_argument("--env", default=None, help="PlatformIO environment name")
    args = p.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.list_ports:
        from serial.tools import list_ports

        for port in list_ports.comports():
            vidpid = f"{port.vid:04X}:{port.pid:04X}" if port.vid is not None else "----:----"
            print(f"{port.device:<10} {vidpid}  {port.description}")
        return 0

    if args.list_audio_devices:
        import sounddevice as sd

        print(sd.query_devices())
        return 0

    if args.build or args.upload:
        from pathlib import Path

        from .config import load_config
        from .control import pause_running_host, resume_running_host
        from .firmware import FirmwareError, build_firmware, upload_firmware

        cfg = load_config(args.config) if Path(args.config).is_file() else None
        fw_dir = args.firmware_dir or (cfg.firmware.path if cfg else None)
        env = args.env or (cfg.firmware.env if cfg else None)
        pio = cfg.firmware.pio if cfg else None

        try:
            resolved_dir = build_firmware(fw_dir, env=env, pio=pio, stream_output=True)
            if not args.upload:
                return 0

            paused = pause_running_host()
            if paused is not None:
                logging.getLogger(__name__).info("Paused running arty-host to free the serial port")
            try:
                port = (
                    args.port
                    or (paused[1] if paused and paused[1] else None)
                    or (cfg.serial.port if cfg else "auto")
                )
                upload_firmware(resolved_dir, port=port, env=env, pio=pio, stream_output=True)
            finally:
                if paused is not None:
                    if resume_running_host(paused[0]):
                        logging.getLogger(__name__).info("Resumed running arty-host")
                    else:
                        logging.getLogger(__name__).warning("Could not resume running arty-host")
            return 0
        except FirmwareError as e:
            print(f"Firmware error: {e}", file=sys.stderr)
            return 1

    from pathlib import Path

    from .app import App
    from .config import load_config
    from .settings import settings_path

    # pythonw (no console) has no stdout: a window is the only way to be seen.
    use_gui = args.gui or (sys.stdout is None and not args.plain)
    config_path = Path(args.config)
    if not config_path.is_file() and args.config == p.get_default("config"):
        # Launched from elsewhere (shortcut, Start menu): use the host folder's config.
        beside_package = Path(__file__).resolve().parents[2] / "config.yaml"
        if beside_package.is_file():
            config_path = beside_package
    config_path = config_path.resolve()

    def fail(text: str) -> int:
        if use_gui:
            from .gui import error_box

            error_box(text)
        else:
            print(text, file=sys.stderr)
        return 1

    if use_gui:
        from .control import show_running_host

        running = show_running_host()
        if running == "shown":
            return 0  # the open instance came to the front
        if running == "running":
            return fail("arty-host is already running in a terminal. Close it first.")

    try:
        cfg = load_config(config_path)
    except FileNotFoundError:
        return fail(f"Config not found: {config_path} (copy config.example.yaml to config.yaml)")
    except Exception as e:  # invalid YAML or a config that fails validation
        return fail(f"Config error in {config_path}:\n{e}")

    app = App(cfg, settings_path(config_path))
    if use_gui:
        from . import gui

        gui.run(app, config_path, start_hidden=args.minimized)
        return 0

    interactive = all(s is not None and s.isatty() for s in (sys.stdin, sys.stdout))
    if args.plain or not interactive:
        app.run()
    else:
        from . import tui

        tui.run(app)
    return 0


def gui_main() -> int:
    """Entry point of the windowless arty-host-gui launcher."""
    return main(["--gui", *sys.argv[1:]])


if __name__ == "__main__":
    sys.exit(main())
