"use strict";
/* LINE 7 telemetry dashboard. No libraries: two canvas charts, two tables, one live stream. */

const $ = (id) => document.getElementById(id);
const COLORS = { abs_365: "#1b5faa", abs_460: "#8aa0b8", loadcell_disp: "#0f766e", loadcell_arm: "#6b7fa8",
  brightness_l: "#6d3fa0", motion: "#6d3fa0", conductivity: "#a8327d", cond_temp: "#9a6b2f" };
const REF_GREY = "#9aa8b8", FLAG = "#b45309", UV = "#1b5faa";

const S = {
  cfg: null,
  run: null,            // run meta of what is on screen
  following: false,     // true while showing the live run
  series: {},           // "sensor/channel" -> {t:[], v:[], q:[]}
  peaks: [],
  doses: {},            // sensor -> [events]
  condEvents: [],       // rises in the conductivity
  duration: 0,
  playhead: 0,          // review mode only
  playing: false,
  buffer: null,         // live messages held while a run loads
  health: {},
  hoverPeak: null,
  condHover: null,
};
const UI = { fmocView: "trace", fmocMetric: "fwhm_s", lcView: "time", lcMetric: "net", lcShow: "loadcell_disp", camView: "bright", condView: "cond", condDelay: null };

/* ---------- helpers ---------- */
function fmtT(s) {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0");
}
const fmt = (x, d) => (x === null || x === undefined || Number.isNaN(x)) ? "-" : Number(x).toFixed(d);
function lowerBound(a, x) { let lo = 0, hi = a.length; while (lo < hi) { const m = (lo + hi) >> 1; if (a[m] < x) lo = m + 1; else hi = m; } return lo; }
function el(tag, attrs, text) { const e = document.createElement(tag); for (const k in (attrs || {})) e.setAttribute(k, attrs[k]); if (text !== undefined) e.textContent = text; return e; }
function niceStep(raw) { const p = Math.pow(10, Math.floor(Math.log10(raw))); const f = raw / p; return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p; }
function median(a) { const b = a.slice().sort((x, y) => x - y); const n = b.length; return n ? (n % 2 ? b[(n - 1) / 2] : (b[n / 2 - 1] + b[n / 2]) / 2) : null; }
const TIME_STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200];

const scaleOf = (sensor) => (S.cfg.loadcells[sensor] || {}).scale || 1;
const unitOf = (sensor) => (S.cfg.loadcells[sensor] || {}).unit || "";
const labelOf = (sensor) => (S.cfg.loadcells[sensor] || {}).label || sensor;

/* x-axis tick makers: each returns [{v, label}] */
function timeTicks(x0, x1, wpx) {
  const want = (x1 - x0) / Math.max(2, Math.floor(wpx / 90));
  const xs = TIME_STEPS.find((s) => s >= want) || TIME_STEPS[TIME_STEPS.length - 1], out = [];
  for (let t = Math.ceil(x0 / xs) * xs; t <= x1 + 1e-9; t += xs) out.push({ v: t, label: fmtT(t) });
  return out;
}
function secTicks(x0, x1, wpx) {
  const want = (x1 - x0) / Math.max(2, Math.floor(wpx / 80));
  const xs = [1, 2, 5, 10, 20, 30, 60, 120, 300].find((s) => s >= want) || 600, out = [];
  for (let t = Math.ceil(x0 / xs) * xs; t <= x1 + 1e-9; t += xs) out.push({ v: t, label: (t < 0 ? "-" : "") + Math.abs(t) + " s" });
  return out;
}
function cycleTicks(x0, x1, wpx) {
  const step = Math.max(1, Math.ceil((x1 - x0) / Math.max(2, Math.floor(wpx / 40)))), out = [];
  for (let n = Math.ceil(x0); n <= x1; n += step) if (n >= 1) out.push({ v: n, label: String(n) });
  return out;
}

