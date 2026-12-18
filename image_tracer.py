#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Open Image Tracer - a small standalone "Trace Bitmap" app (bitmap -> SVG)."""
from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import sys
import threading

import gi

# The title bar belongs to the operating system. Linux (KWin/Mutter) and macOS
# already draw it once the app has no custom header bar, but GTK 4 on Windows
# draws its own decorations unless told not to.
if sys.platform == "win32":
    os.environ.setdefault("GTK_CSD", "0")

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

import cairo  # noqa: E402

import presets as P  # noqa: E402
import trace_engine as te  # noqa: E402

log = logging.getLogger("image_tracer")

# Source folder, or the unpacked bundle of a frozen (PyInstaller) build.
HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
THUMB_DIR = os.path.join(HERE, "assets", "thumbs")
ICON_DIR = os.path.join(HERE, "assets", "icons")  # hicolor theme with P.APP_ID icons
# Per-OS config folder (~/.config on Linux, %APPDATA% on Windows, ~/Library/... on macOS).
CONFIG = os.path.join(GLib.get_user_config_dir(), "image-tracer", "config.json")
IMAGE_PATTERNS = ["*.png", "*.jpg", "*.jpeg", "*.bmp", "*.gif", "*.tif", "*.tiff", "*.webp"]
THUMB_W, THUMB_H = 88, 60
DEBOUNCE_MS = 250

