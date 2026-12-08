// Compare view (J11): two runs side by side. Everything shown comes from compare.json, written by the engine
// (`pcb-em-sim compare`, run on demand by GET /api/compare), and from the two runs' own map files; the UI only formats.
// Three synced board views: run A, run B (one shared colour scale) and B - A (diverging) or the relative difference.
import { BoardView, mapRange } from "./board.js";
import { COLORMAPS } from "./colormaps.js";
import { fmt, tick, displayUnit, prettyUnit, sig, mm, esc, when } from "./format.js";
import { kv, provTable } from "./provenance.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const QTY = { J: "|J|", V_drop: "IR drop", H: "|H|", E: "|E|", T: "ΔT" };
const QTY_CMAP = { V_drop: "cividis" };
const STATUS_LABEL = { removed: "resolved", added: "new", changed: "changed", unchanged: "unchanged" };
const FINDING_FOR_MAP = { J_max: "J", ir_drop: "V_drop", T_rise: "T", H_peak: "H", loop_L: "H", E_peak: "E" };

async function api(path) {
  const r = await fetch(path);
  const ct = r.headers.get("content-type") || "";
  if (!ct.includes("json")) throw new Error(`${path}: unexpected response (${r.status})`);
  const d = await r.json();
  if (d && d.ok === false) throw new Error(d.error || "request failed");
  return d;
}
// engine titles use ASCII units ("A/mm^2"); show them with superscripts
const pretty = (t) => String(t ?? "").replace(/\^2/g, "²").replace(/\^3/g, "³");
const pct = (d) => (d === null || d === undefined ? "—" : `${d >= 0 ? "+" : ""}${sig(d, 3)} %`);
const cells = (n) => `${n} ${n === 1 ? "cell" : "cells"}`;
const cls = (better) => (better === true ? "better" : better === false ? "worse" : "");

