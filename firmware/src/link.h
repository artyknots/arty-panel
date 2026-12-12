#pragma once

// Newline-delimited JSON link to the host agent over UART0 (CH340 USB bridge).
// See docs/protocol.md.
//
// Lines are received by a task on core 0. link_poll() handles them, and all
// sending happens, on the caller's core, which must be the one running LVGL.

// Opens Serial, so call it before anything prints.
void link_init();
void link_poll();
void link_send_press(const char* button_id);
