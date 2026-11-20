// SIGNAL NOIR (2026-11-20): Command Center, live control-room helpers, notifications, page labels, gauges.
// Loaded after app.js and uses its helpers ($, $$, api, esc, go, timers, gb, durT, clockT, plural, svgI, ICON ...).
// Rule: every number, light and animation here comes from the studio's own API. Nothing is simulated; when a value
// is not available the page says so.
"use strict";

Object.assign(ICON, {
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
  bell: '<path d="M6 16V11a6 6 0 1 1 12 0v5l1.5 2h-15z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
  chip: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
});

const SN = { home: null, jobs: null, live: null, sys: null, rq: null, plat: null, platAt: 0, hist: {}, seenDet: null, ltMin: 60, busy: false };
const nowS = () => Date.now() / 1000;
const hhmm = (t) => (t ? new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "N/A");
// The studio's security rules (CSP style-src 'self') block inline style="" in injected HTML; set them through the DOM.
function snCss(root) {
  (root || document).querySelectorAll("[data-css]").forEach((el) => {
    for (const part of el.dataset.css.split(";")) { const i = part.indexOf(":"); if (i > 0) el.style.setProperty(part.slice(0, i).trim(), part.slice(i + 1).trim()); }
    el.removeAttribute("data-css");
  });
}
window.snNoThumb = new Set();   // live-card thumbnails that are not made yet: ask once per visit, not every 3 s
const pctClass = (p) => (p == null ? "" : p >= 85 ? "hot" : p >= 70 ? "warmish" : "");

// ---------- gauges (SVG ring; value from the API, colour from thresholds) ----------
function snGauge(label, pct, value, sub) {
  const r = 26, c = 2 * Math.PI * r, p = pct == null ? 0 : Math.max(0, Math.min(100, pct));
  return `<div class="gauge ${pctClass(pct)} ${pct == null ? "na" : ""}" role="img" aria-label="${esc(label)}: ${esc(value)}">
    <svg viewBox="0 0 64 64" aria-hidden="true"><circle class="g-trk" cx="32" cy="32" r="${r}"/>
      <circle class="g-bar" cx="32" cy="32" r="${r}" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${(c * (1 - p / 100)).toFixed(1)}"/></svg>
    <b class="mono">${esc(value)}</b><span class="g-lab">${esc(label)}</span>${sub ? `<span class="g-sub">${esc(sub)}</span>` : ""}</div>`;
}

// ---------- job progress: a real percentage only when the job reports one ----------
function jobPct(j) {
  const t = String(j.progress || "");
  let m = t.match(/(\d{1,3}(?:\.\d+)?)\s?%/);
  if (m) return Math.min(100, parseFloat(m[1]));
  m = t.match(/(\d+)\s*(?:of|\/)\s*(\d+)/i);
  if (m && +m[2] > 0) return Math.min(100, (100 * +m[1]) / +m[2]);
  return null;
}
const JSTATE = { queued: "Queued", running: "Running", done: "Completed", failed: "Failed", cancelled: "Cancelled", needs_ok: "Needs your OK" };

