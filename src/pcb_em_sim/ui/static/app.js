// pcb-em-sim UI controller. Plain ES module, no build step, no external requests.
// Every number shown comes from the run folder's JSON files (results.json, manifest.json, board.json, maps/*.json)
// or the benchmark JSON; the UI only formats them (docs/design/interfaces.md section 9 for the DOM hooks).
import { BoardView, mapRange } from "./board.js";
import { COLORMAPS } from "./colormaps.js";
import { fmt, tick, displayUnit, prettyUnit, sig, mm, dur, esc, when } from "./format.js";
import { initCompare } from "./compare.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

const UPLOAD_RULES = { ".kicad_pcb": 200, ".zip": 500, ".gbrjob": 5, ".yaml": 1, ".yml": 1, ".pdf": 100 }; // MB
const QTY_LABEL = { J: "|J| current density", V_drop: "IR drop", H: "|H| near field", E: "|E| clearance field", T: "temperature rise" };
const QTY_SYMBOL = { J: "|J|", V_drop: "ΔV", H: "|H|", E: "|E|", T: "ΔT" };
const TERMINAL = ["done", "failed", "cancelled", "stale"];

const S = {
  info: null, upload: null, runId: null, results: null, manifest: null, boardJson: null, sceneFor: null,
  activeRun: null, pollTimer: null, mapCache: new Map(), currentMap: null, xsMap: null, selectedFinding: null,
  stackupEdits: {}, thrEdits: {}, dsEdits: {}, refineJobs: {}, findingsShown: [], children: [], cmpPick: [],
};

// ------------------------------------------------------------------------------------------------ helpers
async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  const ct = r.headers.get("content-type") || "";
  if (!ct.includes("json")) throw new Error(`${path}: unexpected response (${r.status})`);
  const d = await r.json();
  if (d && d.ok === false) { const e = new Error(d.error || "request failed"); e.data = d; throw e; }
  return d;
}
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

let toastTimer = null;
function toast(msg, err = false, ms = 4500) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, ms);
}
function showError(msg) { const e = $("#error-message"); e.textContent = msg; e.hidden = !msg; }
function kv(rows) {
  return `<table class="kv">${rows.filter((r) => r).map(([k, v]) => `<tr><th>${esc(k)}</th><td>${v}</td></tr>`).join("")}</table>`;
}
function compact(v, limit = 600) {
  if (v === null || v === undefined) return "—";
  if (typeof v === "string") return esc(v);
  if (typeof v === "number") return esc(String(v));
  let s = JSON.stringify(v);
  if (s.length > limit) s = s.slice(0, limit) + " …";
  return esc(s);
}
function download(url, name) {
  const a = document.createElement("a");
  a.href = url; if (name) a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
}

// ------------------------------------------------------------------------------------------------ tabs
function switchTab(name) {
  $$("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
  if (name === "runs") loadRuns();
  if (name === "verification") loadVerification();
  if (name === "board" && board) requestAnimationFrame(() => board._resize());
  S.tab = name;
  if (name === "compare") cmp?.onShow();
}
$$("#tabs button").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));

// ------------------------------------------------------------------------------------------------ board view
let board = null;
try {
  board = new BoardView($("#board-view"), $("#gl"), $("#overlay"), {
    onHover: hover, onRegion: regionDrawn, onClick: boardClick,
    onView: (v) => { $("#zoom-label").textContent = `${sig(v.zoom, 3)} px/mm`; },
  });
} catch (e) {
  $("#board-empty").textContent = "This browser has no WebGL: " + e.message;
}

function hover(x, y) {
  $("#cursor-coords").textContent = `x ${x.toFixed(3)}  y ${y.toFixed(3)} mm`;
  const parts = [];
  if (S.currentMap && !S.currentMap.meta.frame) {
    const v = board.mapValueAt(x, y);
    const m = S.currentMap.meta;
    if (v !== null) parts.push(`${QTY_SYMBOL[m.quantity] || m.quantity} ${fmt(v, m.unit)} (${m.layer})`);
  }
  const p = board.padAt(x, y);
  if (p) parts.push(`${p.ref}.${p.pad}${p.net ? " · " + p.net : ""}`);
  $("#hover-readout").textContent = parts.join("   ");
}

function boardClick(ev) {
  if (ev.marker) { const f = (S.results?.findings || []).find((q) => q.id === ev.marker.id); if (f) selectFinding(f, false); return; }
  if (ev.pad && ev.pad.net) { toggleNet(ev.pad.net, true); }
}

let regionMode = false;
function setRegionMode(on) {
  regionMode = on;
  if (!board) return;
  board.drawMode = on;
  $("#board-view").classList.toggle("drawing", on);
  $("#rect-btn").classList.toggle("primary", on);
}
function regionDrawn(r) {
  setRegionMode(false);
  $("#region-actions").hidden = false;
  S.region = r;
}
$("#rect-btn").addEventListener("click", () => setRegionMode(!regionMode));
$("#region-clear").addEventListener("click", () => { S.region = null; board?.setRegion(null); $("#region-actions").hidden = true; });
$("#fit-btn").addEventListener("click", () => board?.fit());
$("#region-refine").addEventListener("click", () => { if (S.region) startRefine({ region_mm: S.region }, `region ${S.region.map((v) => v.toFixed(1)).join(", ")} mm`); });
$("#region-export").addEventListener("click", async () => {
  if (!S.region || !S.runId) { toast("open a run and draw a region first", true); return; }
  const btn = $("#region-export"); btn.disabled = true;
  try {
    const d = await post("/api/export-reference", { run_id: S.runId, region_mm: S.region });
    download(d.url);
    toast(`reference scripts written: ${d.files.length} files`);
  } catch (e) { toast(e.message, true, 9000); } finally { btn.disabled = false; }
});

async function loadScene(url, key) {
  if (!board || S.sceneFor === key) return;
  $("#board-loading").hidden = false;
  try {
    const r = await fetch(url);
    if ((r.headers.get("content-type") || "").includes("json")) { const d = await r.json(); throw new Error(d.error || "no geometry"); }
    const buf = await r.arrayBuffer();
    board.setScene(buf);
    S.sceneFor = key;
    $("#board-empty").hidden = true;
    buildLayerPanel();
    S.currentMap = null; $("#colorbar").hidden = true; $("#map-desc").textContent = "";
    $("#net-selected").innerHTML = "";
  } finally { $("#board-loading").hidden = true; }
}

function buildLayerPanel() {
  const host = $("#layer-list");
  host.innerHTML = "";
  board.layers.forEach((L, i) => {
    const row = document.createElement("div");
    row.className = "layer-row";
    const c = L.color.map((v) => Math.round(v * 255));
    row.innerHTML = `<input type="checkbox" data-testid="layer-toggle" data-layer="${esc(L.name)}" id="lt${i}" checked>
      <span class="sw" style="background:rgb(${c.join(",")})"></span>
      <label for="lt${i}" title="${esc([L.name, ...(L.aliases || [])].join(" / "))}">${esc(L.name)} <span class="lnum">${i + 1}${L.aliases?.length ? " · " + esc(L.aliases[0]) : ""}</span></label>
      <input type="range" min="0" max="100" value="${Math.round(L.opacity * 100)}" title="opacity">`;
    row.querySelector("input[type=checkbox]").addEventListener("change", (e) => board.setLayerVisible(i, e.target.checked));
    row.querySelector("input[type=range]").addEventListener("input", (e) => board.setLayerOpacity(i, e.target.value / 100));
    host.appendChild(row);
  });
  const ex = $("#extra-layers");
  ex.innerHTML = "";
  for (const [k, label] of [["outline", "outline"], ["holes", "drills"], ["courtyards", "courtyards"], ["refs", "refdes"], ["markers", "findings"]]) {
    const l = document.createElement("label");
    l.innerHTML = `<input type="checkbox" ${board.opts[k] ? "checked" : ""}> ${label}`;
    l.querySelector("input").addEventListener("change", (e) => board.setOption(k, e.target.checked));
    ex.appendChild(l);
  }
}

// ---- net search
const netInput = $("#net-search");
let netActive = -1;
netInput.addEventListener("input", renderNetResults);
netInput.addEventListener("keydown", (e) => {
  const items = $$("#net-results div");
  if (e.key === "ArrowDown") { netActive = Math.min(items.length - 1, netActive + 1); e.preventDefault(); }
  else if (e.key === "ArrowUp") { netActive = Math.max(0, netActive - 1); e.preventDefault(); }
  else if (e.key === "Enter") { const it = items[Math.max(0, netActive)]; if (it) toggleNet(it.dataset.net, true); e.preventDefault(); return; }
  else if (e.key === "Escape") { netInput.value = ""; renderNetResults(); netInput.blur(); return; }
  items.forEach((it, i) => it.classList.toggle("act", i === netActive));
});
function renderNetResults() {
  const q = netInput.value.trim().toLowerCase();
  const host = $("#net-results");
  netActive = -1;
  if (!q || !board?.scene) { host.innerHTML = ""; return; }
  const nets = board.scene.nets.filter((n) => n && n.toLowerCase().includes(q)).slice(0, 60);
  host.innerHTML = nets.map((n) => `<div data-net="${esc(n)}" title="${esc(n)}">${esc(n)}</div>`).join("") || `<span class="muted small">no net matches</span>`;
  $$("div", host).forEach((d) => d.addEventListener("click", () => toggleNet(d.dataset.net, true)));
}
function setHighlight(nets, focusLayer = null) {
  S.highlight = [...new Set(nets)];
  board?.setHighlightNets(S.highlight, focusLayer);
  $("#net-selected").innerHTML = S.highlight.map((n) => `<span class="chip" data-net="${esc(n)}" title="click to remove">${esc(n)}</span>`).join("");
  $$("#net-selected .chip").forEach((c) => c.addEventListener("click", () => setHighlight(S.highlight.filter((x) => x !== c.dataset.net))));
}
function toggleNet(n, add) {
  const cur = new Set(S.highlight || []);
  if (cur.has(n) && !add) cur.delete(n); else cur.add(n);
  setHighlight([...cur]);
}

// ---- field maps
function buildFieldSelect() {
  const sel = $("#field-select");
  const maps = S.results?.field_maps || [];
  sel.innerHTML = `<option value="">— no field map —</option>`;
  const groups = {};
  for (const m of maps) {
    const g = m.frame === "cross_section" ? "E_xs" : m.quantity;
    (groups[g] = groups[g] || []).push(m);
  }
  const order = ["J", "V_drop", "H", "E", "T", "E_xs"];
  for (const g of [...order.filter((k) => groups[k]), ...Object.keys(groups).filter((k) => !order.includes(k))]) {
    const og = document.createElement("optgroup");
    og.label = g === "E_xs" ? "|E| cross-sections (2D, own frame)" : (QTY_LABEL[g] || g) + ` (${prettyUnit(groups[g][0].unit)})`;
    for (const m of groups[g]) {
      const o = document.createElement("option");
      o.value = m.id;
      o.textContent = m.frame === "cross_section" ? "|E| " + m.id.replace(/^E_xs_/, "") : `${QTY_SYMBOL[m.quantity] || m.quantity} · ${m.layer}${m.loop ? " · " + m.loop : ""}${m.height_m ? ` · ${mm(m.height_m, 1)} mm above` : ""}`;
      og.appendChild(o);
    }
    sel.appendChild(og);
  }
}
async function getMap(id) {
  if (S.mapCache.has(id)) return S.mapCache.get(id);
  const r = await fetch(`/api/runs/${encodeURIComponent(S.runId)}/map/${encodeURIComponent(id)}`);
  const d = await r.json();
  if (d && d.ok === false) throw new Error(d.error);
  S.mapCache.set(id, d);
  return d;
}
async function showField(id) {
  const sel = $("#field-select");
  if (sel.value !== id) sel.value = id;
  if (!id) { S.currentMap = null; board?.setFieldMap(null); $("#colorbar").hidden = true; $("#map-desc").textContent = ""; $("#xs-panel").hidden = true; return; }
  const meta = (S.results?.field_maps || []).find((m) => m.id === id);
  if (!meta) return;
  try {
    const data = await getMap(id);
    if (sel.value !== id) return;              // another map was chosen meanwhile
    S.currentMap = { meta, data };
    renderColorbar();
    if (meta.frame === "cross_section") { board?.setFieldMap(null); showXs(meta, data); }
    else { $("#xs-panel").hidden = true; applyBoardMap(); }
    $("#map-desc").textContent = meta.description || "";
  } catch (e) { toast(`field map ${id}: ${e.message}`, true); }
}
function mapOpts() {
  const { meta, data } = S.currentMap;
  const scale = $("#map-scale").value;
  const r = mapRange({ min: meta.min, max: meta.max, signed: data.signed }, scale);
  return { ...r, cmap: $("#map-cmap").value, signed: !!data.signed, alpha: $("#map-opacity").value / 100,
    smooth: $("#map-smooth").checked, clip: ["J", "V_drop"].includes(meta.quantity) && !meta.frame };
}
function applyBoardMap() {
  if (!S.currentMap || S.currentMap.meta.frame || !board) return;
  board.setFieldMap(S.currentMap.data, mapOpts());
}
function renderColorbar() {
  const cb = $("#colorbar");
  if (!S.currentMap) { cb.hidden = true; return; }
  const { meta } = S.currentMap;
  const o = mapOpts();
  cb.hidden = false;
  cb.setAttribute("data-unit", meta.unit);
  cb.setAttribute("data-min", String(meta.min));
  cb.setAttribute("data-max", String(meta.max));
  cb.setAttribute("data-scale", o.log ? "log" : "linear");
  const du = displayUnit(meta.unit), su = prettyUnit(meta.unit);
  const ticks = [];
  for (let k = 0; k <= 4; k++) {
    const t = k / 4;
    const v = o.log ? Math.pow(10, Math.log10(o.lo) + t * (Math.log10(o.hi) - Math.log10(o.lo))) : o.lo + t * (o.hi - o.lo);
    ticks.push(`<span style="left:${t * 100}%">${Math.abs(v) < 1e-6 * Math.max(Math.abs(o.lo), Math.abs(o.hi)) ? "0" : tick(v, meta.unit)}</span>`);
  }
  cb.innerHTML = `<div class="cb-head"><span>${esc(QTY_SYMBOL[meta.quantity] || meta.quantity)} · ${o.log ? "log" : "linear"}${o.signed ? " (signed)" : ""}</span><span class="cb-unit">[${esc(su)}]</span></div>
    <canvas width="256" height="1"></canvas><div class="cb-ticks">${ticks.join("")}</div>
    <div class="cb-range">ticks in ${esc(du)} · min ${esc(fmt(meta.min, meta.unit, 4))} · max ${esc(fmt(meta.max, meta.unit, 4))}${o.floored ? ` · log floor ${esc(fmt(o.lo, meta.unit))} (max/10⁴)` : ""}</div>`;
  const c = $("canvas", cb).getContext("2d");
  const lut = COLORMAPS[o.signed ? "coolwarm" : o.cmap];
  const img = c.createImageData(256, 1);
  for (let i = 0; i < 256; i++) { img.data.set([lut[3 * i], lut[3 * i + 1], lut[3 * i + 2], 255], 4 * i); }
  c.putImageData(img, 0, 0);
}
$("#field-select").addEventListener("change", (e) => showField(e.target.value));
for (const id of ["#map-scale", "#map-cmap", "#map-smooth"]) $(id).addEventListener("change", () => { renderColorbar(); if (S.currentMap?.meta.frame) drawXs(); else applyBoardMap(); });
$("#map-opacity").addEventListener("input", (e) => board?.setMapAlpha(e.target.value / 100));

