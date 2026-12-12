#pragma once

#include <stdint.h>

constexpr int16_t SCREEN_W = 800;
constexpr int16_t SCREEN_H = 480;

// Brings up the RGB panel, backlight, GT911 touch and registers them with LVGL.
void display_init();

// Prints the active bus timings, draw buffer and free memory to Serial, as plain
// text that the host ignores.
void display_log_stats();

// While on, each LVGL refresh starts at a vsync and is written behind the scanout,
// so motion doesn't tear. It costs up to a frame per refresh: turn it on only for
// animations.
void display_set_vsync_pacing(bool on);

bool display_get_flipped();
void display_set_flipped(bool flipped);

uint8_t display_get_brightness();
void display_set_brightness(uint8_t brightness);