/* ---------- chart ---------- */
class Chart {
  constructor(box, base) {
    this.box = box; this.canvas = box.querySelector("canvas"); this.tip = box.querySelector(".tip");
    this.base = base; this.o = base; this.series = []; this.bands = []; this.hl = []; this.xr = [0, 60]; this.hoverT = null;
    this.ctx = this.canvas.getContext("2d");
    new ResizeObserver(() => this.draw()).observe(box);
    this.zoom = null; this.fullXr = [0, 60]; this.viewKey = null; this._k = null; this.drag = null;
    /* zoom controls: buttons, Ctrl + mouse wheel (or trackpad pinch), drag to pan, double-click to reset */
    this.bar = el("div", { class: "zoombar" });
    const mk = (txt, title, fn) => { const b = el("button", { type: "button", title, "aria-label": title }, txt); b.addEventListener("click", fn); this.bar.append(b); return b; };
    mk("\u2212", "Zoom out", () => this.zoomBy(1.6));
    mk("+", "Zoom in", () => this.zoomBy(1 / 1.6));
    this.resetBtn = mk("Reset", "Back to the full view", () => this.resetZoom());
    box.append(this.bar); this.updateBar();
    this.canvas.addEventListener("wheel", (e) => {
      if (!(e.ctrlKey || e.metaKey)) return;                    // plain wheel keeps scrolling the page
      e.preventDefault(); const r = this.canvas.getBoundingClientRect();
      this.zoomBy(e.deltaY < 0 ? 1 / 1.25 : 1.25, e.clientX - r.left);
    }, { passive: false });
    this.canvas.addEventListener("dblclick", () => this.resetZoom());
    this.canvas.addEventListener("mousedown", (e) => { if (this.zoom) { this.drag = { x: e.clientX, xr: this.xr.slice() }; this.canvas.style.cursor = "grabbing"; this.tip.hidden = true; } });
    window.addEventListener("mouseup", () => { if (this.drag) { this.drag = null; this.canvas.style.cursor = this.zoom ? "grab" : ""; } });
    this.canvas.addEventListener("mousemove", (e) => {
      if (this.drag) { this.panTo(e.clientX); return; }
      const r = this.canvas.getBoundingClientRect(); this.hover(e.clientX - r.left, e.clientY - r.top);
    });
    this.canvas.addEventListener("mouseleave", () => { this.hoverT = null; this.tip.hidden = true; this.draw(); });
  }
  updateBar() { this.resetBtn.disabled = !this.zoom; this.canvas.style.cursor = this.zoom ? "grab" : ""; }
  resetZoom() { this.zoom = null; this.xr = this.fullXr; this.updateBar(); this.draw(); }
  /* factor < 1 zooms in, > 1 zooms out, around pixel px (or the middle). Only the time axis zooms; the value axis refits. */
  zoomBy(factor, px) {
    const g = this.geom(), [a, b] = this.xr, full = this.fullXr, fullSpan = full[1] - full[0];
    const centre = px === undefined ? (a + b) / 2 : a + (Math.min(Math.max(px, g.l), g.w - g.r) - g.l) / (g.w - g.l - g.r) * (b - a);
    let span = (b - a) * factor;
    if (span >= fullSpan * 0.999) { this.resetZoom(); return; }
    span = Math.max(span, fullSpan / 400);
    let na = centre - (centre - a) * (span / (b - a)), nb = na + span;
    if (na < full[0]) { nb += full[0] - na; na = full[0]; }
    if (nb > full[1]) { na -= nb - full[1]; nb = full[1]; }
    this.zoom = [na, nb]; this.xr = this.zoom; this.updateBar(); this.draw();
  }
  panTo(clientX) {
    const g = this.geom(), d = this.drag, span = d.xr[1] - d.xr[0], full = this.fullXr;
    let na = d.xr[0] - (clientX - d.x) / (g.w - g.l - g.r) * span, nb = na + span;
    if (na < full[0]) { nb += full[0] - na; na = full[0]; }
    if (nb > full[1]) { na -= nb - full[1]; nb = full[1]; }
    this.zoom = [na, nb]; this.xr = this.zoom; this.draw();
  }
  /* series: [{label,color,t,v,q,n,k,lw,alpha,pc}], bands: peak shading, hl: horizontal reference lines, view: option overrides */
  set(series, bands, xr, hl, view) {
    this.o = Object.assign({}, this.base, view || {});
    this.series = series; this.bands = bands || []; this.hl = hl || [];
    if (this.viewKey !== this._k) { this._k = this.viewKey; this.zoom = null; this.updateBar(); }   // a different view has a different time axis
    this.fullXr = xr; this.xr = this.zoom || xr; this.draw();
  }
  geom() { const w = this.canvas.clientWidth, h = this.canvas.clientHeight; return { w, h, l: this.o.yLeft || 52, r: 14, t: 22, b: 24 }; }
  yRange() {
    let lo = Infinity, hi = -Infinity;
    for (const s of this.series) {
      const a = lowerBound(s.t, this.xr[0]), b = Math.min(s.n, lowerBound(s.t, this.xr[1] + 1e-9));
      const skipTo = this.o.skipS && s.n ? s.t[0] + this.o.skipS : -Infinity;      // start-up readings do not set the scale
      for (let i = a; i < b; i++) if (s.q[i] === "ok" && s.t[i] >= skipTo) { const v = s.v[i] * s.k - (s.off || 0); if (v < lo) lo = v; if (v > hi) hi = v; }
    }
    for (const h of this.hl) { if (h.y < lo) lo = h.y; if (h.y > hi) hi = h.y; }
    if (!isFinite(lo)) { lo = 0; hi = 1; }
    if (this.o.zero) lo = Math.min(0, lo);
    const span = Math.max(hi - lo, this.o.minSpan);
    const pad = span * 0.08;
    return [this.o.zero ? lo : lo - pad, lo + span + pad];
  }
  draw() {
    const g = this.geom(); if (!g.w || !g.h) return;
    const dpr = window.devicePixelRatio || 1;
    if (this.canvas.width !== Math.round(g.w * dpr) || this.canvas.height !== Math.round(g.h * dpr)) { this.canvas.width = Math.round(g.w * dpr); this.canvas.height = Math.round(g.h * dpr); }
    const c = this.ctx; c.setTransform(dpr, 0, 0, dpr, 0, 0); c.clearRect(0, 0, g.w, g.h);
    const [x0, x1] = this.xr, [y0, y1] = this.yRange();
    const X = (t) => g.l + (t - x0) / (x1 - x0 || 1) * (g.w - g.l - g.r);
    const Y = (v) => g.h - g.b - (v - y0) / (y1 - y0 || 1) * (g.h - g.t - g.b);
    this._X = X; this._Y = Y; this._g = g;
    const FONT = "'Segoe UI Variable Text','Segoe UI',system-ui,sans-serif";
    c.font = "12px " + FONT; c.textBaseline = "middle";
    if (this.o.strips) { this.drawStrips(c, g, X, FONT); return; }
    // grid and y labels
    const ys = this.o.yStep || niceStep((y1 - y0) / 4);
    c.strokeStyle = "#e7ebf0"; c.fillStyle = "#5d6b7b"; c.lineWidth = 1; c.textAlign = "right";
    for (let v = Math.ceil(y0 / ys) * ys; v <= y1 + 1e-9; v += ys) {
      const y = Math.round(Y(v)) + 0.5; c.beginPath(); c.moveTo(g.l, y); c.lineTo(g.w - g.r, y); c.stroke();
      c.fillText(this.o.yFmt(v), g.l - 8, y);
    }
    // x ticks
    c.textAlign = "center"; c.textBaseline = "top";
    for (const tk of (this.o.xTicks || timeTicks)(x0, x1, g.w - g.l - g.r)) {
      const x = Math.round(X(tk.v)) + 0.5; c.beginPath(); c.moveTo(x, g.h - g.b); c.lineTo(x, g.h - g.b + 4); c.stroke(); c.fillText(tk.label, x, g.h - g.b + 7);
    }
    c.save(); c.beginPath(); c.rect(g.l, g.t - 14, g.w - g.l - g.r, g.h - g.t - g.b + 14); c.clip();
    // peak bands
    for (const b of this.bands) {
      if (b.t1 < x0 || b.t0 > x1) continue;
      const xa = X(b.t0), xb = Math.max(X(b.t1), xa + 2);
      c.fillStyle = b.hot ? "rgba(27,95,170,0.16)" : "rgba(27,95,170,0.07)"; c.fillRect(xa, g.t, xb - xa, g.h - g.t - g.b);
      c.fillStyle = b.flag ? FLAG : "#5d6b7b"; c.textAlign = "center"; c.textBaseline = "alphabetic"; c.fillText(String(b.n), (xa + xb) / 2, g.t - 4);
    }
    // reference lines
    for (const h of this.hl) {
      const y = Math.round(Y(h.y)) + 0.5;
      c.strokeStyle = h.color || "#8896a6"; c.setLineDash([5, 4]); c.lineWidth = 1.2; c.beginPath(); c.moveTo(g.l, y); c.lineTo(g.w - g.r, y); c.stroke(); c.setLineDash([]);
      c.fillStyle = h.color || "#5d6b7b"; c.textAlign = h.left ? "left" : "right"; c.textBaseline = "bottom";
      c.fillText(h.label, h.left ? g.l + 6 : g.w - g.r - 4, y + (h.below ? 14 : -3));
    }
    // lines and points
    c.lineJoin = "round";
    for (const s of this.series) {
      c.globalAlpha = s.alpha === undefined ? 1 : s.alpha; c.strokeStyle = s.color; c.lineWidth = s.lw || 1.6; c.beginPath(); let pen = false;
      const a = Math.max(0, lowerBound(s.t, x0) - 1), b = Math.min(s.n, lowerBound(s.t, x1) + 1);
      let lastT = null;
      for (let i = a; i < b; i++) {
        if (s.q[i] !== "ok") { pen = false; continue; }
        if (lastT !== null && s.t[i] - lastT > (this.o.gapS || 8)) pen = false;      // a pause in the readings is a gap, not a straight line
        lastT = s.t[i];
        const x = X(s.t[i]), y = Y(s.v[i] * s.k - (s.off || 0));
        if (pen) c.lineTo(x, y); else { c.moveTo(x, y); pen = true; }
      }
      if (!s.noLine && (!this.o.dots || s.n > 1)) c.stroke();
      if (this.o.dots) {
        for (let i = a; i < b; i++) {
          if (s.q[i] !== "ok") continue;
          c.fillStyle = (s.pc && s.pc[i]) || s.color; c.beginPath(); c.arc(X(s.t[i]), Y(s.v[i] * s.k - (s.off || 0)), 4, 0, 6.2832); c.fill();
        }
      }
      c.globalAlpha = 1;
    }
    c.restore();
    // hover line
    if (this.hoverT !== null && this.o.tooltip !== false) { const x = Math.round(X(this.hoverT)) + 0.5; c.strokeStyle = "#8896a6"; c.setLineDash([3, 3]); c.beginPath(); c.moveTo(x, g.t); c.lineTo(x, g.h - g.b); c.stroke(); c.setLineDash([]); }
    // empty state
    if (!this.series.some((s) => s.n > 0)) { c.fillStyle = "#5d6b7b"; c.textAlign = "center"; c.textBaseline = "middle"; c.font = "14px " + FONT; c.fillText(this.o.empty, g.l + (g.w - g.l - g.r) / 2, g.h / 2); }
  }
  /* Rows of coloured segments, one row per kind of thing: [{label, segs:[{t0, t1, color, ink, text}]}] */
  drawStrips(c, g, X, FONT) {
    const [x0, x1] = this.xr, rows = this.o.strips, gap = 6, top = g.t + 4, xr_ = g.w - g.r;
    const rowH = Math.max(14, Math.min(34, Math.floor((g.h - g.t - g.b - 8 - gap * (rows.length - 1)) / rows.length)));
    c.textAlign = "center"; c.textBaseline = "top"; c.strokeStyle = "#e7ebf0"; c.fillStyle = "#5d6b7b"; c.lineWidth = 1;
    for (const tk of (this.o.xTicks || timeTicks)(x0, x1, g.w - g.l - g.r)) {
      const x = Math.round(X(tk.v)) + 0.5; c.beginPath(); c.moveTo(x, g.h - g.b); c.lineTo(x, g.h - g.b + 4); c.stroke(); c.fillText(tk.label, x, g.h - g.b + 7);
    }
    rows.forEach((r, i) => {
      const y = top + i * (rowH + gap);
      c.fillStyle = "#f2f4f7"; c.beginPath(); c.roundRect(g.l, y, xr_ - g.l, rowH, 6); c.fill();
      c.fillStyle = "#1d2733"; c.font = "12px " + FONT; c.textAlign = "right"; c.textBaseline = "middle"; c.fillText(r.label, g.l - 10, y + rowH / 2);
      c.save(); c.beginPath(); c.rect(g.l, y, xr_ - g.l, rowH); c.clip();
      for (const sg of r.segs) {
        if (sg.t1 < x0 || sg.t0 > x1) continue;
        const xa = X(Math.max(sg.t0, x0)), xb = Math.max(X(Math.min(sg.t1, x1)), xa + 2);
        c.fillStyle = sg.color; c.fillRect(xa, y, xb - xa, rowH);
        if (sg.text && xb - xa > c.measureText(sg.text).width + 6) { c.fillStyle = sg.ink || "#fff"; c.font = "12px " + FONT; c.textAlign = "center"; c.textBaseline = "middle"; c.fillText(sg.text, (xa + xb) / 2, y + rowH / 2); }
      }
      c.restore();
    });
    if (this.hoverT !== null && this.o.tooltip !== false) { const x = Math.round(X(this.hoverT)) + 0.5; c.strokeStyle = "#1d2733"; c.setLineDash([3, 3]); c.beginPath(); c.moveTo(x, g.t); c.lineTo(x, g.h - g.b); c.stroke(); c.setLineDash([]); }
    if (!rows.some((r) => r.segs.length)) { c.fillStyle = "#5d6b7b"; c.textAlign = "center"; c.textBaseline = "middle"; c.font = "14px " + FONT; c.fillText(this.o.empty, g.l + (g.w - g.l - g.r) / 2, g.h / 2); }
  }
  hover(px) {
    if (!this._g || this.o.tooltip === false) return; const g = this._g;
    if (px < g.l || px > g.w - g.r) { this.hoverT = null; this.tip.hidden = true; this.draw(); return; }
    const t = this.xr[0] + (px - g.l) / (g.w - g.l - g.r) * (this.xr[1] - this.xr[0]);
    this.hoverT = t;
    if (this.o.strips) {
      const lines = [];
      for (const r of this.o.strips) {
        const sg = r.segs.find((x) => t >= x.t0 && t < x.t1);
        const on = r.label === "Bubbles" ? "Bubbles <b>" + (sg ? "present" : "none") + "</b>" : null;
        if (on) lines.push(on);
        else if (sg) lines.push('<span style="color:' + sg.color + '">&#9632;</span> <b>' + r.label + "</b> since " + fmtT(Math.max(0, sg.t0 + 0.5)) + " (" + Math.round(sg.t1 - sg.t0) + " s)");
      }
      if (!lines.some((l) => l.includes("since"))) lines.unshift("No usable frame");
      this.tip.innerHTML = "<div>" + (this.o.xFmt ? this.o.xFmt(t) : fmtT(t)) + "</div>" + lines.join("<br>");
      this.tip.hidden = false;
      const tw = this.tip.offsetWidth; this.tip.style.left = Math.min(Math.max(px + 12, 0), g.w - tw - 4) + "px"; this.tip.style.top = "6px";
      this.draw(); return;
    }
    const lines = [];
    const tol = this.o.dots ? 0.6 : Math.max(5, (this.xr[1] - this.xr[0]) / 40);
    for (const s of this.series) {
      if (!s.n) continue;
      let i = lowerBound(s.t, t); if (i >= s.n) i = s.n - 1; if (i > 0 && Math.abs(s.t[i - 1] - t) < Math.abs(s.t[i] - t)) i--;
      if (Math.abs(s.t[i] - t) > tol) continue;
      lines.push('<span style="color:' + s.color + '">&#9632;</span> ' + s.label + " <b>" + this.o.vFmt(s.v[i] * s.k - (s.off || 0)) + "</b>");
    }
    const head = this.o.xFmt ? this.o.xFmt(t) : fmtT(t);
    this.tip.innerHTML = "<div>" + head + "</div>" + lines.join("<br>");
    this.tip.hidden = false;
    const tw = this.tip.offsetWidth; this.tip.style.left = Math.min(Math.max(px + 12, 0), g.w - tw - 4) + "px"; this.tip.style.top = "6px";
    this.draw();
  }
}

