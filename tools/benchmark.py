#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Score the tracer on a corpus of images: accuracy, size, speed, memory.

The corpus is a JSON file {group: [{"path": ..., "id": ...}, ...]} kept
outside the repository (the images are private). Every image is traced
with the presets listed for its group, each trace in its own process with a
time and memory limit. Results:

  OUT/results.csv          one row per image x preset
  OUT/sheets/<group>.png   source | vector | difference, plus 4x crops of
                           the worst area, for judging by eye

    python3 tools/benchmark.py CORPUS.json OUT [--only GROUP] [--presets a,b]

Accuracy is the mean absolute RGB difference (0..255) between the source
(on white) and the SVG rendered by rsvg-convert at the source size.
"""
from __future__ import annotations

import argparse
import csv
import json
import multiprocessing as mp
import os
import resource
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

import presets as P  # noqa: E402

GROUP_PRESETS = {  # which presets suit which kind of image
    "logo": ["logo"],
    "ui": ["logo", "screenshot"],
    "screenshot": ["screenshot", "screenshot-ocr"],
}
TIME_LIMIT = 300      # s per trace
MEMORY_LIMIT = 6 << 30  # bytes of address space per trace
CROP = 64             # px (source) of the worst-area crop, shown at 4x


def _trace_child(path, options, svg_path, conn):
    """Runs in a child process: trace, write the SVG, report numbers."""
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    import trace_engine as te
    try:
        img = te.load_image(path)
        stages = []
        t0 = time.perf_counter()

        def progress(fraction, label, layer):
            if not stages or stages[-1][0] != label:
                stages.append((label, time.perf_counter() - t0))

        res = te.trace(img, te.TraceOptions(**options), progress=progress)
        seconds = time.perf_counter() - t0
        svg = res.to_svg()
        with open(svg_path, "w", encoding="utf-8") as fh:
            fh.write(svg)
        # Slowest stage: time until the next stage started.
        marks = stages + [("end", seconds)]
        slow = max(((marks[i][0], marks[i + 1][1] - marks[i][1])
                    for i in range(len(marks) - 1)), key=lambda s: s[1], default=("", 0))
        conn.send(dict(ok=True, seconds=seconds, colors=len(res.layers),
                       paths=res.path_count, nodes=res.node_count, texts=len(res.texts),
                       svg_kb=len(svg.encode()) / 1024, scale=res.scale,
                       slowest_stage=f"{slow[0]} {slow[1]:.1f}s",
                       warnings="; ".join(res.warnings),
                       peak_mb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024))
    except MemoryError:
        conn.send(dict(ok=False, error="out of memory (limit %d GB)" % (MEMORY_LIMIT >> 30)))
    except Exception as e:  # noqa: BLE001 - reported in the table
        conn.send(dict(ok=False, error=f"{type(e).__name__}: {e}"[:200]))


def run_trace(path, options, svg_path) -> dict:
    parent, child = mp.Pipe(duplex=False)
    proc = mp.get_context("fork").Process(target=_trace_child,
                                          args=(path, options, svg_path, child))
    proc.start()
    child.close()
    if parent.poll(TIME_LIMIT):
        try:
            out = parent.recv()
        except EOFError:
            out = dict(ok=False, error=f"crashed (exit {proc.exitcode})")
    else:
        proc.kill()
        out = dict(ok=False, error=f"timeout > {TIME_LIMIT}s")
    proc.join()
    if proc.exitcode not in (0, None) and "error" not in out:
        out = dict(ok=False, error=f"crashed (exit {proc.exitcode})")
    return out


def source_rgb(path) -> np.ndarray:
    img = Image.open(path)
    img.seek(0)
    img = img.convert("RGBA")
    white = Image.new("RGBA", img.size, "white")
    return np.asarray(Image.alpha_composite(white, img).convert("RGB"))


def render(svg_path, w, h, out_png) -> np.ndarray:
    subprocess.run(["rsvg-convert", "-w", str(w), "-h", str(h), "-b", "white", svg_path,
                    "-o", out_png], check=True, capture_output=True)
    return np.asarray(Image.open(out_png).convert("RGB"))


def worst_crop(diff: np.ndarray) -> tuple[int, int]:
    """Top-left of the CROP x CROP window with the largest total difference."""
    h, w = diff.shape
    c = min(CROP, h, w)
    ii = np.pad(diff, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    sums = ii[c:, c:] - ii[:-c, c:] - ii[c:, :-c] + ii[:-c, :-c]
    y, x = np.unravel_index(int(sums.argmax()), sums.shape)
    return int(x), int(y)


def tile(src, vec, label, note) -> Image.Image:
    """One row: source | vector | difference | crop source | crop vector."""
    diff = np.abs(src.astype(np.int16) - vec.astype(np.int16)).sum(2)
    x, y = worst_crop(diff.astype(np.float64))
    c = min(CROP, *src.shape[:2])
    H = 220
    parts = []
    for arr in (src, vec, np.clip(diff * 2, 0, 255).astype(np.uint8)):
        im = Image.fromarray(arr)
        im.thumbnail((330, H))
        parts.append(im)
    for arr in (src, vec):
        im = Image.fromarray(arr[y:y + c, x:x + c]).resize((H, H), Image.NEAREST)
        parts.append(im)
    row = Image.new("RGB", (sum(p.width for p in parts) + 10 * len(parts), H + 34), "#777")
    px = 0
    for p in parts:
        row.paste(p.convert("RGB"), (px, 30))
        px += p.width + 10
    d = ImageDraw.Draw(row)
    d.text((4, 2), label, fill="white")
    d.text((4, 15), note, fill="#ffe08a")
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus")
    ap.add_argument("out")
    ap.add_argument("--only", help="group to run")
    ap.add_argument("--presets", help="comma-separated preset slugs (override)")
    args = ap.parse_args()
    corpus = json.load(open(args.corpus, encoding="utf-8"))
    os.makedirs(os.path.join(args.out, "svg"), exist_ok=True)
    os.makedirs(os.path.join(args.out, "sheets"), exist_ok=True)
    by_slug = {p.slug: p for p in P.PRESETS}
    fields = ["group", "id", "file", "width", "height", "preset", "ok", "diff", "seconds",
              "peak_mb", "scale", "colors", "paths", "nodes", "texts", "svg_kb",
              "slowest_stage", "warnings", "error"]
    rows = []
    with open(os.path.join(args.out, "results.csv"), "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for group, items in corpus.items():
            if args.only and group != args.only:
                continue
            slugs = args.presets.split(",") if args.presets else GROUP_PRESETS[group]
            tiles = []
            for item in items:
                src = source_rgb(item["path"])
                h, w = src.shape[:2]
                for slug in slugs:
                    svg_path = os.path.join(args.out, "svg", f"{group}-{item['id']}-{slug}.svg")
                    r = run_trace(item["path"], by_slug[slug].options, svg_path)
                    row = dict(group=group, id=item["id"], file=os.path.basename(item["path"]),
                               width=w, height=h, preset=slug, **r)
                    if r["ok"]:
                        with tempfile.NamedTemporaryFile(suffix=".png") as tmp:
                            vec = render(svg_path, w, h, tmp.name)
                        row["diff"] = round(float(np.abs(src.astype(np.int16)
                                                         - vec.astype(np.int16)).mean()), 2)
                        note = (f"diff {row['diff']}  {r['seconds']:.1f}s  {r['peak_mb']:.0f} MB  "
                                f"{r['colors']} colors  {r['nodes']} nodes  {r['svg_kb']:.0f} KB"
                                + (f"  {r['texts']} texts" if r.get("texts") else ""))
                        tiles.append(tile(src, vec, f"#{item['id']} {row['file'][:50]}  [{slug}]",
                                          note))
                    else:
                        print(f"  FAILED #{item['id']} {slug}: {r['error']}", flush=True)
                    for k in ("seconds", "peak_mb", "svg_kb"):
                        if isinstance(row.get(k), float):
                            row[k] = round(row[k], 2)
                    writer.writerow({k: row.get(k, "") for k in fields})
                    fh.flush()
                    rows.append(row)
                    print(f"{group:10s} #{item['id']:<4} {slug:15s} "
                          + (f"diff {row['diff']:6.2f} {row['seconds']:6.1f}s "
                             f"{row['peak_mb']:6.0f}MB nodes {row['nodes']}" if r["ok"]
                             else r["error"]), flush=True)
            for start in range(0, len(tiles), 8):  # sheets of 8 rows
                chunk = tiles[start:start + 8]
                sheet = Image.new("RGB", (max(t.width for t in chunk),
                                          sum(t.height + 6 for t in chunk)), "#444")
                y = 0
                for t in chunk:
                    sheet.paste(t, (0, y))
                    y += t.height + 6
                sheet.save(os.path.join(args.out, "sheets", f"{group}-{start // 8}.png"))


if __name__ == "__main__":
    main()