// ---- cross-section viewer (2D FEM results in their own frame; never drawn on the board)
function showXs(meta, data) {
  S.xsMap = { meta, data };
  $("#xs-panel").hidden = false;
  $("#xs-title").textContent = meta.description || meta.id;
  $("#xs-title").title = meta.description || meta.id;
  drawXs();
}
$("#xs-close").addEventListener("click", () => { $("#xs-panel").hidden = true; });
$("#xs-quantity").addEventListener("change", drawXs);
function drawXs() {
  if (!S.xsMap) return;
  const { meta, data } = S.xsMap;
  const cv = $("#xs-canvas"), dpr = window.devicePixelRatio || 1;
  const W = 560, H = 300;
  cv.width = W * dpr; cv.height = H * dpr;
  const c = cv.getContext("2d");
  c.setTransform(dpr, 0, 0, dpr, 0, 0);
  c.fillStyle = "#0b0d10"; c.fillRect(0, 0, W, H);
  const usePot = $("#xs-quantity").value === "V" && data.potential_v;
  const vals = usePot ? data.potential_v : data.values;
  let lo = Infinity, hi = -Infinity;
  for (const row of vals) for (const v of row) if (v !== null) { if (v < lo) lo = v; if (v > hi) hi = v; }
  if (!usePot) { lo = meta.min; hi = meta.max; }
  const log = !usePot && $("#map-scale").value === "log";
  const r = log ? mapRange({ min: lo, max: hi }, "log") : { lo, hi: hi > lo ? hi : lo + 1, log: false };
  const lut = COLORMAPS[usePot ? "coolwarm" : $("#map-cmap").value];
  const { nx, ny, x0, y0, dx, dy } = data;
  const wx = nx * dx, wy = ny * dy;
  const pad = 26, k = Math.min((W - 2 * pad) / wx, (H - 2 * pad) / wy);
  const ox = (W - wx * k) / 2, oy = (H + wy * k) / 2; // y up
  const off = document.createElement("canvas"); off.width = nx; off.height = ny;
  const oc = off.getContext("2d"), img = oc.createImageData(nx, ny);
  for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) {
    const v = vals[j][i], o = ((ny - 1 - j) * nx + i) * 4;
    if (v === null) continue;
    let t = r.log ? (Math.log10(Math.max(v, r.lo)) - Math.log10(r.lo)) / (Math.log10(r.hi) - Math.log10(r.lo)) : (v - r.lo) / (r.hi - r.lo);
    t = Math.max(0, Math.min(1, t));
    const q = Math.round(t * 255) * 3;
    img.data[o] = lut[q]; img.data[o + 1] = lut[q + 1]; img.data[o + 2] = lut[q + 2]; img.data[o + 3] = 255;
  }
  oc.putImageData(img, 0, 0);
  c.imageSmoothingEnabled = false;
  const X = (x) => ox + (x - (x0 - dx / 2)) * k, Y = (y) => oy - (y - (y0 - dy / 2)) * k;
  c.drawImage(off, X(x0 - dx / 2), Y(y0 - dy / 2 + wy), wx * k, wy * k);
  // regions, plane, conductors
  c.lineWidth = 1;
  for (const rg of data.regions || []) {
    const [a, b, d, e] = rg.rect_m;
    c.strokeStyle = "rgba(255,255,255,.25)"; c.setLineDash([3, 3]);
    c.strokeRect(X(a), Y(e), (d - a) * k, (e - b) * k); c.setLineDash([]);
    c.fillStyle = "rgba(216,221,227,.6)"; c.font = "10px ui-monospace, Menlo, monospace"; c.textAlign = "left";
    c.fillText(`${rg.name} εr ${rg.er}`, X(a) + 3, Y(e) + 11);
  }
  if (data.plane_y_m !== undefined && data.plane_y_m !== null) {
    c.strokeStyle = "#c9a227"; c.lineWidth = 2; c.beginPath(); c.moveTo(X(x0 - dx / 2), Y(data.plane_y_m)); c.lineTo(X(x0 - dx / 2 + wx), Y(data.plane_y_m)); c.stroke();
  }
  c.save(); c.beginPath(); c.rect(X(x0 - dx / 2), Y(y0 - dy / 2 + wy), wx * k, wy * k); c.clip();
  for (const cd of data.conductors || []) {
    const rr = (cd.r_m || 0) * k;
    const x = X(cd.x_m), y = Y(cd.y_m + cd.t_m), w = cd.w_m * k, h = cd.t_m * k;
    c.beginPath();
    if (c.roundRect) c.roundRect(x, y, w, h, Math.min(rr, h / 2, w / 2)); else c.rect(x, y, w, h);
    c.fillStyle = "#b87333"; c.fill(); c.strokeStyle = "#f0c090"; c.lineWidth = 1; c.stroke();
    c.fillStyle = "#fff"; c.font = "10px ui-monospace, Menlo, monospace"; c.textAlign = "center";
    const lx = Math.min(Math.max(x + w / 2, X(x0 - dx / 2) + 40), X(x0 - dx / 2) + wx * k - 40);
    c.fillText(`${cd.name} ${cd.voltage_v ?? ""} V`, lx, y - 4);
  }
  c.restore();
  if (meta.provenance?.peak_location_m || data.peak_location_m) {
    const p = data.peak_location_m || meta.provenance.peak_location_m;
    if (Array.isArray(p) && p.length >= 2) { c.strokeStyle = "#ff5d5d"; c.lineWidth = 2; c.beginPath(); c.arc(X(p[0]), Y(p[1]), 5, 0, 2 * Math.PI); c.stroke(); }
  }
  // scale bar
  const nice = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2];
  const L = nice.find((v) => v * 1e-3 * k >= 50) || 2;
  c.fillStyle = "#d8dde3"; c.fillRect(10, H - 12, L * 1e-3 * k, 2);
  c.font = "10px ui-monospace, Menlo, monospace"; c.textAlign = "left"; c.fillText(`${L} mm`, 10, H - 16);
  $("#xs-readout").textContent = usePot ? `potential ${sig(lo, 3)} … ${sig(hi, 3)} V` :
    `|E| cell means ${fmt(meta.min, meta.unit)} … ${fmt(meta.max, meta.unit)}; edge peak (flux-recovered) in the result ${meta.result_id || ""}${data.gap_m ? ` · gap ${mm(data.gap_m, 3)} mm` : ""}${data.voltage_v ? ` · ${data.voltage_v} V` : ""}`;
  cv.onmousemove = (e) => {
    const b = cv.getBoundingClientRect();
    const x = (e.clientX - b.left - ox) / k + (x0 - dx / 2), y = (oy - (e.clientY - b.top)) / k + (y0 - dy / 2);
    const i = Math.round((x - x0) / dx), j = Math.round((y - y0) / dy);
    if (i >= 0 && j >= 0 && i < nx && j < ny && vals[j][i] !== null) {
      $("#xs-readout").textContent = `${usePot ? "V " + sig(vals[j][i], 4) + " V" : "|E| " + fmt(vals[j][i], meta.unit, 4)} at x ${mm(x, 3)} mm, y ${mm(y, 3)} mm`;
    }
  };
}

// ------------------------------------------------------------------------------------------------ upload
const upInput = $("#upload-input");
const dz = $("#dropzone");
upInput.addEventListener("change", () => { const f = [...upInput.files]; upInput.value = ""; if (f.length) doUpload(f); });
["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("over"); }));
dz.addEventListener("drop", (e) => { const f = [...(e.dataTransfer?.files || [])]; if (f.length) doUpload(f); });

function extOf(name) { const n = name.toLowerCase(); if (n.endsWith(".kicad_pcb")) return ".kicad_pcb"; const i = n.lastIndexOf("."); return i >= 0 ? n.slice(i) : ""; }

async function doUpload(files) {
  showError("");
  const errs = [], ok = [];
  for (const f of files) {
    const ext = extOf(f.name);
    if (!(ext in UPLOAD_RULES)) { errs.push(`${f.name}: unsupported file type '${ext || "(none)"}' - upload a .kicad_pcb, a .zip of Gerber + Excellon files (optional .gbrjob), a stackup.yaml or datasheet PDFs`); continue; }
    if (f.size > UPLOAD_RULES[ext] * 1048576) { errs.push(`${f.name}: ${(f.size / 1048576).toFixed(1)} MB is larger than the ${UPLOAD_RULES[ext]} MB limit for ${ext} files`); continue; }
    if (f.size === 0) { errs.push(`${f.name}: file is empty`); continue; }
    ok.push(f);
  }
  if (ok.filter((f) => [".kicad_pcb", ".zip"].includes(extOf(f.name))).length > 1) { errs.push("more than one board in one upload - upload one .kicad_pcb or one Gerber zip"); ok.length = 0; }
  if (errs.length) showError(errs.join("\n"));
  if (!ok.length) return;
  const hasBoard = ok.some((f) => [".kicad_pcb", ".zip"].includes(extOf(f.name)));
  const fd = new FormData();
  ok.forEach((f) => fd.append("files", f, f.name));
  const q = !hasBoard && S.upload ? `?upload_id=${S.upload.upload_id}` : "";
  if (!hasBoard && !S.upload && !ok.some((f) => extOf(f.name) === ".gbrjob")) { showError((errs.length ? errs.join("\n") + "\n" : "") + "upload the board (.kicad_pcb or Gerber .zip) first, then datasheets can be added"); return; }
  $("#upload-busy").hidden = false;
  $("#upload-busy-text").textContent = `Importing ${ok.map((f) => f.name).join(", ")} …` + (ok.some((f) => extOf(f.name) === ".pdf") ? " (datasheet extraction can take a minute on first use)" : "");
  $("#start-run").disabled = true;
  if (hasBoard) { $("#summary-card").hidden = true; $("#stackup-card").hidden = true; $("#datasheet-card").hidden = true; }
  try {
    const d = await uploadWithProgress("/api/upload" + q, fd, (f) => {
      $("#upload-busy-text").textContent = f < 1 ? `Uploading ${Math.round(100 * f)} % …` : "Importing the board" + (ok.some((x) => extOf(x.name) === ".pdf") ? " and extracting the datasheets …" : " …");
    });
    S.upload = d;
    if (d.errors?.length) showError([...errs, ...d.errors].join("\n"));
    renderUpload();
    if (hasBoard && !S.runId) loadScene(`/api/uploads/${d.upload_id}/scene`, "upload:" + d.upload_id).catch(() => {});
  } catch (e) {
    showError([...errs, e.message].join("\n"));
  } finally {
    $("#upload-busy").hidden = true;
    $("#start-run").disabled = !(S.upload && S.upload.summary);
  }
}

function uploadWithProgress(url, fd, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", url);
    x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    x.upload.onload = () => onProgress(1);
    x.onload = () => {
      let d;
      try { d = JSON.parse(x.responseText); } catch (e) { reject(new Error(`upload: unexpected response (${x.status})`)); return; }
      if (d && d.ok === false) { const e = new Error(d.error || "upload failed"); e.data = d; reject(e); } else resolve(d);
    };
    x.onerror = () => reject(new Error("upload failed: the server did not answer"));
    x.send(fd);
  });
}

