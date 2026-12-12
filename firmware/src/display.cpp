// Panel + touch driver for the CrowPanel ESP32 Display 5.0" (SKU DIS07050H), board V3.0.
//
// Pin map and timings from Elecrow's 5.0" repo (readme, "Pin definition"):
// https://github.com/Elecrow-RD/CrowPanel-5.0-HMI-ESP32-Display-800x480

#define LGFX_USE_V1
#include "display.h"

#include <Arduino.h>
#include <LovyanGFX.hpp>
#include <Preferences.h>
#include <Wire.h>
#include <sdkconfig.h>
#include <esp_idf_version.h>
#include <esp_memory_utils.h>  // esp_ptr_internal
#include <esp_rom_sys.h>       // esp_rom_delay_us
#include <esp_timer.h>
#include <hal/cache_hal.h>
#include <hal/cache_ll.h>
#include <lvgl.h>

#include "display_gfx.h"
#include "panel_rgb_bounce.h"
#include "panel_timing.h"

// The scanout is fed from the framebuffer in PSRAM, so anything slower than octal
// 80 MHz starves it. Fail the build rather than fall back quietly.
#if !defined(CONFIG_SPIRAM_MODE_OCT) || !defined(CONFIG_SPIRAM_SPEED_80M)
#error "PSRAM must be octal 80 MHz: check board_build.arduino.memory_type = qio_opi"
#endif
// custom_sdkconfig can be overridden by Arduino's defaults without any warning.
#if !defined(CONFIG_SPIRAM_XIP_FROM_PSRAM) || CONFIG_ESP32S3_DATA_CACHE_LINE_SIZE != 64 || \
    CONFIG_ESP32S3_DATA_CACHE_SIZE != 0x10000
#error "Expected XIP from PSRAM and a 64 KB data cache with 64 B lines: check custom_sdkconfig"
#endif

// Touch I2C bus (shared with the PCA9557 IO expander on V3.0 boards).
static constexpr int PIN_TOUCH_SDA = 19;
static constexpr int PIN_TOUCH_SCL = 20;
static constexpr int PIN_BACKLIGHT = 2;

// V3.0 boards reset the GT911 through a PCA9557 expander (addr 0x18, IC1 next to
// the touch FPC). Elecrow added this in V3.0 "to prevent touch failures".
#ifndef CROWPANEL_V3_TOUCH_RESET
#define CROWPANEL_V3_TOUCH_RESET 1
#endif

// RGB565 data lines B0..B4, G0..G5, R0..R4, then the sync signals.
static constexpr int PIN_DATA[16] = {8, 3, 46, 9, 1, 5, 6, 7, 15, 16, 4, 45, 48, 47, 21, 14};
static constexpr int PIN_DE = 40;
static constexpr int PIN_VSYNC = 41;
static constexpr int PIN_HSYNC = 39;
static constexpr int PIN_PCLK = 0;

static RgbPins rgb_pins() {
  RgbPins pins = {};
  for (int i = 0; i < 16; ++i) pins.data[i] = PIN_DATA[i];
  pins.de = PIN_DE;
  pins.vsync = PIN_VSYNC;
  pins.hsync = PIN_HSYNC;
  pins.pclk = PIN_PCLK;
  return pins;
}

class LGFX : public lgfx::LGFX_Device {
 public:
  PanelRgbBounce panel{rgb_pins()};
  lgfx::Light_PWM light;
  lgfx::Touch_GT911 touch;

  LGFX() {
    {
      auto cfg = panel.config();
      cfg.memory_width = cfg.panel_width = SCREEN_W;
      cfg.memory_height = cfg.panel_height = SCREEN_H;
      cfg.offset_x = 0;
      cfg.offset_y = 0;
      panel.config(cfg);
    }
    {
      auto cfg = light.config();
      cfg.pin_bl = PIN_BACKLIGHT;
      light.config(cfg);
    }
    panel.light(&light);
    {
      auto cfg = touch.config();
      cfg.x_min = 0;
      cfg.x_max = SCREEN_W - 1;
      cfg.y_min = 0;
      cfg.y_max = SCREEN_H - 1;
      cfg.pin_int = -1;
      cfg.pin_rst = -1;
      cfg.bus_shared = false;
      cfg.offset_rotation = 0;
      cfg.i2c_port = 1;  // I2C_NUM_1; the enum isn't visible via LovyanGFX 1.3+ headers
      cfg.pin_sda = PIN_TOUCH_SDA;
      cfg.pin_scl = PIN_TOUCH_SCL;
      cfg.freq = 400000;
      // GT911 latches its address from INT at reset: INT low -> 0x5D, high -> 0x14.
      // touch_reset_v3() holds INT low, so 0x5D.
      cfg.i2c_addr = 0x5D;
      touch.config(cfg);
      panel.setTouch(&touch);
    }
    setPanel(&panel);
  }
};

