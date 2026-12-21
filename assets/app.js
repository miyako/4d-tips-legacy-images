/* 4D legacy icons — PNG vs SVG review site
 *
 * Reads svg/index.json (the same catalog the conversion pipeline writes) and
 * builds the comparison grid. Nothing here knows about individual icons: add a
 * file to the archive, re-run tools/compose.py, and the site picks it up.
 */

const INDEX_URL = "svg/index.json";
const REPO = "https://github.com/miyako/4d-tips-legacy-images";
const BOX = 104; // px used to fit a cell in a card
const BOX_LARGE = 248; // px used to fit a cell in the detail dialog

const state = {
  query: "",
  theme: "*",
  role: "auto",
  mode: "side",
  bg: "checker",
  wipe: 50,
};

let model = null; // { items: [...], themes: [...] }

/* --------------------------------------------------------------- helpers */

const ROLE_LABEL = { enabled: "enabled", over: "over", down: "down", disabled: "disabled", single: "single" };

function scoreClass(score) {
  if (score == null) return "";
  if (score >= 0.85) return "good";
  if (score >= 0.7) return "mid";
  return "bad";
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "html") node.innerHTML = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of [].concat(children)) if (child) node.append(child);
  return node;
}

/** A cell is one state inside a (possibly striped) image. */
function cellOf(item, role) {
  const states = item.states;
  if (!states.length) return null;
  if (role === "auto") return states.find((s) => s.role === "enabled") || states[0];
  return states.find((s) => s.role === role) || null;
}

function scaleFor(cell, box) {
  const largest = Math.max(cell.w, cell.h);
  const fit = box / largest;
  // keep very wide/tall resources (a 640x4 rule, a 4x20 strip) visible
  const smallest = Math.min(cell.w, cell.h);
  return smallest * fit < 3 ? Math.min(fit, 3 / smallest) : fit;
}

function cropNode(item, cell, kind, box) {
  const scale = scaleFor(cell, box);
  const width = cell.w * scale;
  const height = cell.h * scale;
  const crop = el("div", { class: `crop ${kind}`, style: `width:${width}px;height:${height}px` });
  if (kind === "png") {
    // the source file is the whole strip: show the strip, hide the other cells
    const image = el("img", {
      src: encodeURI(item.sourcePath),
      alt: `${item.name} (original PNG, ${cell.role})`,
      loading: "lazy",
      decoding: "async",
      width: Math.round(item.width * scale),
      height: Math.round(item.height * scale),
      style: `width:${item.width * scale}px;height:${item.height * scale}px;margin-top:${-cell.index * cell.h * scale}px`,
    });
    crop.append(image);
  } else {
    const image = el("img", {
      src: encodeURI(cell.path),
      alt: `${item.name} (SVG, ${cell.role})`,
      loading: "lazy",
      decoding: "async",
      width: Math.round(width),
      height: Math.round(height),
      style: `width:${width}px;height:${height}px`,
    });
    crop.append(image);
  }
  return crop;
}

function pane(item, cell, kind, box, background) {
  const viewport = el("div", { class: `viewport ${background}` }, cropNode(item, cell, kind, box));
  return el("div", { class: `pane ${kind}` }, [el("span", { class: "tag", text: kind === "png" ? "PNG" : "SVG" }), viewport]);
}

/* ------------------------------------------------------------------ card */

function cardNode(item) {
  const cell = cellOf(item, state.role) || cellOf(item, "auto");
  const score = cell && cell.score != null ? cell.score : item.score;

  const head = el("div", { class: "card-head" }, [
    el("span", { class: "name", text: item.logicalName || item.name }),
    el("span", { class: "theme", text: item.theme }),
    score != null
      ? el("span", { class: `score ${scoreClass(score)}`, title: "fidelity score (silhouette IoU minus colour penalty)", text: score.toFixed(2) })
      : null,
  ]);

  const panes = el("div", { class: "panes" }, [
    cell ? pane(item, cell, "png", BOX, state.bg) : null,
    cell ? pane(item, cell, "svg", BOX, state.bg) : null,
  ]);

  const foot = el("div", { class: "card-foot" }, [
    el("span", { class: "meta", text: cell ? `${item.width}×${item.height} · ${cell.role}` : "no state" }),
    el("a", { href: encodeURI(item.sourcePath), title: "original PNG", text: "png" }),
    el("a", { href: encodeURI(cell ? cell.path : item.svg), title: "SVG file", text: "svg" }),
  ]);

  return el(
    "article",
    {
      class: "card",
      tabindex: "0",
      role: "button",
      "aria-label": `Inspect ${item.theme} / ${item.name}`,
      onclick: () => openDetail(item),
      onkeydown: (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          openDetail(item);
        }
      },
    },
    [head, panes, foot],
  );
}

/* ---------------------------------------------------------------- detail */

const detail = document.getElementById("detail");

