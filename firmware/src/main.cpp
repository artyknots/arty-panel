#include <Arduino.h>
#include <lvgl.h>

#include "demo.h"
#include "display.h"
#include "link.h"
#include "ui.h"

void setup() {
  link_init();  // opens Serial; lines received meanwhile wait for loop()
  display_init();
  ui_init(link_send_press);
  display_log_stats();
}

void loop() {
  link_poll();
  if (demo_running()) {
    demo_tick();
  } else {
    lv_timer_handler();
  }
  delay(1);
}
