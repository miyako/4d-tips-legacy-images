# Legacy 4D raster icons → SVG: conversion process and provenance

This document describes how the PNG renditions in this repository were turned
into SVG with [Unlimited-SVG](https://github.com/miyako/Unlimited-SVG) (Baidu's
image→SVG model running locally through `llama-mtmd-cli`), and how every output
stays traceable to its original theme, file, logical icon name and state.

The output is meant to be consumed by a **form-upgrade converter** that rewrites
forms produced by the 4D 2004 form wizard, so the identity of each asset (which
theme it belongs to, which toolbar icon it is, which button state it represents)
matters as much as the artwork itself.

---

## 1. What is in the archive

| | |
|---|---|
| Themes | 8 folders: `São Paulo`, `Philadelphia`, `Marker`, `XP`, `Nostalgia`, `OS X`, `Glass`, `Hi Tech` |
| Raster files | 140 PNGs |
| Convertible cells | 431 (a "classic" icon is a 4-state strip, see below) |
| Missing in the archive | `Graph`/`ShowSubset`/`Report` for some themes, `NextPage`/`PreviousPage` outside `Nostalgia`/`OS X`, per the README table |

Two kinds of source files exist:

* **4-state sprite strips** — `48×192` (Glass, OS X, XP) and `32×128`
  (São Paulo, Philadelphia). Four stacked cells, one per button state.
* **Single-cell icons and chrome** — `32×32` (Marker), `27×27` (Nostalgia),
  `19×18` (Nostalgia navigation glyphs), `32×22` (Hi Tech), plus three
  non-icon assets: `XP/Background.png` (`4×20`), `OS X/Background.png`
  (`5×22`) and `XP/Detail.png` (`640×4`, a separator rule).

### State order (measured, not assumed)

The 4D 2004 resource format stores button icons as four stacked cells. The
catalog does not take the ordering on faith — every cell is measured
(opaque ratio, bounding box, mean RGB, channel spread) and the evidence is
stored next to the inferred role:

| Cell | Role | Evidence |
|---|---|---|
| 0 | `enabled` | first cell, full-brightness artwork |
| 1 | `over` | rollover cell (brighter / colour-shifted) |
| 2 | `down` | pressed cell (inset or offset artwork) |
| 3 | `disabled` | desaturated artwork: all channels collapse to one value |

The **cell index stays authoritative**; the role name is a documented
inference (`roleInferred: true`), so a consumer may key on `0..3` and never be
misled. (In `Glass` and `XP`, cells 1 and 2 are visually almost identical — the
themes simply did not distinguish hover from pressed.)

Nostalgia's `10004`…`10055` files are unnamed REZ resources: they are kept under
their resource id and marked `role unknown` in the catalog rather than guessed.

---

## 2. The process

Five stages, all repeatable. Each stage is resumable and writes into `svg/`.

```
PNG archive ──①  catalog ──> svg/catalog.json
                              │
                              ├──②  convert (per cell) ──> svg/<theme>/states/*.svg
                              │        └── Unlimited-SVG ── llama-mtmd-cli
                              ├──③  qc (rasterise + score) ──> svg/previews/*.png
                              ├──④  cleanup (drop invented backdrops)
                              ├──⑤  retry weak cells (best-of-N)
                              ├──⑥  derive states from one artwork (colour-only)
                              └──⑦  compose ──> svg/<theme>/<file>.svg   (1:1 with PNG)
                                             ├─> svg/index.json           (lookup)
                                             └─> svg/contact-sheet.html   (review)
```

### ① Inventory — `tools/build_catalog.py`

Reads every PNG, records theme, file name, logical icon name, description,
dimensions, byte size, SHA-256, dominant colours, sprite layout and per-cell
statistics. Output: `svg/catalog.json`. Nothing is converted before the
inventory is complete, so the asset list can be audited independently of the
model's output.

### ② Conversion — `tools/convert.py run`

Every **cell** (not every PNG) is sent to the model separately, because a
stacked strip is a composite no vision model should be asked to redraw as one
picture.

* Input preparation: the cell is cropped at native resolution and saved as PNG.
  Upscaling was tried and rejected — an 8× upscale made the model invent a
  backdrop and pushed the fidelity score down (`IoU 0.82 → 0.60` in
  calibration). Only degenerate strips (min side < 8 px, i.e. the backgrounds)
  are enlarged.
* Inference (exactly what the 4D component sends):

  ```sh
  llama-mtmd-cli -m Unlimited-SVG-Q8_0.gguf --mmproj mmproj-Unlimited-SVG-F16.gguf \
    --image <cell>.png -p "SVG:" -c 32768 -n 30000 --temp 0.6 \
    --no-mmproj-offload -ngl 999 --no-warmup --jinja
  ```