function openDetail(item) {
  const cell = cellOf(item, state.role) || cellOf(item, "auto");
  document.getElementById("detail-title").textContent = `${item.logicalName || item.name} — ${item.theme}`;

  const body = document.getElementById("detail-body");
  body.replaceChildren(
    cell ? pane(item, cell, "png", BOX_LARGE, state.bg) : "",
    cell ? pane(item, cell, "svg", BOX_LARGE, state.bg) : "",
  );

  const rows = [
    ["Logical name", item.logicalName || item.name],
    ["Theme", item.theme],
    ["Description", item.description || "—"],
    ["Kind", `${item.kind}${item.states.length > 1 ? `, ${item.states.length} states` : ""}`],
    ["Source", item.sourcePath],
    ["SVG", item.svg],
  ];
  if (cell) {
    const bits = [`role ${cell.role}`];
    if (cell.iou != null) bits.push(`IoU ${cell.iou.toFixed(3)}`);
    if (cell.mae != null) bits.push(`MAE ${cell.mae.toFixed(1)}`);
    if (cell.score != null) bits.push(`score ${cell.score.toFixed(3)}`);
    rows.push(["State", bits.join(" · ")]);
    rows.push(["State file", cell.path]);
  }
  if (item.artwork && item.artwork.shared) {
    rows.push(["Artwork", `shared geometry, master ${item.artwork.master} (${item.artwork.masterState})`]);
    rows.push(["Geometry hash", item.artwork.sha256 || "—"]);
  }

  const table = el("table", {}, rows.map(([label, value]) => el("tr", {}, [el("th", { text: label }), el("td", { text: value })])));

  const links = el("div", { class: "links" }, [
    el("a", { class: "btn", href: encodeURI(item.sourcePath), text: "Open PNG" }),
    el("a", { class: "btn", href: encodeURI(cell ? cell.path : item.svg), text: "Open SVG" }),
    el("a", { class: "btn", href: encodeURI(item.svg), text: "Open strip SVG" }),
    el("a", {
      class: "btn",
      href: `${REPO}/raw/main/${encodeURI(item.sourcePath)}`,
      text: "Raw on GitHub",
    }),
  ]);

  const meta = document.getElementById("detail-meta");
  meta.replaceChildren(table, links);
  detail.showModal();
}

document.getElementById("detail-close").addEventListener("click", () => detail.close());
detail.addEventListener("click", (event) => {
  if (event.target === detail) detail.close();
});

/* ---------------------------------------------------------------- render */

function matches(item) {
  if (state.theme !== "*" && item.theme !== state.theme) return false;
  if (state.role !== "auto" && !item.states.some((s) => s.role === state.role)) return false;
  const q = state.query.trim().toLowerCase();
  if (!q) return true;
  const haystack = [item.name, item.logicalName, item.theme, item.description, item.kind, ...item.states.map((s) => s.role)]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return q.split(/\s+/).every((word) => haystack.includes(word));
}

function render() {
  const grid = document.getElementById("grid");
  const visible = model.items.filter(matches);
  const fragment = document.createDocumentFragment();
  for (const item of visible) fragment.append(cardNode(item));
  grid.replaceChildren(fragment);
  document.getElementById("empty").hidden = visible.length > 0;

  if (!state.silent) writeHash();
  const roleText = state.role === "auto" ? "enabled state (or the only state)" : `${state.role} state`;
  document.getElementById("result-line").textContent =
    `${visible.length} of ${model.items.length} icons · showing ${roleText}` +
    (state.theme === "*" ? "" : ` · theme ${state.theme}`) +
    (state.query ? ` · filter “${state.query}”` : "");
}

function buildThemeChips() {
  const host = document.getElementById("themes");
  const counts = new Map();
  for (const item of model.items) counts.set(item.theme, (counts.get(item.theme) || 0) + 1);
  const chips = [["*", `All ${model.items.length}`], ...model.themes.map((theme) => [theme, `${theme} ${counts.get(theme) || 0}`])];
  host.replaceChildren(
    ...chips.map(([value, label]) =>
      el("button", {
        class: "chip",
        type: "button",
        "aria-pressed": String(state.theme === value),
        text: label,
        onclick: (event) => {
          state.theme = value;
          for (const chip of host.querySelectorAll(".chip")) chip.setAttribute("aria-pressed", "false");
          event.currentTarget.setAttribute("aria-pressed", "true");
          render();
        },
      }),
    ),
  );
}

