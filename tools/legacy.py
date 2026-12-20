#!/usr/bin/env python3
"""Shared helpers for the legacy 4D raster → SVG pipeline.

Responsibilities:
  * catalogue access and job derivation (one job per sprite cell);
  * image preparation for the vision model;
  * invoking the Unlimited-SVG CLI (`llama-mtmd-cli`);
  * SVG validation, normalisation and provenance embedding;
  * headless rasterisation (Chrome) and fidelity scoring.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from lxml import etree
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SVG_DIR = ROOT / "svg"
CATALOG_PATH = SVG_DIR / "catalog.json"
MANIFEST_PATH = SVG_DIR / "manifest.json"

# ---------------------------------------------------------------- configuration

DEFAULT_CLI = Path.home() / "Documents/GitHub/Unlimited-SVG/build/macos-arm64/llama-mtmd-cli"
DEFAULT_MODEL = Path.home() / "Documents/GitHub/Unlimited-SVG/models/Unlimited-SVG-Q8_0.gguf"
DEFAULT_MMPROJ = Path.home() / "Documents/GitHub/Unlimited-SVG/models/mmproj-Unlimited-SVG-F16.gguf"

PROMPT = "SVG:"
CONTEXT_SIZE = 32768
MAX_TOKENS = 30000
BASE_TEMPERATURE = 0.6
RETRY_TEMPERATURES = (0.45, 0.75)

CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
RENDER_SIZE = 256
CHROMA = (255, 0, 255)

NS_LEGACY = "https://github.com/miyako/4d-tips-legacy-images/ns#"
NS_DC = "http://purl.org/dc/elements/1.1/"
NS_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
SVG_NS = "http://www.w3.org/2000/svg"


# ------------------------------------------------------------------- catalog


def load_catalog(path: Path = CATALOG_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def job_id(theme: str, stem: str, index: int) -> str:
    return f"{theme}/{stem}#{index}"


@dataclass(frozen=True)
class Job:
    theme: str
    stem: str
    file: str
    source_path: str
    index: int
    role: str
    x: int
    y: int
    width: int
    height: int
    states: int
    kind: str
    logical_name: str | None
    description: str

    @property
    def id(self) -> str:
        return job_id(self.theme, self.stem, self.index)

    @property
    def state_file(self) -> Path:
        return SVG_DIR / self.theme / "states" / f"{self.stem}.{self.index:02d}-{self.role}.svg"


def jobs(catalog: dict) -> list[Job]:
    out: list[Job] = []
    for entry in catalog["files"]:
        layout = entry["layout"]
        if layout:
            for tile in layout["tiles"]:
                out.append(
                    Job(
                        theme=entry["theme"],
                        stem=entry["stem"],
                        file=entry["file"],
                        source_path=entry["sourcePath"],
                        index=tile["index"],
                        role=tile["role"],
                        x=tile["x"],
                        y=tile["y"],
                        width=tile["width"],
                        height=tile["height"],
                        states=layout["states"],
                        kind=entry["kind"],
                        logical_name=entry["logicalName"],
                        description=entry["description"],
                    )
                )
        else:
            bbox = entry.get("contentBBox") or [0, 0, entry["width"] - 1, entry["height"] - 1]
            out.append(
                Job(
                    theme=entry["theme"],
                    stem=entry["stem"],
                    file=entry["file"],
                    source_path=entry["sourcePath"],
                    index=0,
                    role="single",
                    x=0,
                    y=0,
                    width=entry["width"],
                    height=entry["height"],
                    states=1,
                    kind=entry["kind"],
                    logical_name=entry["logicalName"],
                    description=entry["description"],
                )
            )
    return out


# -------------------------------------------------------------- image input


def load_tile(job: Job) -> Image.Image:
    """Crop the sprite cell and normalise it for the vision encoder.

    Icons are converted at their native size: upscaling before inference made
    the model invent a backdrop (measured during calibration), so the pixel
    grid is preserved and only degenerate strips (backgrounds a few pixels
    wide) are enlarged.
    """
    source = Image.open(ROOT / job.source_path).convert("RGBA")
    tile = source.crop((job.x, job.y, job.x + job.width, job.y + job.height))
    if min(tile.size) < 8:
        factor = max(1, 8 // min(tile.size))
        tile = tile.resize((tile.width * factor, tile.height * factor), Image.LANCZOS)
    return tile


def save_tile_input(tile: Image.Image, directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.png"
    tile.save(path)
    return path


# ------------------------------------------------------------------ inference

SVG_RE = re.compile(r"<svg\b.*?</svg\s*>", re.S | re.I)


def run_model(
    image_path: Path,
    cli: Path = DEFAULT_CLI,
    model: Path = DEFAULT_MODEL,
    mmproj: Path = DEFAULT_MMPROJ,
    temperature: float = BASE_TEMPERATURE,
    timeout: int = 900,
) -> dict:
    """Run one conversion; return {ok, svg, seconds, stdoutBytes, stderr}."""
    command = [
        str(cli),
        "-m", str(model),
        "--mmproj", str(mmproj),
        "--image", str(image_path),
        "-p", PROMPT,
        "-c", str(CONTEXT_SIZE),
        "-n", str(MAX_TOKENS),
        "--temp", f"{temperature}",
        "--no-mmproj-offload",
        "-ngl", "999",
        "--no-warmup",
        "--jinja",
    ]
    started = time.time()
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "svg": None, "seconds": round(time.time() - started, 2),
                "error": f"timeout after {timeout}s", "stderr": ""}
    seconds = round(time.time() - started, 2)
    stdout = completed.stdout or ""
    match = SVG_RE.search(stdout)
    result = {
        "ok": completed.returncode == 0 and bool(match),
        "svg": match.group(0) if match else None,
        "seconds": seconds,
        "stdoutBytes": len(stdout.encode("utf-8")),
        "stderrTail": "\n".join((completed.stderr or "").strip().splitlines()[-4:]),
        "returncode": completed.returncode,
        "temperature": temperature,
    }
    if not match:
        result["error"] = "no complete <svg> document in model output"
    return result


# --------------------------------------------------------- SVG normalisation

def parse_svg(svg_text: str) -> etree._Element:
    parser = etree.XMLParser(remove_comments=False, recover=False)
    return etree.fromstring(svg_text.encode("utf-8"), parser)


def normalise_svg(svg_text: str, width: int, height: int) -> tuple[str, dict]:
    """Give the document an intrinsic size that matches the legacy cell.

    The model always answers with a large square canvas (typically 1024x1024).
    The vector coordinate system is kept exactly as generated — cropping a
    viewBox risks clipping strokes — but `width`/`height` are set to the legacy
    icon geometry so a 4D picture object lays the icon out at the original size.
    """
    root = parse_svg(svg_text)
    if root.tag != f"{{{SVG_NS}}}svg":
        root.tag = f"{{{SVG_NS}}}svg"
    view_box = root.get("viewBox")
    if view_box:
        parts = [float(v) for v in re.split(r"[,\s]+", view_box.strip())]
        vb_w, vb_h = parts[2], parts[3]
    else:
        vb_w = float(root.get("width", 1024))
        vb_h = float(root.get("height", 1024))
        root.set("viewBox", f"0 0 {vb_w:g} {vb_h:g}")
    aspect = vb_w / vb_h if vb_h else 1.0
    target_aspect = width / height if height else 1.0
    if abs(aspect - target_aspect) / target_aspect > 0.02:
        # Keep the generated aspect; report the mismatch in the profile.
        out_w = width
        out_h = max(1, round(width / aspect))
        mismatch = True
    else:
        out_w, out_h = width, height
        mismatch = False
    root.set("width", str(out_w))
    root.set("height", str(out_h))
    info = {
        "viewBox": root.get("viewBox"),
        "width": out_w,
        "height": out_h,
        "canvasViewBox": view_box or root.get("viewBox"),
        "aspectMismatch": mismatch,
        "generatedAspect": round(aspect, 4),
    }
    return etree.tostring(root, pretty_print=True, xml_declaration=False, encoding="unicode"), info


def embed_metadata(svg_text: str, record: dict) -> str:
    """Attach Dublin-Core style provenance to the document."""
    root = parse_svg(svg_text)
    for child in root.findall(f"{{{SVG_NS}}}metadata"):
        root.remove(child)

    meta = etree.SubElement(root, f"{{{SVG_NS}}}metadata")
    rdf = etree.SubElement(
        meta,
        f"{{{NS_RDF}}}RDF",
        nsmap={"rdf": NS_RDF, "dc": NS_DC, "legacy": NS_LEGACY},
    )
    desc = etree.SubElement(rdf, f"{{{NS_RDF}}}Description")
    desc.set(f"{{{NS_RDF}}}about", "")

    def add(namespace: str, name: str, value) -> None:
        if value is None:
            return
        node = etree.SubElement(desc, f"{{{namespace}}}{name}")
        node.text = str(value)

    source = record["source"]
    identity = record["identity"]
    state = record["state"]
    generator = record["generator"]

    add(NS_DC, "title", record["title"])
    add(NS_DC, "description", identity["description"])
    add(NS_DC, "source", record["sourceUrl"])
    add(NS_LEGACY, "theme", source["theme"])
    add(NS_LEGACY, "originalFile", source["file"])
    add(NS_LEGACY, "originalPath", source["path"])
    add(NS_LEGACY, "logicalName", identity["logicalName"])
    add(NS_LEGACY, "resourceId", identity["resourceId"])
    add(NS_LEGACY, "kind", source["kind"])
    add(NS_LEGACY, "stateIndex", state["index"])
    add(NS_LEGACY, "stateRole", state["role"])
    add(NS_LEGACY, "spriteStates", source["spriteStates"])
    add(NS_LEGACY, "cell", f"{state['cell']['x']},{state['cell']['y']},{state['cell']['width']}x{state['cell']['height']}")
    add(NS_LEGACY, "sourceSha256", source["sha256"])
    add(NS_LEGACY, "generator", generator["tool"])
    add(NS_LEGACY, "generatorVersion", generator["version"])
    add(NS_LEGACY, "model", generator["model"]["name"])
    add(NS_LEGACY, "modelSha256", generator["model"]["sha256"])
    add(NS_LEGACY, "projector", generator["projector"]["name"])
    add(NS_LEGACY, "prompt", generator["prompt"])
    add(NS_LEGACY, "temperature", generator["temperature"])
    add(NS_LEGACY, "maxTokens", generator["maxTokens"])
    add(NS_LEGACY, "contextSize", generator["contextSize"])
    add(NS_LEGACY, "convertedAt", record["convertedAt"])
    derivation = record.get("derivation") or {}
    if derivation:
        add(NS_LEGACY, "derivedFrom", derivation.get("master"))
        add(NS_LEGACY, "derivationMethod", derivation.get("method"))
        add(NS_LEGACY, "colourMatrix", ";".join(",".join(str(v) for v in row) for row in derivation.get("matrix", [])))
        add(NS_LEGACY, "geometrySha256", derivation.get("geometrySha256"))
        add(NS_LEGACY, "sharedArtwork", "true")
        add(NS_LEGACY, "artworkMasterState", "enabled")
    postprocess = record.get("postprocess") or []
    for index, step in enumerate(postprocess, start=1):
        add(NS_LEGACY, f"postprocess{index}", step)
    qc = record.get("qc") or {}
    if qc:
        add(NS_LEGACY, "fidelityIoU", qc.get("iou"))
        add(NS_LEGACY, "fidelityMAE", qc.get("mae"))

    etree.indent(rdf, space="  ")
    return etree.tostring(root, pretty_print=True, xml_declaration=False, encoding="unicode")


def svg_stats(svg_text: str) -> dict:
    root = parse_svg(svg_text)
    counts: dict[str, int] = {}
    for node in root.iter():
        tag = etree.QName(node).localname
        counts[tag] = counts.get(tag, 0) + 1
    return {
        "bytes": len(svg_text.encode("utf-8")),
        "elements": counts.get("path", 0) + counts.get("rect", 0) + counts.get("circle", 0)
        + counts.get("ellipse", 0) + counts.get("polygon", 0) + counts.get("line", 0),
        "paths": counts.get("path", 0),
        "gradients": counts.get("linearGradient", 0) + counts.get("radialGradient", 0),
        "text": counts.get("text", 0),
    }


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# ----------------------------------------------------------------- rendering

GRID_COLUMNS = 16


def scope_ids(markup: str, prefix: str) -> str:
    """Namespace the document's ids so many SVGs can share one HTML page.

    SVG ids are document-global, not svg-global: gradients called `#button` in
    two cells of a review grid would otherwise make the second cell paint with
    the first cell's gradient.  Every defined id and every `#id` reference is
    therefore prefixed per cell.
    """
    ids = set(re.findall(r'\bid="([^"]+)"', markup))
    for name in ids:
        escaped = re.escape(name)
        markup = re.sub(rf'\bid="{escaped}"', f'id="{prefix}-{name}"', markup)
        markup = re.sub(rf"#{escaped}(?![\w.:-])", f"#{prefix}-{name}", markup)
    return markup


def render_grid(svgs: list[tuple[str, str]], size: int = RENDER_SIZE) -> dict[str, Image.Image]:
    """Rasterise many SVG documents with one headless Chrome call.

    Returns {id: RGBA image}.  The page uses a magenta backdrop so the PNG can
    be chroma-keyed back into an alpha channel.
    """
    if not svgs:
        return {}
    columns = min(GRID_COLUMNS, len(svgs))
    rows = (len(svgs) + columns - 1) // columns
    cells = []
    for position, (_, markup) in enumerate(svgs):
        body = re.sub(r"<\?xml[^>]*\?>", "", markup)
        body = scope_ids(body, f"c{position}")
        # fit the document's own aspect ratio inside the square cell so tall
        # strip documents are not distorted before scoring
        match = re.search(r"<svg[^>]*?width=\"([\d.]+)\"[^>]*?height=\"([\d.]+)\"", body)
        if match:
            aspect = float(match.group(1)) / float(match.group(2))
        else:
            aspect = 1.0
        if aspect >= 1:
            fit_w, fit_h = size, max(1, round(size / aspect))
        else:
            fit_w, fit_h = max(1, round(size * aspect)), size
        cells.append(
            f'<div class="cell"><div class="fit" style="width:{fit_w}px;height:{fit_h}px">{body}</div></div>'
        )
    html = (
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        f"html,body{{margin:0;padding:0;background:rgb{CHROMA};}}"
        f".grid{{display:grid;grid-template-columns:repeat({columns},{size}px);gap:0;}}"
        f".cell{{width:{size}px;height:{size}px;overflow:hidden;display:flex;"
        "align-items:center;justify-content:center;}"
        ".fit>svg{display:block;width:100%;height:100%;}"
        "</style></head><body><div class='grid'>" + "".join(cells) + "</div></body></html>"
    )
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        page = tmpdir / "grid.html"
        page.write_text(html, encoding="utf-8")
        shot = tmpdir / "grid.png"
        command = [
            str(CHROME),
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            f"--window-size={columns * size},{rows * size}",
            f"--screenshot={shot}",
            page.as_uri(),
        ]
        subprocess.run(command, capture_output=True, timeout=600)
        if not shot.exists():
            raise RuntimeError("chrome did not produce a screenshot")
        sheet = Image.open(shot).convert("RGB")

    out: dict[str, Image.Image] = {}
    for position, (ident, _) in enumerate(svgs):
        column = position % columns
        row = position // columns
        box = (column * size, row * size, (column + 1) * size, (row + 1) * size)
        out[ident] = chroma_key(sheet.crop(box))
    return out


def chroma_key(image: Image.Image) -> Image.Image:
    rgb = np.asarray(image.convert("RGB")).astype(np.int16)
    key = np.array(CHROMA, dtype=np.int16)
    distance = np.abs(rgb - key).max(axis=2)
    alpha = np.where(distance <= 24, 0, 255).astype(np.uint8)
    out = np.dstack([rgb.astype(np.uint8), alpha])
    return Image.fromarray(out, "RGBA")


# ------------------------------------------------------------------ fidelity


def _flatten(image: Image.Image, size: int) -> tuple[np.ndarray, np.ndarray]:
    """Rasterise onto a square canvas, preserving aspect (same fit as the renderer)."""
    image = image.convert("RGBA")
    if image.size != (size, size):
        width, height = image.size
        scale = min(size / width, size / height)
        scaled = (max(1, round(width * scale)), max(1, round(height * scale)))
        fitted = image.resize(scaled, Image.LANCZOS)
        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        canvas.alpha_composite(fitted, ((size - scaled[0]) // 2, (size - scaled[1]) // 2))
        image = canvas
    array = np.asarray(image).astype(np.float32)
    background = Image.new("RGBA", image.size, (255, 255, 255, 255))
    background.alpha_composite(image)
    return np.asarray(background.convert("RGB"), dtype=np.float32), array[..., 3]


def score(reference: Image.Image, render: Image.Image, size: int = RENDER_SIZE) -> dict:
    ref_rgb, ref_alpha = _flatten(reference, size)
    out_rgb, out_alpha = _flatten(render, size)
    diff = np.abs(ref_rgb - out_rgb).mean(axis=2)
    ref_mask = ref_alpha > 32
    out_mask = out_alpha > 32
    union = (ref_mask | out_mask).sum()
    inter = (ref_mask & out_mask).sum()
    iou = float(inter / union) if union else 0.0
    # Colour agreement inside the intersection (shape-independent colour error)
    both = ref_mask & out_mask
    colour = float(np.abs(ref_rgb - out_rgb).mean(axis=2)[both].mean()) if both.any() else 255.0
    return {
        "iou": round(iou, 4),
        "mae": round(float(diff.mean()), 2),
        "p90": round(float(np.percentile(diff, 90)), 2),
        "colourMae": round(colour, 2),
        "refCoverage": round(float(ref_mask.mean()), 4),
        "outCoverage": round(float(out_mask.mean()), 4),
    }


def fidelity_score(metrics: dict) -> float:
    """Single ranking number: shape agreement first, then colour."""
    return max(0.0, metrics["iou"]) - 0.35 * (metrics["mae"] / 255.0)


# ------------------------------------------------------------------ manifest


def load_manifest() -> dict:
    if MANIFEST_PATH.exists():
        return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return {"schema": "4d-legacy-images/manifest/1", "records": {}}


def save_manifest(manifest: dict) -> None:
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    ordered = dict(sorted(manifest["records"].items()))
    manifest["records"] = ordered
    MANIFEST_PATH.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