* Output handling: the `<svg>…</svg>` document is extracted from stdout,
  parsed, given the legacy cell size (`width`/`height` = 48×48, 32×32, …) while
  keeping the generated `viewBox` intact, provenance is embedded, and the file
  is written to `svg/<theme>/states/<stem>.<index>-<role>.svg`.
* Two workers run concurrently (~8 s/cell on an Apple M5 Pro; the model is
  ~4 GB and each worker holds its own copy).

### ③ Quality control — `tools/convert.py qc`

Because the model is generative, "it produced an SVG" is not the same as "it
produced *this* icon". Each SVG is rasterised headlessly (one Chrome call per
batch of 64 documents), chroma-keyed back to RGBA and compared with its source
cell:

| Metric | Meaning |
|---|---|
| `iou` | intersection-over-union of the alpha silhouettes (shape agreement) |
| `mae` | mean per-pixel RGB error, both composited on white |
| `colourMae` | colour error restricted to the shared silhouette |
| `score` | `iou − 0.35·(mae/255)`, the ranking number used everywhere |

Scores are written into the manifest **and** into each SVG's metadata, and a
side-by-side preview (`source | render`) is stored per cell in `svg/previews/`.

Two measurement traps are worth recording, because both silently flattered the
scores before they were found:

* the grid renderer puts many documents on one HTML page, and SVG ids are
  document-global — two icons that both define `#gloss` made the second icon
  paint with the first icon's gradient. Ids are now namespaced per cell
  (`scope_ids`), and batched renders match single renders exactly.
* cells that are not square (Hi Tech 32×22, Nostalgia 19×18, `XP/Background`
  4×20, `XP/Detail` 640×4) were being stretched to a square before comparison
  while the render was letterboxed. Both sides are now letterboxed, which
  raised Hi Tech from 0.51 to 0.85 purely by measuring it correctly.

### ④ Backdrop cleanup — `tools/convert.py cleanup`

The vision encoder is handed the cell flattened onto a light matte, so in the
glassy themes (OS X, XP) the model frequently reproduces that matte as an opaque
full-canvas shape. A button icon must keep its transparency, so 155 documents
with `outCoverage > 0.97` against a mostly transparent source are probed: each
top-level graphics element is deleted in turn, the result is rasterised, and a
deletion is kept **only** if it improves the silhouette agreement with the
source. Nothing is removed on guesswork — the removal is measured and recorded
as `postprocess` in the manifest. Median gain on the affected cells: **+0.29
IoU** (e.g. 0.53 → 0.83 for `OS X/Cancel#0`).

### ⑤ Rescue — `tools/convert.py retry`

Sampling is not deterministic, so cells scoring below `0.78` are re-converted
at two further temperatures (`0.45`, `0.75`); every candidate is rasterised and
scored, and only a genuine improvement replaces the existing file. This is
best-of-3 in practice, and it is where most of the remaining gains came from.

### ⑥ State derivation — `tools/derive.py`

Four independent renditions of the same button drift apart: the model invents a
slightly different bevel, arrow or shadow for each state, and the button
"flickers" when the pointer moves. So only the **`enabled` cell is generated**;
the other three are derived from it.

* The generated `enabled` document is the **master artwork**. It is never
  re-drawn for another state.
* The per-state change is measured on the *legacy* cells: an affine RGB
  transform (`3×4`) is fitted by least squares between the master PNG cell and
  the target PNG cell, then applied to every colour literal of the SVG
  (`fill`, `stroke`, `stop-color`, inline `style=`). That is exactly the
  brightening, dimming and desaturation the 2004 artwork really used — no
  guessed opacity.
* One refinement round re-fits the residual between the rendered result and the
  target cell, which absorbs the gap between "colour literal" and "composited
  pixel".
* When the legacy artwork genuinely shifts in its pressed state, a whole-pixel
  offset (accepted only when it improves silhouette overlap by ≥ 2 %) is
  applied as a `translate()` on an identifying `g id="press-offset"` — the shape
  itself is untouched.
* `legacy:geometrySha256` is computed over the document with all colours
  blanked, so identical geometry ≠ identical bytes: `verify.py` recomputes it
  and fails if any state ever diverges from its master.

`svg/index.json` publishes the result per icon:

```json
"artwork": {
  "shared": true,
  "sha256": "96c65730ad74…",
  "master": "Glass/Cancel#0",
  "masterState": "enabled",
  "modifiers": "colour-only (RGB affine fitted per state against the legacy cells)"
}
```