function renderJobs() {
  const box = $("#ccJobs"), eng = $("#ccEngine");
  if (!box) return;
  const d = SN.jobs;
  if (!d) { box.innerHTML = '<p class="err small">Could not read the job queue.</p>'; eng.textContent = "Unknown"; eng.className = "state"; return; }
  const jobs = d.jobs || [], run = jobs.filter((j) => j.status === "running"), wait = jobs.filter((j) => j.status === "queued");
  const past = jobs.filter((j) => !["running", "queued"].includes(j.status)).slice(0, 6);
  eng.textContent = run.length ? `Processing · ${run.length}` : d.waiting ? `Queued · ${d.waiting}` : "Idle";
  eng.className = "state " + (run.length ? "s-run" : d.waiting ? "s-wait" : "s-idle");
  const L = d.lanes || {};
  const lanes = `<p class="lanes mono small">HEAVY ${L.heavy_running || 0} run · ${L.heavy_waiting || 0} wait &nbsp;│&nbsp; LIGHT ${L.light_running || 0} run · ${L.light_waiting || 0} wait</p>`;
  const runHtml = run.map((j) => {
    const p = jobPct(j);
    return `<div class="job run" data-id="${j.id}">
      <div class="job-top"><span class="kind mono">${esc(j.kind || "job")}</span><b>${esc(j.title || "Working")}</b>
        <button class="btn small ghost ccCancel" type="button" data-id="${j.id}">Cancel</button></div>
      <div class="pbar ${p == null ? "indet" : ""}" role="progressbar" aria-label="Progress" ${p == null ? "" : `aria-valuenow="${Math.round(p)}" aria-valuemin="0" aria-valuemax="100"`}>
        <span data-css="${p == null ? "" : `width:${p.toFixed(1)}%`}"></span></div>
      <p class="small muted job-sub"><span class="mono">${p == null ? "" : Math.round(p) + "% · "}</span>${esc(j.progress || "Starting")}${j.started ? ` · running ${durT(nowS() - j.started)}` : ""}</p>
    </div>`;
  }).join("");
  const waitHtml = wait.length ? `<ul class="jq">${wait.slice(0, 5).map((j) => `<li><span class="dotst s-wait"></span><span class="kind mono">${esc(j.kind || "")}</span>${esc(j.title || "")}</li>`).join("")}${wait.length > 5 ? `<li class="muted">+ ${wait.length - 5} more waiting</li>` : ""}</ul>` : "";
  const pastHtml = past.length ? `<div class="jpast">${past.map((j) => `<details class="jrow st-${esc(j.status)}"><summary><span class="dotst s-${esc(j.status)}"></span>
      <span class="jt">${esc(j.title || j.kind)}</span><span class="tag st">${esc(JSTATE[j.status] || j.status)}</span><time class="mono small">${hhmm(j.finished || j.started || j.created)}</time></summary>
      <p class="small muted">${esc(j.message || "No message.")}${j.started && j.finished ? ` Took ${durT(j.finished - j.started)}.` : ""}</p></details>`).join("")}</div>` : "";
  box.innerHTML = (run.length ? runHtml : `<div class="idle-line"><span class="dotst s-idle"></span>Nothing is being made right now.${d.waiting ? ` ${plural(d.waiting, "job")} waiting to start.` : ""}</div>`)
    + lanes + waitHtml + (pastHtml ? `<h3 class="sub3">Recent jobs</h3>${pastHtml}` : "");
  snCss(box);
  $$("#ccJobs .ccCancel").forEach((b) => (b.onclick = () => cancelJob(+b.dataset.id).then(loadCC)));
  $("#ccJobsCard").classList.toggle("active-run", run.length > 0);
}

function renderStatus() {
  const el = $("#ccStatus");
  if (!el) return;
  const h = SN.home, j = SN.jobs, lv = SN.live;
  const chip = (lab, val, cls, title) => `<span class="schip ${cls}" role="listitem" title="${esc(title || "")}"><i></i><span class="slab">${esc(lab)}</span><b>${esc(val)}</b></span>`;
  const out = [chip("Studio", h ? "Online" : "Not reachable", h ? "ok" : "bad", "The studio app answers")];
  if (h) {
    out.push(chip("Internet", h.online ? "Online" : "Offline", h.online ? "ok" : "bad", "Last internet check by the studio"));
    out.push(chip("Engine", j ? (j.current ? "Processing" : j.waiting ? "Queued" : "Idle") : "N/A", j && j.current ? "run" : "idle", "The clip-making queue"));
    if (lv && lv.chat) out.push(chip("Chat", lv.chat.state, lv.chat.state === "connected" ? "ok" : lv.chat.state === "reconnecting" ? "warn" : "idle", lv.chat.detail || "Twitch chat connection"));
    out.push(chip("Live auto", h.auto_live ? "On" : "Off", h.auto_live ? "ok" : "idle", "Live clipping by itself"));
    out.push(chip("Past streams", h.auto_past ? "On" : "Off", h.auto_past ? "ok" : "idle", "Clips finished streams by itself"));
    if (h.load) out.push(chip("PC", h.load.level === "busy" ? "Busy" : h.load.level === "slow" ? "Low memory: slow" : h.load.level === "working" ? "Working" : "Has room", h.load.level === "busy" || h.load.level === "slow" ? "warn" : h.load.level === "working" ? "run" : "ok", h.load.text));
  }
  el.innerHTML = out.join("");
}

