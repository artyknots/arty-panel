// Minimal LVGL 8.3 config: only overrides. lv_conf_internal.h fills in defaults
// for everything not defined here.
// LVGL checks for this exact guard name to confirm lv_conf.h was included.
#ifndef LV_CONF_H
#define LV_CONF_H

#define LV_COLOR_DEPTH 16
// Render in the framebuffer's byte order, so flushing is a plain copy. flush_cb
// in display.cpp must hand the pixels over as swap565_t to match.
#define LV_COLOR_16_SWAP 1

// Run LVGL's hot drawing routines from internal RAM, not through the flash cache.
#include <esp_attr.h>
#define LV_ATTRIBUTE_FAST_MEM IRAM_ATTR

// Use the system heap (large allocations land in PSRAM automatically).
#define LV_MEM_CUSTOM 1

#define LV_TICK_CUSTOM 1
#define LV_TICK_CUSTOM_INCLUDE "Arduino.h"
#define LV_TICK_CUSTOM_SYS_TIME_EXPR (millis())

// Changed areas LVGL tracks between redraws. Past this it repaints the whole
// screen (the default is 32), which takes longer than a panel refresh.
#define LV_INV_BUF_SIZE 128

#define LV_DISP_DEF_REFR_PERIOD 16
#define LV_INDEV_DEF_READ_PERIOD 16

// Inter Tight, generated into src/assets by tools/gen_assets.py.
#define LV_FONT_MONTSERRAT_14 0
#define LV_FONT_CUSTOM_DECLARE \
  LV_FONT_DECLARE(font_inter_14) \
  LV_FONT_DECLARE(font_inter_20) \
  LV_FONT_DECLARE(font_inter_28)
#define LV_FONT_DEFAULT &font_inter_20

#define LV_THEME_DEFAULT_DARK 1
// No theme animations; see the note in ui.cpp.
#define LV_THEME_DEFAULT_GROW 0
#define LV_THEME_DEFAULT_TRANSITION_TIME 0
#define LV_USE_LOG 0

#endif  // LV_CONF_H
