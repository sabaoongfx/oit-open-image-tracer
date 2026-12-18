# Research plan: a better UI and better tracing

Status: started 2026-12-18 (see "Execution, round 1" below).

## Decisions (user, 2026-12-18)

- Users: **logo designers, UI designers, screenshot conversion.** Photos,
  line art for cutters, pixel art etc. are out of scope for this round.
- **Add a zoomable view** — a bigger layout change is accepted.
- Assumed until the user says otherwise: features stay local (no online
  services); the user's own images are used privately for testing and are
  never uploaded or committed; web tools are studied from their published
  documentation only.

## Execution, round 1

1. Corpus: pick ~30 images from ~/Downloads in three groups (logos, UI
   designs/mockups, screenshots), by looking at them; keep the list and all
   pictures of them outside git (~/.cache/oit-research/).
2. `tools/benchmark.py`: trace each corpus image with each relevant preset;
   record difference, nodes, size, time; write a CSV and contact sheets
   with zoomed worst-area crops. Run it for the v0.1.4 baseline and look at
   every sheet.
3. Comparison: potrace CLI (same engine, no app pipeline) and Inkscape on
   a subset; published documentation of Illustrator Image Trace,
   Vectorizer.AI, Vector Magic, VTracer for features and workflow.
4. Usability: walk the three users' tasks in the app (logo → clean SVG;
   UI mockup → editable layers; screenshot → SVG with real text), counting
   steps and noting guesses; check keyboard use and wording.
5. Zoom view research: how other tools compare source and result (zoom,
   pan, overlay, split slider, outline/node view); measure our drawing
   speed at high zoom on large traces.
6. Findings and roadmap: `docs/research/findings-round1.md` and
   `docs/roadmap-v0.2.md` with the zoomable view first, each item with an
   acceptance test. The user reviews the roadmap before building anything
   other than the zoom view.
Goal: find out, with evidence, which UI and engine changes would help users
most, then turn the best ones into a short, ordered roadmap for v0.2.

The plan has five tracks. Tracks 1 and 2 build the tools and evidence the
others rely on, so they come first.

---

## What we already know (starting hypotheses)

Seen in real use (the LiberNT banner, 2026-12-18) and in the code review:

- Defaults are not right for crisp logos: the Logo preset needed a fixed
  palette, Upscale 4× and (before the fix) sharper corners. Users should not
  have to know that.
- The previews cannot be zoomed or panned, so flaws like bevelled corners or
  a lumpy dot are invisible in the app; the user found them in an external
  viewer.
- There is no direct way to compare source and result (overlay, slider,
  difference view).
- Colors cannot be edited after tracing (drop one, merge two, pick from the
  image); the only control is the "Fixed palette" text field.