function renderKpis() {
  const el = $("#ccKpis"), h = SN.home;
  if (!el || !h) return;
  const j = SN.jobs, L = (j && j.lanes) || {};
  const running = (L.heavy_running || 0) + (L.light_running || 0), waiting = j ? j.waiting : null;
  const k = (lab, val, sub, cls, goTo) => `<button class="kpi ${cls || ""}" type="button" ${goTo ? `data-kgo="${goTo}"` : "disabled"}><span class="klab">${esc(lab)}</span><b class="mono">${esc(val)}</b><span class="ksub">${esc(sub)}</span></button>`;
  el.innerHTML = [
    k("Recording", h.recording.length, h.recording.length ? listNames(h.recording) : "Nobody right now", h.recording.length ? "k-rec" : "", "live"),
    k("Needs review", h.needs_review, h.needs_review ? "Post it or skip" : "All caught up", h.needs_review ? "k-acc" : "", "review"),
    k("New clips", h.new_today, "In the last 24 hours", "", "library"),
    k("Queue", j ? `${running} · ${waiting}` : "N/A", "Running · waiting", running ? "k-ai" : "", null),
    k("Streamers", `${h.allowed}/${h.streamers}`, "With permission / added", "", "streamers"),
  ].join("");
  $$("#ccKpis [data-kgo]").forEach((b) => (b.onclick = () => go(b.dataset.kgo)));
}

function chatMeter(s) {
  const c = s.chat, r = s.rules || {};
  if (!c || c.x == null || !r.threshold) return '<span class="xm na mono">N/A</span>';
  const p = Math.min(100, (100 * c.x) / (r.threshold * 1.5));
  return `<span class="xm mono ${c.x >= r.threshold ? "hit" : ""}" title="Chat is ${c.x}x its normal level; a clip needs ${r.threshold}x"><i data-css="width:${p.toFixed(0)}%"></i><em data-css="left:${(100 / 1.5).toFixed(1)}%"></em>${c.x}x</span>`;
}

function renderStreamers() {
  const el = $("#ccStreamers");
  if (!el) return;
  const lv = SN.live;
  if (!lv) { el.innerHTML = '<p class="err small">Could not read the live status.</p>'; return; }
  if (!lv.streamers.length) { el.innerHTML = `<div class="empty small">${emptyArt("people")}<p>No streamers yet.</p><button class="btn primary small" type="button" data-cgo="streamers">Add a streamer</button></div>`; }
  else {
    const order = { recording: 0, connecting: 1, reconnecting: 1, starting: 1, waiting: 2, error: 0, offline: 0 };
    const rows = [...lv.streamers].sort((a, b) => (order[a.state] ?? 3) - (order[b.state] ?? 3));
    el.innerHTML = `<ul class="smon">${rows.map((s) => {
      const p = SN.plat && SN.plat[s.username];
      return `<li class="st-${esc(s.state || "off")}"><span class="light" aria-hidden="true"></span>
        <span class="av" aria-hidden="true">${esc((s.username || "?")[0].toUpperCase())}</span>
        <div class="who"><b>${esc((p && p.name) || s.username)}</b><span class="small muted">${p ? `<span class="plat mono">${esc(p.platform)}</span> · ` : ""}${esc(s.title ? s.title + (s.category ? " · " + s.category : "") : s.detail || (s.running ? "" : "Not started"))}</span></div>
        ${chatMeter(s)}<span class="cm mono" title="Clips made this session">${s.clips_made ?? 0}<small>clips</small></span>${stateBadge(s.state)}</li>`;
    }).join("")}</ul>`;
  }
  snCss(el);
  $$("#ccStreamers [data-cgo]").forEach((b) => (b.onclick = () => go(b.dataset.cgo)));
}

