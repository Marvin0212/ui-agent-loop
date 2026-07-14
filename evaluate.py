#!/usr/bin/env python3
"""The judgment layer of the loop: render an attempt, score it against the target,
and translate the pixel diff into feedback an agent can act on.

Three steps, three functions:

  render()    index.html -> screenshot + per-element geometry  (headless Chromium)
  compare()   screenshot vs target.png -> mismatch mask        (pixelmatch)
  feedback()  mask + DOM -> feedback.md, diff.png, side_by_side.png

A raw score ("96.3% match") tells an agent nothing useful. The value is in the
translation: WHERE the mismatch is (region grid), WHICH rendered elements sit on
top of it (element blame), and how much mismatch no element accounts for
(usually missing content). That is what makes the loop converge instead of wander.

Also runs standalone, so the agent can self-check mid-iteration:

    python evaluate.py <run_dir>          # exit 0 if converged, 1 otherwise
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from pixelmatch.contrib.PIL import pixelmatch
from playwright.sync_api import sync_playwright

# pixelmatch color-distance threshold (0..1, lower = stricter). 0.1 is the
# upstream default and works well when target and attempt are rendered by the
# same browser engine.
PIXEL_THRESHOLD = 0.1
DEFAULT_CONVERGENCE = 0.995  # fraction of pixels that must match

GRID_ROWS, GRID_COLS = 4, 6
BLAME_TOP_N = 10
# Elements covering almost the whole viewport (body, page wrappers) always
# "contain" all mismatch without being actionable — leave them out of blame.
HUGE_ELEMENT_FRACTION = 0.9

# Snapshot of every visible element: a short selector, its box, and the handful
# of computed styles that matter for visual fidelity. This is the "DOM
# measurement" half of the feedback — pixel data says where, this says what.
DOM_SNAPSHOT_JS = """
() => [...document.querySelectorAll('body *')]
  .filter(el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width >= 2 && r.height >= 2 && s.display !== 'none' &&
           s.visibility !== 'hidden' && parseFloat(s.opacity) > 0.05;
  })
  .map(el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    const id = el.id ? '#' + el.id : '';
    const cls = el.classList.length ? '.' + [...el.classList].slice(0, 2).join('.') : '';
    const text = el.childElementCount === 0 && el.textContent
      ? el.textContent.trim().replace(/\\s+/g, ' ').slice(0, 30) : '';
    return {
      selector: el.tagName.toLowerCase() + id + cls,
      text,
      rect: {x: Math.round(r.x), y: Math.round(r.y),
             w: Math.round(r.width), h: Math.round(r.height)},
      styles: {
        background: s.backgroundColor,
        color: s.color,
        fontSize: s.fontSize,
        fontWeight: s.fontWeight,
        padding: s.padding,
        radius: s.borderRadius,
      },
    };
  })
