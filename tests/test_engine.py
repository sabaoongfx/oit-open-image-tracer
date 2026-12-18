# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression tests. Run from the project folder:

    python3 -m unittest discover -s tests -v

Golden results for the sample images live in tests/golden.json; after an
intended change in output, regenerate them with

    UPDATE_GOLDEN=1 python3 -m unittest discover -s tests
"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest
import xml.etree.ElementTree as ET

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import presets as P  # noqa: E402
import trace_engine as te  # noqa: E402

SAMPLES = os.path.join(ROOT, "assets", "samples")
THUMBS = os.path.join(ROOT, "assets", "thumbs")
GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "golden.json")
FIELDS = {f.name for f in dataclasses.fields(te.TraceOptions)}


def sample(name):
    return te.load_image(os.path.join(SAMPLES, name))


def summary(result: te.TraceResult) -> dict:
    return {"colors": ["#%02x%02x%02x" % layer.color for layer in result.layers],
            "paths": result.path_count, "nodes": result.node_count,
            "texts": [t.text for t in result.texts]}


def golden_cases():
    """name -> (sample file, TraceOptions)."""
    cases = {f"mode_{m.id}": ("cartoon.png", te.TraceOptions(mode=m.id)) for m in P.MODES}
    for p in P.PRESETS:
        if p.options.get("ocr"):
            continue  # OCR output depends on the installed tesseract; tested separately
        file = {"logo": "logo.png", "ui": "ui.jpg", "sketch": "sketch.png"}[p.sample]
        cases[f"preset_{p.slug}"] = (file, te.TraceOptions(**p.options))
    cases["palette"] = ("logo.png", te.TraceOptions(palette="#000, #fff, #2d6cdf"))
    cases["remove_background"] = ("cartoon.png", te.TraceOptions(remove_background=True))
    cases["no_stack"] = ("cartoon.png", te.TraceOptions(stack=False))
    return cases


class PresetConsistency(unittest.TestCase):
    def test_mode_ids_match_engine(self):
        self.assertEqual([m.id for m in P.MODES], list(te.MODE_IDS))

    def test_preset_options_are_engine_fields(self):
        for p in P.PRESETS:
            self.assertLessEqual(set(p.options), FIELDS, p.name)
            te.TraceOptions(**p.options)  # constructible

    def test_mode_settings_are_engine_fields(self):
        for m in P.MODES:
            self.assertLessEqual(set(m.settings), FIELDS, m.name)
        self.assertLessEqual(set(P.REQUIRES) | set(P.REQUIRES.values()), FIELDS)

    def test_every_option_has_a_thumbnail(self):
        names = [f"mode_{m.id}" for m in P.MODES] + [f"preset_{p.slug}" for p in P.PRESETS]
        for n in names:
            self.assertTrue(os.path.exists(os.path.join(THUMBS, n + ".png")), n)


class Golden(unittest.TestCase):
    def test_golden_results(self):
        got = {}
        for name, (file, opts) in golden_cases().items():
            res = te.trace(sample(file), opts)
            ET.fromstring(res.to_svg())  # well-formed SVG
            got[name] = summary(res)
        if os.environ.get("UPDATE_GOLDEN") or not os.path.exists(GOLDEN):
            with open(GOLDEN, "w", encoding="utf-8") as fh:
                json.dump(got, fh, indent=1)
            self.skipTest("golden results written")
        with open(GOLDEN, encoding="utf-8") as fh:
            want = json.load(fh)
        for name in want:
            with self.subTest(case=name):
                self.assertEqual(got[name], want[name])


