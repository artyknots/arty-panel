#include "demo.h"

#include <Arduino.h>

#include <algorithm>
#include <cstdio>

#include "display.h"
#include "display_gfx.h"
#include "panel_timing.h"

static constexpr int HUD_H = 32;
static constexpr int ARENA_H = SCREEN_H - HUD_H;
static constexpr int SHAPES = 64;
static constexpr int SIZE = 32;
static constexpr uint32_t TEST_MS = 5000;
static constexpr int PANEL_HZ = static_cast<int>(PANEL_REFRESH_HZ + 0.5f);

enum Test {
  TEST_LVGL,
  TEST_DIRTY,
  TEST_CLEAR,
  TEST_SPRITE,
  TEST_STRIPS,
  TEST_STRIPS_VSYNC,
  TEST_COUNT,
};

static const char* const NAMES[TEST_COUNT] = {
    "LVGL objects",       "Direct, changed areas", "Direct, full clear",
    "Full-screen sprite", "Strip sprite",          "Strip sprite, vsync",
};
static const char* const NOTES[TEST_COUNT] = {
    "how the normal UI draws",
    "erase and redraw in the framebuffer",
    "clear and redraw in the framebuffer",
    "back buffer in PSRAM, then copy",
    "bands in internal RAM, then copy",
    "same, one frame per panel refresh",
};

struct Shape {
  int x, y, dx, dy;
  uint32_t color;
};

struct Result {
  uint32_t frames;
  uint64_t total_us;
  uint32_t worst_us;
};

static Shape s_shapes[SHAPES];
static Result s_results[TEST_COUNT];
static int s_test = -1;  // -1 = not running
static uint32_t s_test_start = 0;
static bool s_touch_armed = false;  // a tap only counts after a release

static lv_obj_t* s_return_scr = nullptr;
static lv_obj_t* s_run_scr = nullptr;
static lv_obj_t* s_run_hud = nullptr;
static lv_obj_t* s_run_objs[SHAPES];
static lv_obj_t* s_results_scr = nullptr;
static LGFX_Sprite* s_sprite = nullptr;
static int s_strip_h = 0;

// Every test starts from the same positions, so they all draw the same frames.
static void reset_shapes() {
  static const uint32_t colors[] = {0xffffff, 0xff0000, 0x808080, 0xcccccc};
  uint32_t seed = 0x1234;
  auto next = [&seed](int range) {
    seed = seed * 1103515245u + 12345u;
    return static_cast<int>((seed >> 16) % range);
  };
  for (int i = 0; i < SHAPES; ++i) {
    Shape& s = s_shapes[i];
    s.x = next(SCREEN_W - SIZE);
    s.y = next(ARENA_H - SIZE);
    s.dx = (2 + next(5)) * (next(2) ? 1 : -1);
    s.dy = (2 + next(5)) * (next(2) ? 1 : -1);
    s.color = colors[i % 4];
  }
}

static void step_shapes() {
  for (Shape& s : s_shapes) {
    s.x += s.dx;
    s.y += s.dy;
    if (s.x < 0 || s.x > SCREEN_W - SIZE) {
      s.dx = -s.dx;
      s.x = std::min(std::max(s.x, 0), SCREEN_W - SIZE);
    }
    if (s.y < 0 || s.y > ARENA_H - SIZE) {
      s.dy = -s.dy;
      s.y = std::min(std::max(s.y, 0), ARENA_H - SIZE);
    }
  }
}

static void draw_shapes(lgfx::LovyanGFX& gfx, int y_offset) {
  for (const Shape& s : s_shapes) gfx.fillRect(s.x, s.y + y_offset, SIZE, SIZE, s.color);
}

static void free_sprite() {
  delete s_sprite;
  s_sprite = nullptr;
}

static bool make_sprite(int height, bool psram) {
  free_sprite();
  s_sprite = new LGFX_Sprite(&display_gfx());
  s_sprite->setColorDepth(16);  // same byte order as the framebuffer
  s_sprite->setPsram(psram);
  if (s_sprite->createSprite(SCREEN_W, height)) return true;
  free_sprite();
  return false;
}

static bool setup_test(int test) {
  if (test == TEST_SPRITE) return make_sprite(ARENA_H, true);
  if (test == TEST_STRIPS || test == TEST_STRIPS_VSYNC) {
    // Tallest band that still fits; all of these divide ARENA_H exactly.
    for (int h : {32, 16, 8}) {
      if (make_sprite(h, false)) {
        s_strip_h = h;
        return true;
      }
    }
    return false;
  }
  return true;
}

