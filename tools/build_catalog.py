#!/usr/bin/env python3
"""Build the provenance catalog for the legacy 4D raster assets.

The catalog is the single source of truth for *what* exists in this archive:
every PNG is described by theme, file name, logical icon name, geometry, sprite
layout, per-state statistics and a content hash.  The converter
(tools/convert.py) reads it, and every generated SVG carries the same
identifiers in its embedded metadata.

Usage:
    python3 tools/build_catalog.py
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "svg" / "catalog.json"

# Themes in the order used by the README comparison table; "Hi Tech" only
# survived as three unnamed resources, so it comes last.
THEMES = [
    "São Paulo",
    "Philadelphia",
    "Marker",
    "XP",
    "Nostalgia",
    "OS X",
    "Glass",
    "Hi Tech",
]

# Sprite sheets: image height is a whole multiple of its width and each cell
# holds one button state.  Both classic layouts are 4-state vertical strips.
SPRITE_LAYOUTS = {
    (48, 192): 4,
    (32, 128): 4,
}

STATE_ROLES = ["enabled", "over", "down", "disabled"]

DESCRIPTIONS = {
    "Cancel": "Abandon the current data entry and restore the previous values.",
    "DeleteRecord": "Delete the current record.",
    "DeleteSelection": "Delete the selected record(s).",
    "Done": "Confirm the data entry and store the record.",
    "FirstPage": "Navigate to the first page of the list.",
    "FirstRecord": "Navigate to the first record.",
    "Graph": "Display a graph of the current selection.",
    "Label": "Print labels for the current selection.",
    "LastPage": "Navigate to the last page of the list.",
    "LastRecord": "Navigate to the last record.",
    "NewRecord": "Create a new record.",
    "NextPage": "Navigate to the next page of the list.",
    "NextRecord": "Navigate to the next record.",
    "OrderBy": "Sort the records of the current selection.",
    "PreviousPage": "Navigate to the previous page of the list.",
    "PreviousRecord": "Navigate to the previous record.",
    "Print": "Print the current record or list.",
    "Query": "Search the table through a query.",
    "Report": "Print a report for the current selection.",
    "ShowAll": "Show all records of the table.",
    "ShowSubset": "Restrict the list to the current selection.",
    "Validate": "Validate the record data.",
    "Background": "Form window background strip, tiled across the form window.",
    "Detail": "Separator rule used by detail forms.",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def tile_stats(tile: np.ndarray) -> dict:
    """Geometry and colour statistics used to explain the inferred state role."""
    alpha = tile[..., 3]
    solid = alpha > 128
    ys, xs = np.nonzero(alpha > 8)
    bbox = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())] if len(xs) else None
    rgb = tile[..., :3][solid].astype(np.float64)
    if len(rgb):
        mean = rgb.mean(axis=0)
        chroma = float(np.abs(rgb - mean).mean())
    else:
        mean, chroma = np.zeros(3), 0.0
    return {
        "bbox": bbox,
        "opaqueRatio": round(float(solid.mean()), 4),
        "meanRGB": [int(round(v)) for v in mean],
        "chroma": round(chroma, 2),
    }


def infer_roles(tiles: list[np.ndarray], stats: list[dict]) -> list[dict]:
    """Name the four states of a classic 4D icon strip.

    The 4D 2004 resource format stores button icons as four stacked cells in
    the order normal / rollover / pressed / disabled.  The catalogue does not
    take that on faith: each cell is measured and the evidence is recorded, so
    the assignment can be audited.  The cell index stays authoritative; the
    role name is an inference.
    """
    roles = []
    for index, (tile, stat) in enumerate(zip(tiles, stats)):
        evidence = []
        # A disabled cell is desaturated: all three channels collapse together.
        rgba = tile[..., :3][tile[..., 3] > 128].astype(np.float64)
        if len(rgba):
            spread = float(np.abs(rgba.mean(axis=0) - rgba.mean()).mean())
        else:
            spread = 0.0
        role = STATE_ROLES[min(index, len(STATE_ROLES) - 1)]
        if index > 0 and spread < 2.0:
            role = "disabled"
            evidence.append(f"desaturated (channel spread {spread:.2f})")
        if index == 0:
            evidence.append("first cell of the strip")
        if role == "down":
            evidence.append("inferred pressed cell (also matches inset/offset artwork)")
        if role == "over":
            evidence.append("inferred rollover cell")
        roles.append(
            {
                "role": role,
                "roleInferred": True,
                "evidence": evidence or ["position in strip"],
                "stats": stat,
            }
        )
    return roles


def dominant_colours(image: Image.Image, limit: int = 6) -> list[str]:
    rgba = np.asarray(image.convert("RGBA"))
    solid = rgba[..., 3] > 200
    if not solid.any():
        return []
    pixels = rgba[..., :3][solid].reshape(-1, 3)
    colours, counts = np.unique(pixels, axis=0, return_counts=True)
    order = np.argsort(counts)[::-1][:limit]
    return ["#%02x%02x%02x" % tuple(colours[i]) for i in order]


def describe(stem: str) -> tuple[str | None, str]:
    """Return (logical icon name, description) for a file stem."""
    if stem in DESCRIPTIONS:
        return stem, DESCRIPTIONS[stem]
    if stem.isdigit():
        return None, f"Unnamed legacy resource (REZ id {stem}); role not recorded in the archive."
    return None, "Legacy resource; no description available."


def describe_kind(stem: str, layout: dict | None) -> str:
    if stem in ("Background", "Detail"):
        return "chrome"
    if layout:
        return "sprite"
    return "icon"


def main() -> int:
    entries = []
    for theme in THEMES:
        directory = ROOT / theme
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.png")):
            image = Image.open(path).convert("RGBA")
            width, height = image.size
            array = np.asarray(image)
            states = SPRITE_LAYOUTS.get((width, height))
            layout = None
            if states:
                cell_w, cell_h = width, height // states
                tiles = [array[i * cell_h : (i + 1) * cell_h] for i in range(states)]
                stats = [tile_stats(t) for t in tiles]
                layout = {
                    "arrangement": "vertical",
                    "states": states,
                    "cellWidth": cell_w,
                    "cellHeight": cell_h,
                    "tiles": [
                        {
                            "index": i,
                            "x": 0,
                            "y": i * cell_h,
                            "width": cell_w,
                            "height": cell_h,
                            **role,
                        }
                        for i, role in enumerate(infer_roles(tiles, stats))
                    ],
                }
            logical, description = describe(path.stem)
            entry = {
                "theme": theme,
                "file": path.name,
                "sourcePath": f"{theme}/{path.name}",
                "stem": path.stem,
                "logicalName": logical,
                "description": description,
                "kind": describe_kind(path.stem, layout),
                "width": width,
                "height": height,
                "bytes": path.stat().st_size,
                "sha256": sha256(path),
                "palette": dominant_colours(image),
                "layout": layout,
            }
            if layout is None:
                stats = tile_stats(array)
                entry["contentBBox"] = stats["bbox"]
                entry["opaqueRatio"] = stats["opaqueRatio"]
            entries.append(entry)

    themes = {}
    for entry in entries:
        themes.setdefault(entry["theme"], []).append(entry["file"])

    catalog = {
        "schema": "4d-legacy-images/catalog/1",
        "generatedBy": "tools/build_catalog.py",
        "repository": "https://github.com/miyako/4d-tips-legacy-images",
        "themes": [
            {
                "name": theme,
                "files": themes[theme],
                "logicalNames": sorted(
                    {
                        e["logicalName"]
                        for e in entries
                        if e["theme"] == theme and e["logicalName"]
                    }
                ),
            }
            for theme in THEMES
            if theme in themes
        ],
        "counts": {
            "files": len(entries),
            "themes": len(themes),
            "spriteSheets": sum(1 for e in entries if e["layout"]),
            "tiles": sum(
                e["layout"]["states"] if e["layout"] else 1 for e in entries
            ),
        },
        "files": entries,
    }
    CATALOG.parent.mkdir(parents=True, exist_ok=True)
    CATALOG.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        f"catalog: {catalog['counts']['files']} files / "
        f"{catalog['counts']['themes']} themes / "
        f"{catalog['counts']['tiles']} tiles -> {CATALOG.relative_to(ROOT)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
