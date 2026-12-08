// Provenance rendering shared by the main viewer (app.js) and the compare view (compare.js):
// formats the engine's results.json provenance; computes nothing.
import { fmt, sig, esc } from "./format.js";

export function kv(rows) {
  return `<table class="kv">${rows.filter((r) => r).map(([k, v]) => `<tr><th>${esc(k)}</th><td>${v}</td></tr>`).join("")}</table>`;
}

export function compact(v, limit = 600) {
  if (v === null || v === undefined) return "—";
  if (typeof v === "string") return esc(v);
  if (typeof v === "number") return esc(String(v));
  let s = JSON.stringify(v);
  if (s.length > limit) s = s.slice(0, limit) + " …";
  return esc(s);
}

export function convText(c) {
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

export function provTable(p) {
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