CSS = b"""
.thumb-btn { padding: 3px; border: 2px solid transparent; }
.thumb-btn:checked { border-color: @theme_selected_bg_color;
                     background: alpha(@theme_selected_bg_color, 0.18); }
.thumb-label { font-size: 0.8em; }
.thumb-pic { border-radius: 4px; }
.value-entry { min-height: 0; padding-top: 2px; padding-bottom: 2px; }
/* Tracing card over the previews; always dark, like the design reference. */
.trace-card { background-color: alpha(#1c1e26, 0.97); color: #f2f4f8;
              border: 1px solid alpha(white, 0.12); border-radius: 14px;
              padding: 26px 34px 22px 34px;
              box-shadow: 0 12px 36px alpha(black, 0.55); }
.trace-card .card-title { font-size: 1.3em; font-weight: 600; letter-spacing: 1px; }
.trace-card .card-pct { font-size: 1.1em; }
.trace-card .card-detail { color: alpha(#f2f4f8, 0.65); }
.trace-card .card-stage { font-size: 1.1em; }
.trace-card button { color: #f2f4f8; background: alpha(white, 0.08);
                     border: 1px solid alpha(white, 0.14); border-radius: 8px;
                     padding: 6px 26px; box-shadow: none; }
.trace-card button:hover { background: alpha(white, 0.15); }
.toolbar-row { padding: 6px 8px; }
.drop-zone { background-color: alpha(black, 0.2); }
.drop-zone.light { background-color: alpha(black, 0.05); }
.drop-zone:drop(active) { box-shadow: inset 0 0 0 2px #3b82f6; }
.drop-zone .drop-button { padding: 18px 28px; border-radius: 12px; }
.drop-zone .drop-label { font-size: 1.35em; }
.zoom-level { min-width: 4.5em; }
.vector-pane { border-left: 1px solid alpha(currentColor, 0.15); }
"""


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
def load_config() -> dict:
    try:
        with open(CONFIG, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning("ignoring unreadable config %s: %s", CONFIG, e)
        return {}


def save_config(cfg: dict):
    try:
        os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
        with open(CONFIG, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
    except OSError as e:
        log.warning("cannot save config %s: %s", CONFIG, e)


# --------------------------------------------------------------------------
# Settings: one labelled control bound to one TraceOptions field
# --------------------------------------------------------------------------
def _labelled(text: str, widget: Gtk.Widget) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    box.append(Gtk.Label(label=text, xalign=0))
    box.append(widget)
    return box


class Setting:
    """Base class. ``row`` is the widget shown/hidden as a whole; ``on_change``
    is called with the field name whenever the value changes."""

    def __init__(self, name: str, row: Gtk.Widget, on_change):
        self.name = name
        self.row = row
        self._on_change = on_change

    def _changed(self, *_):
        self._on_change(self.name)

    def get(self):
        raise NotImplementedError

    def set(self, value):
        raise NotImplementedError


class SliderSetting(Setting):
    """Slider plus a small text field to type the value (kept in sync)."""

    def __init__(self, name, label, lo, hi, step, value, on_change, digits=2):
        self.digits = digits
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
        self.scale.set_digits(digits)
        if digits == 0:
            self.scale.set_round_digits(0)
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        self.scale.set_value(value)
        self.entry = Gtk.Entry(width_chars=6, max_width_chars=6, xalign=1.0,
                               input_purpose=Gtk.InputPurpose.NUMBER, css_classes=["value-entry"])
        self.entry.connect("activate", self._commit)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", self._commit)
        self.entry.add_controller(focus)
        self._show()
        self.scale.connect("value-changed", self._scale_moved)
        box = Gtk.Box(spacing=6)
        box.append(self.scale)
        box.append(self.entry)
        super().__init__(name, _labelled(label, box), on_change)

    def _show(self):
        self.entry.set_text(f"{self.scale.get_value():.{self.digits}f}")

    def _scale_moved(self, *_):
        self._show()
        self._changed()

    def _commit(self, *_):
        adj = self.scale.get_adjustment()
        try:
            v = float(self.entry.get_text().strip().replace(",", "."))
        except ValueError:
            self._show()
            return
        v = round(min(max(v, adj.get_lower()), adj.get_upper()), self.digits)
        if abs(v - self.scale.get_value()) > 1e-9:
            self.scale.set_value(v)  # emits value-changed -> _scale_moved
        self._show()

    def get(self):
        v = self.scale.get_value()
        return int(round(v)) if self.digits == 0 else v

    def set(self, value):
        self.scale.set_value(value)


class CheckSetting(Setting):
    def __init__(self, name, label, value, on_change):
        self.check = Gtk.CheckButton(label=label, active=value)
        self.check.connect("toggled", self._changed)
        super().__init__(name, self.check, on_change)

    def get(self):
        return self.check.get_active()

    def set(self, value):
        self.check.set_active(bool(value))


class EntrySetting(Setting):
    def __init__(self, name, label, value, on_change, placeholder="", empty_value=""):
        self.empty_value = empty_value
        self.entry = Gtk.Entry(text=value, placeholder_text=placeholder)
        self.entry.connect("changed", self._changed)
        super().__init__(name, _labelled(label, self.entry), on_change)

    def get(self):
        return self.entry.get_text() or self.empty_value

    def set(self, value):
        self.entry.set_text(value)


class ChoiceSetting(Setting):
    def __init__(self, name, label, choices: list[tuple[str, object]], on_change):
        self.values = [v for _, v in choices]
        self.dropdown = Gtk.DropDown.new_from_strings([t for t, _ in choices])
        self.dropdown.connect("notify::selected", self._changed)
        super().__init__(name, _labelled(label, self.dropdown), on_change)

    def get(self):
        return self.values[self.dropdown.get_selected()]

    def set(self, value):
        self.dropdown.set_selected(self.values.index(value))


# --------------------------------------------------------------------------
# Background tracing
# --------------------------------------------------------------------------
class TraceWorker:
    """Runs one trace at a time on a background thread. A new request makes
    the running trace stop at its next checkpoint and replaces any queued one,
    so dragging a slider never piles up work."""

    def __init__(self, on_done, on_progress=None):
        self._on_done = on_done  # (generation, result, error) on the GTK main loop
        self._on_progress = on_progress  # (generation, fraction, label, layer) on the main loop
        self._cond = threading.Condition()
        self._pending = None
        self.generation = 0
        threading.Thread(target=self._run, daemon=True).start()

    def submit(self, img, opts) -> int:
        with self._cond:
            self.generation += 1
            self._pending = (self.generation, img, opts)
            self._cond.notify()
            return self.generation

    def cancel(self):
        """Stop the running trace and drop any queued one."""
        with self._cond:
            self.generation += 1
            self._pending = None

    def _run(self):
        while True:
            with self._cond:
                while self._pending is None:
                    self._cond.wait()
                gen, img, opts = self._pending
                self._pending = None
            try:
                res, err = te.trace(img, opts, cancelled=lambda: gen != self.generation,
                                    progress=self._progress_cb(gen)), None
            except te.Cancelled:
                continue
            except Exception as e:  # noqa: BLE001 - report any engine failure in the UI
                log.exception("trace failed")
                res, err = None, e
            GLib.idle_add(self._on_done, gen, res, err)

    def _progress_cb(self, gen):
        if self._on_progress is None:
            return None
        return lambda fraction, label, layer: GLib.idle_add(self._on_progress, gen, fraction,
                                                            label, layer)


# --------------------------------------------------------------------------
# Canvas
# --------------------------------------------------------------------------
ZOOM_LEVELS = (0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16, 32, 64)  # menu, +/- steps
ZOOM_MENU = (0.5, 1, 2, 4, 8, 16)
ZOOM_SETTLE_MS = 150  # vector preview is redrawn sharp this long after zooming stops


class View:
    """Zoom and position shared by both previews, so the same spot of the image
    is always side by side. `scale` None = fit the pane; otherwise screen pixels
    per image pixel, centred on image point (cx, cy). GTK-free (tested)."""
    PAD = 16
    MAX = 64.0

    def __init__(self):
        self.image_size = (1, 1)
        self.size = (1, 1)  # pane size, updated by the previews when they draw
        self.scale: float | None = None
        self.cx = self.cy = 0.0
        self.zoomed_at = 0.0  # time of the last zoom change (s)
        self.listeners = []

    def reset(self, image_size):
        self.image_size = image_size
        self.scale = None
        self._changed()

    def fit_scale(self) -> float:
        (iw, ih), (w, h) = self.image_size, self.size
        return max(min((w - 2 * self.PAD) / iw, (h - 2 * self.PAD) / ih), 0.01)

    def limits(self) -> tuple[float, float]:
        fit = self.fit_scale()
        return min(fit, 1.0), max(fit, self.MAX)

    def current_scale(self) -> float:
        return self.fit_scale() if self.scale is None else self.scale

    def _clamped_center(self, s) -> tuple[float, float]:
        """Keep the image in view: an axis that fits is centred, otherwise the
        centre may move until an image edge reaches the pane edge (+ padding)."""
        (iw, ih), (w, h) = self.image_size, self.size
        out = []
        for c, n, half in ((self.cx, iw, w / 2), (self.cy, ih, h / 2)):
            vis = max(half - self.PAD, 1) / s
            out.append(n / 2 if n <= 2 * vis else min(max(c, vis), n - vis))
        return out[0], out[1]

    def transform(self) -> tuple[float, float, float]:
        """(s, ox, oy): image point (x, y) is drawn at (ox + x*s, oy + y*s)."""
        s = self.current_scale()
        if self.scale is None:
            cx, cy = self.image_size[0] / 2, self.image_size[1] / 2
        else:
            cx, cy = self._clamped_center(s)
        w, h = self.size
        return s, w / 2 - cx * s, h / 2 - cy * s

    def zoom_to(self, s, px=None, py=None):
        """Zoom to scale s, keeping the image point under (px, py) in place
        (default: pane centre). None = fit."""
        if s is None:
            self.scale = None
            self._changed(zoom=True)
            return
        w, h = self.size
        cur, ox, oy = self.transform()
        if px is None:
            px, py = w / 2, h / 2
        ix, iy = (px - ox) / cur, (py - oy) / cur
        lo, hi = self.limits()
        s = min(max(s, lo), hi)
        if abs(s - self.fit_scale()) < 1e-3 * s:
            self.scale = None
        else:
            self.scale = s
            self.cx, self.cy = ix - (px - w / 2) / s, iy - (py - h / 2) / s
            self.cx, self.cy = self._clamped_center(s)
        self._changed(zoom=True)

    def zoom_by(self, factor, px=None, py=None):
        self.zoom_to(self.current_scale() * factor, px, py)

    def step(self, direction: int):
        """Next zoom level up (+1) or down (-1); fit counts as a level."""
        s, fit = self.current_scale(), self.fit_scale()
        levels = sorted(set(ZOOM_LEVELS) | {fit})
        if direction > 0:
            nxt = next((v for v in levels if v > s * 1.01), None)
        else:
            nxt = next((v for v in reversed(levels) if v < s * 0.99), None)
        if nxt is not None:
            self.zoom_to(nxt)

    def pan(self, dx, dy):
        """Move the view by (dx, dy) screen pixels (content follows the pointer)."""
        if self.scale is None:
            return
        self.cx, self.cy = self._clamped_center(self.scale)
        self.cx -= dx / self.scale
        self.cy -= dy / self.scale
        self.cx, self.cy = self._clamped_center(self.scale)
        self._changed()

    def label(self) -> str:
        return "Fit" if self.scale is None else f"{self.scale * 100:.0f}%"

    def _changed(self, zoom=False):
        if zoom:
            self.zoomed_at = GLib.get_monotonic_time() / 1e6
        for cb in self.listeners:
            cb()


class _VectorCache:
    """The vector preview rendered for the visible area plus a margin, at one
    scale; panning only moves it, zooming re-renders it once zooming settles."""

    def __init__(self, result, mode, s, sf, rect, surface):
        self.result, self.mode, self.s, self.sf = result, mode, s, sf
        self.rect, self.surface = rect, surface  # rect = image coords x0, y0, x1, y1

    def covers(self, x0, y0, x1, y1) -> bool:
        rx0, ry0, rx1, ry1 = self.rect
        return rx0 <= x0 and ry0 <= y0 and rx1 >= x1 and ry1 >= y1


class Canvas(Gtk.DrawingArea):
    """Draws the original bitmap or the traced vectors with the shared View:
    Ctrl+scroll or pinch zooms around the pointer, drag or scroll pans,
    double-click toggles fit / zoom, keys + - 0 1 and arrows when focused."""
    FILL, OUTLINES, OVERLAY = "fill", "outlines", "overlay"
    VIEW_MODES = ((FILL, "Fill"), (OUTLINES, "Outlines"), (OVERLAY, "Outlines over image"))
    OUTLINE_RGB = (0.1, 0.1, 0.12)
    OVERLAY_RGB = (0.86, 0.0, 0.47)
    NODE_RGB = (0.15, 0.39, 0.92)
    NODES_FROM = 4.0  # show nodes from this zoom on (outline modes)

    def __init__(self, view: View, show_original: bool = False):
        super().__init__(hexpand=True, vexpand=True, focusable=True)
        self.view = view
        self.result: te.TraceResult | None = None
        self.surface: cairo.ImageSurface | None = None  # original bitmap
        self.show_original = show_original
        self.mode = self.FILL
        self._cache: _VectorCache | None = None
        self._settle_id = 0
        self._pointer = None
        self._drag_from = None
        self.set_draw_func(self._draw)

        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
        scroll.connect("scroll", self._on_scroll)
        self.add_controller(scroll)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", lambda _c, x, y: setattr(self, "_pointer", (x, y)))
        motion.connect("leave", lambda _c: setattr(self, "_pointer", None))
        self.add_controller(motion)
        drag = Gtk.GestureDrag(button=0)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.add_controller(drag)
        click = Gtk.GestureClick()
        click.connect("pressed", self._on_click)
        self.add_controller(click)
        pinch = Gtk.GestureZoom()
        pinch.connect("begin", lambda *_: setattr(self, "_pinch_from", view.current_scale()))
        pinch.connect("scale-changed", self._on_pinch)
        self.add_controller(pinch)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

    def set_original(self, pil_img):
        rgba = pil_img.convert("RGBA")
        w, h = rgba.size
        r, g, b, a = rgba.split()
        from PIL import Image  # local: only needed here
        data = bytearray(Image.merge("RGBA", (b, g, r, a)).tobytes())  # cairo wants BGRA
        stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, w)
        if stride != w * 4:
            data = bytearray(b"".join(data[y * w * 4:(y + 1) * w * 4] + bytes(stride - w * 4)
                                      for y in range(h)))
        self.surface = cairo.ImageSurface.create_for_data(data, cairo.FORMAT_ARGB32, w, h, stride)
        self._data = data  # keep the buffer alive
        self._cache = None
        self.queue_draw()

    def set_mode(self, mode: str):
        self.mode = mode
        self._cache = None
        self.queue_draw()

    def update_cursor(self):
        name = "grabbing" if self._drag_from else ("grab" if self.view.scale else None)
        self.set_cursor(Gdk.Cursor.new_from_name(name) if name else None)

    # ---- input ----
    def _on_scroll(self, ctrl, dx, dy):
        if not self.surface:
            return False
        state = ctrl.get_current_event_state()
        wheel = ctrl.get_unit() == Gdk.ScrollUnit.WHEEL
        if state & Gdk.ModifierType.CONTROL_MASK:
            px, py = self._pointer or (None, None)
            self.view.zoom_by(1.15 ** -dy if wheel else math.exp(-dy * 0.01), px, py)
            return True
        if self.view.scale is None:
            return False
        if wheel and state & Gdk.ModifierType.SHIFT_MASK:
            dx, dy = dy, dx
        step = 48 if wheel else 1
        self.view.pan(-dx * step, -dy * step)
        return True

    def _on_drag_begin(self, gesture, _x, _y):
        if self.view.scale is None or gesture.get_current_button() == Gdk.BUTTON_SECONDARY:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self._drag_from = (0.0, 0.0)
        self.update_cursor()

    def _on_drag_update(self, _gesture, ox, oy):
        if self._drag_from is None:
            return
        lx, ly = self._drag_from
        self._drag_from = (ox, oy)
        self.view.pan(ox - lx, oy - ly)

    def _on_drag_end(self, *_):
        self._drag_from = None
        self.update_cursor()

    def _on_click(self, _gesture, n, x, y):
        self.grab_focus()
        if n == 2 and self.surface:
            if self.view.scale is None:
                self.view.zoom_to(max(1.0, 2 * self.view.fit_scale()), x, y)
            else:
                self.view.zoom_to(None)

    def _on_pinch(self, gesture, scale):
        ok, x, y = gesture.get_bounding_box_center()
        self.view.zoom_to(getattr(self, "_pinch_from", 1.0) * scale,
                          x if ok else None, y if ok else None)

    def _on_key(self, _ctrl, keyval, _code, state):
        if not self.surface or state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK):
            return False
        name = Gdk.keyval_name(keyval) or ""
        if name in ("plus", "equal", "KP_Add"):
            self.view.step(+1)
        elif name in ("minus", "KP_Subtract"):
            self.view.step(-1)
        elif name in ("0", "KP_0"):
            self.view.zoom_to(None)
        elif name in ("1", "KP_1"):
            self.view.zoom_to(1.0)
        elif name in ("Left", "Right", "Up", "Down"):
            d = 64
            self.view.pan(*{"Left": (d, 0), "Right": (-d, 0), "Up": (0, d), "Down": (0, -d)}[name])
        else:
            return False
        return True

    # ---- drawing ----
    def _draw(self, _area, cr, width, height):
        cr.set_source_rgb(0.85, 0.85, 0.85)
        cr.paint()
        if not self.surface:
            return  # not shown: the drop zone covers the previews until an image is loaded
        self.view.size = (width, height)
        s, ox, oy = self.view.transform()
        sf = self.get_scale_factor()
        ox, oy = round(ox * sf) / sf, round(oy * sf) / sf  # cached tiles land on whole pixels
        if self.show_original or self.result is None:
            cr.translate(ox, oy)
            cr.scale(s, s)
            self._paint_image(cr, s * sf, 1.0 if self.show_original else 0.25)
            return
        iw, ih = self.surface.get_width(), self.surface.get_height()
        vis = (max(-ox / s, 0), max(-oy / s, 0), min((width - ox) / s, iw), min((height - oy) / s, ih))
        c = self._cache
        fresh = (c is not None and c.result is self.result and c.mode == self.mode
                 and c.sf == sf)
        if not (fresh and c.s == s and c.covers(*vis)):
            settling = GLib.get_monotonic_time() / 1e6 - self.view.zoomed_at < ZOOM_SETTLE_MS / 1000
            if fresh and settling and c.covers(*vis):
                self._schedule_settle()  # draw the old tiles scaled for now
            else:
                c = self._cache = self._render(s, sf, vis)
        rx0, ry0 = c.rect[0], c.rect[1]
        cr.translate(ox + rx0 * s, oy + ry0 * s)
        cr.scale(s / (c.s * sf), s / (c.s * sf))
        cr.set_source_surface(c.surface, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_NEAREST if c.s == s else cairo.FILTER_GOOD)
        cr.paint()

    def _schedule_settle(self):
        if self._settle_id:
            return

        def settle():
            self._settle_id = 0
            self.queue_draw()
            return False
        self._settle_id = GLib.timeout_add(ZOOM_SETTLE_MS, settle)

    def _paint_image(self, cr, device_scale, alpha):
        iw, ih = self.surface.get_width(), self.surface.get_height()
        cr.rectangle(0, 0, iw, ih)
        cr.set_source_rgb(1, 1, 1)
        cr.fill()
        cr.set_source_surface(self.surface, 0, 0)
        # Zoomed in: show the real pixels, so edges are judged against them.
        cr.get_source().set_filter(cairo.FILTER_NEAREST if device_scale >= 2 else cairo.FILTER_GOOD)
        cr.paint_with_alpha(alpha)

    def _render(self, s, sf, vis) -> _VectorCache:
        """Render the visible area plus half a pane on every side."""
        iw, ih = self.surface.get_width(), self.surface.get_height()
        x0, y0, x1, y1 = vis
        mx, my = (x1 - x0) / 2, (y1 - y0) / 2
        dev = s * sf
        rx0 = math.floor(max(x0 - mx, 0) * dev) / dev
        ry0 = math.floor(max(y0 - my, 0) * dev) / dev
        rx1, ry1 = min(x1 + mx, iw), min(y1 + my, ih)
        w = max(1, min(math.ceil((rx1 - rx0) * dev), 16000))
        h = max(1, min(math.ceil((ry1 - ry0) * dev), 16000))
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        cr = cairo.Context(surf)
        cr.scale(dev, dev)
        cr.translate(-rx0, -ry0)
        if self.mode == self.FILL:
            self._paint_image(cr, dev, 0.0)  # white page
            self._draw_result(cr, self.result)
        else:
            self._paint_image(cr, dev, 0.4 if self.mode == self.OVERLAY else 0.0)
            rgb = self.OVERLAY_RGB if self.mode == self.OVERLAY else self.OUTLINE_RGB
            self._draw_outlines(cr, self.result, 1 / s, rgb, nodes=s >= self.NODES_FROM)
        return _VectorCache(self.result, self.mode, s, sf,
                            (rx0, ry0, rx0 + w / dev, ry0 + h / dev), surf)

    @staticmethod
    def _contour_path(cr, layer):
        for c in layer.contours:
            cr.move_to(*c.start)
            for kind, p in c.segs:
                if kind == "C":
                    cr.curve_to(*p)
                else:
                    cr.line_to(*p)
            if c.closed:
                cr.close_path()

    @staticmethod
    def _text_items(cr, result):
        """Yields each text item with the context set up to draw it at (0, 0)."""
        family = result.font_family.split(",")[0].strip() or "Sans"
        cr.select_font_face(family, cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        for t in result.texts:
            cr.set_font_size(t.size)
            adv = cr.text_extents(t.text).x_advance
            if adv <= 0:
                continue
            cr.save()
            cr.translate(t.x, t.y)
            cr.scale(t.width / adv, 1.0)
            cr.move_to(0, 0)
            yield t
            cr.restore()

    @classmethod
    def _draw_result(cls, cr, result: te.TraceResult):
        cr.set_fill_rule(cairo.FILL_RULE_WINDING)
        for layer in result.layers:
            if not layer.contours:
                continue
            cls._contour_path(cr, layer)
            r, g, b = layer.color
            cr.set_source_rgb(r / 255, g / 255, b / 255)
            if layer.stroke_width > 0:
                cr.set_line_width(layer.stroke_width)
                cr.set_line_cap(cairo.LINE_CAP_ROUND)
                cr.set_line_join(cairo.LINE_JOIN_ROUND)
                cr.stroke()
            else:
                cr.fill()
        for t in cls._text_items(cr, result):
            r, g, b = t.color
            cr.set_source_rgb(r / 255, g / 255, b / 255)
            cr.show_text(t.text)

    @classmethod
    def _draw_outlines(cls, cr, result: te.TraceResult, line_width, rgb, nodes=False):
        """Every path as a thin line (one screen pixel), nodes as small squares."""
        cr.set_source_rgb(*rgb)
        cr.set_line_width(line_width)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        for layer in result.layers:
            if layer.contours:
                cls._contour_path(cr, layer)
                cr.stroke()
        for t in cls._text_items(cr, result):
            cr.text_path(t.text)
            cr.restore()  # stroke in screen space: text is scaled non-uniformly
            cr.save()
            cr.set_line_width(line_width)
            cr.stroke()
        if nodes:
            cr.set_source_rgb(*cls.NODE_RGB)
            half = 2 * line_width
            for layer in result.layers:
                for c in layer.contours:
                    for x, y in [c.start] + [p[-2:] for _kind, p in c.segs]:
                        cr.rectangle(x - half, y - half, 2 * half, 2 * half)
            cr.fill()


def thumb_button(image_name: str, label: str, tooltip: str, wrap: bool) -> Gtk.ToggleButton:
    """Toggle button with a predefined example image (assets/thumbs) and a label."""
    path = os.path.join(THUMB_DIR, image_name + ".png")
    pic = Gtk.Picture.new_for_filename(path) if os.path.exists(path) else Gtk.Picture()
    pic.set_can_shrink(True)
    pic.set_content_fit(Gtk.ContentFit.CONTAIN)
    pic.set_size_request(THUMB_W, THUMB_H)
    pic.add_css_class("thumb-pic")
    text = Gtk.Label(label=label, css_classes=["thumb-label"])
    if wrap:
        text.set_wrap(True)
        text.set_justify(Gtk.Justification.CENTER)
    else:
        text.set_ellipsize(Pango.EllipsizeMode.END)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    box.append(pic)
    box.append(text)
    return Gtk.ToggleButton(child=box, tooltip_text=tooltip, css_classes=["thumb-btn"])


def _grid() -> Gtk.FlowBox:
    return Gtk.FlowBox(max_children_per_line=3, min_children_per_line=3, homogeneous=True,
                       selection_mode=Gtk.SelectionMode.NONE, column_spacing=4, row_spacing=4)


def _draw_upload_icon(area, cr, width, height):
    """Outlined folder with an up arrow, in the theme's text color."""
    fg = area.get_color()
    cr.set_source_rgba(fg.red, fg.green, fg.blue, fg.alpha)
    lw = 2.0
    cr.set_line_width(lw)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    x0, y0, x1, y1, r = lw, lw, width - lw, height - lw, 5.0
    tab_w, tab_h = width * 0.38, 6.0
    top = y0 + tab_h
    # folder outline: tab on the top left, rounded corners
    cr.move_to(x0, top + r)
    cr.arc(x0 + r, y0 + r, r, math.pi, 1.5 * math.pi)
    cr.line_to(x0 + tab_w - 3, y0)
    cr.line_to(x0 + tab_w + 4, top)
    cr.line_to(x1 - r, top)
    cr.arc(x1 - r, top + r, r, 1.5 * math.pi, 2 * math.pi)
    cr.line_to(x1, y1 - r)
    cr.arc(x1 - r, y1 - r, r, 0, 0.5 * math.pi)
    cr.line_to(x0 + r, y1)
    cr.arc(x0 + r, y1 - r, r, 0.5 * math.pi, math.pi)
    cr.close_path()
    cr.stroke()
    # up arrow
    cx, ay0, ay1, head = width / 2, top + 9, y1 - 9, 9
    cr.move_to(cx, ay1)
    cr.line_to(cx, ay0)
    cr.move_to(cx - head, ay0 + head)
    cr.line_to(cx, ay0)
    cr.line_to(cx + head, ay0 + head)
    cr.stroke()


def _titled(title: str, child: Gtk.Widget) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.append(Gtk.Label(label=title, xalign=0, margin_start=10, margin_top=4,
                         margin_bottom=2, css_classes=["caption-heading", "dim-label"]))
    box.append(child)
    return box


# Progress colors (the app icon's): purple -> blue -> green -> orange.
PROGRESS_STOPS = [(0.0, (0x7c, 0x5c, 0xff)), (0.35, (0x3b, 0x82, 0xf6)),
                  (0.7, (0x22, 0xc5, 0x5e)), (1.0, (0xf9, 0x73, 0x16))]


class RingSpinner(Gtk.DrawingArea):
    """Spinning arc (blue, fading tail) for the tracing card; drawn here so it
    looks the same on every platform and icon theme."""

    def __init__(self, size: int = 40):
        super().__init__(content_width=size, content_height=size, valign=Gtk.Align.CENTER)
        self._tick = 0
        self.set_draw_func(self._draw)

    def start(self):
        if not self._tick:
            self._tick = self.add_tick_callback(lambda *_: self.queue_draw() or True)

    def stop(self):
        if self._tick:
            self.remove_tick_callback(self._tick)
            self._tick = 0

    def _draw(self, _area, cr, width, height):
        t = GLib.get_monotonic_time() / 1_000_000
        cx, cy, r = width / 2, height / 2, min(width, height) / 2 - 4
        cr.set_line_width(3.5)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_source_rgba(1, 1, 1, 0.08)
        cr.arc(cx, cy, r, 0, 2 * math.pi)
        cr.stroke()
        head = (t * 2 * math.pi * 0.9) % (2 * math.pi)
        steps = 24  # tail fades out over 3/4 of a turn
        for i in range(steps):
            a0 = head - 1.5 * math.pi * (i + 1) / steps
            a1 = head - 1.5 * math.pi * i / steps
            cr.set_source_rgba(0.231, 0.510, 0.965, 1.0 - i / steps)
            cr.arc(cx, cy, r, a0, a1)
            cr.stroke()


class GlowBar(Gtk.DrawingArea):
    """Progress bar of the tracing card: the app's progress gradient
    (PROGRESS_STOPS) with a soft glow, drawn the same on every platform."""
    BAR_H, GLOW = 10, 8

    def __init__(self, width: int = 340):
        super().__init__(content_width=width, content_height=self.BAR_H + 2 * self.GLOW)
        self.fraction = 0.0
        self.set_draw_func(self._draw)

    def set_fraction(self, fraction: float):
        self.fraction = min(max(fraction, 0.0), 1.0)
        self.queue_draw()

    @staticmethod
    def _pill(cr, x, y, w, h):
        r = h / 2
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, math.pi / 2)
        cr.arc(x + r, y + r, r, math.pi / 2, 3 * math.pi / 2)
        cr.close_path()

    def _draw(self, _area, cr, width, height):
        g, h = self.GLOW, self.BAR_H
        x0, y0, w = g, g, width - 2 * g
        cr.set_source_rgba(1, 1, 1, 0.10)  # trough
        self._pill(cr, x0, y0, w, h)
        cr.fill()
        fw = max(w * self.fraction, h if self.fraction > 0 else 0)
        if fw <= 0:
            return
        grad = cairo.LinearGradient(x0, 0, x0 + w, 0)  # colors span the full bar
        for pos, (r, gg, b) in PROGRESS_STOPS:
            grad.add_color_stop_rgb(pos, r / 255, gg / 255, b / 255)
        for i in range(g, 0, -1):  # glow: wider, fainter copies underneath
            cr.push_group()
            self._pill(cr, x0 - i, y0 - i, fw + 2 * i, h + 2 * i)
            cr.set_source(grad)
            cr.fill()
            cr.pop_group_to_source()
            cr.paint_with_alpha(0.05)
        self._pill(cr, x0, y0, fw, h)
        cr.set_source(grad)
        cr.fill()