- Many settings use potrace jargon ("Smooth corners" = alphamax, "Optimize
  tolerance") without saying what they do to the result.
- Only the Simple/Advanced choice is remembered; last folder, preset and
  window size are not.
- One image at a time; no batch export.
- The gradient vectorizer (tools/gradient_trace.py) is not in the app.
- OCR is slow (about 50 s for the sample under load) and blocks the
  progress card at one stage.

Each of these is a hypothesis until the tracks below confirm or reject it.

---

## Track 1 — Benchmark corpus and scoring (do first)

Question: how good is the output today, per image type, and how do we
measure "better" so every later change can be judged?

1. Collect 40–60 test images in folders by type:
   flat logos · logos with text · icons · screenshots/UI · line art and
   sketches · cartoons · low-resolution or JPEG-damaged logos · gradients
   and glows · pixel art · photos (to define a "not our use case" limit).
   Include the user's own references (vectorizer.com / Adobe exports) where
   they exist. Use only images we may redistribute, or keep the corpus
   local and out of git.
2. Write `tools/benchmark.py`: trace every image with every preset, render
   with `rsvg-convert`, and record per image: render difference vs source,
   node count, SVG size, time per stage, warnings. Output a table (CSV) and
   a contact sheet (source | result | difference, zoomed crops of the worst
   area).
3. Add a "by eye" score: the user marks each result good / acceptable /
   bad on the contact sheet. Numbers alone missed the corner problem;
   the eye did not.
4. Record the baseline for v0.1.4.

Deliverable: the corpus, the script, baseline numbers and sheet.
Done when: any engine change can be scored in one command.

## Track 2 — Comparison with other tracers

Question: what do comparable tools do better, in results and in workflow?

Tools: Inkscape Trace Bitmap, Adobe Illustrator Image Trace,
Vectorizer.AI / vectorizer.com, Vector Magic, VTracer, potrace CLI,
autotrace.

1. Feature matrix: modes, presets, color controls, corner/curve
   controls, preview tools (zoom, overlay, toggle), editing after tracing,
   export formats, batch, speed, platforms, price/licence.
2. Trace 10 corpus images in the tools we can run (free/open ones locally;
   web tools only with images we may upload) and score them with the
   Track 1 script.
3. Note workflow patterns: how many steps from open to a good export, what
   is shown by default, how settings are named and grouped.

Rules: observe behaviour and published documentation only. Do not copy
another product's text, icons or layout. Record where each observation came
from.

Deliverable: matrix + scored comparison + a list of "they do X, we don't".

## Track 3 — UI and usability review

Question: where do people get stuck or need too many steps?

1. Task walkthroughs. Time and count clicks/settings touched for:
   a. trace a logo and export a clean SVG;
   b. get sharp corners on a geometric logo;
   c. reduce a result to 3 colors;
   d. trace a screenshot with editable text;
   e. turn a pencil sketch into strokes;
   f. trace 10 files.
   Note every point where the user must guess or leave the app.
2. Heuristic review against the GNOME HIG (and KDE where it differs):
   labels and wording, grouping of Advanced settings, defaults, feedback
   while tracing, error messages, empty states.
3. Accessibility: keyboard-only use, focus order, screen reader names for
   thumbnail buttons and sliders, contrast in light and dark themes, HiDPI.
4. Cross-platform look: compare CI window pictures (Windows, macOS, Linux
   formats) for layout problems.
5. If possible, watch 3–5 real users do tasks a–c (screen share, no
   instructions), and read existing GitHub issues.

Deliverable: a list of problems ranked by severity (blocks task / slows
task / cosmetic), each with the evidence.

## Track 4 — Engine and feature feasibility

Question: which functional improvements are possible, at what cost?

Candidates (from the hypotheses and Tracks 1–3):

- Automatic preset: detect image type (flat colors, text, line art,
  gradients) and pick preset, palette size and upscale.
- Smarter palette: snap near-identical colors, suggest the palette size,
  let the user click colors to drop or merge.
- Gradient fills in the app (bring tools/gradient_trace.py in as a mode).
- Corner and curve quality: extend the square-corner work (e.g. 45°
  corners, symmetric shapes, circles fitted as arcs).
- SVG output: optional grouping per color, IDs, precision setting,
  path merging; more formats (PDF, EPS, DXF for cutters/plotters).
- Speed: profile each stage on the corpus; OCR is the known slow spot.
- Batch mode in the GUI and a command-line mode (`--trace in out`).

For each: a small prototype or measurement, expected gain on the
benchmark, effort estimate, risks (licence, dependencies, platforms,
Flatpak sandbox).

Deliverable: one-page note per candidate with numbers.

## Track 5 — Prioritize and plan

1. Score every candidate from Tracks 2–4: user impact (from the evidence)
   × reach (how many image types/users) ÷ effort; flag risky ones.
2. Pick a v0.2 set that fits about 4–6 weeks, with a clear order and a
   test for each item (benchmark score, task time, or by-eye check).
3. Write the roadmap: items, order, acceptance test, what is deliberately
   left out and why.

Deliverable: `docs/roadmap-v0.2.md`, reviewed by the user before any work.

---

## Order and time (rough)

| Step | Tracks | Time |
|---|---|---|
| 1 | Track 1: corpus, benchmark script, baseline | 2–3 days |
| 2 | Tracks 2 and 3 in parallel | 3–5 days |
| 3 | Track 4 prototypes for the top 5–8 candidates | 3–5 days |
| 4 | Track 5: prioritize, roadmap, user review | 1 day |

## Decisions needed from the user before starting

- Main users: logo/branding designers, cutter/plotter users (vinyl, laser),
  people converting screenshots, or all of these? This sets the
  priorities.
- Is a bigger layout change acceptable (e.g. a zoomable compare view
  instead of two fixed previews), or only incremental changes?
- AI features: keep everything local, or also consider online/AI services?
- Can corpus images and user sessions be shared publicly, or stay private?

## Ground rules

- Judge by eye as well as by numbers; keep zoomed crops in every report.
- No CI runs, tags or releases without asking (see CLAUDE.md).
- No Flathub submission work (see CLAUDE.md, "Flathub").
- Engine changes keep `tests/golden.json` unless the change is intended
  and explained.
