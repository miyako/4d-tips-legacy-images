#!/usr/bin/env python3
"""Verify that the SVG deliverable is complete and self-consistent.

Checks, in order:

1. the catalog still matches the PNG archive on disk (file count, hashes);
2. every original PNG has a composed SVG that parses and carries metadata
   pointing back to that PNG (theme, file, source hash);
3. every manifest record points at an existing state SVG whose SHA-256 matches
   the recorded hash;
4. `index.json` resolves for every source path, and every referenced file exists.

Exit code is non-zero when anything is missing or inconsistent.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from lxml import etree

import derive
import legacy as L

NS = {"dc": L.NS_DC, "legacy": L.NS_LEGACY, "svg": L.SVG_NS}


def metadata_fields(svg_path: Path) -> dict:
    root = L.parse_svg(svg_path.read_text(encoding="utf-8"))
    fields = {}
    for node in root.iter():
        if etree.QName(node).localname in ("title", "description", "source"):
            fields[etree.QName(node).localname] = (node.text or "").strip()
    for key in (
        "theme", "originalFile", "originalPath", "logicalName", "stateIndex",
        "stateRole", "sourceSha256", "generator", "model", "convertedAt",
    ):
        node = root.find(f".//legacy:{key}", NS)
        fields[key] = (node.text or "").strip() if node is not None else None
    return {"fields": fields, "root": root}


def main() -> int:
    problems: list[str] = []
    catalog = L.load_catalog()
    manifest = L.load_manifest()
    index_path = L.SVG_DIR / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))

    # 1 — archive consistency
    on_disk = sorted(
        p.relative_to(L.ROOT).as_posix() for p in L.ROOT.glob("*/*.png") if p.parent.name != "svg"
    )
    catalogued = sorted(e["sourcePath"] for e in catalog["files"])
    if on_disk != catalogued:
        problems.append(
            f"catalog/archive mismatch: {len(on_disk)} PNGs on disk, {len(catalogued)} catalogued"
        )
    for entry in catalog["files"]:
        if L.sha256_file(L.ROOT / entry["sourcePath"]) != entry["sha256"]:
            problems.append(f"{entry['sourcePath']}: source hash changed since cataloguing")

    # 2 — composed documents
    for entry in catalog["files"]:
        target = L.SVG_DIR / entry["theme"] / entry["file"].replace(".png", ".svg")
        if not target.exists():
            problems.append(f"{entry['sourcePath']}: composed SVG missing")
            continue
        try:
            meta = metadata_fields(target)["fields"]
        except Exception as exc:
            problems.append(f"{entry['sourcePath']}: composed SVG does not parse ({exc})")
            continue
        for key, expected in (
            ("theme", entry["theme"]),
            ("originalFile", entry["file"]),
            ("originalPath", entry["sourcePath"]),
            ("sourceSha256", entry["sha256"]),
        ):
            if meta.get(key) != expected:
                problems.append(
                    f"{target.name}: metadata {key}={meta.get(key)!r} expected {expected!r}"
                )

    # 3 — per-cell documents
    for ident, record in manifest["records"].items():
        if record.get("status") != "converted":
            problems.append(f"{ident}: conversion failed ({record.get('error')})")
            continue
        path = L.ROOT / record["output"]["path"]
        if not path.exists():
            problems.append(f"{ident}: state SVG missing ({record['output']['path']})")
            continue
        if L.sha256_file(path) != record["output"]["sha256"]:
            problems.append(f"{ident}: state SVG hash differs from manifest")
        meta = metadata_fields(path)["fields"]
        if meta.get("stateIndex") != str(record["state"]["index"]):
            problems.append(f"{ident}: metadata stateIndex mismatch")
        if meta.get("stateRole") != record["state"]["role"]:
            problems.append(f"{ident}: metadata stateRole mismatch")
        preview = (record.get("qc") or {}).get("preview")
        if preview and not (L.ROOT / preview).exists():
            problems.append(f"{ident}: preview missing ({preview})")

    # 3b — every state of an icon must share one artwork
    by_icon: dict[tuple[str, str], list[dict]] = {}
    for record in manifest["records"].values():
        if record.get("status") != "converted":
            continue
        by_icon.setdefault((record["source"]["theme"], Path(record["source"]["path"]).stem), []).append(record)
    for (theme, stem), records in sorted(by_icon.items()):
        digests = set()
        for record in records:
            derivation = record.get("derivation") or {}
            master_id = derivation.get("master")
            if not master_id:
                own = L.ROOT / record["output"]["path"]
                if own.exists() and len(records) > 1:
                    digests.add(derive.geometry_digest(own.read_text(encoding="utf-8")))
                continue
            master = manifest["records"].get(master_id)
            if not master:
                problems.append(f"{record['id']}: derived from unknown master {master_id}")
                continue
            master_svg = L.ROOT / master["output"]["path"]
            state_svg = L.ROOT / record["output"]["path"]
            if not master_svg.exists() or not state_svg.exists():
                problems.append(f"{record['id']}: missing file while checking artwork identity")
                continue
            expected = derive.geometry_digest(master_svg.read_text(encoding="utf-8"))
            actual = derive.geometry_digest(state_svg.read_text(encoding="utf-8"))
            if derivation.get("geometrySha256") != expected:
                problems.append(f"{record['id']}: recorded artwork hash does not match master")
            if actual != expected:
                problems.append(f"{record['id']}: geometry differs from master {master_id}")
            digests.add(expected)
        if len(digests) > 1:
            problems.append(f"{theme}/{stem}: {len(digests)} distinct artworks across states")

    # 4 — index resolution
    for entry in catalog["files"]:
        resolved = index["bySourcePath"].get(entry["sourcePath"])
        if not resolved:
            problems.append(f"{entry['sourcePath']}: absent from index.json")
            continue
        for path in [resolved["svg"], *resolved["states"].values()]:
            if not (L.SVG_DIR / Path(path).relative_to("svg") if path.startswith("svg/") else L.ROOT / path).exists():
                problems.append(f"{entry['sourcePath']}: index path missing ({path})")

    counts = {
        "png": len(on_disk),
        "composed": sum(1 for e in catalog["files"] if (L.SVG_DIR / e["theme"] / e["file"].replace(".png", ".svg")).exists()),
        "cells": len(manifest["records"]),
        "scored": sum(1 for r in manifest["records"].values() if r.get("qc")),
    }
    print("counts:", json.dumps(counts))
    if problems:
        print(f"\n{len(problems)} problem(s):")
        for problem in problems[:40]:
            print("  !", problem)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