// Prepares the next test that can run. Returns false when there are none left.
static bool begin_test(int test) {
  while (test < TEST_COUNT && !setup_test(test)) ++test;
  if (test >= TEST_COUNT) return false;

  s_test = test;
  reset_shapes();

  char hud[96];
  snprintf(hud, sizeof(hud), "%d/%d   %s   (tap to stop)", test + 1, TEST_COUNT, NAMES[test]);

  if (test == TEST_LVGL) {
    lv_label_set_text(s_run_hud, hud);
    for (int i = 0; i < SHAPES; ++i) {
      lv_obj_set_pos(s_run_objs[i], s_shapes[i].x, s_shapes[i].y + HUD_H);
    }
    lv_scr_load(s_run_scr);
    lv_refr_now(nullptr);  // first full paint is not part of the measurement
  } else {
    lgfx::LGFX_Device& lcd = display_gfx();
    lcd.startWrite();
    lcd.fillScreen(0x000000u);
    lcd.setFont(&fonts::Font2);
    lcd.setTextColor(0xffffffu, 0x000000u);
    lcd.drawString(hud, 10, 8);
    if (test == TEST_DIRTY) draw_shapes(lcd, HUD_H);
    lcd.endWrite();
  }

  s_test_start = millis();
  return true;
}

static void render_frame() {
  lgfx::LGFX_Device& lcd = display_gfx();

  // Old positions have to be erased before the shapes move.
  if (s_test == TEST_DIRTY) {
    lcd.startWrite();
    for (const Shape& s : s_shapes) lcd.fillRect(s.x, s.y + HUD_H, SIZE, SIZE, 0x000000u);
  }
  step_shapes();

  switch (s_test) {
    case TEST_LVGL:
      for (int i = 0; i < SHAPES; ++i) {
        lv_obj_set_pos(s_run_objs[i], s_shapes[i].x, s_shapes[i].y + HUD_H);
      }
      lv_refr_now(nullptr);
      break;
    case TEST_DIRTY:
      draw_shapes(lcd, HUD_H);
      lcd.endWrite();
      break;
    case TEST_CLEAR:
      lcd.startWrite();
      lcd.fillRect(0, HUD_H, SCREEN_W, ARENA_H, 0x000000u);
      draw_shapes(lcd, HUD_H);
      lcd.endWrite();
      break;
    case TEST_SPRITE:
      s_sprite->fillScreen(0x000000u);
      draw_shapes(*s_sprite, 0);
      s_sprite->pushSprite(0, HUD_H);
      break;
    case TEST_STRIPS:
    case TEST_STRIPS_VSYNC:
      if (s_test == TEST_STRIPS_VSYNC) display_wait_vsync();
      // One transaction, so the cache is written back once per frame, not per band.
      lcd.startWrite();
      for (int top = 0; top < ARENA_H; top += s_strip_h) {
        s_sprite->fillScreen(0x000000u);
        draw_shapes(*s_sprite, -top);
        s_sprite->pushSprite(0, HUD_H + top);
      }
      lcd.endWrite();
      break;
  }
}

static lv_obj_t* make_screen() {
  lv_obj_t* scr = lv_obj_create(nullptr);
  lv_obj_set_style_bg_color(scr, lv_color_hex(0x000000), 0);
  lv_obj_clear_flag(scr, LV_OBJ_FLAG_SCROLLABLE);
  return scr;
}

static lv_obj_t* make_label(lv_obj_t* parent, const char* text, const lv_font_t* font,
                            uint32_t color, int x, int y) {
  lv_obj_t* label = lv_label_create(parent);
  lv_label_set_text(label, text);
  lv_obj_set_style_text_font(label, font, 0);
  lv_obj_set_style_text_color(label, lv_color_hex(color), 0);
  lv_obj_set_pos(label, x, y);
  return label;
}

static lv_obj_t* make_box(lv_obj_t* parent, uint32_t color, int w, int h) {
  lv_obj_t* box = lv_obj_create(parent);
  lv_obj_remove_style_all(box);
  lv_obj_set_size(box, w, h);
  lv_obj_set_style_bg_color(box, lv_color_hex(color), 0);
  lv_obj_set_style_bg_opa(box, LV_OPA_COVER, 0);
  return box;
}

static void build_run_screen() {
  s_run_scr = make_screen();
  s_run_hud = make_label(s_run_scr, "", &font_inter_14, 0xffffff, 10, 8);
  reset_shapes();
  for (int i = 0; i < SHAPES; ++i) {
    s_run_objs[i] = make_box(s_run_scr, s_shapes[i].color, SIZE, SIZE);
  }
}

static void leave() {
  lv_scr_load(s_return_scr);
  // Async: this runs from a button on the screen being deleted.
  if (s_results_scr) lv_obj_del_async(s_results_scr);
  s_results_scr = nullptr;
}

static void on_done(lv_event_t*) {
  leave();
}

static void on_again(lv_event_t*) {
  demo_start(s_return_scr);
}

static void add_button(const char* text, int x, lv_event_cb_t cb) {
  lv_obj_t* btn = lv_btn_create(s_results_scr);
  lv_obj_set_size(btn, 120, 36);
  lv_obj_set_pos(btn, x, 12);
  lv_obj_set_style_radius(btn, 3, 0);
  lv_obj_set_style_shadow_width(btn, 0, 0);
  lv_obj_set_style_bg_color(btn, lv_color_hex(0x0a0a0a), 0);
  lv_obj_set_style_bg_color(btn, lv_color_hex(0x333333), LV_STATE_PRESSED);
  lv_obj_set_style_border_width(btn, 1, 0);
  lv_obj_set_style_border_color(btn, lv_color_hex(0x262626), 0);
  lv_obj_set_style_text_color(btn, lv_color_hex(0xffffff), 0);
  lv_obj_add_event_cb(btn, cb, LV_EVENT_CLICKED, nullptr);

  lv_obj_t* label = lv_label_create(btn);
  lv_label_set_text(label, text);
  lv_obj_set_style_text_font(label, &font_inter_14, 0);
  lv_obj_center(label);
}

