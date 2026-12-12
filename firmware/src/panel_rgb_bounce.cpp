#include "panel_rgb_bounce.h"

#include <Arduino.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lcd_panel_rgb.h>

#include "panel_timing.h"

static_assert(SCREEN_H % PANEL_BOUNCE_LINES == 0,
              "the frame must be a whole number of bounce buffers");

namespace {

// The vsync interrupt runs while flash is busy too, so it and what it touches
// stay in internal RAM.
SemaphoreHandle_t s_vsync = nullptr;
portMUX_TYPE s_vsync_mux = portMUX_INITIALIZER_UNLOCKED;
uint32_t s_vsync_count = 0;
int64_t s_vsync_first_us = 0;
int64_t s_vsync_last_us = 0;

bool IRAM_ATTR on_vsync(esp_lcd_panel_handle_t, const esp_lcd_rgb_panel_event_data_t*, void*) {
  const int64_t now = esp_timer_get_time();
  portENTER_CRITICAL_ISR(&s_vsync_mux);
  if (s_vsync_count++ == 0) s_vsync_first_us = now;
  s_vsync_last_us = now;
  portEXIT_CRITICAL_ISR(&s_vsync_mux);
  BaseType_t woken = pdFALSE;
  xSemaphoreGiveFromISR(s_vsync, &woken);
  return woken == pdTRUE;
}

struct CreateJob {
  const RgbPins* pins;
  TaskHandle_t caller;
  esp_lcd_panel_handle_t panel;
  esp_err_t err;
};

esp_err_t create_panel(const RgbPins& pins, esp_lcd_panel_handle_t* out) {
  esp_lcd_rgb_panel_config_t cfg = {};
  cfg.clk_src = LCD_CLK_SRC_PLL240M;  // divides evenly to 15, 16 and 20 MHz
  cfg.timings.pclk_hz = PANEL_PCLK_HZ;
  cfg.timings.h_res = SCREEN_W;
  cfg.timings.v_res = SCREEN_H;
  cfg.timings.hsync_pulse_width = PANEL_HSYNC_PULSE;
  cfg.timings.hsync_back_porch = PANEL_HSYNC_BACK;
  cfg.timings.hsync_front_porch = PANEL_HSYNC_FRONT;
  cfg.timings.vsync_pulse_width = PANEL_VSYNC_PULSE;
  cfg.timings.vsync_back_porch = PANEL_VSYNC_BACK;
  cfg.timings.vsync_front_porch = PANEL_VSYNC_FRONT;
  // The signal levels this panel is known to work with.
  cfg.timings.flags.hsync_idle_low = 1;
  cfg.timings.flags.vsync_idle_low = 1;
  cfg.timings.flags.de_idle_high = 0;
  cfg.timings.flags.pclk_active_neg = 0;
  cfg.timings.flags.pclk_idle_high = 0;

  cfg.data_width = 16;
  cfg.num_fbs = 1;
  cfg.bounce_buffer_size_px = PANEL_BOUNCE_LINES * SCREEN_W;
  cfg.dma_burst_size = PANEL_DMA_BURST;
  cfg.hsync_gpio_num = static_cast<gpio_num_t>(pins.hsync);
  cfg.vsync_gpio_num = static_cast<gpio_num_t>(pins.vsync);
  cfg.de_gpio_num = static_cast<gpio_num_t>(pins.de);
  cfg.pclk_gpio_num = static_cast<gpio_num_t>(pins.pclk);
  cfg.disp_gpio_num = GPIO_NUM_NC;
  // LovyanGFX keeps the framebuffer byte-swapped, so swap the two halves of the bus.
  for (int i = 0; i < 16; ++i) {
    cfg.data_gpio_nums[i ^ 8] = static_cast<gpio_num_t>(pins.data[i]);
  }
  cfg.flags.fb_in_psram = 1;
  // bb_invalidate_cache stays off: other code writes the framebuffer.

  s_vsync = xSemaphoreCreateBinary();
  if (!s_vsync) return ESP_ERR_NO_MEM;
  esp_lcd_rgb_panel_event_callbacks_t callbacks = {};
  callbacks.on_vsync = on_vsync;

  esp_err_t err = esp_lcd_new_rgb_panel(&cfg, out);
  if (err == ESP_OK) err = esp_lcd_rgb_panel_register_event_callbacks(*out, &callbacks, nullptr);
  if (err == ESP_OK) err = esp_lcd_panel_reset(*out);
  if (err == ESP_OK) err = esp_lcd_panel_init(*out);
  return err;
}

void create_task(void* arg) {
  auto* job = static_cast<CreateJob*>(arg);
  job->err = create_panel(*job->pins, &job->panel);
  xTaskNotifyGive(job->caller);
  vTaskDelete(nullptr);
}

}  // namespace

bool panel_wait_vsync(uint32_t timeout_ms) {
  if (!s_vsync) return false;
  xSemaphoreTake(s_vsync, 0);  // drop a vsync that has already passed
  return xSemaphoreTake(s_vsync, pdMS_TO_TICKS(timeout_ms)) == pdTRUE;
}

uint32_t panel_vsync_info(int64_t* at_us) {
  portENTER_CRITICAL(&s_vsync_mux);
  const uint32_t count = s_vsync_count;
  *at_us = s_vsync_last_us;
  portEXIT_CRITICAL(&s_vsync_mux);
  return count;
}

float panel_measured_hz() {
  portENTER_CRITICAL(&s_vsync_mux);
  const uint32_t count = s_vsync_count;
  const int64_t span = s_vsync_last_us - s_vsync_first_us;
  portEXIT_CRITICAL(&s_vsync_mux);
  return count > 1 && span > 0 ? (count - 1) * 1e6f / span : 0.0f;
}

PanelRgbBounce::PanelRgbBounce(const RgbPins& pins) : _pins(pins) {
  _write_depth = lgfx::color_depth_t::rgb565_2Byte;
  _read_depth = lgfx::color_depth_t::rgb565_2Byte;
}

bool PanelRgbBounce::init(bool use_reset) {
  if (!Panel_FrameBufferBase::init(use_reset)) return false;

  // Create the panel on core 0: the driver's interrupt, which also fills the
  // bounce buffers, lands on the creating core and stays clear of LVGL on core 1.
  CreateJob job = {&_pins, xTaskGetCurrentTaskHandle(), nullptr, ESP_FAIL};
  if (xTaskCreatePinnedToCore(create_task, "rgb_init", 4096, &job, 5, nullptr, 0) != pdPASS) {
    return false;
  }
  ulTaskNotifyTake(pdTRUE, portMAX_DELAY);

  void* fb = nullptr;
  esp_err_t err = job.err;
  if (err == ESP_OK) err = esp_lcd_rgb_panel_get_frame_buffer(job.panel, 1, &fb);
  if (err != ESP_OK) {
    Serial.printf("# RGB panel failed: %s\n", esp_err_to_name(err));
    return false;
  }

  auto** lines = static_cast<uint8_t**>(heap_caps_malloc(SCREEN_H * sizeof(uint8_t*),
                                                         MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
  if (!lines) return false;
  for (int y = 0; y < SCREEN_H; ++y) {
    lines[y] = static_cast<uint8_t*>(fb) + y * SCREEN_W * 2;
  }
  _lines_buffer = lines;
  return true;
}
