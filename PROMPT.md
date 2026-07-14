# Replicate target.png as pixel-perfect HTML/CSS

You are one iteration of an automated loop. Work only inside the current
directory. The loop ends when your render matches the target on
>= __THRESHOLD_PCT__ of pixels — until then you will be called again, so leave
the workspace in a state your next run can build on.

## Files

- `target.png` — the UI to replicate. Look at it before anything else.
- `index.html` — your current attempt (absent on the first iteration).
- `feedback/feedback.md` — score, mismatch-by-region grid, and per-element
  blame from the last evaluation of your attempt.
- `feedback/diff.png` — mismatched pixels in red over a faded target.
- `feedback/side_by_side.png` — target | your render | diff, in one image.
- `feedback/render.png` — how your attempt rendered.

## Rules

- Everything goes in ONE file: `index.html` with inline CSS (add JS only if the
  UI genuinely needs it).
- No network: no CDNs, no webfonts, no remote images. Use system font stacks
  and rebuild imagery with CSS gradients or inline SVG.
- Define the design tokens you observe (colors, spacing, radii, font sizes) as
  CSS custom properties on `:root` and reuse them.
- First iteration: study `target.png`, then write the complete structure.
- Later iterations: read `feedback/feedback.md` and compare `diff.png` against
  `target.png`, then make small targeted edits. Do not rewrite wholesale, and
  do not restructure the DOM while chasing small pixel offsets.
- Work in this order: geometry (layout, sizes, spacing), then colors, then
  typography details (size, weight, line-height, letter-spacing).

## Self-check before you finish

Re-render and re-score your current file at any time:

    __PYTHON__ __EVALUATE__ .

Run it after your edits. If the score dropped, revert or fix before ending
your turn. It exits 0 once converged.
