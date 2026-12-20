#!/usr/bin/env python3
"""Compose the final SVG deliverables.

Three jobs:

1. `svg/<theme>/<file>.svg` — one SVG per *original PNG*, 1:1 with the archive.
   A classic 4-state strip is reassembled from its converted cells so the file
   keys, geometry and state order match the legacy resource exactly.
2. `svg/index.json` — the lookup table the form-upgrade converter reads:
   theme + logical icon name -> per-state SVG paths, plus a flat map keyed by
   the original `theme/file.png` path.
3. `svg/contact-sheet.html` — one page per theme showing the PNG next to the
   SVG so a human can review the whole set at once.

Usage:
    python3 tools/compose.py            # build everything
    python3 tools/compose.py --check    # verify deliverables only
"""

from __future__ import annotations

import argparse
import copy
import json
import re
from pathlib import Path

from lxml import etree

import legacy as L

RE_URL = re.compile(r"url\(#([^)\s]+)\)")
RE_HREF = re.compile(r'(?:xlink:)?href="#([^"]+)"')


# ------------------------------------------------------------------ helpers


def prefix_ids(root: etree._Element, prefix: str) -> None:
    """Namespace every id inside a state fragment so strips stay collision-free."""
    mapping = {}
    for node in root.iter():
        ident = node.get("id")
        if ident:
            mapping[ident] = f"{prefix}-{ident}"
            node.set("id", mapping[ident])
    if not mapping:
        return
    for node in root.iter():
        for name, value in list(node.attrib.items()):
            if not isinstance(value, str):
                continue
            new = RE_URL.sub(lambda m: f"url(#{mapping.get(m.group(1), m.group(1))})", value)
            new = RE_HREF.sub(lambda m: f'href="#{mapping.get(m.group(1), m.group(1))}"', new)
            if new != value:
                node.set(name, new)


def fragment_markup(path: Path, prefix: str) -> tuple[str, float, float]:
    """Return (inner markup, viewBox width, height) for one state SVG."""
    root = L.parse_svg(path.read_text(encoding="utf-8"))
    view_box = root.get("viewBox") or f"0 0 {root.get('width', 1024)} {root.get('height', 1024)}"
    parts = [float(v) for v in re.split(r"[,\s]+", view_box.strip())]
    vb_x, vb_y, vb_w, vb_h = parts
    for child in root:
        if etree.QName(child).localname == "metadata":
            root.remove(child)
    prefix_ids(root, prefix)
    body = []
    for child in root:
        if etree.QName(child).localname == "defs":
            for definition in child:
                body.append(etree.tostring(definition, encoding="unicode"))
        else:
            body.append(etree.tostring(child, encoding="unicode"))
    return "".join(body), vb_w, vb_h


def strip_svg(entry: dict, states: list[dict]) -> str:
    """Reassemble a 4-state strip from its converted cells."""
    layout = entry["layout"]
    cell_w, cell_h = layout["cellWidth"], layout["cellHeight"]
    total_h = cell_h * layout["states"]
    blocks = []
    for tile, record in zip(layout["tiles"], states):
        path = L.ROOT / record["output"]["path"]
        markup, vb_w, vb_h = fragment_markup(path, f"s{tile['index']}")
        sx = cell_w / vb_w if vb_w else 1
        sy = cell_h / vb_h if vb_h else 1
        blocks.append(
            f'  <g id="state-{tile["index"]:02d}-{tile["role"]}" '
            f'transform="translate(0 {tile["index"] * cell_h:g}) scale({sx:.6g} {sy:.6g})">'
            f"{markup}</g>"
        )

    header = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{cell_w}" height="{total_h}" '
        f'viewBox="0 0 {cell_w} {total_h}" '
        f'data-legacy-theme="{entry["theme"]}" data-legacy-file="{entry["file"]}">'
    )
    metadata = strip_metadata(entry, states)
    return "\n".join([header, metadata, *blocks, "</svg>"]) + "\n"


