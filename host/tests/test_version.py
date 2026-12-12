"""The version has one source of truth: the repo-root VERSION file."""

import re
from pathlib import Path

from arty_host import __version__, version

ROOT = Path(__file__).resolve().parents[2]


def test_host_version_comes_from_version_file():
    base = (ROOT / "VERSION").read_text(encoding="ascii").strip()

    assert re.fullmatch(r"\d+\.\d+\.\d+", base), "VERSION must be MAJOR.MINOR.PATCH"
    assert re.fullmatch(re.escape(base) + r"(\+[0-9a-f]+(\.dirty)?)?", __version__)


def test_commit_suffix(tmp_path, monkeypatch):
    (tmp_path / "VERSION").write_text("1.2.3\n", encoding="ascii")
    answers = {"describe": None, "rev-parse": "abc1234", "status": ""}
    monkeypatch.setattr(version, "_git", lambda root, *args: answers[args[0]])

    assert version.get_version(tmp_path) == "1.2.3+abc1234"
    answers["status"] = " M file"
    assert version.get_version(tmp_path) == "1.2.3+abc1234.dirty"
    answers["describe"] = "v1.2.3"
    assert version.get_version(tmp_path) == "1.2.3"
