#pragma once

#include <lvgl.h>

// Graphics benchmark: the same moving squares rendered through different
// drawing paths, followed by a table of frame rates.

// Starts a run. `return_screen` is shown again when the user leaves.
void demo_start(lv_obj_t* return_screen);

// True while a test is drawing. The main loop then calls demo_tick() instead of
// lv_timer_handler(), so LVGL can't paint over the tests that bypass it.
bool demo_running();

// Renders one frame.
void demo_tick();