const AU = () => (S.cfg ? S.cfg.fmoc.unit : "");
const fmocChart = new Chart($("fmocChart"), { zero: true, minSpan: 0.2, yFmt: (v) => v.toFixed(2), vFmt: (v) => v.toFixed(3) + " " + AU(), empty: "No Fmoc-UV data in this run" });
const lcChart = new Chart($("lcChart"), { zero: false, minSpan: 2, yFmt: (v) => (Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(1)), vFmt: (v) => v.toFixed(2), empty: "No load cell data in this run" });

const condChart = new Chart($("condChart"), { zero: true, minSpan: 20, yFmt: (v) => v.toFixed(0), vFmt: (v) => v.toFixed(2) + " \u00b5S/cm", empty: "No conductivity data in this run", gapS: 5 });
const camChart = new Chart($("camChart"), { zero: true, minSpan: 20, yFmt: (v) => v.toFixed(0), vFmt: (v) => v.toFixed(1), empty: "No camera data in this run" });

/* ---------- data views ---------- */
const cutoff = () => (S.following ? Infinity : S.playhead);
function visibleCount(s) { return lowerBound(s.t, cutoff() + 1e-9); }
function winRange(tmax) {
  const w = Number($("winSel").value);
  if (!w) return [0, Math.max(tmax, 60)];
  return [Math.max(0, tmax - w), Math.max(tmax, w)];
}
function curTime() {
  let m = 0;
  for (const k in S.series) { const s = S.series[k]; const n = visibleCount(s); if (n) m = Math.max(m, s.t[n - 1]); }
  return S.following ? m : Math.max(S.playhead, 0);
}
function legendItem(color, text) { const sp = el("span"); const i = el("i"); i.style.background = color; sp.append(i, document.createTextNode(text)); return sp; }

/* Fmoc: peak series aligned at each peak's start, baseline removed */
function overlaySeries(peaks) {
  const s = S.series[S.cfg.fmoc.sensor + "/" + S.cfg.fmoc.primary]; if (!s) return [];
  const ref = S.cfg.fmoc.ref_cycles || 3, out = [];
  for (const p of peaks) {
    const a = lowerBound(s.t, p.t_start - 5), b = Math.min(s.t.length, lowerBound(s.t, p.t_end + 5)), t = [], v = [], q = [];
    for (let i = a; i < b; i++) {
      // same 3-point median the analysis uses, so a single-sample spike does not show as a spike
      const lo = Math.max(a, i - 1), hi = Math.min(b - 1, i + 1);
      const m = median([s.v[lo], s.v[i], s.v[hi]]);
      t.push(s.t[i] - p.t_start); v.push(m - p.baseline); q.push(s.q[i]);
    }
    const flagged = p.flags.length > 0, isRef = p.n <= ref, hot = S.hoverPeak === p.n;
    out.push({ label: "Cycle " + p.n, color: flagged ? FLAG : isRef ? REF_GREY : UV, t, v, q, n: t.length, k: 1, lw: hot ? 3 : (isRef ? 2 : 1.4), alpha: hot ? 1 : (isRef ? 1 : 0.55), z: hot ? 2 : isRef ? 1 : 0 });
  }
  out.sort((x, y) => x.z - y.z);               // reference cycles and the hovered cycle draw on top
  return out;
}

const METRICS = {
  fwhm_s: { label: "Width at half height", unit: "s", d: 1 },
  area: { label: "Area", unit: null, d: 2 },
  height: { label: "Height", unit: null, d: 3 },
};
function metricUnit(key) { return key === "fwhm_s" ? "s" : key === "area" ? AU() + " s" : AU(); }

/* Fmoc: one measure against cycle number, with the first-cycles reference and the flag limit */
function cycleSeries(peaks, key) {
  const pts = peaks.filter((p) => p[key] !== null && p[key] !== undefined);
  const t = pts.map((p) => p.n), v = pts.map((p) => p[key]), q = pts.map(() => "ok"), pc = pts.map((p) => (p.flags.length ? FLAG : UV));
  const hl = [], ref = S.cfg.fmoc.ref_cycles || 3;
  const base = median(peaks.slice(0, ref).map((p) => p[key]).filter((x) => x !== null && x !== undefined));
  if (peaks.length >= ref && base !== null) {
    hl.push({ y: base, label: "first " + ref + " cycles", color: "#8896a6", left: true, below: key === "fwhm_s" });
    if (key === "fwhm_s") hl.push({ y: base * (S.cfg.fmoc.broaden_ratio || 1.2), label: "flagged above", color: FLAG });
    if (key === "area") hl.push({ y: base * (S.cfg.fmoc.area_ratio || 0.5), label: "flagged below", color: FLAG });
  }
  return { series: [{ label: METRICS[key].label, color: UV, t, v, q, n: t.length, k: 1, lw: 1.4, alpha: 0.7, pc }], hl };
}