Measured over all 431 cells, the shared-artwork states score slightly *better*
than four independently generated ones (see §7). Where the legacy art is
literally identical — Glass uses the same pixels for `over` and `down` in all 20
sprites — the derived files are identical too.

**Deliberate limit:** the states are stored as four colour variants of one
geometry rather than one geometry plus `<filter><feColorMatrix>`, because 4D's
own SVG renderer cannot be relied on to support filters. A renderer that does
support them can collapse the file further; the colour matrices are recorded per
state in `svg/manifest.json` (`derivation.matrix`) for exactly that purpose.

### ⑦ Composition — `tools/compose.py`

Reassembles one SVG **per original PNG** so the archive keeps its 1:1 mapping:

* strips become a single `48×192` (or `32×128`) document whose four
  `/`/`<g id="state-00-enabled">` groups are the converted cells, each scaled
  into its original cell rectangle, with element ids namespaced per state
  (`s0-rim`, `s1-rim`, …) so gradients and filters never collide;
* single-cell files are copied with their metadata title normalised;
* `svg/index.json` and `svg/contact-sheet.html` are generated.

---

## 3. Provenance and profile model

### File layout

```
svg/
  catalog.json                     # source inventory (what exists, hashes, layout)
  manifest.json                    # one record per converted cell (what was produced)
  index.json                       # lookup table for the upgrade converter
  contact-sheet.html               # human review page
  <theme>/<file>.svg               # 1:1 with <theme>/<file>.png
  <theme>/states/<stem>.<i>-<role>.svg   # individual cells
  previews/<theme>/<stem>.<i>.png        # source vs render
```

The theme folder names are preserved byte-for-byte (including the space in
`OS X` and the diacritic in `São Paulo`) so a path can be reconstructed from the
original resource name alone.

### Identity of a cell

```
<theme>/<stem>#<index>          e.g.  XP/Cancel#2
```

* `<theme>` — folder name; identifies the visual theme of the legacy form.
* `<stem>` — original PNG base name; equals the logical 4D icon name for the
  main toolbar set (`Cancel`, `FirstRecord`, …) or the REZ resource id
  (`10004`, `23`).
* `<index>` — sprite cell, i.e. the button state.

### Embedded metadata (inside every SVG)

A `<metadata>` block carries RDF/Dublin Core plus a private namespace so the
identity travels with the file even when it is copied out of this repository:

```xml
<metadata><rdf:RDF xmlns:rdf="…" xmlns:dc="…" xmlns:legacy="…">
  <rdf:Description rdf:about="">
    <dc:title>XP Cancel [enabled state 1/4]</dc:title>
    <dc:description>Abandon the current data entry and restore the previous values.</dc:description>
    <dc:source>https://github.com/miyako/4d-tips-legacy-images/blob/main/XP/Cancel.png</dc:source>
    <legacy:theme>XP</legacy:theme>
    <legacy:originalFile>Cancel.png</legacy:originalFile>
    <legacy:originalPath>XP/Cancel.png</legacy:originalPath>
    <legacy:logicalName>Cancel</legacy:logicalName>
    <legacy:kind>sprite</legacy:kind>
    <legacy:stateIndex>0</legacy:stateIndex>
    <legacy:stateRole>enabled</legacy:stateRole>
    <legacy:spriteStates>4</legacy:spriteStates>
    <legacy:cell>0,0,48x48</legacy:cell>
    <legacy:sourceSha256>…</legacy:sourceSha256>
    <legacy:generator>Unlimited-SVG (llama-mtmd-cli)</legacy:generator>
    <legacy:generatorVersion>1.2.0-dev (build 1, commit 7b923e6)</legacy:generatorVersion>
    <legacy:model>Unlimited-SVG-Q8_0.gguf</legacy:model>
    <legacy:modelSha256>…</legacy:modelSha256>
    <legacy:prompt>SVG:</legacy:prompt>
    <legacy:temperature>0.6</legacy:temperature>
    <legacy:fidelityIoU>0.96</legacy:fidelityIoU>
    <legacy:fidelityMAE>44.38</legacy:fidelityMAE>
    <legacy:convertedAt>2026-12-20T11:50:28+00:00</legacy:convertedAt>
  </rdf:Description>
</rdf:RDF></metadata>
```

Composed strip files instead carry `legacy:spriteLayout`
(`enabled@0,0,48x48 over@0,48,48x48 …`) and `legacy:states` (`0:enabled 1:over …`)
so the mapping from group id to legacy cell is unambiguous.

### Machine-readable manifest

`svg/manifest.json` is keyed by the cell id and stores, per record:

| Section | Contents |
|---|---|
| `source` | theme, file, path, SHA-256, bytes, pixel size, palette, state count |
| `identity` | logical name, description, REZ resource id |
| `state` | cell index, role, inferred flag, cell rectangle |
| `generator` | tool, version, model + projector names and SHA-256, prompt, temperature, token/context budget, attempts |
| `output` | SVG path, SHA-256, element/path counts, viewBox, intrinsic size |
| `qc` | `iou`, `mae`, `colourMae`, `score`, preview path |
| `convertedAt` | UTC timestamp |

`svg/index.json` is the convenience view for the upgrade converter:
`themes[theme][logicalName].stateFiles.{enabled,over,down,disabled}.path` plus a
flat `bySourcePath["XP/Cancel.png"]` map for lookups that start from a legacy
resource path.

---

## 4. Using the output in the form-upgrade converter

1. **Identify the legacy icon.** The wizard stored the icon by resource name;
   match it against `index.json → bySourcePath` (when you have the original
   path) or `themes[theme][name]`.
2. **Identify the theme.** Theme is a per-form property of the legacy wizard
   (list/detail form chrome). Pick the matching theme folder; do not mix
   `XP` artwork into a `Glass` form.
3. **Choose the state.**
   * A modern 4D button takes a *single* picture: use
     `svg/<theme>/states/<stem>.00-enabled.svg` (vector, intrinsic size equal to
     the legacy cell, e.g. 48×48). Files that were never strips (Marker,
     Nostalgia, Hi Tech, the chrome images) have a single cell named
     `<stem>.00-single.svg`; in `index.json` the key is `single` instead of
     `enabled`, so `stateFiles.enabled ?? stateFiles.single` is the safe lookup.
   * If you want a faithful reproduction of the legacy strip, or you are
     driving states yourself (CSS/`OBJECT SET FORMAT`, picture rollover), use
     `<theme>/<file>.svg` and reference the groups `#state-00-enabled`,
     `#state-01-over`, `#state-02-down`, `#state-03-disabled` — or assemble a
     four-cell control from the individual state files.
4. **Chrome assets.** `Background`/`Detail` are strips intended for tiling or
   stretching, not icons; keep them as `preserveAspectRatio="none"` fills.

---

## 5. Caveats worth knowing before wiring this into a converter

* **Generative, not traced.** Unlimited-SVG re-draws the image as editable
  paths and gradients. It is faithful on average (`svg/manifest.json` carries
  the per-file score) but it is not a pixel-exact trace: expect small
  differences in bevels, arrowheads and anti-aliased edges, and treat
  low-scoring files as "review me", not "trust me".
* **The four states share one artwork.** Only the `enabled` cell is generated
  by the model; `over`, `down` and `disabled` are the same geometry recoloured
  by a colour transform measured on the legacy cells (see §2 ⑥). A button
  therefore cannot flicker between differently drawn states — `verify.py`
  fails the build if a state's artwork hash ever diverges from its master.
* **Chrome strips score low by design.** `XP/Detail.png` is a 640×4 rule; no
  image→SVG model will reproduce a gradient line faithfully at that aspect. It
  is included for completeness and flagged by the score.
* **Unnamed resources stay unnamed.** `Nostalgia/10004…10055`, `Hi Tech/23…25`
  have no recorded role in the archive; the catalog keeps the resource id and
  says so instead of inventing semantics.
* **Not deterministic.** Re-running the pipeline yields slightly different
  SVG for the same PNG — that is why model, temperature and timestamp are
  recorded per file.

---

## 6. Reproducing

```sh
python3 tools/build_catalog.py             # ① inventory
python3 tools/convert.py run --workers 2   # ② conversion  (~50 min on M5 Pro)
python3 tools/convert.py qc                # ③ rasterise + score
python3 tools/convert.py cleanup           # ④ drop invented backdrops
python3 tools/convert.py retry             # ⑤ best-of-N for weak cells
python3 tools/convert.py qc                #    re-score after the rescue
python3 tools/derive.py --offset           # ⑥ one artwork, recoloured state variants
python3 tools/convert.py qc                #    re-score the derived states
python3 tools/compose.py                   # ⑦ strips, index, contact sheet
python3 tools/convert.py report            #    summary
python3 tools/verify.py                    #    metadata/index/archive checks
```

Requirements: Python 3.12 with Pillow, numpy and lxml; a built `llama-mtmd-cli`
and the two GGUF files (`--cli`, `--model`, `--mmproj` override the defaults);
Google Chrome for the headless rasterisation used by QC.

---

## 7. How this run turned out

