// WebGL board renderer: pre-tessellated copper (from /api/.../scene), drill holes, outline, courtyards, a field-map
// texture overlay, and a 2D overlay canvas for reference designators, finding markers and the region rectangle.
// Board frame: mm, x right, y down (KiCad frame). The view keeps data-center-x-mm / data-center-y-mm / data-zoom
// (CSS px per mm) / data-visible-layers current on the container (docs/design/interfaces.md section 9).
import { COLORMAPS } from "./colormaps.js";

const LAYER_COLORS = { top: [0.80, 0.23, 0.22], bottom: [0.25, 0.47, 0.86] };
const INNER_COLORS = [[0.80, 0.66, 0.18], [0.30, 0.68, 0.45], [0.69, 0.38, 0.79], [0.25, 0.72, 0.76], [0.85, 0.50, 0.25], [0.55, 0.60, 0.25]];
const SEV_COLORS = { high: "#ff5d5d", medium: "#ffa94d", low: "#e6d35a", info: "#7aa7d8" };

const VS = `attribute vec2 aPos; uniform vec2 uDelta; uniform vec2 uScale;
void main(){ gl_Position = vec4((aPos + uDelta) * uScale, 0.0, 1.0); }`;
const FS = `precision mediump float; uniform vec4 uColor; void main(){ gl_FragColor = uColor; }`;
const VS_TEX = `attribute vec2 aPos; attribute vec2 aUV; uniform vec2 uDelta; uniform vec2 uScale; varying vec2 vUV;
void main(){ vUV = aUV; gl_Position = vec4((aPos + uDelta) * uScale, 0.0, 1.0); }`;
// field map: a LUMINANCE_ALPHA texture of (t * valid, valid) per cell, t = the colour-scale position 0..1 (linear or
// log10), sampled bilinearly (or nearest); t = L / A renormalises across no-data cells, then a 256 x 1 colour LUT
const FS_TEX = `precision mediump float; uniform sampler2D uTex; uniform sampler2D uLut; uniform float uAlpha; varying vec2 vUV;
void main(){ vec4 s = texture2D(uTex, vUV); if (s.a < 0.04) discard;
  float t = clamp(s.r / s.a, 0.0, 1.0); vec3 c = texture2D(uLut, vec2(t * 255.0 / 256.0 + 0.5 / 256.0, 0.5)).rgb;
  gl_FragColor = vec4(c, uAlpha * smoothstep(0.04, 0.35, s.a)); }`;

function compile(gl, vs, fs) {
  const p = gl.createProgram();
  for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error("shader: " + gl.getShaderInfoLog(s));
    gl.attachShader(p, s);
  }
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error("program: " + gl.getProgramInfoLog(p));
  return p;
}

export function parseScene(buf) {
  const n = new DataView(buf).getUint32(0, true);
  const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 4, n)));
  const verts = new Float32Array(buf, 4 + n);
  return { header, verts };
}

// value -> colour index table (CPU); null -> transparent
// (t * valid, valid) bytes for the LUMINANCE_ALPHA map texture (see FS_TEX)
export function scalarize(map, opts) {
  const { nx, ny, values } = map;
  const la = new Uint8Array(nx * ny * 2);
  const { lo, hi, log } = opts;
  const llo = Math.log10(lo), lspan = Math.log10(hi) - llo || 1;
  const span = hi - lo || 1;
  // symmetric log (signed maps): opts.symlog = linear threshold; t = 1/2 ± log10(1 + |v|/c) / (2 log10(1 + R/c))
  const sc = opts.symlog > 0 ? opts.symlog : 0;
  const sL = sc ? Math.log10(1 + Math.max(Math.abs(lo), Math.abs(hi)) / sc) || 1 : 1;
  for (let j = 0; j < ny; j++) {
    const row = values[j];
    for (let i = 0; i < nx; i++) {
      const v = row[i];
      const o = (j * nx + i) * 2;
      if (v === null || v === undefined || Number.isNaN(v)) continue;
      let t = sc ? 0.5 + 0.5 * Math.sign(v) * Math.log10(1 + Math.abs(v) / sc) / sL
        : log ? (Math.log10(Math.max(v, lo)) - llo) / lspan : (v - lo) / span;
      t = t < 0 ? 0 : t > 1 ? 1 : t;
      la[o] = Math.round(t * 255); la[o + 1] = 255;
    }
  }
  return la;
}