function renderFmoc(xr, fs, peaks) {
  const box = $("fmocLegend");
  if (UI.fmocView === "overlay") {
    const series = overlaySeries(peaks);
    const maxLen = Math.max(30, ...peaks.map((p) => p.t_end - p.t_start + 5));
    fmocChart.set(series, [], [-5, maxLen], [], { tooltip: false, xTicks: secTicks, xFmt: (t) => Math.round(t) + " s", empty: "Overlay appears once a cycle has finished" });
    const items = [legendItem(REF_GREY, "First " + (S.cfg.fmoc.ref_cycles || 3) + " cycles"), legendItem(UV, "Later cycles")];
    if (peaks.some((p) => p.flags.length)) items.push(legendItem(FLAG, "Flagged cycles"));
    items.push(el("span", {}, "Each curve starts at its own peak start, with the baseline removed. Hover a table row to highlight a cycle."));
    box.replaceChildren(...items);
  } else if (UI.fmocView === "cycles") {
    const m = UI.fmocMetric, r = cycleSeries(peaks, m), u = metricUnit(m);
    fmocChart.set(r.series, [], [0.5, Math.max(peaks.length, 6) + 0.5], r.hl, {
      zero: true, minSpan: m === "fwhm_s" ? 4 : m === "area" ? 2 : 0.2, dots: true, tooltip: true, xTicks: cycleTicks,
      xFmt: (t) => "Cycle " + Math.round(t), yFmt: (v) => v.toFixed(m === "height" ? 2 : 1), vFmt: (v) => v.toFixed(METRICS[m].d) + " " + u,
      empty: "Cycle values appear once a cycle has finished",
    });
    box.replaceChildren(legendItem(UV, METRICS[m].label + " (" + u + "), one point per cycle"), el("span", {}, "Orange points are flagged cycles."));
  } else {
    fmocChart.set(fs, peaks.map((p) => ({ n: p.n, t0: p.t_start, t1: p.t_end, flag: p.flags.length > 0, hot: S.hoverPeak === p.n })), xr, [], { skipS: STARTUP_S, tooltip: true, xFmt: fmtT, xTicks: timeTicks, dots: false, zero: true, minSpan: 0.2, yFmt: (v) => v.toFixed(2), vFmt: (v) => v.toFixed(3) + " " + AU(), empty: "No Fmoc-UV data in this run" });
    const items = fs.map((s) => legendItem(s.color, s.label + " absorbance (" + AU() + ")"));
    const main = fs.find((s) => s.key === S.cfg.fmoc.primary);
    if (main && startupSpike(main)) items.push(el("span", {}, "The first " + STARTUP_S + " s (detector start-up) are not used to scale the chart, so the start-up spike runs off the top."));
    box.replaceChildren(...items);
  }
}
const STARTUP_S = 10;
function startupSpike(s) {
  let early = -Infinity, late = -Infinity;
  for (let i = 0; i < visibleCount(s); i++) { if (s.q[i] !== "ok") continue; if (s.t[i] < s.t[0] + STARTUP_S) early = Math.max(early, s.v[i]); else late = Math.max(late, s.v[i]); }
  return isFinite(early) && isFinite(late) && early > late * 1.5 + 0.1;
}

/* Load cell: for each dose, the weight change against time since the rise began */
function doseProfile(sensor, ev) {
  const s = S.series[sensor + "/weight_raw"]; if (!s || !s.t.length) return null;
  const net = ev.net, tol = Math.max(3, 0.02 * Math.abs(net));
  const iEnd = Math.min(lowerBound(s.t, ev.t), s.t.length - 1);
  let i0 = Math.max(0, iEnd - 60);
  for (let i = iEnd; i >= 0; i--) if (s.q[i] === "ok" && Math.abs(s.v[i] - ev.from) <= tol) { i0 = i; break; }
  const iStop = Math.min(s.t.length, lowerBound(s.t, ev.t + 3));
  let t5 = null, t95 = null;
  for (let i = i0; i < iStop; i++) {
    if (s.q[i] !== "ok") continue;
    const d = (s.v[i] - ev.from) / net;
    if (t5 === null && d >= 0.05) t5 = s.t[i];
    if (t95 === null && d >= 0.95) { t95 = s.t[i]; break; }
  }
  if (t5 === null) t5 = s.t[i0];
  const t = [], v = [], q = [];
  for (let i = Math.max(0, i0 - 3); i < iStop; i++) { t.push(s.t[i] - t5); v.push(s.v[i] - ev.from); q.push(s.q[i]); }
  const dur = t95 !== null && t95 - t5 >= 0.3 ? t95 - t5 : null;      // a weight that arrives in one step has no fill time
  return { t, v, q, dur, rate: dur && dur > 0 ? 0.9 * net / dur * scaleOf(sensor) : null };
}
function doseRows() {
  const rows = [];
  for (const sensor in S.doses) for (const d of S.doses[sensor]) if (d.t <= cutoff()) rows.push({ sensor, d });
  rows.sort((a, b) => a.d.t - b.d.t);
  return rows;
}

/* Load cell: one measure of every dose against dose number, with the run's mean and 3-sigma limits.
   Shows drift or an odd dose; the curves view shows the shape of each dose, this shows how alike they are. */
const LC_METRICS = {
  net: { label: "Weight added", unit: (s) => unitOf(s), d: 2 },
  fill: { label: "Fill time", unit: () => "s", d: 1 },
  rate: { label: "Fill rate", unit: (s) => unitOf(s) + "/s", d: 2 },
};
const SIGMA_MIN_DOSES = 5;                       // limits are only drawn once there are enough doses to mean something
function consistencySeries(rows, key) {
  const per = {};
  for (const { sensor, d } of rows) {
    if (d.kind !== "added") continue;
    const p = key === "net" ? null : doseProfile(sensor, d);
    const val = key === "net" ? d.net * scaleOf(sensor) : key === "fill" ? (p && p.dur) : (p && p.rate);
    (per[sensor] = per[sensor] || []).push(val === null || val === undefined ? null : val);
  }
  const series = [], hl = [], multi = Object.keys(per).length > 1;
  for (const sensor in per) {
    const vals = per[sensor], t = [], v = [];
    vals.forEach((x, i) => { if (x !== null) { t.push(i + 1); v.push(x); } });
    const color = COLORS[sensor] || "#0f766e", pc = v.map(() => color);
    if (v.length >= SIGMA_MIN_DOSES) {
      const mean = v.reduce((a, b) => a + b, 0) / v.length;
      const sd = Math.sqrt(v.reduce((a, b) => a + (b - mean) * (b - mean), 0) / (v.length - 1));
      const nm = multi ? labelOf(sensor) + " " : "";
      hl.push({ y: mean, label: nm + "mean", color: "#8896a6", left: true });
      if (sd > 0) {
        hl.push({ y: mean + 3 * sd, label: nm + "+3 sigma", color: FLAG, left: true });
        hl.push({ y: mean - 3 * sd, label: nm + "-3 sigma", color: FLAG, left: true, below: true });
        v.forEach((x, i) => { if (Math.abs(x - mean) > 3 * sd) pc[i] = FLAG; });
      }
    }
    series.push({ label: labelOf(sensor), color, t, v, q: v.map(() => "ok"), n: t.length, k: 1, lw: 1.2, alpha: 0.6, pc });
  }
  return { series, hl, count: Math.max(0, ...Object.values(per).map((a) => a.length)) };
}

function renderLoad(xr, ls, rows) {
  const box = $("lcLegend");
  if (UI.lcView === "consistency") {
    const m = UI.lcMetric, r = consistencySeries(rows, m), sensors = r.series.map((s) => s.label);
    const u = LC_METRICS[m].unit(Object.keys(S.cfg.loadcells)[0]);
    lcChart.set(r.series, [], [0.5, Math.max(r.count, 6) + 0.5], r.hl, {
      zero: true, minSpan: m === "rate" ? 0.2 : 1, dots: true, tooltip: true, xTicks: cycleTicks,
      xFmt: (t) => "Dose " + Math.round(t), yFmt: (v) => v.toFixed(m === "net" ? 1 : 2), vFmt: (v) => v.toFixed(LC_METRICS[m].d) + " " + u,
      empty: "Dose values appear once a dose has settled",
    });
    const items = r.series.map((s) => legendItem(s.color, s.label));
    items.push(el("span", {}, LC_METRICS[m].label + " (" + u + "), one point per dose. " +
      (r.hl.length ? "Orange points are outside the 3-sigma limits. The limits are provisional: they come from the doses so far, and about 20 are needed for them to be reliable." : "Mean and limits appear after " + SIGMA_MIN_DOSES + " doses, and are provisional until about 20.")));
    box.replaceChildren(...items);
  } else if (UI.lcView === "doses") {
    const series = [], used = new Set();
    for (const { sensor, d } of rows) {
      if (d.kind !== "added") continue;
      const p = doseProfile(sensor, d); if (!p) continue;
      used.add(sensor);
      series.push({ label: labelOf(sensor) + ", dose at " + fmtT(d.t), color: COLORS[sensor] || "#0f766e", t: p.t, v: p.v, q: p.q, n: p.t.length, k: scaleOf(sensor), lw: 1.4, alpha: 0.6 });
    }
    const maxT = Math.max(8, ...series.map((s) => s.t[s.t.length - 1] || 0)), minT = Math.min(-3, ...series.map((s) => s.t[0] || 0));
    lcChart.set(series, [], [minT, maxT + 2], [], { zero: true, tooltip: false, xTicks: secTicks, xFmt: (t) => Math.round(t) + " s", empty: "Dose curves appear once a dose has settled" });
    box.replaceChildren(...[...used].map((s) => legendItem(COLORS[s] || "#0f766e", labelOf(s))), el("span", {}, "Weight added since the rise began, one curve per dose."));
  } else {
    /* Cells sit at very different resting loads (a claw weighs kilograms, an empty cup grams), so on one shared
       scale the small cell looks flat. Default: each line shows the change from its own first reading. */
    const mode = UI.lcShow, rel = mode === "rel" || mode === "loadcell_arm";
    let shown = ls.filter((s) => mode === "rel" || mode === "abs" || s.key === mode);
    shown = shown.map((s) => {
      let off = 0;
      if (rel) { for (let i = 0; i < s.n; i++) if (s.q[i] === "ok") { off = s.v[i] * s.k; break; } }
      return Object.assign({}, s, { off });
    });
    lcChart.set(shown, [], xr, [], { tooltip: true, xFmt: fmtT, xTicks: timeTicks, zero: rel, minSpan: rel ? 5 : 2, yFmt: (v) => (Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(1)), vFmt: (v) => (rel && v > 0 ? "+" : "") + v.toFixed(2), empty: "No load cell data in this run" });
    box.replaceChildren(...shown.map((s) => legendItem(s.color, s.label + (rel ? " (change from its first reading, " : " (") + unitOf(s.key) + ")")));
  }
}

