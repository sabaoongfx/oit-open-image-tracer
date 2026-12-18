# Roadmap v0.2 (order approved by the user, 2026-12-18)

Based on `docs/research/findings-round1.md`. Users: logo designers, UI
designers, screenshot conversion. Order = value for those users ÷ effort.
Each item says how we check it. Nothing beyond item 1 is built before the
user approves this list.

## 1. Zoomable view (decided by the user) — built 2026-12-18, not released
- One shared zoom and position for "Image" and "Vector".
- Ctrl+scroll / pinch around the pointer; keys + − 0 (fit) 1 (100 %);
  drag or scroll to pan; zoom level shown and settable in the status row.
- Source drawn without smoothing above 100 % (real pixels visible).
- Vector view modes: Fill, Outlines, Outlines over source.
- Cached rendering while panning; redraw after zoom settles.
- Check: 11 000-node trace pans without stutter; zoom state survives a
  retrace; works with mouse, touchpad, keyboard; self-test picture.

## 2. Bug: slightly transparent images trace with wrong colours
- Sample colours relative to the image's maximum alpha (`_quantize`).
- Check: menu screenshot #194 diff 55 → < 5; golden tests unchanged.

## 3. Smooth gradients for logos
- Bring `tools/gradient_trace.py` into the app as a mode/option
  ("Smooth gradients"), with glow support.
- Check: gradient logos in the corpus (#60, #63, #71, #94, #102, #172,
  #249) — diff down, no banding by eye.

## 4. UI-design preset and editable structure
- New "UI design" preset: keeps small text, far fewer nodes than
  Screenshot.
- Output options: one shape per object (not one path per colour),
  rectangles/rounded rectangles/circles detected and written as `<rect>` /
  `<circle>`, grouped and named layers.
- Check: mockups #26, #31, #127, #181, #232 — text readable, < 100 KB,
  cards movable in Inkscape/Figma.

## 5. Colour editing after tracing
- Palette strip under the result: click a colour to merge it into
  another, remove it, or pick a replacement; eyedropper from the image;
  exact colour count.
- Check: LiberNT-type task needs no typed hex codes.

## 6. OCR review
- List of recognised text items; click to see it on the image, edit or
  drop it; skip items that are mostly icons.
- Check: no visible OCR errors left in #129, #141, #166 after review.

## 7. Speed and size
- "Sorting edge pixels" and "Finding colors" on large images (67 s and
  21 s cases); Screenshot preset upscale chosen by image size instead of
  always 4×; warn above a size limit.
- Check: benchmark times halved for the slowest cases, results unchanged.

## 8. Everyday polish
- Keyboard shortcuts (Ctrl+O, Ctrl+S/E, Ctrl+C copy SVG, zoom keys).
- Remember last folder, preset and window size.
- Short explanations for potrace-named settings.
- Export PNG/PDF; export selected colours only.

Run `tools/benchmark.py` before and after every engine item and keep the
CSV in ~/.cache/oit-research (not in git).
