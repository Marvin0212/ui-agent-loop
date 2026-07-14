#!/usr/bin/env python3
"""Regenerate examples/*/target.png from each reference.html.

Font rendering differs between operating systems, so the committed targets only
allow honest pixel-level scores on the machine that rendered them. Run this
once locally before scoring runs:

    python make_targets.py
"""

import re
from pathlib import Path

from evaluate import render

EXAMPLES = Path(__file__).resolve().parent / "examples"


def viewport_of(html: Path) -> tuple[int, int]:
    m = re.search(r'name="target-viewport" content="(\d+)x(\d+)"', html.read_text())
    if not m:
        raise SystemExit(f"{html}: missing <meta name=\"target-viewport\" content=\"WxH\">")
    return int(m.group(1)), int(m.group(2))


def main() -> None:
    for ref in sorted(EXAMPLES.glob("*/reference.html")):
        w, h = viewport_of(ref)
        shot, _ = render(ref, w, h)
        out = ref.parent / "target.png"
        shot.convert("RGB").save(out)
        print(f"{out.relative_to(EXAMPLES.parent)}  {w}x{h}")


if __name__ == "__main__":
    main()
