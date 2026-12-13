# arty-panel

A Stream Deck–style touch panel built on the **Elecrow CrowPanel ESP32 Display 5.0" (SKU DIS07050H), board V3.0**:
an ESP32-S3 (N4R8) with an 800×480 capacitive touchscreen.

**V1 features:** OBS scene switching (the current scene is highlighted) and a soundboard
that plays sounds on the PC.

## How it works

```
┌──────────────────────┐   USB serial (CH340)   ┌────────────────────────────┐
│ CrowPanel 5"         │  newline-JSON 115200   │ arty-host (Python, on PC)  │
│ firmware/            │ ◀────────────────────▶ │ host/                      │
│ LVGL button grid     │  layout / state / ping │  ├─ obs-websocket v5 ─▶ OBS│
│ sends "press" events │  hello / press / pong  │  └─ sounddevice ─▶ speakers│
└──────────────────────┘                        └────────────────────────────┘
```

- The **panel only displays buttons**. It draws whatever layout the host sends and
  reports which button was tapped. All configuration is in `host/config.yaml`, so
  changing buttons never needs a reflash.
- The **host agent** runs on the PC that the panel is plugged into and that runs OBS.
  It has to run there: the sounds have to play on that PC, and the USB cable plugs
  into it.
- Wire format: [docs/protocol.md](docs/protocol.md).

### What about the homelab Docker box?

V1 doesn't use it. Over USB, everything goes through the PC. Possible later uses:
a web UI for editing the deck, a WiFi transport (the panel connects to a hub
container, and the hub relays to a small agent on the PC), or Home Assistant
buttons. The protocol is plain JSON lines, so it can be carried over a WebSocket
later without changing its messages.

## Repo layout

```
firmware/   PlatformIO project (Arduino on ESP-IDF 5 + LovyanGFX + LVGL 8.3 + ArduinoJson)
host/       Python agent (pyserial, websocket-client, sounddevice)
docs/       Protocol spec, display driver notes
```

## Getting started

### 1. Flash the firmware