def strip_metadata(entry: dict, states: list[dict]) -> str:
    layout = entry["layout"]
    records = states
    generator = records[0]["generator"] if records else {}
    lines = [
        "  <metadata>",
        f'    <rdf:RDF xmlns:rdf="{L.NS_RDF}" xmlns:dc="{L.NS_DC}" xmlns:legacy="{L.NS_LEGACY}">',
        '      <rdf:Description rdf:about="">',
        f"        <dc:title>{escape(record_title(entry))}</dc:title>",
        f"        <dc:description>{escape(entry['description'])}</dc:description>",
        f"        <dc:source>{escape(source_url(entry))}</dc:source>",
        f"        <legacy:theme>{escape(entry['theme'])}</legacy:theme>",
        f"        <legacy:originalFile>{escape(entry['file'])}</legacy:originalFile>",
        f"        <legacy:originalPath>{escape(entry['sourcePath'])}</legacy:originalPath>",
        f"        <legacy:logicalName>{escape(entry['logicalName'] or '')}</legacy:logicalName>",
        f"        <legacy:kind>{entry['kind']}</legacy:kind>",
        f"        <legacy:spriteStates>{layout['states']}</legacy:spriteStates>",
        "        <legacy:spriteLayout>"
        + ",".join(f"{t['role']}@0,{t['y']},{t['width']}x{t['height']}" for t in layout["tiles"])
        + "</legacy:spriteLayout>",
        f"        <legacy:sourceSha256>{entry['sha256']}</legacy:sourceSha256>",
    ]
    if generator:
        tool = generator["tool"]
        if any(r.get("derivation") for r in records) and "recolour" not in tool:
            tool += " + deterministic recolour"
        lines += [
            f"        <legacy:generator>{escape(tool)}</legacy:generator>",
            f"        <legacy:generatorVersion>{escape(generator['version'])}</legacy:generatorVersion>",
            f"        <legacy:model>{escape(generator['model']['name'])}</legacy:model>",
            f"        <legacy:modelSha256>{generator['model']['sha256']}</legacy:modelSha256>",
            f"        <legacy:convertedAt>{records[0]['convertedAt']}</legacy:convertedAt>",
        ]
    digests = {
        r["derivation"]["geometrySha256"] for r in records if (r.get("derivation") or {}).get("geometrySha256")
    }
    artwork_master = next((r["derivation"]["master"] for r in records if r.get("derivation")), None)
    lines += [
        "        <legacy:states>"
        + " ".join(f"{t['index']}:{t['role']}" for t in layout["tiles"])
        + "</legacy:states>",
    ]
    if len(records) > 1:
        shared = "true" if len(digests) == 1 else "false"
        lines.append(f"        <legacy:sharedArtwork>{shared}</legacy:sharedArtwork>")
        lines.append(
            "        <legacy:artworkSha256>"
            + (next(iter(digests)) if len(digests) == 1 else ",".join(sorted(digests)))
            + "</legacy:artworkSha256>"
        )
        if artwork_master:
            lines.append(f"        <legacy:artworkMaster>{escape(artwork_master)}</legacy:artworkMaster>")
        lines.append(
            "        <legacy:stateModifiers>colour-only; states share one geometry, "
            "differ by a measured RGB affine transform"
            "</legacy:stateModifiers>"
        )
    lines += [
        "      </rdf:Description>",
        "    </rdf:RDF>",
        "  </metadata>",
    ]
    return "\n".join(lines)


def record_title(entry: dict) -> str:
    return f"{entry['theme']} {entry['logicalName'] or entry['stem']}"


def source_url(entry: dict) -> str:
    return (
        "https://github.com/miyako/4d-tips-legacy-images/blob/main/"
        + entry["sourcePath"].replace(" ", "%20").replace("ã", "%C3%A3")
    )


def escape(text: str | None) -> str:
    if text is None:
        return ""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# --------------------------------------------------------------------- build


def attach_composed_scores(catalog: dict, documents: dict[str, str]) -> None:
    """End-to-end fidelity of the delivered file, not just of a single cell."""
    from PIL import Image

    items = [(entry["sourcePath"], documents[entry["sourcePath"]]) for entry in catalog["files"]]
    renders: dict = {}
    for start in range(0, len(items), 64):
        renders.update(L.render_grid(items[start : start + 64]))

    for entry in catalog["files"]:
        render = renders[entry["sourcePath"]]
        source = Image.open(L.ROOT / entry["sourcePath"]).convert("RGBA")
        reference = letterbox(source, render.size)
        metrics = L.score(reference, render)
        entry["composedQc"] = {**metrics, "score": round(L.fidelity_score(metrics), 4)}