function renderReview() {
  const el = $("#ccReview");
  if (!el) return;
  const ids = (SN.rq && SN.rq.ids) || [];
  if (!SN.rq) { el.innerHTML = '<p class="err small">Could not read the review queue.</p>'; return; }
  if (!ids.length) { el.innerHTML = '<p class="okline">Nothing is waiting for review.</p>'; return; }
  el.innerHTML = `<div class="rq"><div class="rq-n"><b class="mono">${ids.length}</b><span>${ids.length === 1 ? "clip waits" : "clips wait"} for a decision</span></div>
    <div class="rq-thumbs">${ids.slice(0, 4).map((id) => `<button class="rthumb" type="button" data-id="${id}" aria-label="Review clip ${id}"><img alt="" loading="lazy" src="/cardthumb/${id}"></button>`).join("")}</div></div>`;
  $$("#ccReview img").forEach((im) => im.addEventListener("error", () => im.closest(".rthumb").classList.add("noimg"), { once: true }));
  $$("#ccReview .rthumb").forEach((b) => (b.onclick = () => go("review")));
}

function renderHealthMini() {
  const el = $("#ccHealth"), y = SN.sys;
  if (!el) return;
  if (!y) { el.innerHTML = '<p class="err small">Could not read the PC readings.</p>'; return; }
  const disk = (y.disks || []).find((k) => k.total != null);
  el.innerHTML = [
    snGauge("CPU", y.cpu, y.cpu == null ? "N/A" : y.cpu.toFixed(0) + "%", y.cores ? `${y.cores} threads` : ""),
    snGauge("Memory", y.ram_percent, y.ram_percent.toFixed(0) + "%", gb(y.ram_free) + " free"),
    disk ? snGauge("Disk", disk.percent, disk.percent.toFixed(0) + "%", gb(disk.free) + " free") : snGauge("Disk", null, "N/A", ""),
    y.gpu ? snGauge("GPU", y.gpu.percent, y.gpu.percent + "%", y.gpu.name) : snGauge("GPU", null, "N/A", "Not readable here"),
  ].join("") + `<p class="small muted gfoot">This app (with its tools) uses <b class="mono">${gb(y.app_ram)}</b>.${y.ram_free < 700e6 ? ' <span class="err">Free memory is low.</span>' : ""}</p>`;
}

function renderActivity() {
  const el = $("#ccActivity");
  if (!el) return;
  const items = [], lv = SN.live, j = SN.jobs;
  if (lv) {
    for (const e of lv.events || []) items.push({ t: e.t, k: "detect", txt: `Chat spike · ${e.streamer}: ${e.msgs} msgs, ${e.x ?? "N/A"}x normal → ${e.status || "seen"}` });
    for (const r of lv.recovery || []) items.push({ t: r.t, k: ["giveup", "interrupted"].includes(r.kind) ? "bad" : "sys", txt: `${RKIND[r.kind] || r.kind}${r.streamer ? " · " + r.streamer : ""}: ${r.msg}` });
    for (const c of lv.feed || []) if (c.created) items.push({ t: c.created, k: "clip", txt: `New live clip · ${c.streamer}${c.duration != null ? ` (${c.duration.toFixed(0)} s)` : ""}` });
  }
  if (j) for (const x of j.jobs || []) {
    if (x.finished) items.push({ t: x.finished, k: x.status === "failed" ? "bad" : x.status === "done" ? "ok" : "sys", txt: `${JSTATE[x.status] || x.status} · ${x.title || x.kind}` });
    else if (x.started) items.push({ t: x.started, k: "run", txt: `Started · ${x.title || x.kind}` });
  }
  items.sort((a, b) => b.t - a.t);
  el.innerHTML = items.length ? items.slice(0, 14).map((i) => `<li class="a-${i.k}"><time class="mono">${hhmm(i.t)}</time><span>${esc(i.txt)}</span></li>`).join("")
    : '<li class="muted">No activity recorded yet.</li>';
}

