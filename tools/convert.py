#!/usr/bin/env python3
"""Convert every legacy 4D raster cell to SVG with the Unlimited-SVG model.

Stages (each is resumable through svg/manifest.json):

    run     inference for every pending job      -> svg/<theme>/states/*.svg
    qc      rasterise, score against the source, rewrite provenance
    report  tabulate results and list weak conversions

Typical use:

    python3 tools/build_catalog.py
    python3 tools/convert.py run --workers 2
    python3 tools/convert.py qc
    python3 tools/convert.py report
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

import legacy as L

TMP_DIR = L.ROOT / ".build" / "tmp"
PREVIEW_DIR = L.SVG_DIR / "previews"

_manifest_lock = threading.Lock()


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def tool_version(cli: Path) -> str:
    try:
        out = subprocess.run([str(cli), "--version"], capture_output=True, text=True, timeout=60)
        for line in ((out.stdout or "") + (out.stderr or "")).splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip()
    except Exception:  # pragma: no cover - version probe only
        pass
    return "unknown"


def generator_block(cli: Path, model: Path, mmproj: Path, temperature: float) -> dict:
    return {
        "tool": "Unlimited-SVG (llama-mtmd-cli)",
        "version": tool_version(cli),
        "model": {"name": model.name, "sha256": L.sha256_file(model)},
        "projector": {"name": mmproj.name, "sha256": L.sha256_file(mmproj)},
        "prompt": L.PROMPT,
        "temperature": temperature,
        "maxTokens": L.MAX_TOKENS,
        "contextSize": L.CONTEXT_SIZE,
        "command": (
            "llama-mtmd-cli -m <model> --mmproj <projector> --image <cell.png> "
            f'-p "{L.PROMPT}" -c {L.CONTEXT_SIZE} -n {L.MAX_TOKENS} '
            f"--temp {temperature} --no-mmproj-offload -ngl 999 --no-warmup --jinja"
        ),
    }


def build_record(
    job: L.Job,
    entry: dict,
    svg_text: str,
    info: dict,
    stats: dict,
    generator: dict,
    attempts: int,
    qc: dict | None = None,
) -> dict:
    label = job.logical_name or job.stem
    role = "" if job.states == 1 else f" [{job.role} state {job.index + 1}/{job.states}]"
    record = {
        "id": job.id,
        "title": f"{job.theme} {label}{role}",
        "sourceUrl": f"https://github.com/miyako/4d-tips-legacy-images/blob/main/{job.source_path}",
        "source": {
            "repository": "miyako/4d-tips-legacy-images",
            "theme": job.theme,
            "file": job.file,
            "path": job.source_path,
            "sha256": entry["sha256"],
            "bytes": entry["bytes"],
            "width": entry["width"],
            "height": entry["height"],
            "kind": job.kind,
            "spriteStates": job.states,
            "palette": entry["palette"],
        },
        "identity": {
            "logicalName": job.logical_name,
            "description": job.description,
            "resourceId": job.stem if job.stem.isdigit() else None,
        },
        "state": {
            "index": job.index,
            "role": job.role,
            "roleInferred": job.states > 1,
            "cell": {"x": job.x, "y": job.y, "width": job.width, "height": job.height},
            "states": job.states,
        },
        "generator": {**generator, "attempts": attempts},
        "output": {
            "path": str(job.state_file.relative_to(L.ROOT)),
            "sha256": L.sha256_bytes(svg_text.encode("utf-8")),
            **stats,
            **{k: info[k] for k in ("viewBox", "width", "height", "aspectMismatch")},
        },
        "convertedAt": now(),
        "status": "converted",
    }
    if qc:
        record["qc"] = qc
    return record


def convert_job(job: L.Job, entry: dict, args, generator_base: dict) -> dict:
    tile = L.load_tile(job)
    tile_path = L.save_tile_input(tile, TMP_DIR, f"{job.theme}-{job.stem}-{job.index}".replace("/", "_"))
    temperatures = [L.BASE_TEMPERATURE, *L.RETRY_TEMPERATURES]
    best = None
    attempt = 0
    for attempt, temperature in enumerate(temperatures, start=1):
        result = L.run_model(
            tile_path,
            cli=args.cli,
            model=args.model,
            mmproj=args.mmproj,
            temperature=temperature,
            timeout=args.timeout,
        )
        if not result["ok"]:
            best = best or {
                "status": "failed",
                "error": result.get("error"),
                "stderrTail": result.get("stderrTail"),
                "seconds": result["seconds"],
                "attempts": attempt,
            }
            continue
        svg_text, info = L.normalise_svg(result["svg"], job.width, job.height)
        stats = L.svg_stats(svg_text)
        record = build_record(
            job, entry, svg_text, info, stats,
            generator_block(args.cli, args.model, args.mmproj, temperature),
            attempt,
        )
        record["seconds"] = result["seconds"]
        best = record
        break

    if best is None:
        best = {"status": "failed", "error": "no attempts"}
    best["id"] = job.id

    if best.get("status") == "converted":
        job.state_file.parent.mkdir(parents=True, exist_ok=True)
        with_meta = L.embed_metadata(svg_text, best)
        record = best
        record["output"]["bytes"] = len(with_meta.encode("utf-8"))
        record["output"]["sha256"] = L.sha256_bytes(with_meta.encode("utf-8"))
        job.state_file.write_text(with_meta, encoding="utf-8")
    return best


def cmd_run(args) -> int:
    catalog = L.load_catalog()
    entries = {e["sourcePath"]: e for e in catalog["files"]}
    manifest = L.load_manifest()
    manifest.setdefault("records", {})

    pending = []
    for job in L.jobs(catalog):
        existing = manifest["records"].get(job.id)
        if args.force or not existing or existing.get("status") != "converted":
            pending.append(job)
    if args.theme:
        pending = [j for j in pending if j.theme == args.theme]
    if args.only:
        pending = [j for j in pending if args.only.lower() in j.id.lower()]
    if args.limit:
        pending = pending[: args.limit]

    if not pending:
        print("nothing to do — every job already converted (use --force to redo)")
        return 0

    manifest["generator"] = {
        "tool": "Unlimited-SVG (llama-mtmd-cli)",
        "version": tool_version(args.cli),
        "model": {"name": args.model.name, "sha256": L.sha256_file(args.model)},
        "projector": {"name": args.mmproj.name, "sha256": L.sha256_file(args.mmproj)},
    }
    manifest["startedAt"] = manifest.get("startedAt") or now()
    manifest["updatedAt"] = now()

    print(f"converting {len(pending)} cells with {args.workers} worker(s)")
    done = 0
    failed = 0
    started = time.time()

    def work(job: L.Job) -> dict:
        nonlocal done, failed
        return convert_job(job, entries[job.source_path], args, manifest["generator"])

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(work, job): job for job in pending}
        for future in concurrent.futures.as_completed(futures):
            job = futures[future]
            try:
                record = future.result()
            except Exception as exc:  # pragma: no cover - defensive
                record = {"id": job.id, "status": "failed", "error": repr(exc)}
            with _manifest_lock:
                manifest["records"][job.id] = record
                done += 1
                if record.get("status") != "converted":
                    failed += 1
                if done % 5 == 0 or done == len(pending):
                    L.save_manifest(manifest)
                    elapsed = time.time() - started
                    rate = elapsed / done
                    print(
                        f"  {done}/{len(pending)}  failed={failed}  "
                        f"{rate:.1f}s/cell  eta={(len(pending) - done) * rate / 60:.0f} min",
                        flush=True,
                    )
    L.save_manifest(manifest)
    print(f"done: {done - failed} converted, {failed} failed")
    return 0 if failed == 0 else 1


def rerender_previews(records: list[dict]) -> dict[str, dict]:
    svgs = []
    for record in records:
        path = L.ROOT / record["output"]["path"]
        svgs.append((record["id"], path.read_text(encoding="utf-8")))
    renders = L.render_grid(svgs)
    jobs_by_id = {j.id: j for j in L.jobs(L.load_catalog())}
    out = {}
    for record in records:
        tile = L.load_tile(jobs_by_id[record["id"]])
        render = renders[record["id"]]
        metrics = L.score(tile, render)
        out[record["id"]] = metrics
        # side-by-side preview: source cell on the left, SVG render on the right
        scale = 2
        left = tile.resize((tile.width * scale, tile.height * scale), Image.LANCZOS)
        right = render.convert("RGBA")
        width = max(left.width, right.width)
        height = max(left.height, right.height)
        panel = Image.new("RGBA", (width * 2 + 12, height + 8), (238, 238, 238, 255))
        panel.alpha_composite(left, (4, 4 + (height - left.height) // 2))
        panel.alpha_composite(right, (width + 8, 4 + (height - right.height) // 2))
        target = PREVIEW_DIR / record["source"]["theme"] / (
            f"{Path(record['source']['file']).stem}.{record['state']['index']:02d}.png"
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        panel.save(target)
        record["qc"] = {**metrics, "preview": str(target.relative_to(L.ROOT))}
        record["qc"]["score"] = round(L.fidelity_score(metrics), 4)
    return out


def cmd_qc(args) -> int:
    manifest = L.load_manifest()
    records = [r for r in manifest["records"].values() if r.get("status") == "converted"]
    if args.theme:
        records = [r for r in records if r["source"]["theme"] == args.theme]
    if args.only:
        records = [r for r in records if args.only.lower() in r["id"].lower()]
    if not records:
        print("no converted records to score")
        return 1
    print(f"scoring {len(records)} cells")
    batch = 64
    for start in range(0, len(records), batch):
        chunk = records[start : start + batch]
        rerender_previews(chunk)
        print(f"  scored {min(start + batch, len(records))}/{len(records)}", flush=True)
    # rewrite metadata so the document carries its own fidelity numbers
    for record in records:
        path = L.ROOT / record["output"]["path"]
        text = path.read_text(encoding="utf-8")
        updated = L.embed_metadata(text, record)
        record["output"]["bytes"] = len(updated.encode("utf-8"))
        record["output"]["sha256"] = L.sha256_bytes(updated.encode("utf-8"))
        path.write_text(updated, encoding="utf-8")
    manifest["updatedAt"] = now()
    L.save_manifest(manifest)
    return 0


def cmd_cleanup(args) -> int:
    """Remove backdrops the model paints behind transparent icons.

    The vision encoder sees each PNG flattened onto a light matte, so for the
    glassy themes (OS X, XP) the model often reproduces that matte as a
    full-canvas opaque shape.  A legacy button icon must stay transparent, so
    every suspect document is tested by deleting its top-level graphics
    elements one at a time; a deletion is kept only when it measurably improves
    the silhouette agreement with the source cell.
    """
    from lxml import etree

    manifest = L.load_manifest()
    jobs_by_id = {j.id: j for j in L.jobs(L.load_catalog())}
    suspects = [
        record
        for record in manifest["records"].values()
        if record.get("status") == "converted"
        and record.get("qc")
        and record["qc"]["outCoverage"] > 0.97
        and record["qc"]["refCoverage"] < 0.9
    ]
    if args.limit:
        suspects = suspects[: args.limit]
    if not suspects:
        print("no opaque-backdrop documents found")
        return 0
    print(f"inspecting {len(suspects)} documents with an opaque backdrop")

    variants = {}
    for record in suspects:
        text = (L.ROOT / record["output"]["path"]).read_text(encoding="utf-8")
        root = L.parse_svg(text)
        drawable = [
            index
            for index, child in enumerate(root)
            if etree.QName(child).localname not in ("defs", "metadata", "title", "desc")
        ]
        for index in drawable[: args.candidates]:
            probe = L.parse_svg(text)
            probe.remove(list(probe)[index])
            variants[f"{record['id']}@{index}"] = etree.tostring(
                probe, pretty_print=True, encoding="unicode"
            )

    renders = {}
    keys = list(variants)
    for start in range(0, len(keys), 64):
        chunk = keys[start : start + 64]
        renders.update(L.render_grid([(key, variants[key]) for key in chunk]))

    improved = 0
    for record in suspects:
        tile = L.load_tile(jobs_by_id[record["id"]])
        best = None
        for index in range(args.candidates):
            key = f"{record['id']}@{index}"
            if key not in renders:
                continue
            metrics = L.score(tile, renders[key])
            score = L.fidelity_score(metrics)
            if best is None or score > best[2]:
                best = (index, metrics, score)
        previous = record["qc"]["score"]
        if not best or best[2] <= previous + args.margin:
            continue
        index, metrics, score = best
        metrics["score"] = round(score, 4)
        record["qc"] = {**metrics, "preview": record["qc"].get("preview", "")}
        record["postprocess"] = [
            f"removed top-level element #{index} (opaque backdrop behind a transparent icon)"
        ]
        with_meta = L.embed_metadata(variants[f"{record['id']}@{index}"], record)
        record["output"]["bytes"] = len(with_meta.encode("utf-8"))
        record["output"]["sha256"] = L.sha256_bytes(with_meta.encode("utf-8"))
        (L.ROOT / record["output"]["path"]).write_text(with_meta, encoding="utf-8")
        improved += 1
        print(f"  {record['id']}: {previous:.3f} -> {score:.3f} (dropped element #{index})")

    manifest["updatedAt"] = now()
    L.save_manifest(manifest)
    print(f"cleaned {improved}/{len(suspects)}")
    return 0


def cmd_retry(args) -> int:
    """Best-of-N rescue for weak conversions.

    Sampling is not deterministic, so a second look often lands closer to the
    original artwork.  Each weak cell is re-converted at several temperatures in
    parallel; every candidate is rasterised and scored, and only an improvement
    replaces the existing record.  The loser files are discarded.
    """
    manifest = L.load_manifest()
    catalog = L.load_catalog()
    entries = {e["sourcePath"]: e for e in catalog["files"]}
    jobs_by_id = {j.id: j for j in L.jobs(catalog)}

    weak = [
        record
        for record in manifest["records"].values()
        if record.get("status") == "converted"
        and record.get("qc")
        and record["qc"]["score"] < args.threshold
    ]
    if args.theme:
        weak = [r for r in weak if r["source"]["theme"] == args.theme]
    weak.sort(key=lambda r: r["qc"]["score"])
    if args.limit:
        weak = weak[: args.limit]
    if not weak:
        print(f"no record below score {args.threshold}")
        return 0

    print(f"retrying {len(weak)} cells below score {args.threshold} "
          f"({len(args.temperatures)} candidates each, {args.workers} workers)")

    def candidates_for(record: dict) -> dict:
        job = jobs_by_id[record["id"]]
        tile = L.load_tile(job)
        tile_path = L.save_tile_input(
            tile, TMP_DIR, f"{job.theme}-{job.stem}-{job.index}".replace("/", "_")
        )
        found = []
        for temperature in args.temperatures:
            result = L.run_model(
                tile_path, cli=args.cli, model=args.model, mmproj=args.mmproj,
                temperature=temperature, timeout=args.timeout,
            )
            if not result["ok"]:
                continue
            svg_text, info = L.normalise_svg(result["svg"], job.width, job.height)
            found.append({"temperature": temperature, "svg": svg_text, "info": info,
                          "seconds": result["seconds"]})
        return {"record": record, "job": job, "tile": tile, "candidates": found}

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        prepared = list(pool.map(candidates_for, weak))

    pending = [p for p in prepared if p["candidates"]]
    skipped = [p for p in prepared if not p["candidates"]]
    for item in skipped:
        print(f"  {item['record']['id']}: every retry failed at the model level")

    # one rasterisation pass for every candidate
    flat = [
        (f"{item['record']['id']}@{i}", cand["svg"])
        for item in pending
        for i, cand in enumerate(item["candidates"])
    ]
    renders = {}
    for start in range(0, len(flat), 64):
        renders.update(L.render_grid(flat[start : start + 64]))

    improved = []
    for item in pending:
        key = item["record"]["id"]
        best = None
        for i, cand in enumerate(item["candidates"]):
            metrics = L.score(item["tile"], renders[f"{key}@{i}"])
            metrics["score"] = round(L.fidelity_score(metrics), 4)
            if best is None or metrics["score"] > best[1]["score"]:
                best = (cand, metrics)
        cand, metrics = best
        previous = item["record"]["qc"]["score"]
        if metrics["score"] <= previous:
            print(f"  {key}: kept original ({previous:.3f})")
            continue

        job = item["job"]
        entry = entries[item["record"]["source"]["path"]]
        stats = L.svg_stats(cand["svg"])
        updated = build_record(
            job, entry, cand["svg"], cand["info"], stats,
            generator_block(args.cli, args.model, args.mmproj, cand["temperature"]),
            int(item["record"]["generator"].get("attempts", 1)) + 1,
        )
        updated["qc"] = {**metrics, "preview": item["record"]["qc"].get("preview", "")}
        with_meta = L.embed_metadata(cand["svg"], updated)
        updated["output"]["bytes"] = len(with_meta.encode("utf-8"))
        updated["output"]["sha256"] = L.sha256_bytes(with_meta.encode("utf-8"))
        (L.ROOT / updated["output"]["path"]).write_text(with_meta, encoding="utf-8")
        updated["seconds"] = cand["seconds"]
        manifest["records"][key] = updated
        improved.append(updated)
        print(f"  {key}: {previous:.3f} -> {metrics['score']:.3f} (temp {cand['temperature']})")

    if improved:
        rerender_previews(improved)
    manifest["records"] = dict(sorted(manifest["records"].items()))
    manifest["updatedAt"] = now()
    L.save_manifest(manifest)
    print(f"improved {len(improved)}/{len(pending)}")
    return 0


def cmd_meta(args) -> int:
    """Rewrite the embedded metadata from the manifest.

    Keeps documents in sync after a metadata schema change or when a record was
    written before the generator block was known (e.g. the calibration pilot).
    """
    manifest = L.load_manifest()
    known = manifest.get("generator") or {}
    patched = 0
    for ident, record in manifest["records"].items():
        if record.get("status") != "converted":
            continue
        generator = record["generator"]
        if known.get("version") and generator.get("version") in (None, "", "unknown"):
            generator["version"] = known["version"]
            patched += 1
        if known.get("model", {}).get("sha256"):
            generator["model"]["sha256"] = known["model"]["sha256"]
        if known.get("projector", {}).get("sha256"):
            generator["projector"]["sha256"] = known["projector"]["sha256"]
        path = L.ROOT / record["output"]["path"]
        text = path.read_text(encoding="utf-8")
        updated = L.embed_metadata(text, record)
        record["output"]["bytes"] = len(updated.encode("utf-8"))
        record["output"]["sha256"] = L.sha256_bytes(updated.encode("utf-8"))
        path.write_text(updated, encoding="utf-8")
    manifest["updatedAt"] = now()
    L.save_manifest(manifest)
    print(f"metadata rewritten for {len(manifest['records'])} records ({patched} version fixes)")
    return 0


def cmd_report(args) -> int:
    manifest = L.load_manifest()
    records = manifest["records"]
    if not records:
        print("manifest is empty — run the conversion first")
        return 1
    converted = {k: v for k, v in records.items() if v.get("status") == "converted"}
    failed = {k: v for k, v in records.items() if v.get("status") != "converted"}
    scored = [v for v in converted.values() if v.get("qc")]

    print(f"records      {len(records)}")
    print(f"converted    {len(converted)}")
    print(f"failed       {len(failed)}")
    for ident, value in failed.items():
        print(f"   ! {ident}: {value.get('error')}")

    if scored:
        iou = np.array([v["qc"]["iou"] for v in scored])
        mae = np.array([v["qc"]["mae"] for v in scored])
        print(f"scored       {len(scored)}")
        print(f"IoU   mean {iou.mean():.3f}  median {np.median(iou):.3f}  min {iou.min():.3f}")
        print(f"MAE   mean {mae.mean():.1f}  median {np.median(mae):.1f}  max {mae.max():.1f}")
        weak = sorted(scored, key=lambda v: L.fidelity_score(v["qc"]))[: args.weak]
        print(f"\nweakest {len(weak)}:")
        for value in weak:
            qc = value["qc"]
            print(
                f"   {value['id']:<38} IoU {qc['iou']:.3f}  MAE {qc['mae']:.1f}  "
                f"{value['seconds'] if 'seconds' in value else ''}"
            )
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, default=L.DEFAULT_CLI)
    parser.add_argument("--model", type=Path, default=L.DEFAULT_MODEL)
    parser.add_argument("--mmproj", type=Path, default=L.DEFAULT_MMPROJ)
    parser.add_argument("--timeout", type=int, default=900)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run inference for pending jobs")
    run.add_argument("--workers", type=int, default=2)
    run.add_argument("--limit", type=int, default=0)
    run.add_argument("--theme")
    run.add_argument("--only")
    run.add_argument("--force", action="store_true")
    run.set_defaults(func=cmd_run)

    qc = sub.add_parser("qc", help="rasterise and score converted jobs")
    qc.add_argument("--theme")
    qc.add_argument("--only")
    qc.set_defaults(func=cmd_qc)

    cleanup = sub.add_parser("cleanup", help="drop opaque backdrops behind transparent icons")
    cleanup.add_argument("--candidates", type=int, default=3)
    cleanup.add_argument("--margin", type=float, default=0.02)
    cleanup.add_argument("--limit", type=int, default=0)
    cleanup.set_defaults(func=cmd_cleanup)

    retry = sub.add_parser("retry", help="best-of-N rescue for weak conversions")
    retry.add_argument("--threshold", type=float, default=0.78)
    retry.add_argument("--temperatures", type=float, nargs="+", default=[0.45, 0.6, 0.75])
    retry.add_argument("--theme")
    retry.add_argument("--limit", type=int, default=0)
    retry.add_argument("--workers", type=int, default=2)
    retry.set_defaults(func=cmd_retry)

    meta = sub.add_parser("meta", help="rewrite embedded metadata from the manifest")
    meta.set_defaults(func=cmd_meta)

    report = sub.add_parser("report", help="summarise the manifest")
    report.add_argument("--weak", type=int, default=12)
    report.set_defaults(func=cmd_report)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