static LGFX lcd;
static Preferences s_prefs;
static bool s_flipped = false;
static uint8_t s_brightness = 255;

static lv_disp_draw_buf_t s_draw_buf;
static lv_disp_drv_t s_disp_drv;
static lv_indev_drv_t s_indev_drv;

// Vsync pacing. There is one framebuffer, so a refresh is tear-free only if the
// scanout shows each line either all old or all new in every frame. With pacing on,
// a refresh starts at a vsync (frame N) and each chunk is written only after the
// scanout has read past it, so frame N shows the old picture whole. Writing then
// stays ahead of the scanout in frame N+1 as long as a refresh takes less than
// about two frames, which a full page does.
static bool s_vsync_pacing = false;
static bool s_refresh_start = true;
static uint32_t s_paced_frame = 0;

static constexpr int64_t LINE_NS = static_cast<int64_t>(PANEL_H_TOTAL) * 1000000000LL / PANEL_PCLK_HZ;
static constexpr int BLANK_LINES = PANEL_VSYNC_PULSE + PANEL_VSYNC_BACK + PANEL_VSYNC_FRONT;

// Waits until the scanout of the current frame has read past framebuffer line y.
// It counts the whole vertical blanking after the vsync and gives no credit for
// the bounce buffers reading ahead, so it errs late.
static void wait_scanout_past(int y) {
  for (;;) {
    int64_t at_us;
    if (panel_vsync_info(&at_us) != s_paced_frame) return;  // next frame already
    const int64_t line = (esp_timer_get_time() - at_us) * 1000 / LINE_NS - BLANK_LINES;
    if (line > y) return;
    esp_rom_delay_us(100);
  }
}

static void pace_chunk(lv_disp_drv_t* drv, const lv_area_t* area) {
  const bool start = s_refresh_start;
  s_refresh_start = lv_disp_flush_is_last(drv);
  if (!s_vsync_pacing) return;

  if (start) {
    panel_wait_vsync(100);  // a stopped panel must not hang LVGL
    int64_t at_us;
    s_paced_frame = panel_vsync_info(&at_us);
  }
  // Flipped, LVGL's top rows land at the bottom of the framebuffer and are written
  // first, against the scan direction: waiting would only lose time, so a flipped
  // panel gets the aligned start and nothing more.
  if (!s_flipped) wait_scanout_past(area->y2);
}

static void flush_cb(lv_disp_drv_t* drv, const lv_area_t* area, lv_color_t* px) {
  const uint32_t w = area->x2 - area->x1 + 1;
  const uint32_t h = area->y2 - area->y1 + 1;
  pace_chunk(drv, area);
  lcd.waitDMA();
  lcd.pushImageDMA(area->x1, area->y1, w, h, reinterpret_cast<lgfx::swap565_t*>(&px->full));
  lv_disp_flush_ready(drv);
}

static void touch_cb(lv_indev_drv_t*, lv_indev_data_t* data) {
  uint16_t x, y;
  if (lcd.getTouch(&x, &y)) {
    data->state = LV_INDEV_STATE_PR;
    data->point.x = x;
    data->point.y = y;
  } else {
    data->state = LV_INDEV_STATE_REL;
  }
}

#if CROWPANEL_V3_TOUCH_RESET
static void pca9557_write(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(0x18);
  Wire.write(reg);
  Wire.write(val);
  Wire.endTransmission();
}

// Mirrors Elecrow's V3.0 sequence (PCA9557 lib: reset, all outputs, IO0/IO1 low,
// 20 ms, IO0 high, 100 ms, IO1 input) using raw register writes.
static void touch_reset_v3() {
  Wire.begin(PIN_TOUCH_SDA, PIN_TOUCH_SCL);
  pca9557_write(0x03, 0x00);  // all expander pins = outputs
  pca9557_write(0x01, 0x00);  // IO0 (touch RST) low, IO1 (touch INT) low -> addr strap
  delay(20);
  pca9557_write(0x01, 0x01);  // release reset
  delay(100);
  pca9557_write(0x03, 0x02);  // IO1 back to input
  Wire.end();
}
#endif