async function loadCC() {
  if (SN.busy || document.hidden || page !== "home") return;
  SN.busy = true;
  const wantPlat = !SN.plat || nowS() - SN.platAt > 120;
  const [jb, lv, sy, rq, st] = await Promise.allSettled([api("/api/jobs"), api("/api/live"), api("/api/system"), api("/api/review/queue"),
    wantPlat ? api("/api/streamers") : Promise.resolve(null)]);
  SN.jobs = jb.status === "fulfilled" ? jb.value : null;
  SN.live = lv.status === "fulfilled" ? lv.value : null;
  SN.sys = sy.status === "fulfilled" ? sy.value : null;
  SN.rq = rq.status === "fulfilled" ? rq.value : null;
  if (st.status === "fulfilled" && st.value) {
    SN.plat = {}; SN.platAt = nowS();
    for (const s of st.value.streamers || []) if (s.username) SN.plat[s.username] = { platform: s.platform || "twitch", name: s.display_name || s.username };
  }
  if (SN.live) snRecordChat(SN.live.streamers);
  renderJobs(); renderStreamers(); renderReview(); renderHealthMini(); renderActivity(); renderStatus(); renderKpis();
  const u = $("#ccUpdated"); if (u) u.textContent = "Updated " + new Date().toLocaleTimeString();
  SN.busy = false;
}
function ccFromHome(d) { SN.home = d; renderStatus(); renderKpis(); bellUpdate(d); }
function ccOffline() { SN.home = null; renderStatus(); }
$("#ccRefresh").innerHTML = svgI("refresh");
$("#ccRefresh").onclick = () => { SN.busy = false; loadHome(false); loadCC(); };
document.addEventListener("visibilitychange", () => { if (!document.hidden && page === "home") loadCC(); });

