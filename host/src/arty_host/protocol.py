"""Wire format shared with the firmware. See docs/protocol.md."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from .config import Button, Config

PROTO_VERSION = 2
# Must stay below MAX_LINE in firmware/src/link.cpp.
MAX_LINE_BYTES = 16 * 1024
# `dev` field of the panel's hello; anything else on the port is not ours.
DEVICE_ID = "arty-panel"


def encode(msg: dict[str, Any]) -> bytes:
    return (json.dumps(msg, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def decode(line: bytes | str) -> dict[str, Any] | None:
    """Parse one line from the device. Returns None for boot noise / logs / garbage."""
    if isinstance(line, bytes):
        line = line.decode("utf-8", errors="replace")
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(msg, dict) or not isinstance(msg.get("t"), str):
        return None
    return msg


def is_panel_hello(msg: dict[str, Any]) -> bool:
    """True if msg is a hello from an arty-panel (and not some other JSON-speaking device)."""
    if msg.get("t") != "hello":
        return False
    if "dev" in msg:
        return msg["dev"] == DEVICE_ID
    # Firmware older than the `dev` field: require the full hello shape instead.
    return (
        isinstance(msg.get("fw"), str)
        and isinstance(msg.get("proto"), int)
        and isinstance(msg.get("w"), int)
        and isinstance(msg.get("h"), int)
    )


def hello_query() -> dict[str, Any]:
    return {"t": "hello?"}


def button_id(page_index: int, button_index: int) -> str:
    return f"p{page_index}b{button_index}"


def iter_buttons(cfg: Config):
    """Yield (button_id, Button) for every configured button."""
    for pi, page in enumerate(cfg.pages):
        for bi, btn in enumerate(page.buttons):
            yield button_id(pi, bi), btn


def build_layout(cfg: Config) -> dict[str, Any]:
    return {
        "t": "layout",
        "cols": cfg.grid.cols,
        "rows": cfg.grid.rows,
        "pages": [
            {
                "name": page.name,
                "buttons": [
                    _button_json(button_id(pi, bi), btn) for bi, btn in enumerate(page.buttons)
                ],
            }
            for pi, page in enumerate(cfg.pages)
        ],
    }


def _button_json(bid: str, btn: Button) -> dict[str, Any]:
    return {"id": bid, "label": btn.label, "color": btn.color}


def state(active_ids: list[str]) -> dict[str, Any]:
    return {"t": "state", "active": active_ids}


def toast(text: str) -> dict[str, Any]:
    return {"t": "toast", "text": text}


def time_sync(local_epoch: int | None = None, millis: int = 0) -> dict[str, Any]:
    if local_epoch is None:
        now = datetime.now().astimezone()
        offset = int(now.utcoffset().total_seconds()) if now.utcoffset() else 0
        local_epoch = int(now.timestamp()) + offset
        millis = now.microsecond // 1000
    return {"t": "time", "epoch": local_epoch, "ms": millis}


def timer(
    label: str,
    ms: int,
    running: bool,
    sign: bool = False,
    frac: bool = False,
    color: str | None = None,
) -> dict[str, Any]:
    """ms is elapsed time; with sign, negative means before T-0."""
    msg: dict[str, Any] = {
        "t": "timer",
        "label": label,
        "ms": int(ms),
        "running": running,
        "sign": sign,
        "frac": frac,
    }
    if color is not None:
        msg["color"] = color
    return msg