/* ---------- conductivity ---------- */
const condKey = (ch) => S.cfg.conductivity.sensor + "/" + ch;
const condUnit = (ch) => { const u = S.cfg.conductivity.channels[ch].unit; return u === "degC" ? "\u00b0C" : u.replace("uS", "\u00b5S"); };
function condSeries(ch) {
  const s = S.series[condKey(ch)]; if (!s) return null;
  return { key: ch, label: S.cfg.conductivity.channels[ch].label, color: COLORS[ch], t: s.t, v: s.v, q: s.q, n: visibleCount(s), k: 1 };
}
/* Each trace is drawn as a share of its own largest value in the shown time range, so their shapes can be compared. */
function normalised(ser, shift, label, color, lw, alpha) {
  const t = ser.t.map((x) => x + shift); let mx = 0;
  for (let i = 0; i < ser.n; i++) if (ser.q[i] === "ok" && ser.v[i] > mx) mx = ser.v[i];
  return { label, color, t, v: ser.v, q: ser.q, n: Math.min(ser.n, lowerBound(t, cutoff() + shift + 1e-9)), k: mx > 0 ? 100 / mx : 1, lw, alpha };
}
function renderCondOverlay(events) {
  const out = [], ref = S.series[condKey(S.cfg.conductivity.primary)]; if (!ref) return { out, maxLen: 30 };
  for (const p of events) {
    const a = lowerBound(ref.t, p.t_start - 5), b = Math.min(ref.t.length, lowerBound(ref.t, p.t_end + 5)), t = [], v = [], q = [];
    for (let i = a; i < b; i++) { t.push(ref.t[i] - p.t_start); v.push(ref.v[i] - p.baseline); q.push(ref.q[i]); }
    out.push({ label: "Rise " + p.n, color: S.condHover === p.n ? "#a8327d" : "#d49ac0", t, v, q, n: t.length, k: 1, lw: S.condHover === p.n ? 3 : 1.4, alpha: S.condHover === p.n ? 1 : 0.7, z: S.condHover === p.n ? 1 : 0 });
  }
  out.sort((x, y) => x.z - y.z);
  return { out, maxLen: Math.max(30, ...events.map((p) => p.t_end - p.t_start + 5)) };
}
function renderCond(xr) {
  const cfg = S.cfg.conductivity, v = UI.condView, legend = $("condLegend");
  condChart.viewKey = v;
  const base = { tooltip: true, xFmt: fmtT, xTicks: timeTicks, dots: false, gapS: 5 };
  if (v === "uv") {
    const c = condSeries(cfg.primary), u = S.series[S.cfg.fmoc.sensor + "/" + S.cfg.fmoc.primary];
    const delay = UI.condDelay === null ? (cfg.uv_delay_s || 0) : UI.condDelay;
    const series = [];
    if (u) series.push(normalised({ t: u.t, v: u.v, q: u.q, n: visibleCount(u) }, delay, "Fmoc-UV " + S.cfg.fmoc.channels[S.cfg.fmoc.primary].label + " (shifted)", UV, 1.4, 0.9));
    if (c) series.push(normalised(c, 0, "Conductivity", COLORS.conductivity, 1.8, 1));
    condChart.set(series, [], xr, [], Object.assign({}, base, { zero: true, minSpan: 100, yFmt: (x) => x.toFixed(0) + "%", vFmt: (x) => x.toFixed(0) + " % of its maximum" }));
    legend.replaceChildren(...series.map((s) => legendItem(s.color, s.label)), el("span", {}, "Each trace is scaled to its own maximum. The UV trace is moved later by the tubing delay so the two can be compared; set the delay until the first rises line up."));
  } else if (v === "rises") {
    const o = renderCondOverlay(S.condEvents.filter((p) => p.t_end <= cutoff()));
    condChart.set(o.out, [], [-5, o.maxLen], [], { tooltip: false, xTicks: secTicks, xFmt: (t) => Math.round(t) + " s", zero: true, minSpan: 20, yFmt: (x) => x.toFixed(0), vFmt: (x) => x.toFixed(2), empty: "Overlay appears once a rise has finished", gapS: 5 });
    legend.replaceChildren(legendItem("#d49ac0", "Each rise"), el("span", {}, "Every curve starts where its rise starts, with the baseline removed (\u00b5S/cm). Hover a table row to highlight one."));
  } else {
    const ch = v === "temp" ? "cond_temp" : cfg.primary, ser = condSeries(ch), c = cfg.channels[ch];
    const series = [ser].filter(Boolean);
    const events = ch === cfg.primary ? S.condEvents.filter((p) => p.t_end <= cutoff()).map((p, i) => ({ n: i + 1, t0: p.t_start, t1: p.t_end, flag: false, hot: S.condHover === p.n })) : [];
    condChart.set(series, events, xr, [], Object.assign({}, base, { zero: ch === cfg.primary, minSpan: ch === cfg.primary ? 20 : 4, yFmt: (x) => x.toFixed(ch === cfg.primary ? 0 : 1), vFmt: (x) => x.toFixed(c.digits) + " " + condUnit(ch), empty: "No conductivity data in this run" }));
    legend.replaceChildren(...series.map((s) => legendItem(s.color, s.label + " (" + condUnit(ch) + ")")), el("span", {}, ch === cfg.primary ? "Shaded bands are rises above the baseline." : "Temperature measured by the sensor's own built-in element."));
  }
  const f = $("condStats"); f.replaceChildren();
  for (const ch in cfg.channels) { const s = S.series[condKey(ch)]; if (s) f.append(stat(cfg.channels[ch].label, fmt(lastVal(s), cfg.channels[ch].digits), condUnit(ch), ch === cfg.primary)); }
  const ev = S.condEvents.filter((p) => p.t_end <= cutoff()), p = ev[ev.length - 1];
  if (p) f.append(stat("Last rise", String(p.n)), stat("Height", fmt(p.height, 1), "\u00b5S/cm"), stat("Area", fmt(p.area, 0), "\u00b5S/cm s"), stat("Width", fmt(p.fwhm_s, 1), "s"));
  $("condNote").textContent = cfg.location + ". Raw readings from the conductivity sensor. What a rise means for the process has not been validated yet, so nothing is judged from it." + (S.run && S.run.source === "sample" ? " In this sample run the readings are generated." : "");
  const tb = $("riseTable").querySelector("tbody"); tb.replaceChildren();
  if (!ev.length) { const tr = el("tr"); tr.append(el("td", { colspan: 6, class: "empty" }, "No rises found yet. A rise is listed once the conductivity is back near its baseline.")); tb.append(tr); }
  for (const e of ev) {
    const tr = el("tr");
    tr.addEventListener("mouseenter", () => { S.condHover = e.n; render(); });
    tr.addEventListener("mouseleave", () => { S.condHover = null; render(); });
    [String(e.n), fmtT(e.t_peak), fmt(e.height, 1) + " \u00b5S/cm", fmt(e.area, 0) + " \u00b5S/cm s", e.fwhm_s === null ? "-" : fmt(e.fwhm_s, 1) + " s", fmt(e.recovery_s, 1) + " s"]
      .forEach((c, i) => tr.append(el("td", i >= 2 ? { class: "num" } : {}, c)));
    tb.append(tr);
  }
}