CARD_DELAY_MS = 400  # a retrace shows the tracing card only if it runs longer


def _stage_lines(label: str, layer: tuple[int, int] | None, mode: str) -> tuple[str, str]:
    """Card text for an engine progress report: (stage, detail line)."""
    if layer is not None:
        what = "Color" if mode in ("multi_colors", "quant") else "Layer"
        return "Tracing shapes…", f"{what} {layer[0]} of {layer[1]}"
    return f"{label}…", ""


def progress_color(fraction: float) -> tuple[int, int, int]:
    """Color of the progress gradient at ``fraction`` (0..1)."""
    f = min(max(fraction, 0.0), 1.0)
    for (f0, c0), (f1, c1) in zip(PROGRESS_STOPS, PROGRESS_STOPS[1:]):
        if f <= f1:
            t = (f - f0) / (f1 - f0)
            return tuple(round(a + (b - a) * t) for a, b in zip(c0, c1))
    return PROGRESS_STOPS[-1][1]


def _heading(text: str) -> Gtk.Label:
    return Gtk.Label(label=text, xalign=0, css_classes=["heading"])


def _separator() -> Gtk.Separator:
    return Gtk.Separator(margin_top=6, margin_bottom=2)


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
class TracerWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Open Image Tracer",
                         default_width=1100, default_height=720)
        self.image = None
        self.image_path = None
        self._trace_mode = P.MODES[0].id  # mode of the running trace (card text)
        self.config = load_config()
        self.settings: dict[str, Setting] = {}
        self.mode_idx = 0
        self.preset_idx: int | None = 0  # None = custom settings
        self._quiet_depth = 0
        self._debounce_id = 0
        self.busy = False
        self.worker = TraceWorker(self._trace_done, self._trace_progress)

        sidebar = self._build_layout()
        self._build_presets(sidebar)
        self._build_modes(sidebar)
        self.adv_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sidebar.append(self.adv_box)
        self._build_advanced(self.adv_box)

        advanced = bool(self.config.get("advanced", False))
        self.adv_btn.set_active(advanced)
        self.simple_btn.set_active(not advanced)
        self.adv_box.set_visible(advanced)
        self.adv_btn.connect("toggled", self._on_level_toggled)
        self.apply_preset(0)
        ok, why = te.potrace_status()
        if not ok:
            self.status.set_label("Tracing is unavailable: libpotrace is missing")
            GLib.idle_add(lambda: Gtk.AlertDialog(
                message="Tracing needs the potrace library", detail=why).show(self) or False)

    @property
    def result(self) -> te.TraceResult | None:
        """The current trace (shown in the Vector preview)."""
        return self.canvas.result

    # ---- construction ----
    def _build_toolbar(self) -> Gtk.Box:
        """Buttons in a row inside the window. There is no custom header bar:
        the title bar is the operating system's own."""
        bar = Gtk.Box(spacing=8, css_classes=["toolbar-row"])
        open_btn = Gtk.Button(label="Open…")
        open_btn.connect("clicked", self.on_open)
        bar.append(open_btn)

        level = Gtk.Box(css_classes=["linked"])
        self.simple_btn = Gtk.ToggleButton(label="Simple")
        self.adv_btn = Gtk.ToggleButton(label="Advanced", group=self.simple_btn)
        level.append(self.simple_btn)
        level.append(self.adv_btn)
        bar.append(level)

        bar.append(Gtk.Box(hexpand=True))  # pushes the export buttons to the right
        self.copy_btn = Gtk.Button(label="Copy SVG", sensitive=False)
        self.copy_btn.connect("clicked", self.on_copy)
        bar.append(self.copy_btn)
        self.export_btn = Gtk.Button(label="Export SVG…", sensitive=False,
                                     css_classes=["suggested-action"])
        self.export_btn.connect("clicked", self.on_export)
        bar.append(self.export_btn)
        return bar

    def _build_layout(self) -> Gtk.Box:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_child(root)
        root.append(self._build_toolbar())
        root.append(Gtk.Separator())
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, position=350,
                          shrink_start_child=False, resize_start_child=False, vexpand=True)
        root.append(paned)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=14,
                          margin_bottom=14, margin_start=14, margin_end=14)
        scroll.set_child(sidebar)
        paned.set_start_child(scroll)

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.view = View()
        self.view.listeners.append(self._view_changed)
        self.orig_canvas = Canvas(self.view, show_original=True)
        self.canvas = Canvas(self.view)  # the vector result
        mode = self.config.get("view_mode", Canvas.FILL)
        self.canvas.mode = mode if mode in dict(Canvas.VIEW_MODES) else Canvas.FILL
        # Equal halves, so both previews are drawn at the same size.
        previews = Gtk.Box(homogeneous=True, vexpand=True)
        previews.append(_titled("Image", self.orig_canvas))
        vector = _titled("Vector", self.canvas)
        vector.add_css_class("vector-pane")
        previews.append(vector)
        # Until an image is loaded the whole area is one drop zone.
        self.view_stack = Gtk.Stack(vexpand=True)
        self.view_stack.add_named(self._build_drop_zone(), "empty")
        self.view_stack.add_named(previews, "previews")
        overlay = Gtk.Overlay(child=self.view_stack)
        overlay.add_overlay(self._build_trace_card())
        main.append(overlay)
        status_row = Gtk.Box(spacing=10, margin_start=10, margin_end=10, margin_top=4,
                             margin_bottom=4)
        self.status = Gtk.Label(xalign=0, hexpand=True, label="",
                                css_classes=["dim-label"], ellipsize=Pango.EllipsizeMode.END)
        # Long status lines must not widen the window; the full text is in the tooltip.
        self.status.bind_property("label", self.status, "tooltip-text")
        status_row.append(self.status)
        status_row.append(self._build_view_controls())
        main.append(status_row)
        paned.set_end_child(main)

        for target in (self.drop_zone, self.orig_canvas, self.canvas):
            drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
            drop.connect("drop", self.on_drop)
            target.add_controller(drop)
        return sidebar

    def _build_view_controls(self) -> Gtk.Widget:
        """Zoom out / zoom level menu / zoom in, and how the vector is shown."""
        box = Gtk.Box(spacing=8, visible=False)
        zoom = Gtk.Box(css_classes=["linked"])
        out = Gtk.Button(label="\u2212", tooltip_text="Zoom out (Ctrl+\u2212)",
                         action_name="win.zoom-out")
        self.zoom_btn = Gtk.MenuButton(label="Fit", tooltip_text="Zoom level",
                                       css_classes=["zoom-level"])
        pop_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for label, action in [("Fit (Ctrl+0)", "win.zoom-fit")] + [
                (f"{v * 100:.0f}%" + (" (Ctrl+1)" if v == 1 else ""), f"win.zoom-set({float(v)})")
                for v in ZOOM_MENU]:
            item = Gtk.Button(label=label, css_classes=["flat"])
            item.set_detailed_action_name(action)
            item.get_child().set_xalign(0)
            pop_box.append(item)
        popover = Gtk.Popover(child=pop_box)
        for item in pop_box:
            item.connect("clicked", lambda *_: popover.popdown())
        self.zoom_btn.set_popover(popover)
        zin = Gtk.Button(label="+", tooltip_text="Zoom in (Ctrl++)", action_name="win.zoom-in")
        for w in (out, self.zoom_btn, zin):
            zoom.append(w)
        box.append(zoom)
        modes = Gtk.DropDown.new_from_strings([label for _m, label in Canvas.VIEW_MODES])
        modes.set_selected([m for m, _l in Canvas.VIEW_MODES].index(self.canvas.mode))
        modes.set_tooltip_text("How the vector preview is shown (the export is not affected)")
        modes.connect("notify::selected", self._on_view_mode)
        box.append(modes)

        for name, cb in (("zoom-in", lambda *_: self.view.step(+1)),
                         ("zoom-out", lambda *_: self.view.step(-1)),
                         ("zoom-fit", lambda *_: self.view.zoom_to(None))):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
        act = Gio.SimpleAction.new("zoom-set", GLib.VariantType.new("d"))
        act.connect("activate", lambda _a, v: self.view.zoom_to(v.get_double()))
        self.add_action(act)
        self.view_controls = box
        return box

    def _on_view_mode(self, dropdown, _pspec):
        mode = Canvas.VIEW_MODES[dropdown.get_selected()][0]
        self.canvas.set_mode(mode)
        self.config["view_mode"] = mode
        save_config(self.config)

    def _view_changed(self):
        self.zoom_btn.set_label(self.view.label())
        for c in (self.orig_canvas, self.canvas):
            c.queue_draw()
            c.update_cursor()

    def _build_trace_card(self) -> Gtk.Widget:
        """Progress card centered over the previews while a trace runs."""
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, visible=False,
                       halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                       css_classes=["trace-card"])
        card.append(Gtk.Label(label="TRACING IMAGE…", css_classes=["card-title"]))
        self.progress_bar = GlowBar()
        card.append(self.progress_bar)
        self.progress_pct = Gtk.Label(css_classes=["card-pct"])
        card.append(self.progress_pct)
        row = Gtk.Box(spacing=16, margin_top=4, halign=Gtk.Align.START)
        self.card_spinner = RingSpinner()
        row.append(self.card_spinner)
        lines = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self.card_stage = Gtk.Label(xalign=0, width_chars=24, max_width_chars=30,
                                    css_classes=["card-stage"],
                                    ellipsize=Pango.EllipsizeMode.END)
        self.card_detail = Gtk.Label(xalign=0, css_classes=["card-detail"],
                                     ellipsize=Pango.EllipsizeMode.END, max_width_chars=30)
        lines.append(self.card_stage)
        lines.append(self.card_detail)
        row.append(lines)
        card.append(row)
        cancel = Gtk.Button(label="Cancel", halign=Gtk.Align.CENTER, margin_top=8)
        cancel.connect("clicked", self.on_cancel_trace)
        card.append(cancel)
        self.trace_card = card
        self._card_timer = 0
        return card

    def _build_drop_zone(self) -> Gtk.Widget:
        """First screen: a folder-upload icon and "Drag and drop an image here".
        Icon and text together are also a button that opens the file dialog."""
        self.drop_zone = Gtk.Box(css_classes=["drop-zone"], hexpand=True, vexpand=True)
        btn = Gtk.Button(css_classes=["flat", "drop-button"], halign=Gtk.Align.CENTER,
                         valign=Gtk.Align.CENTER, hexpand=True,
                         tooltip_text="Choose an image…")
        btn.set_cursor(Gdk.Cursor.new_from_name("pointer"))
        btn.connect("clicked", self.on_open)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        icon = Gtk.DrawingArea(content_width=64, content_height=52, halign=Gtk.Align.CENTER)
        icon.set_draw_func(_draw_upload_icon)
        inner.append(icon)
        inner.append(Gtk.Label(label="Drag and drop an image here", css_classes=["drop-label"]))
        btn.set_child(inner)
        self.drop_zone.append(btn)
        self.drop_zone.connect("realize", self._update_drop_tint)
        settings = Gtk.Settings.get_default()
        for prop in ("gtk-theme-name", "gtk-application-prefer-dark-theme"):
            settings.connect(f"notify::{prop}",
                             lambda *_: GLib.idle_add(lambda: self._update_drop_tint() or False))
        return self.drop_zone

    def _update_drop_tint(self, *_):
        """A dark tint suits dark themes (as in the design); light themes get a
        faint one. Dark text color = light theme."""
        fg = self.drop_zone.get_color()
        light = (fg.red + fg.green + fg.blue) / 3 < 0.5
        if self.drop_zone.has_css_class("light") != light:
            (self.drop_zone.add_css_class if light else self.drop_zone.remove_css_class)("light")

    def _build_presets(self, box):
        box.append(_heading("Preset"))
        grid = _grid()
        self.preset_btns = []
        for i, p in enumerate(P.PRESETS):
            btn = thumb_button(f"preset_{p.slug}", p.name, p.name, wrap=True)
            btn.connect("toggled", self._on_preset_clicked, i)
            grid.append(btn)
            self.preset_btns.append(btn)
        box.append(grid)
        self.custom_lbl = Gtk.Label(label="Custom settings", xalign=0, visible=False,
                                    css_classes=["dim-label"])
        box.append(self.custom_lbl)

    def _build_modes(self, box):
        box.append(_separator())
        box.append(_heading("Mode"))
        grid = _grid()
        self.mode_btns = []
        for i, m in enumerate(P.MODES):
            btn = thumb_button(f"mode_{m.id}", m.name, m.hint, wrap=False)
            btn.connect("toggled", self._on_mode_clicked, i)
            grid.append(btn)
            self.mode_btns.append(btn)
        box.append(grid)
        self.mode_hint = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label", "caption"])
        box.append(self.mode_hint)

    def _add(self, box, setting: Setting) -> Setting:
        self.settings[setting.name] = setting
        box.append(setting.row)
        return setting

    def _build_advanced(self, box):
        ch = self._on_setting_changed
        add = lambda s: self._add(box, s)  # noqa: E731
        d = te.TraceOptions()  # defaults

        box.append(_separator())
        box.append(_heading("Settings"))
        add(SliderSetting("threshold", "Threshold", 0.0, 1.0, 0.01, d.threshold, ch))
        add(SliderSetting("quant_colors", "Colors", 2, 32, 1, d.quant_colors, ch, digits=0))
        add(SliderSetting("scans", "Max colors", 2, 128, 1, d.scans, ch, digits=0))
        add(SliderSetting("stroke_width", "Stroke width (0 = auto)", 0.0, 30.0, 0.25,
                          d.stroke_width, ch))
        add(CheckSetting("invert", "Invert image", d.invert, ch))
        add(CheckSetting("smooth", "Smooth (blur before scanning)", d.smooth, ch))
        add(CheckSetting("stack", "Stack scans", d.stack, ch))
        add(CheckSetting("remove_background", "Remove background", d.remove_background, ch))
        add(SliderSetting("merge_de", "Merge similar colors (ΔE)", 1.0, 25.0, 0.5, d.merge_de,
                          ch, digits=1))
        add(EntrySetting("palette", "Fixed palette (optional, hex colors)", d.palette, ch,
                         placeholder="#1b1b1b, #e0c088, #5a7d3c"))
        add(CheckSetting("cleanup", "Clean up anti-aliasing colors (logos)", d.cleanup, ch))
        add(SliderSetting("merge_below", "Clean up colors under (% of image)", 0.0, 10.0, 0.1,
                          d.merge_below, ch, digits=1))

        box.append(_separator())
        box.append(_heading("Quality"))
        add(ChoiceSetting("upscale", "Upscale before tracing",
                          [("Auto", 0), ("1× (none)", 1)]
                          + [(f"{n}×", n) for n in range(2, te.MAX_SCALE + 1)], ch))
        ai = te.ai_upscalers()
        add(ChoiceSetting("upscaler", "Upscaler",
                          [("Lanczos (fast)", "lanczos")] + [(f"{n} (AI, GPU)", n) for n in ai],
                          ch))
        hint = te.install_hint("ai")
        if not ai and hint:
            box.append(Gtk.Label(label=f"For AI upscaling {hint}.", xalign=0, wrap=True,
                                 css_classes=["dim-label"], selectable=True))
        add(CheckSetting("keep_transparency", "Keep transparency", d.keep_transparency, ch))
        add(SliderSetting("edge_smooth", "Edge smoothing", 0.0, 3.0, 0.05, d.edge_smooth, ch))
        add(SliderSetting("denoise", "Denoise (JPEG noise)", 0.0, 3.0, 0.1, d.denoise, ch,
                          digits=1))

        box.append(_separator())
        box.append(_heading("Text (OCR)"))
        add(CheckSetting("ocr", "Recognize text → editable SVG text", d.ocr, ch))
        add(SliderSetting("ocr_min_conf", "Min. OCR confidence", 30, 95, 1, d.ocr_min_conf, ch,
                          digits=0))
        add(EntrySetting("font_family", "Font family", d.font_family, ch,
                         empty_value=te.DEFAULT_FONT))
        ok, msg = te.ocr_status()
        box.append(Gtk.Label(label=msg, xalign=0, wrap=True, css_classes=["dim-label"],
                             selectable=True, visible=not ok))

        box.append(_separator())
        box.append(_heading("Options"))
        add(SliderSetting("speckles", "Suppress speckles (px)", 0, 50, 1, d.speckles, ch,
                          digits=0))
        add(SliderSetting("noise_speckles", "Suppress low-contrast speckles (px)", 0, 50, 1,
                          d.noise_speckles, ch, digits=0))
        add(SliderSetting("smooth_corners", "Smooth corners", 0.0, 1.34, 0.01,
                          d.smooth_corners, ch))
        add(CheckSetting("square_corners", "Keep square corners sharp", d.square_corners, ch))
        add(CheckSetting("optimize_enabled", "Optimize paths", d.optimize_enabled, ch))
        add(SliderSetting("optimize", "Optimize tolerance", 0.0, 5.0, 0.05, d.optimize, ch))

        box.append(_separator())
        self.live = Gtk.CheckButton(label="Live preview", active=True)
        box.append(self.live)
        update = Gtk.Button(label="Update preview")
        update.connect("clicked", lambda *_: self.retrace())
        box.append(update)

    # ---- state changes ----
    @contextlib.contextmanager
    def quiet(self):
        """Programmatic widget changes inside this block don't count as user
        edits (no 'custom' marking, no retrace)."""
        self._quiet_depth += 1
        try:
            yield
        finally:
            self._quiet_depth -= 1

    def _select_mode(self, idx):
        self.mode_idx = idx
        with self.quiet():
            for i, b in enumerate(self.mode_btns):
                b.set_active(i == idx)

    def _select_preset(self, idx):
        self.preset_idx = idx
        with self.quiet():
            for i, b in enumerate(self.preset_btns):
                b.set_active(i == idx)
        self.custom_lbl.set_visible(idx is None)

    def apply_preset(self, idx):
        preset = P.PRESETS[idx]
        with self.quiet():
            self._select_preset(idx)
            for name, value in preset.options.items():
                if name == "mode":
                    self._select_mode(P.mode_index(value))
                else:
                    self.settings[name].set(value)
        self._update_visibility()
        self.schedule()

    def _update_visibility(self):
        mode = P.MODES[self.mode_idx]
        self.mode_hint.set_label(mode.hint)
        for name, s in self.settings.items():
            visible = name not in P.MODE_DEPENDENT or name in mode.settings
            if name in P.REQUIRES:
                visible = visible and bool(self.settings[P.REQUIRES[name]].get())
            s.row.set_visible(visible)

    def _on_preset_clicked(self, _btn, idx):
        if not self._quiet_depth:
            self.apply_preset(idx)

    def _on_mode_clicked(self, _btn, idx):
        if self._quiet_depth:
            return
        self._select_mode(idx)
        self._select_preset(None)
        self._update_visibility()
        self.schedule()

    def _on_setting_changed(self, name):
        if self._quiet_depth:
            return
        self._select_preset(None)
        if name in P.REQUIRES.values():
            self._update_visibility()
        self.schedule()

    def _on_level_toggled(self, btn):
        advanced = btn.get_active()
        self.adv_box.set_visible(advanced)
        self.config["advanced"] = advanced
        save_config(self.config)

    def options(self) -> te.TraceOptions:
        return te.TraceOptions(mode=P.MODES[self.mode_idx].id,
                               **{name: s.get() for name, s in self.settings.items()})

    # ---- tracing ----
    def schedule(self):
        if not self.image or not self.live.get_active():
            return
        if self._debounce_id:
            GLib.source_remove(self._debounce_id)
        self._debounce_id = GLib.timeout_add(DEBOUNCE_MS, self._debounced)

    def _debounced(self):
        self._debounce_id = 0
        self.retrace()
        return False

    def retrace(self):
        if not self.image:
            return
        opts = self.options()
        self._trace_mode = opts.mode
        self.worker.submit(self.image, opts)
        self.busy = True
        self._show_progress(0.0, "Starting")
        # First trace: show the card at once. Retraces (slider drags) are usually
        # quick, so the card only appears if one takes a while.
        if self.canvas.result is None:
            self._show_card()
        elif not self.trace_card.get_visible() and not self._card_timer:
            self._card_timer = GLib.timeout_add(CARD_DELAY_MS, self._show_card)

    def _show_card(self):
        self._card_timer = 0
        if self.busy:
            self.trace_card.set_visible(True)
            self.card_spinner.start()
        return False

    def _hide_card(self):
        if self._card_timer:
            GLib.source_remove(self._card_timer)
            self._card_timer = 0
        self.trace_card.set_visible(False)
        self.card_spinner.stop()

    def _show_progress(self, fraction, label, layer=None):
        pct = round(fraction * 100)
        r, g, b = progress_color(fraction)
        self.progress_bar.set_fraction(fraction)
        self.progress_pct.set_markup(
            f'<b><span foreground="#{r:02x}{g:02x}{b:02x}">{pct}%</span></b> Completed')
        stage, detail = _stage_lines(label, layer, self._trace_mode)
        self.card_stage.set_label(stage)
        self.card_detail.set_label(detail)
        self.card_detail.set_visible(bool(detail))
        self.status.set_label(f"{label}…")

    def on_cancel_trace(self, *_):
        self.worker.cancel()
        self.busy = False
        self._hide_card()
        self.status.set_label("Tracing cancelled — change a setting or press Update preview"
                              if self.live.get_active() else "Tracing cancelled")

    def _trace_progress(self, gen, fraction, label, layer):
        if gen == self.worker.generation and self.busy:
            self._show_progress(fraction, label, layer)
        return False

    def _trace_done(self, gen, res, err):
        if gen != self.worker.generation:
            return False  # a newer request is on its way
        self.busy = False
        self._hide_card()
        if err is not None:
            self.status.set_label(f"Error: {err}")
            return False
        self.canvas.result = res
        self.canvas.queue_draw()
        has = res.path_count > 0 or bool(res.texts)
        self.export_btn.set_sensitive(has)
        self.copy_btn.set_sensitive(has)
        parts = [f"{os.path.basename(self.image_path)} — {res.width}×{res.height}px "
                 f"(traced at {res.scale}×)",
                 f"{len(res.layers)} colors, {res.path_count} paths, {res.node_count} nodes"
                 + (f", {len(res.texts)} text lines" if res.texts else "")]
        self.status.set_label(" — ".join(parts + res.warnings))
        return False

    # ---- file handling ----
    def load(self, path):
        try:
            img = te.load_image(path)
        except (OSError, ValueError) as e:
            self.status.set_label(f"Could not open {path}: {e}")
            return
        self.image, self.image_path = img, path
        self.view_stack.set_visible_child_name("previews")
        self.view_controls.set_visible(True)
        self.view.reset(img.size)
        self.canvas.result = None
        self.canvas.set_original(img)
        self.orig_canvas.set_original(img)
        self.set_title(f"Open Image Tracer — {os.path.basename(path)}")
        self.retrace()

    def on_drop(self, _target, value, _x, _y):
        if value and value.get_path():
            self.load(value.get_path())
            return True
        return False

    def on_open(self, *_):
        dlg = Gtk.FileDialog(title="Open image")
        f = Gtk.FileFilter(name="Images")
        for p in IMAGE_PATTERNS:
            f.add_pattern(p)
            f.add_pattern(p.upper())
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(f)
        dlg.set_filters(filters)
        dlg.set_default_filter(f)

        def done(d, r):
            try:
                file = d.open_finish(r)
            except GLib.Error:
                return  # cancelled
            if file:
                self.load(file.get_path())

        dlg.open(self, None, done)

    def on_export(self, *_):
        if not self.result:
            return
        dlg = Gtk.FileDialog(title="Export SVG")
        dlg.set_initial_name(os.path.splitext(os.path.basename(self.image_path))[0] + ".svg")
        dlg.set_initial_folder(Gio.File.new_for_path(os.path.dirname(self.image_path)))
        svg = self.result.to_svg()

        def done(d, r):
            try:
                file = d.save_finish(r)
            except GLib.Error:
                return  # cancelled
            if not file:
                return
            path = file.get_path()
            try:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(svg)
            except OSError as e:
                self.status.set_label(f"Could not save {path}: {e.strerror}")
                Gtk.AlertDialog(message="Could not save the SVG",
                                detail=f"{path}\n\n{e.strerror or e}").show(self)
                return
            self.status.set_label(f"Saved {path}")

        dlg.save(self, None, done)

    def on_copy(self, *_):
        if self.result:
            self.get_clipboard().set(self.result.to_svg())
            self.status.set_label("SVG copied to clipboard")


