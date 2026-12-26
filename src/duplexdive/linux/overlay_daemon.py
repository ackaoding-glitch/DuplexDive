#!/usr/bin/python3
"""X11 Hardware-Composited Transparent Click-Through Screen Overlay Daemon (GTK3 + Cairo).

Runs under `/usr/bin/python3` (system PyGObject `Gtk 3.0` + `cairo`) so DuplexDive's
virtualenv never needs compiled GTK bindings.

Features:
  - Fullscreen RGBA transparent `POPUP` / override-redirect window (`keep_above=True`).
  - Zero focus theft (`accept_focus=False`, `focus_on_map=False`) + empty `cairo.Region()`
    input shape so 100% of physical and XTest mouse/keyboard events pass straight through!
  - Reads JSON-Lines commands from stdin:
      {"op": "ring", "x": 640, "y": 420, "color": "cyan", "label": "Click #3", "ttl_ms": 1300}
      {"op": "box", "x": 600, "y": 400, "w": 90, "h": 36, "color": "emerald", "label": "#3 Search", "ttl_ms": 1500}
      {"op": "confirm", "x": 640, "y": 420, "w": 90, "h": 36, "label": "说「确认」执行 / 「取消」放弃", "detail": "发送消息", "ttl_ms": 25000}
      {"op": "status", "text": "DuplexDive · Listening", "color": "cyan", "ttl_ms": 2500}
      {"op": "clear"}
"""

from __future__ import annotations

import json
import math
import sys
import threading
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

PALETTE = {
    "cyan": (0.14, 0.83, 0.96),
    "emerald": (0.13, 0.85, 0.48),
    "amber": (0.98, 0.68, 0.12),
    "red": (0.95, 0.26, 0.28),
    "magenta": (0.96, 0.22, 0.78),
}


