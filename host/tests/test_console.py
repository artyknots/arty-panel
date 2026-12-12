from __future__ import annotations

import logging
from unittest.mock import patch

import pytest

from arty_host import console
from arty_host.app import App
from arty_host.config import Config, ConsoleConfig


@pytest.fixture(autouse=True)
def restore_log_levels():
    names = ("arty_host.link", "arty_host.obs")
    levels = {n: logging.getLogger(n).level for n in names}
    yield
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)


def _report_at(retry_log: console.RetryLog, *times: float) -> None:
    for t in times:
        with patch("arty_host.console.time.monotonic", return_value=t):
            retry_log.report(logging.INFO, "not reachable (%s)", "refused")


@pytest.mark.parametrize(
    "cfg, expected",
    [
        (ConsoleConfig(), 1),
        (ConsoleConfig(show_retries=True), 4),
        (ConsoleConfig(retry_reminder=60), 2),
    ],
)
def test_retry_log_repeats(caplog, cfg: ConsoleConfig, expected: int):
    caplog.set_level(logging.INFO)
    _report_at(console.RetryLog(logging.getLogger("test.retry"), cfg), 100, 105, 110, 161)
    assert len(caplog.records) == expected


def test_retry_log_reset_logs_again(caplog):
    caplog.set_level(logging.INFO)
    retry_log = console.RetryLog(logging.getLogger("test.retry"), ConsoleConfig())
    _report_at(retry_log, 1)
    retry_log.reset()
    _report_at(retry_log, 2)
    assert len(caplog.records) == 2


def test_console_toggles(caplog, capsys):
    caplog.set_level(logging.INFO)
    app = App(Config())

    app._handle_console_command("m\n")
    assert app.cfg.console.quiet
    assert not logging.getLogger("arty_host.obs").isEnabledFor(logging.INFO)
    assert logging.getLogger("arty_host.obs").isEnabledFor(logging.WARNING)

    app._handle_console_command("quiet\n")
    assert logging.getLogger("arty_host.obs").isEnabledFor(logging.INFO)

    app._handle_console_command("r\n")
    assert app.cfg.console.show_retries


def test_console_help_and_status(capsys):
    app = App(Config())

    app._handle_console_command("h\n")
    assert "compile and flash" in capsys.readouterr().out

    app._handle_console_command("s\n")
    out = capsys.readouterr().out
    assert "Panel:    not connected" in out
    assert "OBS:      not connected" in out