431 cells converted, 0 failures. Every cell is scored against its own source
pixels — silhouette IoU plus colour MAE, ranked as
`score = IoU − 0.35·(MAE/255)` — and the score is stored both in
`svg/manifest.json` and inside the SVG metadata.

| Theme | Files | Cells | Mean cell score | Mean composed score |
|---|---:|---:|---:|---:|
| Glass | 20 | 80 | 0.902 | 0.940 |
| Hi Tech | 3 | 3 | 0.854 | 0.854 |
| XP | 22 | 82 | 0.798 | 0.812 |
| OS X | 23 | 89 | 0.797 | 0.824 |
| Philadelphia | 18 | 72 | 0.782 | 0.842 |
| São Paulo | 17 | 68 | 0.762 | 0.812 |
| Marker | 20 | 20 | 0.716 | 0.716 |
| Nostalgia | 17 | 17 | 0.625 | 0.625 |

Cell-level fidelity: mean IoU **0.844**, mean score **0.799**. "Composed score"
is the end-to-end check of the whole PNG strip against its composed SVG.

### Does sharing one artwork cost fidelity?

Every state cell was also converted independently in an earlier pass and both
sets were re-scored with the same metric (`svg/comparison-independent-vs-shared.json`
holds the per-cell numbers):

| Role | Four independent renditions | One artwork + colour modifiers | Cells |
|---|---:|---:|---:|
| enabled (master) | 0.803 | 0.802 | 97 |
| over | 0.801 | 0.811 | 89 |
| down | 0.808 | 0.816 | 91 |
| disabled | 0.813 | 0.820 | 111 |
| single | 0.677 | 0.677 | 43 |
| **all** | **0.793** | **0.799** | **431** |

The shared-artwork route is not a fidelity compromise — it scores *higher* than
four independent renditions — and the four states can no longer disagree about
the shape, which is what a button needs. 25 of 431 cells are >0.05 worse
individually; the losses sit in `down`/`over` cells whose legacy art carries an
inner shadow or a moved highlight that a colour transform cannot invent.

Both columns were re-measured in one pass (`svg/comparison-independent-vs-shared.json`
holds all 431 rows). Scores are reproducible to about ±0.02: Chrome's anti-aliasing
varies slightly between screenshots, so treat small differences as noise and only
act on the larger ones.

### State proof

`tools/proof.py --per-theme` writes `svg/state-proof.png`: one row per theme,
one column pair per state (legacy cell on the left, SVG on the right). It is the
fastest way to judge whether the colour modifiers reproduce the original
highlight / press / disabled look, and it is regenerated from the same scored
cells the numbers above come from.

### Where the remaining error sits

* **Nostalgia (0.625)** — 19×18 and 27×27 resources: at that size a 1-pixel
  error is worth ~10 % of the silhouette.
* **Marker (0.716)** — 32×32 monochrome glyphs with 1-pixel strokes.
* **`XP/Detail` (0.012)** — a 640×4 gradient rule; no image→SVG model will trace
  that faithfully at native resolution. Included for completeness, flagged by
  the score.
* Everything else is dense, multi-colour chrome (Glass, XP, OS X) where the
  model has enough pixels to work with.

---

## 8. Publishing — the site and the zip

The review site is published from the repository root, not from a build
directory:

```
index.html            the comparison page (static, no build step)
assets/app.css        presentation
assets/app.js         reads svg/index.json and renders the grid
.nojekyll             serve the files verbatim (no Jekyll pass)
```

Because Pages serves `main` / (root), the page's `<img>` sources are the same
relative paths a consumer would use — `Glass/Cancel.png` for the source,
`svg/Glass/states/Cancel.01-over.svg` for a state. Nothing is copied, so the
site can never drift from the archive: if a file is missing from the page it is
missing from the repository.

The page reads the catalog at runtime, so it needs no regeneration when icons
change — re-run `tools/compose.py` and reload. Deep links work:
`#theme=XP&role=over`, `#mode=wipe&wipe=60`, `#q=query`, `#icon=Glass/Cancel`
(opens the detail dialog).

The download button points at the **latest release** asset:

```sh
python3 tools/pack.py     # -> dist/4d-legacy-icons-svg.zip (2.4 MB)
gh release create svg-v1 dist/4d-legacy-icons-svg.zip \
  --title "SVG renditions — 140 icons, 431 states" --notes-file <(...)
```

The zip holds `originals/` (the untouched PNGs), `svg/` (all 571 documents plus
`index.json`, `manifest.json`, `catalog.json`) and a `README.txt` describing the
layout, so the download is self-explanatory without the repository.