/* ---------- vessel camera ---------- */
const camKey = (ch) => S.cfg.camera.sensor + "/" + ch;
const camLabel = (ch) => S.cfg.camera.channels[ch].label;
function camSeries(ch) {
  const s = S.series[camKey(ch)]; if (!s) return null;
  return { key: ch, label: camLabel(ch), color: COLORS[ch], t: s.t, v: s.v, q: s.q, n: visibleCount(s), k: 1 };
}
/* Raw image statistics only. Their meaning for the process is not validated yet, so no verdicts are drawn from them. */
const STATE_COLORS = { no_vessel: "#8896a6", empty: "#b9c2cc", dry_resin: "#d9a441", wet_resin: "#8a5a2b", liquid: "#2b7bbf", foam: "#7bb8a8" };
const STATE_INK = { no_vessel: "#fff", empty: "#1d2733", dry_resin: "#1d2733", wet_resin: "#fff", liquid: "#fff", foam: "#1d2733" };
/* Merge neighbouring readings with the same value into one segment. A glare gap or a pause in the readings ends it. */
function segmentsOf(s, pick) {
  const out = []; let cur = null; const n = visibleCount(s);
  for (let i = 0; i < n; i++) {
    const hit = s.q[i] === "ok" ? pick(s.v[i]) : null;
    const gap = cur && s.t[i] - cur.last > 3;
    if (cur && (!hit || hit.key !== cur.key || gap)) { cur.seg.t1 = cur.last + 0.5; out.push(cur.seg); cur = null; }
    if (hit && !cur) cur = { key: hit.key, last: s.t[i], seg: Object.assign({ t0: s.t[i] - 0.5, t1: s.t[i] + 0.5 }, hit.seg) };
    else if (hit) cur.last = s.t[i];
  }
  if (cur) { cur.seg.t1 = cur.last + 0.5; out.push(cur.seg); }
  return out;
}
function renderState(xr, legend) {
  const cfg = S.cfg.camera, st = S.series[camKey("state")], bu = S.series[camKey("bubbles")];
  const byCode = {}; for (const x of cfg.states) byCode[x.code] = x;
  const rows = cfg.states.map((x) => ({ label: x.label, segs: st ? segmentsOf(st, (v) => (Math.round(v) === x.code ? { key: x.key, seg: { color: STATE_COLORS[x.key] } } : null)) : [] }));
  rows.push({ label: "Bubbles", segs: bu ? segmentsOf(bu, (v) => (v >= 0.5 ? { key: "b", seg: { color: "#c0572b" } } : null)) : [] });
  const view = { tooltip: true, yLeft: 100, xFmt: fmtT, xTicks: timeTicks, empty: "No camera data in this run" };
  view.strips = rows;
  legend.replaceChildren(el("span", {}, "Proposed view. One lane per state; a bar means the vessel was in that state. No bar in any lane means no usable frame (glare or no reading)."));
  camChart.viewKey = "state";
  camChart.set([], [], xr, [], view);
}

let liveTimer = null, liveUrl = null;
async function liveTick() {
  const img = $("camLiveImg"), cap = $("camLiveCap");
  try {
    const r = await fetch("/api/camera/live.jpg", { cache: "no-store" });
    if (!r.ok) { img.hidden = true; cap.textContent = "No camera picture received yet. Start the camera program (camera/camera.py) and it appears here."; return; }
    const age = Number(r.headers.get("X-Age-Seconds") || 0), blob = await r.blob();
    const old = liveUrl; liveUrl = URL.createObjectURL(blob); img.src = liveUrl; img.hidden = false; if (old) URL.revokeObjectURL(old);
    cap.textContent = age > 10 ? "The camera stopped sending " + Math.round(age) + " s ago. This is the last picture." : "Live, updated " + (age < 1.5 ? "just now" : Math.round(age) + " s ago") + ". Anyone with this dashboard link can see it.";
  } catch (e) { img.hidden = true; cap.textContent = "The live picture is not available from this copy of the dashboard."; }
}
function setLive(on) {
  $("camLive").hidden = !on;
  document.querySelector("#camBody .cam-main").hidden = on;
  if (on && !liveTimer) { liveTick(); liveTimer = setInterval(liveTick, 1000); }
  if (!on && liveTimer) { clearInterval(liveTimer); liveTimer = null; }
}
function renderCamera(xr) {
  const cfg = S.cfg.camera, v = UI.camView, legend = $("camLegend");
  setLive(v === "live");
  if (v === "live") { camStatsAndNote(cfg); return; }
  const get = (ch) => camSeries(ch);
  const hm = { tooltip: true, xFmt: fmtT, xTicks: timeTicks, dots: false };
  if (v === "state") { renderState(xr, legend); camStatsAndNote(cfg); return; }
  const spec = {
    bright: { ch: "brightness_l", zero: false, minSpan: 20, fmt: (x) => x.toFixed(1) + " L*", note: "Mean lightness (L*) of the picture inside the region of interest; higher is paler." },
    motion: { ch: "motion", zero: true, minSpan: 40, fmt: (x) => x.toFixed(0) + " %", note: "Share of the picture that changed between frames. Gaps are frames rejected for glare." },
  }[v];
  const series = [get(spec.ch)].filter(Boolean);
  const view = Object.assign({ zero: spec.zero, minSpan: spec.minSpan, vFmt: spec.fmt, empty: "No camera data in this run" }, hm);
  legend.replaceChildren(...series.map((s) => legendItem(s.color, s.label)), el("span", {}, spec.note));
  camChart.viewKey = v;
  camChart.set(series, [], xr, [], view);
  camStatsAndNote(cfg);
}
function camStatsAndNote(cfg) {
  const f = $("camStats"); f.replaceChildren();
  for (const ch in cfg.channels) {
    const s = S.series[camKey(ch)]; if (!s) continue;
    const c = cfg.channels[ch], val = lastVal(s);
    if (ch === "state") { const x = cfg.states.find((y) => y.code === Math.round(val)); f.append(stat(c.label + " (demo)", x ? x.label : "Unknown", "")); }
    else if (ch === "bubbles") f.append(stat(c.label + " (demo)", val >= 0.5 ? "Yes" : "No", ""));
    else f.append(stat(c.label, fmt(val, c.digits), c.unit));
  }
  $("camNote").textContent = UI.camView === "live" ? "A picture from the camera, about once a second. It is not stored." : UI.camView === "state"
    ? "Demo only. State and bubbles are not measured: the real camera program does not produce them. They would come from checks built and tested on labelled frames from the machine, and nothing here is validated."
    : "Raw image statistics from the camera above the vessel. What they mean for the process has not been validated yet.";
}

function render() {
  if (!S.cfg) return;
  const tmax = S.following ? curTime() : S.playhead;
  const xr = winRange(tmax);
  if (!S.following && Number($("winSel").value) === 0) xr[1] = Math.max(S.duration, 60);

  const fs = [];
  for (const ch in S.cfg.fmoc.channels) {
    const s = S.series[S.cfg.fmoc.sensor + "/" + ch]; if (!s) continue;
    fs.push({ key: ch, label: S.cfg.fmoc.channels[ch].label, color: COLORS[ch] || UV, t: s.t, v: s.v, q: s.q, n: visibleCount(s), k: 1 });
  }
  const ls = [];
  for (const sensor in S.cfg.loadcells) {
    const s = S.series[sensor + "/weight_raw"]; if (!s) continue;
    ls.push({ key: sensor, label: labelOf(sensor), color: COLORS[sensor], t: s.t, v: s.v, q: s.q, n: visibleCount(s), k: scaleOf(sensor) });
  }
  const noFmoc = fs.length === 0, noLc = ls.length === 0;      // no samples at all in this run yet
  $("fmocEmpty").hidden = !noFmoc; $("lcEmpty").hidden = !noLc;
  for (const id of ["fmocViews", "fmocChart", "fmocLegend", "peakWrap", "flagNote"]) $(id).hidden = noFmoc;
  for (const id of ["lcViews", "lcChart", "lcLegend", "doseWrap"]) $(id).hidden = noLc;
  fmocChart.viewKey = UI.fmocView; lcChart.viewKey = UI.lcView;
  const peaks = S.peaks.filter((p) => p.t_end <= cutoff());
  const rows = doseRows();
  renderFmoc(xr, fs, peaks);
  renderLoad(xr, ls, rows);
  renderStats(fs, ls, peaks);
  renderTables(peaks, rows);
  if (S.cfg.conductivity) {
    const noCond = !Object.keys(S.cfg.conductivity.channels).some((ch) => S.series[condKey(ch)]);
    $("condEmpty").hidden = !noCond;
    for (const id of ["condViews", "condChart", "condLegend", "riseWrap", "condNote"]) $(id).hidden = noCond;
    $("condStats").hidden = noCond;
    if (!noCond) renderCond(xr);
  }
  if (S.cfg.camera) {
    const noCam = !Object.keys(S.cfg.camera.channels).some((ch) => S.series[camKey(ch)]);
    $("camEmpty").hidden = !noCam;
    for (const id of ["camViews", "camBody", "camNote"]) $(id).hidden = noCam;
    $("camStats").hidden = noCam;
    if (!noCam) renderCamera(xr);
  }
}