// one line per kind of import assumption: copper_thickness[Top], [GND], ... with the same reason -> one entry
function groupAssumptions(assum) {
  const val = (a) => (typeof a.value === "number" ? fmt(a.value, a.unit || "", 4) : `${a.value ?? ""} ${a.unit || ""}`.trim());
  const groups = new Map();
  for (const a of assum) {
    const m = String(a.field).match(/^(.*?)\[(.*)\]$/);
    const base = m ? m[1] : String(a.field), key = m ? m[2] : null;
    const g = `${base}|${a.category}|${a.reason}`;
    if (!groups.has(g)) groups.set(g, { base, category: a.category, reason: a.reason, keys: [], vals: [] });
    const e = groups.get(g);
    if (key !== null) e.keys.push(key);
    e.vals.push(val(a));
  }
  return [...groups.values()].map((g) => {
    const uniq = [...new Set(g.vals)];
    return { ...g, values: uniq.length === 1 ? uniq[0] : g.vals.map((v, i) => (g.keys[i] ? `${g.keys[i]}: ${v}` : v)).join(", ") };
  });
}

function renderUpload() {
  const d = S.upload;
  if (!d || !d.summary) return;
  const s = d.summary;
  S.stackupEdits = {}; S.dsEdits = {};
  const assum = s.assumptions || [];
  const defaults = assum.filter((a) => a.category !== "cad_default");
  const cad = assum.filter((a) => a.category === "cad_default");
  const files = (d.files || []).map((f) => `<span class="tag">${esc(f.name)}</span>`).join(" ");
  $("#import-summary").innerHTML = `
    <div class="muted small" style="margin-bottom:8px"><b style="color:var(--text)">${esc(s.name || "")}</b> · ${esc(s.source.format)} ${esc(s.source.format_version || "")}${s.source.generator ? " · " + esc(s.source.generator) : ""} · imported in ${sig(s.import_time_s || 0, 2)} s · ${files}</div>
    <div class="sum-grid">
      <div class="stat"><div class="v">${s.n_copper_layers}</div><div class="k">copper layers</div></div>
      <div class="stat"><div class="v">${s.n_nets}</div><div class="k">nets${s.has_nets === false ? " (synthetic)" : ""}</div></div>
      <div class="stat"><div class="v">${s.n_footprints}</div><div class="k">components</div></div>
      <div class="stat"><div class="v">${(s.board_size_m[0] * 1e3).toFixed(1)} × ${(s.board_size_m[1] * 1e3).toFixed(1)}</div><div class="k">board size (mm)</div></div>
      <div class="stat"><div class="v">${s.n_vias}</div><div class="k">vias</div></div>
      <div class="stat"><div class="v">${s.n_tracks}</div><div class="k">tracks</div></div>
      <div class="stat"><div class="v">${s.n_zones}</div><div class="k">zones</div></div>
      <div class="stat"><div class="v">${mm(s.thickness_m, 3)}</div><div class="k">thickness (mm) · ${esc(s.thickness_source || "")}</div></div>
    </div>
    <div class="small">Stackup confidence: <b>${esc(s.stackup_confidence || "—")}</b>${defaults.length ? ` · <span class="flag-default">${defaults.length} default value(s) not read from the input</span>` : ""}${cad.length ? ` · <span class="flag-default">${cad.length} value(s) equal the CAD tool's built-in default</span>` : ""}</div>
    ${assum.length ? `<ul class="assum">${groupAssumptions(assum).map((g) => `<li><span class="mono">${esc(g.base)}</span>${g.keys.length ? ` <span class="muted">[${esc(g.keys.join(", "))}]</span>` : ""} = ${esc(g.values)} <span class="tag">${g.category === "cad_default" ? "CAD default" : "default"}</span> ${esc(g.reason)}</li>`).join("")}</ul>` : ""}
    ${(s.warnings || []).length ? `<ul class="warn">${s.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}`;
  $("#summary-card").hidden = false;
  renderStackup(s);
  renderDatasheets(d.datasheets, `/api/uploads/${d.upload_id}/pdf/`);
  $("#start-run").disabled = false;
}

function renderStackup(s) {
  const flagged = new Set((s.assumptions || []).map((a) => a.field));
  const rows = s.stackup.map((L) => {
    const src = L.sources || {};
    const flag = (key, field) => (src[key] === "default" || flagged.has(field)) ? "flag-default" : "";
    const cell = (key, field, val, scale, unit, editable) => {
      if (val === null || val === undefined) return `<td class="num muted">—</td>`;
      const shown = sig(val * scale, 4);
      const srcTag = `<span class="src ${src[key] || L.source}" title="value source">${esc(flagged.has(field) && src[key] !== "default" ? "CAD default" : (src[key] || L.source))}</span>`;
      return `<td class="num ${flag(key, field)}"><div class="cellrow">${editable ? `<input data-layer="${esc(L.name)}" data-key="${key}" data-scale="${scale}" value="${shown}" title="${unit}">` : shown}${srcTag}</div></td>`;
    };
    const isCu = L.type === "copper", isDi = L.type === "dielectric";
    return `<tr><td>${esc(L.name)}</td><td>${esc(L.type)}${L.subtype ? ` <span class="muted">${esc(L.subtype)}</span>` : ""}</td>
      ${cell("thickness_m", isCu ? `copper_thickness[${L.name}]` : `dielectric_thickness[${L.name}]`, L.thickness_m, 1e6, "µm", isCu || isDi)}
      ${isCu ? `<td class="num muted">—</td><td class="num muted">—</td>` : cell("er", `er[${L.name}]`, L.er, 1, "", isDi) + cell("loss_tangent", `loss_tangent[${L.name}]`, L.loss_tangent, 1, "", isDi)}
      <td>${esc(L.material || "")}${isCu && L.copper_weight_oz ? ` <span class="muted">${sig(L.copper_weight_oz, 2)} oz</span>` : ""}</td></tr>`;
  });
  $("#stackup-table").innerHTML = `<thead><tr><th>layer</th><th>type</th><th class="num">thickness (µm)</th><th class="num">εr</th><th class="num">tan δ</th><th>material</th></tr></thead><tbody>${rows.join("")}</tbody>`;
  $$("#stackup-table input").forEach((inp) => inp.addEventListener("input", () => {
    const L = inp.dataset.layer, k = inp.dataset.key, v = parseFloat(inp.value) / parseFloat(inp.dataset.scale);
    inp.classList.add("edited");
    S.stackupEdits[L] = S.stackupEdits[L] || {};
    if (Number.isFinite(v)) S.stackupEdits[L][k] = v;
    $("#stackup-save").disabled = false;
  }));
  $("#stackup-card").hidden = false;
  $("#stackup-save").disabled = true;
  $("#stackup-msg").textContent = S.upload?.has_stackup_yaml ? "a stackup.yaml is in use (values marked user)" : "";
}
$("#stackup-reset").addEventListener("click", () => { if (S.upload?.summary) renderStackup(S.upload.summary); });
$("#stackup-save").addEventListener("click", async () => {
  const btn = $("#stackup-save"); btn.disabled = true;
  $("#stackup-msg").textContent = "re-importing…";
  try {
    const d = await post(`/api/uploads/${S.upload.upload_id}/stackup`, { edits: S.stackupEdits });
    S.upload = { ...S.upload, ...d };
    renderUpload();
    $("#stackup-msg").textContent = "stackup.yaml written; the run uses it";
  } catch (e) { $("#stackup-msg").textContent = ""; toast(e.message, true, 8000); btn.disabled = false; }
});

function renderDatasheets(ds, pdfBase, editable = true) {
  const card = $("#datasheet-card");
  if (!ds || !ds.values) { card.hidden = true; return; }
  card.hidden = false;
  const thr = ds.threshold ?? 0.8;
  const rows = ds.values.map((v, i) => {
    const low = v.confidence < thr || v.status === "needs_review";
    const link = v.page ? `<a href="${pdfBase}${encodeURIComponent(v.file)}#page=${v.page}" target="_blank" title="${esc(v.text || "")}">${esc(v.file)} p.${v.page}</a>` : `<span class="muted">${esc(v.method)}</span>`;
    return `<tr data-i="${i}" class="${low ? "" : ""}"><td>${esc(v.part)}</td><td class="mono">${esc(v.parameter)}</td>
      <td class="num" title="${esc(String(v.value))} ${esc(v.unit)} (SI)">${esc(fmt(v.value, v.unit, 4))}</td>
      ${editable ? `<td class="ovr"><input data-i="${i}" placeholder="e.g. ${esc(fmt(v.value, v.unit, 3))}" title="type a value with its unit (e.g. 650 kHz, 12 ns) or an SI number"></td>` : ""}
      <td class="num ${low ? "flag-default" : ""}">${sig(v.confidence, 2)}</td><td class="${v.status === "needs_review" ? "flag-default" : ""}">${esc(v.status)}${v.original_value !== null && v.original_value !== undefined ? ` <span class="muted">(was ${sig(v.original_value, 4)})</span>` : ""}</td>
      <td>${link}</td><td>${editable ? `<label class="small"><input type="checkbox" data-c="${i}" ${v.status === "confirmed" ? "checked" : ""}> confirm</label>` : ""}</td></tr>`;
  });
  $("#datasheet-table").innerHTML = `<thead><tr><th>part</th><th>parameter</th><th class="num">value</th>${editable ? "<th>override</th>" : ""}<th class="num">conf.</th><th>status</th><th>source</th><th></th></tr></thead><tbody>${rows.join("")}</tbody>`;
  const defs = ds.defaults || [];
  $("#ds-defaults").innerHTML = defs.length ? `<div class="label">Assumed (no datasheet value)</div><ul class="assum">${defs.map((x) => `<li><span class="flag-default">${esc(x.part || "")} ${esc(x.ref || "")} ${esc(x.parameter)} = ${esc(fmt(x.value, x.unit))}</span> ${esc(x.reason || "")}</li>`).join("")}</ul>` : "";
  if (!editable) { $("#overrides-save").hidden = true; return; }
  $("#overrides-save").hidden = false; $("#overrides-save").disabled = true;
  S.dsRows = ds.values.map((v) => ({ ...v }));
  $$("#datasheet-table input").forEach((inp) => inp.addEventListener("input", () => { $("#overrides-save").disabled = false; inp.classList.add("edited"); }));
  $("#overrides-msg").textContent = S.upload?.has_overrides ? "datasheet_overrides.yaml in use" : "";
}
$("#overrides-save").addEventListener("click", async () => {
  const rows = [];
  S.dsRows.forEach((v, i) => {
    const inp = $(`#datasheet-table input[data-i="${i}"]`), cb = $(`#datasheet-table input[data-c="${i}"]`);
    const raw = inp.value.trim();
    if (raw) rows.push({ ...v, value: raw, status: "overridden" });
    else if (cb.checked) rows.push({ ...v, status: "confirmed" });
  });
  try {
    const d = await post(`/api/uploads/${S.upload.upload_id}/overrides`, { rows });
    S.upload = { ...S.upload, ...d };
    renderUpload();
    $("#overrides-msg").textContent = `datasheet_overrides.yaml: ${d.n} entr${d.n === 1 ? "y" : "ies"}`;
  } catch (e) { toast(e.message, true, 8000); }
});

// ---- configure
async function initConfig() {
  const host = $("#analyses");
  const names = { dc: "DC current density / IR drop", loops: "hot-loop L + H field", clearance: "clearance |E|", impedance: "trace impedance / crosstalk", acr: "AC resistance", thermal: "Joule heating (thermal map)", pdn: "PDN impedance |Z(f)|" };
  host.innerHTML = (S.info?.analyses || Object.keys(names)).map((a) => `<label><input type="checkbox" value="${a}" checked> ${names[a] || a}</label>`).join("");
  try {
    const d = await api("/api/thresholds");
    S.thresholds = d.thresholds;
    const rows = Object.entries(d.thresholds).map(([k, t]) => `<tr><td class="mono">${esc(k)}</td><td class="num"><input data-k="${esc(k)}" value="${t.value}"></td><td>${esc(prettyUnit(t.unit))}</td><td class="small muted">${esc(t.description || "")}</td></tr>`);
    $("#thresholds-table").innerHTML = `<thead><tr><th>name</th><th class="num">value (SI)</th><th>unit</th><th>description</th></tr></thead><tbody>${rows.join("")}</tbody>`;
    $("#thr-count").textContent = `${rows.length} values from config/thresholds.yaml`;
    $$("#thresholds-table input").forEach((i) => i.addEventListener("input", () => { i.classList.add("edited"); $("#thresholds-save").disabled = false; }));
  } catch (e) { $("#thr-count").textContent = e.message; }
}
$("#thresholds-save").addEventListener("click", async () => {
  if (!S.upload) { toast("upload a board first; thresholds are saved with the upload", true); return; }
  const values = {};
  $$("#thresholds-table input").forEach((i) => { values[i.dataset.k] = i.value; });
  try {
    const d = await post(`/api/uploads/${S.upload.upload_id}/thresholds`, { values });
    $("#thr-msg").textContent = d.n ? `thresholds.yaml: ${d.n} changed value(s)` : "no change from the defaults";
    $("#thresholds-save").disabled = true;
  } catch (e) { toast(e.message, true, 8000); }
});

// ------------------------------------------------------------------------------------------------ runs (start, progress, cancel)
$("#start-run").addEventListener("click", async () => {
  if (!S.upload) return;
  const analyses = $$("#analyses input:checked").map((i) => i.value);
  const btn = $("#start-run"); btn.disabled = true;
  $("#run-msg").textContent = "";
  try {
    $("#run-msg").textContent = "starting…";
    const d = await post("/api/runs", { upload_id: S.upload.upload_id, profile: $("#profile-select").value, analyses });
    $("#run-msg").textContent = "";
    watchRun(d.run_id, d.steps, d.status);
  } catch (e) { $("#run-msg").textContent = e.message; btn.disabled = false; }
});
$("#cancel-run").addEventListener("click", async () => {
  if (!S.activeRun) return;
  $("#cancel-run").disabled = true;
  try {
    await post(`/api/runs/${encodeURIComponent(S.activeRun)}/cancel`);
    const st = $("#run-status");
    if (!TERMINAL.includes(st.textContent)) { st.textContent = "cancelling"; st.className = "status cancelling"; }
  } catch (e) { toast(e.message, true); }
});
$("#open-run-btn").addEventListener("click", () => { openRun(S.activeRun).then(() => switchTab("board")); });

function watchRun(id, steps = [], status = "queued") {
  S.activeRun = id;
  $("#open-run-btn").hidden = true;
  const st = $("#run-status"); st.textContent = status; st.className = "status " + status;
  $("#step-progress-list").innerHTML = ""; $("#run-log").textContent = "";
  renderSteps(steps || []);
  $("#progress-run-id").textContent = id;
  $("#progress-card").hidden = false;
  $("#cancel-run").disabled = false;
  $("#start-run").disabled = true;
  clearTimeout(S.pollTimer);
  const t0 = Date.now();
  const poll = async () => {
    let d;
    try { d = await api(`/api/runs/${encodeURIComponent(id)}/status`); } catch (e) { S.pollTimer = setTimeout(poll, 1500); return; }
    if (S.activeRun !== id) return;
    const status = d.status;
    if (!(st.textContent === "cancelling" && !TERMINAL.includes(status))) { st.textContent = status; st.className = "status " + status; }
    $("#run-elapsed").textContent = d.wall_time_s !== null && d.wall_time_s !== undefined ? `${dur(d.wall_time_s)}` : `${dur((Date.now() - t0) / 1000)}`;
    renderSteps(d.steps || []);
    const log = $("#run-log");
    const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
    log.textContent = (d.log || []).join("\n") + (d.error ? `\n${d.error}` : "");
    if (atBottom) log.scrollTop = log.scrollHeight;
    if (TERMINAL.includes(status)) {
      $("#cancel-run").disabled = true;
      $("#start-run").disabled = !S.upload;
      if (status === "done") {
        $("#open-run-btn").hidden = false;
        await openRun(id);
        toast(`run ${id} finished in ${dur(d.wall_time_s)}`);
      } else if (status === "failed") {
        toast(`run failed: ${(d.error || "").split("\n").slice(-1)[0]}`, true, 9000);
      }
      return;
    }
    S.pollTimer = setTimeout(poll, 1000);
  };
  poll();
}

function renderSteps(steps) {
  const icon = { pending: "○", running: "◐", done: "✓", failed: "✗", cancelled: "■", skipped: "–", "not run": "·" };
  $("#step-progress-list").innerHTML = steps.map((s) => `<div class="step ${esc(s.status.replace(" ", "-"))}" data-testid="step-progress" data-step="${esc(s.name)}" data-status="${esc(s.status)}">
    <span class="st-icon">${icon[s.status] || "?"}</span><span>${esc(s.name)}</span><span class="st-time">${s.status === "pending" || !s.started ? "" : (s.elapsed_s || 0).toFixed(s.elapsed_s >= 10 ? 1 : 2) + " s"}</span><span class="st-msg" title="${esc(s.message || "")}">${esc(s.status === "running" ? "running…" : s.message || "")}</span></div>`).join("");
}

// ------------------------------------------------------------------------------------------------ open a run
async function openRun(id) {
  const [man, res] = await Promise.all([api(`/api/runs/${encodeURIComponent(id)}/manifest`).catch(() => null),
    fetch(`/api/runs/${encodeURIComponent(id)}/results`).then((r) => r.json()).catch(() => null)]);
  if (!man) { toast(`run ${id} not found`, true); return; }
  S.runId = id; S.manifest = man; S.results = res && res.ok !== false ? res : null; S.childRefs = []; S.children = [];
  S.mapCache.clear(); S.currentMap = null; S.selectedFinding = null; S.region = null;
  history.replaceState(null, "", `#run=${encodeURIComponent(id)}`);
  $("#run-label").textContent = `${man.board?.name || ""} · ${id} · ${man.settings?.profile || ""} · ${man.status}`;
  $("#run-label").title = id;
  const has = !!S.results;
  const rep = `/api/runs/${encodeURIComponent(id)}/report.html`;
  $("#download-report").href = rep; $("#download-report").setAttribute("download", `report_${id}.html`); $("#download-report").hidden = !has;
  $("#open-report").href = rep + "?download=0"; $("#open-report").hidden = !has;
  $("#download-run-zip").href = `/api/runs/${encodeURIComponent(id)}/zip`; $("#download-run-zip").setAttribute("download", `${id}.zip`); $("#download-run-zip").hidden = false;
  $("#region-actions").hidden = true;
  try { await loadScene(`/api/runs/${encodeURIComponent(id)}/scene`, "run:" + id); } catch (e) { toast(`board geometry: ${e.message}`, true); }
  buildFieldSelect();
  $("#colorbar").hidden = true; $("#xs-panel").hidden = true; board?.setFieldMap(null); board?.setRegion(null); board?.setSuggestion([]);
  setHighlight([]);
  updateRefineBoxes();
  renderFindingsFilters();
  renderFindings();
  renderProvenanceEmpty();
  S.runDatasheets = null;
  renderResultsTab();
  loadChildren();
  api(`/api/runs/${encodeURIComponent(id)}/datasheets`).then((d) => { if (S.runId === id && d.datasheets) { S.runDatasheets = d.datasheets; renderResultsTab(); } }).catch(() => {});
}

async function loadChildren() {
  try {
    const d = await api("/api/runs");
    S.children = d.runs.filter((r) => r.parent === S.runId);
    S.childRefs = [];
    for (const c of S.children.filter((x) => x.status === "done")) {
      const res = await fetch(`/api/runs/${encodeURIComponent(c.run_id)}/results`).then((r) => r.json()).catch(() => null);
      for (const r of res?.refinements || []) S.childRefs.push({ ...r, run: c.run_id });
      for (const r of res?.refinements_not_run || []) S.childRefs.push({ quantity: r.quantity || "—", loop: r.loop, note: notRunText(r), run: c.run_id, region: r.region });
    }
    for (const c of S.children.filter((x) => ["failed", "cancelled", "stale"].includes(x.status))) {
      S.childRefs.push({ quantity: "—", note: `${c.status}${c.error ? ": " + c.error : ""}`, run: c.run_id, region: null, spec: (c.refine || []).join(" ") });
    }
    if (S.children.length) renderResultsTab();
    updateRefineBoxes();
  } catch (e) { /* runs list unavailable */ }
}

// ---- findings
function renderFindingsFilters() {
  const fs = S.results?.findings || [];
  const phys = [...new Set(fs.map((f) => f.physics))];
  $("#f-phys").innerHTML = `<option value="">all physics</option>` + phys.map((p) => `<option>${esc(p)}</option>`).join("");
  $("#f-sev").value = ""; $("#f-net").value = "";
}
["#f-sev", "#f-phys"].forEach((s) => $(s).addEventListener("change", renderFindings));
$("#f-net").addEventListener("input", renderFindings);

function findingAfter(f) {
  const s = f.suggestion || {};
  if (!s.after || !s.before) return "";
  const better = s.improvement_pct === null || s.improvement_pct === undefined ? true : s.improvement_pct > 0;
  return `<span class="ba ${better ? "" : "worse"}" title="re-simulated suggestion">${esc(fmt(s.before.value, s.before.unit))} → ${esc(fmt(s.after.value, s.after.unit))}${s.improvement_pct !== null && s.improvement_pct !== undefined ? ` (${s.improvement_pct > 0 ? "−" : "+"}${sig(Math.abs(s.improvement_pct), 2)} %)` : ""}</span>`;
}

function renderFindings() {
  const all = S.results?.findings || [];
  const sev = $("#f-sev").value, ph = $("#f-phys").value, nq = $("#f-net").value.trim().toLowerCase();
  // the list always holds every finding (filtered ones are hidden, never removed) so counts match results.json
  const host = $("#findings-list");
  host.innerHTML = all.map((f) => {
    const hide = (sev && f.severity !== sev) || (ph && f.physics !== ph) || (nq && !(f.nets || []).some((n) => n.toLowerCase().includes(nq)));
    const loc = f.location || {};
    return `<div class="finding ${S.selectedFinding === f.id ? "sel" : ""}" data-testid="finding" data-finding-id="${esc(f.id)}" data-x-mm="${loc.x_m * 1e3}" data-y-mm="${loc.y_m * 1e3}" data-value="${f.value}" ${hide ? "hidden" : ""}>
      <span class="rank">${f.rank}</span><span class="ttl">${esc(f.title)}</span>
      <div class="meta"><span class="sev ${esc(f.severity)}">${esc(f.severity)}</span><span class="tag">${esc(f.physics)}</span>
        <span>${esc(fmt(f.value, f.unit))}${f.threshold ? ` vs ${esc(fmt(f.threshold.value, f.threshold.unit))}` : ""}</span>${findingAfter(f)}</div></div>`;
  }).join("") || `<div class="muted small">${S.results ? "No findings: nothing exceeded its threshold." : "No results in this run."}</div>`;
  const shown = all.filter((f, i) => !host.children[i]?.hidden).length;
  $("#findings-count").textContent = all.length ? (shown === all.length ? `${all.length}` : `${shown} of ${all.length}`) : "";
  $$(".finding", host).forEach((el) => el.addEventListener("click", () => {
    const f = all.find((q) => q.id === el.dataset.findingId);
    if (f) selectFinding(f, true);
  }));
  board?.setMarkers(all.filter((f) => f.location && f.location.x_m !== null && f.location.x_m !== undefined).map((f) => ({ id: f.id, x: f.location.x_m * 1e3, y: f.location.y_m * 1e3, rank: f.rank, sev: f.severity })));
}

function relatedMap(f) {
  const maps = S.results?.field_maps || [];
  const L = f.location?.layer;
  const by = (pred) => maps.find(pred);
  if (f.physics === "dc") return by((m) => m.quantity === (f.unit === "V" ? "V_drop" : "J") && m.layer === L) || by((m) => m.quantity === "J" && m.layer === L);
  if (f.physics === "loops") return by((m) => m.quantity === "H" && f.loop && m.loop === (f.loop.name || f.loop)) || by((m) => m.quantity === "H");
  if (f.physics === "clearance") return by((m) => m.quantity === "E" && !m.frame && m.layer === L);
  if (f.physics === "thermal") return by((m) => m.quantity === "T" && m.layer === L);
  return null;
}

// geometry of the suggested change (suggestion.modification of results.json), drawn on the board
function suggestionShapes(f) {
  const out = [];
  const s = f.suggestion || {};
  const lbl = (s.action || "").replace(/_/g, " ");
  const walk = (m, label) => {
    if (!m || typeof m !== "object") return;
    if (Array.isArray(m)) { m.forEach((x) => walk(x, label)); return; }
    if (Array.isArray(m.centre) && m.radius_m) out.push({ kind: "circle", x: m.centre[0] * 1e3, y: m.centre[1] * 1e3, r: m.radius_m * 1e3, label });
    if (Array.isArray(m.at_m)) out.push({ kind: "point", x: m.at_m[0] * 1e3, y: m.at_m[1] * 1e3, label: m.add || label });
    if (Array.isArray(m.polygon_bounds_m)) { const b = m.polygon_bounds_m.map((v) => v * 1e3); out.push({ kind: "rect", x0: b[0], y0: b[1], x1: b[2], y1: b[3], label, lx: b[0], ly: b[1] }); }
    if (typeof m.x === "number" && typeof m.y === "number" && m.x < 10 && (m.drill_m || m.drill)) out.push({ kind: "circle", x: m.x * 1e3, y: m.y * 1e3, r: (m.drill_m || m.drill) * 1e3 / 2 + 0.15 });
    if (m.component && (m.dx_m || m.dy_m) && board) {
      const p = board.footprint(m.component);
      if (p) out.push({ kind: "arrow", x0: p.x, y0: p.y, x1: p.x + (m.dx_m || 0) * 1e3, y1: p.y + (m.dy_m || 0) * 1e3, label: `move ${m.component}`, lx: p.x + (m.dx_m || 0) * 1e3, ly: p.y + (m.dy_m || 0) * 1e3 });
    }
    for (const [k, v] of Object.entries(m)) if (v && typeof v === "object" && !["centre", "at_m", "polygon_bounds_m"].includes(k)) walk(v, label);
  };
  walk(s.modification, lbl);
  if (s.extra_cap) walk(s.extra_cap, "extra 100 nF");
  if (out.length && !out.some((o) => o.label)) out[0].label = lbl;
  return out;
}

function resultById(id) { return (S.results?.results || []).find((r) => r.id === id); }

function selectFinding(f, fly = true) {
  S.selectedFinding = f.id;
  $$("#findings-list .finding").forEach((el) => el.classList.toggle("sel", el.dataset.findingId === f.id));
  const sel = $(`#findings-list .finding[data-finding-id="${CSS.escape(f.id)}"]`);
  if (sel && !fly) sel.scrollIntoView({ block: "nearest" });
  const loc = f.location || {};
  if (board && loc.x_m !== null && loc.x_m !== undefined) {
    const x = loc.x_m * 1e3, y = loc.y_m * 1e3;
    const bb = loc.bbox_m ? loc.bbox_m.map((v) => v * 1e3) : null;
    board.setSelected({ id: f.id, x, y, bbox: bb });
    const W = board.cssW, H = board.cssH;
    let zoom = 14;
    if (bb) zoom = Math.min(W / (Math.max(bb[2] - bb[0], 4) * 4), H / (Math.max(bb[3] - bb[1], 4) * 4));
    // the finding's layer must be visible
    const li = board.layers.findIndex((Lr) => Lr.name === loc.layer);
    if (li >= 0 && !board.layers[li].visible) { board.setLayerVisible(li, true); const t = $$("[data-testid=layer-toggle]")[li]; if (t) t.checked = true; }
    board.flyTo(x, y, Math.max(2, Math.min(zoom, 30)));
  }
  setHighlight(f.nets || [], loc.layer || null);
  board?.setSuggestion(suggestionShapes(f));
  const rm = relatedMap(f);
  if (rm && (!S.currentMap || S.currentMap.meta.id !== rm.id)) showField(rm.id);
  renderProvenance(f);
}

function renderProvenanceEmpty() {
  $("#provenance").innerHTML = S.results ? `<div class="muted">Click a finding (or a table row on the Results tab) to see its number, provenance, suggestion and tier-2 refinement.</div>` :
    `<div class="muted">This run has no results.json${S.manifest?.status ? ` (status ${esc(S.manifest.status)})` : ""}.${S.manifest?.error ? `<pre>${esc(S.manifest.error)}</pre>` : ""}</div>`;
}

function convText(c) {
  if (!c) return "—";
  if (typeof c === "string" || typeof c === "number") return esc(String(c));
  if (c.levels && Array.isArray(c.levels)) {
    const lv = c.levels.map((l) => `${sig(l.value, 5)}${l.dofs ? ` (${l.dofs} DOFs)` : ""}`).join(" → ");
    return esc(`${c.method || "levels"}: ${lv}` + (c.extrapolated !== undefined && c.extrapolated !== null ? `; extrapolated ${sig(c.extrapolated, 5)}` : "") +
      (c.error_estimate_pct !== undefined && c.error_estimate_pct !== null ? `; error estimate ${sig(c.error_estimate_pct, 2)} %` : "") + (c.monotone === false ? " (non-monotone)" : ""));
  }
  const keys = Object.keys(c);
  if (keys.length && keys.every((k) => c[k] && typeof c[k] === "object" && c[k].levels)) return keys.map((k) => `${esc(k)}: ${convText(c[k])}`).join("<br>");
  return compact(c, 500);
}

function provTable(p) {
  if (!p) return `<div class="muted small">no provenance</div>`;
  const freq = p.frequency_hz === null || p.frequency_hz === undefined ? "DC / static" : fmt(p.frequency_hz, "Hz");
  return kv([
    ["Tier", esc(String(p.tier ?? "—"))],
    ["Method", esc(p.method ?? "—")],
    ["Solver", `${esc(p.solver ?? "—")}${p.solver_version ? ` <span class="muted">v${esc(p.solver_version)}</span>` : ""}`],
    ["Mesh", compact(p.mesh, 400)],
    ["DOFs", compact(p.dofs)],
    ["Frequency", esc(freq)],
    ["Boundary cond.", compact(p.boundary_conditions, 400)],
    ["Convergence", convText(p.convergence)],
    p.accuracy_note ? ["Accuracy", esc(p.accuracy_note)] : null,
    ["Entities", compact(p.entities, 500)],
  ]);
}

function regionText(r) { return Array.isArray(r) ? r.map((v) => Number(v).toFixed(3)).join(",") : String(r); }

function suggestionHtml(s, rej = false) {
  if (!s) return "";
  const ba = s.before && s.after ? `<div class="mono small" style="margin-top:4px">re-simulated: ${esc(fmt(s.before.value, s.before.unit, 4))} → ${esc(fmt(s.after.value, s.after.unit, 4))}${s.improvement_pct !== null && s.improvement_pct !== undefined ? ` (${s.improvement_pct >= 0 ? "" : "+"}${sig(-s.improvement_pct, 3)} %)` : ""} <span class="muted">[${esc(s.after.result_id || "")}]</span></div>` : (s.before ? `<div class="muted small">not re-simulated (before ${esc(fmt(s.before.value, s.before.unit))})</div>` : "");
  return `<div class="sugg ${rej ? "rej" : ""}">${rej ? "<b>Rejected alternative:</b> " : `<b>${esc((s.action || "suggestion").replace(/_/g, " "))}:</b> `}${esc(s.text || "")}${ba}</div>`;
}

function renderProvenance(f) {
  const r = resultById(f.result_id);
  const s = f.suggestion || {};
  const loc = f.location || {};
  const sens = (f.sensitivity || []).map((x) => `<tr><td>${esc(x.input)}</td><td class="mono">${esc(fmt(x.low, x.unit))} … ${esc(fmt(x.high, x.unit))}</td><td class="mono">${esc(fmt(x.value_low, f.unit))} … ${esc(fmt(x.value_high, f.unit))}</td><td>${esc(x.severity_low)}–${esc(x.severity_high)}</td></tr>`).join("");
  const rejs = s.rejected_alternatives || (s.rejected_alternative ? [s.rejected_alternative] : []);
  $("#provenance").innerHTML = `
    <h3><span class="sev ${esc(f.severity)}">${esc(f.severity)}</span> #${f.rank} · ${esc(f.physics)}</h3>
    <div class="small" style="margin-bottom:6px">${esc(f.title)}</div>
    <div><span class="big">${esc(fmt(f.value, f.unit, 4))}</span> <span class="vs">${f.threshold ? `threshold ${esc(f.threshold.name)} = ${esc(fmt(f.threshold.value, f.threshold.unit))}${f.ratio_to_threshold ? ` · ×${sig(f.ratio_to_threshold, 3)}` : ""}` : ""}</span></div>
    ${kv([["Location", `${mm(loc.x_m)}, ${mm(loc.y_m)} mm · ${esc(loc.layer || "")}`], ["Nets", esc((f.nets || []).join(", ") || "—")], ["Result", `<span class="mono">${esc(f.result_id)}</span>`], ["SI value", `<span class="mono" title="${esc(String(f.value))}">${esc(siText(f.value))} ${esc(f.unit)}</span>`]])}
    ${suggestionHtml(s)}${rejs.map((x) => suggestionHtml(x, true)).join("")}
    ${sens ? `<div class="sect">Sensitivity to assumed inputs</div><table class="grid"><tr><th>input</th><th>range</th><th>value</th><th>severity</th></tr>${sens}</table>` : ""}
    <div class="sect">Provenance (${esc(f.result_id)})</div>
    ${r ? provTable(r.provenance) : `<div class="muted small">result ${esc(f.result_id)} not found</div>`}
    ${refineRowHtml(f)}
    <div id="refine-out"></div>`;
  $("#refine-btn")?.addEventListener("click", () => startRefine({ finding_id: f.id }, `finding ${f.id}`));
  showChildRefinements(f);
}

// tier 2 drives hot loops: offer refine only where the finding's region holds one (runs before this field: loop findings)
function refineRowHtml(f) {
  const ok = f.tier2_refinable ?? (f.physics === "loops" && f.loop_kind !== "gate_drive");
  const region = f.refine_region_mm ? `region ${esc(regionText(f.refine_region_mm))} mm` : "region = the finding's box";
  if (ok) return `<div class="row-actions"><button class="btn primary small" data-testid="refine-button" id="refine-btn">Refine with tier 2 (3D FEM)</button><span class="muted small">${f.tier2_loop ? `loop ${esc(f.tier2_loop)} · ` : ""}${region}</span></div>`;
  const note = f.tier2_note || "tier 2 solves a hot loop (port + closed switches) inside the region; this finding has none";
  return `<div class="row-actions"><button class="btn small" data-testid="refine-button" id="refine-btn-off" disabled title="${esc(note)}">Refine with tier 2 (3D FEM)</button><span class="muted small">not available</span></div><div class="muted small refine-why">${esc(note)}</div>`;
}

function renderResultProvenance(rid) {
  const r = resultById(rid);
  if (!r) { toast(`result ${rid} not in results.json`, true); return; }
  switchTab("board");
  const loc = r.location || {};
  if (board && loc.x_m !== null && loc.x_m !== undefined) {
    const x = loc.x_m * 1e3, y = loc.y_m * 1e3;
    board.setSelected({ id: rid, x, y, bbox: loc.bbox_m ? loc.bbox_m.map((v) => v * 1e3) : null });
    board.flyTo(x, y, Math.max(board.view.zoom, 10));
  }
  setHighlight(r.nets || [], loc.layer || null);
  const xs = (S.results?.field_maps || []).find((m) => m.frame === "cross_section" && m.result_id === rid);
  if (xs) showField(xs.id);                       // the 2D cross-section behind this number
  $("#provenance").innerHTML = `<h3>${esc(r.quantity)} · tier ${esc(String(r.tier))}</h3>
    <div><span class="big">${esc(fmt(r.value, r.unit, 4))}</span></div>
    ${kv([["Result", `<span class="mono">${esc(r.id)}</span>`], ["SI value", `<span class="mono" title="${esc(String(r.value))}">${esc(siText(r.value))} ${esc(r.unit || "")}</span>`], ["Location", loc.x_m !== undefined && loc.x_m !== null ? `${mm(loc.x_m)}, ${mm(loc.y_m)} mm · ${esc(loc.layer || "")}` : "—"], ["Nets", esc((r.nets || []).join(", ") || "—")], r.scenario ? ["Scenario", esc(r.scenario)] : null])}
    <div class="sect">Provenance</div>${provTable(r.provenance)}`;
}

// ---- refine (tier 2 through the engine: child analyse run)
async function startRefine(body, label) {
  if (!S.runId) return;
  try {
    const d = await post(`/api/runs/${encodeURIComponent(S.runId)}/refine`, body);
    toast(`tier-2 refine started (${label}) as run ${d.run_id}`);
    S.refineJobs[d.run_id] = { label, body, parent: S.runId };
    pollRefine(d.run_id);
  } catch (e) { toast(e.message, true, 8000); }
}
function refineBox(html) { const o = $("#refine-out"); if (o) o.innerHTML = html; }
async function pollRefine(rid) {
  let d;
  try { d = await api(`/api/runs/${encodeURIComponent(rid)}/status`); } catch (e) { setTimeout(() => pollRefine(rid), 1500); return; }
  const steps = (d.steps || []).filter((s) => s.status !== "pending").map((s) => s.name).slice(-1)[0] || "";
  refineBox(`<div class="busy"><span class="spinner"></span>tier-2 run <span class="mono">${esc(rid)}</span>: ${esc(d.status)} ${esc(steps)} · ${dur(d.wall_time_s || 0)} <button class="btn small danger" id="refine-cancel">Cancel</button></div>`);
  $("#refine-cancel")?.addEventListener("click", () => post(`/api/runs/${encodeURIComponent(rid)}/cancel`));
  if (!TERMINAL.includes(d.status)) { setTimeout(() => pollRefine(rid), 1500); return; }
  if (d.status !== "done") { refineBox(`<div class="sugg rej"><b>tier-2 run ${esc(d.status)}</b>${d.error ? ": " + esc(d.error) : ""} <span class="muted small">(<a href="#run=${encodeURIComponent(rid)}" data-open="${esc(rid)}">${esc(rid)}</a>, log.txt in its folder)</span></div>`); await loadChildren(); renderResultsTab(); return; }
  await loadChildren();
  const res = await fetch(`/api/runs/${encodeURIComponent(rid)}/results`).then((r) => r.json());
  refineBox(refinementHtml(rid, res));
  renderResultsTab();
}
function notRunText(r) {
  const st = { no_hot_loop: "no hot loop in the region", not_resolvable: "not resolvable on the tier-2 grid", tier2_unavailable: "tier 2 (DOLFINx) not installed" }[r.status] || r.status || "not run";
  return `${st}${r.message || r.reason ? " — " + (r.message || r.reason) : ""}`;
}
function refinementHtml(rid, res) {
  const refs = res.refinements || [], nr = res.refinements_not_run || [];
  const blocks = refs.map((r) => {
    const t1 = r.tier1 || {}, t2 = r.tier2 || {};
    return `<div class="sect">Tier 1 vs tier 2 · ${esc(r.loop || r.quantity || r.id)}</div>
      <div class="tier-cmp"><div><div class="k">tier 1 (${esc(t1.result_id || "")})</div><div class="v">${esc(fmt(t1.value, t1.unit, 4))}</div></div>
      <div><div class="k">tier 2 (${esc(t2.result_id || "")})</div><div class="v">${esc(fmt(t2.value, t2.unit, 4))}</div></div>
      <div><div class="k">difference</div><div class="v">${r.difference_pct !== null && r.difference_pct !== undefined ? (r.difference_pct >= 0 ? "+" : "") + sig(r.difference_pct, 3) + " %" : "—"}</div></div></div>
      ${(r.also || []).length ? `<table class="grid"><tr><th>also</th><th class="num">tier 1</th><th class="num">tier 2</th><th class="num">diff.</th><th>check</th></tr>${r.also.map((x) => `<tr><td class="mono small">${esc(x.quantity)}</td><td class="num">${x.tier1 ? esc(fmt(x.tier1.value, x.tier1.unit, 4)) : "—"}</td><td class="num">${x.tier2 ? esc(fmt(x.tier2.value, x.tier2.unit, 4)) : "—"}</td><td class="num">${x.difference_pct !== undefined && x.difference_pct !== null ? sig(x.difference_pct, 2) + " %" : ""}</td><td class="small">${x.R_dc_check ? `sheet-DC FEM ${esc(fmt(x.R_dc_check.value, "ohm", 4))} (${sig(x.R_dc_check.diff_pct, 2)} %): <b>${esc(x.R_dc_check.status)}</b>` : ""}</td></tr>`).join("")}</table>` : ""}
      ${t2.provenance ? provTable(t2.provenance) : ""}`;
  }).join("");
  const nrs = nr.map((x) => `<div class="sugg rej"><b>tier 2 not run${x.loop ? " (" + esc(x.loop) + ")" : ""}:</b> ${esc(notRunText(x))}</div>`).join("");
  return `${blocks}${nrs}<div class="muted small">from run <a href="#run=${encodeURIComponent(rid)}" data-open="${esc(rid)}">${esc(rid)}</a></div>` || `<div class="muted small">the tier-2 run wrote no refinement</div>`;
}
async function showChildRefinements(f) {
  // a refine run of this finding done earlier: show its result
  for (const c of S.children || []) {
    const rr0 = f.refine_region_mm ? regionText(f.refine_region_mm).replace(/ /g, "") : null;
    const mine = (c.refine || []).some((x) => x.replace(/ /g, "") === rr0 || x === `finding:${f.id}`);
    if (c.status !== "done") {
      if (mine && S.selectedFinding === f.id && TERMINAL.includes(c.status)) { refineBox(`<div class="sugg rej"><b>earlier tier-2 run ${esc(c.status)}</b>${c.error ? ": " + esc(c.error) : ""} <span class="muted small">(${esc(c.run_id)})</span></div>`); return; }
      continue;
    }
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(c.run_id)}/results`).then((r) => r.json());
      if (!res.refinements && !res.refinements_not_run) continue;
      const rr = f.refine_region_mm ? regionText(f.refine_region_mm).replace(/ /g, "") : null;
      const match = (res.settings?.refine || c.refine || []).some((s) => rr && s.replace(/ /g, "") === rr);
      if (match && S.selectedFinding === f.id) { refineBox(refinementHtml(c.run_id, res)); return; }
    } catch (e) { /* ignore */ }
  }
}
document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-open]");
  if (a) { e.preventDefault(); openRun(a.dataset.open).then(() => switchTab("board")); }
});

// ------------------------------------------------------------------------------------------------ results tab
// the stored SI number, 6 significant digits (the full value is in the tooltip)
function siText(v) {
  if (typeof v !== "number" || !isFinite(v)) return String(v);
  const a = Math.abs(v);
  return a !== 0 && (a >= 1e6 || a < 1e-3) ? v.toExponential(5) : String(Number(v.toPrecision(6)));
}

function updateRefineBoxes() {
  const all = [...(S.results?.refinements || []), ...(S.childRefs || [])].filter((r) => r.region?.bbox_m && r.tier2);
  board?.setRefineBoxes(all.map((r) => {
    const b = r.region.bbox_m.map((v) => v * 1e3);
    return { x0: b[0], y0: b[1], x1: b[2], y1: b[3], label: `tier 2 ${r.quantity}: ${fmt(r.tier1?.value, r.tier1?.unit)} → ${fmt(r.tier2.value, r.tier2.unit)} (${r.difference_pct >= 0 ? "+" : ""}${sig(r.difference_pct, 2)} %)` };
  }));
}

function tableCard(title, headers, rows, onRow, note = "") {
  const id = "t" + Math.random().toString(36).slice(2, 8);
  const html = `<div class="card"><h2>${esc(title)} <span class="cnt">${rows.length}</span>${note ? `<span class="muted small">${note}</span>` : ""}</h2>
    <div class="table-wrap"><table class="grid" id="${id}"><thead><tr>${headers.map((h) => `<th class="${h.num ? "num" : ""}">${esc(h.t)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map((r, i) => `<tr class="${r.rid ? "click" : ""}" data-i="${i}">${r.cells.map((c, j) => c === null ? "" : `<td class="${headers[j].num && !c.span ? "num" : ""} ${c.cls || ""}"${c.span ? ` colspan="${c.span}"` : ""}>${c.h ?? esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div></div>`;
  return { html, bind: () => $$(`#${id} tbody tr.click`).forEach((tr) => tr.addEventListener("click", () => onRow(rows[+tr.dataset.i]))) };
}
const V = (v, u, n = 3) => ({ h: esc(fmt(v, u, n)) });

function renderResultsTab() {
  const host = $("#results-wrap");
  const R = S.results;
  if (!R) { host.innerHTML = `<div class="muted pad">Open a finished run to see its tables.</div>`; return; }
  const T = R.tables || {};
  const go = (row) => renderResultProvenance(row.rid);
  const cards = [];
  cards.push(tableCard("Impedance per net class", [{ t: "class" }, { t: "layer" }, { t: "kind" }, { t: "w (mm)", num: 1 }, { t: "h (mm)", num: 1 }, { t: "εr", num: 1 }, { t: "Z0 tier 0", num: 1 }, { t: "Z0 tier 1", num: 1 }, { t: "εeff", num: 1 }, { t: "nets", num: 1 }],
    (T.impedance || []).map((r) => ({ rid: r.result_id, cells: [r.class, r.layer, r.kind, mm(r.width_m, 3), mm(r.h_m, 3), sig(r.er, 3), V(r.Z0_tier0, "ohm"), V(r.Z0, "ohm"), sig(r.eeff, 4), String((r.nets || []).length)] })), go, "tier-0 closed form vs tier-1 2D FEM"));
  const hot = (T.ir_drop || []).some((r) => r.ir_drop_hot_v !== undefined && r.ir_drop_hot_v !== null);
  cards.push(tableCard("IR drop per load", [{ t: "net" }, { t: "source → sink" }, { t: "I", num: 1 }, { t: "IR drop", num: 1 }, ...(hot ? [{ t: "at operating T", num: 1 }] : []), { t: "% of rail", num: 1 }, { t: "R path", num: 1 }, { t: "|J| max", num: 1 }, { t: "layer" }],
    (T.ir_drop || []).map((r) => ({ rid: r.result_id, cells: [r.net, `${r.source} → ${r.sink}`, V(r.current_a, "A"), V(r.ir_drop_v, "V"), ...(hot ? [r.ir_drop_hot_v !== undefined && r.ir_drop_hot_v !== null ? { h: `${esc(fmt(r.ir_drop_hot_v, "V"))} <span class="muted small">×${sig(r.R_ratio_hot, 4)}</span>` } : "—"] : []), sig(r.ir_drop_pct, 3), V(r.R_path_ohm, "ohm"), V(r.J_max_a_per_m2, "A/m^2"), r.J_max_layer || ""] })), go, hot ? "operating T: R(T)/R20 weighted by the Joule heat over the thermal map" : ""));
  if ((T.thermal || []).length) {
    const amb = (R.assumptions || []).find((a) => a.field === "thermal_ambient_c")?.value;
    cards.push(tableCard("Temperature rise per layer (Joule heating)", [{ t: "layer" }, { t: "max rise", num: 1 }, { t: "max T", num: 1 }, { t: "net at hot spot" }, { t: "hot spot (mm)", num: 1 }, { t: "Joule heat", num: 1 }, { t: "part losses", num: 1 }, { t: "copper fill", num: 1 }],
      T.thermal.map((r) => ({ rid: r.result_id, cells: [r.layer, V(r.T_rise_max_k, "K"), `${sig(r.T_max_c, 3)} °C`, r.net || "—", r.location_m ? `${mm(r.location_m[0], 2)}, ${mm(r.location_m[1], 2)}` : "—", V(r.P_joule_w, "W"), r.P_fixed_w ? V(r.P_fixed_w, "W") : "—", `${sig(100 * r.copper_fill_mean, 3)} %`] })), go,
      `2.5D heat-spreading FEM · ambient ${amb ?? "?"} °C · maps: field select "temperature rise"`));
  }
  for (const z of T.pdn_impedance || []) cards.push(pdnCard(z));
  cards.push(tableCard("Loop inductance per hot loop", [{ t: "loop" }, { t: "kind" }, { t: "description" }, { t: "L (DC)", num: 1 }, { t: "L (1 MHz)", num: 1 }, { t: "R dc", num: 1 }, { t: "|H| peak", num: 1 }, { t: "overshoot", num: 1 }, { t: "after change", num: 1 }],
    (T.loop_inductance || []).map((r) => ({ rid: r.result_id, cells: [r.loop, r.kind, { h: `<div class="small desc">${esc(r.description || "")}</div>` }, V(r.L_dc_h, "H"), V(r.L_1MHz_h, "H"), V(r.R_dc_ohm, "ohm"), V(r.H_peak_a_per_m, "A/m"), V(r.V_overshoot_v, "V"), r.L_1MHz_after_h ? V(r.L_1MHz_after_h, "H") : "—"] })), go, "PEEC tier 1"));
  const hasFem = (r) => (r.E_peak !== undefined && r.E_peak !== null ? 1 : 0);
  const cl = [...(T.clearance || [])].sort((a, b) => hasFem(b) - hasFem(a) || (b.E_peak ?? b.E_bound ?? 0) - (a.E_peak ?? a.E_bound ?? 0));
  cards.push(tableCard("Peak E per clearance", [{ t: "nets" }, { t: "layer" }, { t: "gap (mm)", num: 1 }, { t: "V", num: 1 }, { t: "V/gap", num: 1 }, { t: "E bound (tier 0)", num: 1 }, { t: "E peak (2D FEM)", num: 1 }, { t: "flag" }],
    cl.map((r) => ({ rid: r.result_id || r.screen_result_id, cells: [(r.nets || []).join(" | "), r.layer, mm(r.gap_m, 3), sig(r.voltage_v, 3), V(r.v_over_gap, "V/m"), V(r.E_bound, "V/m"), r.E_peak !== undefined && r.E_peak !== null ? V(r.E_peak, "V/m") : "—", r.flag ? { h: `<span class="flagcell">flagged</span>` } : ""] })), go, "sorted by field; FEM where flagged"));
  if ((T.ac_resistance || []).length) cards.push(tableCard("AC resistance", [{ t: "class" }, { t: "layer" }, { t: "f", num: 1 }, { t: "harmonic", num: 1 }, { t: "Rac/Rdc", num: 1 }, { t: "Rac", num: 1 }],
    T.ac_resistance.map((r) => ({ rid: r.result_id, cells: [r.class, r.layer, V(r.frequency_hz, "Hz"), String(r.harmonic), sig(r.Rac_Rdc, 4), r.R_ac_ohm_per_m ? V(r.R_ac_ohm_per_m, "ohm/m") : "—"] })), go));
  if ((T.differential_pairs || []).length) cards.push(tableCard("Differential pairs", [{ t: "pair" }, { t: "interface" }, { t: "layer" }, { t: "w/s (mm)" }, { t: "Zdiff tier 0", num: 1 }, { t: "Zdiff tier 1", num: 1 }, { t: "target", num: 1 }, { t: "coupled / critical (mm)", num: 1 }],
    T.differential_pairs.map((r) => ({ rid: r.result_id, cells: [r.pair, r.interface, r.layer, `${sig(r.width_mm, 3)} / ${sig(r.spacing_mm, 3)}`, V(r.Zdiff_tier0_ohm, "ohm"), V(r.Zdiff_tier1_ohm, "ohm"), V(r.target_ohm, "ohm"), `${sig(r.coupled_length_mm, 3)} / ${sig(r.critical_length_mm, 3)}`] })), go));
  // refinements: this run's and those of its refine child runs
  const expand = (r) => [r, ...((r.also || []).filter((x) => x.tier1 && x.tier2).map((x) => ({ loop: r.loop, region: r.region, quantity: x.quantity, tier1: x.tier1, tier2: x.tier2, difference_pct: x.difference_pct, run: r.run })))];
  const refs = [...(R.refinements || []).map((r) => ({ ...r, run: S.runId })), ...(S.childRefs || [])].flatMap(expand);
  cards.push(tableCard("Tier-1 vs tier-2 refinements", [{ t: "region / loop" }, { t: "quantity" }, { t: "tier 1", num: 1 }, { t: "tier 2", num: 1 }, { t: "difference", num: 1 }, { t: "run" }],
    refs.map((r) => ({ rid: r.run === S.runId ? r.tier2?.result_id : null, cells: [r.loop || (r.region?.bbox_m || []).map((v) => mm(v, 1)).join(", ") || r.spec || "", r.quantity, r.note ? { h: `<span class="small notrun">${esc(r.note)}</span>`, span: 2 } : V(r.tier1?.value, r.tier1?.unit, 4), r.note ? null : V(r.tier2?.value, r.tier2?.unit, 4), r.difference_pct !== undefined && r.difference_pct !== null ? `${r.difference_pct >= 0 ? "+" : ""}${sig(r.difference_pct, 3)} %` : "—", { h: `<a href="#" data-open="${esc(r.run)}">${esc(r.run === S.runId ? "this run" : r.run.split("__").pop())}</a>` }] })),
    go, (S.children || []).length ? `refine runs of this run: ${S.children.map((c) => `<a href="#" data-open="${esc(c.run_id)}">${esc(c.run_id.split("__").pop())} (${esc(c.status)})</a>`).join(", ")}` : "press refine on a finding or draw a region"));
  if (S.runDatasheets?.values?.length) {
    const base = `/api/runs/${encodeURIComponent(S.runId)}/pdf/`;
    cards.push(tableCard("Datasheet values used", [{ t: "part" }, { t: "parameter" }, { t: "value", num: 1 }, { t: "conf.", num: 1 }, { t: "status" }, { t: "source" }],
      S.runDatasheets.values.map((v) => ({ cells: [v.part, { h: `<span class="mono small">${esc(v.parameter)}</span>` }, fmt(v.value, v.unit, 4), sig(v.confidence, 2),
        v.status === "needs_review" ? { h: `<span class="flag-default">${esc(v.status)}</span>` } : v.status,
        { h: v.page ? `<a href="${base}${encodeURIComponent(v.file)}#page=${v.page}" target="_blank" title="${esc(v.text || "")}">${esc(v.file)} p.${v.page}</a>` : esc(v.method || "") }] })), null, "links open the PDF at the page"));
  }
  const as = R.assumptions || [];
  const ag = groupAssumptions(as);
  cards.push(tableCard("Assumptions, defaults and uncertain inputs", [{ t: "category" }, { t: "field" }, { t: "value" }, { t: "reason" }],
    ag.map((g) => ({ cells: [{ h: `<span class="flag-default">${esc(g.category || "")}</span>` }, { h: `<div class="fieldcell"><span class="mono small">${esc(g.base)}</span>${g.keys.length ? `<div class="muted small">${esc(g.keys.join(", "))}</div>` : ""}</div>` }, { h: `<div class="small valcell">${esc(g.values)}</div>` }, { h: `<div class="small desc">${esc(g.reason || "")}</div>` }] })), null, `${as.length} entries in ${ag.length} groups · never silently used`));
  const th = Object.entries(R.thresholds || {});
  cards.push(tableCard("Thresholds used", [{ t: "name" }, { t: "value", num: 1 }, { t: "source" }, { t: "description" }],
    th.map(([k, t]) => ({ cells: [{ h: `<span class="mono small">${esc(k)}</span>` }, V(t.value, t.unit), t.source || "", { h: `<span class="small muted">${esc(t.description || "")}</span>` }] }))));
  const acc = R.accuracy_limits;
  if (acc) {
    const rows = Array.isArray(acc) ? acc.map((a) => ({ cells: [String(a.tier ?? ""), a.physics || "", { h: `<span class="small">${esc(a.limit || a.note || JSON.stringify(a))}</span>` }] })) :
      Object.entries(acc).map(([k, v]) => ({ cells: [k, "", { h: `<span class="small">${esc(typeof v === "string" ? v : JSON.stringify(v))}</span>` }] }));
    cards.push(tableCard("Accuracy limits per tier", [{ t: "tier" }, { t: "physics" }, { t: "limit" }], rows));
  }
  host.innerHTML = cards.map((c) => c.html).join("");
  cards.forEach((c) => c.bind());
}

// |Z(f)| of the PDN (tables.pdn_impedance, J10) as a log-log SVG plot: the values are drawn, not computed.
// Lines: as built, after the re-simulated change, target (to the band limit), band limit, cavity modes; hover readout.
function pdnCard(z) {
  const f = z.frequency_hz || [], y = z.z_ohm || [], ya = z.z_after_ohm || [];
  if (f.length < 2) return { html: "", bind: () => {} };
  const id = "pdn" + Math.random().toString(36).slice(2, 8);
  const W = 1100, H = 330, L = 62, B = 34, T = 18, Rm = 14;
  const lx = (v) => Math.log10(v), fx0 = lx(f[0]), fx1 = lx(f[f.length - 1]);
  const pos = [...y, ...ya, z.target_ohm || 0].filter((v) => v > 0);
  let fy0 = Math.floor(lx(Math.min(...pos))), fy1 = Math.ceil(lx(Math.max(...pos)));
  if (fy1 - fy0 < 2) fy0 -= 1;
  const X = (v) => L + (lx(v) - fx0) / (fx1 - fx0 || 1) * (W - L - Rm), Y = (v) => T + (fy1 - lx(Math.max(v, 10 ** fy0))) / (fy1 - fy0 || 1) * (H - T - B);
  let grid = "";
  for (let d = Math.floor(fx0); d <= Math.ceil(fx1); d++) for (let m = 1; m < 10; m++) {
    const v = m * 10 ** d; if (v < f[0] || v > f[f.length - 1]) continue;
    grid += `<line x1="${X(v)}" y1="${T}" x2="${X(v)}" y2="${H - B}" class="${m === 1 ? "gl" : "gl2"}"/>` + (m === 1 ? `<text x="${X(v)}" y="${H - B + 14}" text-anchor="middle">${esc(fmt(v, "Hz", 1))}</text>` : "");
  }
  for (let d = fy0; d <= fy1; d++) grid += `<line x1="${L}" y1="${Y(10 ** d)}" x2="${W - Rm}" y2="${Y(10 ** d)}" class="gl"/><text x="${L - 6}" y="${Y(10 ** d) + 4}" text-anchor="end">${esc(fmt(10 ** d, "ohm", 1))}</text>`;
  const path = (ys) => f.map((v, i) => `${i ? "L" : "M"}${X(v).toFixed(1)},${Y(ys[i]).toFixed(1)}`).join("");
  const fb = z.band_max_hz && z.band_max_hz < f[f.length - 1] ? z.band_max_hz : null;
  const xb = fb ? X(fb) : W - Rm;
  const tgt = z.target_ohm ? `<line x1="${L}" y1="${Y(z.target_ohm)}" x2="${xb}" y2="${Y(z.target_ohm)}" class="tgt"/>${fb ? `<line x1="${xb}" y1="${Y(z.target_ohm)}" x2="${W - Rm}" y2="${Y(z.target_ohm)}" class="tgt faint"/>` : ""}<text x="${L + 6}" y="${Y(z.target_ohm) - 5}" class="tgt-l">target ${esc(fmt(z.target_ohm, "ohm", 3))}</text>` : "";
  const band = fb ? `<line x1="${xb}" y1="${T}" x2="${xb}" y2="${H - B}" class="band"/><text x="${xb + 4}" y="${H - B - 6}">band limit ${esc(fmt(fb, "Hz", 3))}</text>` : "";
  const modes = (z.cavity_modes_fem_hz || []).filter((v) => v >= f[0] && v <= f[f.length - 1]).map((v, i) => `<line x1="${X(v)}" y1="${T}" x2="${X(v)}" y2="${T + 8}" class="mode"><title>cavity mode ${i + 1}: ${esc(fmt(v, "Hz", 4))}</title></line>`).join("");
  const pk = (z.peaks || [])[0];
  const pkm = pk ? `<circle cx="${X(pk.f_hz)}" cy="${Y(pk.z_ohm)}" r="4.5" class="pk"><title>${esc(pk.kind || "peak")}: ${esc(fmt(pk.z_ohm, "ohm", 3))} at ${esc(fmt(pk.f_hz, "Hz", 3))}</title></circle>` : "";
  const after = ya.length === f.length ? `<path d="${path(ya)}" class="ln2"/>` : "";
  const ac = z.after_change;
  const caps = (z.decaps || []).map((c) => `<tr><td class="mono">${esc(c.ref)}</td><td>${esc(c.value)}</td><td class="small">${esc(c.package)}</td><td class="num">${esc(fmt(c.esr_ohm, "ohm", 3))}</td><td class="num">${esc(fmt(c.esl_total_h, "H", 3))}</td><td class="num">${esc(fmt(c.srf_hz, "Hz", 3))}</td><td class="small ${String(c.source).includes("default") ? "flag-default" : ""}">${esc(c.source)}</td></tr>`).join("");
  const port = z.port || {};
  const html = `<div class="card pdn-card" data-testid="pdn-plot" data-net="${esc(z.net || "")}"><h2>PDN impedance |Z(f)| · ${esc(z.net || "")} <span class="muted small">plane on ${esc(z.plane_layer || "")} over ${esc((z.reference_layers || []).join(", "))} · port ${esc(port.ref || "")}.${esc(port.pad || "")} · ${f.length} points · ${(z.decaps || []).length} capacitors${z.vrm ? " + VRM" : ""}</span></h2>
    <div class="pdn-legend small"><span class="lg ln">as built</span>${after ? `<span class="lg ln2">after: ${esc((ac?.action || "change").replace(/_/g, " "))}</span>` : ""}${z.target_ohm ? `<span class="lg tgt">target</span>` : ""}<span class="lg mode">cavity modes</span><span class="pdn-read mono" id="${id}-read">hover the plot</span></div>
    <svg class="plot pdnsvg" id="${id}" viewBox="0 0 ${W} ${H}" width="100%">${grid}${band}${tgt}${modes}${after}<path d="${path(y)}" class="ln"/>${pkm}<line id="${id}-cur" class="cur" x1="0" x2="0" y1="${T}" y2="${H - B}" visibility="hidden"/><text x="${(L + W) / 2}" y="${H - 4}" text-anchor="middle">frequency</text><rect x="${L}" y="${T}" width="${W - L - Rm}" height="${H - T - B}" fill="transparent" id="${id}-hit"/></svg>
    <div class="pdn-facts small">
      <div><b>max |Z| in band</b> <a href="#" data-rid="${esc(z.result_id || "")}">${esc(fmt(z.z_max_ohm, "ohm", 3))} at ${esc(fmt(z.f_at_max_hz, "Hz", 3))}</a>${ac ? ` → after <a href="#" data-rid="${esc(ac.result_id || "")}">${esc(fmt(ac.z_max_ohm, "ohm", 3))}</a>` : ""} · target ${esc(fmt(z.target_ohm, "ohm", 3))} <span class="muted">(${esc(z.target_basis || "")})</span></div>
      ${ac ? `<div><b>change</b> ${esc(ac.text)}</div>` : ""}
      <div><b>band limit</b> ${esc(fmt(z.band_max_hz, "Hz", 3))} <span class="muted">${esc(z.band_basis || "")}</span></div>
      <div><b>cavity modes</b> FEM ${(z.cavity_modes_fem_hz || []).slice(0, 5).map((v) => esc(fmt(v, "Hz", 3))).join(", ") || "—"} · rectangular approx. ${(z.cavity_modes_rect || []).slice(0, 3).map((m) => `f${m.m}${m.n} ${esc(fmt(m.f_hz, "Hz", 3))}`).join(", ")}</div>
      <div><b>plane</b> ${esc(sig((z.area_m2 || 0) * 1e6, 4))} mm², C ${esc(fmt(z.C_plane_f, "F", 3))} · ${(z.dielectric || []).map((d) => `${esc(d.layer)}: d ${mm(d.d_m, 3)} mm, εr ${sig(d.er, 3)}`).join("; ")}</div>
      ${z.vrm ? `<div><b>VRM</b> ${esc(z.vrm.stage)} at ${esc(z.vrm.at)}: R ${esc(fmt(z.vrm.R_ohm, "ohm", 3))}, L ${esc(fmt(z.vrm.L_h, "H", 3))} <span class="muted">(${esc(z.vrm.basis)})</span></div>` : `<div><b>VRM</b> <span class="muted">no regulator on the board drives this rail</span></div>`}
    </div>
    ${caps ? `<details><summary class="small">${(z.decaps || []).length} decoupling capacitors (ESR / ESL incl. mounting)${(z.decaps_not_modelled || []).length ? ` · ${(z.decaps_not_modelled || []).length} not modelled` : ""}</summary><div class="table-wrap"><table class="grid"><thead><tr><th>ref</th><th>value</th><th>package</th><th class="num">ESR</th><th class="num">ESL total</th><th class="num">series res.</th><th>model</th></tr></thead><tbody>${caps}</tbody></table></div>${(z.decaps_not_modelled || []).map((c) => `<div class="small muted">${esc(c.ref)} (${esc(c.value)}): ${esc(c.reason)}</div>`).join("")}</details>` : ""}
  </div>`;
  const bind = () => {
    const svg = document.getElementById(id); if (!svg) return;
    const read = document.getElementById(id + "-read"), cur = document.getElementById(id + "-cur");
    svg.addEventListener("mousemove", (ev) => {
      const r = svg.getBoundingClientRect(), sx = (ev.clientX - r.left) * W / r.width;
      if (sx < L || sx > W - Rm) { cur.setAttribute("visibility", "hidden"); return; }
      const lf = fx0 + (sx - L) / (W - L - Rm) * (fx1 - fx0);
      let k = 0, best = 1e9; f.forEach((v, i) => { const d = Math.abs(lx(v) - lf); if (d < best) { best = d; k = i; } });
      cur.setAttribute("x1", X(f[k])); cur.setAttribute("x2", X(f[k])); cur.setAttribute("visibility", "visible");
      read.textContent = `${fmt(f[k], "Hz", 4)}  |Z| ${fmt(y[k], "ohm", 4)}` + (ya.length ? `  after ${fmt(ya[k], "ohm", 4)}` : "") + (z.target_ohm ? `  (${sig(y[k] / z.target_ohm, 3)}× target)` : "");
    });
    svg.addEventListener("mouseleave", () => { cur.setAttribute("visibility", "hidden"); read.textContent = "hover the plot"; });
    svg.closest(".card").querySelectorAll("a[data-rid]").forEach((a) => a.addEventListener("click", (ev) => { ev.preventDefault(); if (a.dataset.rid) renderResultProvenance(a.dataset.rid); }));
  };
  return { html, bind };
}

// ------------------------------------------------------------------------------------------------ runs tab
async function loadRuns() {
  let d;
  try { d = await api("/api/runs"); } catch (e) { toast(e.message, true); return; }
  $("#runs-dir").textContent = d.runs_dir;
  const rows = d.runs.map((r) => `<tr class="click ${r.run_id === S.runId ? "sel" : ""}" data-testid="run-row" data-run-id="${esc(r.run_id)}">
    <td title="compare: tick two finished runs">${r.status === "done" ? `<input type="checkbox" class="cmp-pick" data-testid="compare-pick" data-run-id="${esc(r.run_id)}" ${S.cmpPick.includes(r.run_id) ? "checked" : ""}>` : ""}</td><td><b>${esc(r.board || "")}</b>${r.parent ? ` <span class="tag">refine of ${esc(r.parent)}</span>` : ""}</td><td class="mono small">${esc(r.run_id)}</td><td>${esc(when(r.created))}</td>
    <td>${esc(r.profile || "")}</td><td class="small">${esc((r.analyses || []).join(", "))}${(r.refine || []).length ? ` · refine ${esc(r.refine.join(" "))}` : ""}</td>
    <td><span class="status ${esc(r.status)}">${esc(r.status)}</span>${r.current_step && r.status === "running" ? ` <span class="muted small">${esc(r.current_step)}</span>` : ""}</td>
    <td class="num">${esc(dur(r.wall_time_s))}</td><td class="num">${r.n_findings ?? "—"}</td>
    <td class="small">${r.size_mm?.length ? `${r.n_copper_layers ?? "?"} layers · ${r.size_mm[0]} × ${r.size_mm[1]} mm` : ""}</td>
    <td class="err">${esc((r.error || "").slice(0, 200))}</td></tr>`);
  $("#runs-table").innerHTML = `<thead><tr><th title="compare">⇄</th><th>board</th><th>run</th><th>date</th><th>profile</th><th>analyses</th><th>status</th><th class="num">run time</th><th class="num">findings</th><th>board size</th><th></th></tr></thead><tbody>${rows.join("") || `<tr><td colspan="11" class="muted">No runs in ${esc(d.runs_dir)} yet.</td></tr>`}</tbody>`;
  S.cmpPick = S.cmpPick.filter((id) => d.runs.some((r) => r.run_id === id && r.status === "done"));
  updateCmpPick();
  $$("#runs-table input.cmp-pick").forEach((cb) => {
    cb.addEventListener("click", (ev) => ev.stopPropagation());
    cb.addEventListener("change", () => {
      const id = cb.dataset.runId;
      S.cmpPick = S.cmpPick.filter((x) => x !== id);
      if (cb.checked) S.cmpPick.push(id);
      while (S.cmpPick.length > 2) {
        const drop = S.cmpPick.shift();
        const o = $$("#runs-table input.cmp-pick").find((x) => x.dataset.runId === drop);
        if (o) o.checked = false;
      }
      updateCmpPick();
    });
  });
  $$("#runs-table tr[data-run-id]").forEach((tr) => tr.addEventListener("click", async () => {
    const r = d.runs.find((x) => x.run_id === tr.dataset.runId);
    if (r && ["running", "queued"].includes(r.status)) { switchTab("upload"); watchRun(r.run_id); return; }
    await openRun(tr.dataset.runId);
    switchTab("board");
  }));
}
$("#runs-refresh").addEventListener("click", loadRuns);
function updateCmpPick() {
  const n = S.cmpPick.length;
  $("#runs-compare").disabled = n !== 2;
  $("#runs-cmp-hint").textContent = n === 2 ? `A = ${S.cmpPick[0]} → B = ${S.cmpPick[1]}` : `tick two finished runs to compare them (${n}/2; A = the first ticked)`;
}
$("#runs-compare").addEventListener("click", () => { if (S.cmpPick.length === 2) cmp?.open(S.cmpPick[0], S.cmpPick[1]); });

// ------------------------------------------------------------------------------------------------ compare (J11)
let cmp = null;
try { cmp = initCompare({ switchTab, toast, currentRun: () => S.runId }); } catch (e) { console.warn("compare view unavailable:", e); }
setInterval(() => { if (S.tab === "runs" && !document.hidden && $$("#runs-table .status.running, #runs-table .status.queued").length) loadRuns(); }, 3000);
window.addEventListener("hashchange", () => {
  const m = location.hash.match(/run=([^&]+)/);
  if (m && decodeURIComponent(m[1]) !== S.runId) openRun(decodeURIComponent(m[1]));
});

// ------------------------------------------------------------------------------------------------ verification
async function loadVerification() {
  let d;
  try { d = await api("/api/verification"); } catch (e) { toast(e.message, true); return; }
  $("#ver-source").textContent = d.source;
  const m = d.machine || {};
  const sm = d.summary || {};
  $("#ver-meta").innerHTML = `profile <b>${esc(d.profile || "")}</b> · ${esc(when(d.created))} · ${esc(m.cpu || "")} ${m.cores ? `(${m.cores} cores)` : ""} ${m.ram_gb ? `${sig(m.ram_gb, 3)} GB` : ""} · ${esc(m.os || "")} · pcb-em-sim ${esc(d.tool_version || "")}${d.wall_time_s ? ` · ${dur(d.wall_time_s)}` : ""}<br>
    <span class="status-chip PASS">${sm.passed ?? d.rows.filter((r) => r.status === "PASS").length} PASS</span> <span class="status-chip FAIL">${sm.failed ?? d.rows.filter((r) => r.status === "FAIL").length} FAIL</span> <span class="status-chip SELF-REF">${sm.self_ref ?? d.rows.filter((r) => r.status === "SELF-REF").length} SELF-REF</span>
    <span class="small">SELF-REF rows compare the tool with its own converged (Richardson) value; they are not validated until COMSOL/Maxwell references exist.</span>`;
  const rows = d.rows.map((r) => {
    const sref = r.status === "SELF-REF";
    const st = `<span class="status-chip ${esc(r.status)}">${esc(r.status)}</span>${sref ? ` <span class="small ${r.self_ref_ok ? "okcell" : "flagcell"}">${r.self_ref_ok ? "converged" : "NOT CONVERGED"}</span>` : ""}`;
    return `<tr title="${esc(r.provenance?.method || "")} · ${esc(r.provenance?.solver || "")}"><td class="mono">${esc(r.benchmark)}</td><td class="mono">${esc(r.quantity)}</td>
      <td class="num" title="${esc(String(r.tool_value))} ${esc(r.unit || "")}">${esc(fmt(r.tool_value, r.unit || "", 5))}</td><td class="num">${r.reference_value === null || r.reference_value === undefined ? "—" : esc(fmt(r.reference_value, r.unit || "", 5))}</td>
      <td class="num">${r.error_pct === null || r.error_pct === undefined ? "—" : (r.error_pct >= 0 ? "+" : "") + sig(r.error_pct, 2)}</td><td class="num">${esc(sig(r.tolerance_pct, 2))}${r.tolerance_source === "tool" ? "†" : ""}</td>
      <td class="stc">${st}</td><td class="num">${r.peak_location_error_mm === null || r.peak_location_error_mm === undefined ? "" : sig(r.peak_location_error_mm, 2)}</td><td class="small muted refsrc" title="${esc(r.reference_source || "")}"><span class="clamp">${esc(r.reference_source || "")}</span></td></tr>`;
  });
  $("#verification-table").innerHTML = `<thead><tr><th>case</th><th>quantity</th><th class="num">tool</th><th class="num">reference</th><th class="num">error %</th><th class="num">tol. %</th><th>status</th><th class="num">peak loc. (mm)</th><th>reference source</th></tr></thead><tbody>${rows.join("")}</tbody>`;
  const ids = [...new Set(d.rows.map((r) => r.benchmark))];
  const sel = $("#export-bench");
  if (!sel.options.length) sel.innerHTML = `<option value="all">all benchmarks</option>` + ids.map((i) => `<option>${esc(i)}</option>`).join("");
  benchUi(d.running);
}
function benchUi(b) {
  const running = b && b.running;
  $("#run-benchmarks").disabled = !!running;
  $("#bench-cancel").hidden = !running;
  $("#bench-log").hidden = !b;
  if (b) {
    $("#bench-log").textContent = (b.log || []).join("\n");
    $("#bench-log").scrollTop = 1e9;
    $("#bench-msg").textContent = running ? `${b.profile} benchmarks running · ${dur(b.elapsed_s)}` : `${b.profile} run finished (exit ${b.exit_code})`;
  }
  if (running) { clearTimeout(S.benchTimer); S.benchTimer = setTimeout(async () => { try { const d = await api("/api/benchmarks/status"); if (d.status && !d.status.running) loadVerification(); else benchUi(d.status); } catch (e) { /* retry */ } }, 2000); }
}
$("#run-benchmarks").addEventListener("click", async () => {
  try { const d = await post("/api/benchmarks", { profile: $("#bench-profile").value }); benchUi(d.status); } catch (e) { toast(e.message, true); }
});
$("#bench-cancel").addEventListener("click", () => post("/api/benchmarks/cancel"));
$("#refs-input").addEventListener("change", async (e) => {
  const files = [...e.target.files]; e.target.value = "";
  if (!files.length) return;
  const bad = files.filter((f) => ![".csv", ".txt"].includes(extOf(f.name)));
  const err = $("#verify-error");
  if (bad.length) { err.textContent = bad.map((f) => `${f.name}: unsupported reference file type - use .csv or COMSOL .txt exports`).join("\n"); err.hidden = false; return; }
  err.hidden = true;
  const fd = new FormData(); files.forEach((f) => fd.append("files", f, f.name));
  $("#verify-busy").hidden = false;
  try {
    const d = await api("/api/verify", { method: "POST", body: fd });
    const v = d.verify;
    if (!v) { $("#verify-out").innerHTML = `<pre class="log short">${esc(d.text)}</pre>`; return; }
    const sm = v.summary || {};
    $("#verify-out").innerHTML = `<div class="small" style="margin:8px 0"><span class="status-chip PASS">${sm.passed ?? 0} passed</span> <span class="status-chip FAIL">${sm.failed ?? 0} failed</span> · exit code ${d.exit_code}${v.nothing_compared_reason ? ` · ${esc(v.nothing_compared_reason)}` : ""}</div>
      <div class="table-wrap"><table class="grid"><thead><tr><th>case</th><th>quantity</th><th class="num">tool</th><th class="num">reference</th><th class="num">error %</th><th class="num">tol. %</th><th>status</th></tr></thead><tbody>
      ${(v.rows || []).map((r) => `<tr title="${esc(r.reference_file || r.reference_source || "")}"><td class="mono">${esc(r.benchmark)}</td><td class="mono">${esc(r.quantity)}</td><td class="num">${esc(fmt(r.tool_value, r.unit || "", 5))}</td><td class="num">${esc(fmt(r.reference_value, r.unit || "", 5))}</td><td class="num">${r.error_pct === null || r.error_pct === undefined ? "—" : sig(r.error_pct, 3)}</td><td class="num">${esc(sig(r.tolerance_pct, 2))}</td><td><span class="status-chip ${esc(r.status)}">${esc(r.status)}</span></td></tr>`).join("")}
      </tbody></table></div>${(v.errors || []).length ? `<div class="error">${v.errors.map(esc).join("\n")}</div>` : ""}<details><summary>verify output</summary><pre class="log">${esc(d.text)}</pre></details>`;
  } catch (e2) { err.textContent = e2.message; err.hidden = false; } finally { $("#verify-busy").hidden = true; }
});
$("#export-btn").addEventListener("click", async () => {
  const btn = $("#export-btn"); btn.disabled = true; $("#export-msg").textContent = "writing scripts…";
  try { const d = await post("/api/export-reference", { benchmark: $("#export-bench").value }); download(d.url); $("#export-msg").textContent = `${d.files.length} files`; }
  catch (e) { $("#export-msg").textContent = ""; toast(e.message, true, 8000); } finally { btn.disabled = false; }
});

// ------------------------------------------------------------------------------------------------ keyboard
document.addEventListener("keydown", (e) => {
  const tag = (e.target.tagName || "").toLowerCase();
  if (["input", "select", "textarea"].includes(tag) || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === "?") { $("#help").hidden = !$("#help").hidden; return; }
  if (e.key === "Escape") {
    $("#help").hidden = true; setRegionMode(false); setHighlight([]); board?.setSelected(null); board?.setSuggestion([]); S.selectedFinding = null;
    $$("#findings-list .finding").forEach((el) => el.classList.remove("sel")); return;
  }
  if (S.tab !== "board") return;
  if (e.key === "f") board?.fit();
  else if (e.key === "l") $("#left-panel").classList.toggle("collapsed");
  else if (e.key === "/") { e.preventDefault(); $("#left-panel").classList.remove("collapsed"); netInput.focus(); netInput.select(); }
  else if (e.key === "r") setRegionMode(!regionMode);
  else if (/^[1-9]$/.test(e.key) && board?.layers[+e.key - 1]) {
    const i = +e.key - 1, t = $$("[data-testid=layer-toggle]")[i];
    t.checked = !t.checked; board.setLayerVisible(i, t.checked);
  } else if (e.key === "n" || e.key === "p") {
    const vis = $$("#findings-list .finding").filter((el) => !el.hidden);
    if (!vis.length) return;
    let i = vis.findIndex((el) => el.dataset.findingId === S.selectedFinding);
    i = e.key === "n" ? Math.min(vis.length - 1, i + 1) : Math.max(0, i - 1);
    vis[i].click(); vis[i].scrollIntoView({ block: "nearest" });
  } else if (e.key === "m") {
    const opts = $$("#field-select option").map((o) => o.value);
    const i = opts.indexOf($("#field-select").value);
    showField(opts[(i + 1) % opts.length]);
  }
});
$("#help-btn").addEventListener("click", () => { $("#help").hidden = false; });
$("#help-close").addEventListener("click", () => { $("#help").hidden = true; });

// ------------------------------------------------------------------------------------------------ start
(async function init() {
  try { S.info = await api("/api/info"); $("#version").textContent = "v" + S.info.version; } catch (e) { /* offline server? */ }
  loadRuns();          // the runs list is ready before the first click on the Runs tab
  await initConfig();
  const m = location.hash.match(/run=([^&]+)/);
  if (m) { try { await openRun(decodeURIComponent(m[1])); } catch (e) { /* run gone */ } }
  const cq = new URLSearchParams(location.search).get("compare");
  if (cq && cmp) {
    const [ca, cb] = cq.split(",").map((x) => x.trim());
    if (ca && cb) await cmp.open(ca, cb);
    else { switchTab("compare"); toast("?compare= needs two run ids: ?compare=RUN_A,RUN_B", true); }
  }
})();
