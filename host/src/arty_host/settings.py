"""Settings changed from the host UI, saved beside config.yaml.

config.yaml is edited by hand and never rewritten. Anything set here overrides it;
a field left as None follows config.yaml.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from .config import Button, MissionTimerConfig, SoundAction

log = logging.getLogger(__name__)


class Settings(BaseModel):
    quiet: bool | None = None
    show_retries: bool | None = None
    volume: float | None = Field(None, ge=0.0, le=1.0)
    device: str | None = None  # "" = system default output
    mission_timer: MissionTimerConfig | None = None
    sounds: list[Button] | None = None
    window: str | None = None  # Tk geometry of the desktop window

    @field_validator("sounds")
    @classmethod
    def _only_sounds(cls, v: list[Button] | None) -> list[Button] | None:
        if v is not None and not all(isinstance(b.action, SoundAction) for b in v):
            raise ValueError("sounds may only hold sound buttons")
        return v


def settings_path(config_path: Path) -> Path:
    return config_path.with_suffix(".settings.json")


def load_settings(path: Path) -> Settings:
    """Read saved settings; an unreadable file is set aside rather than overwritten."""
    try:
        return Settings.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    except (OSError, ValueError) as e:
        backup = path.with_name(path.name + ".bad")
        log.error("Ignoring saved settings in %s (kept as %s): %s", path, backup.name, e)
        try:
            os.replace(path, backup)
        except OSError:
            pass
        return Settings()


def save_settings(path: Path, settings: Settings) -> None:
    # Write then rename, so a crash mid-write can't leave half a file.
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(settings.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        log.error("Could not save settings to %s: %s", path, e)