def letterbox(image, size: tuple[int, int]):
    """Place an image in a square canvas with the same aspect fit as render_grid."""
    from PIL import Image

    width, height = size
    aspect = image.width / image.height
    if aspect >= 1:
        fit_w, fit_h = width, max(1, round(width / aspect))
    else:
        fit_w, fit_h = max(1, round(height * aspect)), height
    scaled = image.resize((fit_w, fit_h), Image.LANCZOS)
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    canvas.alpha_composite(scaled, ((width - fit_w) // 2, (height - fit_h) // 2))
    return canvas


def build(check_only: bool = False, score: bool = True) -> int:
    catalog = L.load_catalog()
    manifest = L.load_manifest()
    records = manifest["records"]

    missing: list[str] = []
    groups: dict[str, list[dict]] = {}
    for entry in catalog["files"]:
        tile_count = entry["layout"]["states"] if entry["layout"] else 1
        states = []
        for index in range(tile_count):
            ident = L.job_id(entry["theme"], entry["stem"], index)
            record = records.get(ident)
            if not record or record.get("status") != "converted":
                missing.append(ident)
                break
            states.append(record)
        if len(states) == tile_count:
            groups[entry["sourcePath"]] = states

    if missing:
        print(f"cannot compose: {len(missing)} cell(s) not converted, e.g. {missing[:5]}")
        return 1

    composed = 0
    documents: dict[str, str] = {}
    for entry in catalog["files"]:
        states = groups[entry["sourcePath"]]
        target = L.SVG_DIR / entry["theme"] / entry["file"].replace(".png", ".svg")
        if entry["layout"]:
            text = strip_svg(entry, states)
        else:
            record = copy.deepcopy(states[0])
            record["title"] = record_title(entry)
            text = L.embed_metadata(
                (L.ROOT / record["output"]["path"]).read_text(encoding="utf-8"), record
            )
        if not check_only:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        etree.fromstring(text.encode("utf-8"))  # parse check
        documents[entry["sourcePath"]] = text
        composed += 1
        entry["svgPath"] = str(target.relative_to(L.ROOT))

    if not check_only and score:
        print("scoring composed SVGs against their source PNGs")
        attach_composed_scores(catalog, documents)

    index = {
        "schema": "4d-legacy-images/svg-index/1",
        "generatedBy": "tools/compose.py",
        "repository": "https://github.com/miyako/4d-tips-legacy-images",
        "generator": manifest.get("generator", {}),
        "themes": {},
        "bySourcePath": {},
    }
    for entry in catalog["files"]:
        states = groups[entry["sourcePath"]]
        key_name = entry["logicalName"] or entry["stem"]
        states_map = {
            record["state"]["role"]: {
                "path": record["output"]["path"],
                "role": record["state"]["role"],
                "index": record["state"]["index"],
                "qc": {k: record["qc"][k] for k in ("iou", "mae", "score") if record.get("qc") and k in record["qc"]},
                "sha256": record["output"]["sha256"],
            }
            for record in states
        }
        derivations = [r["derivation"] for r in states if r.get("derivation")]
        digests = {d["geometrySha256"] for d in derivations}
        artwork = None
        if len(states) > 1:
            master = next(
                (r for r in states if not r.get("derivation")),
                manifest["records"].get(derivations[0]["master"]) if derivations else None,
            )
            artwork = {
                "shared": len(digests) <= 1,
                "sha256": next(iter(digests)) if len(digests) == 1 else None,
                "master": master["id"] if master else None,
                "masterState": master["state"]["role"] if master else None,
                "modifiers": "colour-only (RGB affine fitted per state against the legacy cells)",
            }
        payload = {
            "logicalName": entry["logicalName"],
            "artwork": artwork,
            "name": key_name,
            "description": entry["description"],
            "kind": entry["kind"],
            "svg": entry["svgPath"],
            "width": entry["width"],
            "height": entry["height"],
            "states": len(states),
            "stateFiles": states_map,
            "source": {
                "path": entry["sourcePath"],
                "sha256": entry["sha256"],
                "width": entry["width"],
                "height": entry["height"],
                "bytes": entry["bytes"],
            },
            "palette": entry["palette"],
            "qc": entry.get("composedQc"),
        }
        index["themes"].setdefault(entry["theme"], {})[key_name] = payload
        index["bySourcePath"][entry["sourcePath"]] = {
            "theme": entry["theme"],
            "name": key_name,
            "svg": entry["svgPath"],
            "states": {role: meta["path"] for role, meta in states_map.items()},
            "artworkSha256": (artwork or {}).get("sha256"),
        }

    if not check_only:
        (L.SVG_DIR / "index.json").write_text(
            json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        write_contact_sheet(catalog, groups)
    print(f"composed {composed} SVGs, indexed {len(index['bySourcePath'])} sources")
    return 0


# -------------------------------------------------------------- contact sheet


def write_contact_sheet(catalog: dict, groups: dict[str, list[dict]]) -> None:
    rows_by_theme: dict[str, list[str]] = {}
    for entry in catalog["files"]:
        theme = entry["theme"]
        states = groups[entry["sourcePath"]]
        png = entry["sourcePath"]
        svg_entry = L.SVG_DIR / theme / entry["file"].replace(".png", ".svg")
        rel_svg = svg_entry.relative_to(L.SVG_DIR).as_posix()
        rel_png = "../" + png.replace(" ", "%20")
        cqc = entry.get("composedQc") or {}
        cells = [
            f'<td class="src"><img src="{rel_png}" alt="{escape(entry["file"])}"></td>',
            f'<td class="out"><img src="{rel_svg}" alt="{escape(entry["file"])}">'
            + (f'<span class="qc">{cqc["score"]:.2f}</span>' if cqc else "")
            + "</td>",
        ]
        for record in states:
            rel_state = record["output"]["path"].removeprefix("svg/")
            qc = record.get("qc") or {}
            badge = f'<span class="qc">{qc.get("score", 0):.2f}</span>' if qc else ""
            cells.append(
                f'<td class="state"><img src="{rel_state}" alt="{record["state"]["role"]}">'
                f'<em>{record["state"]["role"]}</em>{badge}</td>'
            )
        label = entry["logicalName"] or entry["stem"]
        rows_by_theme.setdefault(theme, []).append(
            "<tr>"
            f'<th scope="row">{escape(label)}<small>{escape(entry["file"])}</small></th>'
            + "".join(cells)
            + f'<td class="desc">{escape(entry["description"])}</td>'
            "</tr>"
        )

    body = []
    for theme, rows in rows_by_theme.items():
        body.append(f'<h2 id="{escape(theme)}">{escape(theme)}</h2>')
        body.append(
            "<table><thead><tr><th>Icon</th><th>PNG (source)</th><th>SVG (strip)</th>"
            "<th>enabled</th><th>over</th><th>down</th><th>disabled</th><th>Description</th>"
            "</tr></thead><tbody>"
            + "".join(rows)
            + "</tbody></table>"
        )
    nav = " ".join(f'<a href="#{escape(t)}">{escape(t)}</a>' for t in rows_by_theme)
    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Legacy 4D icons — SVG conversion review</title>
<style>
 body{{font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;margin:24px;color:#1b1b1f;background:#fafafa}}
 h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:16px;margin:32px 0 6px}}
 p.lead{{margin:0 0 18px;color:#555;max-width:70ch}}
 table{{border-collapse:collapse;background:#fff;box-shadow:0 1px 2px rgba(0,0,0,.08);margin-bottom:12px}}
 th,td{{border-bottom:1px solid #ececf0;padding:6px 8px;text-align:center;font-weight:400;vertical-align:middle}}
 thead th{{background:#f2f2f5;font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:#555}}
 tbody th{{text-align:left;font-weight:600}} tbody th small{{display:block;font-weight:400;color:#888;font-size:11px}}
 td.src img,td.out img{{width:48px;height:auto;image-rendering:pixelated;background:
   repeating-conic-gradient(#eee 0% 25%,#fff 0% 50%) 0 0/8px 8px}}
 td.state img{{width:48px;height:48px}} td.state em{{display:block;font-size:10px;color:#888;font-style:normal}}
 .qc{{display:block;font-size:10px;color:#999}} td.desc{{text-align:left;max-width:34ch;color:#444;font-size:12px}}
 a{{color:#0b5fff}} nav{{font-size:12px}}
</style>
</head>
<body>
<h1>Legacy 4D icons — SVG conversion review</h1>
<p class="lead">Each row is one original PNG of the archive. The second column is the untouched
raster, the third is the composed 1:1 SVG, the following columns are the individual state cells
converted by Unlimited-SVG (score = shape IoU minus colour penalty; higher is better).
Generated by <code>tools/compose.py</code>.</p>
<nav>{nav}</nav>
{''.join(body)}
</body>
</html>
"""
    (L.SVG_DIR / "contact-sheet.html").write_text(html, encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify without writing")
    parser.add_argument("--no-score", action="store_true", help="skip the end-to-end scoring")
    args = parser.parse_args(argv)
    return build(check_only=args.check, score=not args.no_score)


if __name__ == "__main__":
    raise SystemExit(main())