[PlatformIO](https://platformio.org/) is installed in a virtual environment inside the
repo, at `firmware/.venv`. It is not on `PATH`, so call it by that path. On a fresh
clone, create it first:

```sh
cd firmware
python -m venv .venv
.venv\Scripts\pip install platformio
```

Then, from `firmware/`, in PowerShell or cmd (not Git Bash, which the toolchain
installer refuses). The first build downloads the toolchain and rebuilds the Arduino
libraries, so it takes several minutes:

```sh
.venv\Scripts\pio run -t upload        # board on USB; hold BOOT while tapping RESET if upload can't connect
.venv\Scripts\pio device monitor       # optional: you'll see {"t":"hello",...} every 2s
```

The screen should show **"Waiting for host..."** with a red "No host" dot.

> **Board notes:** the panel pins (`firmware/src/display.cpp`) and porches
> (`firmware/src/panel_timing.h`) come from
> [Elecrow's 5.0" repo](https://github.com/Elecrow-RD/CrowPanel-5.0-HMI-ESP32-Display-800x480).
> For the pixel clock and display driver, see
> [docs/idf5-migration.md](docs/idf5-migration.md).
> V3.0 boards reset the touch controller through a PCA9557 IO expander
> (`CROWPANEL_V3_TOUCH_RESET`, on by default). The USB-C port labelled UART0 is the
> CH340 bridge we talk over. IO38 on the GPIO_D header is left free.

### Fonts and your own wordmark

The converted fonts are already in the repo, so building needs nothing extra. To
regenerate them, download
[Inter Tight](https://fonts.google.com/specimen/Inter+Tight) into `fonts/`
(git-ignored) and run `python firmware/tools/gen_assets.py`. That needs `npx`
and one earlier build.

The status bar says `arty-panel`. To show your own name, which also needs
`InterTight-Black.ttf`:

```sh
python firmware/tools/gen_assets.py --brand yourname
```

This writes `firmware/src/brand/`, which git ignores, so it stays on your machine.
Delete the folder to go back. `--logo mark.png` also converts a logo there (needs
Pillow), though the UI doesn't draw it yet.

### Graphics demo

The panel's settings screen (gear icon) has a **Graphics demo** button. It draws the
same 64 moving squares five ways (LVGL objects, directly into the framebuffer with
and without a full clear, through a full-screen sprite, and through a strip sprite),
five seconds each, then shows frames per second and frame times. Tap to stop early.

### 2. Run the host agent

Requires Python 3.10+.

```sh
cd host
python -m venv .venv
.venv\Scripts\activate          # Windows (source .venv/bin/activate elsewhere)
pip install -e .[dev]
copy config.example.yaml config.yaml
arty-host --list-ports           # check the panel shows up (VID 1A86 = CH340)
arty-host -c config.yaml
```

In a terminal this opens a full-screen dashboard with live panel, OBS and firmware
status above a scrolling log. Press a key (no Enter needed):

| Key | Does |
|---|---|
| `b` | Compile the panel firmware without flashing it |
| `u` | Compile and flash the panel (the serial link pauses, then reconnects) |
| `m` | Hide/show routine panel and OBS connection messages |
| `r` | Show/hide a message for every failed connection attempt |
| `c` | Clear the log |
| `h`, `?` | Help |
| `q`, `Ctrl+C` | Quit |

`arty-host --plain` keeps the ordinary scrolling output, where you type a command
(`build`, `upload`, `status`, `quiet`, `retries`, `help`) and press Enter. It is
also used automatically when the output isn't a terminal.

#### Desktop app

`arty-host-gui` (or `arty-host --gui`) opens a small window instead: panel, OBS
and firmware status, Build/Upload buttons, a **Start with Windows** checkbox, and
three tabs:

- **Mission time**: a name and the clock time of T-0, to the millisecond. The
  panel counts `T-` up to it and `T+` after it. Add a date for countdowns over
  several days (shown as `T-3d 04:00:00` by default). **Show milliseconds**
  controls fractional seconds. If unset, time-only and temporary countdowns
  show milliseconds, while dated countdowns do not.
  You also choose whether the panel shows this or OBS stream/recording time.
- **Soundboard**: play and stop sounds, add, edit, remove and reorder them, and
  pick the output device and master volume. Changes redraw the panel at once, and
  a playing sound is highlighted there. It edits the first page that has a sound
  button (or a page named "Sounds"). **Edit…** sets each sound's playback: what a
  press does while it is already playing.
- **Log**.

What you change in the window is saved to `config.settings.json` beside
`config.yaml` and overrides it. `config.yaml` is never rewritten; delete the
settings file to go back to it.

 Closing the window hides it to the tray icon (its top-left key is green
while the panel is connected); right-click the icon to quit. Started with
Windows, it runs hidden in the tray. Launching it again while it runs brings up
the open window instead of starting a second copy. With no `-c`, it uses
`host/config.yaml` from wherever it is launched.

#### Port check

The host only keeps a serial port whose device answers `hello?` with an
arty-panel `hello` within 4 s. Anything else (another CH340/CP210x/ESP32 board, a
silent device) is closed straight away and left alone for 10 s, so with
`serial.port: auto` and several such devices plugged in it finds the panel on its
own. See [docs/protocol.md](docs/protocol.md#port-check).

An unchanged connection error (OBS not running, panel unplugged) is logged once.
To change that, or to start in quiet mode, set the `console` section of
`config.yaml`.

### 3. Configure OBS

In OBS, open **Tools → WebSocket Server Settings**, enable the server (default port
4455), and put the password in `config.yaml` or the `ARTY_OBS_PASSWORD` environment
variable. The scene names in `config.yaml` must match your OBS scenes exactly.

### Mission time

It can also be set in `config.yaml`. Quote the time:

```yaml
mission_timer:
  label: LAUNCH
  time: "18:30:00.000"
  date: 2026-12-24   # optional
```

Without a date, T-0 is today, or tomorrow if that time is more than 12 hours ago.
Two button actions change it temporarily: `timer.set` (`seconds`, `label`,
`count_down: true` to put T-0 that far ahead) and `timer.reset` to go back.

### 4. Sounds

Put `.wav`/`.ogg`/`.flac`/`.mp3` files in `host/sounds/` (git-ignored) and point
buttons at them. Sounds go to the default output device, or set `audio.device` to
a device name (see `arty-host --list-audio-devices`). To make the soundboard
audible on stream and on Discord without capturing all desktop audio, set it to a
virtual cable such as VB-Cable and add that cable as an OBS audio source.

A sound action takes an optional `mode` for a press while the sound is playing:
`overlap` (default, another copy on top), `restart` (start again), `stop` (stop
it), or `loop` (repeats until pressed again). `sound.stop` stops everything,
loops included. "The same sound" means the same file, so two buttons sharing a
file also share playback.

## Development

```sh
cd host
pytest
arty-host -v           # debug logging, including raw device output
```

## Versioning

The project version is in the repo-root [`VERSION`](VERSION) file (SemVer,
`MAJOR.MINOR.PATCH`). It is the only place to bump by hand:

- **Firmware** reads it at build time (`firmware/tools/fw_version.py`) and shows it on
  the settings screen as "Firmware X.Y.Z". The panel only changes after an upload.
- **Host** reads it at startup and shows it in the window header, the dashboard and
  `arty-host --version`. Restart a running host to see a new number.

Both add the commit to untagged builds, e.g. `0.5.0+6adc9bb`, with `.dirty` when
there are uncommitted changes.

To cut a release: bump `VERSION` (minor for a feature, patch for a fix), commit, then
tag it `vX.Y.Z` (the commit suffix is dropped for a tagged commit).

## Roadmap ideas

- Fill the Scenes page automatically from OBS's scene list
- More OBS actions: mute/unmute, start/stop recording and streaming, toggle a source
- Button icons (sent as LVGL image data or stored on the panel's flash)
- Hot-reload `config.yaml`
- Start the host agent automatically (Windows Task Scheduler / tray app)
- WiFi transport through the homelab

## License

[MIT](LICENSE). The converted fonts are under the SIL Open Font License; see
[THIRD_PARTY.md](THIRD_PARTY.md) for those and for the libraries the build uses.
