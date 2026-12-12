"""The host version, read from the repo-root VERSION file.

Same format as the firmware (firmware/tools/fw_version.py): a build tagged vX.Y.Z
reports "X.Y.Z", any other commit "X.Y.Z+sha", with ".dirty" for uncommitted changes.
"""

from __future__ import annotations

import subprocess
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, timeout=10,
            # The GUI runs under pythonw: don't flash a console window.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def get_version(root: Path = ROOT) -> str:
    try:
        base = (root / "VERSION").read_text(encoding="ascii").strip()
    except OSError:  # installed outside a checkout
        try:
            return metadata.version("arty-host")
        except metadata.PackageNotFoundError:
            return "unknown"
    if _git(root, "describe", "--tags", "--exact-match") == f"v{base}":
        return base
    sha = _git(root, "rev-parse", "--short", "HEAD")
    if not sha:
        return base
    dirty = ".dirty" if _git(root, "status", "--porcelain") else ""
    return f"{base}+{sha}{dirty}"