function stat(label, value, unit, big) {
  const d = el("div"); if (big) d.className = "big";
  const dt = el("dt", {}, label), dd = el("dd", {}, value);
  if (unit) dd.append(el("small", {}, unit));
  d.append(dt, dd); return d;
}
function lastVal(s) { const n = visibleCount(s); for (let i = n - 1; i >= 0; i--) if (s.q[i] === "ok") return s.v[i]; return null; }
function renderStats(fs, ls, peaks) {
  const f = $("fmocStats"); f.replaceChildren();
  const u = S.cfg.fmoc.unit;
  for (const s of fs) { const v = lastVal(S.series[S.cfg.fmoc.sensor + "/" + s.key]); f.append(stat(s.label, fmt(v, 3), u, s.key === S.cfg.fmoc.primary)); }
  for (const ch in (S.cfg.fmoc.aux || {})) {                      // extra detector values (cell temperature): shown, not plotted
    const s = S.series[S.cfg.fmoc.sensor + "/" + ch]; if (!s) continue;
    const a = S.cfg.fmoc.aux[ch], v = lastVal(s);
    f.append(stat(a.label, fmt(v, 1), a.unit === "degC" ? "°C" : (a.unit || "")));
  }
  const p = peaks[peaks.length - 1];
  if (p) { f.append(stat("Last cycle", String(p.n)), stat("Height", fmt(p.height, 3), u), stat("Area", fmt(p.area, 2), u + " s"), stat("Width", fmt(p.fwhm_s, 1), "s")); }
  const l = $("lcStats"); l.replaceChildren();
  for (const s of ls) {
    const ser = S.series[s.key + "/weight_raw"], raw = lastVal(ser);
    if ((S.cfg.loadcells[s.key] || {}).headline === "change") {      // a cell that carries heavy tooling: its own weight is not a measurement, the change is
      let first = null; for (let i = 0; i < ser.t.length; i++) if (ser.q[i] === "ok") { first = ser.v[i]; break; }
      const d = raw === null || first === null ? null : (raw - first) * s.k;
      l.append(stat(s.label + ", change from start", d === null ? "-" : (d > 0 ? "+" : "") + fmt(d, 2), unitOf(s.key), true));
    } else l.append(stat(s.label, raw === null ? "-" : fmt(raw * s.k, 2), unitOf(s.key), true));
  }
}
const NOTES = { broadening: "Wider than the first cycles", low_area: "Area well below the first cycles", no_return_to_baseline: "Did not return to baseline", saturated: "Flat top: detector at its limit, height and width not reliable" };
function renderTables(peaks, rows) {
  const f = S.cfg.fmoc; $("flagNote").textContent = "Notes are provisional rules, not validated on real runs: a cycle is marked when its width is over " + f.broaden_ratio + " times, or its area under " + f.area_ratio + " times, the median of the first " + f.ref_cycles + " cycles.";
  const tb = $("peakTable").querySelector("tbody"); tb.replaceChildren();
  if (!peaks.length) { const tr = el("tr"); tr.append(el("td", { colspan: 7, class: "empty" }, "No cycles found yet. A cycle appears once its peak returns to baseline.")); tb.append(tr); }
  for (const p of peaks) {
    const tr = el("tr"); if (p.flags.length) tr.className = "flag";
    tr.addEventListener("mouseenter", () => { S.hoverPeak = p.n; render(); });
    tr.addEventListener("mouseleave", () => { S.hoverPeak = null; render(); });
    const cells = [String(p.n), fmtT(p.t_peak), fmt(p.height, 3), fmt(p.area, 2), p.fwhm_s === null ? "-" : fmt(p.fwhm_s, 1) + " s", fmt(p.recovery_s, 1) + " s", p.flags.map((x) => NOTES[x] || x).join("; ")];
    cells.forEach((c, i) => tr.append(el("td", i >= 2 && i <= 5 ? { class: "num" } : {}, c)));
    tb.append(tr);
  }
  const db = $("doseTable").querySelector("tbody"); db.replaceChildren();
  if (!rows.length) { const tr = el("tr"); tr.append(el("td", { colspan: 8, class: "empty" }, "No weight changes found yet. A change is listed once the reading settles at a new value.")); db.append(tr); }
  rows.forEach(({ sensor, d }, i) => {
    const k = scaleOf(sensor), u = unitOf(sensor), tr = el("tr"), sign = d.net > 0 ? "+" : "";
    const pr = d.kind === "added" ? doseProfile(sensor, d) : null;
    const cells = [String(i + 1), fmtT(d.t), labelOf(sensor), fmt(d.from * k, 2) + " " + u, fmt(d.to * k, 2) + " " + u, sign + fmt(d.net * k, 2) + " " + u,
      pr && pr.dur !== null ? fmt(pr.dur, 1) + " s" : "-", pr && pr.rate !== null ? fmt(pr.rate, 2) + " " + u + "/s" : "-"];
    cells.forEach((c, j) => tr.append(el("td", j >= 3 ? { class: "num" } : {}, c)));
    db.append(tr);
  });
}

/* ---------- view tabs ---------- */
function selectTab(id, key, view, after) {
  UI[key] = view;
  $(id).querySelectorAll("button[data-view]").forEach((x) => x.setAttribute("aria-selected", x.dataset.view === view ? "true" : "false"));
  if (after) after();
}
const afterFmoc = () => { $("fmocMetricBox").hidden = UI.fmocView !== "cycles"; };
function bindTabs(id, key, after) {
  $(id).addEventListener("click", (e) => {
    const b = e.target.closest("button[data-view]"); if (!b) return;
    selectTab(id, key, b.dataset.view, after);
    render();
  });
}
bindTabs("fmocViews", "fmocView", afterFmoc);
const afterLc = () => { $("lcMetricBox").hidden = UI.lcView !== "consistency"; $("lcShowBox").hidden = UI.lcView !== "time"; };
$("lcShow").addEventListener("change", (e) => { UI.lcShow = e.target.value; render(); });
bindTabs("lcViews", "lcView", afterLc);
bindTabs("camViews", "camView");
const afterCond = () => { $("condDelayBox").hidden = UI.condView !== "uv"; };
bindTabs("condViews", "condView", afterCond);
$("condDelay").addEventListener("input", (e) => { UI.condDelay = Number(e.target.value); $("condDelayOut").textContent = e.target.value + " s"; render(); });
$("fmocMetric").addEventListener("change", (e) => { UI.fmocMetric = e.target.value; render(); });
$("lcMetric").addEventListener("change", (e) => { UI.lcMetric = e.target.value; render(); });

/* A link can open a chosen view: page.html#overlay-doses, #cycles-area, and so on (words joined by hyphens). */
function applyHash() {
  const words = location.hash.slice(1).split("-");
  for (const w of words) {
    if (["trace", "overlay", "cycles"].includes(w)) selectTab("fmocViews", "fmocView", w, afterFmoc);
    if (["time", "doses", "consistency"].includes(w)) selectTab("lcViews", "lcView", w, afterLc);
    if (["bright", "motion", "state", "live"].includes(w)) selectTab("camViews", "camView", w);
    const cm = { cond: "cond", temp: "temp", withuv: "uv", rises: "rises" }[w];
    if (cm) selectTab("condViews", "condView", cm, afterCond);
    const lm = { net: "net", fill: "fill", rate: "rate" }[w];
    if (lm) { UI.lcMetric = lm; $("lcMetric").value = lm; }
    const m = { width: "fwhm_s", area: "area", height: "height" }[w];
    if (m) { UI.fmocMetric = m; $("fmocMetric").value = m; }
  }
}
window.addEventListener("hashchange", () => { applyHash(); render(); });

/* ---------- loading runs ---------- */
/* Static mode (a published copy with no server): the same data is read from files next to the page. */
const STATIC = !!window.LINE7_STATIC;
function apiUrl(u) {
  if (!STATIC) return u;
  if (u === "/api/config") return "data/config.json";
  if (u === "/api/runs") return "data/runs.json";
  const m = u.match(/^\/api\/runs\/([^/]+)\/data$/);
  return m ? "data/run-" + m[1] + ".json" : u;
}
async function getJSON(url) { const r = await fetch(apiUrl(url)); if (!r.ok) throw new Error(url + " " + r.status); return r.json(); }

async function loadRun(runId, follow) {
  S.buffer = [];
  S.playing = false; updatePlay();
  const d = await getJSON("/api/runs/" + encodeURIComponent(runId) + "/data");
  S.run = d.run; S.following = follow && d.run.live; S.series = {}; S.hoverPeak = null;
  for (const k in d.series) S.series[k] = d.series[k];
  S.peaks = d.peaks; S.doses = d.doses; S.condEvents = d.cond_events || []; S.duration = d.duration;
  S.playhead = d.duration;
  const buf = S.buffer; S.buffer = null;
  if (S.following) buf.forEach(applyLive);
  setupRunUI(); render();
}