export function initCompare({ switchTab, toast, currentRun = () => null }) {
  const C = { a: null, b: null, doc: null, views: [], maps: new Map(), sel: null, rel: false, syncing: false, loadToken: 0 };
  const view = $("#compare-view");

  // ------------------------------------------------------------------ board views (synced pan / zoom)
  const panels = ["a", "b", "d"].map((k) => $(`#cmp-panel-${k}`));
  try {
    C.views = panels.map((p, i) => new BoardView($(".cmp-board", p), $("canvas.gl", p), $("canvas.ov", p), {
      onView: () => sync(i), onHover: hover, onClick: (ev) => { if (ev.marker) selectFindingById(ev.marker.id); },
    }));
    C.views.forEach((v) => { v.opts.courtyards = false; v.opts.refs = true; });
  } catch (e) {
    $("#cmp-msg").textContent = "This browser has no WebGL: " + e.message;
  }
  function sync(i) {
    if (C.syncing || !C.views[i]?.scene) return;
    C.syncing = true;
    const v = C.views[i].view;
    C.views.forEach((o, j) => { if (j !== i && o.scene) { o._anim = null; o.view = { ...v }; o._publish(); o.render(); } });
    C.syncing = false;
    $("#cmp-zoom").textContent = `${sig(v.zoom, 3)} px/mm`;
  }
  // hover: the same board point in all three panels (cursor marker + a readout box in each), values straight from
  // the map files (A, B, the engine's B − A and relative difference); nothing is computed here
  function hover(x, y) {
    const m = current();
    const parts = [`x ${x.toFixed(2)}  y ${y.toFixed(2)} mm`];
    let va = null, vb = null, vd = null, vr = null;
    if (m) {
      [va, vb] = [C.views[0].mapValueAt(x, y), C.views[1].mapValueAt(x, y)];
      vd = valueAt(C.diffMap, x, y);
      vr = valueAt(C.relMap, x, y);
      const u = m.unit;
      if (va !== null || vb !== null) parts.push(`A ${fmt(va, u, 4)}`, `B ${fmt(vb, u, 4)}`);
      if (vd !== null) parts.push(`B−A ${fmt(vd, u, 4)}`);
      if (vr !== null) parts.push(`(B−A)/|A| ${pct(vr)}`);
    }
    const p = C.views[0]?.padAt(x, y);
    if (p) parts.push(`${p.ref}.${p.pad}${p.net ? " · " + p.net : ""}`);
    $("#cmp-hover").textContent = parts.join("   ");
    const u = m?.unit;
    const box = [
      m ? `A ${fmt(va, u, 4)}` : "",
      m ? `B ${fmt(vb, u, 4)}` : "",
      m ? `B−A ${fmt(vd, u, 4)}${vr !== null ? ` · ${pct(vr)}` : ""}` : "",
    ];
    C.views.forEach((v, i) => {
      const tip = $(".cmp-tip", panels[i]), dot = $(".cmp-dot", panels[i]);
      if (!v.scene || !tip) return;
      const [sx, sy] = v.toScreen(x, y);
      dot.hidden = i === C.hoverPanel; dot.style.left = `${sx}px`; dot.style.top = `${sy}px`;
      tip.hidden = false;
      tip.innerHTML = `<b>${esc(box[i] || "")}</b><span>x ${x.toFixed(2)} · y ${y.toFixed(2)} mm</span>`;
      // keep the box clear of the cursor: top-left by default, top-right when the point is in that corner
      tip.classList.toggle("right", sx < 230 && sy < 60);
    });
  }
  panels.forEach((p, i) => {
    const b = $(".cmp-board", p);
    b.insertAdjacentHTML("beforeend", '<div class="cmp-dot" hidden></div><div class="cmp-tip" data-testid="compare-hover-readout" hidden></div>');
    b.addEventListener("mouseenter", () => { C.hoverPanel = i; });
  });
  function valueAt(m, xmm, ymm) {
    if (!m) return null;
    const i = Math.round((xmm / 1e3 - m.x0) / m.dx), j = Math.round((ymm / 1e3 - m.y0) / m.dy);
    if (i < 0 || j < 0 || i >= m.nx || j >= m.ny) return null;
    const v = m.values[j][i];
    return v === null || v === undefined ? null : v;
  }
  panels.forEach((p) => $(".cmp-board", p).addEventListener("mouseleave", () => {
    $$(".cmp-tip, .cmp-dot", view).forEach((e) => { e.hidden = true; });
  }));

  // ------------------------------------------------------------------ run pickers
  async function fillPickers() {
    let d;
    try { d = await api("/api/runs"); } catch (e) { return; }
    const done = d.runs.filter((r) => r.status === "done");
    const opt = (r, cur) => `<option value="${esc(r.run_id)}" ${r.run_id === cur ? "selected" : ""}>${esc(r.run_id)} · ${esc(r.board || "")} · ${esc(r.profile || "")} · ${esc(when(r.created))}</option>`;
    for (const [id, cur] of [["#cmp-a", C.a], ["#cmp-b", C.b]]) {
      $(id).innerHTML = `<option value="">— choose a finished run —</option>` + done.map((r) => opt(r, cur)).join("");
      if (cur && !done.some((r) => r.run_id === cur)) $(id).insertAdjacentHTML("beforeend", `<option value="${esc(cur)}" selected>${esc(cur)}</option>`);
    }
  }
  $("#cmp-go").addEventListener("click", () => { const a = $("#cmp-a").value, b = $("#cmp-b").value; if (a && b) open(a, b); else toast("choose run A and run B", true); });
  $("#cmp-swap").addEventListener("click", () => { const a = $("#cmp-a").value; $("#cmp-a").value = $("#cmp-b").value; $("#cmp-b").value = a; if ($("#cmp-a").value && $("#cmp-b").value) open($("#cmp-a").value, $("#cmp-b").value); });
  $("#cmp-refresh").addEventListener("click", () => { if (C.a && C.b) open(C.a, C.b, true); });

  // ------------------------------------------------------------------ open a comparison
  async function open(a, b, refresh = false) {
    const token = ++C.loadToken;
    C.a = a; C.b = b;
    switchTab("compare");
    await fillPickers();
    history.replaceState(null, "", `?compare=${encodeURIComponent(a)},${encodeURIComponent(b)}${location.hash}`);
    $("#cmp-busy").hidden = false; $("#cmp-error").hidden = true; $("#cmp-empty").hidden = true;
    $("#cmp-busy-text").textContent = `Comparing ${a} → ${b} (pcb-em-sim compare)…`;
    try {
      const d = await api(`/api/compare?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}${refresh ? "&refresh=1" : ""}`);
      if (token !== C.loadToken) return;
      C.doc = d.compare; C.mapBase = d.map_base; C.maps.clear(); C.sel = null;
      $("#cmp-html").href = d.html_url; $("#cmp-html").hidden = false;
      $("#cmp-html-dl").href = d.html_url + "?download=1"; $("#cmp-html-dl").hidden = false;
      C.res = null; C.provToken = (C.provToken || 0) + 1;
      $("#cmp-prov-body").className = "muted small"; $("#cmp-prov-body").textContent = "Nothing selected."; $("#cmp-prov").classList.remove("on");
      renderSummary(); renderFindings(); renderResults(); buildMapControls();
      view.hidden = false;                     // visible before the canvases size themselves
      await loadScenes(token);
      if (token !== C.loadToken) return;
      await showMap();
      requestAnimationFrame(() => { C.views.forEach((v) => v._resize()); C.views[0]?.fit(false); sync(0); });
    } catch (e) {
      if (token !== C.loadToken) return;
      $("#cmp-error").textContent = `Could not compare ${a} → ${b}: ${e.message}`; $("#cmp-error").hidden = false;
      view.hidden = true;
    } finally { if (token === C.loadToken) $("#cmp-busy").hidden = true; }
  }

  async function loadScenes(token) {
    if (!C.views.length) return;
    const get = async (id) => { const r = await fetch(`/api/runs/${encodeURIComponent(id)}/scene`); if ((r.headers.get("content-type") || "").includes("json")) throw new Error(`run ${id} has no board geometry`); return r.arrayBuffer(); };
    const bufA = await get(C.a);
    const bufB = C.doc.same_board ? bufA : await get(C.b);
    if (token !== C.loadToken) return;
    C.views[0].setScene(bufA); C.views[1].setScene(bufB); C.views[2].setScene(bufA);
    const fa = [], fb = [];
    for (const st of ["removed", "added", "changed", "unchanged"]) for (const f of C.doc.findings_diff[st]) {
      if (f.a?.location?.x_m != null) fa.push({ id: f.a.id, x: f.a.location.x_m * 1e3, y: f.a.location.y_m * 1e3, rank: f.a.rank, sev: f.a.severity });
      if (f.b?.location?.x_m != null) fb.push({ id: f.b.id, x: f.b.location.x_m * 1e3, y: f.b.location.y_m * 1e3, rank: f.b.rank, sev: f.b.severity });
    }
    C.views[0].setMarkers(fa); C.views[1].setMarkers(fb);
  }

  // ------------------------------------------------------------------ summary + input diffs
  function renderSummary() {
    const d = C.doc, s = d.summary, f = s.findings;
    const A = d.run_a, B = d.run_b;
    const runLine = (k, r) => `<div class="cmp-run"><span class="cmp-ab">${k}</span><span class="mono">${esc(r.run_id)}</span><span class="cmp-meta small">${esc(r.board || "")} · ${esc(r.profile || "")} · ${esc((r.analyses || []).join(", "))} · ${esc(when(r.created))} · ${r.n_findings} findings</span></div>`;
    const inputs = (d.input_diffs || []).map((x) => {
      const v = (y) => (typeof y === "number" ? (x.unit === "m" && Math.abs(y) < 1e-4 ? `${sig(y * 1e6, 3)} µm` : fmt(y, x.unit || "", 3)) : esc(typeof y === "string" && y.includes("/") ? y.split("/").pop() : String(y ?? "—")));
      return `<span class="chip cmp-in" title="${esc(x.category)}${x.source_a ? ` · source ${esc(x.source_a)} → ${esc(x.source_b)}` : ""}"><b>${esc(x.field)}</b> ${v(x.a)} → ${v(x.b)}</span>`;
    }).join("") || `<span class="muted small">no input differences: the deltas are numerical only</span>`;
    $("#cmp-summary").innerHTML = `${runLine("A", A)}${runLine("B", B)}
      <details class="cmp-indet" open><summary class="label">What changed in the inputs (${(d.input_diffs || []).length})</summary><div class="chips cmp-inputs">${inputs}</div></details>
      <div class="cmp-tiles">${["removed", "added", "changed", "unchanged"].map((k) => `<span class="cmp-st ${k}">${STATUS_LABEL[k]} <b>${f[k]}</b></span>`).join("")}
        <span class="muted small">findings ${s.n_findings_a} → ${s.n_findings_b} · ${s.n_result_diffs} result deltas · ${s.n_map_diffs} map differences</span></div>
      <ul class="cmp-headline">${(s.headline || []).slice(1).map((h) => `<li>${esc(pretty(h))}</li>`).join("")}</ul>
      ${(d.notes || []).map((n) => `<div class="cmp-note">${esc(n)}</div>`).join("")}`;
  }

  // ------------------------------------------------------------------ findings diff
  function allFindings() {
    const out = [];
    for (const st of ["removed", "added", "changed", "unchanged"]) for (const f of C.doc.findings_diff[st]) out.push(f);
    return out;
  }
  function renderFindings() {
    const rows = allFindings().map((f, i) => {
      const a = f.a, b = f.b, u = f.unit;
      const va = a ? a.value : f.a_result?.value, vb = b ? b.value : f.b_result?.value;
      const side = b || a;
      const sev = `${a ? `<span class="sev ${esc(a.severity)}">${esc(a.severity)}</span>` : "—"} → ${b ? `<span class="sev ${esc(b.severity)}">${esc(b.severity)}</span>` : "—"}`;
      return `<tr class="click" data-k="${i}" data-testid="compare-finding" data-status="${esc(f.status)}">
        <td><span class="cmp-st ${esc(f.status)}">${STATUS_LABEL[f.status]}</span></td>
        <td class="cmp-title"><div class="clamp2">${esc(pretty(side.title || ""))}</div><div class="muted small">${esc(f.physics)} · ${esc((f.nets || []).join(", "))} · ${esc(side.location?.layer || "")}</div></td>
        <td class="sevcell">${sev}</td><td class="num${a ? "" : " muted"}" ${a ? "" : 'title="below the threshold in run A (no finding)"'}>${esc(fmt(va, u))}</td>
        <td class="num${b ? "" : " muted"}" ${b ? "" : 'title="below the threshold in run B (no finding)"'}>${esc(fmt(vb, u))}</td><td class="num ${cls(f.better)}">${pct(f.delta_pct)}</td></tr>`;
    });
    $("#cmp-findings").innerHTML = `<thead><tr><th>status</th><th>finding (B wording; A if resolved)</th><th>severity A → B</th><th class="num">A</th><th class="num">B</th><th class="num">Δ</th></tr></thead>
      <tbody>${rows.join("") || `<tr><td colspan="6" class="muted">Neither run has findings.</td></tr>`}</tbody>`;
    const fs = allFindings();
    $$("#cmp-findings tr[data-k]").forEach((tr) => tr.addEventListener("click", () => selectFinding(fs[+tr.dataset.k], tr)));
  }
  function selectFindingById(id) {
    const fs = allFindings();
    const k = fs.findIndex((f) => f.a?.id === id || f.b?.id === id);
    if (k >= 0) selectFinding(fs[k], $(`#cmp-findings tr[data-k="${k}"]`));
  }
  function flyTo(loc, nets, bboxM) {
    if (!loc || loc.x_m == null) return;
    const bb = bboxM || loc.bbox_m;
    const v0 = C.views[0];
    const sel = { x: loc.x_m * 1e3, y: loc.y_m * 1e3, bbox: bb ? bb.map((q) => q * 1e3) : null };
    C.views.forEach((v) => { v.setSelected(sel); v.setHighlightNets(nets || [], loc.layer || null); });
    const span = bb ? Math.max((bb[2] - bb[0]) * 1e3, (bb[3] - bb[1]) * 1e3, 8) : 10;
    const zoom = Math.min(v0.cssW, v0.cssH) / (span * 2.2);
    v0.flyTo(sel.x, sel.y, zoom);
  }
  async function selectFinding(f, tr) {
    $$("#cmp-findings tr.sel, #cmp-results tr.sel").forEach((x) => x.classList.remove("sel"));
    tr?.classList.add("sel");
    showProvenance({ kind: "finding", f });
    const side = f.b || f.a;
    const q = FINDING_FOR_MAP[f.quantity];
    const layer = side.location?.layer;
    if (q && layer && C.doc.map_diffs.some((m) => m.quantity === q && m.layer === layer)) {
      $("#cmp-qty").value = q; fillLayers(); $("#cmp-layer").value = layer; await showMap();
    }
    flyTo(side.location, f.nets);
  }

  // ------------------------------------------------------------------ provenance of both runs
  // the full results.json entries (tier, method, solver + version, mesh, DOFs, frequency, boundary conditions,
  // convergence, entities) of A and B side by side; fetched once per comparison, formatted only
  async function runResults() {
    const key = `${C.a}|${C.b}`;
    if (C.res?.key === key) return C.res;
    const get = async (id) => {
      const r = await fetch(`/api/runs/${encodeURIComponent(id)}/results`); const d = await r.json();
      if (d && d.ok === false) throw new Error(d.error);
      return new Map((d.results || []).map((x) => [x.id, x]));
    };
    const [a, b] = await Promise.all([get(C.a), get(C.b)]);
    C.res = { key, a, b };
    return C.res;
  }
  function provSide(k, run, rid, r, extra) {
    const head = `<div class="cmp-prov-h"><span class="cmp-ab">${k}</span><span class="mono">${esc(run)}</span></div>`;
    if (!rid) return `<div class="cmp-prov-col" data-side="${k}">${head}${extra || ""}<div class="muted small">no counterpart result in run ${k}</div></div>`;
    if (!r) return `<div class="cmp-prov-col" data-side="${k}">${head}${extra || ""}<div class="muted small">result ${esc(rid)} not in run ${k}'s results.json</div></div>`;
    const loc = r.location || {};
    return `<div class="cmp-prov-col" data-side="${k}" data-result-id="${esc(r.id)}">${head}${extra || ""}
      <div><span class="big">${esc(fmt(r.value, r.unit, 4))}</span> <span class="muted small">${esc(r.quantity || "")}</span></div>
      ${kv([["Result", `<span class="mono">${esc(r.id)}</span>`],
        ["Location", loc.x_m !== undefined && loc.x_m !== null ? `${mm(loc.x_m)}, ${mm(loc.y_m)} mm · ${esc(loc.layer || "")}` : "—"],
        ["Nets", esc((r.nets || []).join(", ") || "—")], r.scenario ? ["Scenario", esc(r.scenario)] : null])}
      <div class="sect">Provenance</div>${provTable(r.provenance ? { tier: r.tier, ...r.provenance } : null)}</div>`;
  }
  function findingExtra(s) {
    if (!s) return `<div class="muted small" style="margin-bottom:4px">no finding (below the threshold)</div>`;
    return `<div class="small" style="margin-bottom:4px"><span class="sev ${esc(s.severity)}">${esc(s.severity)}</span> #${esc(String(s.rank ?? ""))} ${esc(pretty(s.title || ""))}${s.threshold ? ` <span class="muted">· threshold ${esc(s.threshold.name || "")} = ${esc(fmt(s.threshold.value, s.threshold.unit))}</span>` : ""}</div>
      ${s.suggestion_text ? `<div class="sugg small"><b>${esc((s.suggestion_action || "suggestion").replace(/_/g, " "))}:</b> ${esc(s.suggestion_text)}</div>` : ""}`;
  }
  async function showProvenance(sel) {
    const body = $("#cmp-prov-body"), card = $("#cmp-prov");
    const token = (C.provToken = (C.provToken || 0) + 1);
    let idA, idB, title, meta, exA = "", exB = "";
    if (sel.kind === "finding") {
      const f = sel.f;
      idA = f.a?.result_id || f.a_result?.result_id; idB = f.b?.result_id || f.b_result?.result_id;
      title = `${STATUS_LABEL[f.status]} finding · ${pretty((f.b || f.a)?.title || "")}`;
      meta = [f.note, (f.changes || []).length ? "changed: " + f.changes.join(", ") : "", f.match ? "matched by " + f.match.by.join(" + ") : "",
        f.delta_pct !== null && f.delta_pct !== undefined ? `Δ ${pct(f.delta_pct)}` : ""].filter(Boolean);
      exA = findingExtra(f.a); exB = findingExtra(f.b);
    } else {
      const d = sel.d;
      idA = d.id_a; idB = d.id_b;
      title = `${d.label} · ${(d.nets || []).join(", ") || d.id_a}${d.scenario ? ` · scenario ${d.scenario}` : ""}`;
      meta = [d.matched_by ? `matched by ${Array.isArray(d.matched_by) ? d.matched_by.join(" + ") : d.matched_by}` : "",
        `Δ ${pct(d.delta_pct)}`, d.moved_m ? `moved ${sig(d.moved_m * 1e3, 3)} mm` : ""].filter(Boolean);
    }
    body.className = ""; body.innerHTML = `<div class="muted small">loading the two runs' results.json…</div>`;
    try {
      const R = await runResults();
      if (token !== C.provToken) return;
      const ra = idA ? R.a.get(idA) : null, rb = idB ? R.b.get(idB) : null;
      const pa = ra?.provenance || {}, pb = rb?.provenance || {};
      const same = ra && rb && ["method", "solver", "solver_version"].every((k) => pa[k] === pb[k]) && ra.tier === rb.tier;
      body.innerHTML = `<div class="cmp-prov-title">${esc(title)}</div>
        <div class="muted small cmp-prov-meta">${meta.map(esc).join(" · ")}${ra && rb ? ` · ${same ? "same tier, method and solver in both runs" : "<b class=\"warn\">tier, method or solver differ between the runs</b>"}` : ""}</div>
        <div class="cmp-prov-cols provenance">${provSide("A", C.a, idA, ra, exA)}${provSide("B", C.b, idB, rb, exB)}</div>`;
      card.classList.add("on");             // no auto-scroll: the click also flies the maps above to this spot
    } catch (e) {
      if (token === C.provToken) body.innerHTML = `<div class="error">provenance: ${esc(e.message)}</div>`;
    }
  }

  // ------------------------------------------------------------------ result deltas
  function renderResults() {
    const showScen = $("#cmp-scen").checked;
    const ds = C.doc.result_diffs.filter((d) => showScen || d.scenario === null || d.scenario === undefined);
    let last = null;
    const rows = [];
    ds.forEach((d) => {
      const grp = d.quantity + (d.scenario ? " · " + d.scenario : "");
      if (grp !== last) { rows.push(`<tr class="grp"><th colspan="5">${esc(d.label)}${d.scenario ? ` <span class="muted">(re-simulated ${esc(d.scenario)} scenario)</span>` : ""} <span class="muted small">${esc(prettyUnit(d.unit))}</span></th></tr>`); last = grp; }
      const w = d.delta_pct === null || d.delta_pct === undefined ? 0 : Math.min(40, Math.abs(d.delta_pct) * 0.4);
      const k = C.doc.result_diffs.indexOf(d);
      rows.push(`<tr class="click" data-k="${k}" data-testid="compare-result" data-quantity="${esc(d.quantity)}" data-a="${d.a}" data-b="${d.b}">
        <td>${esc((d.nets || []).join(", ") || d.id_a)}${d.scenario ? ` <span class="tag">${esc(d.id_a.split(":").slice(2).join(":"))}</span>` : ""}</td><td class="small muted">${esc(d.location?.layer || "")}</td>
        <td class="num">${esc(fmt(d.a, d.unit))}</td><td class="num">${esc(fmt(d.b, d.unit))}</td>
        <td class="num ${cls(d.better)}">${pct(d.delta_pct)}<span class="dbar ${cls(d.better) || "neutral"}" style="width:${w}px"></span></td></tr>`);
    });
    $("#cmp-results").innerHTML = `<thead><tr><th>nets</th><th>layer</th><th class="num">A</th><th class="num">B</th><th class="num">Δ</th></tr></thead><tbody>${rows.join("") || `<tr><td colspan="5" class="muted">No results in common.</td></tr>`}</tbody>`;
    $$("#cmp-results tr[data-k]").forEach((tr) => tr.addEventListener("click", async () => {
      const d = C.doc.result_diffs[+tr.dataset.k];
      $$("#cmp-findings tr.sel, #cmp-results tr.sel").forEach((x) => x.classList.remove("sel"));
      tr.classList.add("sel");
      showProvenance({ kind: "result", d });
      const q = FINDING_FOR_MAP[d.quantity], layer = d.location?.layer;
      if (q && layer && C.doc.map_diffs.some((m) => m.quantity === q && m.layer === layer)) { $("#cmp-qty").value = q; fillLayers(); $("#cmp-layer").value = layer; await showMap(); }
      flyTo(d.location, d.nets);
    }));
    const n = C.doc.result_diffs.filter((d) => d.scenario !== null && d.scenario !== undefined).length;
    $("#cmp-scen-n").textContent = n ? `(${n})` : "";
  }
  $("#cmp-scen").addEventListener("change", () => C.doc && renderResults());

  // ------------------------------------------------------------------ maps
  function buildMapControls() {
    const md = C.doc.map_diffs || [];
    const qs = [...new Set(md.map((m) => m.quantity))];
    $("#cmp-qty").innerHTML = qs.map((q) => `<option value="${esc(q)}">${esc(QTY[q] || q)} [${esc(prettyUnit(md.find((m) => m.quantity === q).unit))}]</option>`).join("");
    fillLayers();
    $("#cmp-maps-empty").hidden = md.length > 0;
    renderMapTable();
  }
  function fillLayers() {
    const q = $("#cmp-qty").value, cur = $("#cmp-layer").value;
    const ls = C.doc.map_diffs.filter((m) => m.quantity === q);
    $("#cmp-layer").innerHTML = ls.map((m) => `<option value="${esc(m.layer)}">${esc(m.layer)}${m.loop ? " · " + esc(m.loop) : ""}</option>`).join("");
    if (ls.some((m) => m.layer === cur)) $("#cmp-layer").value = cur;
  }
  function current() {
    if (!C.doc) return null;
    return C.doc.map_diffs.find((m) => m.quantity === $("#cmp-qty").value && m.layer === $("#cmp-layer").value) || null;
  }
  async function getJson(url) {
    if (C.maps.has(url)) return C.maps.get(url);
    const r = await fetch(url); const d = await r.json();
    if (d && d.ok === false) throw new Error(d.error);
    C.maps.set(url, d); return d;
  }
  async function showMap() {
    const m = current();
    if (!m || !C.views.length) { C.views.forEach((v) => v.setFieldMap(null)); renderStats(null); return; }
    C.rel = $("#cmp-mode").value === "rel";
    const ra = encodeURIComponent(C.a), rb = encodeURIComponent(C.b);
    try {
      const cmpUrl = (f) => C.mapBase + encodeURIComponent(f.replace(/^maps\//, "").replace(/\.json$/, ""));
      const [ma, mb, mdiff, mrel] = await Promise.all([
        getJson(`/api/runs/${ra}/map/${encodeURIComponent(m.map_id_a)}`),
        getJson(`/api/runs/${rb}/map/${encodeURIComponent(m.map_id_b)}`),
        getJson(cmpUrl(m.file)),
        m.rel_file ? getJson(cmpUrl(m.rel_file)) : Promise.resolve(null),
      ]);
      if (current() !== m) return;
      C.diffMap = mdiff; C.relMap = mrel;
      const md = C.rel && mrel ? mrel : mdiff;
      const lo = Math.min(m.a_min ?? 0, m.b_min ?? 0, 0), hi = Math.max(m.a_max ?? 1, m.b_max ?? 1) || 1;
      const cmap = QTY_CMAP[m.quantity] || "viridis";
      const clip = ["J", "V_drop"].includes(m.quantity);
      const smooth = $("#cmp-smooth").checked;
      const others = $("#cmp-others").checked;
      C.views.forEach((v) => v.layers.forEach((L, i) => {
        const on = L.name === m.layer;
        L.visible = on || others; L.opacity = on ? 0.3 : 0.2;
        v.setLayerVisible(i, L.visible);
      }));
      // A / B: one shared scale, linear or log (log: floor at 1e-4 of the peak, as in the main field-map viewer)
      const logAB = $("#cmp-scale").value === "log";
      const rl = logAB ? mapRange({ min: Math.min(m.a_min ?? 0, m.b_min ?? 0), max: hi }, "log") : null;
      const base = { lo: logAB ? rl.lo : lo, hi: logAB ? rl.hi : hi, log: logAB, cmap, signed: false, alpha: 0.9, smooth, clip };
      C.views[0].setFieldMap(ma, base);
      C.views[1].setFieldMap(mb, base);
      const r = (C.rel ? m.rel_range_abs : m.range_abs) || Math.max(Math.abs(md.min), Math.abs(md.max)) || 1;
      // B − A: linear or symmetric log (linear within ±1 % of the colour range, logarithmic beyond)
      const symlog = $("#cmp-dscale").value === "symlog" ? r / 100 : 0;
      C.views[2].setFieldMap(md, { lo: -r, hi: r, log: false, symlog, signed: true, alpha: 0.95, smooth, clip });
      const u = m.unit;
      const abLabel = `${QTY[m.quantity] || m.quantity} · ${logAB ? "log" : "linear"} · A and B share this scale`;
      colorbar($("#cmp-cb-a"), { lo: base.lo, hi: base.hi, log: logAB, floored: rl?.floored, unit: u, cmap, label: abLabel, min: m.a_min, max: m.a_max });
      colorbar($("#cmp-cb-b"), { lo: base.lo, hi: base.hi, log: logAB, floored: rl?.floored, unit: u, cmap, label: abLabel, min: m.b_min, max: m.b_max });
      const sl = symlog ? ` · symlog (linear within ±${fmt(symlog, C.rel ? "%" : u, 2)})` : "";
      colorbar($("#cmp-cb-d"), C.rel
        ? { lo: -r, hi: r, symlog, unit: "%", cmap: "coolwarm", signed: true, label: `(B − A) / |A| · where |A| ≥ ${fmt(m.rel_floor, u)}${sl}`, min: m.rel_min, max: m.rel_max, robust: true }
        : { lo: -r, hi: r, symlog, unit: u, cmap: "coolwarm", signed: true, label: `B − A · red higher in B, blue lower${sl}`, min: m.min, max: m.max, robust: true });
      $("#cmp-title-a").textContent = `A · ${C.a} · ${m.layer}`;
      $("#cmp-title-b").textContent = `B · ${C.b} · ${m.layer}`;
      $("#cmp-title-d").textContent = C.rel ? `relative difference (B − A) / |A| · ${m.layer}` : `difference B − A · ${m.layer}`;
      renderStats(m);
      $$("#cmp-maptable td[data-k]").forEach((td) => td.classList.toggle("sel", C.doc.map_diffs[+td.dataset.k] === m));
    } catch (e) { toast(`comparison map: ${e.message}`, true); }
  }
  function colorbar(el, o) {
    el.setAttribute("data-unit", o.unit); el.setAttribute("data-min", String(o.min)); el.setAttribute("data-max", String(o.max));
    el.setAttribute("data-scale", o.symlog ? "symlog" : o.log ? "log" : "linear");
    // tick value at colour position t: the inverse of the mapping in board.js scalarize()
    const at = (t) => {
      if (o.symlog) { const L = Math.log10(1 + Math.max(Math.abs(o.lo), Math.abs(o.hi)) / o.symlog), s = 2 * t - 1; return Math.sign(s) * o.symlog * (10 ** (Math.abs(s) * L) - 1); }
      if (o.log) return 10 ** (Math.log10(o.lo) + t * (Math.log10(o.hi) - Math.log10(o.lo)));
      return o.lo + t * (o.hi - o.lo);
    };
    const ticks = [];
    for (let k = 0; k <= 4; k++) {
      const t = k / 4, v = at(t);
      ticks.push(`<span style="left:${t * 100}%">${Math.abs(v) < 1e-9 * Math.max(Math.abs(o.lo), Math.abs(o.hi)) ? "0" : tick(v, o.unit)}</span>`);
    }
    el.innerHTML = `<div class="cb-head"><span>${esc(o.label)}</span><span class="cb-unit">[${esc(displayUnit(o.unit))}]</span></div>
      <canvas width="256" height="1"></canvas><div class="cb-ticks">${ticks.join("")}</div>
      <div class="cb-range">min ${esc(fmt(o.min, o.unit, 3))} · max ${esc(fmt(o.max, o.unit, 3))}${o.robust ? " · colour ±" + esc(fmt(o.hi, o.unit, 3)) + " (99.5th pct; extremes saturate)" : ""}${o.floored ? " · log floor 10⁻⁴ × peak" : ""}</div>`;
    const c = $("canvas", el).getContext("2d"), lut = COLORMAPS[o.cmap], img = c.createImageData(256, 1);
    for (let i = 0; i < 256; i++) img.data.set([lut[3 * i], lut[3 * i + 1], lut[3 * i + 2], 255], 4 * i);
    c.putImageData(img, 0, 0);
  }
  // every map difference at once: rows = quantity, columns = copper layer; cell = peak change and relative L2
  function renderMapTable() {
    const md = C.doc.map_diffs || [];
    const el = $("#cmp-maptable");
    if (!md.length) { el.innerHTML = ""; return; }
    const layers = [...new Set(md.map((m) => m.layer))];
    const qs = [...new Set(md.map((m) => m.quantity))];
    const cell = (m) => {
      if (!m) return `<td class="muted">—</td>`;
      const k = md.indexOf(m), pk = m.peak_delta_pct, l2 = m.l2_rel;
      const c = pk === null || pk === undefined || Math.abs(pk) < 0.1 ? "" : pk < 0 ? "better" : "worse";
      const w = l2 === null || l2 === undefined ? 0 : Math.min(54, 54 * l2);
      const geo = m.n_only_a || m.n_only_b;
      return `<td class="click" data-k="${k}" data-testid="compare-map-row" data-layer="${esc(m.layer)}" data-quantity="${esc(m.quantity)}" title="${esc(m.id)} · mean B−A ${esc(fmt(m.mean_delta, m.unit))} · ${m.resampled ? "B resampled onto A's grid" : "same grid"}">
        <span class="${c}">peak ${pct(pk)}</span> <span class="muted">· L2 ${l2 === null || l2 === undefined ? "—" : sig(100 * l2, 3) + " %"}</span><span class="dbar neutral" style="width:${w}px"></span>
        <div class="muted small">${esc(fmt(m.a_peak, m.unit))} → ${esc(fmt(m.b_peak, m.unit))}${geo ? ` · <span title="map cells with copper only in A / only in B">copper −${cells(m.n_only_a)} / +${cells(m.n_only_b)}</span>` : ""}${m.resampled ? " · resampled" : ""}</div></td>`;
    };
    el.innerHTML = `<thead><tr><th>map difference (click a cell)</th>${layers.map((l) => `<th>${esc(l)}</th>`).join("")}</tr></thead><tbody>${qs.map((q) => {
      const u = md.find((m) => m.quantity === q).unit;
      return `<tr><th class="rowh">${esc(QTY[q] || q)} <span class="muted small">[${esc(displayUnit(u))}]</span></th>${layers.map((l) => cell(md.find((m) => m.quantity === q && m.layer === l))).join("")}</tr>`;
    }).join("")}</tbody>`;
    $$("td[data-k]", el).forEach((td) => td.addEventListener("click", () => {
      const m = md[+td.dataset.k];
      $("#cmp-qty").value = m.quantity; fillLayers(); $("#cmp-layer").value = m.layer; showMap();
    }));
  }
  function renderStats(m) {
    const el = $("#cmp-stats");
    if (!m) { el.innerHTML = ""; return; }
    const u = m.unit;
    const pt = (p, lab) => (p ? `<a href="#" class="cmp-goto" data-x="${p.x_m}" data-y="${p.y_m}">${lab} ${esc(fmt(p.value, u))} at (${(p.x_m * 1e3).toFixed(2)}, ${(p.y_m * 1e3).toFixed(2)}) mm</a>` : "");
    el.innerHTML = [`<b>${esc(m.id)}</b>`, `peak ${esc(fmt(m.a_peak, u))} → ${esc(fmt(m.b_peak, u))} <span class="${m.peak_delta_pct < 0 ? "better" : "worse"}">${pct(m.peak_delta_pct)}</span>`,
      `relative L2 of B − A ${m.l2_rel === null ? "—" : sig(100 * m.l2_rel, 3) + " %"}`, pt(m.max_decrease, "largest decrease"), pt(m.max_increase, "largest increase"),
      m.n_only_a || m.n_only_b ? `copper only in A ${cells(m.n_only_a)} / only in B ${cells(m.n_only_b)}` : "", m.resampled ? "B resampled onto A's grid" : "same grid"].filter(Boolean).join(" · ");
    $$(".cmp-goto", el).forEach((a) => a.addEventListener("click", (ev) => { ev.preventDefault(); flyTo({ x_m: +a.dataset.x, y_m: +a.dataset.y, layer: m.layer }, [], null); }));
  }
  $("#cmp-qty").addEventListener("change", () => { fillLayers(); showMap(); });
  for (const id of ["#cmp-layer", "#cmp-mode", "#cmp-scale", "#cmp-dscale", "#cmp-smooth", "#cmp-others"]) $(id).addEventListener("change", showMap);
  $("#cmp-fit").addEventListener("click", () => { C.views[0]?.fit(); });

  document.addEventListener("keydown", (e) => {
    const tag = (e.target.tagName || "").toLowerCase();
    if (["input", "select", "textarea"].includes(tag) || e.metaKey || e.ctrlKey || e.altKey || !view.offsetParent) return;
    if (e.key === "f") C.views[0]?.fit();
    else if (e.key === "d") { $("#cmp-mode").value = $("#cmp-mode").value === "rel" ? "diff" : "rel"; showMap(); }
    else if (e.key === "Escape") { C.views.forEach((v) => { v.setSelected(null); v.setHighlightNets([]); }); $$("#cmp-findings tr.sel, #cmp-results tr.sel").forEach((x) => x.classList.remove("sel")); }
  });

  return {
    open,
    onShow() {
      if (!C.a && !C.doc && currentRun()) C.a = currentRun();     // the open run is the natural "before"
      fillPickers(); if (!C.doc) $("#cmp-empty").hidden = false; requestAnimationFrame(() => C.views.forEach((v) => v._resize())); },
  };
}
