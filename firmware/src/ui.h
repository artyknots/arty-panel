#pragma once

#include <cstdint>
#include <string>
#include <vector>

struct UiButton {
  std::string id;
  std::string label;
  uint32_t color = 0x2d3a4a;
};

struct UiPage {
  std::string name;
  std::vector<UiButton> buttons;
};

struct UiLayout {
  int cols = 4;
  int rows = 3;
  std::vector<UiPage> pages;
};

using PressHandler = void (*)(const char* button_id);

void ui_init(PressHandler on_press);
void ui_set_layout(const UiLayout& layout);
void ui_set_active(const std::vector<std::string>& ids);
void ui_set_connected(bool connected);
void ui_toast(const char* text);
void ui_set_time(uint32_t local_epoch, uint32_t millis_part);
// ms: elapsed time, negative before T-0. sign: show T-/T+. frac: show milliseconds.
void ui_set_timer(const char* label, int64_t ms, bool running, bool sign, bool frac,
                  uint32_t color);
