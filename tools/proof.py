#!/usr/bin/env python3
"""Write a review sheet of button states: legacy cell beside its SVG.

One row per icon, one column pair per state — legacy PNG cell on the left, SVG
on the right — so a reviewer can see at a glance that the derived states really
do reproduce the dimmed / highlighted look of the 2004 artwork while sharing one
geometry.

    python3 tools/proof.py --per-theme        # one representative icon per theme
    python3 tools/proof.py --icon "XP/Cancel" # a specific icon
"""

from __future__ import annotations

import argparse
import sys

from PIL import Image

import legacy as L

TILE = 128


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--icon", action="append", default=[], help="theme/name, repeatable")
    parser.add_argument("--per-theme", action="store_true", help="pick one icon per theme")
    parser.add_argument("--state", default="disabled", help="the state that must exist to pick an icon")
    parser.add_argument("--out", default="svg/state-proof.png")
    args = parser.parse_args()

    manifest = L.load_manifest()
    jobs = {j.id: j for j in L.jobs(L.load_catalog())}
    icons: list[str] = list(args.icon)
    if args.per_theme or not icons:
        seen = set()
        for record in sorted(manifest["records"].values(), key=lambda r: r["id"]):
            theme = record["source"]["theme"]
            if theme in seen or record["state"]["role"] != args.state:
                continue
            seen.add(theme)
            icons.append(record["source"]["path"].removesuffix(".png"))
        icons = icons[:8]

    rows = []
    for icon in icons:
        records = sorted(
            [r for r in manifest["records"].values() if r["source"]["path"] == f"{icon}.png"],
            key=lambda r: r["state"]["index"],
        )
        if not records:
            print(f"! {icon}: not found", file=sys.stderr)
            continue
        renders = L.render_grid([(r["id"], (L.ROOT / r["output"]["path"]).read_text()) for r in records])
        row = []
        for record in records:
            row.append(L.load_tile(jobs[record["id"]]).convert("RGBA").resize((TILE, TILE), Image.LANCZOS))
            row.append(renders[record["id"]].convert("RGBA").resize((TILE, TILE), Image.LANCZOS))
        rows.append(row)
        print(f"  {icon}: {len(records)} states, scores " + ", ".join(f"{r['qc']['score']:.2f}" for r in records))

    if not rows:
        print("nothing to write", file=sys.stderr)
        return 1
    width = TILE * max(len(row) for row in rows)
    sheet = Image.new("RGBA", (width, TILE * len(rows)), (255, 255, 255, 255))
    for y, row in enumerate(rows):
        for x, tile in enumerate(row):
            sheet.alpha_composite(tile, (x * TILE, y * TILE))
    target = L.ROOT / args.out
    sheet.convert("RGB").save(target)
    print(f"wrote {target.relative_to(L.ROOT)} ({sheet.width}×{sheet.height})")
    print("each state is a pair: legacy cell | SVG")
    return 0


if __name__ == "__main__":
    sys.exit(main())