// ---------- notifications bell: the same "needs you" items the studio reports on Home ----------
let bellItems = [];
function bellUpdate(d) {
  if (!d || !d.attention) return;
  bellItems = d.attention;
  const n = bellItems.length, c = $("#bellCount");
  c.textContent = n; c.classList.toggle("hidden", !n);
  $("#bellBtn").classList.toggle("has", n > 0);
  if (!$("#notePanel").classList.contains("hidden")) bellRender();
}
function bellRender() {
  $("#noteList").innerHTML = bellItems.length ? bellItems.map((a, i) => `<div class="note ${esc(a.level)}"><span class="ndot"></span><p>${esc(a.text)}</p>
      <button class="btn small" type="button" data-n="${i}">${esc(a.fix.label)}</button></div>`).join("")
    : '<p class="okline small">All good. Nothing needs you right now.</p>';
  $$("#noteList [data-n]").forEach((b) => (b.onclick = () => { bellClose(); homeFix(bellItems[+b.dataset.n].fix, b); }));
}
function bellClose() { $("#notePanel").classList.add("hidden"); $("#bellBtn").setAttribute("aria-expanded", "false"); }
$("#bellBtn").insertAdjacentHTML("afterbegin", svgI("bell"));
$("#bellBtn").onclick = (e) => {
  e.stopPropagation();
  const open = $("#notePanel").classList.contains("hidden");
  if (!open) return bellClose();
  bellRender(); $("#notePanel").classList.remove("hidden"); $("#bellBtn").setAttribute("aria-expanded", "true");
};
document.addEventListener("click", (e) => { if (!e.target.closest("#notePanel, #bellBtn")) bellClose(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") bellClose(); });

// ---------- page labels ("02 · STREAMERS") from the side menu order ----------
(() => {
  let group = "Overview", i = 0;
  for (const el of $$(".side nav > *, .side nav .navsub > *")) {
    if (el.classList.contains("navgroup")) { group = el.textContent.trim(); continue; }
    if (el.id === "navAdvToggle") { group = "Advanced"; continue; }
    if (el.id === "navAdv") continue;
    const p = el.dataset && el.dataset.page;
    if (!p) continue;
    i += 1;
    const h1 = document.querySelector(`#page-${p} .head h1`);
    if (h1 && !h1.previousElementSibling?.classList.contains("eyebrow"))
      h1.insertAdjacentHTML("beforebegin", `<div class="eyebrow"><span class="mono">${String(i).padStart(2, "0")}</span>${esc(group)}</div>`);
  }
})();

// ---------- live control room ----------
// Chat history is collected in this browser from each /api/live reading (every 3 s on the Live page, 8 s on Home).
// It starts empty when the page opens: the line only shows what was really read.
function snRecordChat(rows) {
  const t = nowS();
  for (const s of rows || []) {
    if (!s.running || !s.chat) continue;
    const h = (SN.hist[s.username] = SN.hist[s.username] || []);
    if (h.length && t - h[h.length - 1].t < 2) continue;
    h.push({ t, n: s.chat.n, base: s.chat.warm ? s.chat.base : null, thr: s.chat.warm && s.rules ? s.rules.threshold * s.chat.base : null });
    while (h.length > 160) h.shift();
  }
}
function snSpark(u) {
  const h = SN.hist[u] || [];
  if (h.length < 2) return '<p class="spark-empty small">Collecting chat readings…</p>';
  const W = 240, H = 56, span = Math.max(30, h[h.length - 1].t - h[0].t), t0 = h[h.length - 1].t - span;
  const top = Math.max(4, ...h.map((p) => Math.max(p.n, p.thr || 0))) * 1.15;
  const X = (t) => ((t - t0) / span) * W, Y = (v) => H - (v / top) * (H - 4) - 2;
  const pts = h.map((p) => `${X(p.t).toFixed(1)},${Y(p.n).toFixed(1)}`).join(" ");
  const last = h[h.length - 1];
  const thr = last.thr != null ? `<line class="sp-thr" x1="0" x2="${W}" y1="${Y(last.thr).toFixed(1)}" y2="${Y(last.thr).toFixed(1)}"/>` : "";
  const base = last.base != null ? `<line class="sp-base" x1="0" x2="${W}" y1="${Y(last.base).toFixed(1)}" y2="${Y(last.base).toFixed(1)}"/>` : "";
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Chat messages per 10 seconds, last ${Math.round(span / 60) || 1} min">
    ${base}${thr}<polygon class="sp-fill" points="0,${H} ${pts} ${X(last.t).toFixed(1)},${H}"/><polyline class="sp-line" points="${pts}"/>
    <circle class="sp-dot" cx="${X(last.t).toFixed(1)}" cy="${Y(last.n).toFixed(1)}" r="2.6"/></svg>`;
}
const evClass = (st) => { st = String(st || "").toLowerCase(); return /fail|error/.test(st) ? "ev-bad" : /done|clip|made|cut|ok/.test(st) ? "ev-ok" : "ev-wait"; };

function snTimeline(d) {
  const el = $("#liveTimeline");
  if (!el) return;
  const t1 = nowS(), t0 = t1 - SN.ltMin * 60, X = (t) => (100 * (t - t0)) / (t1 - t0);
  const names = new Set();
  for (const s of d.streamers) if (s.running) names.add(s.username);
  const evs = (d.events || []).filter((e) => e.t >= t0), clips = (d.feed || []).filter((c) => c.moment && c.moment >= t0);
  evs.forEach((e) => names.add(e.streamer)); clips.forEach((c) => names.add(c.streamer));
  const step = SN.ltMin <= 15 ? 180 : SN.ltMin <= 60 ? 600 : 3600;
  let ticks = "";
  for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) ticks += `<span class="tk" data-css="left:${X(t).toFixed(2)}%"><i></i>${hhmm(t)}</span>`;
  if (!names.size) { el.innerHTML = `<div class="ltl-ruler">${ticks}</div><p class="muted small ltl-none">Nobody is running and nothing was detected in this time range.</p>`; snCss(el); return; }
  const lanes = [...names].sort().map((n) => {
    const s = d.streamers.find((x) => x.username === n);
    const mk = evs.filter((e) => e.streamer === n).map((e) => `<button type="button" class="mk ev ${evClass(e.status)}" data-css="left:${X(e.t).toFixed(2)}%" data-ev="${e.id}"
        title="${esc(clockT(e.t))} · ${e.msgs} msgs · ${e.x ?? "N/A"}x normal · ${esc(e.status || "")}" aria-label="Chat spike at ${esc(clockT(e.t))}"></button>`).join("")
      + clips.filter((c) => c.streamer === n).map((c) => `<button type="button" class="mk clip" data-css="left:${X(c.moment).toFixed(2)}%;width:${Math.max(0.5, (100 * (c.duration || 20)) / (t1 - t0)).toFixed(2)}%" data-clip="${c.id}"
        title="Live clip · ${esc(clockT(c.moment))} · ${c.duration != null ? c.duration.toFixed(1) + " s" : ""}" aria-label="Live clip at ${esc(clockT(c.moment))}"></button>`).join("");
    return `<div class="lane ${s && s.state === "recording" ? "on" : ""}"><span class="lname">${esc(n)}</span><div class="ltrack">${mk}</div></div>`;
  }).join("");
  el.innerHTML = `<div class="ltl-ruler">${ticks}</div>${lanes}<div class="ltl-now" aria-hidden="true"></div>`;
  snCss(el);
  $$("#liveTimeline [data-ev]").forEach((b) => (b.onclick = () => {
    const row = document.querySelector(`#liveEvents [data-eid="${b.dataset.ev}"]`);
    if (row) { row.scrollIntoView({ block: "center", behavior: "smooth" }); row.classList.remove("flash"); void row.offsetWidth; row.classList.add("flash"); }
  }));
  $$("#liveTimeline [data-clip]").forEach((b) => (b.onclick = () => {
    const ph = document.querySelector(`#liveFeed .ph[data-id="${b.dataset.clip}"]`);
    if (ph) { ph.scrollIntoView({ block: "center", behavior: "smooth" }); ph.querySelector(".fplay")?.click(); }
  }));
}
$$("#ltRange button").forEach((b) => (b.onclick = () => {
  SN.ltMin = +b.dataset.min;
  $$("#ltRange button").forEach((x) => { x.classList.toggle("on", x === b); x.setAttribute("aria-checked", String(x === b)); });
  if (SN.lastLive) snTimeline(SN.lastLive);
}));

