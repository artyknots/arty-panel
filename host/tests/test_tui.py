from __future__ import annotations

import asyncio
import logging
from unittest.mock import patch

import pytest

from arty_host.app import App
from arty_host.config import Config
from arty_host.tui import HelpScreen, PanelUI


@pytest.fixture(autouse=True)
def restore_log_levels():
    names = ("", "arty_host.link", "arty_host.obs")
    levels = {n: logging.getLogger(n).level for n in names}
    logging.getLogger().setLevel(logging.INFO)
    yield
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)


def test_keys_drive_the_host():
    host = App(Config())

    async def scenario() -> None:
        ui = PanelUI(host)
        with patch.object(host, "start"), patch.object(host, "start_firmware_build") as build, patch.object(
            host, "start_firmware_upload"
        ) as upload:
            async with ui.run_test() as pilot:
                await pilot.press("b", "u", "m", "r")
                build.assert_called_once()
                upload.assert_called_once()
                assert host.cfg.console.quiet
                assert host.cfg.console.show_retries

                await pilot.press("h")
                assert isinstance(ui.screen, HelpScreen)
                ui._refresh_status()  # must still work behind the help window
                await pilot.press("escape")
                assert not isinstance(ui.screen, HelpScreen)

                logging.getLogger("arty_host.test").warning("hello [not markup]")
                await pilot.pause(0.3)
                lines = [str(line.text) for line in ui.query_one("#log").lines]
                assert any("hello [not markup]" in line for line in lines)
        ui.restore_logging()

    asyncio.run(scenario())


def test_quit_needs_confirmation_during_upload():
    host = App(Config())

    async def scenario() -> None:
        ui = PanelUI(host)
        with patch.object(host, "start"):
            async with ui.run_test() as pilot:
                assert host._upload_lock.acquire(blocking=False)
                await pilot.press("q")
                assert ui.is_running
                await pilot.press("q")
                await pilot.pause()
                assert not ui.is_running
        ui.restore_logging()

    asyncio.run(scenario())
