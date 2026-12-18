# Research findings, round 1 (2026-12-18)

Scope: logo designers, UI designers, screenshot conversion (user's
decision). Baseline: v0.1.4. Corpus: 42 of the user's own images (16 logos,
12 UI designs, 14 screenshots), kept private in ~/.cache/oit-research/ and
not committed. Benchmark: `tools/benchmark.py`.

## 1. Benchmark baseline (v0.1.4)

68 traces (each image with the presets suited to its group), each in its
own process with a 6 GB / 300 s limit. None failed. Diff = mean absolute
RGB difference (0–255) between the source on white and the rendered SVG.

| group | preset | n | diff median / max | time median / max | peak memory | SVG median / max |
|---|---|---|---|---|---|---|
| logos | Logo | 16 | 4.8 / 16.3 | 2.9 s / 66.7 s | 1.6 GB | 19 / 141 KB |
| UI designs | Logo | 12 | 4.6 / 10.7 | 2.0 s / 9.0 s | 0.6 GB | 43 / 276 KB |
| UI designs | Screenshot | 12 | 3.5 / 7.2 | 2.7 s / 26.9 s | 1.7 GB | 602 KB / 6.6 MB |
| screenshots | Screenshot | 14 | 3.9 / 55.5 | 3.1 s / 6.5 s | 0.6 GB | 1.3 / 5.6 MB |
| screenshots | Screenshot + OCR | 14 | 5.7 / 55.5 | 5.6 s / 13.6 s | 0.6 GB | 453 / 892 KB |

What the contact sheets show (judged by eye, worst-area crops at 4×):

**Logos**
- Flat logos come out well (LiberNT 1.66, fuel/plug icon 0.39, "مسلم"
  0.56, chart 0.38).
