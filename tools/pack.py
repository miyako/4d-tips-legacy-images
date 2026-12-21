#!/usr/bin/env python3
"""Pack the archive into the zip that the web site offers for download.

    python3 tools/pack.py                 # -> dist/4d-legacy-icons-svg.zip
    python3 tools/pack.py --svg-only      # skip the source PNGs

The zip is what `index.html` links to through the "latest release" URL, so a new
release is just: bump the contents, run this, upload the file.
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

import legacy as L

BUNDLE_NAME = "4d-legacy-icons-svg"
ZIP_NAME = f"{BUNDLE_NAME}.zip"

README = """4D legacy icons — PNG sources and SVG renditions
==============================================

Every icon of the 4D tips legacy archive, as the original PNG and as an
editable SVG generated with Baidu's Unlimited-SVG model (run locally through
llama-mtmd-cli).

Layout
------

  originals/<theme>/<name>.png        the untouched source images
  svg/<theme>/<name>.svg              one SVG per source PNG, same sprite
                                      geometry (#state-00-enabled ...
                                      #state-03-disabled)
  svg/<theme>/states/<name>.<nn>-<role>.svg
                                      the individual button states as
                                      standalone files (48x48, 32x32, ...),
                                      ready for a modern 4D button
  svg/index.json                      lookup by theme + icon name, or by the
                                      original "<theme>/<file>.png" path
  svg/manifest.json                   provenance and QC record per cell:
                                      model, prompt, hashes, fidelity score
  svg/catalog.json                    inventory of the source PNGs

Choosing a file
---------------

  * one icon for a modern button  ->  svg/<theme>/states/<name>.00-enabled.svg
  * the same icon for every state ->  the other files in that folder; they share
                                      one geometry and differ only by colour,
                                      which legacy:geometrySha256 proves
  * resources with a single state ->  states/<name>.00-single.svg

Fidelity
--------

Each cell was rendered and compared with its source pixels. The score in
svg/index.json and svg/manifest.json is silhouette IoU minus a colour penalty
(1.0 = indistinguishable). Mean over 431 cells: 0.80. The weakest files are the
smallest resources (19x19, 27x27) and the 640x4 chrome rule, which no
image-to-SVG model reproduces faithfully.

Licence
-------

The source artwork belongs to its original authors; the SVG renditions are
derived from it under the same terms as the repository they came from.
"""


def build(svg_only: bool, out: Path) -> Path:
    catalog = L.load_catalog()
    sources = sorted({entry["sourcePath"] for entry in catalog["files"]})
    svg_files = sorted(p for p in L.SVG_DIR.rglob("*.svg"))
    extra = [L.SVG_DIR / "index.json", L.SVG_DIR / "manifest.json", L.SVG_DIR / "catalog.json"]

    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        bundle.writestr(f"{BUNDLE_NAME}/README.txt", README)
        for path in svg_files:
            bundle.write(path, f"{BUNDLE_NAME}/{path.relative_to(L.SVG_DIR.parent)}")
        for path in extra:
            if path.exists():
                bundle.write(path, f"{BUNDLE_NAME}/{path.relative_to(L.SVG_DIR.parent)}")
        if not svg_only:
            for source in sources:
                path = L.ROOT / source
                if path.exists():
                    bundle.write(path, f"{BUNDLE_NAME}/originals/{source}")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--svg-only", action="store_true", help="leave the source PNGs out")
    parser.add_argument("--out", default=f"dist/{ZIP_NAME}")
    args = parser.parse_args()

    target = build(args.svg_only, L.ROOT / args.out)
    manifest = json.loads((L.SVG_DIR / "manifest.json").read_text())
    cells = sum(1 for r in manifest["records"].values() if r.get("status") == "converted")
    with zipfile.ZipFile(target) as bundle:
        names = bundle.namelist()
    svgs = sum(1 for n in names if n.endswith(".svg"))
    pngs = sum(1 for n in names if n.endswith(".png"))
    size = target.stat().st_size
    print(f"{target.relative_to(L.ROOT)}: {size/1e6:.1f} MB, {len(names)} entries ({svgs} svg, {pngs} png, {cells} scored cells)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
