// Number and unit formatting for display only. Values stay SI in data attributes; the UI never computes physics.

const PREFIX = [[1e12, "T"], [1e9, "G"], [1e6, "M"], [1e3, "k"], [1, ""], [1e-3, "m"], [1e-6, "µ"], [1e-9, "n"], [1e-12, "p"], [1e-15, "f"]];

export function sig(v, n = 3) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  if (v === 0) return "0";
  const a = Math.abs(v);
  if (a >= 1e5 || a < 1e-3) return v.toExponential(Math.max(0, n - 1)).replace("e+", "e");
  const d = Math.max(0, n - 1 - Math.floor(Math.log10(a)));
  return v.toFixed(Math.min(d, 6));
}

export function prettyUnit(u) {
  if (!u) return "";
  return String(u).replace(/\^2/g, "²").replace(/\^3/g, "³").replace(/ohm/g, "Ω").replace(/^um$/, "µm");
}

// Engineering display units: A/m² -> A/mm², V/m -> kV/mm, m -> mm; other SI units get an SI prefix.
const DISPLAY = {
  "A/m^2": [1e-6, "A/mm²"],
  "V/m": [1e-6, "kV/mm"],
  "m": [1e3, "mm"],
  "m^2": [1e6, "mm²"],
  "%": [1, "%"],
  "": [1, ""],
  "1": [1, ""],
};

export function fmt(v, unit, n = 3) {
  if (v === null || v === undefined) return "—";
  if (typeof v !== "number") return String(v);
  if (unit in DISPLAY) {
    const [k, u] = DISPLAY[unit];
    return `${sig(v * k, n)}${u ? " " + u : ""}`;
  }
  const a = Math.abs(v);
  if (a === 0) return `0 ${prettyUnit(unit)}`;
  for (const [p, s] of PREFIX) {
    if (a >= p * 0.9995) return `${sig(v / p, n)} ${s}${prettyUnit(unit)}`;
  }
  return `${sig(v, n)} ${prettyUnit(unit)}`;
}

// Compact tick label: value in the display unit without the unit (colour bars).
export function tick(v, unit) {
  if (unit in DISPLAY) return sig(v * DISPLAY[unit][0], 3);
  const a = Math.abs(v);
  if (a === 0) return "0";
  for (const [p, s] of PREFIX) if (a >= p * 0.9995) return sig(v / p, 3) + s;
  return sig(v, 3);
}

export function displayUnit(unit) {
  return unit in DISPLAY ? DISPLAY[unit][1] : prettyUnit(unit);
}

export function mm(vm, d = 2) { return vm === null || vm === undefined ? "—" : (vm * 1e3).toFixed(d); }

export function dur(s) {
  if (s === null || s === undefined) return "—";
  if (s < 60) return `${s.toFixed(1)} s`;
  const m = Math.floor(s / 60);
  return `${m} min ${Math.round(s - 60 * m)} s`;
}

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

export function when(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const p = (x) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
