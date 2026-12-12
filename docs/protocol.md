# Panel ⇄ host protocol (v2)

Transport: USB serial (CH340 → ESP32-S3 UART0), **115200 8N1**, DTR/RTS released.

Framing: one JSON object per line, UTF-8, terminated by `\n`. Every message has a
string field `t` (type). Lines that don't start with `{` or don't parse are
ignored by both sides. That covers ESP32 ROM boot output and stray logs.

Max line length: **16 KiB** (firmware `MAX_LINE`, host `MAX_LINE_BYTES`).

## Panel → host

| `t`     | Fields                                   | When |
|---------|------------------------------------------|------|
| `hello` | `dev` (str, always `arty-panel`), `fw` (str, firmware version: `0.1.0`, or `0.1.0+6adc9bb` for untagged builds), `proto` (int), `w`, `h` (px) | At boot, then every 2 s until a `layout` arrives, and in reply to `hello?` |
| `press` | `id` (str): the button id from `layout`  | A button is tapped |
| `pong`  | —                                        | Reply to `ping` |

## Host → panel

| `t`      | Fields | Effect |
|----------|--------|--------|
| `layout` | `cols`, `rows`, `pages: [{name, buttons: [{id, label, color:"#rrggbb"}]}]` | Replaces the whole UI. One page hides the tab bar. |
| `state`  | `active: [id, ...]` | Buttons in the list get the "active" outline (the current OBS scene, sounds that are playing); all others are cleared. |
| `toast`  | `text` | Shows a 2.5 s message overlay. |
| `time`   | `epoch` (int), `ms` (int, 0–999) | Syncs current local wall-clock time (local Unix seconds = UTC + TZ offset) and the fraction of that second. |
| `timer`  | `label` (str), `ms` (int64), `running` (bool), `sign` (bool), `frac` (bool), `color` (str, optional `#rrggbb`) | Sets the mission timer. `ms` is the elapsed time when sent, negative before T-0; the panel adds its own elapsed time while `running`. `sign` shows `T-`/`T+` and turns the timer red from T-0. `frac` shows milliseconds; without it, `T-`/`T+` times of 24 h or more show days. |
| `ping`   | — | Keep-alive. The host sends one every 2 s; the panel shows "No host" after 5 s of silence. |
| `hello?` | — | Asks the panel to send `hello` again. |

## Port check

The host never keeps a serial port on trust. After opening one it sends
`hello?` (again each second) and waits up to 4 s for a `hello` with
`dev: "arty-panel"`. Any other answer, or none, and it closes the port at once
and leaves it alone for 10 s, then moves on to the next candidate. Firmware
from before the `dev` field is accepted if its `hello` has `fw`, `proto`, `w`
and `h`.

## Design notes

- **The panel holds no state.** Button actions live only on the host. The panel
  only knows ids, labels and colours, so changing the deck never needs a reflash.
- Button ids are positional (`p<page>b<button>`). If the panel sends an id the
  host doesn't recognise, the host pushes the layout again.
- Bump `proto` on both sides when a change breaks compatibility.