SAMPLE = os.path.join(HERE, "assets", "samples", "ui.jpg")


class SelfTest:
    """`--self-test OUTDIR`: open the real window, trace the bundled sample with
    the OCR preset, save the SVG, a picture of the window and a report, then
    quit (exit code 1 on failure). Used to check packaged builds on every OS."""

    def __init__(self, app, outdir):
        self.app, self.outdir, self.ok = app, outdir, False
        self.deadline = GLib.get_monotonic_time() + 180 * 1_000_000

    def start(self, win):
        os.makedirs(self.outdir, exist_ok=True)
        win.load(SAMPLE)
        win.apply_preset(next(i for i, p in enumerate(P.PRESETS) if p.options.get("ocr")))
        GLib.timeout_add(500, self._poll, win)

    def _poll(self, win):
        done = win.result is not None and win.worker.generation and not win.busy
        if not done and GLib.get_monotonic_time() < self.deadline:
            return True
        self._finish(win)
        return False

    def _finish(self, win):
        import platform
        res = win.result
        ocr_ok, ocr_msg = te.ocr_status()
        lines = [f"platform: {platform.platform()}", f"python: {sys.version.split()[0]}",
                 f"gtk: {Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}",
                 f"potrace: {te.potrace_status()[1]}", f"ocr: {ocr_ok} ({ocr_msg})",
                 f"status: {win.status.get_label()}"]
        if res is not None:
            lines += [f"paths: {res.path_count}", f"texts: {[t.text for t in res.texts]}",
                      f"warnings: {res.warnings}"]
            with open(os.path.join(self.outdir, "self-test.svg"), "w", encoding="utf-8") as fh:
                fh.write(res.to_svg())
        self.ok = res is not None and res.path_count > 0 and (not ocr_ok or len(res.texts) > 0)
        lines.append(f"result: {'PASS' if self.ok else 'FAIL'}")
        with open(os.path.join(self.outdir, "self-test.txt"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        print("\n".join(lines), flush=True)
        try:  # picture of the window, rendered by GTK itself
            p = Gtk.WidgetPaintable.new(win)
            snap = Gtk.Snapshot()
            p.snapshot(snap, win.get_width(), win.get_height())
            node = snap.to_node()
            if node is not None:
                win.get_native().get_renderer().render_texture(node, None).save_to_png(
                    os.path.join(self.outdir, "self-test.png"))
        except Exception as e:  # noqa: BLE001 - a missing picture must not hide the result
            print(f"window snapshot failed: {e}", flush=True)
        self.app.quit()


class TracerApp(Gtk.Application):
    def __init__(self, self_test_dir=None):
        flags = Gio.ApplicationFlags.HANDLES_OPEN
        if self_test_dir:
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(application_id=P.APP_ID, flags=flags)
        self.self_test = SelfTest(self, self_test_dir) if self_test_dir else None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(display, css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        # App icon: works from the project folder too, before tools/install_desktop.py.
        Gtk.IconTheme.get_for_display(display).add_search_path(ICON_DIR)
        Gtk.Window.set_default_icon_name(P.APP_ID)
        for action, keys in (("win.zoom-in", ["<Primary>plus", "<Primary>equal", "<Primary>KP_Add"]),
                             ("win.zoom-out", ["<Primary>minus", "<Primary>KP_Subtract"]),
                             ("win.zoom-fit", ["<Primary>0", "<Primary>KP_0"]),
                             ("win.zoom-set(1.0)", ["<Primary>1", "<Primary>KP_1"])):
            self.set_accels_for_action(action, keys)

    def _window(self) -> TracerWindow:
        win = self.props.active_window or TracerWindow(self)
        win.present()
        return win

    def do_activate(self):
        win = self._window()
        if self.self_test:
            self.self_test.start(win)

    def do_open(self, files, _n, _hint):
        win = self._window()
        if files:
            win.load(files[0].get_path())


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if "--self-test" in argv:
        i = argv.index("--self-test")
        outdir = argv[i + 1] if i + 1 < len(argv) else "self-test-output"
        app = TracerApp(self_test_dir=outdir)
        app.run(argv[:1])
        return 0 if app.self_test.ok else 1
    return TracerApp().run(argv)


if __name__ == "__main__":
    sys.exit(main())
