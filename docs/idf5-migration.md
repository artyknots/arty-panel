# Display driver and the ESP-IDF 5 migration

The firmware builds on pioarduino `55.03.313` (Arduino 3.3.13, ESP-IDF 5.5) and
drives the panel with ESP-IDF's `esp_lcd` RGB driver through bounce buffers.

## Current settings

| Setting | Value | Where |
|---|---|---|
| Pixel clock | 17 MHz (39.5 Hz) | `PANEL_PCLK_HZ` in `firmware/src/panel_timing.h` |
| Porches (front/pulse/back) | H 8/4/43, V 8/4/12 | same file |
| Bounce buffers | 2 × 10 lines of internal SRAM | same file |
| Framebuffer | one, in PSRAM | `firmware/src/panel_rgb_bounce.cpp` |

At 17 MHz with 10-line buffers all features work on the board (graphics demo:
27.4, 68.5, 34.1, 16.1, 43.3, and 41.3 with vsync). 17 MHz with 20 lines
glitched. The vsync figure left out the time between frames; the test now counts
it.

The migration's goal of a stable 42–48 Hz was **not reached**. The old driver ran
at 15 MHz (34.8 Hz).

## Building

From PowerShell or cmd, not Git Bash (pioarduino's tool installer refuses MSys):

```
firmware/.venv/Scripts/pio.exe run -d firmware -t upload
```

- The first build is slow, because `custom_sdkconfig` rebuilds the Arduino
  libraries.
- Change sdkconfig options in `custom_sdkconfig` in `platformio.ini`.
  `sdkconfig.defaults` is generated from it. `display.cpp` fails the build if the
  cache or PSRAM options didn't take effect.
- Run one build or upload at a time. Two at once share the build folder, and one
  fails with `firmware.bin: The process cannot access the file because it is
  being used by another process`.
- The platform tag is pinned. pioarduino's `stable` link points to IDF 6.1.1
  according to its wiki.
- `firmware/huge_app.csv` has to be in the project: builds with
  `custom_sdkconfig` don't look for it in the framework.

## Faster clocks, tried and dropped

The panel stays at 17 MHz (39.5 Hz). Both attempts to go past it failed:

- **20 MHz with 80 MHz PSRAM: unstable.** Test 1 of the graphics demo (LVGL
  objects) was clean, tests 2–6 glitched. Frames per second, in demo order: 26.4,
  65.8, 33.0, 15.7, 49.3, 26.4.
- **24 MHz with 120 MHz PSRAM: did not boot.** No boot log was captured, so the
  cause is unknown. ESP-IDF's
  [supported modes](https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32s3/api-guides/flash_psram_config.html)
  put 120 MHz octal PSRAM with 120 MHz quad flash only, so flash was raised too
  (`board_build.f_flash = 120000000L`, `board_build.f_image = 80000000L`, and
  `SPIRAM_SPEED_120M`, `ESPTOOLPY_FLASHFREQ_120M` and
  `SPIRAM_TIMING_TUNING_POINT_VIA_TEMPERATURE_SENSOR` in `custom_sdkconfig`).

The boot log prints the clock, porches, memory settings and the measured refresh
rate.

## How the driver fits in

`PanelRgbBounce` derives from `lgfx::Panel_FrameBufferBase`, so LovyanGFX, touch,
sprites, LVGL and the graphics demo draw as before, into the framebuffer.

- LovyanGFX keeps the framebuffer byte-swapped, hence
  `data_gpio_nums[i ^ 8] = pin_d<i>`.
- The panel is created from a task on core 0, so its interrupt and the buffer
  copying don't compete with LVGL on core 1.
- `bb_invalidate_cache` stays off: other code writes the framebuffer.
- The signal polarities match what LovyanGFX 1.3.1's `Bus_RGB` put on the wire.
  It ignored its own `pclk_active_neg`, so `pclk_active_neg` is 0.
- Don't trim the porches. Doing so blanked half the screen (tested together with
  an 18 MHz clock, so the cause was not isolated).

## Vsync pacing for the page slide

`display_set_vsync_pacing()` (on only while the tabview scrolls) makes
`flush_cb` start each LVGL refresh at a vsync and write each chunk only after the
scanout has read past it, estimated from the time since the vsync. Frame N then
shows the old page whole, and because a full-page refresh takes less than about
two frames, the writes stay ahead of the scanout in frame N+1. The slide runs at
up to half the refresh rate (about 20 fps), without tearing. When flipped, LVGL
writes against the scan direction, so only the start is aligned. Not yet checked
on hardware.

## Test results

Graphics demo, frames per second, during the migration. "Old driver" is
LovyanGFX's `Bus_RGB`, which has since been removed.

| Build | LVGL objects | Direct, changed | Direct, full clear | Full sprite | Strip sprite |
|---|---|---|---|---|---|
| IDF 5, old driver | 21.0 | 67.3 | 27.5 | 12.3 | 32.1 |
| + memory tuning, old driver | 26.4 | 73.2 | 36.2 | 16.8 | 43.5 |
| Bounce buffers, 15 MHz | 27.1 | 71.8 | 36.4 | 17.8 | 45.3 |
| Bounce buffers, 16 MHz | 27.2 | 70.1 | 34.9 | 19.0 | 44.5 |
| Bounce buffers, 17 MHz | 27.3 | 68.5 | 34.1 | 16.2 | 43.3 |
| Bounce buffers, 18 MHz | 29.0 | 67.3 | 33.3 | 16.1 | 44.2 |

Most of the speed came from the memory tuning: code and constants in PSRAM, and a
64 KB data cache.

At 18 MHz the full clear and full-screen sprite tests flickered and glitched
heavily, while the strip sprite stayed clean. Those two write the most to PSRAM,
which the scanout also reads, so a bandwidth shortage is the likely cause; this
was not measured. 20-line bounce buffers did not help.

## Not tried

- `CONFIG_LCD_RGB_RESTART_IN_VSYNC=n` (it is on in Arduino's configuration). The
  [IDF docs](https://docs.espressif.com/projects/esp-idf/en/v5.3/esp32s3/api-reference/peripherals/lcd/rgb_lcd.html)
  suggest the option for permanent image shift; the
  [FAQ](https://docs.espressif.com/projects/espressif-esp-faq/en/latest/software-framework/peripherals/lcd.html)
  advises against it.
- A 32 KB instruction cache (Arduino uses 16 KB). It takes 16 KB more internal
  SRAM.
- Two framebuffers with a vsync swap, to remove tearing.
- `-O3`. The old GCC 8.4 toolchain crashed with it.