function snEvents(d) {
  const el = $("#liveEvents");
  if (!d.events.length) { el.innerHTML = '<p class="muted">No events yet. Chat needs about 2 minutes of history before an event can fire.</p>'; return; }
  const first = SN.seenDet == null;
  SN.seenDet = SN.seenDet || new Set();
  el.innerHTML = `<ol class="dets">${d.events.map((e) => {
    const fresh = !first && !SN.seenDet.has(e.id);
    SN.seenDet.add(e.id);
    return `<li class="det ${evClass(e.status)} ${fresh ? "reveal" : ""}" data-eid="${e.id}">
      <time class="mono">${clockT(e.t)}</time>
      <div class="dmain"><div class="dtop"><b>${esc(e.streamer)}</b><span class="mono dnum">${e.msgs} msgs · ${e.users} chatters · <em>${e.x ?? "N/A"}x</em> normal</span></div>
        ${(e.top || []).length ? `<div class="words">${(e.top || []).slice(0, 5).map(([w, n]) => `<span class="word">${esc(w)}<small>${n}</small></span>`).join("")}</div>` : ""}
        ${((e.hooks || [])[0] || {}).text ? `<p class="small muted">Hook: ${esc(e.hooks[0].text)}</p>` : ""}</div>
      <span class="tag dres">${esc(e.status || "")}${e.message ? ": " + esc(e.message) : ""}</span></li>`;
  }).join("")}</ol>`;
}

function snLive(d) {
  SN.lastLive = d;
  snRecordChat(d.streamers);
  $$("#liveGrid .spk[data-u]").forEach((x) => (x.innerHTML = snSpark(x.dataset.u)));
  snCss($("#liveGrid"));
  $$("#liveGrid .mon-thumb").forEach((im) => im.addEventListener("error", () => { im.classList.add("hidden"); window.snNoThumb.add(Number(im.src.split("/").pop())); }, { once: true }));
  const rec = d.streamers.filter((s) => s.state === "recording").length, run = d.streamers.filter((s) => s.running).length;
  const oa = $("#onAir");
  oa.className = "onair " + (rec ? "on" : run ? "watch" : "");
  oa.textContent = rec ? `On air · ${rec} recording` : run ? `Watching · ${run}` : "Standby";
  snTimeline(d); snEvents(d);
}