export function colorize(map, opts) {
  const { nx, ny, values } = map;
  const lut = COLORMAPS[opts.signed ? "coolwarm" : (opts.cmap || "viridis")];
  const rgba = new Uint8Array(nx * ny * 4);
  const { lo, hi, log } = opts;
  const llo = Math.log10(lo), lspan = Math.log10(hi) - llo || 1;
  const span = hi - lo || 1;
  // symmetric log (signed maps): opts.symlog = linear threshold; t = 1/2 ± log10(1 + |v|/c) / (2 log10(1 + R/c))
  const sc = opts.symlog > 0 ? opts.symlog : 0;
  const sL = sc ? Math.log10(1 + Math.max(Math.abs(lo), Math.abs(hi)) / sc) || 1 : 1;
  for (let j = 0; j < ny; j++) {
    const row = values[j];
    for (let i = 0; i < nx; i++) {
      const v = row[i];
      const o = (j * nx + i) * 4;
      if (v === null || v === undefined || Number.isNaN(v)) { rgba[o + 3] = 0; continue; }
      let t = sc ? 0.5 + 0.5 * Math.sign(v) * Math.log10(1 + Math.abs(v) / sc) / sL
        : log ? (Math.log10(Math.max(v, lo)) - llo) / lspan : (v - lo) / span;
      t = t < 0 ? 0 : t > 1 ? 1 : t;
      const k = Math.round(t * 255) * 3;
      rgba[o] = lut[k]; rgba[o + 1] = lut[k + 1]; rgba[o + 2] = lut[k + 2]; rgba[o + 3] = 255;
    }
  }
  return rgba;
}

export function mapRange(m, scale) {
  if (m.signed) { const a = Math.max(Math.abs(m.min), Math.abs(m.max)) || 1; return { lo: -a, hi: a, log: false, floored: false }; }
  if (scale === "log") {
    const hi = m.max > 0 ? m.max : 1;
    const floor = hi * 1e-4;
    const lo = m.min > floor ? m.min : floor;
    return { lo, hi, log: true, floored: m.min < floor };
  }
  return { lo: m.min, hi: m.max === m.min ? m.min + 1 : m.max, log: false, floored: false };
}

export class BoardView {
  constructor(container, glCanvas, overlay, cb = {}) {
    this.el = container; this.cv = glCanvas; this.ov = overlay; this.cb = cb;
    this.ctx = overlay.getContext("2d");
    const gl = glCanvas.getContext("webgl", { antialias: true, alpha: false, stencil: true, preserveDrawingBuffer: false });
    if (!gl) throw new Error("WebGL is not available in this browser");
    this.gl = gl;
    this.prog = compile(gl, VS, FS);
    this.progTex = compile(gl, VS_TEX, FS_TEX);
    this.loc = { aPos: gl.getAttribLocation(this.prog, "aPos"), uDelta: gl.getUniformLocation(this.prog, "uDelta"),
      uScale: gl.getUniformLocation(this.prog, "uScale"), uColor: gl.getUniformLocation(this.prog, "uColor") };
    this.locT = { aPos: gl.getAttribLocation(this.progTex, "aPos"), aUV: gl.getAttribLocation(this.progTex, "aUV"),
      uDelta: gl.getUniformLocation(this.progTex, "uDelta"), uScale: gl.getUniformLocation(this.progTex, "uScale"),
      uTex: gl.getUniformLocation(this.progTex, "uTex"), uLut: gl.getUniformLocation(this.progTex, "uLut"),
      uAlpha: gl.getUniformLocation(this.progTex, "uAlpha") };
    this.hasStencil = !!(gl.getContextAttributes() || {}).stencil;
    this.vbo = gl.createBuffer();
    this.quad = gl.createBuffer();
    this.tex = null;
    this.scene = null;
    this.view = { cx: 0, cy: 0, zoom: 1 };
    this.layers = [];
    this.highlight = new Set();
    this.markers = []; this.selected = null; this.region = null; this.fieldMap = null;
    this.opts = { outline: true, holes: true, courtyards: true, refs: true, markers: true };
    this.drawMode = false;
    this._dirty = false;
    this._anim = null;
    this._bindEvents();
    this._ro = new ResizeObserver(() => this._resize());
    this._ro.observe(container);
    this._resize();
  }

  // ---------------------------------------------------------------- data
  setScene(buf) {
    const { header, verts } = parseScene(buf);
    const gl = this.gl;
    this.scene = header;
    gl.bindBuffer(gl.ARRAY_BUFFER, this.vbo);
    gl.bufferData(gl.ARRAY_BUFFER, verts, gl.STATIC_DRAW);
    const n = header.layers.length;
    let inner = 0;
    this.layers = header.layers.map((L, i) => {
      let col;
      if (i === 0) col = LAYER_COLORS.top; else if (i === n - 1 && n > 1) col = LAYER_COLORS.bottom; else col = INNER_COLORS[inner++ % INNER_COLORS.length];
      const outer = i === 0 || i === n - 1;
      return { ...L, visible: true, opacity: outer ? 0.8 : 0.42, color: col };
    });
    this.netIndex = new Map(header.nets.map((nm, i) => [nm, i]));
    this.highlight = new Set();
    this.fieldMap = null; this.markers = []; this.selected = null; this.region = null;
    this.fit(false);
    this._publish();
    this.render();
  }