/* The server names a run in its own clock (UTC when hosted). Show recorded runs in the viewer's local time instead. */
function runName(r) {
  if (!r || r.source !== "live" || !r.started) return r ? r.name : "";
  const d = new Date(r.started);
  if (isNaN(d)) return r.name;
  const mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][d.getMonth()];
  const p2 = (n) => String(n).padStart(2, "0");
  return "Run " + p2(d.getDate()) + " " + mon + " " + p2(d.getHours()) + ":" + p2(d.getMinutes());
}

function setupRunUI() {
  const r = S.run;
  $("replay").hidden = S.following;
  $("scrub").max = String(Math.max(S.duration, 1)); $("scrub").value = String(S.playhead); $("scrubT").textContent = fmtT(S.playhead) + " / " + fmtT(S.duration);
  const b = $("banner");
  if (r.source === "sample") { b.className = "banner"; b.textContent = "Showing a generated sample run. These values are not from the instrument."; b.hidden = false; }
  else if (S.following) { b.className = "banner info"; b.textContent = "Live: " + runName(r); b.hidden = false; }
  else { b.className = "banner info"; b.textContent = runName(r) + (r.live ? "" : " (finished)"); b.hidden = false; }
  const dl = $("downloads"); dl.hidden = STATIC;      // downloads need the server
  const id = encodeURIComponent(r.run_id);
  $("dlFmoc").href = "/api/runs/" + id + "/fmoc.csv"; $("dlLc").href = "/api/runs/" + id + "/loadcell.csv"; $("dlXlsx").href = "/api/runs/" + id + "/run.xlsx"; $("dlCam").href = "/api/runs/" + id + "/camera.csv"; $("dlCond").href = "/api/runs/" + id + "/conductivity.csv";
  $("runSel").value = S.following ? "__live" : r.run_id;
  fmocChart.resetZoom(); lcChart.resetZoom(); condChart.resetZoom(); camChart.resetZoom();          // a new run starts at the full view
  renderSensors();
}

async function refreshRuns() {
  const runs = await getJSON("/api/runs");
  const sel = $("runSel"); const cur = sel.value; sel.replaceChildren();
  const live = runs.find((r) => r.live);
  if (live) sel.append(el("option", { value: "__live" }, "Live: " + runName(live)));
  for (const r of runs) {
    if (r.live) continue;                      // the live run is listed once, at the top
    const label = (r.source === "sample" ? "Sample: " : "") + runName(r);
    sel.append(el("option", { value: r.run_id }, label));
  }
  if (cur && [...sel.options].some((o) => o.value === cur)) sel.value = cur;
  return runs;
}

/* ---------- live ---------- */
function applyLive(m) {
  if (!S.following) return;
  if (m.type === "sample") {
    const key = m.sensor + "/" + m.channel;
    const s = S.series[key] || (S.series[key] = { t: [], v: [], q: [] });
    if (s.t.length && m.t <= s.t[s.t.length - 1]) return;   // already loaded
    s.t.push(m.t); s.v.push(m.v); s.q.push(m.q);
    if (m.t > S.duration) S.duration = m.t;
    scheduleRender();
  } else if (m.type === "peak") {
    if (!S.peaks.some((p) => p.n === m.peak.n)) S.peaks.push(m.peak);
    scheduleRender();
  } else if (m.type === "cpeak") {
    if (!S.condEvents.some((p) => p.n === m.peak.n)) S.condEvents.push(m.peak);
    scheduleRender();
  } else if (m.type === "dose") {
    const a = S.doses[m.sensor] || (S.doses[m.sensor] = []);
    if (!a.some((d) => d.n === m.dose.n)) a.push(m.dose);
    scheduleRender();
  }
}
let rafPending = false;
function scheduleRender() { if (rafPending) return; rafPending = true; requestAnimationFrame(() => { rafPending = false; render(); }); }

/* "3 s ago", "2 min ago", "1 h ago" */
function ago(s) { return s < 60 ? Math.round(s) + " s ago" : s < 3600 ? Math.round(s / 60) + " min ago" : Math.round(s / 3600) + " h ago"; }
function renderSensors() {
  const ul = $("sensors"); ul.replaceChildren();
  if (STATIC) { ul.append(el("li", {}, "Sample data, no live connection")); return; }
  const names = [[S.cfg.fmoc.sensor, "Fmoc-UV"]].concat(Object.keys(S.cfg.loadcells).map((k) => [k, labelOf(k)]));
  if (S.cfg.conductivity) names.push([S.cfg.conductivity.sensor, S.cfg.conductivity.label]);
  if (S.cfg.camera) names.push([S.cfg.camera.sensor, S.cfg.camera.label]);
  for (const [k, label] of names) {
    const h = S.health[k] || {};
    const live = S.following !== false;                      // viewing the live run, or a saved one?
    const has = Object.keys(S.series || {}).some((key) => key.startsWith(k + "/"));
    const state = !live ? (has ? "recorded in this run" : "no data in this run")
      : h.online ? "live" : (h.age_s === null || h.age_s === undefined) ? "no data yet" : "last seen " + ago(h.age_s);
    const on = live && h.online;
    const li = el("li", { class: "chip" + (on ? " on" : "") });
    li.append(el("span", { class: "dot" + (on ? " on" : "") }), el("b", {}, label), el("span", { class: "state" }, state)); ul.append(li);
  }
}

function connect() {
  if (STATIC) return;                          // no live stream in a published copy
  const es = new EventSource("/stream");
  es.onmessage = async (e) => {
    const m = JSON.parse(e.data);
    if (m.type === "health") { S.health = m.sensors; renderSensors(); return; }
    if (m.type === "run") {
      await refreshRuns();
      if (m.run) await loadRun(m.run.run_id, true);
      else if (S.following) await loadRun(S.run.run_id, false);
      return;
    }
    if (S.buffer) { S.buffer.push(m); return; }
    applyLive(m);
  };
  es.onerror = () => { /* the browser reconnects by itself */ };
}

/* ---------- replay ---------- */
let timer = null;
function updatePlay() { $("playBtn").textContent = S.playing ? "Pause" : "Play"; }
function tick() {
  if (!S.playing) return;
  S.playhead = Math.min(S.duration, S.playhead + 0.1 * Number($("speedSel").value));
  if (S.playhead >= S.duration) { S.playing = false; updatePlay(); }
  $("scrub").value = String(S.playhead); $("scrubT").textContent = fmtT(S.playhead) + " / " + fmtT(S.duration);
  render();
}
$("playBtn").addEventListener("click", () => {
  if (S.playing) { S.playing = false; }
  else { if (S.playhead >= S.duration) S.playhead = 0; S.playing = true; }
  updatePlay(); render();
});
$("scrub").addEventListener("input", (e) => { S.playhead = Number(e.target.value); $("scrubT").textContent = fmtT(S.playhead) + " / " + fmtT(S.duration); render(); });
$("winSel").addEventListener("change", render);
$("runSel").addEventListener("change", (e) => { const v = e.target.value; if (v === "__live") { refreshRuns().then((rs) => { const l = rs.find((r) => r.live); if (l) loadRun(l.run_id, true); }); } else loadRun(v, false); });

/* ---------- start ---------- */
async function init() {
  S.cfg = await getJSON("/api/config");
  applyHash();
  document.title = S.cfg.title; S.health = S.cfg.health || {}; renderSensors();
  const runs = await refreshRuns();
  const live = runs.find((r) => r.live);
  const pick = live || runs.find((r) => r.source !== "sample") || runs[0];
  const f = $("foot");
  const notes = [];
  if (!S.cfg.fmoc.unit_confirmed) notes.push("Absorbance unit shown as " + S.cfg.fmoc.unit + " until confirmed");
  if (Object.values(S.cfg.loadcells).some((c) => !c.unit_confirmed)) notes.push("load cell weight is the raw reading x 0.1, shown as g until confirmed");
  if (S.cfg.conductivity && !S.cfg.conductivity.unit_confirmed) notes.push("conductivity scaling (4-20 mA to \u00b5S/cm) and sensor location are to be confirmed");
  f.textContent = notes.length ? notes.join("; ") + "." : "";
  connect();
  if (pick) await loadRun(pick.run_id, !!live);
  else { $("banner").hidden = false; $("banner").textContent = "No runs yet. Start the bridge to see live readings."; render(); }
  timer = setInterval(tick, 100);
}
init().catch((e) => { const b = $("banner"); b.hidden = false; b.className = "banner"; b.textContent = "Could not load the dashboard: " + e.message; });