class Engine(unittest.TestCase):
    def test_parse_palette(self):
        self.assertEqual(te.parse_palette("#1b1b1b, e0c088 #fff; 12345 #GGG"),
                         [(27, 27, 27), (224, 192, 136), (255, 255, 255)])

    def test_cancel_raises(self):
        with self.assertRaises(te.Cancelled):
            te.trace(sample("cartoon.png"), te.TraceOptions(), cancelled=lambda: True)

    def test_unknown_mode(self):
        with self.assertRaises(ValueError):
            te.trace(sample("cartoon.png"), te.TraceOptions(mode="nope"))

    def test_cache_key_sees_every_pixel(self):
        a = np.zeros((70, 70, 3), np.uint8)
        b = a.copy()
        b[1, 1] = 255  # a pixel the old every-7th-pixel key never looked at
        self.assertNotEqual(te._digest(a), te._digest(b))

    def test_memo(self):
        m = te._Memo()
        m.put("k", 1)
        self.assertEqual(m.get("k"), 1)
        self.assertIsNone(m.get("other"))

    def test_compact_path(self):
        layer = te.Layer((0, 0, 0), [te.Contour((1.0, 2.0), [("L", (3.0, 2.0)),
                                                             ("C", (3.0, 4.0, 1.0, 4.0, 1.0, 2.0))])])
        self.assertEqual(layer.svg_d(), "M1 2l2 0c0 2-2 2-2 0z")

    def test_open_contour_has_no_close(self):
        layer = te.Layer((0, 0, 0), [te.Contour((0.0, 0.0), [("L", (5.0, 0.0))], closed=False)],
                         stroke_width=2)
        self.assertNotIn("z", layer.svg_d())
        self.assertIn('fill="none"', te.TraceResult(10, 10, [layer]).to_svg())

    def test_unit_spaces(self):
        ink = np.zeros((10, 40), bool)
        ink[:, 0:6] = True  # "0"
        ink[:, 10:30] = True  # "MB" after a word-sized gap
        self.assertEqual(te._fix_unit_spaces("0MB", ink), "0 MB")
        tight = np.ones((10, 30), bool)
        self.assertEqual(te._fix_unit_spaces("4K", tight), "4K")

    def test_missing_ai_upscaler_warns(self):
        res = te.trace(sample("logo.png"), te.TraceOptions(upscale=2, upscaler="no-such-model"))
        self.assertTrue(any("not installed" in w for w in res.warnings))

    def test_transparency_kept(self):
        # Bottom layer is the blue square, not a white backdrop for the transparent area.
        kept = te.trace(sample("logo.png"), te.TraceOptions())
        self.assertEqual(summary(kept)["colors"][0], "#2d6cdf")
        flat = te.trace(sample("logo.png"), te.TraceOptions(keep_transparency=False))
        self.assertEqual(summary(flat)["colors"][0], "#ffffff")


def outline_points(contour, per_seg=8):
    """Points along a contour (curves sampled), for shape checks."""
    pts, p0 = [], contour.start
    for kind, seg in contour.segs:
        ts = np.linspace(0, 1, per_seg + 1)[1:]
        pts += [tuple(q) for q in te._seg_points(p0, kind, seg, ts)]
        p0 = seg[-2:]
    return np.array(pts)


def corner_gap(contour, corner):
    return float(np.hypot(*(outline_points(contour) - corner).T).min())


class SquareCorners(unittest.TestCase):
    @staticmethod
    def bevelled_square(cut=1.0):
        # 20 x 20 square at (10, 10) with each corner cut by `cut` px.
        c = cut
        pts = [(10 + c, 10), (30 - c, 10), (30, 10 + c), (30, 30 - c), (30 - c, 30),
               (10 + c, 30), (10, 30 - c), (10, 10 + c)]
        return te.Contour(pts[-1], [("L", p) for p in pts])

    def test_bevel_becomes_sharp(self):
        out = te._square_corners(self.bevelled_square())
        for corner in [(10, 10), (30, 10), (30, 30), (10, 30)]:
            self.assertLess(corner_gap(out, corner), 0.05, corner)

    def test_deep_cut_is_design(self):
        # A 4 px chamfer is beyond SQ_CUT_MAX: kept as drawn.
        sq = self.bevelled_square(cut=4.0)
        self.assertEqual(te._square_corners(sq), sq)

    def test_circle_unchanged(self):
        # Circle of radius 12 from four cubic arcs.
        r, k, cx, cy = 12.0, 0.5523 * 12.0, 20.0, 20.0
        segs = [("C", (cx + r, cy + k, cx + k, cy + r, cx, cy + r)),
                ("C", (cx - k, cy + r, cx - r, cy + k, cx - r, cy)),
                ("C", (cx - r, cy - k, cx - k, cy - r, cx, cy - r)),
                ("C", (cx + k, cy - r, cx + r, cy - k, cx + r, cy))]
        circle = te.Contour((cx + r, cy), segs)
        self.assertEqual(te._square_corners(circle), circle)

    def test_traced_square_and_discs(self):
        # Upscaling and edge smoothing round the square's corners; the option
        # makes them sharp and leaves discs of several sizes as they were.
        from PIL import Image, ImageDraw
        im = Image.new("RGB", (120, 60), "white")
        d = ImageDraw.Draw(im)
        d.rectangle((5, 5, 24, 24), fill="black")
        for x0, r in ((35, 10), (60, 6), (80, 15)):
            d.ellipse((x0, 5, x0 + 2 * r - 1, 5 + 2 * r - 1), fill="black")
        corners = [(5, 5), (25, 5), (25, 25), (5, 25)]
        boxes = {}
        for sq in (False, True):
            res = te.trace(im, te.TraceOptions(mode="multi_colors", square_corners=sq))
            black = [c for layer in res.layers if layer.color == (0, 0, 0)
                     for c in layer.contours]
            black.sort(key=lambda c: outline_points(c)[:, 0].min())
            gaps = [corner_gap(black[0], q) for q in corners]
            if sq:
                self.assertLess(max(gaps), 0.3)
            else:
                self.assertGreater(min(gaps), 0.5)
            boxes[sq] = [np.concatenate([outline_points(c).min(0), outline_points(c).max(0)])
                         for c in black[1:]]
        self.assertEqual(len(boxes[True]), 3)
        np.testing.assert_allclose(boxes[True], boxes[False], atol=0.01)