static float fps_of(const Result& r) {
  return r.total_us ? r.frames * 1e6f / r.total_us : 0.0f;
}

static void show_results() {
  s_results_scr = make_screen();
  make_label(s_results_scr, "graphics demo", &font_inter_28, 0xffffff, 24, 14);
  add_button("Run again", 528, on_again);
  add_button("Done", 656, on_done);

  make_label(s_results_scr, "fps", &font_inter_14, 0x808080, 580, 66);
  make_label(s_results_scr, "avg / worst ms", &font_inter_14, 0x808080, 664, 66);

  float best = 0.0f;
  for (const Result& r : s_results) best = std::max(best, fps_of(r));

  for (int i = 0; i < TEST_COUNT; ++i) {
    const Result& r = s_results[i];
    const int y = 92 + i * 58;
    make_label(s_results_scr, NAMES[i], &font_inter_20, 0xffffff, 24, y);
    make_label(s_results_scr, NOTES[i], &font_inter_14, 0x808080, 24, y + 28);

    if (!r.frames) {
      make_label(s_results_scr, "not enough memory", &font_inter_14, 0x808080, 320, y + 4);
      continue;
    }

    const float fps = fps_of(r);
    const int bar_w = std::max(2, static_cast<int>(240 * fps / best));
    lv_obj_set_pos(make_box(s_results_scr, fps >= best ? 0xffffff : 0x808080, bar_w, 14), 320, y + 6);

    char buf[32];
    snprintf(buf, sizeof(buf), "%.1f", fps);
    make_label(s_results_scr, buf, &font_inter_20, 0xffffff, 580, y);
    snprintf(buf, sizeof(buf), "%.1f / %.1f", r.total_us / 1000.0f / r.frames,
             r.worst_us / 1000.0f);
    make_label(s_results_scr, buf, &font_inter_14, 0x808080, 664, y + 4);
  }

  char foot[160];
  snprintf(foot, sizeof(foot),
           "%d squares, %dx%d. The panel refreshes about %d times a second.%s", SHAPES, SCREEN_W,
           ARENA_H, PANEL_HZ,
           display_get_flipped() ? " Screen flipped: copies are slower." : "");
  make_label(s_results_scr, foot, &font_inter_14, 0x808080, 24, 448);

  lv_scr_load(s_results_scr);
}

static void end_run(bool completed) {
  s_test = -1;
  free_sprite();
  lv_obj_clear_flag(lv_layer_top(), LV_OBJ_FLAG_HIDDEN);

  if (completed) {
    show_results();
  } else {
    // The finger is still down: don't let it press whatever is underneath.
    lv_indev_wait_release(lv_indev_get_next(nullptr));
    lv_scr_load(s_return_scr);
  }
  // Direct drawing bypassed LVGL, so repaint everything.
  lv_obj_invalidate(lv_scr_act());

  lv_obj_del_async(s_run_scr);
  s_run_scr = nullptr;
}

void demo_start(lv_obj_t* return_screen) {
  if (demo_running()) return;
  s_return_scr = return_screen;
  for (Result& r : s_results) r = {};
  s_touch_armed = false;

  build_run_screen();
  lv_obj_add_flag(lv_layer_top(), LV_OBJ_FLAG_HIDDEN);  // keep toasts out of the timings

  lv_obj_t* old_results = s_results_scr;
  s_results_scr = nullptr;
  s_test = TEST_LVGL;
  lv_scr_load(s_run_scr);
  if (old_results) lv_obj_del_async(old_results);
  s_test_start = 0;  // demo_tick() sets the first test up outside the event handler
}

bool demo_running() {
  return s_test >= 0;
}

void demo_tick() {
  if (!demo_running()) return;

  uint16_t x, y;
  const bool touched = display_gfx().getTouch(&x, &y);
  if (!touched) s_touch_armed = true;
  if (touched && s_touch_armed) {
    end_run(false);
    return;
  }

  if (s_test_start == 0) {
    if (!begin_test(TEST_LVGL)) end_run(true);
    return;
  }

  const uint32_t t0 = micros();
  render_frame();
  const uint32_t end = micros();
  uint32_t dt = end - t0;

  Result& r = s_results[s_test];
  // A vsync-paced frame is timed from the one before, so that the rate is what
  // reaches the screen and can't exceed the panel's.
  static uint32_t s_last_end = 0;
  if (s_test == TEST_STRIPS_VSYNC && r.frames > 0) dt = end - s_last_end;
  s_last_end = end;
  r.frames++;
  r.total_us += dt;
  r.worst_us = std::max(r.worst_us, dt);

  if (millis() - s_test_start >= TEST_MS) {
    free_sprite();
    if (!begin_test(s_test + 1)) end_run(true);
  }
}
