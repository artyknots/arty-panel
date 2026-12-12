#pragma once

// RGB panel on ESP-IDF's esp_lcd driver: the framebuffer stays in PSRAM and is
// scanned out through two bounce buffers in internal SRAM. LovyanGFX still does
// the drawing, into that framebuffer.

#ifndef LGFX_USE_V1
#define LGFX_USE_V1
#endif
#include <LovyanGFX.hpp>
#include <lgfx/v1/panel/Panel_FrameBufferBase.hpp>

struct RgbPins {
  int data[16];  // B0..B4, G0..G5, R0..R4
  int de;
  int vsync;
  int hsync;
  int pclk;
};

// Blocks until the panel's next vsync. False on timeout.
bool panel_wait_vsync(uint32_t timeout_ms);

// Number of vsyncs so far, and in *at_us the esp_timer time of the latest one.
uint32_t panel_vsync_info(int64_t* at_us);

// Refresh rate counted from the vsync interrupts; 0 before the second one.
float panel_measured_hz();

class PanelRgbBounce : public lgfx::Panel_FrameBufferBase {
 public:
  explicit PanelRgbBounce(const RgbPins& pins);
  bool init(bool use_reset) override;

 private:
  RgbPins _pins;
};
