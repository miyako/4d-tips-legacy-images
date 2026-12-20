#!/usr/bin/env python3
"""Express every button state as a colour variant of one single artwork.

Generating each sprite cell separately makes the model invent slightly different
shapes for `enabled`, `over`, `down` and `disabled`.  A button whose states are
out of register flickers as the pointer moves, so the four states must share one
geometry.

This tool keeps the best independently generated cell of an icon as its
**master artwork** and derives the remaining states from it:

* geometry is copied verbatim — never re-drawn, never re-interpreted;
* only colour-bearing attributes (`fill`, `stroke`, `stop-color`, …, including
  inline `style=`) are rewritten;
* the colour mapping is an affine transform in RGB fitted by least squares
  against the real PNG cell of that state, i.e. the dimming, brightening and
  desaturation actually present in the legacy artwork are measured, not guessed;
* a one-pixel press offset may be applied as a transform when the legacy
  artwork really does shift in its pressed state.

Each derived document records `legacy:derivedFrom` and `legacy:geometrySha256`,
so a consumer can prove that all four states share one shape.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from lxml import etree

import legacy as L

COLOUR_ATTRS = ("fill", "stroke", "stop-color", "flood-color", "lighting-color", "color")
HEX_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b")
RGB_RE = re.compile(r"rgba?\(\s*([\d.]+)\s*[, ]\s*([\d.]+)\s*[, ]\s*([\d.]+)")
SKIP_VALUES = {"none", "transparent", "currentColor", "inherit", ""}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- colour helpers


def parse_colour(value: str) -> np.ndarray | None:
    text = value.strip()
    if text.startswith("url(") or text in SKIP_VALUES:
        return None
    match = RGB_RE.match(text)
    if match:
        return np.array([float(g) for g in match.groups()])
    if text.startswith("#"):
        digits = text[1:]
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
        if len(digits) not in (6, 8):
            return None
        return np.array([int(digits[i : i + 2], 16) for i in (0, 2, 4)], dtype=float)
    return None


def format_colour(rgb: np.ndarray) -> str:
    r, g, b = (int(round(max(0.0, min(255.0, c)))) for c in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def rewrite_colours(svg_text: str, matrix: np.ndarray) -> str:
    """Apply an affine RGB transform to every colour literal in the document."""
    root = L.parse_svg(svg_text)
    for node in root.iter():
        for attr in COLOUR_ATTRS:
            value = node.get(attr)
            if value is None:
                continue
            rgb = parse_colour(value)
            if rgb is not None:
                node.set(attr, format_colour(matrix @ np.append(rgb, 1.0)))
        style = node.get("style")
        if style and ("fill" in style or "stroke" in style or "color" in style):
            def sub(match: re.Match) -> str:
                rgb = parse_colour(match.group(2))
                if rgb is None:
                    return match.group(0)
                return match.group(1) + format_colour(matrix @ np.append(rgb, 1.0))

            node.set(
                "style",
                re.sub(r"\b(fill|stroke|color)\s*:\s*([^;]+)", sub, style),
            )
    return etree.tostring(root, pretty_print=True, xml_declaration=False, encoding="unicode")


def geometry_digest(svg_text: str) -> str:
    """SHA-256 of the document with every colour literal blanked out."""
    root = L.parse_svg(svg_text)
    for node in root.iter():
        for attr in COLOUR_ATTRS:
            if node.get(attr) is not None and parse_colour(node.get(attr)) is not None:
                node.set(attr, "#geocolour")
        style = node.get("style")
        if style:
            node.set("style", re.sub(r"(fill|stroke|color)\s*:\s*#[0-9a-fA-F]{3,8}", r"\1:#geocolour", style))
    for node in list(root.iter(f"{{{L.SVG_NS}}}metadata")):
        node.getparent().remove(node)
    # a press offset is a documented state modifier, not a different artwork
    for node in list(root.iter(f"{{{L.SVG_NS}}}g")):
        if node.get("id") == "press-offset":
            parent = node.getparent()
            position = list(parent).index(node)
            for offset, child in enumerate(list(node)):
                node.remove(child)
                parent.insert(position + offset, child)
            parent.remove(node)
    for node in root.iter():
        if isinstance(node.tag, str):
            if node.text is not None and not node.text.strip():
                node.text = None
            if node.tail is not None and not node.tail.strip():
                node.tail = None
    return hashlib.sha256(etree.tostring(root, method="c14n2")).hexdigest()


# ---------------------------------------------------------------- fitting


def rgba_array(image) -> np.ndarray:
    return np.asarray(image.convert("RGBA"), dtype=float)


def match_size(source_rgba: np.ndarray, target_rgba: np.ndarray) -> np.ndarray:
    """Resample the render down to the native size of the source cell."""
    if source_rgba.shape[:2] == target_rgba.shape[:2]:
        return source_rgba
    from PIL import Image

    height, width = target_rgba.shape[:2]
    image = Image.fromarray(source_rgba.astype("uint8"), "RGBA").resize((width, height), Image.LANCZOS)
    return np.asarray(image, dtype=float)


def over_white(rgba: np.ndarray) -> np.ndarray:
    alpha = rgba[..., 3:4] / 255.0
    return rgba[..., :3] * alpha + 255.0 * (1 - alpha)


def fit_affine(source_rgba: np.ndarray, target_rgba: np.ndarray) -> tuple[np.ndarray, float, int]:
    """Fit a *stable* colour transform source -> target.

    A free 3x3 matrix is ill-conditioned on flat artwork: a 32x32 glyph offers
    only a handful of distinct colours, so cross-channel coefficients explode
    and the whole icon collapses onto one colour.  The model is therefore
    restricted to what a button state actually does: a per-channel gain, a
    pull towards (or away from) luminance — saturation — and an offset:

        c'_ch = a_ch * c_ch + b_ch * luma(c) + t_ch

    which is still linear in the unknowns, so least squares applies, and it is
    returned as an equivalent 3x4 matrix for rewriting and provenance.
    """
    source_rgba = match_size(source_rgba, target_rgba)
    weight = np.minimum(source_rgba[..., 3], target_rgba[..., 3]) / 255.0
    mask = weight > 0.3
    samples = int(mask.sum())
    identity = np.hstack([np.eye(3), np.zeros((3, 1))])
    if samples < 20:
        return identity, float("nan"), samples
    src = over_white(source_rgba)[mask]
    dst = over_white(target_rgba)[mask]
    w = weight[mask]
    luma = src @ np.array([0.299, 0.587, 0.114])
    matrix = np.zeros((3, 4))
    for channel in range(3):
        design = np.stack([src[:, channel], luma, np.ones_like(luma)], axis=1) * w[:, None]
        coeffs, *_ = np.linalg.lstsq(design, dst[:, channel] * w, rcond=None)
        gain, saturation, offset = coeffs
        matrix[channel, channel] += gain
        matrix[channel, :3] += saturation * np.array([0.299, 0.587, 0.114])
        matrix[channel, 3] = offset
    residual = float(np.abs((src @ matrix[:, :3].T + matrix[:, 3]) - dst).mean())
    return matrix, residual, samples


def compose_transform(outer: np.ndarray, inner: np.ndarray) -> np.ndarray:
    """Compose two affine RGB transforms (3x4): outer after inner."""
    outer4 = np.vstack([outer, [0.0, 0.0, 0.0, 1.0]])
    inner4 = np.vstack([inner, [0.0, 0.0, 0.0, 1.0]])
    return (outer4 @ inner4)[:3]


def press_offset(source_rgba: np.ndarray, target_rgba: np.ndarray) -> tuple[int, int, float]:
    """Best whole-pixel shift of the master silhouette onto the target state."""
    source_rgba = match_size(source_rgba, target_rgba)
    base = source_rgba[..., 3] > 128
    goal = target_rgba[..., 3] > 128

    def overlap(dx: int, dy: int) -> float:
        shifted = np.roll(np.roll(base, dy, axis=0), dx, axis=1)
        union = np.logical_or(shifted, goal).sum() or 1
        return np.logical_and(shifted, goal).sum() / union

    still = overlap(0, 0)
    best = (0, 0, 0.0)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            gain = overlap(dx, dy) - still
            if gain > best[2]:
                best = (dx, dy, float(gain))
    return best


# ---------------------------------------------------------------- pipeline


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", choices=["enabled", "best"], default="enabled")
    parser.add_argument("--refine", type=int, default=0, help="extra fit rounds against the render")
    parser.add_argument("--offset", action="store_true", help="allow a 1px press offset")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    manifest = L.load_manifest()
    jobs_by_id = {j.id: j for j in L.jobs(L.load_catalog())}

    # group converted records by icon
    groups: dict[tuple[str, str], list[dict]] = {}
    for record in manifest["records"].values():
        if record.get("status") != "converted":
            continue
        key = (record["source"]["theme"], Path(record["source"]["path"]).stem)
        groups.setdefault(key, []).append(record)
    for records in groups.values():
        records.sort(key=lambda r: r["state"]["index"])

    masters: dict[tuple[str, str], dict] = {}
    for key, records in groups.items():
        if len(records) == 1:
            masters[key] = records[0]
            continue
        if args.master == "enabled":
            master = next((r for r in records if r["state"]["role"] == "enabled"), records[0])
        else:
            master = max(records, key=lambda r: (r.get("qc") or {}).get("score", 0))
        masters[key] = master
    sprites = {k: v for k, v in masters.items() if len(groups[k]) > 1}
    print(f"{len(groups)} icons, {len(sprites)} multi-state, deriving {sum(len(groups[k]) - 1 for k in sprites)} states")

    # master pixels (one render pass)
    master_text = {
        key: (L.ROOT / record["output"]["path"]).read_text(encoding="utf-8")
        for key, record in masters.items()
    }
    keys = list(master_text)
    raw_renders: dict[str, object] = {}
    for start in range(0, len(keys), 64):
        chunk = keys[start : start + 64]
        raw_renders.update(
            L.render_grid([(masters[k]["id"], master_text[k]) for k in chunk])
        )
    master_px = {k: rgba_array(raw_renders[masters[k]["id"]]) for k in keys}

    pending = []  # (record, matrix, residual, samples, offset, digest)
    for key, records in groups.items():
        if len(records) == 1:
            continue
        master = masters[key]
        for record in records:
            if record is master:
                continue
            target = rgba_array(L.load_tile(jobs_by_id[record["id"]]))
            matrix, residual, samples = fit_affine(master_px[key], target)
            dx, dy, gain = press_offset(master_px[key], target) if args.offset else (0, 0, 0.0)
            offset = (dx, dy) if gain >= 0.02 else (0, 0)
            pending.append([record, matrix, residual, samples, offset, None])

    # iterative refinement: fit the residual between the rendered candiate and the target
    for round_index in range(args.refine + 1):
        texts = {}
        for item in pending:
            record, matrix = item[0], item[1]
            key = (record["source"]["theme"], Path(record["source"]["path"]).stem)
            texts[record["id"]] = rewrite_colours(master_text[key], matrix)
        if round_index > 0:
            renders = {}
            ids = [item[0]["id"] for item in pending]
            for start in range(0, len(ids), 64):
                chunk = ids[start : start + 64]
                renders.update(L.render_grid([(i, texts[i]) for i in chunk]))
            for item in pending:
                record = item[0]
                target = rgba_array(L.load_tile(jobs_by_id[record["id"]]))
                correction, residual, samples = fit_affine(rgba_array(renders[record["id"]]), target)
                item[1] = compose_transform(correction, item[1])
                item[2], item[3] = residual, samples
        for item in pending:
            item[5] = texts[item[0]["id"]]

    # write
    written = 0
    for record, matrix, residual, samples, offset, text in pending:
        key = (record["source"]["theme"], Path(record["source"]["path"]).stem)
        master = masters[key]
        digest = geometry_digest(master_text[key])
        drawn = rewrite_colours(master_text[key], matrix)
        if offset != (0, 0):
            root = L.parse_svg(drawn)
            artwork = [
                child
                for child in list(root)
                if etree.QName(child).localname not in ("defs", "metadata", "title", "desc")
            ]
            position = min(
                (list(root).index(child) for child in artwork), default=len(root)
            )
            group = etree.Element(f"{{{L.SVG_NS}}}g")
            group.set("id", "press-offset")
            root.insert(position, group)
            width = float(root.get("width", 0) or 0)
            height = float(root.get("height", 0) or 0)
            scale = (max(width, height) / 1024.0) if max(width, height) else 1.0
            group.set("transform", f"translate({offset[0] * scale:g} {offset[1] * scale:g})")
            for child in artwork:
                group.append(child)
            etree.indent(root, space="  ")
            drawn = etree.tostring(root, pretty_print=True, encoding="unicode")
        record["derivation"] = {
            "master": master["id"],
            "method": "rgb-affine" + ("" if offset == (0, 0) else "+press-offset"),
            "matrix": [[round(float(v), 4) for v in row] for row in matrix],
            "fitResidual": None if residual != residual else round(residual, 2),
            "samples": samples,
            "offset": list(offset),
            "geometrySha256": digest,
            "derivedAt": now(),
        }
        record["generator"]["tool"] = "Unlimited-SVG (llama-mtmd-cli) + deterministic recolour"
        if args.dry_run:
            written += 1
            continue
        with_meta = L.embed_metadata(drawn, record)
        path = L.ROOT / record["output"]["path"]
        path.write_text(with_meta, encoding="utf-8")
        record["output"]["bytes"] = len(with_meta.encode("utf-8"))
        record["output"]["sha256"] = L.sha256_bytes(with_meta.encode("utf-8"))
        written += 1

    if not args.dry_run:
        manifest["updatedAt"] = now()
        L.save_manifest(manifest)
    print(f"derived {written} states from {len(sprites)} master artworks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