class ClickThroughOverlay(Gtk.Window):
    def __init__(self) -> None:
        super().__init__(type=Gtk.WindowType.POPUP)
        self.set_title("DuplexDiveOverlay")
        self.set_app_paintable(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_keep_above(True)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)

        display = Gdk.Display.get_default()
        if display is not None and display.get_n_monitors() > 0:
            geom = display.get_monitor(0).get_geometry()
            self.move(geom.x, geom.y)
            self.set_default_size(geom.width, geom.height)
            self._screen_w = geom.width
            self._screen_h = geom.height
        else:
            self._screen_w = screen.get_width()
            self._screen_h = screen.get_height()
            self.move(0, 0)
            self.set_default_size(self._screen_w, self._screen_h)

        self._items: list[dict] = []
        self._status: dict | None = None
        self._lock = threading.Lock()

        self.connect("draw", self._on_draw)
        self.connect("realize", self._on_realize)
        self.connect("size-allocate", self._on_size_allocate)
        GLib.timeout_add(33, self._on_tick)  # ~30 FPS animation & TTL reaper

    def _apply_click_through(self) -> None:
        empty = cairo.Region()
        self.input_shape_combine_region(empty)
        gdk_win = self.get_window()
        if gdk_win is not None:
            gdk_win.input_shape_combine_region(empty, 0, 0)
            gdk_win.set_pass_through(True)

    def _on_realize(self, *_args) -> None:
        self._apply_click_through()

    def _on_size_allocate(self, *_args) -> None:
        self._apply_click_through()

    def apply_command(self, cmd: dict) -> None:
        now = time.monotonic()
        op = str(cmd.get("op") or "")
        with self._lock:
            if op == "clear":
                self._items.clear()
                self._status = None
            elif op == "clear_confirm":
                self._items = [it for it in self._items if it.get("op") != "confirm"]
            elif op == "status":
                ttl = max(0.2, float(cmd.get("ttl_ms", 2500)) / 1000.0)
                self._status = {
                    "text": str(cmd.get("text") or ""),
                    "color": str(cmd.get("color") or "cyan"),
                    "created": now,
                    "expires": now + ttl,
                }
            elif op in ("ring", "box", "confirm"):
                if op == "confirm":
                    self._items = [it for it in self._items if it.get("op") != "confirm"]
                ttl = max(0.25, float(cmd.get("ttl_ms", 1400)) / 1000.0)
                self._items.append(
                    {
                        "op": op,
                        "x": float(cmd.get("x", 0)),
                        "y": float(cmd.get("y", 0)),
                        "w": float(cmd.get("w", 0)),
                        "h": float(cmd.get("h", 0)),
                        "color": str(cmd.get("color") or ("amber" if op == "confirm" else "cyan")),
                        "label": str(cmd.get("label") or ""),
                        "detail": str(cmd.get("detail") or ""),
                        "created": now,
                        "expires": now + ttl,
                    }
                )
                if len(self._items) > 12:
                    self._items = self._items[-12:]
        GLib.idle_add(self.queue_draw)

    def _on_tick(self) -> bool:
        now = time.monotonic()
        dirty = False
        with self._lock:
            before = len(self._items)
            self._items = [it for it in self._items if it["expires"] > now]
            if len(self._items) != before or self._items:
                dirty = True
            if self._status is not None:
                if self._status["expires"] <= now:
                    self._status = None
                    dirty = True
        if dirty:
            self.queue_draw()
        return True

    @staticmethod
    def _draw_pill(cr: cairo.Context, x: float, y: float, text: str, rgb: tuple[float, float, float], alpha: float) -> None:
        if not text:
            return
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(14.0)
        ext = cr.text_extents(text)
        pad_x, pad_y = 12.0, 7.0
        bw = ext.width + pad_x * 2
        bh = max(24.0, ext.height + pad_y * 2)
        px = max(8.0, x - bw / 2.0)
        py = max(8.0, y)
        r = 10.0

        cr.new_sub_path()
        cr.arc(px + bw - r, py + r, r, -math.pi / 2, 0)
        cr.arc(px + bw - r, py + bh - r, r, 0, math.pi / 2)
        cr.arc(px + r, py + bh - r, r, math.pi / 2, math.pi)
        cr.arc(px + r, py + r, r, math.pi, 1.5 * math.pi)
        cr.close_path()

        cr.set_source_rgba(0.05, 0.08, 0.14, 0.86 * alpha)
        cr.fill_preserve()
        cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.95 * alpha)
        cr.set_line_width(2.0)
        cr.stroke()

        cr.set_source_rgba(0.96, 0.98, 1.0, 0.98 * alpha)
        cr.move_to(px + pad_x, py + bh / 2.0 + ext.height / 2.6)
        cr.show_text(text)

    def _on_draw(self, _widget: Gtk.Widget, cr: cairo.Context) -> bool:
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        now = time.monotonic()
        with self._lock:
            items = list(self._items)
            status = dict(self._status) if self._status else None

        for it in items:
            rem = max(0.0, it["expires"] - now)
            age = max(0.0, now - it["created"])
            alpha = min(1.0, rem / 0.25)
            rgb = PALETTE.get(it["color"], PALETTE["cyan"])
            op = it["op"]
            x, y, w, h = it["x"], it["y"], it["w"], it["h"]

            if op == "ring":
                pulse = 18.0 + 10.0 * math.sin(min(1.0, age * 3.5) * math.pi * 0.5)
                cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.25 * alpha)
                cr.arc(x, y, pulse + 8.0, 0, 2 * math.pi)
                cr.set_line_width(6.0)
                cr.stroke()

                cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.95 * alpha)
                cr.arc(x, y, pulse, 0, 2 * math.pi)
                cr.set_line_width(3.0)
                cr.stroke()

                cr.arc(x, y, 4.0, 0, 2 * math.pi)
                cr.fill()
                if it["label"]:
                    self._draw_pill(cr, x, y + pulse + 12.0, it["label"], rgb, alpha)

            elif op == "box":
                bx, by = x, y
                bw, bh = max(24.0, w), max(20.0, h)
                cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.16 * alpha)
                cr.rectangle(bx, by, bw, bh)
                cr.fill()
                cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.95 * alpha)
                cr.set_line_width(2.6)
                cr.rectangle(bx, by, bw, bh)
                cr.stroke()
                if it["label"]:
                    self._draw_pill(cr, bx + bw / 2.0, by + bh + 8.0, it["label"], rgb, alpha)

            elif op == "confirm":
                pulse = 26.0 + 7.0 * math.sin(age * 5.5)
                cx = x + (w / 2.0 if w > 4 else 0.0)
                cy = y + (h / 2.0 if h > 4 else 0.0)
                if w > 4 and h > 4:
                    cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.22 * alpha)
                    cr.rectangle(x - 4, y - 4, w + 8, h + 8)
                    cr.fill_preserve()
                    cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.95 * alpha)
                    cr.set_line_width(3.0)
                    cr.stroke()
                cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.35 * alpha)
                cr.arc(cx, cy, pulse + 8.0, 0, 2 * math.pi)
                cr.set_line_width(6.0)
                cr.stroke()
                cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.98 * alpha)
                cr.arc(cx, cy, pulse, 0, 2 * math.pi)
                cr.set_line_width(3.2)
                cr.stroke()
                banner = f"⚠ 需语音确认 ({it['detail']}): {it['label']}" if it["detail"] else f"⚠ {it['label']}"
                self._draw_pill(cr, cx, min(self._screen_h - 54.0, cy + pulse + 14.0), banner, rgb, alpha)

        if status is not None:
            rem = max(0.0, status["expires"] - now)
            alpha = min(1.0, rem / 0.3)
            rgb = PALETTE.get(status["color"], PALETTE["cyan"])
            self._draw_pill(cr, self._screen_w / 2.0, 18.0, status["text"], rgb, alpha)

        return False


def _stdin_reader(win: ClickThroughOverlay) -> None:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        if line == "quit":
            GLib.idle_add(Gtk.main_quit)
            return
        try:
            cmd = json.loads(line)
            if isinstance(cmd, dict):
                win.apply_command(cmd)
        except Exception:
            continue
    GLib.idle_add(Gtk.main_quit)


def main() -> int:
    ok, _ = Gtk.init_check(sys.argv)
    if not ok:
        sys.stderr.write("GTK init_check failed (no X11 display)\n")
        return 1
    win = ClickThroughOverlay()
    win.show_all()
    t = threading.Thread(target=_stdin_reader, args=(win,), daemon=True)
    t.start()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
