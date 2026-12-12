"""Full-screen terminal interface: live status, log pane and single-key commands."""

from __future__ import annotations

import logging
import queue

from rich.text import Text
from textual.app import App as TextualApp
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Footer, Header, RichLog, Static

from . import __version__
from .app import App

log = logging.getLogger(__name__)

HELP = """\
[b]b[/b]  Build    compile the panel firmware without flashing it
[b]u[/b]  Upload   compile and flash the panel (the serial link
            pauses, then reconnects)
[b]m[/b]  Quiet    hide/show routine panel and OBS connection
            messages; warnings are always shown
[b]r[/b]  Retries  show/hide a message for every failed
            connection attempt
[b]c[/b]  Clear    empty the log
[b]h[/b]  Help     this window
[b]q[/b]  Quit

Press Esc to close."""

_LEVEL_STYLES = {logging.WARNING: "yellow", logging.ERROR: "red", logging.CRITICAL: "bold red"}


class _QueueHandler(logging.Handler):
    """Collect records from any thread; the UI thread drains them on a timer."""

    def __init__(self) -> None:
        super().__init__()
        self.records: queue.SimpleQueue[logging.LogRecord] = queue.SimpleQueue()

    def emit(self, record: logging.LogRecord) -> None:
        self.records.put(record)


class HelpScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape,h,q", "dismiss", "Close")]
    CSS = """
    HelpScreen { align: center middle; }
    #help { width: 64; height: auto; border: round $accent; background: $surface; padding: 1 2; }
    """

    def compose(self) -> ComposeResult:
        yield Static(HELP, id="help")


class PanelUI(TextualApp[None]):
    TITLE = "arty-host"
    SUB_TITLE = f"v{__version__}"
    CSS = """
    #status { height: auto; border: round $accent; padding: 0 1; }
    #log { border: round $panel; padding: 0 1; }
    """
    BINDINGS = [
        Binding("b", "build", "Build"),
        Binding("u", "upload", "Upload"),
        Binding("m", "quiet", "Quiet"),
        Binding("r", "retries", "Retries"),
        Binding("c", "clear", "Clear"),
        Binding("h,question_mark", "help", "Help"),
        Binding("q", "request_quit", "Quit"),
        Binding("ctrl+c", "request_quit", "Quit", show=False, priority=True),
    ]

    def __init__(self, host: App) -> None:
        super().__init__()
        self.host = host
        self._handler = _QueueHandler()
        self._saved_handlers: list[logging.Handler] = []
        self._quit_confirmed = False

    def compose(self) -> ComposeResult:
        yield Header()
        with Vertical():
            yield Static(id="status", markup=False)
            yield RichLog(id="log", wrap=True, max_lines=2000, min_width=20)
        yield Footer()

    def on_mount(self) -> None:
        # Anything written straight to the terminal would corrupt the screen,
        # so log records go to the log pane for as long as the UI is up.
        root = logging.getLogger()
        self._saved_handlers = root.handlers[:]
        formatter = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S")
        self._handler.setFormatter(formatter)
        root.handlers = [self._handler]

        self.query_one("#status").border_title = "Status"
        self.query_one("#log").border_title = "Log"
        self.host.start()
        log.info("arty-host running; press h for help")
        self._refresh_status()
        self.set_interval(0.1, self._drain_log)
        self.set_interval(0.5, self._refresh_status)
        self.set_interval(30.0, self.host.sync_time)

    def restore_logging(self) -> None:
        if self._saved_handlers:
            logging.getLogger().handlers = self._saved_handlers
            self._saved_handlers = []

    def _drain_log(self) -> None:
        pane = self.query_one("#log", RichLog)
        while not self._handler.records.empty():
            record = self._handler.records.get()
            style = _LEVEL_STYLES.get(record.levelno, "")
            pane.write(Text(self._handler.format(record), style=style))

    def _refresh_status(self) -> None:
        # The help window covers the main screen, so look the widget up there.
        self.screen_stack[0].query_one("#status", Static).update(self.host.status_text())

    def action_build(self) -> None:
        self.host.start_firmware_build()

    def action_upload(self) -> None:
        self.host.start_firmware_upload()

    def action_quiet(self) -> None:
        self.notify(self.host.toggle_quiet())
        self._refresh_status()

    def action_retries(self) -> None:
        self.notify(self.host.toggle_retries())
        self._refresh_status()

    def action_clear(self) -> None:
        self.query_one("#log", RichLog).clear()

    def action_help(self) -> None:
        if not isinstance(self.screen, HelpScreen):
            self.push_screen(HelpScreen())

    def action_request_quit(self) -> None:
        # Quitting mid-flash kills PlatformIO's caller and can leave the panel blank.
        if self.host.firmware_busy and not self._quit_confirmed:
            self._quit_confirmed = True
            self.notify("Firmware build/upload is running. Press again to quit.", severity="warning")
            return
        self.exit()


def run(host: App) -> None:
    ui = PanelUI(host)
    try:
        ui.run()
    finally:
        ui.restore_logging()
        log.info("Shutting down...")
        host.stop()