  hasScene() { return !!this.scene; }
  layerNames() { return this.layers.map((L) => L.name); }
  setLayerVisible(i, v) { if (this.layers[i]) { this.layers[i].visible = v; this._publish(); this.render(); } }
  setLayerOpacity(i, a) { if (this.layers[i]) { this.layers[i].opacity = a; this.render(); } }
  setOption(k, v) { this.opts[k] = v; this.render(); }
  // focusLayer: the layer of the selected finding; the nets are highlighted strongly there, faintly elsewhere
  setHighlightNets(names, focusLayer = null) { this.highlight = new Set(names); this.hlFocus = focusLayer; this.render(); }
  setMarkers(ms) { this.markers = ms || []; this.render(); }
  setSelected(sel) { this.selected = sel; this.render(); }
  setRegion(r) { this.region = r; this.render(); }
  setSuggestion(shapes) { this.suggestion = shapes || []; this.render(); }
  setRefineBoxes(boxes) { this.refineBoxes = boxes || []; this.render(); }
  footprint(ref) {
    if (!this.scene) return null;
    const f = this.scene.footprints.find((q) => q.ref === ref);
    return f ? { x: f.x + this.scene.origin_mm[0], y: f.y + this.scene.origin_mm[1] } : null;
  }

  setFieldMap(map, opts) {
    const gl = this.gl;
    if (!map) { this.fieldMap = null; this.render(); return; }
    const la = scalarize(map, opts);
    const filt = opts.smooth === false ? gl.NEAREST : gl.LINEAR;
    if (!this.tex) this.tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, this.tex);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.LUMINANCE_ALPHA, map.nx, map.ny, 0, gl.LUMINANCE_ALPHA, gl.UNSIGNED_BYTE, la);
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, filt], [gl.TEXTURE_MAG_FILTER, filt], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]])
      gl.texParameteri(gl.TEXTURE_2D, k, v);
    const lut = COLORMAPS[opts.signed ? "coolwarm" : (opts.cmap || "viridis")];
    if (!this.lutTex) this.lutTex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, this.lutTex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, 256, 1, 0, gl.RGB, gl.UNSIGNED_BYTE, lut instanceof Uint8Array ? lut : new Uint8Array(lut));
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]])
      gl.texParameteri(gl.TEXTURE_2D, k, v);
    const [ox, oy] = this.scene.origin_mm;
    const x0 = (map.x0 - map.dx / 2) * 1e3 - ox, x1 = (map.x0 + (map.nx - 0.5) * map.dx) * 1e3 - ox;
    const y0 = (map.y0 - map.dy / 2) * 1e3 - oy, y1 = (map.y0 + (map.ny - 0.5) * map.dy) * 1e3 - oy;
    const q = new Float32Array([x0, y0, 0, 0, x1, y0, 1, 0, x1, y1, 1, 1, x0, y0, 0, 0, x1, y1, 1, 1, x0, y1, 0, 1]);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.quad);
    gl.bufferData(gl.ARRAY_BUFFER, q, gl.STATIC_DRAW);
    // clip: quantities that live in the copper (|J|, IR drop) are drawn only on the map layer's copper
    this.fieldMap = { map, alpha: opts.alpha ?? 0.85, clip: !!opts.clip };
    this.render();
  }
  setMapAlpha(a) { if (this.fieldMap) { this.fieldMap.alpha = a; this.render(); } }

  mapValueAt(xmm, ymm) {
    if (!this.fieldMap) return null;
    const m = this.fieldMap.map;
    const i = Math.round((xmm / 1e3 - m.x0) / m.dx), j = Math.round((ymm / 1e3 - m.y0) / m.dy);
    if (i < 0 || j < 0 || i >= m.nx || j >= m.ny) return null;
    const v = m.values[j][i];
    return v === null || v === undefined ? null : v;
  }

  padAt(xmm, ymm) {
    if (!this.scene) return null;
    const [ox, oy] = this.scene.origin_mm;
    const x = xmm - ox, y = ymm - oy;
    let best = null, bd = Infinity;
    for (const p of this.scene.pads) {
      const r = Math.max(p[5], p[6]) / 2;
      const d = Math.hypot(p[3] - x, p[4] - y);
      if (d <= r && d < bd && p[7].some((li) => this.layers[li]?.visible)) { bd = d; best = p; }
    }
    if (!best) return null;
    return { ref: best[0], pad: best[1], net: best[2] >= 0 ? this.scene.nets[best[2]] : "" };
  }

  // ---------------------------------------------------------------- view
  fit(animate = true) {
    if (!this.scene) return;
    if ((this.cssW || 0) < 50 || (this.cssH || 0) < 50) { this._needFit = true; return; }   // hidden tab: fit when shown
    this._needFit = false;
    const [ox, oy] = this.scene.origin_mm, [w, h] = this.scene.size_mm;
    const W = this.cssW || 800, H = this.cssH || 600;
    const zoom = Math.min(W / (w * 1.08), H / (h * 1.08));
    this.flyTo(ox + w / 2, oy + h / 2, zoom, animate);
  }

  flyTo(cx, cy, zoom, animate = true) {
    if ((this.cssW || 0) >= 50) this._needFit = false;
    zoom = Math.min(Math.max(zoom ?? this.view.zoom, 0.2), 2000);
    if (!animate) { this.view = { cx, cy, zoom }; this._anim = null; this._publish(); this.render(); return; }
    const a = { ...this.view }, t0 = performance.now(), T = 380;
    this._anim = { a, b: { cx, cy, zoom }, t0, T };
    const step = (now) => {
      if (!this._anim || this._anim.t0 !== t0) return;
      let t = Math.min(1, (now - t0) / T);
      const e = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
      const z = Math.exp(Math.log(a.zoom) + (Math.log(zoom) - Math.log(a.zoom)) * e);
      this.view = t >= 1 ? { cx, cy, zoom } : { cx: a.cx + (cx - a.cx) * e, cy: a.cy + (cy - a.cy) * e, zoom: z };
      this._publish();
      this._draw();
      if (t < 1) requestAnimationFrame(step); else this._anim = null;
    };
    requestAnimationFrame(step);
  }

  zoomToBox(x0, y0, x1, y1, minSpanMm = 6) {
    const W = this.cssW || 800, H = this.cssH || 600;
    const w = Math.max(x1 - x0, minSpanMm), h = Math.max(y1 - y0, minSpanMm);
    this.flyTo((x0 + x1) / 2, (y0 + y1) / 2, Math.min(W / (w * 1.6), H / (h * 1.6)));
  }

  toBoard(px, py) {
    const { cx, cy, zoom } = this.view;
    return [cx + (px - this.cssW / 2) / zoom, cy + (py - this.cssH / 2) / zoom];
  }
  toScreen(x, y) {
    const { cx, cy, zoom } = this.view;
    return [(x - cx) * zoom + this.cssW / 2, (y - cy) * zoom + this.cssH / 2];
  }

  _publish() {
    const e = this.el, v = this.view;
    e.setAttribute("data-center-x-mm", v.cx.toFixed(4));
    e.setAttribute("data-center-y-mm", v.cy.toFixed(4));
    e.setAttribute("data-zoom", v.zoom.toFixed(4));
    e.setAttribute("data-visible-layers", this.layers.filter((L) => L.visible).map((L) => L.name).join(","));
    if (this.cb.onView) this.cb.onView(v);
  }

  _resize() {
    const r = this.el.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    this.cssW = Math.max(1, r.width); this.cssH = Math.max(1, r.height); this.dpr = dpr;
    for (const c of [this.cv, this.ov]) { c.width = Math.round(this.cssW * dpr); c.height = Math.round(this.cssH * dpr); }
    if (this._needFit && this.cssW >= 50 && this.cssH >= 50) this.fit(false);
    this.render();
  }

  // ---------------------------------------------------------------- drawing
  render() {
    if (this._dirty) return;
    this._dirty = true;
    requestAnimationFrame(() => { this._dirty = false; this._draw(); });
  }

  _draw() {
    const gl = this.gl;
    gl.viewport(0, 0, this.cv.width, this.cv.height);
    gl.clearColor(0.043, 0.051, 0.063, 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    this._drawOverlay();
    if (!this.scene) return;
    const { cx, cy, zoom } = this.view;
    const [ox, oy] = this.scene.origin_mm;
    const delta = [ox - cx, oy - cy];
    const scale = [2 * zoom / this.cssW, -2 * zoom / this.cssH];
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    gl.useProgram(this.prog);
    gl.uniform2fv(this.loc.uDelta, delta);
    gl.uniform2fv(this.loc.uScale, scale);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.vbo);
    gl.enableVertexAttribArray(this.loc.aPos);
    gl.vertexAttribPointer(this.loc.aPos, 2, gl.FLOAT, false, 0, 0);
    const hl = this.highlight.size > 0;
    const hlIdx = new Set([...this.highlight].map((n) => this.netIndex.get(n)).filter((i) => i !== undefined));
    // bottom first, top last
    for (let i = this.layers.length - 1; i >= 0; i--) {
      const L = this.layers[i];
      if (!L.visible || !L.count) continue;
      const onMap = this.fieldMap && this.fieldMap.map.layer && this.fieldMap.map.layer !== L.name;
      const a = L.opacity * (hl ? 0.33 : 1) * (onMap ? 0.3 : 1);
      gl.uniform4f(this.loc.uColor, L.color[0], L.color[1], L.color[2], a);
      gl.drawArrays(gl.TRIANGLES, L.start, L.count);
    }
    const drawHl = () => {
      for (let i = this.layers.length - 1; i >= 0; i--) {
        const L = this.layers[i];
        if (!L.visible) continue;
        const c = L.color;
        const strong = !this.hlFocus || this.hlFocus === L.name;
        gl.uniform4f(this.loc.uColor, 0.45 + 0.55 * c[0], 0.45 + 0.55 * c[1], 0.40 + 0.5 * c[2], strong ? 0.85 : 0.22);
        for (const [ni, s, cnt] of L.nets) if (hlIdx.has(ni)) gl.drawArrays(gl.TRIANGLES, s, cnt);
      }
    };
    if (hl && this.fieldMap) drawHl();
    if (this.fieldMap) {
      const clipL = this.fieldMap.clip && this.hasStencil && this.layers.find((L) => L.name === this.fieldMap.map.layer && L.count);
      if (clipL) {            // stencil = the map layer's copper triangles (still bound: this.prog + this.vbo)
        gl.enable(gl.STENCIL_TEST);
        gl.clearStencil(0); gl.clear(gl.STENCIL_BUFFER_BIT);
        gl.stencilFunc(gl.ALWAYS, 1, 0xff); gl.stencilOp(gl.KEEP, gl.KEEP, gl.REPLACE);
        gl.colorMask(false, false, false, false);
        gl.drawArrays(gl.TRIANGLES, clipL.start, clipL.count);
        gl.colorMask(true, true, true, true);
        gl.stencilFunc(gl.EQUAL, 1, 0xff); gl.stencilOp(gl.KEEP, gl.KEEP, gl.KEEP);
      }
      gl.useProgram(this.progTex);
      gl.uniform2fv(this.locT.uDelta, delta);
      gl.uniform2fv(this.locT.uScale, scale);
      gl.uniform1f(this.locT.uAlpha, this.fieldMap.alpha);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, this.tex);
      gl.uniform1i(this.locT.uTex, 0);
      gl.activeTexture(gl.TEXTURE1);
      gl.bindTexture(gl.TEXTURE_2D, this.lutTex);
      gl.uniform1i(this.locT.uLut, 1);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.quad);
      gl.enableVertexAttribArray(this.locT.aPos);
      gl.enableVertexAttribArray(this.locT.aUV);
      gl.vertexAttribPointer(this.locT.aPos, 2, gl.FLOAT, false, 16, 0);
      gl.vertexAttribPointer(this.locT.aUV, 2, gl.FLOAT, false, 16, 8);
      gl.drawArrays(gl.TRIANGLES, 0, 6);
      if (clipL) gl.disable(gl.STENCIL_TEST);
      gl.disableVertexAttribArray(this.locT.aUV);
      gl.useProgram(this.prog);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.vbo);
      gl.enableVertexAttribArray(this.loc.aPos);
      gl.vertexAttribPointer(this.loc.aPos, 2, gl.FLOAT, false, 0, 0);
    }
    if (hl && !this.fieldMap) drawHl();
    if (this.opts.courtyards && zoom > 1.2) {
      const [ts, tc] = this.scene.courtyard.top, [bs, bc] = this.scene.courtyard.bottom;
      gl.uniform4f(this.loc.uColor, 0.62, 0.66, 0.72, 0.35);
      if (this.layers[0]?.visible && tc) gl.drawArrays(gl.LINES, ts, tc);
      if (this.layers[this.layers.length - 1]?.visible && bc) gl.drawArrays(gl.LINES, bs, bc);
    }
    if (this.opts.holes && this.scene.holes[1]) {
      gl.uniform4f(this.loc.uColor, 0.03, 0.035, 0.045, 1);
      gl.drawArrays(gl.TRIANGLES, this.scene.holes[0], this.scene.holes[1]);
    }
    if (this.opts.outline && this.scene.outline[1]) {
      gl.uniform4f(this.loc.uColor, 0.86, 0.78, 0.42, 1);
      gl.drawArrays(gl.LINES, this.scene.outline[0], this.scene.outline[1]);
    }
  }

  // screen positions of the finding markers: markers closer than 18 px are spread on a ring around their cluster
  // centre (most severe first, clockwise from the top) -> Map marker -> [sx, sy, true sx, true sy]
  _markerPositions() {
    const out = new Map();
    const pts = this.markers.map((m) => { const [x, y] = this.toScreen(m.x, m.y); return { m, x, y }; });
    const left = new Set(pts);
    for (const p of pts) {
      if (!left.has(p)) continue;
      const cl = [p]; left.delete(p);
      for (let k = 0; k < cl.length; k++)
        for (const q of [...left]) if (Math.hypot(q.x - cl[k].x, q.y - cl[k].y) < 18) { cl.push(q); left.delete(q); }
      if (cl.length === 1) { out.set(p.m, [p.x, p.y, p.x, p.y]); continue; }
      cl.sort((a, b) => a.m.rank - b.m.rank);
      const cx = cl.reduce((s, q) => s + q.x, 0) / cl.length, cy = cl.reduce((s, q) => s + q.y, 0) / cl.length;
      const r = Math.max(16, 20 * cl.length / (2 * Math.PI) + 6);
      cl.forEach((q, k) => {
        const a = -Math.PI / 2 + 2 * Math.PI * k / cl.length;
        out.set(q.m, [cx + r * Math.cos(a), cy + r * Math.sin(a), q.x, q.y]);
      });
    }
    return out;
  }

  _drawOverlay() {
    const c = this.ctx, dpr = this.dpr || 1;
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.clearRect(0, 0, this.cssW, this.cssH);
    if (!this.scene) return;
    const z = this.view.zoom;
    const [ox, oy] = this.scene.origin_mm;
    // reference designators (culled, sized with the zoom)
    if (this.opts.refs && z > 2.2) {
      const fs = Math.max(9, Math.min(15, z * 0.9));
      c.font = `${fs}px ui-monospace, Menlo, monospace`;
      c.textAlign = "center"; c.textBaseline = "middle";
      const topVis = this.layers[0]?.visible, botVis = this.layers[this.layers.length - 1]?.visible;
      for (const f of this.scene.footprints) {
        if (!f.ref || f.ref.startsWith("#")) continue;
        if (f.side === "bottom" ? !botVis : !topVis) continue;
        const [sx, sy] = this.toScreen(f.x + ox, f.y + oy);
        if (sx < -40 || sy < -20 || sx > this.cssW + 40 || sy > this.cssH + 20) continue;
        c.lineWidth = 3; c.strokeStyle = "rgba(10,12,15,.85)";
        c.strokeText(f.ref, sx, sy);
        c.fillStyle = f.side === "bottom" ? "rgba(150,180,255,.95)" : "rgba(235,235,235,.95)";
        c.fillText(f.ref, sx, sy);
      }
    }
    // selected finding / result bbox
    if (this.selected && this.selected.bbox) {
      const [x0, y0, x1, y1] = this.selected.bbox;
      const [a, b] = this.toScreen(x0, y0), [d, e] = this.toScreen(x1, y1);
      c.setLineDash([5, 4]); c.lineWidth = 1.5; c.strokeStyle = "#ffe98a";
      c.strokeRect(a, b, d - a, e - b); c.setLineDash([]);
    }
    if (this.selected && this.selected.x !== undefined) {
      const [sx, sy] = this.toScreen(this.selected.x, this.selected.y);
      c.strokeStyle = "#ffe98a"; c.lineWidth = 1.5;
      c.beginPath(); c.moveTo(sx - 14, sy); c.lineTo(sx - 5, sy); c.moveTo(sx + 5, sy); c.lineTo(sx + 14, sy);
      c.moveTo(sx, sy - 14); c.lineTo(sx, sy - 5); c.moveTo(sx, sy + 5); c.lineTo(sx, sy + 14); c.stroke();
    }
    // finding markers
    if (this.opts.markers) {
      c.font = "600 10px -apple-system, system-ui, sans-serif"; c.textAlign = "center"; c.textBaseline = "middle";
      const pos = this._markerPositions();
      for (const m of this.markers) {
        const [sx, sy, tx, ty] = pos.get(m);
        if (sx < -20 || sy < -20 || sx > this.cssW + 20 || sy > this.cssH + 20) continue;
        const sel = this.selected && this.selected.id === m.id;
        if (sx !== tx || sy !== ty) {          // spread out: a leader line to the true location
          c.beginPath(); c.moveTo(tx, ty); c.lineTo(sx, sy); c.lineWidth = 1; c.strokeStyle = "rgba(230,230,230,.7)"; c.stroke();
          c.beginPath(); c.arc(tx, ty, 2, 0, 2 * Math.PI); c.fillStyle = SEV_COLORS[m.sev] || "#ccc"; c.fill();
        }
        c.beginPath(); c.arc(sx, sy, sel ? 10 : 8, 0, 2 * Math.PI);
        c.fillStyle = "rgba(10,12,15,.8)"; c.fill();
        c.lineWidth = sel ? 2.5 : 1.8; c.strokeStyle = SEV_COLORS[m.sev] || "#ccc"; c.stroke();
        c.fillStyle = "#fff"; c.fillText(String(m.rank), sx, sy + 0.5);
      }
    }
    // tier-2 refinement regions with their tier-1 -> tier-2 difference
    for (const rb of this.refineBoxes || []) {
      const [a, b] = this.toScreen(rb.x0, rb.y0), [d, e] = this.toScreen(rb.x1, rb.y1);
      c.save(); c.setLineDash([6, 4]); c.lineWidth = 1.3; c.strokeStyle = "rgba(179,146,240,.9)"; c.strokeRect(a, b, d - a, e - b);
      c.font = "11px ui-monospace, Menlo, monospace"; c.fillStyle = "rgba(179,146,240,.95)"; c.textAlign = "left"; c.textBaseline = "top";
      const tw = c.measureText(rb.label).width;
      c.fillStyle = "rgba(11,13,16,.85)"; c.fillRect(a, e + 2, tw + 8, 15);
      c.fillStyle = "rgba(196,170,250,1)"; c.fillText(rb.label, a + 4, e + 3); c.restore();
    }
    // suggested layout change (geometry from the finding's suggestion.modification)
    if (this.suggestion && this.suggestion.length) {
      c.save();
      c.strokeStyle = "#39d0d8"; c.fillStyle = "rgba(57,208,216,.15)"; c.lineWidth = 1.6; c.setLineDash([4, 3]);
      c.font = "11px -apple-system, system-ui, sans-serif"; c.textAlign = "left"; c.textBaseline = "bottom";
      for (const sh of this.suggestion) {
        if (sh.kind === "circle") {
          const [sx, sy] = this.toScreen(sh.x, sh.y);
          c.beginPath(); c.arc(sx, sy, Math.max(3, sh.r * z), 0, 2 * Math.PI); c.fill(); c.stroke();
        } else if (sh.kind === "rect") {
          const [a, b] = this.toScreen(sh.x0, sh.y0), [d, e] = this.toScreen(sh.x1, sh.y1);
          c.fillRect(a, b, d - a, e - b); c.strokeRect(a, b, d - a, e - b);
        } else if (sh.kind === "point") {
          const [sx, sy] = this.toScreen(sh.x, sh.y);
          c.setLineDash([]); c.beginPath(); c.moveTo(sx - 7, sy); c.lineTo(sx + 7, sy); c.moveTo(sx, sy - 7); c.lineTo(sx, sy + 7); c.stroke(); c.setLineDash([4, 3]);
        } else if (sh.kind === "arrow") {
          const [a, b] = this.toScreen(sh.x0, sh.y0), [d, e] = this.toScreen(sh.x1, sh.y1);
          c.setLineDash([]); c.beginPath(); c.moveTo(a, b); c.lineTo(d, e); c.stroke();
          const ang = Math.atan2(e - b, d - a);
          c.beginPath(); c.moveTo(d, e); c.lineTo(d - 9 * Math.cos(ang - 0.4), e - 9 * Math.sin(ang - 0.4)); c.lineTo(d - 9 * Math.cos(ang + 0.4), e - 9 * Math.sin(ang + 0.4)); c.closePath(); c.fillStyle = "#39d0d8"; c.fill(); c.fillStyle = "rgba(57,208,216,.15)"; c.setLineDash([4, 3]);
        }
        if (sh.label) {
          const [sx, sy] = this.toScreen(sh.lx ?? sh.x ?? sh.x1, sh.ly ?? sh.y ?? sh.y0);
          c.fillStyle = "#39d0d8"; c.fillText(sh.label, sx + 8, sy - 6); c.fillStyle = "rgba(57,208,216,.15)";
        }
      }
      c.restore();
    }
    if (this.region) {
      const [x0, y0, x1, y1] = this.region;
      const [a, b] = this.toScreen(Math.min(x0, x1), Math.min(y0, y1)), [d, e] = this.toScreen(Math.max(x0, x1), Math.max(y0, y1));
      c.fillStyle = "rgba(77,163,255,.10)"; c.fillRect(a, b, d - a, e - b);
      c.lineWidth = 1.5; c.strokeStyle = "#4da3ff"; c.strokeRect(a, b, d - a, e - b);
      c.font = "11px ui-monospace, Menlo, monospace"; c.fillStyle = "#4da3ff"; c.textAlign = "left"; c.textBaseline = "bottom";
      c.fillText(`${Math.abs(x1 - x0).toFixed(2)} × ${Math.abs(y1 - y0).toFixed(2)} mm`, a + 2, b - 3);
    }
    // scale bar
    const nice = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100];
    const len = nice.find((L) => L * z >= 60) || 100;
    const px = len * z;
    c.fillStyle = "rgba(216,221,227,.85)"; c.fillRect(14, this.cssH - 18, px, 2);
    c.fillRect(14, this.cssH - 23, 1, 7); c.fillRect(14 + px - 1, this.cssH - 23, 1, 7);
    c.font = "11px ui-monospace, Menlo, monospace"; c.textAlign = "left"; c.textBaseline = "bottom";
    c.fillText(`${len} mm`, 18, this.cssH - 22);
  }

  // ---------------------------------------------------------------- events
  _bindEvents() {
    const el = this.el;
    let drag = null;
    el.addEventListener("wheel", (e) => {
      if (!this.scene) return;
      e.preventDefault();
      this._anim = null;
      const r = el.getBoundingClientRect();
      const px = e.clientX - r.left, py = e.clientY - r.top;
      const [bx, by] = this.toBoard(px, py);
      const k = Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0018) * (e.deltaMode === 1 ? 16 : 1));
      const zoom = Math.min(Math.max(this.view.zoom * k, 0.2), 2000);
      // keep the board point under the cursor fixed
      this.view = { zoom, cx: bx - (px - this.cssW / 2) / zoom, cy: by - (py - this.cssH / 2) / zoom };
      this._publish();
      this.render();
    }, { passive: false });
    el.addEventListener("mousedown", (e) => {
      if (e.button !== 0 || !this.scene) return;
      this._anim = null;
      const r = el.getBoundingClientRect();
      const px = e.clientX - r.left, py = e.clientY - r.top;
      if (this.drawMode) {
        const [bx, by] = this.toBoard(px, py);
        drag = { mode: "rect", x0: bx, y0: by };
        this.region = [bx, by, bx, by];
      } else {
        drag = { mode: "pan", sx: e.clientX, sy: e.clientY, cx: this.view.cx, cy: this.view.cy, moved: false };
        el.classList.add("panning");
      }
      e.preventDefault();
    });
    window.addEventListener("mousemove", (e) => {
      const r = el.getBoundingClientRect();
      const px = e.clientX - r.left, py = e.clientY - r.top;
      if (drag && drag.mode === "pan") {
        const dx = e.clientX - drag.sx, dy = e.clientY - drag.sy;
        if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
        this.view = { ...this.view, cx: drag.cx - dx / this.view.zoom, cy: drag.cy - dy / this.view.zoom };
        this._publish();
        this.render();
      } else if (drag && drag.mode === "rect") {
        const [bx, by] = this.toBoard(px, py);
        this.region = [drag.x0, drag.y0, bx, by];
        this.render();
      }
      if (px >= 0 && py >= 0 && px <= this.cssW && py <= this.cssH && this.scene && this.cb.onHover) {
        const [bx, by] = this.toBoard(px, py);
        this.cb.onHover(bx, by);
      }
    });
    window.addEventListener("mouseup", (e) => {
      if (!drag) return;
      const d = drag; drag = null;
      el.classList.remove("panning");
      if (d.mode === "rect") {
        const [x0, y0, x1, y1] = this.region;
        if (Math.abs(x1 - x0) < 0.2 || Math.abs(y1 - y0) < 0.2) { this.region = null; this.render(); return; }
        this.region = [Math.min(x0, x1), Math.min(y0, y1), Math.max(x0, x1), Math.max(y0, y1)];
        this.render();
        if (this.cb.onRegion) this.cb.onRegion(this.region);
      } else if (!d.moved && this.cb.onClick) {
        const r = el.getBoundingClientRect();
        const px = e.clientX - r.left, py = e.clientY - r.top;
        const pos = this._markerPositions();
        for (const m of this.markers) {
          const [sx, sy] = pos.get(m);
          if (Math.hypot(sx - px, sy - py) < 11) { this.cb.onClick({ marker: m }); return; }
        }
        const [bx, by] = this.toBoard(px, py);
        this.cb.onClick({ x: bx, y: by, pad: this.padAt(bx, by) });
      }
    });
  }
}