- **Gradients and glows are the main failure.** Gradient strokes and
  fills become 2–4 flat bands; glows vanish (the "a" app icon 6.3 / 11.9,
  social banner, the gradient bar #102, our own app icon 15.0). Thin
  gradient strokes break into separate pieces (pen-logo curves #60/#63).
  `tools/gradient_trace.py` already handles this but is not in the app.
- Small or detailed emblems (240 px calligraphy seal 16.3, 96 px book
  logo 12.5) lose detail at 8 colours.
- Speed: a 6392×3356 banner took 67 s, 45 s of it in "Sorting edge
  pixels"; a 2400×1792 logo spent 21 s in "Finding colors".

**UI designs**
- The **Logo preset destroys small text** in mockups (diff 6–11: words
  become dashes and dots), and drops thin details (map, avatar).
- The **Screenshot preset keeps text readable** but produces 20 000–280 000
  nodes and 0.6–6.6 MB SVGs — not something a designer can edit.
- Neither gives editable structure: cards, buttons and pills are freehand
  curves merged per colour. A UI preset is missing (keep small text,
  far fewer nodes, real rectangles/circles).

**Screenshots**
- Without OCR, text is readable but slightly blotchy at 4× zoom; files
  are large (1–5.6 MB).
- With OCR, text is crisp and files are 2–6× smaller, but **OCR errors
  are visible**: icons read as letters (VLC cone → "A"), garbage strings
  ("[Uesa"), wrong numbers ("100 K-u"), sometimes a wrong font size.
  There is no way to review or fix recognised text before export.
- **Bug:** a dark menu with 95 % opacity (alpha 242) traced as light grey
  (diff 55.5). Colours are sampled only from pixels with alpha ≥ 250
  (`_quantize`), so a slightly transparent image has almost no samples.
  Fix: sample relative to the image's own maximum alpha.
- OCR is the slowest stage (6–10 s of 10–14 s).

Note: the time numbers were measured while other programs used the CPU;
compare runs on the same machine only.


## 2. How other tracers work (published documentation only)

| | Illustrator Image Trace | Vectorizer.AI | Inkscape Trace Bitmap | VTracer | Open Image Tracer 0.1.4 |
|---|---|---|---|---|---|
| Automatic settings | "Auto-Color" preset analyses the image and picks settings; source clean-up (blur etc.) chosen automatically | fully automatic | no | no | no (user picks a preset) |
| Compare / view modes | tracing result, source image, outlines, outlines with source; hold the View control to see the source | single or side-by-side view, zoom and pan | small preview; a forum thread asks for zoom; a 1.4 bug says the preview ignores some options | none (library / CLI) | fixed side-by-side, no zoom |
| Colour control | Colors slider (simplicity ↔ accuracy) | choose the exact number of colours; colour picker to merge or split colours | number of scans; brightness / colours / greys | colour precision, layer difference | max colours; hex palette text field |
| Geometry | Corners slider; "Snap curves to lines" straightens near-straight curves and snaps near 0°/90° lines exactly | automatic | potrace options | corner threshold, spline / polygon / pixel modes | Smooth corners; new "Keep square corners sharp" |
| Output structure | stacked or abutting shapes | — | one object per scan | stacked or cut-out | one path per colour, stacked |
| Large images | warns above 1500 px, slower | — | — | — | no warning; Screenshot preset always upscales 4× |
| Gradients | gradient detection since 29.0 | — | no | no | no (tools/gradient_trace.py only) |

CorelDRAW PowerTRACE (for colour editing): sorts the result's colours by
similarity and merges selected colours. Vector Magic: its own help pages did
not turn up in this round's search; not compared.

What we lack that the others offer, for our three users:
1. **Zoom, pan and view modes** (Illustrator, Vectorizer.AI): source,
   result, outlines over the source.
2. **Colour editing after tracing** (Vectorizer.AI, PowerTRACE): exact
   colour count, merge colours, pick colours from the image.
3. **Automatic settings** (Illustrator Auto-Color, Vectorizer.AI).
4. **Snap to straight lines and exact angles** (Illustrator) — partly
   covered by the new square-corner option.
5. **Warnings / sensible limits for large images** (Illustrator).

Sources: Adobe Help "Image Trace panel options", "Image Trace presets",
"Optimize results using Image Trace"; CreativePro and 10Web reviews of
Vectorizer.AI; Inkscape manual "Tracing an Image", Inkscape GitLab issue
11719, Inkscape forum "possible to zoom in preview window"; VTracer README
and docs.rs; CorelDRAW help "Adjust colors in traced results".

## 3. Usability walkthrough (the three users' tasks)

**Logo designer: logo → clean SVG.**
- Best case 2 steps (drop the file, Export). The default trace is right
  only for simple logos.
- When it is not (LiberNT banner): the user must open Advanced, know that
  a fixed palette, Upscale 4× and corner options exist, and type hex
  colours. There is no colour picker and no way to drop or merge one
  colour.
- Flaws (bevelled corners, a lumpy dot, stray specks) cannot be seen: the
  previews cannot be zoomed. The user had to inspect the SVG in another
  program.

**UI designer: mockup → editable layers.**
- The SVG has one `<path>` per colour: every button, card and icon of one
  colour is a single shape. Moving one card in Figma or Inkscape means
  breaking the path apart first.
- Rounded rectangles and circles come out as freehand curves, not as
  `<rect rx>` / `<circle>`; their sizes are not exact numbers.
- Text becomes editable only with the "Screenshot + OCR" preset, which is
  not offered for mockups and is slow.
- No grouping or layer names; no export of a single colour or region.

**Screenshot conversion: screenshot → SVG with real text.**
- Pick "Screenshot + OCR"; OCR is the slow stage (tens of seconds, see
  benchmark).
- The Screenshot preset always upscales 4×: a 1920 px screenshot becomes
  7680 px wide before tracing (time and memory, see benchmark).

**General.**
- No keyboard shortcuts (open, export, copy, zoom).
- Only Simple/Advanced is remembered: not the last folder, preset or window
  size.
- Setting names come from potrace ("Smooth corners", "Optimize tolerance",
  "Suppress speckles") without a word on what they change.
- Export is SVG only (no PDF/EPS/PNG) and the whole image only.

## 4. Zoomable view: design notes

Measured: drawing a 11 000–13 000-node trace with the app's own cairo code
takes 10–44 ms per frame at 1–16× zoom (while the benchmark was running on
the same machine). Fine for occasional redraws, too slow for smooth panning
of heavy traces; cache the rendered view while panning.

Proposed behaviour (combines the patterns above):
- Both previews share **one zoom and position**, so the same spot is always
  side by side.
- Zoom: Ctrl+scroll and touchpad pinch around the pointer; +, −, 0 (fit),
  1 (100 %) keys; a zoom menu/indicator in the status row. Pan: drag,
  scroll, or space+drag.
- Image smoothing off at high zoom for the source (pixels visible), so
  edge problems are judged against real pixels.
- **View modes** for the Vector pane: Fill (today), Outlines (paths
  only, optional node dots), Outlines over source. Later: an overlay
  slider mode (source and vector in one pane, a split handle).
- Rendering: cache the vector at the current zoom for the visible area
  plus a margin; pan by moving the cached image; re-render after zoom
  stops (debounced).
