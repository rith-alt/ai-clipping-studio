// App zoom like Chrome (2026-11-20): Ctrl + / Ctrl - / Ctrl 0, Ctrl + mouse wheel, two-finger pinch on the touchpad.
// 50 % - 200 %, remembered on this device (localStorage). The editor timeline keeps its own Ctrl + wheel zoom.
(function () {
  "use strict";
  const KEY = "appZoom", MIN = 0.5, MAX = 2;
  const STEPS = [0.5, 0.67, 0.75, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2];
  const root = document.documentElement;
  let z = 1, badge = null, hideT = 0, relayT = 0;

  function clamp(v) { return Math.min(MAX, Math.max(MIN, Math.round(v * 100) / 100)); }
  function apply(v, show) {
    const nz = clamp(v);
    if (nz === z && !show) return;
    z = nz;
    root.style.zoom = z === 1 ? "" : String(z);
    root.style.setProperty("--appzoom", String(z));
    try { localStorage.setItem(KEY, String(z)); } catch (e) { /* private mode */ }
    if (show) showBadge();
    clearTimeout(relayT);                             // let size-based layouts (timeline, editor) measure again
    relayT = setTimeout(() => window.dispatchEvent(new Event("resize")), 60);
  }
  function step(dir) {
    if (dir === 0) return apply(1, true);
    const list = dir > 0 ? STEPS : [...STEPS].reverse();
    const next = list.find((s) => (dir > 0 ? s > z + 0.001 : s < z - 0.001));
    apply(next === undefined ? (dir > 0 ? MAX : MIN) : next, true);
  }
  function showBadge() {
    if (!badge) {
      badge = document.createElement("button");
      badge.type = "button"; badge.id = "zoomBadge"; badge.title = "Click to go back to 100 % (Ctrl 0)";
      badge.addEventListener("click", () => apply(1, true));
      document.body.appendChild(badge);
    }
    badge.textContent = Math.round(z * 100) + " %";
    badge.classList.add("on");
    clearTimeout(hideT);
    hideT = setTimeout(() => badge.classList.remove("on"), 1300);
  }

  try { z = clamp(Number(localStorage.getItem(KEY)) || 1); } catch (e) { z = 1; }
  const start = z; z = 1; apply(start, false);

  document.addEventListener("keydown", (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
    const k = e.key, c = e.code;
    let dir = null;
    if (k === "+" || k === "=" || c === "NumpadAdd") dir = 1;
    else if (k === "-" || k === "_" || c === "NumpadSubtract") dir = -1;
    else if (k === "0" || c === "Numpad0") dir = 0;
    if (dir === null) return;
    e.preventDefault(); e.stopPropagation();
    step(dir);
  }, true);

  // Ctrl + wheel and touchpad pinch (the browser sends pinch as a wheel event with ctrlKey).
  document.addEventListener("wheel", (e) => {
    if (!e.ctrlKey) return;
    if (e.target && e.target.closest && e.target.closest("#tlScroll")) return;   // editor timeline: its own zoom
    e.preventDefault();
    const d = Math.max(-60, Math.min(60, e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY));
    apply(z * Math.exp(-d / 300), true);
  }, { passive: false });

  window.appZoom = { get: () => z, set: (v) => apply(v, true), step };
})();
