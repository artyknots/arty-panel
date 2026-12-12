# Third-party material

The code in this repository is under the [MIT license](LICENSE), with the
exceptions and dependencies below.

## Included in the repository

| What | Where | License |
|---|---|---|
| Inter Tight, converted to LVGL bitmaps | `firmware/src/assets/font_inter_*.c` | [SIL OFL 1.1](firmware/src/assets/OFL.txt) |
| Font Awesome Free 5 gear glyph | same files | [SIL OFL 1.1](firmware/src/assets/OFL.txt) |

## Downloaded when you build or install

These are not part of this repository and keep their own licenses.

**Firmware** (fetched by PlatformIO)

| Library | License |
|---|---|
| [LVGL](https://github.com/lvgl/lvgl) | MIT |
| [LovyanGFX](https://github.com/lovyan03/LovyanGFX) | FreeBSD (BSD-2-Clause) |
| [ArduinoJson](https://github.com/bblanchon/ArduinoJson) | MIT |
| [Arduino core for ESP32](https://github.com/espressif/arduino-esp32) | LGPL-2.1-or-later |
| [ESP-IDF](https://github.com/espressif/esp-idf) | Apache-2.0 |

**Host** (installed by pip, direct dependencies)

| Package | License |
|---|---|
| pyserial | BSD-3-Clause |
| websocket-client | Apache-2.0 |
| sounddevice | MIT |
| soundfile | BSD-3-Clause |
| numpy | BSD-3-Clause |
| pydantic | MIT |
| PyYAML | MIT |
| textual | MIT |
| pystray | LGPL-3.0 |
| Pillow | MIT-CMU |

If you distribute built binaries (a firmware image or a bundled executable) and
not just this source, those licenses apply to what you ship, including the LGPL
terms of the Arduino core and pystray.

## Hardware reference

The pin map, porch timings and touch reset sequence follow
[Elecrow's CrowPanel 5.0" repository](https://github.com/Elecrow-RD/CrowPanel-5.0-HMI-ESP32-Display-800x480).

Elecrow, CrowPanel, Stream Deck and OBS are names of their respective owners.
This project is not affiliated with or endorsed by any of them.
