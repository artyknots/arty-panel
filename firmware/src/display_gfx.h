#pragma once

// Raw access to the LovyanGFX device, for code that draws around LVGL (the
// graphics demo). Everything else should go through LVGL.

#ifndef LGFX_USE_V1
#define LGFX_USE_V1
#endif
#include <LovyanGFX.hpp>

lgfx::LGFX_Device& display_gfx();

// Blocks until the panel starts its next refresh, to pace drawing to it.
void display_wait_vsync();