"""


def render(html_path: Path, width: int, height: int) -> tuple[Image.Image, list[dict]]:
    """Render an HTML file at a fixed viewport; return (screenshot, DOM snapshot)."""
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--hide-scrollbars", "--force-color-profile=srgb"])
        page = browser.new_page(
            viewport={"width": width, "height": height}, device_scale_factor=1
        )
        page.goto(html_path.resolve().as_uri())
        # Deterministic pixels: no caret blink, no mid-flight animations, fonts loaded.
        page.add_style_tag(
            content="*, *::before, *::after {"
            " animation: none !important; transition: none !important;"
            " caret-color: transparent !important; }"
        )
        page.evaluate("() => document.fonts.ready")
        page.wait_for_timeout(120)
        shot = page.screenshot()
        dom = page.evaluate(DOM_SNAPSHOT_JS)
        browser.close()
    return Image.open(io.BytesIO(shot)).convert("RGBA"), dom


def compare(target: Image.Image, attempt: Image.Image) -> tuple[int, np.ndarray]:
    """Pixel-diff two same-size images. Returns (mismatch count, boolean mask).

    includeAA=False makes pixelmatch detect and ignore anti-aliasing pixels, so
    font edge rendering does not poison the score.
    """
    if target.size != attempt.size:
        raise ValueError(f"size mismatch: target {target.size} vs attempt {attempt.size}")
    mask_img = Image.new("RGBA", target.size)
    count = pixelmatch(
        target, attempt, mask_img,
        threshold=PIXEL_THRESHOLD, includeAA=False, diff_mask=True,
    )
    mask = np.asarray(mask_img)[:, :, 3] > 0
    return count, mask


def heatmap(target: Image.Image, mask: np.ndarray) -> Image.Image:
    """Mismatched pixels in red over a washed-out grayscale target."""
    rgb = np.asarray(target.convert("RGB"), dtype=np.float32)
    gray = rgb.mean(axis=2, keepdims=True) * 0.30 + 255 * 0.60
    out = np.repeat(gray, 3, axis=2)
    out[mask] = (220, 38, 38)
    return Image.fromarray(out.astype(np.uint8))


def region_grid(mask: np.ndarray) -> np.ndarray:
    """Percent of mismatched pixels per cell of a GRID_ROWS x GRID_COLS grid."""
    h, w = mask.shape
    grid = np.zeros((GRID_ROWS, GRID_COLS))
    for r in range(GRID_ROWS):
        for c in range(GRID_COLS):
            cell = mask[r * h // GRID_ROWS:(r + 1) * h // GRID_ROWS,
                        c * w // GRID_COLS:(c + 1) * w // GRID_COLS]
            grid[r, c] = 100.0 * cell.mean()
    return grid


def _css_color_to_hex(value: str) -> str:
    m = re.match(r"rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)", value or "")
    if not m:
        return value or ""
    r, g, b = (int(m.group(i)) for i in (1, 2, 3))
    a = m.group(4)
    if a is not None and float(a) == 0:
        return "transparent"
    return f"#{r:02x}{g:02x}{b:02x}" + (f"/{float(a):.2g}" if a and float(a) < 1 else "")


def _style_line(styles: dict) -> str:
    parts = []
    bg = _css_color_to_hex(styles.get("background", ""))
    if bg and bg != "transparent":
        parts.append(f"bg {bg}")
    parts.append(f"color {_css_color_to_hex(styles.get('color', ''))}")
    parts.append(f"font {styles.get('fontSize', '?')}/{styles.get('fontWeight', '?')}")
    if styles.get("padding") not in ("0px", "", None):
        parts.append(f"pad {styles['padding']}")
    if styles.get("radius") not in ("0px", "", None):
        parts.append(f"radius {styles['radius']}")
    return " · ".join(parts)


def element_blame(mask: np.ndarray, dom: list[dict]) -> tuple[list[dict], float]:
    """Attribute mismatched pixels to the rendered elements whose boxes contain them.

    Returns (top offenders sorted by absolute mismatch, unattributed fraction).
    Unattributed mismatch — red pixels under no element — usually means content
    that exists in the target but is missing from the attempt.
    """
    h, w = mask.shape
    total = int(mask.sum())
    if total == 0:
        return [], 0.0
    covered = np.zeros_like(mask)
    rows = []
    for el in dom:
        r = el["rect"]
        x0, y0 = max(r["x"], 0), max(r["y"], 0)
        x1, y1 = min(r["x"] + r["w"], w), min(r["y"] + r["h"], h)
        if x1 <= x0 or y1 <= y0:
            continue
        if (x1 - x0) * (y1 - y0) >= HUGE_ELEMENT_FRACTION * w * h:
            continue
        box = mask[y0:y1, x0:x1]
        hits = int(box.sum())
        if hits == 0:
            continue
        covered[y0:y1, x0:x1] |= box
        rows.append({
            "selector": el["selector"], "text": el["text"], "rect": r,
            "styles": el["styles"],
            "hits": hits,
            "own_pct": 100.0 * hits / box.size,
            "share_pct": 100.0 * hits / total,
        })
    rows.sort(key=lambda e: e["hits"], reverse=True)
    unattributed = 1.0 - int(covered.sum()) / total
    return rows[:BLAME_TOP_N], unattributed


def side_by_side(target: Image.Image, attempt: Image.Image, diff: Image.Image) -> Image.Image:
    """target | render | diff in one image, for humans skimming a run."""
    gutter, label_h = 12, 34
    w, h = target.size
    canvas = Image.new("RGB", (w * 3 + gutter * 2, h + label_h), "#ffffff")
    try:
        font = ImageFont.load_default(18)
    except TypeError:  # older Pillow: unsized bitmap font
        font = ImageFont.load_default()
    draw = ImageDraw.Draw(canvas)
    for i, (img, label) in enumerate([(target, "target"), (attempt, "render"), (diff, "diff")]):
        x = i * (w + gutter)
        draw.text((x + 4, 7), label, fill="#555555", font=font)
        canvas.paste(img.convert("RGB"), (x, label_h))
    return canvas


def feedback_md(result: dict, grid: np.ndarray, blame: list[dict],
                unattributed: float, size: tuple[int, int]) -> str:
    w, h = size
    lines = [
        f"# Feedback — iteration {result['iteration']}" if result.get("iteration")
        else "# Feedback — self-check",
        "",
        f"match: **{result['score']:.2%}** — {result['mismatched']:,} of {result['total']:,} "
        f"pixels differ (viewport {w}x{h}, anti-aliasing ignored)",
        f"status: {'CONVERGED' if result['converged'] else 'NOT CONVERGED'} "
        f"(needs >= {result['threshold']:.2%})",
        "",
        "look at: `feedback/diff.png` (red = mismatch) · "
        "`feedback/side_by_side.png` (target | render | diff)",
        "",
    ]
    if result["converged"]:
        lines.append("Nothing left to do. Do not touch index.html.")
        return "\n".join(lines) + "\n"

    lines += ["## Mismatch by region (% of each cell's pixels)", "", "```"]
    lines.append("      " + "".join(f"c{c + 1:<6}" for c in range(GRID_COLS)))
    for r in range(GRID_ROWS):
        lines.append(f"  r{r + 1}  " + "".join(f"{grid[r, c]:<7.1f}" for c in range(GRID_COLS)))
    lines.append("```")
    worst = sorted(
        ((grid[r, c], r, c) for r in range(GRID_ROWS) for c in range(GRID_COLS)),
        reverse=True,
    )[:3]
    hot = [
        f"r{r + 1}c{c + 1} ({v:.0f}%, x {c * w // GRID_COLS}-{(c + 1) * w // GRID_COLS}, "
        f"y {r * h // GRID_ROWS}-{(r + 1) * h // GRID_ROWS})"
        for v, r, c in worst if v > 0.5
    ]
    if hot:
        lines += ["", "worst regions: " + " · ".join(hot)]

    lines += ["", "## Element blame — your rendered elements, worst first", ""]
    if not blame:
        lines.append("No rendered element overlaps the mismatch — the differing "
                     "areas are empty in your render. Content is missing.")
    for i, el in enumerate(blame, 1):
        r = el["rect"]
        text = f' — "{el["text"]}"' if el["text"] else ""
        lines.append(
            f"{i}. `{el['selector']}`{text}\n"
            f"   box ({r['x']},{r['y']}) {r['w']}x{r['h']} · "
            f"{el['own_pct']:.0f}% of its own box mismatched · "
            f"{el['share_pct']:.0f}% of all mismatch\n"
            f"   {_style_line(el['styles'])}"
        )
    if unattributed > 0.02:
        lines += ["", f"unattributed: {unattributed:.0%} of the mismatch lies under none of "
                      "your elements — content from the target is missing or misplaced."]
    return "\n".join(lines) + "\n"


def evaluate(run_dir: Path, threshold: float = DEFAULT_CONVERGENCE,
             iteration: int | None = None) -> dict | None:
    """Render run_dir/index.html, score it against run_dir/target.png, write
    feedback/ artifacts. Returns a result dict, or None if there is nothing to
    render yet."""
    run_dir = Path(run_dir)
    target_path, html_path = run_dir / "target.png", run_dir / "index.html"
    fb = run_dir / "feedback"
    fb.mkdir(exist_ok=True)

    if not target_path.exists():
        sys.exit(f"evaluate: {target_path} not found")
    if not html_path.exists():
        (fb / "feedback.md").write_text(
            "# Feedback\n\nNo `index.html` found. Study `target.png` and create it.\n"
        )
        return None

    target = Image.open(target_path).convert("RGBA")
    t0 = time.time()
    attempt, dom = render(html_path, *target.size)
    mismatched, mask = compare(target, attempt)

    total = target.size[0] * target.size[1]
    score = 1.0 - mismatched / total
    result = {
        "iteration": iteration,
        "score": round(score, 6),
        "mismatched": mismatched,
        "total": total,
        "threshold": threshold,
        "converged": score >= threshold,
        "eval_seconds": round(time.time() - t0, 1),
    }

    diff = heatmap(target, mask)
    attempt.convert("RGB").save(fb / "render.png")
    diff.save(fb / "diff.png")
    side_by_side(target, attempt, diff).save(fb / "side_by_side.png")
    blame, unattributed = element_blame(mask, dom)
    (fb / "feedback.md").write_text(
        feedback_md(result, region_grid(mask), blame, unattributed, target.size)
    )
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="Score index.html against target.png in a run dir.")
    ap.add_argument("run_dir", help="directory containing target.png and index.html")
    ap.add_argument("--threshold", type=float, default=None,
                    help=f"convergence threshold (default: from harness.json, else {DEFAULT_CONVERGENCE})")
    args = ap.parse_args()

    run_dir = Path(args.run_dir)
    threshold = args.threshold
    if threshold is None:
        cfg = run_dir / "harness.json"
        threshold = (json.loads(cfg.read_text()).get("threshold", DEFAULT_CONVERGENCE)
                     if cfg.exists() else DEFAULT_CONVERGENCE)

    result = evaluate(run_dir, threshold=threshold)
    if result is None:
        print("no index.html yet — feedback/feedback.md explains")
        sys.exit(1)
    print(f"match {result['score']:.2%} ({result['mismatched']:,} px off) — "
          f"{'CONVERGED' if result['converged'] else 'not converged'} "
          f"[details: {run_dir / 'feedback' / 'feedback.md'}]")
    sys.exit(0 if result["converged"] else 1)


if __name__ == "__main__":
    main()
