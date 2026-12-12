"""Terminal help text and console noise control."""

from __future__ import annotations

import logging
import time

from .config import ConsoleConfig

HELP = """\
Commands (type a letter or word, then press Enter):
  b, build    compile the panel firmware without flashing it
  u, upload   compile and flash the panel (the serial link pauses, then reconnects)
  s, status   show panel, OBS and firmware state
  m, quiet    hide/show routine panel and OBS connection messages
  r, retries  show/hide a message for every failed connection attempt
  h, help, ?  show this list
Press Ctrl+C to quit."""

_CONNECTION_LOGGERS = ("arty_host.link", "arty_host.obs")


def is_debug() -> bool:
    return logging.getLogger().isEnabledFor(logging.DEBUG)


def apply_log_levels(cfg: ConsoleConfig) -> None:
    """Apply the quiet setting. Debug logging (-v) overrides it."""
    debug = is_debug()
    level = logging.WARNING if cfg.quiet and not debug else logging.NOTSET
    for name in _CONNECTION_LOGGERS:
        logging.getLogger(name).setLevel(level)


class RetryLog:
    """Log a waiting/error state from a retry loop without repeating it each time."""

    def __init__(self, log: logging.Logger, cfg: ConsoleConfig) -> None:
        self._log = log
        self._cfg = cfg
        self.reset()

    def reset(self) -> None:
        """Forget the last state, so the next report is logged."""
        self._last_text: str | None = None
        self._last_time = 0.0

    def report(self, level: int, msg: str, *args) -> None:
        text = msg % args
        now = time.monotonic()
        reminder = self._cfg.retry_reminder
        if (
            self._cfg.show_retries
            or text != self._last_text
            or (reminder > 0 and now - self._last_time >= reminder)
        ):
            self._log.log(level, text)
            self._last_text = text
            self._last_time = now