@unittest.skipUnless(te.ocr_available(), "tesseract with English data not installed")
class Ocr(unittest.TestCase):
    def test_screenshot_text(self):
        preset = next(p for p in P.PRESETS if p.options.get("ocr"))
        res = te.trace(sample("ui.jpg"), te.TraceOptions(**preset.options))
        texts = " | ".join(t.text for t in res.texts)
        for word in ("Task Manager", "App history", "Delete usage history", "Service", "13.5 MB"):
            self.assertIn(word, texts)
        ET.fromstring(res.to_svg())


def _display_available():
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk
        return Gtk.init_check()
    except (ImportError, ValueError):
        return False


@unittest.skipUnless(_display_available(), "no display for GTK")
class Gui(unittest.TestCase):
    """Presets drive the widgets, and the widgets produce the preset's options."""

    @classmethod
    def setUpClass(cls):
        os.environ["XDG_CONFIG_HOME"] = os.path.join(ROOT, "tests", ".config-tmp")
        import image_tracer
        from gi.repository import Gio
        cls.app = image_tracer.TracerApp()
        cls.app.set_flags(cls.app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)
        cls.win = image_tracer.TracerWindow(cls.app)

    def test_presets_round_trip(self):
        for i, p in enumerate(P.PRESETS):
            self.win.apply_preset(i)
            opts = self.win.options()
            for name, value in p.options.items():
                self.assertEqual(getattr(opts, name), value, f"{p.name}: {name}")
            self.assertEqual(self.win.preset_idx, i)

    def test_hand_change_means_custom(self):
        self.win.apply_preset(0)
        self.win.settings["scans"].set(20)  # emits like a user edit
        self.assertIsNone(self.win.preset_idx)
        self.assertEqual(self.win.options().scans, 20)

    def test_mode_visibility(self):
        self.win.apply_preset(0)  # full color
        self.assertTrue(self.win.settings["scans"].row.get_visible())
        self.assertFalse(self.win.settings["threshold"].row.get_visible())
        self.win.mode_btns[P.mode_index("brightness")].set_active(True)
        self.assertTrue(self.win.settings["threshold"].row.get_visible())
        self.assertFalse(self.win.settings["scans"].row.get_visible())

    def test_typed_value_is_clamped(self):
        s = self.win.settings["scans"]
        s.entry.set_text("999")
        s.entry.emit("activate")
        self.assertEqual(s.get(), 128)
        s.entry.set_text("abc")
        s.entry.emit("activate")
        self.assertEqual(s.entry.get_text(), "128")


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(_display_available(), "no display for GTK")
class ZoomView(unittest.TestCase):
    """Shared zoom/position of the previews (image_tracer.View)."""

    def view(self, image=(400, 200), pane=(232, 232)):
        import image_tracer
        v = image_tracer.View()
        v.size = pane
        v.reset(image)
        return v

    def to_screen(self, v, x, y):
        s, ox, oy = v.transform()
        return ox + x * s, oy + y * s

    def test_fit_centres_image(self):
        v = self.view()
        self.assertEqual(v.label(), "Fit")
        self.assertAlmostEqual(v.current_scale(), 0.5)  # (232 - 2*16) / 400
        self.assertEqual(self.to_screen(v, 200, 100), (116, 116))

    def test_zoom_keeps_point_under_pointer(self):
        v = self.view()
        px, py = 150.0, 120.0
        s, ox, oy = v.transform()
        ix, iy = (px - ox) / s, (py - oy) / s
        v.zoom_to(4.0, px, py)
        self.assertEqual(v.label(), "400%")
        sx, sy = self.to_screen(v, ix, iy)
        self.assertAlmostEqual(sx, px)
        self.assertAlmostEqual(sy, py)

    def test_pan_stops_at_image_edge(self):
        v = self.view()
        v.zoom_to(2.0)
        v.pan(10_000, 10_000)  # far to the top left
        sx, sy = self.to_screen(v, 0, 0)
        self.assertAlmostEqual(sx, v.PAD)  # left edge at the padding
        self.assertAlmostEqual(sy, v.PAD)
        v.pan(-10_000, -10_000)
        sx, sy = self.to_screen(v, 400, 200)
        self.assertAlmostEqual(sx, 232 - v.PAD)

    def test_steps_and_limits(self):
        v = self.view()
        v.step(+1)
        self.assertEqual(v.label(), "100%")
        v.step(-1)
        self.assertEqual(v.label(), "Fit")  # fit is one of the steps
        v.zoom_to(1000)
        self.assertEqual(v.label(), "6400%")
        v.zoom_to(0.001)
        self.assertEqual(v.label(), "Fit")  # never smaller than fit (or 100%)
        small = self.view(image=(20, 10))  # tiny icon: fit is 10x
        small.zoom_to(0.01)
        self.assertEqual(small.label(), "100%")
