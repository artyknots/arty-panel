#pragma once

// RGB panel pixel clock and blanking. Refresh rate is
// PCLK / ((width + HSYNC + HBP + HFP) * (height + VSYNC + VBP + VFP)).

#include <stdint.h>

#include "display.h"

// Pixel clock: 17 MHz, 39.5 Hz. At 18 and 20 MHz the graphics demo glitched.
// 16 MHz is the next step down if 17 ever does.
constexpr uint32_t PANEL_PCLK_HZ = 17000000;

// Height of each of the two bounce buffers in internal SRAM. 20 lines glitched
// more than 10 on this panel.
constexpr int PANEL_BOUNCE_LINES = 10;

// Burst size in bytes of the DMA that sends the bounce buffers to the panel.
constexpr int PANEL_DMA_BURST = 64;

// The porches this panel is known to work with. Don't trim them: 16 / 4 / 4 / 4
// back and vertical porches blanked half the screen on hardware.
constexpr uint16_t PANEL_HSYNC_FRONT = 8;
constexpr uint16_t PANEL_HSYNC_PULSE = 4;
constexpr uint16_t PANEL_HSYNC_BACK = 43;
constexpr uint16_t PANEL_VSYNC_FRONT = 8;
constexpr uint16_t PANEL_VSYNC_PULSE = 4;
constexpr uint16_t PANEL_VSYNC_BACK = 12;

constexpr uint32_t PANEL_H_TOTAL =
    SCREEN_W + PANEL_HSYNC_PULSE + PANEL_HSYNC_BACK + PANEL_HSYNC_FRONT;
constexpr uint32_t PANEL_V_TOTAL =
    SCREEN_H + PANEL_VSYNC_PULSE + PANEL_VSYNC_BACK + PANEL_VSYNC_FRONT;
constexpr float PANEL_REFRESH_HZ =
    static_cast<float>(PANEL_PCLK_HZ) / (PANEL_H_TOTAL * PANEL_V_TOTAL);