/** Keep the URL in step with the view so a filtered view can be shared. */
function readHash() {
  const params = new URLSearchParams(location.hash.replace(/^#/, ""));
  if (params.has("q")) state.query = params.get("q");
  if (params.has("theme")) state.theme = params.get("theme");
  if (params.has("role")) state.role = params.get("role");
  if (params.has("mode")) state.mode = params.get("mode");
  if (params.has("bg")) state.bg = params.get("bg");
  if (params.has("wipe")) state.wipe = Number(params.get("wipe"));
  return params;
}

function writeHash() {
  const params = new URLSearchParams();
  if (state.query) params.set("q", state.query);
  if (state.theme !== "*") params.set("theme", state.theme);
  if (state.role !== "auto") params.set("role", state.role);
  if (state.mode !== "side") params.set("mode", state.mode);
  if (state.bg !== "checker") params.set("bg", state.bg);
  if (state.mode === "wipe") params.set("wipe", String(state.wipe));
  const hash = params.toString();
  history.replaceState(null, "", hash ? `#${hash}` : location.pathname);
}

function applyStateToControls() {
  document.getElementById("q").value = state.query;
  document.getElementById("state").value = state.role;
  document.getElementById("mode").value = state.mode;
  document.getElementById("bg").value = state.bg;
  document.getElementById("wipe").value = String(state.wipe);
  document.body.classList.toggle("mode-wipe", state.mode === "wipe");
  document.body.classList.toggle("mode-side", state.mode === "side");
  document.body.classList.toggle("bg-checker", state.bg === "checker");
  document.body.style.setProperty("--wipe", `${state.wipe}%`);
}

function wireControls() {
  const query = document.getElementById("q");
  let timer = 0;
  query.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      state.query = query.value;
      render();
    }, 120);
  });

  document.getElementById("state").addEventListener("change", (event) => {
    state.role = event.target.value;
    render();
  });

  document.getElementById("mode").addEventListener("change", (event) => {
    state.mode = event.target.value;
    document.body.classList.toggle("mode-wipe", state.mode === "wipe");
    document.body.classList.toggle("mode-side", state.mode === "side");
    render();
  });

  document.getElementById("bg").addEventListener("change", (event) => {
    state.bg = event.target.value;
    document.body.classList.toggle("bg-checker", state.bg === "checker");
    render();
  });

  const wipe = document.getElementById("wipe");
  wipe.addEventListener("input", () => {
    state.wipe = Number(wipe.value);
    document.body.style.setProperty("--wipe", `${state.wipe}%`);
    writeHash();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "/" && document.activeElement !== query && !detail.open) {
      event.preventDefault();
      query.focus();
    }
  });
}

/* ------------------------------------------------------------------ boot */

async function boot() {
  const params = readHash();
  state.silent = true;
  wireControls();
  applyStateToControls();
  document.body.style.setProperty("--wipe", `${state.wipe}%`);

  let index;
  try {
    index = await fetch(INDEX_URL, { cache: "no-cache" }).then((response) => {
      if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
      return response.json();
    });
  } catch (error) {
    document.body.dataset.boot = "error";
    document.getElementById("stats").textContent = `Could not load ${INDEX_URL}: ${error.message}`;
    return;
  }

  const items = [];
  const themes = [];
  for (const [theme, entries] of Object.entries(index.themes)) {
    themes.push(theme);
    for (const entry of Object.values(entries)) {
      const states = Object.values(entry.stateFiles || {})
        .map((file) => ({
          role: file.role,
          index: file.index || 0,
          path: file.path,
          score: file.qc ? file.qc.score : null,
          iou: file.qc ? file.qc.iou : null,
          mae: file.qc ? file.qc.mae : null,
          w: entry.width,
          h: entry.states > 1 ? Math.round(entry.height / entry.states) : entry.height,
        }))
        .sort((a, b) => a.index - b.index);
      items.push({
        theme,
        name: entry.name,
        logicalName: entry.logicalName || entry.name,
        description: entry.description,
        kind: entry.kind,
        svg: entry.svg,
        sourcePath: entry.source.path,
        width: entry.width,
        height: entry.height,
        score: entry.qc ? entry.qc.score : null,
        artwork: entry.artwork,
        states,
      });
    }
  }
  items.sort((a, b) => a.theme.localeCompare(b.theme) || a.logicalName.localeCompare(b.logicalName));
  model = { items, themes };

  const cells = items.reduce((total, item) => total + item.states.length, 0);
  const shared = items.filter((item) => item.artwork && item.artwork.shared).length;
  const scores = items.flatMap((item) => item.states.map((s) => s.score)).filter((s) => s != null);
  const mean = scores.reduce((a, b) => a + b, 0) / (scores.length || 1);
  document.getElementById("stats").replaceChildren(
    el("span", {}, [el("b", { text: String(items.length) }), " icons"]),
    el("span", {}, [el("b", { text: String(themes.length) }), " themes"]),
    el("span", {}, [el("b", { text: String(cells) }), " vector state cells"]),
    el("span", {}, [el("b", { text: String(shared) }), " icons drawn once, states recoloured"]),
    el("span", {}, [el("b", { text: mean.toFixed(2) }), " mean fidelity score"]),
  );

  state.silent = false;
  buildThemeChips();
  render();
  const deepLink = readHash().get("icon");
  if (deepLink) {
    const wanted = deepLink.toLowerCase();
    const match = items.find((item) => `${item.theme}/${item.name}`.toLowerCase() === wanted);
    if (match) openDetail(match);
  }
  document.body.dataset.boot = "ok";
  document.body.dataset.cards = String(document.querySelectorAll(".card").length);
}

window.addEventListener("error", (event) => {
  document.body.dataset.boot = "error";
  const stats = document.getElementById("stats");
  if (stats) stats.prepend(`script error: ${event.message}`);
});

boot();