void display_init() {
#if CROWPANEL_V3_TOUCH_RESET
  touch_reset_v3();
#endif

  s_prefs.begin("arty-disp", false);
  s_flipped = s_prefs.getBool("flipped", false);
  s_brightness = s_prefs.getUChar("bright", 255);

  lcd.begin();
  lcd.setRotation(s_flipped ? 2 : 0);
  lcd.setBrightness(s_brightness);
  lcd.fillScreen(0x000000u);  // the UI's canvas, so boot goes straight to it

  lv_init();

  // Draw buffer in internal SRAM, so rendering doesn't compete with the scanout
  // for PSRAM. Only one: flush_cb copies synchronously, so a second buffer would
  // never be drawn into while the first is being sent.
  auto alloc_buf = [](size_t px, uint32_t caps) {
    return static_cast<lv_color_t*>(heap_caps_malloc(px * sizeof(lv_color_t), caps));
  };
  size_t buf_px = SCREEN_W * 40;
  lv_color_t* buf = alloc_buf(buf_px, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  if (!buf) {
    buf_px = SCREEN_W * 20;
    buf = alloc_buf(buf_px, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  }
  if (!buf) buf = alloc_buf(buf_px, MALLOC_CAP_SPIRAM);
  lv_disp_draw_buf_init(&s_draw_buf, buf, nullptr, buf_px);

  lv_disp_drv_init(&s_disp_drv);
  s_disp_drv.hor_res = SCREEN_W;
  s_disp_drv.ver_res = SCREEN_H;
  s_disp_drv.flush_cb = flush_cb;
  s_disp_drv.draw_buf = &s_draw_buf;
  lv_disp_drv_register(&s_disp_drv);

  lv_indev_drv_init(&s_indev_drv);
  s_indev_drv.type = LV_INDEV_TYPE_POINTER;
  s_indev_drv.read_cb = touch_cb;
  lv_indev_drv_register(&s_indev_drv);
}

void display_log_stats() {
  Serial.printf("# ESP-IDF %s, flash %s\n", esp_get_idf_version(), CONFIG_ESPTOOLPY_FLASHFREQ);
  Serial.printf("# PSRAM octal %d MHz, XIP on, data cache %d KB with %u B lines\n",
                CONFIG_SPIRAM_SPEED, CONFIG_ESP32S3_DATA_CACHE_SIZE / 1024,
                static_cast<unsigned>(
                    cache_hal_get_cache_line_size(CACHE_LL_LEVEL_EXT_MEM, CACHE_TYPE_DATA)));
  Serial.printf("# bounce buffers 2 x %d lines (2 x %d B), DMA burst %d B\n", PANEL_BOUNCE_LINES,
                PANEL_BOUNCE_LINES * SCREEN_W * 2, PANEL_DMA_BURST);
  Serial.printf("# pclk %lu Hz, H pulse/back/front %u/%u/%u, V pulse/back/front %u/%u/%u\n",
                static_cast<unsigned long>(PANEL_PCLK_HZ), PANEL_HSYNC_PULSE, PANEL_HSYNC_BACK,
                PANEL_HSYNC_FRONT, PANEL_VSYNC_PULSE, PANEL_VSYNC_BACK, PANEL_VSYNC_FRONT);
  Serial.printf("# refresh %.1f Hz calculated, %.1f Hz measured\n", PANEL_REFRESH_HZ,
                panel_measured_hz());
  Serial.printf("# LVGL buffer %u px (%u lines) at %p, %s\n",
                static_cast<unsigned>(s_draw_buf.size),
                static_cast<unsigned>(s_draw_buf.size / SCREEN_W), s_draw_buf.buf1,
                !s_draw_buf.buf1                    ? "ALLOCATION FAILED"
                : esp_ptr_internal(s_draw_buf.buf1) ? "internal SRAM"
                                                    : "PSRAM");
  Serial.printf("# free internal SRAM %u B (largest block %u B), PSRAM %u B of %u B\n",
                static_cast<unsigned>(heap_caps_get_free_size(MALLOC_CAP_INTERNAL)),
                static_cast<unsigned>(heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL)),
                static_cast<unsigned>(ESP.getFreePsram()),
                static_cast<unsigned>(ESP.getPsramSize()));
}

lgfx::LGFX_Device& display_gfx() {
  return lcd;
}

void display_wait_vsync() {
  panel_wait_vsync(100);  // a stopped panel must not hang the caller
}

void display_set_vsync_pacing(bool on) {
  s_vsync_pacing = on;
}

bool display_get_flipped() {
  return s_flipped;
}

void display_set_flipped(bool flipped) {
  if (s_flipped == flipped) return;
  s_flipped = flipped;
  s_prefs.putBool("flipped", flipped);
  lcd.setRotation(flipped ? 2 : 0);
  lv_obj_invalidate(lv_scr_act());
}

uint8_t display_get_brightness() {
  return s_brightness;
}

// A flash write stalls the PSRAM cache that feeds the panel, so the brightness is
// saved once the slider has been still for a second, not on every step of a drag.
static lv_timer_t* s_save_timer = nullptr;

static void save_brightness(lv_timer_t*) {
  s_save_timer = nullptr;  // LVGL deletes the timer after its single run
  s_prefs.putUChar("bright", s_brightness);
}

void display_set_brightness(uint8_t brightness) {
  if (brightness < 15) brightness = 15;
  s_brightness = brightness;
  lcd.setBrightness(brightness);

  if (s_save_timer) {
    lv_timer_reset(s_save_timer);
  } else {
    s_save_timer = lv_timer_create(save_brightness, 1000, nullptr);
    lv_timer_set_repeat_count(s_save_timer, 1);
  }
}
