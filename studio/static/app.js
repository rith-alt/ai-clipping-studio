"use strict";
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
let CSRF = null, page = "home", currentSession = null, watchJob = null, lastJobs = [];
const timers = {};

// ---------- helpers ----------
// App zoom (zoom.js): mouse positions and getBoundingClientRect() are in zoomed pixels, CSS sizes in unzoomed ones.
const zf = () => (window.appZoom ? window.appZoom.get() : 1);
function rectZ(el) { const r = el.getBoundingClientRect(), z = zf(); return { left: r.left / z, top: r.top / z, right: r.right / z, bottom: r.bottom / z, width: r.width / z, height: r.height / z }; }
const cx = (ev) => ev.clientX / zf(), cy = (ev) => ev.clientY / zf();
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const hms = (s) => { s = Math.max(0, Math.round(s)); return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };
const gb = (b) => (b == null ? "N/A" : b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : (b / 1e6).toFixed(0) + " MB");
const ago = (t) => { if (!t) return "never"; const s = Math.round(Date.now() / 1000 - t); return s < 60 ? `${s}s ago` : `${Math.round(s / 60)} min ago`; };

async function api(path, opts = {}) {
  const o = { method: opts.method || "GET", headers: {} };
  if (opts.body !== undefined) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(opts.body); }
  if (o.method !== "GET") o.headers["X-CSRF"] = CSRF || "";
  let r;
  try { r = await fetch(path, o); } catch { throw new Error("The studio is not answering. Check that its window is still open, then try again."); }
  let d = {};
  try { d = await r.json(); } catch { /* not json */ }
  if (r.status === 401 && path !== "/api/login") { showAuth(false); throw new Error("Please log in."); }
  if (!r.ok || d.ok === false) throw new Error(d.error || (r.status >= 500 ? "Something went wrong inside the studio. Try again; if it keeps happening, restart the studio." : `The studio said no (error ${r.status}). Reload the page and try again.`));
  return d;
}

function toast(msg, isBad = false) {
  const t = $("#toast"); t.textContent = msg; t.className = "toast show" + (isBad ? " bad" : "");
  clearTimeout(timers.toast); timers.toast = setTimeout(() => (t.className = "toast"), 3500);
}

function confirmBox(text) {
  return new Promise((res) => {
    $("#modalText").textContent = text; $("#modal").classList.remove("hidden");
    const done = (v) => { $("#modal").classList.add("hidden"); $("#modalYes").onclick = $("#modalNo").onclick = null; res(v); };
    $("#modalYes").onclick = () => done(true); $("#modalNo").onclick = () => done(false);
  });
}

// ---------- auth ----------
let setupMode = false;
function showAuth(setup) {
  setupMode = setup;
  $("#shell").classList.add("hidden"); $("#auth").classList.remove("hidden");
  $("#authText").textContent = setup ? "First start: choose a password (8+ characters). It is stored hashed on this PC only." : "Enter your password.";
  $("#pw2wrap").classList.toggle("hidden", !setup);
  $("#authBtn").textContent = setup ? "Set password" : "Log in";
  $("#pw1").autocomplete = setup ? "new-password" : "current-password";
  $("#pw1").value = $("#pw2").value = ""; $("#authErr").textContent = ""; $("#pw1").focus();
}
$("#authForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const d = setupMode
      ? await api("/api/setup", { method: "POST", body: { password: $("#pw1").value, confirm: $("#pw2").value } })
      : await api("/api/login", { method: "POST", body: { password: $("#pw1").value } });
    CSRF = d.csrf; enterApp();
  } catch (err) { $("#authErr").textContent = err.message; }
});
$("#logout").onclick = async () => { await api("/api/logout", { method: "POST" }).catch(() => {}); CSRF = null; showAuth(false); };

function enterApp() {
  $("#auth").classList.add("hidden"); $("#shell").classList.remove("hidden");
  go(page); pollJobs(); statusTick();
  // first start only: studios that already have streamers never see the guide by itself
  api("/api/home").then((d) => {
    if (!d.welcome_done && !d.streamers) { openWelcome(); return; }
    let done = false; try { done = localStorage.getItem("cs_tour_done") === "1"; } catch {}
    if (!done) setTimeout(startTour, 1200);
  }).catch(() => {});
}

// ---------- first-run welcome guide ----------
const wz = { step: 1, added: null, what: null };
function openWelcome() { wz.step = 1; wz.added = null; wz.what = null; showWz(); $("#welcome").classList.remove("hidden"); }
function showWz() {
  $$(".wzstep").forEach((x) => x.classList.toggle("hidden", +x.dataset.step !== wz.step));
  $$(".wzdots span").forEach((x, i) => x.classList.toggle("on", i < wz.step));
  $("#wzStepText").textContent = `Step ${wz.step} of 5`;
  $("#wzBack").classList.toggle("hidden", wz.step === 1 || wz.step === 5);
  $("#wzSkip").classList.toggle("hidden", wz.step === 5);
  $("#wzNext").textContent = wz.step === 1 ? "Let's start" : wz.step === 2 ? (wz.added ? "Next" : "Add streamer") : wz.step === 3 ? "Save and continue" : wz.step === 5 ? "Go to Home" : "Next";
  if (wz.step === 5) {
    const what = { live: "Live streams will be clipped by themselves.", past: "Past streams will be clipped by themselves.",
      both: "Live and past streams will be clipped by themselves.", none: "Nothing is clipped by itself yet: start clips from the Streamers page." }[wz.what || "none"];
    $("#wzSummary").textContent = `${wz.added ? `${wz.added} was added. ` : ""}${what} New clips show up under Review for you to check.`;
  }
}
async function closeWelcome() {
  $("#welcome").classList.add("hidden");
  await api("/api/home/welcome", { method: "POST", body: { done: true } }).catch(() => {});
  if (page === "home") loadHome(true);
}
$("#wzPlatform").onchange = () => {
  const yt = $("#wzPlatform").value === "youtube";
  $("#wzNameLabel").textContent = yt ? "Their YouTube channel link or @handle" : "Their Twitch name or link";
  $("#wzName").placeholder = yt ? "for example: @MrBeast" : "for example: ishowspeed";
};
$("#wzSkip").onclick = closeWelcome;
$("#wzBack").onclick = () => { wz.step = Math.max(1, wz.step - 1); showWz(); };
$("#wzNext").onclick = async () => {
  const btn = $("#wzNext");
  if (wz.step === 2 && !wz.added) {
    $("#wzErr").textContent = "";
    if (!$("#wzName").value.trim()) { $("#wzErr").textContent = "Type the streamer's name or link first."; return; }
    if (!$("#wzPerm").checked) { $("#wzErr").textContent = "Tick the permission box first. Without permission nothing can be clipped."; return; }
    btn.disabled = true; btn.textContent = "Adding...";
    try {
      const r = await api("/api/streamers", { method: "POST", body: { platform: $("#wzPlatform").value, input: $("#wzName").value, permission: true } });
      wz.added = (r.streamer && (r.streamer.display_name || r.streamer.username)) || $("#wzName").value.trim();
    } catch (err) {
      $("#wzErr").textContent = `Could not add this streamer: ${err.message}`; btn.disabled = false; showWz(); return;
    }
    btn.disabled = false;
  } else if (wz.step === 3) {
    wz.what = ($$('input[name="wzWhat"]').find((x) => x.checked) || {}).value || "none";
    btn.disabled = true; btn.textContent = "Saving...";
    try {
      await api("/api/live/auto", { method: "POST", body: { on: wz.what === "live" || wz.what === "both" } });
      await api("/api/autovod/on", { method: "POST", body: { on: wz.what === "past" || wz.what === "both" } });
    } catch (err) {
      $("#wzErr3").textContent = `Could not save this: ${err.message}. You can change it later on the Live clipping and Past streams pages.`;
      btn.disabled = false; showWz(); return;
    }
    btn.disabled = false;
  } else if (wz.step === 5) { closeWelcome(); go("home"); return; }
  wz.step = Math.min(5, wz.step + 1); showWz();
};

// ---------- navigation ----------
$$(".nav").forEach((b) => (b.onclick = () => go(b.dataset.page)));
function go(p) {
  page = p;
  $$(".nav").forEach((b) => b.classList.toggle("active", b.dataset.page === p));
  $$(".page").forEach((s) => s.classList.toggle("active", s.id === "page-" + p));
  if ($("#pageTitle")) $("#pageTitle").textContent = pageName(p);
  if (typeof tabSync === "function") tabSync(p);
  clearInterval(timers.sys); clearInterval(timers.live); clearInterval(timers.livepage); clearInterval(timers.av);
  updateNotice();
  if (p === "autovod") { loadAutoVod(true); timers.av = setInterval(() => loadAutoVod(false), 3000); }
  if (p === "live") { loadLive(); loadRecordings(); timers.livepage = setInterval(loadLive, 3000); }
  if (p === "streamers") { loadStreamers(true); loadLayoutProfiles(); timers.live = setInterval(loadStreamers, 5000); }
  if (p === "vod") loadVodPage();
  clearInterval(timers.old);
  if (p === "old") { loadOld(true); timers.old = setInterval(() => loadOld(false), 3000); }
  if (p === "library") loadLibrary();
  if (p === "review") loadReview();
  if (p === "system") { loadSystem(); timers.sys = setInterval(loadSystem, 3000); }
  clearInterval(timers.home);
  if (p !== "home") homeSeen = null;          // the "new clip" notice compares only while Home stays open
  clearInterval(timers.cc);
  if (p === "home") { loadHome(true); timers.home = setInterval(() => loadHome(false), 5000);
    if (typeof loadCC === "function") { loadCC(); timers.cc = setInterval(loadCC, 8000); } }
  if (p === "posting") loadPosting();
  if (p === "social") loadSocial();
  if (p === "tools") { $("#toolsSlot").appendChild($("#doctorCard")); loadDoctor(); }
  if (p === "settings" && $("#doctorCard").parentElement.id === "toolsSlot") $("#updApply").closest(".card").after($("#doctorCard"));
  if (["system", "old", "tools"].includes(p)) setAdv(true);
  if (p === "settings") { loadRemote(); loadFx(); loadSettings(); loadLiveSettings(); loadLayout(); loadCaptions(); loadStartup(); loadChannels(); loadHooks(); loadDoctor(); loadLen(); loadHookLib(); loadWords(); loadHardware(); loadUpdate(); }
}
$$("[data-go]").forEach((b) => (b.onclick = () => go(b.dataset.go)));

// ---------- Settings: tabs, one-line hints, advanced numbers hidden ----------
const SET_TAB = { "Use from your phone": "general", "Clip style": "clips", "Sounds": "general", "Look": "general", "Welcome guide": "general", "Start with Windows": "general", "Change password": "general",
  "Default clip settings": "clips", "Clip length": "clips", "Clip layout": "clips", "Headline (first 3 seconds)": "clips", "Live clipping": "clips",
  "Captions": "captions", "Moment words": "advanced",
  "Channels": "posting", "Updates": "updates", "Headline library": "advanced", "PC limits": "advanced", "Tools check": "advanced" };
const SET_EXPLAIN = { "Start with Windows": "Open the studio by itself when you turn on your PC.",
  "Change password": "The password you type to open the studio.",
  "Default clip settings": "How many moments to cut from one past stream, and where clips are saved.",
  "Clip length": "How long each clip is. \"Smart\" finds where the moment starts and ends for you.",
  "Clip layout": "How the stream is arranged in the tall 9:16 video (the shape used by Shorts, TikTok and Reels).",
  "Headline (first 3 seconds)": "The big text at the top of a clip that makes people stop scrolling.",
  "Live clipping": "When a live stream gets a clip: how excited chat must be, and where recordings are saved.",
  "Captions": "The words on screen that show what the streamer says.",
  "Moment words": "Words that mark an exciting or funny moment. Learned by itself; editing is optional.",
  "Channels": "Themes for your posting accounts (for example \"Funny moments\" or \"Highlights\"): each has its own look, titles and hashtags.",
  "Updates": "Get new versions of the studio.", "Headline library": "Your own list of headlines the studio can use.",
  "PC limits": "How much of your PC the studio may use, so it stays smooth.", "Tools check": "Which helper programs this PC has." };
const SET_HINT = {
  clips_dir: "The folder where finished clips are saved.", clip_len_mode: "Smart is best for most clips.",
  clip_use_speech: "Cleaner start and end; adds about half a minute per clip on a slow PC.",
  clip_payoff_first: "Shows the best part within the first 3 seconds.", clip_loop_end: "Ends on a frame that looks like the start, so the clip loops nicely.",
  layout: "Split needs the streamer's camera box (set on the Streamers page).", gameplay: "Crop fills the screen; full width keeps the whole game picture.",
  hook_pos: "Where the headline sits.", caption_auto: "Recommended. The clip without captions is kept too.",
  caption_model: "Only matters for Hindi, Telugu and other non-English streamers. Bigger = better but slower.",
  caption_engine: "The way captions are drawn. Keep the default unless you know you want another.", caption_effect: "How the words move on screen.",
  caption_font: "The letter style of the captions.", caption_backfill: "Adds captions to older clips when you are not using the PC.",
  caption_color: "Colour of normal words.", caption_highlight: "Colour of the word being spoken.", caption_outline: "Border around the letters so they are easy to read.",
  hook_engine: "How the headline is chosen.", hook_cold_open: "Starts with 2 seconds of the best moment, then plays from the beginning.",
  hook_sfx: "Plays a short sound when the headline appears (only sounds you own).", sfx_dir: "Folder with your own sound effects.",
  rec_dir: "Where live recordings are saved (they are big files).", live_quality: "Video quality to record, best first.",
};
function initSettings() {
  $$("#page-settings > .card").forEach((card) => {
    const h = card.querySelector("h2"), name = h ? h.textContent.trim() : "";
    card.dataset.tab = SET_TAB[name] || "advanced";
    if (SET_EXPLAIN[name] && !card.querySelector(".explain")) {
      const p = document.createElement("p"); p.className = "explain"; p.textContent = SET_EXPLAIN[name];
      (h.closest(".row") || h).after(p);
    }
    if (card.dataset.tab === "advanced") return;
    card.querySelectorAll("label").forEach((lab) => {
      const inp = lab.querySelector("input, select, textarea");
      if (!inp) return;
      if (inp.type === "number") lab.classList.add("adv");
      const hint = SET_HINT[inp.name];
      if (hint && !lab.querySelector(".hint")) { const sp = document.createElement("span"); sp.className = "hint"; sp.textContent = hint; lab.appendChild(sp); }
    });
    card.querySelectorAll("p.muted.small, p.small.muted").forEach((p) => { if (p.textContent.trim().length > 150) p.classList.add("adv"); });
  });
  setTab("general");
}
function setTab(t) {
  $$("#page-settings .tab").forEach((b) => { b.classList.toggle("active", b.dataset.stab === t); b.setAttribute("aria-selected", String(b.dataset.stab === t)); });
  $$("#page-settings > .card").forEach((c) => c.classList.toggle("hidden", c.dataset.tab !== t));
}
$$("#page-settings .tab").forEach((b) => (b.onclick = () => setTab(b.dataset.stab)));
$("#showAdv").onchange = () => $("#page-settings").classList.toggle("showadv", $("#showAdv").checked);
$("#openWelcome").onclick = () => openWelcome();
initSettings();

// ---------- Post it / Skip (8 s Undo: nothing is saved before that, so Undo never has to delete anything) ----------
const pend = new Map();
function lineState(c) {
  if (c.posted_text) return { k: "posted", text: `Posted to ${c.posted_text}` };
  if (c.approved_post || c.review === "reviewed") return { k: "line", text: "In posting line" };
  if (c.review === "rejected") return { k: "skipped", text: "Skipped" };
  return { k: "new", text: "Needs a decision" };
}
function decide(id, act, onHide, onRestore) {
  if (pend.has(id)) return;
  const t = setTimeout(() => commitDecision(id), 8000);
  pend.set(id, { act, t, onRestore });
  onHide();
  undoToast(act === "post" ? "Added to the posting line." : "Skipped. The files are kept.", () => {
    const p = pend.get(id); if (!p) return;
    clearTimeout(p.t); pend.delete(id); p.onRestore(); toast("Undone.");
  });
}
async function commitDecision(id) {
  const p = pend.get(id); if (!p) return;
  pend.delete(id);
  try {
    const d = await api(`/api/review/${id}`, { method: "POST", body: { action: p.act } });
    const c = libClips.find((x) => x.id === id);
    if (c) { if (p.act === "post") { c.review = "reviewed"; c.approved_post = 1; } else { c.review = "rejected"; c.approved_post = 0; } }
    if (p.act === "post") { celebrate(); if (d.warning) toast(d.warning, true); }
    if (page === "library") renderLibrary();
    loadHomeCounts();
  } catch (err) { toast(`Could not save that: ${err.message}. Try again.`, true); p.onRestore(); }
}
window.addEventListener("pagehide", () => {          // closing the window inside the 8 s: save it now
  for (const [id, p] of pend) {
    clearTimeout(p.t);
    fetch(`/api/review/${id}`, { method: "POST", keepalive: true, headers: { "Content-Type": "application/json", "X-CSRF": CSRF || "" },
      body: JSON.stringify({ action: p.act }) }).catch(() => {});
  }
  pend.clear();
});
function undoToast(text, onUndo) {
  const u = $("#undoToast");
  u.querySelector(".utext").textContent = text;
  u.classList.remove("show"); void u.offsetWidth; u.classList.add("show");
  const bar = u.querySelector(".ubar"); bar.style.animation = "none"; void bar.offsetWidth; bar.style.animation = "";
  u.querySelector(".uundo").onclick = () => { u.classList.remove("show"); onUndo(); };
  clearTimeout(timers.undo); timers.undo = setTimeout(() => u.classList.remove("show"), 8000);
}
async function unline(id) {
  try {
    await api(`/api/review/${id}`, { method: "POST", body: { action: "unline" } });
    const c = libClips.find((x) => x.id === id); if (c) { c.review = "needs_review"; c.approved_post = 0; }
    toast("Removed from the posting line. It is back in Review."); if (page === "library") renderLibrary(); loadHomeCounts();
  } catch (err) { toast(err.message, true); }
}
async function loadHomeCounts() { try { const d = await api("/api/review/queue"); setCount($("#navReviewCount"), d.ids.length); } catch {} }
function celebrate() {                              // calm success mark (no particles)
  const b = document.createElement("div"); b.className = "donemark"; b.setAttribute("aria-hidden", "true");
  b.innerHTML = '<svg viewBox="0 0 52 52"><circle cx="26" cy="26" r="24"/><path d="M15 27l7 7 15-16"/></svg>';
  document.body.appendChild(b); setTimeout(() => b.remove(), 1100);
}

// ---------- one box for every source ----------
let lbInfo = null;
async function lbCheck() {
  const text = $("#lbText").value.trim(), box = $("#lbResult");
  if (!text) { box.innerHTML = '<p class="muted">Paste a link or type a name first.</p>'; return; }
  box.innerHTML = '<div class="skel"></div><div class="skel short"></div>';
  try { lbInfo = await api("/api/link/check", { method: "POST", body: { text } }); }
  catch (err) { box.innerHTML = `<p class="err">${esc(err.message)}</p>`; lbInfo = null; return; }
  const i = lbInfo, s = i.streamer;
  let h = `<p class="lbwhat">This is <b>${esc(i.what)}</b>. The studio ${esc(i.does)}.</p>`;
  if (i.needs.length) h += `<p class="warn-text small">Needs: ${i.needs.map(esc).join("; ")}. Run ClipStudio-Setup.bat again or see Tools check.</p>`;
  if (i.action === "already") h += `<p class="okline">${esc(s.name)} is already on your list${s.permission ? "" : " (tick Permission confirmed on their card)"}.</p>`;
  else if (i.action === "add") h += `<label class="check"><input type="checkbox" id="lbPerm"> I have permission from this creator to clip their streams</label>
      <div class="row nomargin"><input id="lbName" placeholder="Display name (optional)" class="w14"><button id="lbGo" class="btn primary" type="button">Add ${esc(i.name || "creator")}</button></div>`;
  else if (s && !s.permission) h += `<p class="warn-text">This belongs to ${esc(s.name)}, but "Permission confirmed" is not ticked on their card yet.</p>`;
  else if (s) h += `<p>From <b>${esc(s.name)}</b>.</p><button id="lbGo" class="btn primary" type="button">Clip it</button>`;
  else if (i.choices.length) h += `<div class="row nomargin"><label class="inline">Whose stream is this? <select id="lbSlot">${i.choices.map((c) => `<option value="${c.slot}">${esc(c.name)}</option>`).join("")}</select></label>
      <button id="lbGo" class="btn primary" type="button">Clip it</button></div>`;
  else h += `<p class="warn-text">First add this creator (paste their channel link or name here and tick permission), then paste this link again.</p>`;
  box.innerHTML = `<div class="lbcard">${h}<p id="lbMsg" class="small"></p></div>`;
  const go = $("#lbGo");
  if (go) go.onclick = async () => {
    go.disabled = true; go.classList.add("loadingbtn");
    try {
      const r = await api("/api/link/go", { method: "POST", body: { text, permission: $("#lbPerm") ? $("#lbPerm").checked : false,
        display_name: $("#lbName") ? $("#lbName").value : "", slot: $("#lbSlot") ? $("#lbSlot").value : null } });
      toast(r.message); $("#lbMsg").className = "okline small"; $("#lbMsg").textContent = r.message;
      if (r.done === "added") { $("#lbText").value = ""; loadStreamers(true); }
      if (r.job_id) pollJobs();
    } catch (err) { $("#lbMsg").className = "err small"; $("#lbMsg").textContent = err.message; }
    go.disabled = false; go.classList.remove("loadingbtn");
  };
}
$("#lbForm").addEventListener("submit", (e) => { e.preventDefault(); lbCheck(); });
$("#lbText").addEventListener("paste", () => setTimeout(lbCheck, 50));
function openLinkBox() { go("streamers"); setTimeout(() => { $("#lbText").focus(); $("#lbText").scrollIntoView({ block: "center" }); }, 250); }

// ---------- looks (Signal Noir default = lime, Signal Cyan): remembered in this browser; old "warm" -> Signal Noir ----------
function applyTheme(t) {
  t = ["noir", "midnight"].includes(t) ? t : "noir";
  document.documentElement.dataset.theme = t;
  $$(".themebtn").forEach((b) => { b.classList.toggle("on", b.dataset.themePick === t); b.setAttribute("aria-checked", String(b.dataset.themePick === t)); });
  try { localStorage.setItem("cs_theme", t); } catch {}
}
$$(".themebtn").forEach((b) => (b.onclick = () => applyTheme(b.dataset.themePick)));
(() => { let t = "noir"; try { t = localStorage.getItem("cs_theme") || "noir"; } catch {} applyTheme(t); })();

// ---------- NOIR shell: icons, foldable side menu, page title, status bar ----------
const ICON = {
  home: '<path d="M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/>',
  streamers: '<circle cx="12" cy="8" r="4"/><path d="M4 20c1.5-4 4.5-6 8-6s6.5 2 8 6"/>',
  live: '<circle cx="12" cy="12" r="3"/><path d="M5.6 5.6a9 9 0 0 0 0 12.8M18.4 5.6a9 9 0 0 1 0 12.8"/>',
  autovod: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  vod: '<circle cx="6" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/><path d="M8 7.5L20 18M8 16.5L20 6"/>',
  library: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  review: '<circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.6 2.6L16.5 9"/>',
  posting: '<path d="M4 12l16-8-6 16-3-7z"/>',
  social: '<circle cx="6" cy="12" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="18" cy="18" r="2.5"/><path d="M8.2 10.8l7.6-3.6M8.2 13.2l7.6 3.6"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1L7 17M17 7l2.1-2.1"/>',
  system: '<path d="M3 12h4l3 7 4-14 3 7h4"/>', old: '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v10h14V9M10 13h4"/>',
  tools: '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-.6-.6-2.4z"/>',
  fold: '<path d="M15 6l-6 6 6 6"/>', undo: '<path d="M9 14L4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/>',
  redo: '<path d="M15 14l5-5-5-5"/><path d="M20 9H10a6 6 0 0 0 0 12h3"/>', star: '<path d="M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z"/>',
  advanced: '<path d="M4 6h16M4 12h10M4 18h6"/>',
};
const svgI = (k, cls = "ico") => `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[k] || ""}</svg>`;
$$(".nav[data-page]").forEach((b) => {
  const cnt = b.querySelector(".navcount");
  const label = [...b.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join("").trim();
  b.innerHTML = svgI(b.dataset.page) + `<span class="lbl">${esc(label)}</span>`;
  if (cnt) b.appendChild(cnt);
  if (!b.title) b.title = label;
});
$("#navAdvToggle").insertAdjacentHTML("afterbegin", svgI("advanced"));
$("#sideToggle").innerHTML = svgI("fold"); $("#undoBtn").innerHTML = svgI("undo"); $("#redoBtn").innerHTML = svgI("redo");
function setSide(folded) {
  $(".shell").classList.toggle("folded", folded);
  $("#sideToggle").setAttribute("aria-label", folded ? "Open the side menu" : "Fold the side menu");
  try { localStorage.setItem("cs_side_folded", folded ? "1" : "0"); } catch {}
}
$("#sideToggle").onclick = () => setSide(!$(".shell").classList.contains("folded"));
(() => { let f = false; try { f = localStorage.getItem("cs_side_folded") === "1"; } catch {} setSide(f); })();
function pageName(p) {
  const b = document.querySelector(`.nav[data-page="${p}"] .lbl`);
  return b ? b.textContent : p;
}
let savedTimer = null;
function markSaved(text = "Saved") {
  const s = $("#savedDot"); s.textContent = text; s.classList.remove("hidden", "pop"); void s.offsetWidth; s.classList.add("pop");
  $("#sbSaved").textContent = `All changes saved · ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  clearTimeout(savedTimer); savedTimer = setTimeout(() => s.classList.add("hidden"), 2200);
}
async function statusTick() {
  try {
    const d = await api("/api/home");
    $("#sbRec").innerHTML = d.recording.length ? `<span class="recdot"></span>Recording ${esc(listNames(d.recording))}` : "";
    if (d.load) { $("#sbLoad").textContent = d.load.level === "busy" ? "PC busy" : d.load.level === "slow" ? "Low memory: slow" : d.load.level === "working" ? "Making clips" : "PC has room";
      $("#sbLoad").className = "sbitem load-" + d.load.level; $("#sbLoad").title = d.load.text; }
    setCount($("#navReviewCount"), d.needs_review); setCount($("#tabReviewCount"), d.needs_review);
    noteCheck(d);
    if (typeof bellUpdate === "function") bellUpdate(d);
  } catch {}
}
setInterval(() => { if (CSRF) statusTick(); }, 15000);

// ---------- empty-state illustrations (inline SVG line art, theme colours, no images) ----------
const ART = {
  done: '<rect x="30" y="22" width="100" height="70" rx="10"/><path d="M58 58l14 14 30-30" class="acc"/><path d="M20 104h120" class="dim"/>',
  film: '<rect x="28" y="20" width="104" height="76" rx="10"/><path d="M28 38h104M28 78h104M46 20v18M64 20v18M82 20v18M100 20v18M118 20v18M46 78v18M64 78v18M82 78v18M100 78v18M118 78v18" class="dim"/><path d="M72 50l20 8-20 8z" class="acc"/>',
  people: '<circle cx="62" cy="46" r="14"/><path d="M36 92c4-16 14-24 26-24s22 8 26 24"/><circle cx="104" cy="50" r="10" class="dim"/><path d="M92 92c2-10 7-16 14-17" class="dim"/><path d="M112 22l3 6 6 1-4.5 4 1 6-5.5-3-5.5 3 1-6L104 29l6-1z" class="acc"/>',
  star: '<path d="M80 22l12 25 27 4-20 19 5 27-24-13-24 13 5-27-20-19 27-4z" class="acc"/><path d="M24 104h112" class="dim"/>',
};
function emptyArt(k) {
  return `<svg class="emptyart" viewBox="0 0 160 112" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ART[k] || ART.film}</svg>`;
}

// ---------- gallery: search, filters, favourites, hover preview, selection ----------
let favs = new Set(), libFilter = "all", selClip = null;
async function loadFavs() { try { favs = new Set((await api("/api/favs")).ids); } catch {} }
function galleryMatch(c) {
  const q = ($("#libSearch")?.value || "").trim().toLowerCase();
  if (q && ![c.title, c.display, c.streamer, c.game, c.name].some((v) => (v || "").toLowerCase().includes(q))) return false;
  if (libFilter === "recent") return (Date.now() / 1000 - (c.created || 0)) < 86400 * 2;
  if (libFilter === "fav") return favs.has(c.id);
  if (libFilter === "review") return lineState(c).k === "new";
  if (libFilter === "line") return lineState(c).k === "line" || lineState(c).k === "posted";
  return true;
}
$$(".gallerybar .chip").forEach((b) => (b.onclick = () => {
  libFilter = b.dataset.f; $$(".gallerybar .chip").forEach((x) => x.classList.toggle("on", x === b)); renderLibrary();
}));
$("#libSearch").addEventListener("input", () => { clearTimeout(timers.libq); timers.libq = setTimeout(renderLibrary, 180); });
function stopHover(ph) { ph.querySelectorAll("video.hoverprev").forEach((v) => { v.pause(); v.removeAttribute("src"); v.load(); v.remove(); }); }
function wireGalleryCard(card) {
  {
    const id = Number(card.dataset.id), ph = card.querySelector(".thumbbox");
    const star = document.createElement("button");
    star.type = "button"; star.className = "star" + (favs.has(id) ? " on" : "");
    star.setAttribute("aria-label", favs.has(id) ? "Remove from favourites" : "Add to favourites"); star.innerHTML = svgI("star");
    star.onclick = async (e) => {
      e.stopPropagation();
      const on = !favs.has(id);
      try { favs = new Set((await api(`/api/clips/${id}/fav`, { method: "POST", body: { on } })).ids);
        star.classList.toggle("on", on); star.setAttribute("aria-label", on ? "Remove from favourites" : "Add to favourites"); markSaved(on ? "Starred" : "Saved"); }
      catch (err) { toast(err.message, true); }
    };
    ph.appendChild(star);
    let hv = null;                                     // hover-to-preview: a silent loop after a short pause
    ph.addEventListener("mouseenter", () => {
      if (!ph.querySelector(".play")) return;
      hv = setTimeout(() => {
        const v = document.createElement("video");
        v.muted = true; v.loop = true; v.playsInline = true; v.preload = "auto"; v.className = "hoverprev"; v.src = `/media/${ph.dataset.id}#t=1`;
        v.addEventListener("loadeddata", () => v.classList.add("on"));
        ph.appendChild(v); v.play().catch(() => {});
      }, 280);
    });
    ph.addEventListener("mouseleave", () => { clearTimeout(hv); stopHover(ph); });
    card.addEventListener("click", (e) => {
      if (e.target.closest("button, a, input, select, textarea, details, video, label")) return;
      selClip = selClip === id ? null : id;
      $$("#libGrid .clip").forEach((x) => x.classList.toggle("selected", Number(x.dataset.id) === selClip));
    });
    if (selClip === id) card.classList.add("selected");
  }
}

// ---------- clip editor: non-destructive (2026-11-20) ----------
// Every change shows at once in the preview: only In-Out plays, the hook and captions are a live overlay, effects
// are shown with CSS. Nothing renders or queues while you edit: the changes are an edit list (kept in the clip's
// info file). Save (Ctrl+S) renders ONCE; the new file replaces the shown version on the same card.
const ed = { id: null, rootId: null, base: 0, dur: 0, fps: 30, inT: 0, outT: 0, zoom: 1, sel: "play", undo: [], redo: [], hist: [],
  st: { layout: "", hook: "", hook_off: true, cap_style: "", fx: {}, texts: [], hook_pos: null, cap_pos: null }, textSel: null, pvSel: null, nohook: null, txImg: {}, txSig: "", savedSnap: null, videoSnap: null, words: [], pv: null, pvImgs: {}, job: null, data: null };
const FX_KEY_WORDS = new Set("no way what wow insane crazy unreal huge never always best worst first last dead win won lost lose omg bro yo stop wait run go money broke million crash fail help why how".split(" "));
const FX_HEARD = { fx_music: "Music bed", fx_sfx: "Sound effects", fx_voice: "Voice effect" };
const tc = (t) => { t = Math.max(0, t || 0); const m = Math.floor(t / 60), s = Math.floor(t % 60), f = Math.round((t % 1) * 30) % 30;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${String(f).padStart(2, "0")}`; };
const edV = () => $("#edVideo");
const posCopy = (p) => (p ? { x: p.x, y: p.y, s: p.s } : null);
const edSnap = () => ({ inT: ed.inT, outT: ed.outT, layout: ed.st.layout, hook: ed.st.hook, hook_off: ed.st.hook_off, cap_style: ed.st.cap_style, fx: { ...ed.st.fx }, texts: txCopy(ed.st.texts),
  hook_pos: posCopy(ed.st.hook_pos), cap_pos: posCopy(ed.st.cap_pos) });
function edApply(s) { ed.inT = s.inT; ed.outT = s.outT; ed.st = { layout: s.layout, hook: s.hook, hook_off: s.hook_off, cap_style: s.cap_style, fx: { ...s.fx }, texts: txCopy(s.texts),
  hook_pos: posCopy(s.hook_pos), cap_pos: posCopy(s.cap_pos) };
  if (ed.textSel && !ed.st.texts.some((t) => t.id === ed.textSel)) ed.textSel = null; }
const edSame = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const edDirty = () => !!ed.savedSnap && !edSame(edSnap(), ed.savedSnap);
const edState = () => ({ start: +(ed.base + ed.inT).toFixed(2), end: +(ed.base + ed.outT).toFixed(2), layout: ed.st.layout,
  hook: ed.st.hook_off ? "" : ed.st.hook, hook_off: ed.st.hook_off, cap_style: ed.st.cap_style, fx: { ...ed.st.fx },
  texts: ed.st.texts.map((t) => ({ ...t, a: +(ed.base + t.a).toFixed(2), b: +(ed.base + t.b).toFixed(2) })),
  hook_pos: posCopy(ed.st.hook_pos), cap_pos: posCopy(ed.st.cap_pos) });
const fxWord = (w) => String(w || "").toLowerCase().replace(/[^a-z']/g, "");
function edFromServer(s, fxBase) {                 // server state (source times) -> editor snapshot (clip times)
  const fx = {}; Object.keys(ed.data.fx_names).forEach((k) => (fx[k] = k in (s.fx || {}) ? !!s.fx[k] : !!(fxBase || {})[k]));
  const fr = (t) => Math.round(t * ed.fps) / ed.fps;
  const outT = Math.abs(s.end - ed.base - ed.dur) < 0.25 ? ed.dur : fr(s.end - ed.base);
  return { inT: Math.abs(s.start - ed.base) < 0.02 ? 0 : fr(s.start - ed.base), outT, layout: s.layout || "", hook: s.hook || "",
    hook_off: !!s.hook_off || !s.hook, cap_style: s.cap_style || "", fx,
    texts: (s.texts || []).map((t) => ({ ...t, a: +(t.a - ed.base).toFixed(2), b: +(t.b - ed.base).toFixed(2) })),
    hook_pos: posCopy(s.hook_pos), cap_pos: posCopy(s.cap_pos) };
}
async function openEditor(id, reopen) {
  const pick = () => libClips.find((x) => x.id === id || (x.family_ids || []).includes(id));
  if (!pick()) { try { libClips = (await api("/api/clips")).clips; } catch {} }   // opened before the Library list loaded
  const c = pick() || {};
  const zoom = reopen ? ed.zoom : 1;
  go("editor");
  $("#edShimmer").classList.remove("hidden");
  let d, r;
  try { [d, r] = await Promise.all([api(`/api/clips/${id}/edits`), api(`/api/clips/${id}/recut`)]); }
  catch (err) { toast(`Could not open this clip: ${err.message}`, true); go("library"); return; }
  Object.assign(ed, { id, rootId: d.root_id, best: d.shown_id, base: d.start, dur: 0, inT: 0, outT: 0, undo: [], redo: [], hist: [], zoom, sel: "play", textSel: null, pvSel: null, nohook: d.nohook || null, txImg: {}, txSig: "",
    lo: 0, hi: 0, srcMin: r.min, srcMax: r.max, maxLen: r.max_len, words: d.words || [], data: d, savedSnap: null, videoSnap: null, job: d.job ? d.job.id : null });
  $("#pageTitle").textContent = `Editor · ${c.title || c.name || "clip"}`;
  const v = edV();
  v.src = `/media/${d.clean_id}`;                   // the version WITHOUT burned captions: captions are a live overlay
  const nh = $("#edNoHook"); nh.pause(); nh.removeAttribute("src"); nh.dataset.url = ""; nh.dataset.loaded = ""; nh.load(); nh.classList.add("hidden");
  nh.onloadeddata = () => { if (nh.dataset.url) { nh.dataset.loaded = "1"; edOverlay(); } };
  nh.onseeked = () => edOverlay();
  clearTimeout(timers.ednohook);
  v.onloadedmetadata = () => {
    ed.dur = v.duration || (d.end - d.start); $("#edDur").textContent = tc(ed.dur);
    ed.videoSnap = edFromServer(d.saved);
    edApply(ed.videoSnap); ed.savedSnap = edSnap();
    if (d.pending && d.job) { edApply(edFromServer(d.pending, d.saved.fx)); ed.savedSnap = edSnap(); }   // a Save is being made
    // room before / after the clip that still exists in the recording or VOD (at most 5 s each side)
    ed.lo = -Math.min(5, r.min != null ? Math.max(0, ed.base - r.min) : 5);
    ed.hi = ed.dur + Math.min(5, r.max != null ? Math.max(0, r.max - (ed.base + ed.dur)) : 5);
    edInspector(c, d);
    $("#edShimmer").classList.add("hidden");
    edRecord("Opened the clip");
    if (d.draft) {
      ed.undo.push(edSnap()); edApply(edFromServer(d.draft, d.saved.fx)); edRecord("Your unsaved changes (kept from last time)");
      if (!reopen) toast("Your unsaved changes are back. Press Save to make them, or Discard changes.");
    }
    $("#edZoom").value = ed.zoom;
    edLayout(); edRefresh(true); edOvBox(); edPreviewFetch(true); edJobWatch();
  };
  v.ontimeupdate = () => { edPlayhead(); edOverlay(); };
  ed.pv = null; ed.pvImgs = {}; ed.capShown = null; edLoading(true);
  v.onwaiting = v.onseeking = () => edLoading(true);
  v.oncanplay = v.onplaying = v.onseeked = () => edLoading(false);
  v.onplay = v.onpause = () => { $("#edPlay").innerHTML = v.paused ? "&#9654;" : "&#10074;&#10074;"; if (!v.paused) edTick(); };
  $("#tlStrip").style.backgroundImage = `url(/api/clips/${d.clean_id}/strip.jpg)`;
  ed.peaks = null;
  api(`/api/clips/${d.clean_id}/wave`).then((w) => { ed.peaks = w.peaks; edWave(); }).catch(() => {});
}
function edTick() {                                 // smooth overlay while playing (timeupdate is only ~4 per second)
  const v = edV(); if (page !== "editor" || v.paused) return;
  edPlayhead(); edOverlay(); requestAnimationFrame(edTick);
}
function pps() { return ($("#tlScroll").clientWidth * ed.zoom) / Math.max(0.1, ed.hi - ed.lo); }
const t2x = (t) => (t - ed.lo) * pps(), x2t = (x) => Math.min(ed.hi, Math.max(ed.lo, ed.lo + x / pps()));
function edLayout() {
  if (!ed.dur) return;
  const w = $("#tlScroll").clientWidth * ed.zoom;
  $("#tlInner").style.width = `${w}px`;
  const x0 = t2x(0), x1 = t2x(ed.dur);                // the clip itself; the parts outside come from the recording
  $("#tlStrip").style.left = `${x0}px`; $("#tlStrip").style.width = `${x1 - x0}px`; $("#tlStrip").style.backgroundSize = `${x1 - x0}px 100%`;
  $("#tlWave").style.left = `${x0}px`;
  $("#tlPadL").style.width = `${x0}px`; $("#tlPadR").style.left = `${x1}px`; $("#tlPadR").style.width = `${w - x1}px`;
  const before = Math.max(0, -ed.inT), after = Math.max(0, ed.outT - ed.dur);
  $("#edExtra").textContent = before || after ? `${before ? `+${before.toFixed(1)} s before` : ""}${before && after ? " and " : ""}${after ? `+${after.toFixed(1)} s after` : ""} the clip (taken from the recording when you Save)` : "";
  const xi = t2x(ed.inT), xo = t2x(ed.outT);
  $("#hIn").style.left = `${xi}px`; $("#hOut").style.left = `${xo}px`;
  $("#tlSel").style.left = `${xi}px`; $("#tlSel").style.width = `${xo - xi}px`;
  $("#tlDimL").style.width = `${xi}px`; $("#tlDimR").style.left = `${xo}px`;
  $("#edIn").textContent = (ed.inT < 0 ? "-" : "") + tc(Math.abs(ed.inT)); $("#edOut").textContent = tc(ed.outT); $("#edLen").textContent = `${(ed.outT - ed.inT).toFixed(2)} s`;
  const span = ed.hi - ed.lo, step = ed.zoom * $("#tlScroll").clientWidth / span > 60 ? 1 : span > 40 ? 5 : 2;
  let marks = "";
  for (let t = Math.ceil(ed.lo / step) * step; t <= ed.hi + 0.01; t += step) marks += `<span data-x="${t2x(t)}">${t < 0 ? "-" : ""}${tc(Math.abs(t)).slice(0, 5)}</span>`;
  $("#tlRuler").innerHTML = marks;
  $$("#tlRuler span").forEach((s) => (s.style.left = `${s.dataset.x}px`));
  edWave(); edPlayhead(); edTimelineTexts();
}
function edWave() {
  const cv = $("#tlWave"); if (!ed.peaks || !ed.dur) return;
  const w = Math.min(16000, Math.round(t2x(ed.dur) - t2x(0))), h = cv.clientHeight || 48;
  cv.width = w; cv.height = h; cv.style.width = `${w}px`;
  const g = cv.getContext("2d"), css = getComputedStyle(document.documentElement);
  g.clearRect(0, 0, w, h); g.fillStyle = css.getPropertyValue("--cyan").trim() || "#38D9F5"; g.globalAlpha = .55;
  const n = ed.peaks.length;
  for (let x = 0; x < w; x += 2) { const p = ed.peaks[Math.floor(x / w * n)] || 0; const bh = Math.max(1, p * (h - 4)); g.fillRect(x, (h - bh) / 2, 1.4, bh); }
}
function edPlayhead() {
  const v = edV(); if (!ed.dur) return;
  $("#tlPlay").style.left = `${t2x(v.currentTime)}px`; $("#edTime").textContent = tc(v.currentTime);
  if (!v.paused && v.currentTime >= Math.min(ed.outT, ed.dur)) { v.pause(); v.currentTime = Math.min(ed.outT, ed.dur); }
}
function snapT(t) {
  if (!$("#edSnap").checked) return t;
  const tol = 8 / pps();
  for (const s of [edV().currentTime, 0, ed.dur, ed.lo, ed.hi, ed.inT, ed.outT]) if (Math.abs(t - s) < tol) return s;
  return t;
}
function edSetRaw(which, t) {
  t = Math.round(t * ed.fps) / ed.fps;
  if (which === "in") ed.inT = Math.min(Math.max(ed.lo, t), ed.outT - 1);
  else ed.outT = Math.max(Math.min(ed.hi, t), ed.inT + 1);
}
function edChange(label, fn) {                      // one change: undo step + live preview (nothing is rendered)
  const before = edSnap(); fn();
  if (edSame(before, edSnap())) return false;
  ed.undo.push(before); ed.redo = []; edRecord(label); edLayout(); edRefresh();
  return true;
}
const edSet = (which, t, label) => edChange(label, () => edSetRaw(which, t));
function edRecord(label) {
  ed.hist.push({ label, at: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }), snap: edSnap() });
  $("#undoBtn").disabled = !ed.undo.length; $("#redoBtn").disabled = !ed.redo.length;
  renderHistory();
}
function renderHistory() {                         // visual undo history: click a step to go back to it
  const ol = document.querySelector("#edHist"); if (!ol) return;
  ol.innerHTML = ed.hist.slice(-30).map((h, i, arr) => `<li data-i="${ed.hist.length - arr.length + i}" class="${i === arr.length - 1 ? "cur" : ""}"><span>${esc(h.label)}</span><time>${h.at}</time></li>`).reverse().join("");
  ol.querySelectorAll("li").forEach((li) => (li.onclick = () => { const h = ed.hist[Number(li.dataset.i)]; edChange(`Back to: ${h.label}`, () => edApply(h.snap)); }));
}
function edUndo() { if (!ed.undo.length) return; ed.redo.push(edSnap()); edApply(ed.undo.pop()); edRecord("Undo"); edLayout(); edRefresh(); }
function edRedo() { if (!ed.redo.length) return; ed.undo.push(edSnap()); edApply(ed.redo.pop()); edRecord("Redo"); edLayout(); edRefresh(); }
function edRefresh(first) {                         // after any change: unsaved badge, inspector, overlay, keep the edit list
  const dirty = edDirty();
  $("#edDirty").classList.toggle("hidden", !dirty);
  $("#edSave").disabled = !dirty; $("#edDiscard").disabled = !dirty;
  $("#edSave").textContent = ed.job && dirty ? "Save again" : "Save";
  edSyncInspector(); edPreviewFetch(); edOverlay(); edTextsFetch(); edTextPanel(); edTimelineTexts();
  if (first) return;
  clearTimeout(timers.eddraft); timers.eddraft = setTimeout(edDraftPut, 600);
}
async function edDraftPut() {                       // the edit list goes in the clip's info file (nothing renders)
  clearTimeout(timers.eddraft);
  if (!ed.rootId) return;
  const dirty = edDirty();
  try {
    await api(`/api/clips/${ed.rootId}/edits`, { method: "PUT", body: { draft: dirty ? edState() : null, changes: ed.hist.map((h) => ({ what: h.label, at: h.at })) } });
    markSaved(dirty ? "Changes kept (not saved yet)" : "Saved");
  } catch {}
}
function dragHandle(el, which) {
  el.addEventListener("pointerdown", (e) => {
    e.preventDefault(); el.setPointerCapture(e.pointerId); ed.sel = which; el.focus();
    const start = edSnap(), box = rectZ($("#tlInner"));
    const move = (ev) => { edSetRaw(which, snapT(x2t(cx(ev) - box.left))); edLayout(); edV().currentTime = Math.min(ed.dur, Math.max(0, which === "in" ? ed.inT : ed.outT)); };
    const up = () => { el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", up);
      if (!edSame(start, edSnap())) { ed.undo.push(start); ed.redo = []; edRecord(which === "in" ? "Moved the start" : "Moved the end"); edRefresh(); } };
    el.addEventListener("pointermove", move); el.addEventListener("pointerup", up);
  });
  el.addEventListener("focus", () => (ed.sel = which));
}
dragHandle($("#hIn"), "in"); dragHandle($("#hOut"), "out");
$("#tlInner").addEventListener("pointerdown", (e) => {          // click / drag on the timeline moves the playhead
  if (e.target.closest(".tl-h, .tlt")) return;
  const box = rectZ($("#tlInner")); ed.sel = "play";
  const seek = (ev) => { edV().currentTime = Math.min(ed.dur, Math.max(0, snapT(x2t(cx(ev) - box.left)))); edPlayhead(); edOverlay(); };
  seek(e); const el = $("#tlInner"); el.setPointerCapture(e.pointerId);
  const up = () => { el.removeEventListener("pointermove", seek); el.removeEventListener("pointerup", up); };
  el.addEventListener("pointermove", seek); el.addEventListener("pointerup", up);
});
$("#tlInner").addEventListener("pointermove", (e) => {            // hover preview: timecode + filmstrip frame
  const box = rectZ($("#tlInner")), x = cx(e) - box.left, t = x2t(x), hv = $("#tlHover");
  hv.style.left = `${x}px`; hv.querySelector(".tc").textContent = tc(t); hv.classList.add("on");
  const th = hv.querySelector(".thumb"), k = Math.min(23, Math.max(0, Math.floor(t / ed.dur * 24)));
  th.classList.toggle("outside", t < 0 || t > ed.dur);
  th.style.backgroundImage = $("#tlStrip").style.backgroundImage; th.style.backgroundSize = "2400% 100%"; th.style.backgroundPosition = `${k / 23 * 100}% 0`;
});
$("#tlInner").addEventListener("pointerleave", () => $("#tlHover").classList.remove("on"));
function edZoomTo(z) {                             // zoom, keeping the playhead in view
  const sc = $("#tlScroll"), v = edV();
  ed.zoom = Math.min(12, Math.max(1, z)); $("#edZoom").value = ed.zoom; edLayout();
  sc.scrollLeft = ed.zoom === 1 ? 0 : t2x(v.currentTime) - sc.clientWidth / 2;
}
$("#tlScroll").addEventListener("wheel", (e) => {                 // Ctrl + wheel = zoom around the mouse
  if (!e.ctrlKey) return;
  e.preventDefault();
  const sc = $("#tlScroll"), box = rectZ(sc), t = x2t(cx(e) - box.left + sc.scrollLeft);
  ed.zoom = Math.min(12, Math.max(1, ed.zoom * (e.deltaY < 0 ? 1.2 : 1 / 1.2))); $("#edZoom").value = ed.zoom; edLayout();
  sc.scrollLeft = t2x(t) - (cx(e) - box.left);
}, { passive: false });
$("#edZoom").oninput = () => { ed.zoom = Number($("#edZoom").value); edLayout(); };
$("#edZoomIn").onclick = () => edZoomTo(ed.zoom * 1.5);
$("#edZoomOut").onclick = () => edZoomTo(ed.zoom / 1.5);
$("#edPlay").innerHTML = "&#9654;";
$("#edPlay").onclick = () => {                       // plays only the In-Out part
  const v = edV();
  if (v.paused) { const a = Math.max(0, ed.inT), b = Math.min(ed.outT, ed.dur); if (v.currentTime < a - 0.02 || v.currentTime >= b - 0.05) v.currentTime = a; v.play(); }
  else v.pause();
};
$("#edBack").onclick = () => {
  edV().pause();
  if (edDirty()) { edDraftPut(); toast("Your changes are kept (not saved yet). Open the editor again to Save or Discard them."); }
  go("library");
};
// ----- live preview overlay: hook + captions drawn by the render's own code (pictures), effects (CSS) -----
function edOvBox() {                                // the overlay sits exactly on the video picture
  const v = edV(), box = $("#edOv"), pv = rectZ(v.parentElement);
  if (!v.videoWidth || !pv.width) return;
  const s = Math.min(pv.width / v.videoWidth, pv.height / v.videoHeight), w = v.videoWidth * s, h = v.videoHeight * s;
  box.style.left = `${(pv.width - w) / 2}px`; box.style.top = `${(pv.height - h) / 2}px`;
  box.style.width = `${w}px`; box.style.height = `${h}px`; box.style.setProperty("--u", `${h / 1920}px`);
  edPvPlace();
}
const pct = (v) => `${(v / 1920) * 100}%`;
function edPvPlace() {                              // put the pictures where the render puts the text (1080x1920 px)
  const p = ed.pv; if (!p) return;
  if (p.band) { $("#edCapImg").style.top = pct(p.band.top); $("#edCapImg").style.height = pct(p.band.h); }
  if (p.hook) { $("#edHookImg").style.top = pct(p.hook.top); $("#edHookImg").style.height = pct(p.hook.h); }
  const sf = ed.data && ed.data.safe, sa = $("#edSafe");
  if (sf) { sa.style.left = `${(sf[0] / 1080) * 100}%`; sa.style.width = `${((sf[2] - sf[0]) / 1080) * 100}%`; sa.style.top = pct(sf[1]); sa.style.height = pct(sf[3] - sf[1]); }
  if (!ed.pvDrag) { pvFrame("hook"); pvFrame("cap"); ["#edHookImg", "#edCapImg"].forEach((q) => { $(q).style.translate = ""; $(q).style.scale = ""; }); }
}
// ----- hook + captions on the video: select, drag (snap to centre / thirds), corners = size (2026-11-21) -----
const PV = { hook: { sel: "#edHookSel", img: "#edHookImg", key: "hook_pos", name: "hook" }, cap: { sel: "#edCapSel", img: "#edCapImg", key: "cap_pos", name: "captions" } };
const pvInfo = (k) => (ed.pv ? (k === "hook" ? ed.pv.hook : ed.pv.cap) : null);
function pvFrame(k, box) {                          // the move / resize frame around the hook or the caption line
  const el = $(PV[k].sel), inf = pvInfo(k), b = box || (inf && inf.box);
  if (!b) { el.classList.add("hidden"); return; }
  el.style.left = `${(b[0] / 1080) * 100}%`; el.style.width = `${(b[2] / 1080) * 100}%`; el.style.top = pct(b[1]); el.style.height = pct(b[3]);
}
function pvSelect(k) {
  ed.pvSel = k;
  if (k) { ed.textSel = null; edTextPanel(); edTextsShow(); edTimelineTexts(); }
  if (k === "hook") { const v = edV(), hs = ed.data.hook_seconds || 3; if (v.currentTime > Math.max(0, ed.inT) + hs - 0.1 || v.currentTime < Math.max(0, ed.inT)) { v.pause(); v.currentTime = Math.max(0, ed.inT) + 0.4; } edNoHookNeed(); }
  if (k === "cap" && ed.pv && ed.pv.events.length) {
    const v = edV(), t = v.currentTime;
    if (!ed.pv.events.some((e) => t >= e.a && t < e.b)) { const e = ed.pv.events.find((x) => x.a >= Math.max(0, ed.inT)) || ed.pv.events[0]; v.pause(); v.currentTime = e.a + Math.min(0.2, (e.b - e.a) / 2); }
  }
  $$(".pvsel").forEach((x) => x.classList.toggle("sel", x.dataset.k === k));
  edOverlay(); edPosPanel();
}
function pvClamp(k, cxp, cyp, w, h) {               // keep the whole box inside the safe area (frame px)
  const sf = (ed.data && ed.data.safe) || [40, 96, 1040, 1536];
  const x = w >= sf[2] - sf[0] ? 540 : Math.min(sf[2] - w / 2, Math.max(sf[0] + w / 2, cxp));
  const y = h >= sf[3] - sf[1] ? (sf[1] + sf[3]) / 2 : Math.min(sf[3] - h / 2, Math.max(sf[1] + h / 2, cyp));
  return [x, y];
}
function pvShowMove(k, b0, nx, ny, kk) {            // live picture while dragging (the PC redraws it when you let go)
  const w = b0[2] * kk, h = b0[3] * kk, im = $(PV[k].img), ov = rectZ($("#edOv")), f = ov.width / 1080;
  pvFrame(k, [nx - w / 2, ny - h / 2, w, h]);
  const ocx = b0[0] + b0[2] / 2, ocy = b0[1] + b0[3] / 2, top = k === "hook" ? ed.pv.hook.top : ((ed.pv.band || {}).top || 0);
  im.style.transformOrigin = `${ocx * f}px ${(ocy - top) * f}px`;
  im.style.translate = `${(nx - ocx) * f}px ${(ny - ocy) * f}px`; im.style.scale = kk === 1 ? "" : `${kk}`;
}
function pvGuides(gx, gy) {
  const v = $("#edGuideV"), h = $("#edGuideH");
  v.classList.toggle("hidden", gx == null); h.classList.toggle("hidden", gy == null);
  if (gx != null) v.style.left = `${(gx / 1080) * 100}%`;
  if (gy != null) h.style.top = pct(gy);
}
function pvWire(k) {
  const el = $(PV[k].sel);
  el.addEventListener("dblclick", () => { if (k === "hook" && $("#edHook")) { $("#edHook").focus(); $("#edHook").select(); } });
  el.addEventListener("pointerdown", (e) => {
    e.preventDefault(); e.stopPropagation();
    if (ed.pvSel !== k) pvSelect(k);
    const inf = pvInfo(k); if (!inf || !inf.box) return;
    const handle = e.target.closest(".txh"), start = edSnap(), b0 = inf.box.slice(), pos0 = inf.pos || { x: 0.5, y: 0.5, s: 1 };
    const ov = rectZ($("#edOv")), f = ov.width / 1080, x0 = cx(e), y0 = cy(e);
    const ocx = b0[0] + b0[2] / 2, ocy = b0[1] + b0[3] / 2;
    const d0 = Math.max(4, Math.hypot(x0 - (ov.left + ocx * f), y0 - (ov.top + ocy * f)));
    el.setPointerCapture(e.pointerId); ed.pvDrag = k; $("#edSafe").classList.remove("hidden"); edOverlay();
    let nx = ocx, ny = ocy, kk = 1;
    const move = (ev) => {
      if (handle) {
        kk = Math.hypot(cx(ev) - (ov.left + ocx * f), cy(ev) - (ov.top + ocy * f)) / d0;
        kk = Math.min(2.5 / pos0.s, Math.max(0.4 / pos0.s, kk));
        [nx, ny] = pvClamp(k, ocx, ocy, b0[2] * kk, b0[3] * kk); pvGuides(null, null);
      } else {
        let tx = ocx + (cx(ev) - x0) / f, ty = ocy + (cy(ev) - y0) / f, gx = null, gy = null;
        if (!ev.altKey) {                           // snap to the centre and the thirds (hold Alt to place freely)
          for (const c of [540, 360, 720]) if (Math.abs(tx - c) < 16) { tx = c; gx = c; break; }
          for (const c of [960, 640, 1280]) if (Math.abs(ty - c) < 16) { ty = c; gy = c; break; }
        }
        [nx, ny] = pvClamp(k, tx, ty, b0[2], b0[3]);
        pvGuides(gx != null && nx === gx ? gx : null, gy != null && ny === gy ? gy : null);
      }
      pvShowMove(k, b0, nx, ny, kk);
    };
    const up = () => {
      el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", up); el.removeEventListener("pointercancel", up);
      ed.pvDrag = null; pvGuides(null, null); $("#edSafe").classList.add("hidden");
      if (Math.abs(nx - ocx) < 0.5 && Math.abs(ny - ocy) < 0.5 && kk === 1) { edPvPlace(); return; }
      ed.st[PV[k].key] = { x: +(nx / 1080).toFixed(5), y: +(ny / 1920).toFixed(5), s: +(pos0.s * kk).toFixed(3) };
      if (!edSame(start, edSnap())) { ed.undo.push(start); ed.redo = []; edRecord(`${handle ? "Resized" : "Moved"} the ${PV[k].name}`); edRefresh(); }
      edPosPanel();
    };
    el.addEventListener("pointermove", move); el.addEventListener("pointerup", up); el.addEventListener("pointercancel", up);
  });
}
pvWire("hook"); pvWire("cap");
function pvNudge(k, dx, dy) {                       // arrow keys: 1 px (Shift: 10 px) in the 1080x1920 frame
  const inf = pvInfo(k); if (!inf || !inf.box) return;
  const ln = ed.pvNudge, b = inf.box;
  const cur = ln && ln.k === k && Date.now() - ln.at < 1500 && ed.st[PV[k].key] ? ed.st[PV[k].key] : (inf.pos || ed.st[PV[k].key]);
  const [nx, ny] = pvClamp(k, cur.x * 1080 + dx, cur.y * 1920 + dy, b[2], b[3]);
  txLive(`Nudged the ${PV[k].name}`, () => { ed.st[PV[k].key] = { x: +(nx / 1080).toFixed(5), y: +(ny / 1920).toFixed(5), s: cur.s || 1 }; });
  ed.pvNudge = { k, at: Date.now() };
  if (ed.pv) pvShowMove(k, b, nx, ny, 1);
  edPosPanel();
}
function edPosPanel() {                             // the small "Position" lines in the side panel
  const h = $("#edHookPosTxt"), c = $("#edCapPosTxt"); if (!h || !c) return;
  const say = (p) => (p ? `moved by you (size ${Math.round((p.s || 1) * 100)}%)` : "default place");
  h.textContent = say(ed.st.hook_pos); c.textContent = say(ed.st.cap_pos);
  $("#edHookPosReset").disabled = !ed.st.hook_pos; $("#edCapPosReset").disabled = !ed.st.cap_pos;
}
// ----- the first seconds WITHOUT the old hook (a small job, once per version): the new hook shows cleanly -----
async function edNoHookNeed() {
  const nh = ed.nohook; if (!ed.rootId || !nh || nh.state === "ready" || nh.state === "unsupported" || nh.state === "failed") return;
  if (nh.state === "none") {
    try { ed.nohook = (await api(`/api/clips/${ed.rootId}/edits/nohook`, { method: "POST" })).nohook; } catch { return; }
  }
  edNoHookPoll();
}
function edNoHookPoll() {
  clearTimeout(timers.ednohook);
  if (!ed.nohook || ed.nohook.state !== "making") { edOverlay(); return; }
  const root = ed.rootId;
  timers.ednohook = setTimeout(async () => {
    if (page !== "editor" || ed.rootId !== root) return;
    try { ed.nohook = (await api(`/api/clips/${root}/edits/nohook`)).nohook; } catch {}
    edNoHookPoll();
  }, 2500);
}
document.addEventListener("emojistyle", () => { if (ed.rootId) { ed.txSig = ""; edTextsFetch(); edPreviewFetch(true); } });
function edPreviewFetch(now) {                      // ask the PC for this state's hook + caption pictures (no render)
  clearTimeout(timers.edpv);
  timers.edpv = setTimeout(async () => {
    if (!ed.rootId) return;
    const sent = JSON.stringify(edState()), root = ed.rootId;
    let p;
    try { p = await api(`/api/clips/${root}/edits/preview`, { method: "POST", body: { state: JSON.parse(sent) } }); } catch { return; }
    if (ed.rootId !== root) return;
    ed.pvImgs = ed.pvImgs && ed.pv && ed.pv.key === p.key ? ed.pvImgs : {};
    const want = (part) => { if (!ed.pvImgs[part]) { const im = new Image(); im.decoding = "async"; im.src = `/edpreview/${p.key}/${part}.png`; ed.pvImgs[part] = im; } return ed.pvImgs[part]; };
    p.events.forEach((_, i) => want(i));            // all lines of this clip load at once (small pictures)
    if (p.hook) want("hook");
    ed.pv = p; ed.pvWant = want; ed.capShown = null;
    edPvPlace(); edOverlay();
  }, now ? 0 : 120);
}
function edOverlay() {
  if (!ed.dur || !ed.videoSnap) return;
  const v = edV(), t = v.currentTime, st = ed.st, fx = st.fx, vs = ed.videoSnap, p = ed.pv, inside = t >= ed.inT - 0.01 && t <= ed.outT + 0.01;
  // hook: only when you changed it (words, place or size). The old one is burned into this copy: while the hook is on
  // screen, a short copy made WITHOUT it plays on top (no blurred box), so you see the new hook like the final video.
  const hookChanged = ed.pvDrag === "hook" || st.hook_off !== vs.hook_off || (!st.hook_off && (st.hook !== vs.hook || !edSame(st.hook_pos, vs.hook_pos)));
  const hookWin = inside && t <= (ed.data.hook_seconds || 3) + Math.max(0, ed.inT);
  const hookOn = hookChanged && hookWin;
  const nh = $("#edNoHook"), nhs = ed.nohook || {};
  const useNH = hookOn && nhs.state === "ready" && t < (nhs.dur || 3.5) - 0.05;
  if (hookOn && nhs.state === "none") edNoHookNeed();
  if (useNH) {
    if (nh.dataset.url !== nhs.url) { nh.dataset.url = nhs.url; nh.dataset.loaded = ""; nh.src = nhs.url; }
    if (nh.readyState >= 1 && Math.abs(nh.currentTime - t) > (v.paused ? 0.02 : 0.15)) nh.currentTime = t;
    if (!v.paused && nh.paused) nh.play().catch(() => {});
    if (v.paused && !nh.paused) nh.pause();
  } else if (!nh.paused) nh.pause();
  nh.classList.toggle("hidden", !(useNH && nh.dataset.loaded === "1"));    // keeps its last frame while it seeks
  nh.classList.toggle("fx-punch", v.classList.contains("fx-punch"));
  const hi = $("#edHookImg"), showHook = hookOn && p && p.hook && !st.hook_off;
  if (showHook && hi.dataset.key !== p.key) { hi.src = ed.pvWant("hook").src; hi.dataset.key = p.key; }
  if (showHook && hi.classList.contains("hidden") && p.hook.anim) { hi.classList.remove("anim"); void hi.offsetWidth; hi.classList.add("anim"); }
  hi.classList.toggle("hidden", !showHook);
  // captions: the line being said, exactly as the caption job will draw it
  const ci = $("#edCapImg");
  let i = p && inside ? p.events.findIndex((e) => t >= e.a && t < e.b) : -1;
  const ghost = i < 0 && ed.pvSel === "cap" && p && p.events.length > 0;      // selected between lines: show one, faded
  if (ghost) i = Math.max(0, p.events.findIndex((e) => e.a >= t));
  const want = i >= 0 ? `${p.key}/${i}` : null;
  if (want !== ed.capShown) {
    ed.capShown = want;
    if (want) { ci.src = ed.pvWant(i).src; ci.classList.remove("hidden"); } else ci.classList.add("hidden");
  }
  ci.classList.toggle("ghost", ghost);
  // move / resize frames: the hook while it is on screen, the captions while a line shows (or when selected)
  const hookVisible = p && p.hook && !st.hook_off && (hookWin || ed.pvSel === "hook");
  $("#edHookSel").classList.toggle("hidden", !(hookVisible && ed.data.hook_movable !== false) || p.burned);
  $("#edCapSel").classList.toggle("hidden", !(p && p.cap && (i >= 0)) || p.burned);

  // picture effects on the key words: punch-in zoom, gentle shake (the captions stay still, as in the render)
  const curKey = inside && ed.words.some((w) => t >= w.a && t < w.b && FX_KEY_WORDS.has(fxWord(w.w)));
  v.classList.toggle("fx-punch", !!fx.fx_punch && curKey);
  v.classList.toggle("fx-shake", !!fx.fx_shake && curKey);
  edTextsShow();
  // what the preview cannot show: small notes UNDER the preview (never on the picture)
  const notes = [];
  if (p && p.burned) notes.push("This clip only has a copy with captions burned in, so the caption preview is off");
  if (p && p.approx) notes.push("Captions in this look are shown close to, not exactly like, the final video");
  if (ed.data.caption_note && !(p && p.burned)) notes.push(ed.data.caption_note);
  if (hookOn && p && p.old_hook_box) {
    if (nhs.state === "making" || nhs.state === "none") notes.push("Making a clean preview of the first seconds (without the old hook)…");
    else if (nhs.state === "failed" || nhs.state === "unsupported") notes.push("Preview only: the old hook still shows under the new one here. The saved video has only your new hook.");
  }
  if (ed.data.texts_in_clean && st.texts.length) notes.push("Your text is already burned into this copy (no captions copy), so it is not drawn again here");
  if (st.layout !== vs.layout) notes.push(`Layout: ${st.layout ? ed.data.layouts[st.layout] : "channel default"} (shown after Save)`);
  if (!inside) notes.push("Playhead outside your In-Out: this part is not in the clip");
  else if (ed.inT < 0 && t <= 0.05) notes.push("Extra seconds before the clip: added from the recording when you Save");
  Object.entries(FX_HEARD).forEach(([k, n]) => { if (fx[k] && !vs.fx[k]) notes.push(`${n}: heard after Save`); else if (!fx[k] && vs.fx[k]) notes.push(`${n} off after Save`); });
  const nk = notes.join("|");
  if (nk !== ed.noteKey) { ed.noteKey = nk; $("#edNotes").innerHTML = notes.map((n) => `<span>${esc(n)}</span>`).join(""); }
}
function edLoading(on) { $("#edLoad").classList.toggle("hidden", !on); }   // small loader beside the controls, not on the picture
window.addEventListener("resize", () => { if (page === "editor") { edLayout(); edOvBox(); } });
// ----- Save (one render), Discard, render progress -----
async function edSave() {
  if (page !== "editor" || !ed.rootId || !ed.dur) return;
  if (!edDirty()) { toast("Nothing to save: no changes since the last save."); return; }
  if (ed.maxLen && ed.outT - ed.inT > ed.maxLen + 0.01) { toast(`A clip can be at most ${ed.maxLen} s long (Settings > Clip length). Make the selection a bit shorter.`, true); return; }
  const btn = $("#edSave"); btn.disabled = true;
  try {
    const r = await api(`/api/clips/${ed.rootId}/edits/save`, { method: "POST", body: { state: edState() } });
    ed.savedSnap = edSnap(); ed.job = r.job_id; clearTimeout(timers.eddraft);
    toast(r.replaced ? "Updated the waiting save with your newest changes (still one render)." : "Saving: one render with all your changes. The card shows a ring until it is done.");
    markSaved("Saving…"); edRefresh(true); edJobWatch(); pollJobs();
  } catch (err) { toast(err.message, true); btn.disabled = !edDirty(); }
}
$("#edSave").onclick = edSave;
$("#edDiscard").onclick = () => {
  if (!edDirty()) return;
  edChange("Discarded the changes", () => edApply(ed.savedSnap));
  toast("Back to the saved version. Undo (Ctrl+Z) brings the changes back.");
};
const editPct = (j) => !j ? 0 : j.status === "queued" ? 0.06 : /step 2|caption|whisper|listening|burning|audio/i.test(j.progress || "") ? 0.72 : 0.32;
const ringSvg = (pct) => `<svg class="sring" viewBox="0 0 36 36" aria-hidden="true"><circle class="rbg" cx="18" cy="18" r="15.5"/><circle class="rfg" cx="18" cy="18" r="15.5" stroke-dasharray="${(pct * 97.4).toFixed(1)} 97.4" transform="rotate(-90 18 18)"/></svg>`;
function edJobShow(j) {
  const el = $("#edJob");
  el.classList.toggle("hidden", !j);
  if (j) el.innerHTML = `${ringSvg(editPct(j))}<span>${j.status === "queued" ? "Save waiting in the queue" : "Saving: " + esc((j.progress || "starting").replace(/^Step (\d) of 2: /, "step $1 of 2, "))}</span>`;
}
function edJobWatch() {
  clearTimeout(timers.edjob);
  const jid = ed.job, root = ed.rootId;
  if (!jid) { edJobShow(null); return; }
  const tick = async () => {
    if (ed.rootId !== root || ed.job !== jid) return;
    let j;
    try { j = (await api(`/api/jobs/${jid}`)).job; } catch { timers.edjob = setTimeout(tick, 4000); return; }
    if (j.status === "queued" || j.status === "running") { edJobShow(j); timers.edjob = setTimeout(tick, 2000); return; }
    edJobShow(null); ed.job = null;
    if (j.status === "done") {
      toast("Saved. The card shows the new version; the old file is in clips\\Removed clips.");
      if (edDirty()) await edDraftPut();          // changes made during the render are kept
      try { libClips = (await api("/api/clips")).clips; } catch {}
      if (page === "editor" && ed.rootId === root) openEditor(root, true);
    } else { toast(`The save did not finish: ${j.message || j.status}`, true); ed.savedSnap = ed.videoSnap; edRefresh(); }
  };
  tick();
}
function edKeys(ev) {
  if (page !== "editor" || ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return false;
  const v = edV(), k = ev.key, f = (ev.shiftKey ? 10 : 1) / ed.fps;
  if (ed.textSel && (k === "Delete" || k === "Backspace")) { ev.preventDefault(); txDelete(); return true; }   // your own text only
  if (ed.pvSel && (k === "Delete" || k === "Backspace")) { ev.preventDefault(); toast(ed.pvSel === "hook" ? 'To remove the hook, tick "No hook" in the side panel.' : "Captions stay: change their style or place in the side panel."); return true; }
  if (ed.textSel && k === "Escape") { ed.textSel = null; edTextPanel(); edTextsShow(); edTimelineTexts(); return true; }
  if (ed.pvSel && k === "Escape") { pvSelect(null); return true; }
  const arrow = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[k];
  if (arrow && (ed.textSel || ed.pvSel)) {           // move the selected text 1 px (Shift: 10 px) in the 1080x1920 frame
    ev.preventDefault(); const n = ev.shiftKey ? 10 : 1;
    if (ed.pvSel) pvNudge(ed.pvSel, arrow[0] * n, arrow[1] * n);
    else { const ly = txById(ed.textSel); if (ly) { txLive("Nudged a text", () => { ly.x = +Math.min(1, Math.max(0, ly.x + arrow[0] * n / 1080)).toFixed(5); ly.y = +Math.min(1, Math.max(0, ly.y + arrow[1] * n / 1920)).toFixed(5); }); } }
    return true;
  }
  if (k === " ") { ev.preventDefault(); $("#edPlay").click(); return true; }
  if (k === "i" || k === "I") { edSet("in", v.currentTime, "Set the start (I)"); return true; }
  if (k === "o" || k === "O") { edSet("out", v.currentTime, "Set the end (O)"); return true; }
  if (k === "-" || k === "_") { ev.preventDefault(); edZoomTo(ed.zoom / 1.5); return true; }
  if (k === "=" || k === "+") { ev.preventDefault(); edZoomTo(ed.zoom * 1.5); return true; }
  if (k === "0") { ev.preventDefault(); edZoomTo(1); return true; }
  if (k === "ArrowLeft" || k === "ArrowRight") {
    ev.preventDefault(); const dir = k === "ArrowLeft" ? -1 : 1;
    if (ed.sel === "in" || ed.sel === "out") { edSet(ed.sel, (ed.sel === "in" ? ed.inT : ed.outT) + dir * f, ed.sel === "in" ? "Nudged the start" : "Nudged the end"); v.currentTime = Math.min(ed.dur, Math.max(0, ed.sel === "in" ? ed.inT : ed.outT)); }
    else { v.pause(); v.currentTime = Math.min(ed.dur, Math.max(0, v.currentTime + dir * f)); edPlayhead(); edOverlay(); }
    return true;
  }
  return false;
}
document.addEventListener("keydown", (ev) => {
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s" && page === "editor") { ev.preventDefault(); edSave(); return; }
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "z" && page === "editor" && !["INPUT", "TEXTAREA"].includes(document.activeElement.tagName)) {
    ev.preventDefault(); ev.shiftKey ? edRedo() : edUndo(); return;
  }
  if (!ev.ctrlKey && !ev.altKey && !ev.metaKey) edKeys(ev);
});
$("#undoBtn").onclick = () => edUndo(); $("#redoBtn").onclick = () => edRedo();
function makeResizer(el, cssVar, key, axis, min, max) {            // resizable panels, remembered
  el.addEventListener("pointerdown", (e) => {
    e.preventDefault(); el.setPointerCapture(e.pointerId); el.classList.add("on");
    const box = rectZ($("#editor"));
    const move = (ev) => {
      const v = axis === "y" ? box.bottom - cy(ev) : box.right - cx(ev);
      const px = Math.min(max, Math.max(min, v)); $("#editor").style.setProperty(cssVar, `${px}px`); edLayout(); edOvBox();
      try { localStorage.setItem(key, String(px)); } catch {}
    };
    const up = () => { el.classList.remove("on"); el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", up); };
    el.addEventListener("pointermove", move); el.addEventListener("pointerup", up);
  });
  try { const v = localStorage.getItem(key); if (v) $("#editor").style.setProperty(cssVar, `${v}px`); } catch {}
}
makeResizer($("#edResize"), "--tl-h", "cs_tl_h", "y", 150, 420);
makeResizer($("#edVResize"), "--insp-w", "cs_insp_w", "x", 260, 520);
function edInspector(c, d) {
  const sw = scoreWords(c), ls = lineState(c);
  const opts = (o) => Object.entries(o).map(([k, n]) => `<option value="${k}" title="${esc(n)}">${esc(String(n).split(":")[0])}</option>`).join("");
  $("#edInspector").innerHTML = `<h3 class="insp-h">Clip</h3>
    <label>Title <input id="edTitle" maxlength="100" value="${esc(c.title || "")}"></label>
    <p class="cardline"><b>${esc(c.display || c.streamer || "")}</b>${c.game ? " · " + esc(c.game) : ""}</p>
    <div class="row tight"><span class="scorew ${sw.cls}">${esc(sw.text)}</span><span class="tag state-${ls.k}">${esc(ls.text)}</span></div>
    <p class="muted small">Every change shows in the preview at once. Nothing is made until you press <b>Save</b> (Ctrl+S): one render with all changes, on the same card.</p>
    <h3 class="insp-h">Look</h3>
    <label>Layout <select id="edLay"><option value="">Channel default</option>${opts(d.layouts)}</select></label>
    <label>Hook (first ${Math.round(d.hook_seconds || 3)} s) <input id="edHook" maxlength="80" placeholder="Short hook text" autocomplete="off"></label>
    <label class="check small"><input type="checkbox" id="edHookOff"> No hook</label>
    <div class="row tight posrow"><span class="small muted">Place: <b id="edHookPosTxt">default place</b></span><button id="edHookPosReset" class="linkbtn small" type="button">Reset to default position</button></div>
    <p id="edHookErr" class="err small hidden">Up to 40 characters: English letters, numbers, spaces, emoji (each counts as 2, max 8) and ! ? . , ' - only.</p>
    <div class="hookideas"><div class="row between nomargin"><span class="small muted">Ideas from this moment</span><button id="edIdeasMore" class="linkbtn small" type="button">Refresh</button></div>
      <ul id="edIdeas" class="ideas"><li class="muted small">Reading the moment…</li></ul></div>
    <label>Caption style <select id="edCap"><option value="">Channel default</option>${opts(d.cap_styles)}</select></label>
    <div class="row tight posrow"><span class="small muted">Captions: <b id="edCapPosTxt">default place</b></span><button id="edCapPosReset" class="linkbtn small" type="button">Reset to default position</button></div>
    <p class="muted small">Drag the hook or the captions on the video to move them; corners = size. Arrow keys move the selected text 1 px (Shift: 10 px).</p>
    <button id="edPosDefault" class="btn small ghost" type="button" title="New clips of this channel get this hook and caption place and size">Use as my default for new clips</button>
    ${ed.words.length ? "" : '<p class="muted small">No captions text for this clip yet, so the caption preview is empty. Captions are made when you Save.</p>'}
    <h3 class="insp-h">Text</h3>
    <div class="row tight"><button id="edTxtAdd" class="btn small" type="button">+ Add text</button><span class="muted small">Drag it on the video; corners = size.</span></div>
    <ul id="edTxtList" class="txtlist"></ul>
    <div id="edTxtEd" class="txted hidden">
      <label>Text <textarea id="edTxtText" rows="2" maxlength="200" spellcheck="false"></textarea></label>
      <div class="row tight"><label class="grow">Font <select id="edTxtFont">${(d.fonts || []).map((f) => `<option value="${esc(f)}">${esc(f)}</option>`).join("")}</select></label>
        <label>Colour <input id="edTxtColor" type="color"></label></div>
      <label>Size <b id="edTxtSizeV"></b> <input id="edTxtSize" type="range" min="20" max="420" step="2"></label>
      <div class="row tight"><label class="grow">Outline <b id="edTxtOlV"></b> <input id="edTxtOl" type="range" min="0" max="24"></label>
        <label>Colour <input id="edTxtOlColor" type="color"></label></div>
      <label class="check small" title="A soft dark shadow under the letters, so white text stays readable on bright scenes (nothing behind the emoji)"><input id="edTxtShadow" type="checkbox"> Soft shadow</label>
      <div class="row tight"><label class="check small" title="Off by default: no box behind the text"><input id="edTxtBox" type="checkbox"> Background box</label>
        <input id="edTxtBoxColor" type="color" aria-label="Box colour"><label class="grow small">Box strength <input id="edTxtBoxOp" type="range" min="0" max="100"></label></div>
      <div class="row tight"><label>Shows from (s) <input id="edTxtA" type="number" step="0.1" data-wem="6"></label><label>to (s) <input id="edTxtB" type="number" step="0.1" data-wem="6"></label></div>
      <div class="row tight"><button id="edTxtHereA" class="btn small ghost" type="button">Start at playhead</button><button id="edTxtHereB" class="btn small ghost" type="button">End at playhead</button></div>
      <div class="row tight"><button id="edTxtDup" class="btn small ghost" type="button">Copy</button><button id="edTxtDel" class="btn small ghost" type="button">Delete (Del)</button></div>
    </div>
    <h3 class="insp-h">Effects</h3><div id="edFx" class="fxlist">${Object.entries(d.fx_names).map(([k, n]) => `<label class="check small fxrow"><input type="checkbox" data-cfx="${k}"> ${esc(n)}</label>`).join("")}</div>
    <h3 class="insp-h">Trim</h3>
    <p class="muted small">Drag the lime handles, or press <kbd>I</kbd> / <kbd>O</kbd> at the playhead. Arrow keys move one frame (Shift: 10). Only the part between In and Out plays.</p>
    <div class="insp-acts">${ls.k === "new" ? '<button id="edPost" class="btn" type="button">Post it</button><button id="edSkip" class="btn ghost" type="button">Skip</button>' : ""}
      <button id="edExport" class="btn" type="button">Export…</button></div>
    <h3 class="insp-h">History</h3><ol id="edHist" class="hist" aria-label="Undo history"></ol>`;
  let tsave;
  $("#edTitle").oninput = () => { clearTimeout(tsave); tsave = setTimeout(async () => {      // a title is text only: saved at once
    try {                                            // keep the newest description + hashtags (never blank them)
      const mine = (x) => x.id === ed.rootId || (x.family_ids || []).includes(ed.rootId);
      const cur = libClips.find(mine) || (await api("/api/clips")).clips.find(mine);
      if (!cur) throw new Error("Could not read this clip's description, so the title was not saved. Reopen the clip.");
      await api(`/api/clips/${ed.rootId}/meta`, { method: "PUT", body: { title: $("#edTitle").value, description: cur.description || "", hashtags: cur.hashtags || "" } }); markSaved("Saved"); }
    catch (err) { toast(err.message, true); } }, 900); };
  $("#edLay").onchange = () => edChange("Changed the layout", () => (ed.st.layout = $("#edLay").value));
  $("#edCap").onchange = () => edChange("Changed the caption style", () => (ed.st.cap_style = $("#edCap").value));
  $("#edHookOff").onchange = () => { const off = $("#edHookOff").checked;
    edChange(off ? "Removed the hook" : "Hook back on", () => { ed.st.hook_off = off || !ed.st.hook.trim(); });
    if (!off && !ed.st.hook.trim()) $("#edHook").focus();
    edV().pause(); edV().currentTime = Math.max(0, ed.inT) + 0.3; edOverlay(); };
  let hookBefore = null;                            // typing = one undo step, preview at every key
  $("#edHook").onfocus = () => (hookBefore = edSnap());
  $("#edHook").oninput = () => {
    const val = $("#edHook").value;
    if (!hookBefore) hookBefore = edSnap();
    ed.st.hook = val.trim(); ed.st.hook_off = !val.trim();
    $("#edHookErr").classList.toggle("hidden", !val.trim() || !window.EmojiPicker || window.EmojiPicker.hookOk(val));
    const v = edV(); if (v.paused && v.currentTime > Math.max(0, ed.inT) + (ed.data.hook_seconds || 3)) v.currentTime = Math.max(0, ed.inT) + 0.3;
    edRefresh(true); clearTimeout(timers.edhook);
    timers.edhook = setTimeout(() => { if (hookBefore && !edSame(hookBefore, edSnap())) { ed.undo.push(hookBefore); ed.redo = []; edRecord("Changed the hook"); edRefresh(); } hookBefore = edSnap(); }, 800);
  };
  $$("#edFx [data-cfx]").forEach((x) => (x.onchange = () =>
    edChange(`${x.checked ? "Turned on" : "Turned off"}: ${d.fx_names[x.dataset.cfx]}`, () => (ed.st.fx[x.dataset.cfx] = x.checked))));
  if ($("#edPost")) { $("#edPost").onclick = () => decide(ed.rootId, "post", () => {}, () => {}); $("#edSkip").onclick = () => decide(ed.rootId, "skip", () => {}, () => {}); }
  $("#edExport").onclick = () => (typeof openExport === "function" ? openExport(ed.rootId) : toast("Export comes in the next step."));
  $("#edHookPosReset").onclick = () => { edChange("Hook back to its default place", () => (ed.st.hook_pos = null)); edPosPanel(); };
  $("#edCapPosReset").onclick = () => { edChange("Captions back to their default place", () => (ed.st.cap_pos = null)); edPosPanel(); };
  $("#edPosDefault").onclick = async () => {
    const hp = ed.st.hook_pos || (ed.pv && ed.pv.hook && ed.pv.hook.pos) || null, cp = ed.st.cap_pos || (ed.pv && ed.pv.cap && ed.pv.cap.pos) || null;
    try { await api(`/api/clips/${ed.rootId}/edits/textpos_default`, { method: "PUT", body: { hook_pos: ed.st.hook_pos ? hp : null, cap_pos: ed.st.cap_pos ? cp : null } });
      toast(ed.st.hook_pos || ed.st.cap_pos ? "Saved: new clips of this channel get this hook and caption place and size." : "Saved: new clips of this channel use the normal places again.");
    } catch (err) { toast(err.message, true); }
  };
  edTextWire(); edTextPanel(); edIdeas(); edPosPanel();
  if (window.EmojiPicker) { EmojiPicker.attach($("#edHook")); EmojiPicker.attach($("#edTxtText")); }
  $("#edIdeasMore").onclick = () => edIdeas();
}
async function edIdeas() {                          // 3 unique hooks from the moment's real details, each with why
  const ul = $("#edIdeas"); if (!ul || !ed.rootId) return;
  const root = ed.rootId;
  let d; try { d = await api(`/api/clips/${root}/hook_ideas`); } catch (err) { ul.innerHTML = `<li class="err small">${esc(err.message)}</li>`; return; }
  if (ed.rootId !== root) return;
  ul.innerHTML = d.hooks.length ? d.hooks.map((h, i) => `<li><button type="button" class="idea" data-i="${i}"><b>${esc(h.text)}</b><span>${esc(h.why)}</span></button></li>`).join("")
    : '<li class="muted small">No new idea: every true hook for this moment is already used on another clip.</li>';
  $$("#edIdeas .idea").forEach((b) => (b.onclick = () => {
    const h = d.hooks[Number(b.dataset.i)];
    edChange(`Hook idea: ${h.text}`, () => { ed.st.hook = h.text; ed.st.hook_off = false; });
    const v = edV(); v.pause(); v.currentTime = Math.max(0, ed.inT) + 0.3; edOverlay();
    api(`/api/clips/${root}/hook_ideas/use`, { method: "POST", body: { text: h.text, template: h.template } }).catch(() => {});
  }));
}
// ----- your own text layers (2026-11-20): drawn by the PC with the same code the Save uses (textlayers.py) -----
// Times in the editor are clip times (0 = start of this file); the server keeps source times (like start/end).
const txCopy = (l) => (l || []).map((t) => ({ ...t }));
const txById = (id) => ed.st.texts.find((t) => t.id === id);
const TX_STYLE = ["text", "font", "size", "color", "outline", "outline_color", "shadow", "box", "box_color", "box_opacity"];
function txNewId() { let i = ed.st.texts.length + 1; while (txById(`t${i}`)) i++; return `t${i}`; }
function txAdd() {
  const v = edV(), a = Math.min(Math.max(v.currentTime, Math.max(0, ed.inT)), Math.min(ed.outT, ed.dur) - 0.5);
  const d = ed.data.text_default || {}, id = txNewId();
  const n = ed.st.texts.length;
  edChange("Added a text", () => ed.st.texts.push({ ...d, id, text: d.text || "Your text", x: 0.5, y: Math.min(0.85, 0.45 + n * 0.08),
    a: Math.round(a * ed.fps) / ed.fps, b: Math.round(Math.min(Math.min(ed.outT, ed.dur), a + 3) * ed.fps) / ed.fps }));
  ed.textSel = id; edTextPanel(); edTextsShow(); setTimeout(() => { $("#edTxtText")?.focus(); $("#edTxtText")?.select(); }, 50);
}
function txLive(label, fn) {                       // typing / sliders: shows at once, ONE undo step when you pause
  if (!ed.txBefore) ed.txBefore = edSnap();
  fn(); edTextsShow(); edTimelineTexts(); edRefresh(true);
  clearTimeout(timers.edtx);
  timers.edtx = setTimeout(() => {
    const b = ed.txBefore; ed.txBefore = null;
    if (b && !edSame(b, edSnap())) { ed.undo.push(b); ed.redo = []; edRecord(label); edRefresh(); }
  }, 700);
}
function edTextsFetch() {                           // pictures only when the LOOK of a layer changed (moving is free)
  const sig = JSON.stringify(ed.st.texts.map((t) => TX_STYLE.map((k) => t[k])));
  if (sig === ed.txSig) return;
  clearTimeout(timers.edtxf);
  timers.edtxf = setTimeout(async () => {
    if (!ed.rootId) return;
    const sent = edState().texts;
    let r; try { r = await api(`/api/clips/${ed.rootId}/edits/texts`, { method: "POST", body: { texts: sent } }); } catch { return; }
    ed.txSig = sig; ed.txImg = {};
    r.texts.forEach((x) => (ed.txImg[x.id] = x));
    edTextsShow();
  }, 120);
}
function edTextsShow() {
  const box = $("#edTexts"); if (!box || !ed.dur) return;
  const t = edV().currentTime, inside = t >= ed.inT - 0.01 && t <= ed.outT + 0.01, off = !!ed.data.texts_in_clean;
  const ids = new Set(ed.st.texts.map((x) => x.id));
  $$(".txl", box).forEach((el) => { if (!ids.has(el.dataset.id)) el.remove(); });
  ed.st.texts.forEach((ly) => {
    let el = box.querySelector(`.txl[data-id="${ly.id}"]`);
    if (!el) {
      el = document.createElement("div"); el.className = "txl"; el.dataset.id = ly.id;
      el.innerHTML = '<img alt=""><i class="txh nw"></i><i class="txh ne"></i><i class="txh sw"></i><i class="txh se"></i>';
      box.appendChild(el); txWire(el);
    }
    const im = (ed.txImg || {})[ly.id], sel = ed.textSel === ly.id, on = inside && t >= ly.a && t <= ly.b;
    if (im && el.dataset.key !== im.key) { el.querySelector("img").src = `/edtext/${im.key}.png`; el.dataset.key = im.key; }
    if (!el.classList.contains("drag")) {
      el.style.left = `${ly.x * 100}%`; el.style.top = `${ly.y * 100}%`;
      if (im) el.style.width = `${(im.w / 1080) * 100}%`;
    }
    el.classList.toggle("sel", sel); el.classList.toggle("outside", sel && !on);
    el.classList.toggle("hidden", off || !im || !(on || sel));
  });
}
function txWire(el) {
  el.addEventListener("pointerdown", (e) => {
    e.preventDefault(); e.stopPropagation();
    const id = el.dataset.id, ly = txById(id); if (!ly) return;
    if (ed.pvSel) pvSelect(null);
    if (ed.textSel !== id) { ed.textSel = id; edTextPanel(); edTextsShow(); edTimelineTexts(); }
    const ov = rectZ($("#edOv")), handle = e.target.closest(".txh"), start = edSnap();
    const x0 = cx(e), y0 = cy(e), lx = ly.x, ly0 = ly.y, size0 = ly.size, w0 = el.offsetWidth;
    const ccx = ov.left + ly.x * ov.width, ccy = ov.top + ly.y * ov.height, d0 = Math.max(4, Math.hypot(x0 - ccx, y0 - ccy));
    el.setPointerCapture(e.pointerId); el.classList.add("drag");
    let k = 1;
    const move = (ev) => {
      if (handle) {                                   // corner: bigger / smaller around the centre
        k = Math.min(420 / size0, Math.max(20 / size0, Math.hypot(cx(ev) - ccx, cy(ev) - ccy) / d0));
        el.style.width = `${w0 * k}px`;
      } else {
        ly.x = Math.min(1, Math.max(0, lx + (cx(ev) - x0) / ov.width));
        ly.y = Math.min(1, Math.max(0, ly0 + (cy(ev) - y0) / ov.height));
        el.style.left = `${ly.x * 100}%`; el.style.top = `${ly.y * 100}%`;
      }
    };
    const up = () => {
      el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", up); el.classList.remove("drag");
      if (handle) ly.size = Math.round(size0 * k);
      ly.x = +ly.x.toFixed(4); ly.y = +ly.y.toFixed(4);
      if (!edSame(start, edSnap())) { ed.undo.push(start); ed.redo = []; edRecord(handle ? "Resized a text" : "Moved a text"); edRefresh(); }
      edTextsShow(); edTextPanel();
    };
    el.addEventListener("pointermove", move); el.addEventListener("pointerup", up);
  });
}
function edTimelineTexts() {                        // one small bar per text: when it shows (drag it, or its ends)
  const box = $("#tlTexts"); if (!box || !ed.dur) return;
  box.innerHTML = ed.st.texts.map((ly, i) => `<div class="tlt${ed.textSel === ly.id ? " sel" : ""}" data-id="${esc(ly.id)}" title="${esc(ly.text)}: drag to move, drag an end to change when it shows"><i class="e l"></i>${esc(ly.text.split("\n")[0])}<i class="e r"></i></div>`).join("");
  $$(".tlt", box).forEach((el, i) => {
    const ly = ed.st.texts[i];
    el.style.left = `${t2x(ly.a)}px`; el.style.width = `${Math.max(8, t2x(ly.b) - t2x(ly.a))}px`; el.style.top = `${30 + i * 13}px`;
    el.addEventListener("pointerdown", (e) => {
      e.preventDefault(); e.stopPropagation();
      ed.textSel = ly.id; edTextPanel(); edTextsShow(); $$(".tlt", box).forEach((b) => b.classList.toggle("sel", b === el));
      const edge = e.target.classList.contains("l") ? "a" : e.target.classList.contains("r") ? "b" : "both";
      const start = edSnap(), x0 = cx(e), a0 = ly.a, b0 = ly.b, fr = (t) => Math.round(t * ed.fps) / ed.fps;
      el.setPointerCapture(e.pointerId);
      const move = (ev) => {
        const dt = (cx(ev) - x0) / pps();
        if (edge === "a") ly.a = fr(Math.min(ly.b - 0.2, Math.max(ed.lo, a0 + dt)));
        else if (edge === "b") ly.b = fr(Math.max(ly.a + 0.2, Math.min(ed.hi, b0 + dt)));
        else { const d = Math.min(ed.hi - b0, Math.max(ed.lo - a0, dt)); ly.a = fr(a0 + d); ly.b = fr(b0 + d); }
        el.style.left = `${t2x(ly.a)}px`; el.style.width = `${Math.max(8, t2x(ly.b) - t2x(ly.a))}px`;
        edV().currentTime = Math.min(ed.dur, Math.max(0, edge === "b" ? ly.b : ly.a)); edTextsShow();
      };
      const up = () => { el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", up);
        if (!edSame(start, edSnap())) { ed.undo.push(start); ed.redo = []; edRecord("Changed when a text shows"); edRefresh(); }
        edTextPanel(); };
      el.addEventListener("pointermove", move); el.addEventListener("pointerup", up);
    });
  });
}
function edTextPanel() {                            // the Text box in the side panel: list + the selected layer
  const list = $("#edTxtList"); if (!list) return;
  list.innerHTML = ed.st.texts.length ? ed.st.texts.map((ly) => `<li><button type="button" class="txitem${ed.textSel === ly.id ? " on" : ""}" data-id="${esc(ly.id)}">${esc(ly.text.split("\n")[0])}<span>${tc(ly.a).slice(0, 5)}-${tc(ly.b).slice(0, 5)}</span></button></li>`).join("")
    : '<li class="muted small">No text yet. Press "+ Add text", then drag it on the video.</li>';
  $$(".txitem", list).forEach((b) => (b.onclick = () => { ed.textSel = b.dataset.id; const ly = txById(b.dataset.id); if (ly) { edV().pause(); edV().currentTime = Math.max(0, ly.a + 0.05); } edTextPanel(); edTextsShow(); edTimelineTexts(); }));
  const ly = txById(ed.textSel), box = $("#edTxtEd");
  box.classList.toggle("hidden", !ly);
  if (!ly) return;
  const set = (id, v) => { const el = $(id); if (el && document.activeElement !== el) { if (el.type === "checkbox") el.checked = !!v; else el.value = v; } };
  set("#edTxtText", ly.text); set("#edTxtFont", ly.font); set("#edTxtSize", ly.size); set("#edTxtColor", ly.color.toLowerCase());
  set("#edTxtOl", ly.outline); set("#edTxtOlColor", ly.outline_color.toLowerCase()); set("#edTxtBox", ly.box);
  set("#edTxtBoxColor", ly.box_color.toLowerCase()); set("#edTxtBoxOp", Math.round(ly.box_opacity * 100));
  set("#edTxtShadow", ly.shadow !== false);
  $("#edTxtBoxColor").disabled = $("#edTxtBoxOp").disabled = !ly.box;     // colour + strength only matter with the box on
  set("#edTxtA", ly.a.toFixed(2)); set("#edTxtB", ly.b.toFixed(2));
  $("#edTxtSizeV").textContent = ly.size; $("#edTxtOlV").textContent = ly.outline;
}
function edTextWire() {
  $("#edTxtAdd").onclick = txAdd;
  const bind = (id, key, label, conv) => $(id).addEventListener("input", () => { const ly = txById(ed.textSel); if (!ly) return;
    const el = $(id); txLive(label, () => (ly[key] = conv ? conv(el.type === "checkbox" ? el.checked : el.value) : el.value)); edTextPanel(); edTextsFetch(); });
  bind("#edTxtText", "text", "Changed a text", (v) => v.slice(0, 200));
  bind("#edTxtFont", "font", "Changed the font");
  bind("#edTxtSize", "size", "Changed the text size", Number);
  bind("#edTxtColor", "color", "Changed the text colour", (v) => v.toUpperCase());
  bind("#edTxtOl", "outline", "Changed the outline", Number);
  bind("#edTxtOlColor", "outline_color", "Changed the outline colour", (v) => v.toUpperCase());
  bind("#edTxtBox", "box", "Background box", Boolean);
  bind("#edTxtShadow", "shadow", "Soft shadow", Boolean);
  bind("#edTxtBoxColor", "box_color", "Changed the box colour", (v) => v.toUpperCase());
  bind("#edTxtBoxOp", "box_opacity", "Changed the box strength", (v) => Number(v) / 100);
  const time = (id, key) => $(id).addEventListener("change", () => { const ly = txById(ed.textSel); if (!ly) return;
    const v = Math.round(Number($(id).value) * ed.fps) / ed.fps; if (!isFinite(v)) return;
    edChange("Changed when a text shows", () => { ly[key] = v; if (ly.b < ly.a + 0.2) { if (key === "a") ly.b = ly.a + 0.2; else ly.a = Math.max(ed.lo, ly.b - 0.2); } });
    edTextPanel(); edTextsShow(); });
  time("#edTxtA", "a"); time("#edTxtB", "b");
  $("#edTxtHereA").onclick = () => { const ly = txById(ed.textSel); if (!ly) return; const t = Math.round(edV().currentTime * ed.fps) / ed.fps;
    edChange("Text starts here", () => { ly.a = Math.min(t, ly.b - 0.2); }); edTextPanel(); edTextsShow(); };
  $("#edTxtHereB").onclick = () => { const ly = txById(ed.textSel); if (!ly) return; const t = Math.round(edV().currentTime * ed.fps) / ed.fps;
    edChange("Text ends here", () => { ly.b = Math.max(t, ly.a + 0.2); }); edTextPanel(); edTextsShow(); };
  $("#edTxtDup").onclick = () => { const ly = txById(ed.textSel); if (!ly) return; const id = txNewId();
    edChange("Copied a text", () => ed.st.texts.push({ ...ly, id, y: Math.min(0.95, ly.y + 0.06) })); ed.textSel = id; edTextPanel(); edTextsShow(); };
  $("#edTxtDel").onclick = txDelete;
}
document.querySelector(".ed-preview").addEventListener("pointerdown", (e) => {      // click beside a text = deselect it
  if (!e.target.closest(".txl") && ed.textSel) { ed.textSel = null; edTextPanel(); edTextsShow(); edTimelineTexts(); }
  if (!e.target.closest(".pvsel") && ed.pvSel) pvSelect(null);
});
function txDelete() {
  const id = ed.textSel; if (!txById(id)) return;
  edChange("Deleted a text", () => (ed.st.texts = ed.st.texts.filter((t) => t.id !== id)));
  ed.textSel = null; edTextPanel(); edTextsShow();
}

function edSyncInspector() {                        // inspector shows the current state (after undo / discard too)
  if (!$("#edLay")) return;
  edPosPanel();
  $("#edLay").value = ed.st.layout; $("#edCap").value = ed.st.cap_style; $("#edHookOff").checked = ed.st.hook_off;
  if (document.activeElement !== $("#edHook")) $("#edHook").value = ed.st.hook;
  $$("#edFx [data-cfx]").forEach((x) => (x.checked = !!ed.st.fx[x.dataset.cfx]));
}

// ---------- export panel ----------
const ex = { id: null, opts: { aspect: "9:16", res: "1080", fps: "source", format: "mp4", quality: "balanced" }, job: null, file: null };
const EX_SIZE = { "9:16": [9, 16], "16:9": [16, 9], "1:1": [1, 1], "4:5": [4, 5] };
function exSizeText() {
  const [a, b] = EX_SIZE[ex.opts.aspect], s = Number(ex.opts.res);
  const w = a <= b ? s : Math.round(s * a / b), h = a <= b ? Math.round(s * b / a) : s;
  $("#exSize").textContent = `${w - w % 2} × ${h - h % 2} pixels · ${ex.opts.format.toUpperCase()} · a new file in the Exports folder (the clip itself is not changed)` +
    (ex.opts.aspect !== "9:16" ? ". The whole clip is fitted over a soft blurred fill, so nothing is cut off." : ".");
}
function openExport(id) {
  if (!id) { toast("Select a clip first: click a card in the Library, or open a clip in the editor."); return; }
  ex.id = id; ex.job = null; ex.file = null;
  const c = libClips.find((x) => x.id === id) || {};
  $("#exClip").textContent = c.title || c.name || `Clip #${id}`;
  try { Object.assign(ex.opts, JSON.parse(localStorage.getItem("cs_export") || "{}")); } catch {}
  $$("#exForm .seg").forEach((sg) => sg.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.v === ex.opts[sg.dataset.k])));
  $("#exForm").classList.remove("hidden"); $("#exProg").classList.add("hidden"); $("#exProg").classList.remove("done");
  $("#exGo").classList.remove("hidden"); $("#exGo").disabled = false; $("#exReveal").classList.add("hidden");
  exSizeText(); $("#exportModal").classList.remove("hidden");
}
$$("#exForm .seg").forEach((sg) => sg.querySelectorAll("button").forEach((b) => (b.onclick = () => {
  ex.opts[sg.dataset.k] = b.dataset.v; sg.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b)); exSizeText();
  try { localStorage.setItem("cs_export", JSON.stringify(ex.opts)); } catch {}
})));
$("#exClose").onclick = () => $("#exportModal").classList.add("hidden");
function exRing(p) { const c = 2 * Math.PI * 52; $("#exBar").style.strokeDasharray = `${c}`; $("#exBar").style.strokeDashoffset = `${c * (1 - p)}`; $("#exPct").textContent = `${Math.round(p * 100)}%`; }
$("#exGo").onclick = async () => {
  $("#exGo").disabled = true;
  try {
    const r = await api(`/api/clips/${ex.id}/export`, { method: "POST", body: ex.opts });
    ex.job = r.job_id; $("#exForm").classList.add("hidden"); $("#exProg").classList.remove("hidden"); $("#exGo").classList.add("hidden"); exRing(0);
    exPoll();
  } catch (err) { toast(err.message, true); $("#exGo").disabled = false; }
};
async function exPoll() {
  if (!ex.job) return;
  let j;
  try { j = (await api(`/api/jobs/${ex.job}`)).job; } catch { setTimeout(exPoll, 2000); return; }
  const dur = (j.result || {}).duration || 0;
  const all = [...`${j.log || ""} ${j.progress || ""}`.matchAll(/out_time_(?:us|ms)=(\d+)/g)], m = all.length ? all[all.length - 1] : null;
  if (j.status === "queued") $("#exState").textContent = j.message && j.message.startsWith("Waiting") ? j.message : "Waiting to start...";
  if (j.status === "running") { $("#exState").textContent = "Exporting..."; if (m && dur) exRing(Math.min(0.99, Number(m[1]) / 1e6 / dur)); }
  if (j.status === "done") {
    exRing(1); $("#exProg").classList.add("done"); ex.file = (j.result || {}).file;
    $("#exState").textContent = `Done: ${(j.result || {}).name || ""} (${(j.result || {}).mb || "?"} MB)`; $("#exReveal").classList.remove("hidden");
    markSaved("Exported"); return;
  }
  if (["failed", "cancelled"].includes(j.status)) { $("#exState").textContent = j.message || "The export did not finish."; $("#exProg").classList.add("bad"); return; }
  setTimeout(exPoll, 800);
}
$("#exReveal").onclick = () => api("/api/exports/reveal", { method: "POST", body: { file: ex.file } }).catch((e) => toast(e.message, true));
$("#exportBtn").onclick = () => openExport(page === "editor" ? ed.rootId : selClip);

// ---------- command palette (Ctrl+K), shortcut list (?) ----------
function palActions() {
  const acts = [...document.querySelectorAll(".nav[data-page]")].map((b) => ({ label: `Go to ${b.querySelector(".lbl").textContent}`, hint: "Page", run: () => go(b.dataset.page) }));
  acts.push(
    { label: "Add a link or a name", hint: "Twitch / YouTube", run: () => openLinkBox() },
    { label: "Export the selected clip", hint: "Export", run: () => openExport(page === "editor" ? ed.rootId : selClip) },
    { label: "Show favourites", hint: "Library", run: () => { go("library"); setTimeout(() => document.querySelector('.chip[data-f="fav"]').click(), 60); } },
    { label: "Show clips that need a decision", hint: "Library", run: () => { go("library"); setTimeout(() => document.querySelector('.chip[data-f="review"]').click(), 60); } },
    { label: "Fold / open the side menu", hint: "View", run: () => setSide(!$(".shell").classList.contains("folded")) },
    { label: "Keyboard shortcuts", hint: "?", run: () => openKeys() },
    { label: "Start the guided tour", hint: "Help", run: () => (typeof startTour === "function" ? startTour() : null) },
    { label: "Open the welcome guide", hint: "Help", run: () => openWelcome() });
  for (const [t, n] of [["noir", "Signal Noir"], ["midnight", "Signal Cyan"]]) acts.push({ label: `Theme: ${n}`, hint: "Look", run: () => applyTheme(t) });
  for (const t of ["general", "clips", "captions", "posting", "updates", "advanced"]) acts.push({ label: `Settings: ${t[0].toUpperCase() + t.slice(1)}`, hint: "Settings", run: () => { go("settings"); setTab(t); } });
  for (const c of libClips.filter((x) => !x.merged_into).slice(0, 400)) acts.push({ label: c.title || c.name, hint: `Clip · ${c.display || c.streamer || ""}`, run: () => openEditor(c.id), clip: true });
  return acts;
}
const pal = { items: [], i: 0 };
function fuzzy(q, s) { q = q.toLowerCase(); s = s.toLowerCase(); if (!q) return 1; if (s.includes(q)) return 2 + (s.startsWith(q) ? 1 : 0);
  let k = 0; for (const ch of s) if (ch === q[k]) k++; return k === q.length ? 1 : 0; }
function palRender() {
  const q = $("#palInput").value.trim(), all = palActions().filter((a) => q || !a.clip);
  pal.items = all.map((a) => ({ a, s: fuzzy(q, a.label + " " + a.hint) })).filter((x) => x.s > 0).sort((x, y) => y.s - x.s).slice(0, 12).map((x) => x.a);
  pal.i = Math.min(pal.i, Math.max(0, pal.items.length - 1));
  $("#palList").innerHTML = pal.items.length ? pal.items.map((a, i) => `<li role="option" data-i="${i}" class="${i === pal.i ? "on" : ""}" aria-selected="${i === pal.i}"><span>${esc(a.label)}</span><small>${esc(a.hint)}</small></li>`).join("")
    : '<li class="none">Nothing found. Try other words.</li>';
  $$("#palList li[data-i]").forEach((li) => (li.onclick = () => palRun(Number(li.dataset.i))));
}
function palRun(i) { const a = pal.items[i]; closePalette(); if (a) setTimeout(a.run, 30); }
async function openPalette() {
  if (!libClips.length) { try { libClips = (await api("/api/clips")).clips; } catch {} }
  pal.i = 0; $("#palInput").value = ""; $("#palette").classList.remove("hidden"); palRender(); setTimeout(() => $("#palInput").focus(), 20);
}
function closePalette() { $("#palette").classList.add("hidden"); }
$("#palInput").addEventListener("input", () => { pal.i = 0; palRender(); });
$("#palInput").addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") { e.preventDefault(); pal.i = Math.min(pal.items.length - 1, pal.i + 1); palRender(); }
  else if (e.key === "ArrowUp") { e.preventDefault(); pal.i = Math.max(0, pal.i - 1); palRender(); }
  else if (e.key === "Enter") { e.preventDefault(); palRun(pal.i); }
  else if (e.key === "Escape") closePalette();
});
$("#palette").addEventListener("click", (e) => { if (e.target.id === "palette") closePalette(); });
$("#paletteBtn").onclick = openPalette;
function openKeys() { $("#keysModal").classList.remove("hidden"); }
$("#keysClose").onclick = () => $("#keysModal").classList.add("hidden");
document.addEventListener("keydown", (e) => {
  const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName);
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); $("#palette").classList.contains("hidden") ? openPalette() : closePalette(); return; }
  if (e.key === "Escape") { for (const id of ["#keysModal", "#exportModal", "#palette"]) if (!$(id).classList.contains("hidden")) { $(id).classList.add("hidden"); return; } }
  if (!typing && e.key === "?" ) { e.preventDefault(); openKeys(); }
});

// ---------- guided tour (5 short tips, skippable, once) ----------
const TOUR = [
  { sel: ".side nav", t: "Your pages", x: "Everything lives here. Fold the menu with the arrow at the top if you want more room." },
  { sel: ".bigacts", t: "Start here", x: "Review new clips, add a streamer by name or link, or clip a video. One click each." },
  { sel: "#homeAttention", t: "What needs you", x: "Anything that needs a decision shows up here, with a button that fixes it." },
  { sel: "#paletteBtn", t: "Find anything", x: "Press Ctrl + K and type: pages, settings, themes, even a clip's name. Press ? for all shortcuts." },
  { sel: "#queuebar", t: "Always up to date", x: "The bar at the bottom shows what is being made, who is recording, how busy your PC is, and that changes are saved." },
];
let tourI = -1;
function startTour() { go("home"); tourI = 0; setTimeout(showTour, 350); }
function endTour() { tourI = -1; $("#tourTip").classList.add("hidden"); $("#tourRing").classList.add("hidden"); try { localStorage.setItem("cs_tour_done", "1"); } catch {} }
function showTour() {
  const st = TOUR[tourI], el = st && document.querySelector(st.sel);
  if (!st || !el) { endTour(); return; }
  const r = rectZ(el), tip = $("#tourTip"), ring = $("#tourRing"), innerWidth = window.innerWidth / zf(), innerHeight = window.innerHeight / zf();
  ring.style.left = `${r.left - 6}px`; ring.style.top = `${r.top - 6}px`; ring.style.width = `${r.width + 12}px`; ring.style.height = `${r.height + 12}px`;
  ring.classList.remove("hidden");
  tip.querySelector(".tstep").textContent = `Step ${tourI + 1} of ${TOUR.length}`; tip.querySelector("h3").textContent = st.t; tip.querySelector(".ttext").textContent = st.x;
  tip.querySelector(".tnext").textContent = tourI === TOUR.length - 1 ? "Done" : "Next";
  tip.classList.remove("hidden");
  const tw = tip.offsetWidth, th = tip.offsetHeight;
  let x = r.right + 16, y = r.top;
  if (x + tw > innerWidth - 12) { x = Math.max(12, r.left - tw - 16); }
  if (x < 12 || r.width > innerWidth * 0.6) { x = Math.min(innerWidth - tw - 12, Math.max(12, r.left)); y = r.top > th + 24 ? r.top - th - 16 : r.bottom + 16; }
  tip.style.left = `${Math.round(x)}px`; tip.style.top = `${Math.round(Math.min(innerHeight - th - 12, Math.max(12, y)))}px`;
  tip.querySelector(".tnext").focus();
}
$("#tourTip .tnext").onclick = () => { tourI++; tourI >= TOUR.length ? endTour() : showTour(); };
$("#tourTip .tskip").onclick = endTour;
$("#openTour").onclick = startTour;
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && tourI >= 0) endTour(); });
window.addEventListener("resize", () => { if (tourI >= 0) showTour(); });

// ---------- optional soft sound when a clip is ready (off by default) ----------
function chime() {
  try {
    const A = window.AudioContext || window.webkitAudioContext, ctx = new A(), now = ctx.currentTime;
    [[660, 0], [880, 0.12]].forEach(([f, t]) => {
      const o = ctx.createOscillator(), g = ctx.createGain(); o.type = "sine"; o.frequency.value = f;
      g.gain.setValueAtTime(0, now + t); g.gain.linearRampToValueAtTime(0.06, now + t + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, now + t + 0.5);
      o.connect(g).connect(ctx.destination); o.start(now + t); o.stop(now + t + 0.55);
    });
    setTimeout(() => ctx.close(), 900);
  } catch {}
}
const soundOn = () => { try { return localStorage.getItem("cs_sound") === "1"; } catch { return false; } };
$("#soundOn").checked = soundOn();
$("#soundOn").onchange = () => { try { localStorage.setItem("cs_sound", $("#soundOn").checked ? "1" : "0"); } catch {} markSaved("Saved"); };
$("#soundTest").onclick = chime;

// ---------- Clip style (viral edit effects) ----------
async function loadFx() {
  let d; try { d = await api("/api/viralfx"); } catch { return; }
  const s = d.settings;
  $("#fxList").innerHTML = Object.entries(d.names).map(([k, n]) => `<label class="check fxrow"><input type="checkbox" data-fx="${k}" ${s[k] ? "checked" : ""}> ${esc(n)}${k === "fx_voice" ? ' <span class="muted small">(off by default; clips with it are labelled)</span>' : ""}</label>`).join("");
  $("#fxMusicDir").value = s.fx_music_dir || ""; $("#fxSfxDir").value = s.fx_sfx_dir || ""; $("#fxMusicDb").value = s.fx_music_db;
  $("#fxVoiceKind").innerHTML = Object.entries(d.voices).map(([k, n]) => `<option value="${k}" ${s.fx_voice_kind === k ? "selected" : ""}>${esc(n)}</option>`).join("");
}
$("#fxSave").onclick = async () => {
  const b = { fx_music_dir: $("#fxMusicDir").value, fx_sfx_dir: $("#fxSfxDir").value, fx_music_db: Number($("#fxMusicDb").value), fx_voice_kind: $("#fxVoiceKind").value };
  $$("#fxList [data-fx]").forEach((x) => (b[x.dataset.fx] = x.checked));
  try { await api("/api/viralfx", { method: "PUT", body: b }); $("#fxMsg").className = "msg small"; $("#fxMsg").textContent = "Saved. New captions use these effects."; markSaved(); }
  catch (err) { $("#fxMsg").className = "err small"; $("#fxMsg").textContent = err.message; }
};
// ---------- phone: tab bar, More sheet, swipe on Review, phone access, notifications ----------
$$(".ti").forEach((s) => (s.innerHTML = svgI(s.dataset.i)));
$$("#tabbar button").forEach((b) => (b.onclick = () => {
  if (b.dataset.tab === "more") { openMore(); return; }
  go(b.dataset.tab);
}));
function tabSync(p) { $$("#tabbar button").forEach((b) => b.classList.toggle("on", b.dataset.tab === p || (b.dataset.tab === "more" && !["home", "library", "review", "streamers"].includes(p)))); }
function openMore() {
  const items = [...document.querySelectorAll(".nav[data-page]")].filter((b) => !["home", "library", "review", "streamers"].includes(b.dataset.page));
  $("#moreList").innerHTML = items.map((b) => `<button class="morebtn" data-p="${b.dataset.page}" type="button">${svgI(b.dataset.page)}<span>${esc(b.querySelector(".lbl").textContent)}</span></button>`).join("")
    + '<button class="morebtn" data-p="__palette" type="button">' + svgI("advanced") + '<span>Search actions</span></button>';
  $$("#moreList .morebtn").forEach((x) => (x.onclick = () => { closeMore(); x.dataset.p === "__palette" ? openPalette() : go(x.dataset.p); }));
  $("#moreSheet").classList.remove("hidden");
}
function closeMore() { $("#moreSheet").classList.add("hidden"); }
$("#moreSheet").addEventListener("click", (e) => { if (e.target.id === "moreSheet") closeMore(); });
// swipe on Review: right = Post it, left = Skip (Undo bar as usual)
(() => {
  const box = $("#rvBox"); let x0 = null, y0 = null, dx = 0;
  box.addEventListener("touchstart", (e) => { if (e.target.closest("input, textarea, select, video, button")) return; x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; dx = 0; }, { passive: true });
  box.addEventListener("touchmove", (e) => {
    if (x0 == null) return;
    dx = e.touches[0].clientX - x0;
    if (Math.abs(e.touches[0].clientY - y0) > Math.abs(dx)) return;
    box.style.transform = `translateX(${dx}px) rotate(${dx / 40}deg)`;
    box.classList.toggle("swipe-post", dx > 60); box.classList.toggle("swipe-skip", dx < -60);
  }, { passive: true });
  box.addEventListener("touchend", () => {
    if (x0 == null) return;
    box.style.transform = ""; box.classList.remove("swipe-post", "swipe-skip");
    if (dx > 90) rvAct("post"); else if (dx < -90) rvAct("skip");
    x0 = null;
  });
})();
async function loadRemote() {
  let d; try { d = await api("/api/remote"); } catch { return; }
  $("#remLan").checked = d.remote_lan; $("#remTs").checked = d.remote_tailscale;
  const lines = [];
  if (!d.remote_lan && !d.remote_tailscale) lines.push('<p class="muted small">Only this PC can open the studio right now.</p>');
  if (d.remote_lan && !d.addresses.lan.length) lines.push('<p class="warn-text small">No home-network address found. Is this PC on Wi-Fi or a cable?</p>');
  if (d.remote_tailscale && !d.addresses.tailscale.length) lines.push('<p class="warn-text small">Tailscale is not running on this PC (no 100.x address). See the steps below.</p>');
  for (const u of d.urls) {
    let svg = "";
    try { const q = qrcode(0, "M"); q.addData(u); q.make(); svg = q.createSvgTag({ cellSize: 4, margin: 2, scalable: true }); } catch {}
    lines.push(`<div class="remurl"><div class="qr">${svg}</div><div><b>${esc(u)}</b><p class="muted small">Scan with the phone camera, or type this address in the phone's browser. Then log in with your password.
      To get an app icon: browser menu &rarr; <b>Add to Home Screen</b>.</p></div></div>`);
  }
  $("#remInfo").innerHTML = lines.join("");
}
for (const id of ["#remLan", "#remTs"]) $(id).onchange = async () => {
  try { const d = await api("/api/remote", { method: "PUT", body: { remote_lan: $("#remLan").checked, remote_tailscale: $("#remTs").checked } });
    if (d.problems && d.problems.length) toast(`Could not listen on: ${d.problems.join("; ")}`, true); markSaved(); }
  catch (err) { toast(err.message, true); }
  loadRemote();
};
// notifications (where the phone / browser allows it: on the PC itself, or over Tailscale HTTPS)
const noteOn = (k) => { try { return localStorage.getItem(`cs_note_${k}`) !== "0"; } catch { return true; } };
$$("[data-note]").forEach((x) => { x.checked = noteOn(x.dataset.note); x.onchange = () => { try { localStorage.setItem(`cs_note_${x.dataset.note}`, x.checked ? "1" : "0"); } catch {} }; });
function noteSupport() {
  if (!("Notification" in window)) return "This browser has no notifications.";
  if (!window.isSecureContext) return "Phones only allow notifications on a secure (https) address. On the same Wi-Fi the studio uses plain http, so notifications work on the PC itself, or on the phone through Tailscale's https address (tailscale serve).";
  return "";
}
$("#noteAsk").onclick = async () => {
  const why = noteSupport(); if (why) { $("#noteMsg").textContent = why; return; }
  const r = await Notification.requestPermission(); $("#noteMsg").textContent = r === "granted" ? "Notifications are on." : "Notifications were not allowed.";
};
const noteSeen = { clip: null, rec: null, attn: null };
function notify(kind, title, body) {
  if (!noteOn(kind) || noteSupport() || Notification.permission !== "granted") return;
  try { new Notification(title, { body, icon: "/static/icons/icon-192.png", tag: `cs-${kind}` }); } catch {}
}
function noteCheck(d) {
  if (noteSeen.clip != null && d.needs_review > noteSeen.clip) notify("clip", "New clip ready", `${d.needs_review - noteSeen.clip} new clip(s) to review.`);
  const recNow = (d.recording || []).join(",");
  if (noteSeen.rec != null && recNow && recNow !== noteSeen.rec) notify("rec", "Recording started", listNames(d.recording));
  if (noteSeen.attn != null && d.attention.length > noteSeen.attn) notify("attn", "Something needs you", d.attention[0] ? d.attention[0].text : "");
  noteSeen.clip = d.needs_review; noteSeen.rec = recNow; noteSeen.attn = d.attention.length;
}
if (window.isSecureContext && "serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

// ---------- Social hub ----------
let SH = null;
const dt = (t) => new Date(t * 1000).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const PSTAT = { scheduled: "Planned", posting: "Posting...", posted: "Posted", failed: "Failed", cancelled: "Cancelled" };
async function loadSocial() {
  if (!SH) { $("#shAccounts").innerHTML = '<div class="skelcard"></div><div class="skelcard"></div>'; $("#shLine").innerHTML = '<div class="skel"></div><div class="skel short"></div>'; }
  try { SH = await api("/api/social"); } catch (err) { $("#shAccounts").innerHTML = `<p class="err">${esc(err.message)}</p>`; return; }
  const s = SH.settings;
  $("#shPause").textContent = s.social_pause_all ? "Posting is paused: resume" : "Pause all posting";
  $("#shPause").classList.toggle("on", !!s.social_pause_all);
  $("#shRealNote").textContent = s.social_real_uploads ? "" : "Real uploads are OFF: only test accounts post (pretend). Real accounts can be connected and planned, but nothing is sent until real uploads are switched on.";
  $("#shAccounts").innerHTML = SH.accounts.length ? SH.accounts.map((a) => `<div class="card acc" data-id="${a.id}">
      <div class="row between nomargin"><span class="platdot" data-c="${a.platform}"></span><b class="grow">${esc(a.name)}</b>
        <span class="tag ${a.status === "connected" ? "state-posted" : "state-new"}">${a.status === "connected" ? "Connected" : "Needs attention"}</span></div>
      <p class="muted small">${esc(a.platform_name)}${a.handle ? " · " + esc(a.handle) : ""}${a.note ? `<br><span class="warn-text">${esc(a.note)}</span>` : ""}</p>
      <div class="row tight"><button class="btn small actest" type="button">Test connection</button><button class="btn small ghost acdel" type="button">Disconnect</button></div></div>`).join("")
    : `<div class="empty">${emptyArt("people")}<p><b>No accounts yet.</b></p><p class="muted">Add a test account to try everything, or connect YouTube, TikTok or Instagram.</p></div>`;
  $$("#shAccounts .platdot").forEach((d) => d.style.setProperty("background", SH.platforms[d.dataset.c].color));
  $$("#shAccounts .actest").forEach((b) => (b.onclick = async () => { const id = b.closest(".acc").dataset.id;
    try { toast((await api(`/api/social/accounts/${id}/test`, { method: "POST" })).message); } catch (e) { toast(e.message, true); } loadSocial(); }));
  $$("#shAccounts .acdel").forEach((b) => (b.onclick = async () => { const id = b.closest(".acc").dataset.id;
    if (!(await confirmBox("Disconnect this account? Planned posts for it are cancelled. Nothing posted is removed from the platform."))) return;
    await api(`/api/social/accounts/${id}`, { method: "DELETE" }).catch((e) => toast(e.message, true)); loadSocial(); }));
  const accOpts = SH.accounts.map((a) => `<option value="${a.id}">${esc(a.name)} (${esc(a.platform_name)})</option>`).join("");
  $("#shLine").innerHTML = SH.line.length ? SH.line.map((c) => `<div class="lineitem" data-id="${c.id}" draggable="true">
      <img src="${c.thumb}" alt="" loading="lazy"><div class="grow"><b>${esc(c.title)}</b><p class="muted small">${esc(c.streamer)}${c.score != null ? ` · score ${Math.round(c.score)}` : ""}</p>
      ${SH.accounts.length ? `<div class="row tight"><select class="lnacc">${accOpts}</select><button class="btn small primary lnnow" type="button">Post now</button>
        <input class="lnwhen" type="datetime-local"><button class="btn small lnplan" type="button">Plan</button></div>` : ""}</div></div>`).join("")
    : `<div class="empty">${emptyArt("star")}<p><b>The posting line is empty.</b></p><p class="muted">Press "Post it" on clips in Review first.</p></div>`;
  $$("#shLine .lnnow, #shLine .lnplan").forEach((b) => (b.onclick = async () => {
    const it = b.closest(".lineitem"), when = b.classList.contains("lnnow") ? "now" : (it.querySelector(".lnwhen").value ? new Date(it.querySelector(".lnwhen").value).getTime() / 1000 : null);
    if (when === null) { toast("Pick a day and time first.", true); return; }
    try { await api("/api/social/schedule", { method: "POST", body: { root_id: Number(it.dataset.id), account_id: Number(it.querySelector(".lnacc").value), when } });
      toast(when === "now" ? "Posting now..." : "Planned."); markSaved(); setTimeout(loadSocial, 1500); } catch (e) { toast(e.message, true); }
  }));
  const ps = SH.posts.slice().reverse();
  $("#shPosts").innerHTML = ps.length ? `<div class="postlist">${ps.map((p) => `<div class="postrow st-${p.status}"><span class="platdot" data-c="${p.platform}"></span>
      <div class="grow"><b>${esc(p.clip_title)}</b><p class="muted small">${esc(p.account || "?")} · ${PSTAT[p.status] || p.status} · ${dt(p.posted_at || p.scheduled_at)}${p.last_stats ? ` · ${p.last_stats.views} views` : ""}
      ${p.error ? `<br><span class="${p.status === "failed" ? "err" : "muted"}">${esc(p.error)}</span>` : ""}</p></div>
      ${p.status === "failed" ? `<button class="btn small psretry" data-id="${p.id}" type="button">Try again</button>` : ""}
      ${p.status === "scheduled" ? `<button class="btn small psnow" data-id="${p.id}" type="button">Post now</button><button class="btn small ghost pscancel" data-id="${p.id}" type="button">Cancel</button>` : ""}
      ${p.url && p.status === "posted" ? `<a class="btn small ghost" href="${esc(p.url)}" target="_blank" rel="noopener">Open</a>` : ""}</div>`).join("")}</div>`
    : '<p class="muted">Nothing posted or planned yet.</p>';
  $$("#shPosts .platdot, #shLine .platdot").forEach((d) => d.style.setProperty("background", (SH.platforms[d.dataset.c] || {}).color || "#888"));
  for (const [cls, act] of [["psretry", "retry"], ["psnow", "now"], ["pscancel", "cancel"]])
    $$(`#shPosts .${cls}`).forEach((b) => (b.onclick = async () => { await api(`/api/social/posts/${b.dataset.id}/${act}`, { method: "POST", body: {} }).catch((e) => toast(e.message, true)); setTimeout(loadSocial, 800); }));
  if (typeof renderSocialExtras === "function") renderSocialExtras();
}
$("#shPause").onclick = async () => {
  const on = !SH.settings.social_pause_all;
  await api("/api/social/settings", { method: "PUT", body: { social_pause_all: on } }).catch((e) => toast(e.message, true));
  toast(on ? "All posting is paused. Nothing is sent until you resume." : "Posting resumed."); loadSocial();
};
let shwPlat = "test";
function shwRender() {
  const P = SH.platforms;
  $("#shwPlat").innerHTML = Object.entries(P).map(([k, p]) => `<button type="button" data-v="${k}" class="${k === shwPlat ? "on" : ""}">${esc(p.name)}</button>`).join("");
  $$("#shwPlat button").forEach((b) => (b.onclick = () => { shwPlat = b.dataset.v; shwRender(); }));
  $("#shwSteps").innerHTML = P[shwPlat].steps.map((s) => `<li>${esc(s)}</li>`).join("");
  const pf = P[shwPlat].fields || [];
  $("#shwFields").innerHTML = pf.map(([k, label]) => `<label>${esc(label)} <input class="shwf" data-k="${esc(k)}" type="${/secret|token/.test(k) ? "password" : "text"}" autocomplete="off"></label>`).join("");
  $("#shwKey").classList.toggle("hidden", !P[shwPlat].needs_app || pf.length > 0);
  $("#shwPaste").classList.toggle("hidden", !P[shwPlat].https);
  const red = (SH.redirect || {})[shwPlat] || "";
  $("#shwRedirect").innerHTML = P[shwPlat].needs_app && red ? (P[shwPlat].https ? `HTTPS redirect address to register: <code>${esc(red)}</code>` : `Redirect address (if asked): <code>${esc(red)}</code>`) : "";
  $("#shwCheck").classList.toggle("hidden", shwPlat !== "instagram"); $("#shwCheckOut").classList.add("hidden"); $("#shwCheckOut").innerHTML = "";
  $("#shwGo").textContent = P[shwPlat].needs_app ? "Connect (opens your browser)" : "Add test account"; $("#shwMsg").textContent = "";
}
$("#shAdd").onclick = () => { shwRender(); $("#shWizard").classList.remove("hidden"); };
$("#shwClose").onclick = () => { $("#shWizard").classList.add("hidden"); loadSocial(); };
$("#shwFile").onchange = async () => { const f = $("#shwFile").files[0]; if (f) $("#shwApp").value = await f.text(); };
$("#shwGo").onclick = async () => {
  try {
    const pf = SH.platforms[shwPlat].fields || [];
    let appText = $("#shwApp").value;
    if (pf.length) { const o = {}; $$("#shwFields .shwf").forEach((i) => { if (i.value.trim()) o[i.dataset.k] = i.value.trim(); }); appText = JSON.stringify(o); }
    const r = await api("/api/social/connect", { method: "POST", body: { platform: shwPlat, app: appText } });
    if (r.done) { $("#shWizard").classList.add("hidden"); toast(shwPlat === "test" ? "Test account added." : "Account connected."); loadSocial(); return; }
    window.open(r.url, "_blank", "noopener");
    $("#shwMsg").className = "small"; $("#shwMsg").textContent = "Sign in in the browser window that opened. Then come back and close this window.";
  } catch (err) { $("#shwMsg").className = "err small"; $("#shwMsg").textContent = err.message; }
};

function shwFieldsJson() { const o = {}; $$("#shwFields .shwf").forEach((i) => { if (i.value.trim()) o[i.dataset.k] = i.value.trim(); }); return JSON.stringify(o); }
$("#shwCheck").onclick = async () => {
  const out = $("#shwCheckOut"); out.classList.remove("hidden"); out.innerHTML = "<li>Checking the key with Meta...</li>"; $("#shwMsg").textContent = "";
  try {
    const r = await api("/api/social/instagram/check", { method: "POST", body: { app: shwFieldsJson() } });
    out.innerHTML = r.summary.map((l) => `<li class="${l.startsWith("RESULT") ? (r.usable ? "ok" : "err") : "muted"}">${esc(l)}</li>`).join("");
  } catch (err) { out.innerHTML = `<li class="err">${esc(err.message)}</li>`; }
};

$("#shwPasteGo").onclick = async () => {
  try {
    await api("/api/social/oauth/paste", { method: "POST", body: { url: $("#shwPasteUrl").value } });
    $("#shWizard").classList.add("hidden"); toast("Account connected."); loadSocial();
  } catch (err) { $("#shwMsg").className = "err small"; $("#shwMsg").textContent = err.message; }
};

// ---------- Social hub: calendar (week + month), slots, auto-fill, editing ----------
const cal = { view: "week", start: null };
const ICONS = { scheduled: "⏱", posting: "…", posted: "✓", failed: "⚠" };
function weekStart(d) { const x = new Date(d); x.setHours(0, 0, 0, 0); x.setDate(x.getDate() - ((x.getDay() + 6) % 7)); return x; }
function renderSocialExtras() {
  if (!cal.start) cal.start = weekStart(new Date());
  const accOpts = SH.accounts.map((a) => `<option value="${a.id}">${esc(a.name)}</option>`).join("");
  const days = [];
  if (cal.view === "week") for (let i = 0; i < 7; i++) { const d = new Date(cal.start); d.setDate(d.getDate() + i); days.push(d); }
  else { const m = new Date(cal.start.getFullYear(), cal.start.getMonth(), 1), g = weekStart(m);
    for (let i = 0; i < 42; i++) { const d = new Date(g); d.setDate(d.getDate() + i); days.push(d); } }
  const label = cal.view === "week" ? `${days[0].toLocaleDateString([], { day: "numeric", month: "short" })} – ${days[6].toLocaleDateString([], { day: "numeric", month: "short" })}`
    : cal.start.toLocaleDateString([], { month: "long", year: "numeric" });
  const today = new Date().toDateString();
  $("#shCalWrap").innerHTML = `<div class="card"><div class="row between"><h2>Calendar</h2>
      <div class="row nomargin calbar"><div class="seg" id="calView"><button type="button" data-v="week" class="${cal.view === "week" ? "on" : ""}">Week</button><button type="button" data-v="month" class="${cal.view === "month" ? "on" : ""}">Month</button></div>
      <button class="iconbtn" id="calPrev" type="button" aria-label="Earlier">&lsaquo;</button><b class="callabel">${label}</b><button class="iconbtn" id="calNext" type="button" aria-label="Later">&rsaquo;</button>
      ${SH.accounts.length ? `<label class="inline small">Drop onto <select id="calAcc">${accOpts}</select></label><button id="calFill" class="btn primary" type="button">Fill my slots automatically</button>` : ""}</div></div>
    <p class="explain">Drag a clip from the posting line onto a day (it gets that account's next free slot), drag a planned post to another day, or click it.</p>
    <div class="calgrid ${cal.view}">${days.map((d) => {
      const s0 = d.getTime() / 1000, ps = SH.posts.filter((p) => { const t = p.posted_at || p.scheduled_at; return t >= s0 && t < s0 + 86400; });
      return `<div class="calday ${d.toDateString() === today ? "today" : ""} ${cal.view === "month" && d.getMonth() !== cal.start.getMonth() ? "dim" : ""}" data-day="${s0}">
        <div class="calhead">${d.toLocaleDateString([], cal.view === "week" ? { weekday: "short", day: "numeric" } : { day: "numeric" })}</div>
        ${ps.map((p) => `<div class="chip calchip st-${p.status}" draggable="${p.status === "scheduled"}" data-id="${p.id}" data-c="${p.platform}" title="${esc(p.clip_title)} · ${esc(p.account || "")} · ${PSTAT[p.status]}">
          <span class="calicon">${ICONS[p.status] || ""}</span>${new Date((p.posted_at || p.scheduled_at) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} ${esc((p.clip_title || "").slice(0, cal.view === "week" ? 26 : 12))}</div>`).join("")}</div>`;
    }).join("")}</div></div>
    <div class="card"><h2>Posting slots</h2><p class="explain">The times each account posts when you press "Fill my slots automatically" (or auto-pilot). Best clips first, at most this many a day.</p>
      ${SH.accounts.map((a) => `<div class="slotrow" data-id="${a.id}"><b>${esc(a.name)}</b><input class="slottimes" value="${esc(a.slots.join(", "))}" aria-label="Times">
        <label class="inline small">max a day <input class="slotlimit" type="number" min="1" max="20" value="${a.daily_limit}"></label><button class="btn small slotsave" type="button">Save</button></div>`).join("") || '<p class="muted">Add an account first.</p>'}</div>
    <div class="card"><h2>Saved hashtag sets</h2><p class="explain">Reuse a group of hashtags when you change a planned post. Each platform keeps at most 5 tags.</p>
      <div id="tagsetList">${Object.entries(SH.tagsets || {}).map(([n, t]) => `<div class="row tight tagset"><input class="tsname" value="${esc(n)}"><input class="tstags grow" value="${esc(t)}"></div>`).join("")}
      <div class="row tight tagset"><input class="tsname" placeholder="Name, e.g. Gaming"><input class="tstags grow" placeholder="#gaming #clips #shorts"></div></div>
      <div class="row end"><button id="tsSave" class="btn small" type="button">Save sets</button></div></div>`;
  $$(".calchip").forEach((c) => c.style.setProperty("--pc", (SH.platforms[c.dataset.c] || {}).color || "#888"));
  $$("#calView button").forEach((b) => (b.onclick = () => { cal.view = b.dataset.v; cal.start = b.dataset.v === "week" ? weekStart(new Date()) : new Date(new Date().getFullYear(), new Date().getMonth(), 1); renderSocialExtras(); }));
  $("#calPrev").onclick = () => { cal.view === "week" ? cal.start.setDate(cal.start.getDate() - 7) : cal.start.setMonth(cal.start.getMonth() - 1); renderSocialExtras(); };
  $("#calNext").onclick = () => { cal.view === "week" ? cal.start.setDate(cal.start.getDate() + 7) : cal.start.setMonth(cal.start.getMonth() + 1); renderSocialExtras(); };
  if ($("#calFill")) $("#calFill").onclick = async () => { try { const r = await api("/api/social/fill", { method: "POST", body: { days: 7 } }); toast(r.planned ? `${r.planned} post(s) planned into free slots.` : "No free slots or no clips left to plan."); loadSocial(); } catch (e) { toast(e.message, true); } };
  $$("#shLine .lineitem").forEach((it) => (it.ondragstart = (e) => e.dataTransfer.setData("text/plain", `clip:${it.dataset.id}`)));
  $$(".calchip[draggable=true]").forEach((c) => (c.ondragstart = (e) => e.dataTransfer.setData("text/plain", `post:${c.dataset.id}`)));
  $$(".calchip").forEach((c) => (c.onclick = () => calChipMenu(c.dataset.id)));
  $$(".calday").forEach((d) => {
    d.ondragover = (e) => { e.preventDefault(); d.classList.add("over"); };
    d.ondragleave = () => d.classList.remove("over");
    d.ondrop = async (e) => {
      e.preventDefault(); d.classList.remove("over");
      const [kind, id] = e.dataTransfer.getData("text/plain").split(":"), day = Number(d.dataset.day);
      try {
        if (kind === "clip") await api("/api/social/schedule", { method: "POST", body: { root_id: Number(id), account_id: Number($("#calAcc").value), when: slotOn(day, Number($("#calAcc").value)) } });
        if (kind === "post") { const p = SH.posts.find((x) => String(x.id) === id), t = new Date(p.scheduled_at * 1000), nd = new Date(day * 1000);
          nd.setHours(t.getHours(), t.getMinutes(), 0, 0); await api(`/api/social/posts/${id}/move`, { method: "POST", body: { when: nd.getTime() / 1000 } }); }
        markSaved(); loadSocial();
      } catch (err) { toast(err.message, true); }
    };
  });
  $$(".slotsave").forEach((b) => (b.onclick = async () => { const r = b.closest(".slotrow");
    try { await api(`/api/social/accounts/${r.dataset.id}/slots`, { method: "PUT", body: { slots: r.querySelector(".slottimes").value.split(/[ ,;]+/).filter(Boolean), daily_limit: Number(r.querySelector(".slotlimit").value) } }); markSaved(); loadSocial(); }
    catch (e) { toast(e.message, true); } }));
  $("#tsSave").onclick = async () => { const sets = {}; $$("#tagsetList .tagset").forEach((r) => { const n = r.querySelector(".tsname").value.trim(); if (n) sets[n] = r.querySelector(".tstags").value; });
    try { await api("/api/social/tagsets", { method: "PUT", body: { tagsets: sets } }); markSaved(); loadSocial(); } catch (e) { toast(e.message, true); } };
  if (typeof renderSocialPhase3 === "function") renderSocialPhase3();
}
function slotOn(day, aid) {
  const a = SH.accounts.find((x) => x.id === aid) || { slots: ["12:00"] }, taken = new Set(SH.posts.filter((p) => p.account_id === aid).map((p) => Math.round(p.scheduled_at)));
  for (const s of a.slots.length ? a.slots : ["12:00"]) { const [h, m] = s.split(":").map(Number), d = new Date(day * 1000); d.setHours(h, m, 0, 0);
    const t = Math.round(d.getTime() / 1000); if (t > Date.now() / 1000 + 60 && !taken.has(t)) return t; }
  const d = new Date(day * 1000); d.setHours(20, 0, 0, 0); return Math.max(d.getTime() / 1000, Date.now() / 1000 + 120);
}
async function calChipMenu(id) {
  const p = SH.posts.find((x) => String(x.id) === String(id)); if (!p) return;
  if (p.status === "scheduled" || p.status === "failed") {
    const box = $("#shPosts").querySelector(`[data-id="${id}"]`); if (box) box.closest(".postrow").scrollIntoView({ block: "center", behavior: "smooth" });
    openPostEdit(p);
  } else if (p.url) window.open(p.url, "_blank", "noopener");
  else toast(`${PSTAT[p.status]}: ${p.clip_title}`);
}
function openPostEdit(p) {
  const ts = Object.keys(SH.tagsets || {});
  $("#exClip").textContent = "";
  const m = document.createElement("div"); m.className = "modal"; m.id = "postEdit";
  m.innerHTML = `<div class="card modal-card wizard"><div class="row between nomargin"><h2>Change this post</h2><button class="iconbtn pe-x" type="button" aria-label="Close">&times;</button></div>
    <p class="muted small">${esc(p.account || "")} · ${esc(p.platform_name || "")} · ${dt(p.scheduled_at)}</p>
    ${p.platform === "youtube" || p.platform === "test" ? `<label>YouTube title (max 100) <input class="pe-title" maxlength="100" value="${esc(p.title || "")}"></label>` : ""}
    <label>Caption <textarea class="pe-cap" rows="5">${esc(p.caption || "")}</textarea></label>
    <label>Hashtag set <select class="pe-ts"><option value="">Keep the clip's own hashtags</option>${ts.map((n) => `<option>${esc(n)}</option>`).join("")}</select></label>
    <label>First comment (optional) <input class="pe-fc" maxlength="500" value="${esc(p.first_comment || "")}" placeholder="e.g. What would you have done?"></label>
    <p class="muted small">The first comment is saved with the post; it is placed where the platform allows it.</p>
    <div class="row end"><button class="btn ghost pe-cancel" type="button">Cancel this post</button><button class="btn pe-now" type="button">Post now</button><button class="btn primary pe-save" type="button">Save</button></div></div>`;
  document.body.appendChild(m);
  if (window.EmojiPicker) EmojiPicker.attach(m.querySelector(".pe-cap"));
  const close = () => { if (window.EmojiPicker) EmojiPicker.close(false); m.remove(); };
  m.querySelector(".pe-x").onclick = close;
  m.querySelector(".pe-save").onclick = async () => { try { await api(`/api/social/posts/${p.id}`, { method: "PUT", body: { title: m.querySelector(".pe-title")?.value || "", caption: m.querySelector(".pe-cap").value, hashtags: p.hashtags || "", tagset: m.querySelector(".pe-ts").value, first_comment: m.querySelector(".pe-fc").value } }); markSaved(); close(); loadSocial(); } catch (e) { toast(e.message, true); } };
  m.querySelector(".pe-now").onclick = async () => { await api(`/api/social/posts/${p.id}/now`, { method: "POST", body: {} }).catch((e) => toast(e.message, true)); close(); setTimeout(loadSocial, 800); };
  m.querySelector(".pe-cancel").onclick = async () => { await api(`/api/social/posts/${p.id}/cancel`, { method: "POST", body: {} }).catch((e) => toast(e.message, true)); close(); loadSocial(); };
}

// ---------- Social hub: auto-pilot, evergreen, analytics ----------
async function renderSocialPhase3() {
  const s = SH.settings;
  let d = null; try { d = await api("/api/social/dashboard"); } catch {}
  const bars = (obj) => { const e = Object.entries(obj || {}), mx = Math.max(1, ...e.map(([, v]) => v));
    return e.length ? e.map(([k, v]) => `<div class="barrow"><span>${esc(k)}</span><div class="bar"><i data-w="${Math.round(v / mx * 100)}"></i></div><b>${Number(v).toLocaleString()}</b></div>`).join("") : '<p class="muted small">No numbers yet.</p>'; };
  const learnRows = (k, label) => { const g = ((d || {}).learning || {})[k] || []; return g.length ? `<div class="learn"><h3 class="insp-h">${label}</h3>${g.slice(0, 4).map((x, i) => `<div class="barrow ${i === 0 ? "top" : ""}"><span>${esc(x.value)}</span><div class="bar"><i data-w="${Math.round(x.avg_views / Math.max(1, g[0].avg_views) * 100)}"></i></div><b>${x.avg_views.toLocaleString()} avg · ${x.posts}</b></div>`).join("")}</div>` : ""; };
  $("#shMore").innerHTML = `<div class="card"><h2>Auto-pilot</h2>
      <label class="check big"><input type="checkbox" id="apOn" ${s.social_autopilot ? "checked" : ""}> Post my best clips by themselves</label>
      <p class="apsentence">${esc(SH.autopilot)}</p>
      <div class="row"><label class="inline">Only clips with a score of at least <input id="apMin" type="number" min="0" max="100" value="${s.social_autopilot_min}"></label></div>
      <label class="check"><input type="checkbox" id="egOn" ${s.social_evergreen ? "checked" : ""}> Evergreen: re-post my best old clips to accounts that never got them</label>
      <div class="row"><label class="inline">after <input id="egDays" type="number" min="3" max="365" value="${s.social_evergreen_days}"> days</label>
        <label class="inline">PC was off: still post if less than <input id="lateH" type="number" min="0" max="72" value="${s.social_late_hours}"> hours late</label></div>
      <label class="check"><input type="checkbox" id="realOn" ${s.social_real_uploads ? "checked" : ""}> Real uploads (send clips to YouTube / TikTok / Instagram)</label>
      <p class="warn-text small">Leave real uploads OFF until your developer apps are set up and you want clips to go out. While OFF only test accounts "post".</p>
      <div class="row end"><button id="apSave" class="btn primary" type="button">Save</button></div></div>
    <div class="card"><div class="row between"><h2>Results</h2><button id="stRefresh" class="btn small" type="button">Update numbers now</button></div>
      ${d && d.posts_measured ? `<div class="kpis"><div><b>${d.views_week.toLocaleString()}</b><span>views this week</span></div><div><b>${d.posts_week}</b><span>posts this week</span></div>
        <div><b>${d.total_views.toLocaleString()}</b><span>views (last 30 days)</span></div><div><b>${esc(d.best_hours.join(", ") || "-")}</b><span>best times</span></div></div>
        <div class="dash"><div><h3 class="insp-h">Views per account</h3>${bars(d.by_account)}</div><div><h3 class="insp-h">Views per platform</h3>${bars(d.by_platform)}</div>
          <div><h3 class="insp-h">Average views per day</h3>${bars(d.by_day)}</div>
          <div><h3 class="insp-h">Best posts</h3>${d.best.map((b) => `<div class="barrow"><span>${esc(b.title)}</span><b>${(b.views || 0).toLocaleString()} views · ${esc(b.platform || "")}</b></div>`).join("")}</div></div>
        <div class="row"><button id="useHours" class="btn small" type="button">Use ${esc(d.best_hours.join(", "))} as my posting slots</button></div>
        <h3 class="insp-h">What works for you</h3><div class="dash">${learnRows("hook", "Hook types")}${learnRows("layout", "Layouts")}${learnRows("length", "Lengths")}${learnRows("streamer", "Streamers")}${learnRows("kind", "Content types")}</div>
        <label class="check"><input type="checkbox" id="boostOn" ${s.social_boost ? "checked" : ""}> Use this: give clips like my best ones a small boost (at most +5 points) when slots are filled</label>`
      : `<div class="empty">${emptyArt("star")}<p><b>No results yet.</b></p><p class="muted">Numbers appear a few hours after the first posts go out (a few times a day, where each platform allows it).</p></div>`}</div>`;
  $$("#shMore .bar i").forEach((i) => i.style.setProperty("width", `${i.dataset.w}%`));
  const put = (b) => api("/api/social/settings", { method: "PUT", body: b });
  $("#apSave").onclick = async () => {
    if ($("#realOn").checked && !s.social_real_uploads && !(await confirmBox("Switch real uploads ON? Planned posts will really be sent to YouTube / TikTok / Instagram."))) $("#realOn").checked = false;
    try { await put({ social_autopilot: $("#apOn").checked, social_autopilot_min: Number($("#apMin").value), social_evergreen: $("#egOn").checked,
      social_evergreen_days: Number($("#egDays").value), social_late_hours: Number($("#lateH").value), social_real_uploads: $("#realOn").checked }); markSaved(); loadSocial(); }
    catch (e) { toast(e.message, true); }
  };
  if ($("#boostOn")) $("#boostOn").onchange = async () => { await put({ social_boost: $("#boostOn").checked }).catch((e) => toast(e.message, true)); markSaved(); };
  if ($("#useHours")) $("#useHours").onclick = async () => { for (const a of SH.accounts) await api(`/api/social/accounts/${a.id}/slots`, { method: "PUT", body: { slots: d.best_hours, daily_limit: a.daily_limit } }).catch(() => {}); toast("Slots updated to your best times."); loadSocial(); };
  $("#stRefresh").onclick = async () => { try { const r = await api("/api/social/stats/refresh", { method: "POST", body: {} }); toast(`${r.updated} post(s) updated.`); loadSocial(); } catch (e) { toast(e.message, true); } };
}

// ---------- Home ----------
function setAdv(open) {
  $("#navAdv").classList.toggle("hidden", !open);
  $("#navAdvToggle").setAttribute("aria-expanded", String(open));
  $("#navAdvToggle").textContent = open ? "Advanced ▾" : "Advanced ▸";
}
$("#navAdvToggle").onclick = () => setAdv($("#navAdv").classList.contains("hidden"));
const plural = (n, one, many) => `${n} ${n === 1 ? one : (many || one + "s")}`;
const listNames = (a) => a.length <= 1 ? (a[0] || "") : a.slice(0, -1).join(", ") + " and " + a[a.length - 1];
function setCount(el, n) { el.textContent = n; el.classList.toggle("hidden", !n); }
let homeSeen = null;
async function loadHome(first) {
  let d;
  try { d = await api("/api/home"); } catch (err) {
    if (first) { $("#homeLoading").classList.remove("hidden"); $("#homeLoading").innerHTML = `<p class="err">Could not load the Command Center: ${esc(err.message)}</p><p class="muted">Check that the studio window is still open, then press Try again.</p><button class="btn primary" type="button" id="homeRetry">Try again</button>`; $("#homeRetry").onclick = () => loadHome(true); }
    if (typeof ccOffline === "function") ccOffline();
    return;
  }
  $("#homeLoading").classList.add("hidden"); $("#homeBody").classList.remove("hidden");
  const parts = [];
  if (!d.streamers) parts.push("You have not added any streamers yet.");
  else if (d.auto_live || d.auto_past) parts.push(`Watching ${plural(d.allowed, "streamer")}.`);
  else parts.push(`${plural(d.streamers, "streamer")} added. Automatic clipping is off.`);
  if (d.recording.length) parts.push(`Recording ${listNames(d.recording)}.`);
  else if (d.streamers) parts.push("Nobody is being recorded right now.");
  if (homeSeen != null && d.needs_review > homeSeen) {           // a new clip just arrived
    toast(d.needs_review - homeSeen === 1 ? "A new clip is ready for review!" : `${d.needs_review - homeSeen} new clips are ready for review!`);
    const nc = $("#navReviewCount"); nc.classList.remove("bump"); void nc.offsetWidth; nc.classList.add("bump");
    if (soundOn()) chime();
  }
  homeSeen = d.needs_review;
  if (d.live_not_recording.length) parts.push(`${listNames(d.live_not_recording)} ${d.live_not_recording.length === 1 ? "is" : "are"} live but not recorded.`);
  parts.push(d.needs_review ? `${plural(d.needs_review, "clip needs", "clips need")} your review.` : "No clips are waiting for review.");
  $("#homeNow").innerHTML = (d.recording.length ? '<span class="rec">REC</span> ' : "") + esc(parts.join(" "));
  $("#homeWork").textContent = d.working_on ? `Working on: ${d.working_on}${d.working_progress ? " - " + d.working_progress : ""}${d.waiting ? ` (${d.waiting} more waiting)` : ""}`
    : `${plural(d.new_today, "new clip")} in the last 24 hours.`;
  if (d.load) {
    $("#homeLoad").textContent = d.load.text;
    $("#homeLoad").className = "loadline " + d.load.level;
    $("#homeLoad").title = `Free memory ${d.load.free_gb} GB${d.load.cpu != null ? `, processor ${d.load.cpu}% (last minute)` : ""}`;
  }
  $("#homeReviewSub").textContent = d.needs_review ? `${plural(d.needs_review, "clip")} waiting` : "Nothing waiting right now";
  setCount($("#navReviewCount"), d.needs_review);
  $("#homeAttention").innerHTML = d.attention.length ? d.attention.map((a, i) => `<div class="attn ${a.level}">
      <span class="attnicon" aria-hidden="true">${a.level === "red" ? "!" : "i"}</span><span class="attntext">${esc(a.text)}</span>
      <button class="btn small ${i === 0 ? "primary" : ""}" type="button" data-i="${i}">${esc(a.fix.label)}</button></div>`).join("")
    : '<p class="okline">All good. Nothing needs you right now.</p>';
  $$("#homeAttention [data-i]").forEach((b) => (b.onclick = () => homeFix(d.attention[+b.dataset.i].fix, b)));
  const onoff = (on) => on ? '<span class="pill on">ON</span>' : '<span class="pill">OFF</span>';
  $("#homeAuto").innerHTML = `
    <div class="autorow">${onoff(d.auto_live)}<div><b>Live clipping</b><p class="muted small">Records streamers while they are live and cuts a clip when chat gets excited.</p></div><button class="btn small" type="button" data-fix="live">Open</button></div>
    <div class="autorow">${onoff(d.auto_past)}<div><b>Past streams</b><p class="muted small">After a stream ends, finds the best moments in it (a past stream is also called a VOD).</p></div><button class="btn small" type="button" data-fix="autovod">Open</button></div>`;
  $$("#homeAuto [data-fix]").forEach((b) => (b.onclick = () => go(b.dataset.fix)));
  if (typeof ccFromHome === "function") ccFromHome(d);
}
async function homeFix(f, btn) {
  if (f.action === "rerender") {
    const n = f.clip_ids.length;
    if (!(await confirmBox(`Re-render ${n === 1 ? "this clip" : `these ${n} clips`}? Each one gets a new copy with captions. The old files are kept. They run one at a time in the background (about 3-4 minutes each).`))) return;
    btn.disabled = true; btn.textContent = "Adding...";
    try {
      const r = await api("/api/home/rerender", { method: "POST", body: { clip_ids: f.clip_ids } });
      toast(r.queued ? `${r.queued} re-render(s) added to the queue.${r.skipped ? ` ${r.skipped} were already waiting.` : ""}` : "They are already in the queue.");
      pollJobs();
    } catch (err) { toast(`Could not add the re-renders: ${err.message}. Try again in a minute.`, true); btn.disabled = false; btn.textContent = f.label; }
    return;
  }
  go(f.page);
}
$$(".bigbtn").forEach((b) => (b.onclick = () => {
  const a = b.dataset.act;
  if (a === "review") go("review");
  if (a === "clipone" || a === "addstreamer") openLinkBox();
}));

// ---------- Ready to post ----------
async function loadPosting() {
  try {
    const d = await api("/api/clips");
    const n = (d.clips || []).filter((c) => (c.approved_post || c.review === "reviewed") && !c.merged_into).length;
    $("#postCount").textContent = n ? `${plural(n, "clip")} in your posting line.` : "Your posting line is empty. Press \"Post it\" on a clip in Review.";
  } catch (err) { $("#postCount").textContent = `Could not count the clips in your posting line (${err.message}). Try opening this page again.`; }
}
$("#postOpenLib").onclick = () => { go("library"); setTimeout(() => document.querySelector(".chip[data-f=line]").click(), 50); };
$("#postSheet").onclick = () => $("#sheetBtn").click();
$("#postPaste").onclick = () => $("#pasteBtn").click();

// ---------- streamers ----------
let editing = false;
async function loadStreamers(force) {
  // don't redraw while you type, or over a form with unsaved changes (incl. a half-filled Add form)
  if (force !== true && (editing || adding || document.querySelector(".scard[data-dirty]"))) return;
  const d = await api("/api/streamers").catch((e) => toast(e.message, true));
  if (!d) return;
  $("#checkLive").disabled = d.checking;
  $("#checkLive").textContent = d.checking ? "Checking..." : "Who is live?";
  $("#liveInfo").textContent = "Live status is checked one streamer at a time, so it can take a minute.";
  lastStreamers = d;
  const q = ($("#sSearch")?.value || "").trim().toLowerCase(), sort = $("#sSort")?.value || "slot";
  const match = (s) => !q || [s.username, s.display_name, s.note].some((v) => (v || "").toLowerCase().includes(q));
  const sorters = { name: (a, b) => (a.display_name || a.username).localeCompare(b.display_name || b.username),
    live: (a, b) => ((b.live || {}).state === "LIVE") - ((a.live || {}).state === "LIVE"), perm: (a, b) => b.permission - a.permission, slot: (a, b) => a.slot - b.slot };
  const all = d.streamers.slice().sort(sorters[sort] || sorters.slot);
  const active = all.filter((s) => !s.archived && match(s)), arch = all.filter((s) => s.archived && match(s));
  $("#streamerCount").textContent = `${active.length} active${arch.length ? `, ${arch.length} archived` : ""}`;
  $("#streamerGrid").innerHTML = (adding ? streamerForm({}, d) : "") + active.map((s) => streamerForm(s, d)).join("")
    + (!active.length && !adding ? '<div class="empty">' + emptyArt("people") + '<p><b>No streamers yet.</b></p><p class="muted">Type a streamer\'s name or paste a link in the box above. That is all it takes.</p></div>' : "");
  $$("#streamerGrid .card").forEach((el, i) => el.style.setProperty("--i", Math.min(i, 12)));
  $("#archivedGrid").innerHTML = arch.map((s) => streamerForm(s, d)).join("");
  $("#archivedBox").classList.toggle("hidden", !arch.length);
  $("#removedList").innerHTML = (d.removed || []).length ? "Removed earlier (rows with notes saved in the database; clips kept): "
    + d.removed.map((r) => `${esc(r.username)} (${new Date(r.removed * 1000).toLocaleDateString()})`).join(", ") : "";
  renderFacecamResults(d.streamers.filter((s) => !s.archived && (s.platform || "twitch") === "twitch"));
  $$(".scard").forEach((f) => {
    f.addEventListener("focusin", () => (editing = true));
    f.addEventListener("focusout", () => setTimeout(() => (editing = !!document.activeElement.closest(".scard")), 0));
    f.addEventListener("submit", saveStreamer);
    f.addEventListener("input", () => (f.dataset.dirty = "1"));
    f.addEventListener("change", () => (f.dataset.dirty = "1"));
    if (f.platform) f.platform.addEventListener("change", () => platformHints(f));
  });
}
let adding = false, lastStreamers = null;
const opt = (obj, cur) => Object.entries(obj || {}).map(([k, v]) => `<option value="${k}" ${String(cur) === String(k) ? "selected" : ""}>${esc(v)}</option>`).join("");
function streamerForm(s, d) {
  const isNew = !s.slot, plat = s.platform || "twitch", tw = plat === "twitch";
  const l = s.live, st = l ? l.state : "";
  const badge = isNew ? '<span class="badge">NEW</span>' : s.archived ? '<span class="badge">ARCHIVED</span>'
    : !tw ? '<span class="badge">YOUTUBE</span>'
    : l && l.checking ? '<span class="badge">CHECKING...</span>'
    : st === "LIVE" ? '<span class="badge live">LIVE</span>' : st === "OFFLINE" ? '<span class="badge off">OFFLINE</span>' : '<span class="badge">N/A</span>';
  const detail = isNew || !tw || !l ? "" : `${esc(l.detail || "")}${l.category ? " · " + esc(l.category) : ""}${l.checked ? ` <span class="muted small">(checked ${ago(l.checked)})</span>` : ""}`;
  const input = isNew ? "" : tw ? s.username : (s.source || s.username);
  const langs = Object.fromEntries(Object.entries(d.languages || {}).map(([k, v]) =>
    [k, v + (k !== "off" && !(d.caption_models || []).includes(k) ? " (no caption model yet)" : "")]));
  const chans = Object.fromEntries([["", "None (automatic)"], ...(d.channels || []).map((c) => [c.id, c.name])]);
  const showFace = !isNew && !s.archived && tw && s.username;
  return `<form class="card scard ${s.permission ? "perm" : ""} ${s.archived ? "archived" : ""}" data-slot="${isNew ? "new" : s.slot}">
    <div class="top"><span class="slot"><b>${esc(s.display_name || s.username || "New streamer")}</b>${isNew ? "" : ` · #${s.slot}`}</span>${s.recording_now ? '<span class="rec" title="Recording right now">REC</span>' : badge}</div>
    <div class="row tight"><label>Platform <select name="platform">${opt(d.platforms, plat)}</select></label>
      <label class="grow">Display name <input name="display_name" maxlength="60" value="${esc(s.display_name || "")}" placeholder="optional, e.g. Carry"></label></div>
    <label><span class="lbl-in">${tw ? "Twitch username or link" : "YouTube @handle, channel link, or live/video link"}</span>
      <input name="input" value="${esc(input)}" placeholder="${tw ? "e.g. xqc or https://www.twitch.tv/xqc" : "e.g. @creatorname or https://www.youtube.com/@creatorname"}"></label>
    <p class="warn-text small yt-note ${tw ? "hidden" : ""}">YouTube's terms limit downloading videos without permission. Only add creators who gave you permission, and keep proof in the note. Live recording and video clipping for YouTube come in the next stage; for now the creator is saved only.</p>
    <div class="detail small">${detail}</div>
    <label class="check"><input type="checkbox" name="permission" ${s.permission ? "checked" : ""}> Permission confirmed <span class="muted small">(nothing is clipped until ticked)</span></label>
    <div class="row tight"><label class="grow">Language they speak <select name="language">${opt(langs, s.language || "en")}</select></label>
      <label class="grow">What they stream <select name="content_type">${opt(d.content_types, s.content_type || "gaming")}</select></label></div>
    <details class="how sdetails"><summary>More options (captions, quality, layout, channel)</summary>
    <div class="row tight"><label class="grow" title="For Hindi, Telugu and other non-English speech">Caption output <select name="caption_output">${opt(d.caption_outputs, s.caption_output || "original")}</select></label>
      <label class="grow">Speech model <select name="caption_model">${opt(d.caption_model_choices, s.caption_model || "")}</select></label></div>
    ${tw ? `<label>Recording quality cap <select name="quality_cap">${opt(d.quality_caps, s.quality_cap || "")}</select></label>` : ""}
    <label title="Used when a clip has no clear signal for a special layout. A clip's own signals (reaction, crash, wide action...) still override it.">Default layout <select name="layout_default">${opt(d.layout_choices || { "": "Auto" }, s.layout_default || "")}</select></label>
    <label>Default channel (used when no channel is clearly ahead) <select name="default_channel">${opt(chans, s.default_channel ?? "")}</select></label>
    </details>
    ${showFace ? `<div class="facerow"><span class="${s.facecam_flag ? "err" : s.facecam ? "ok-text" : "warn-text"}">${s.facecam_flag ? "Camera box needs a check (not used until you look)" : s.facecam ? ((s.facecam_source || "").startsWith("auto") ? "Camera box found automatically" : "Camera box saved") : "No camera box yet: clips show the whole picture"}</span>
      <button type="button" class="btn small facebtn" ${s.permission ? 'title="Show where the streamer\x27s webcam is in the picture"' : 'disabled title="Tick Permission confirmed first"'}>Facecam box</button>
      <button type="button" class="btn small fcauto" ${s.permission ? "" : "disabled"} title="${s.has_recording ? "Find the camera in this streamer's recordings" : "No recording yet: uses 25 s of the live stream"}">Auto-detect</button></div>` : ""}
    <label>Note: proof of permission (who, when, where) <textarea name="note" maxlength="500">${esc(s.note || "")}</textarea></label>
    <div class="row end"><span class="msg small"></span>
      ${isNew ? '<button type="button" class="btn small ghost scancel">Cancel</button><button class="btn small primary">Add</button>'
        : `<button type="button" class="btn small sarchive">${s.archived ? "Bring back" : "Archive"}</button>
           <button type="button" class="btn small danger sremove">Remove</button><button class="btn small primary">Save</button>`}</div>
  </form>`;
}
function platformHints(f) {
  const tw = f.platform.value === "twitch";
  f.querySelector(".lbl-in").textContent = tw ? "Twitch username or link" : "YouTube @handle, channel link, or live/video link";
  f.input.placeholder = tw ? "e.g. xqc or https://www.twitch.tv/xqc" : "e.g. @creatorname or https://www.youtube.com/@creatorname";
  f.querySelector(".yt-note").classList.toggle("hidden", tw);
}
function streamerBody(f) {
  return { platform: f.platform.value, input: f.input.value, display_name: f.display_name.value, language: f.language.value,
    content_type: f.content_type.value, default_channel: f.default_channel.value, permission: f.permission.checked, note: f.note.value,
    caption_output: f.caption_output.value, caption_model: f.caption_model.value, quality_cap: f.quality_cap ? f.quality_cap.value : "",
    layout_default: f.layout_default ? f.layout_default.value : "" };
}
async function saveStreamer(e) {
  e.preventDefault();
  const f = e.target, msg = f.querySelector(".msg"), isNew = f.dataset.slot === "new";
  try {
    if (isNew) await api("/api/streamers", { method: "POST", body: streamerBody(f) });
    else await api(`/api/streamers/${f.dataset.slot}`, { method: "PUT", body: streamerBody(f) });
    if (isNew) adding = false;
    editing = false; toast(isNew ? "Added." : "Saved."); loadStreamers(true);
  } catch (err) { msg.className = "err small"; msg.textContent = err.message; }
}
$("#addStreamer").onclick = () => { adding = true; editing = false; loadStreamers(true).then(() => { const f = $('.scard[data-slot="new"]'); if (f) { f.scrollIntoView({ block: "center" }); f.input.focus(); } }); };
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".scancel, .sarchive, .sremove");
  if (!b) return;
  const f = b.closest(".scard"), slot = f.dataset.slot;
  if (b.classList.contains("scancel")) { adding = false; editing = false; loadStreamers(true); return; }
  const s = (lastStreamers?.streamers || []).find((x) => String(x.slot) === slot) || {};
  const who = s.display_name || s.username || "this streamer";
  const rec = s.recording_now ? " Their live recording is stopped first (the recording so far is kept)." : "";
  try {
    if (b.classList.contains("sarchive")) {
      const on = !s.archived;
      if (on && !(await confirmBox(`Archive ${who}? Nothing new is recorded or clipped for them until you bring them back.${rec} Their recordings, clips and note are kept.`))) return;
      const d = await api(`/api/streamers/${slot}/archive`, { method: "POST", body: { on } });
      toast((on ? "Archived." : "Brought back. Permission is still as it was.") + (d.note ? " " + d.note : ""));
    } else {
      if (!(await confirmBox(`Remove ${who} from the list?${rec} Their recordings and clips are NOT deleted: they stay in the Library under "${s.username}". The row and permission note are kept in the database as proof. (Tip: Archive keeps them on this page instead.)`))) return;
      const d = await api(`/api/streamers/${slot}`, { method: "DELETE" });
      toast(`Removed. ${d.clips_kept} clip(s) kept in the Library.` + (d.note ? " " + d.note : ""));
    }
    editing = false; loadStreamers(true);
  } catch (err) { toast(err.message, true); }
});
function renderFacecamResults(list) {
  const rows = list.filter((s) => s.username);
  if (!rows.length) { $("#fcResults").innerHTML = '<p class="muted small">No Twitch streamers.</p>'; return; }
  $("#fcResults").innerHTML = `<table><thead><tr><th>Streamer</th><th>Result</th><th>Why</th><th>Frame</th></tr></thead><tbody>${rows.map((s) => {
    const a = s.facecam_auto;
    const res = s.facecam_flag ? '<span class="tag live">FLAGGED</span>' : s.facecam ? `<span class="tag done">${(s.facecam_source || "").startsWith("auto") ? "AUTO BOX" : "BOX (manual)"}</span>`
      : a ? '<span class="tag review">NEEDS MANUAL BOX</span>' : '<span class="tag">NOT CHECKED</span>';
    const why = s.facecam_flag || (a ? `${a.reason} (${a.source}; ${a.seconds} s)` : (s.has_recording ? "Not run yet." : "No recording on this PC yet: use Auto-detect while they are live, or draw the box."));
    return `<tr data-slot="${s.slot}"><td>${esc(s.username)}</td><td>${res}</td><td class="small">${esc(why)}</td>
      <td>${a ? `<a href="/api/facecam/${s.slot}/auto.jpg?v=${Math.round(a.when)}" target="_blank" class="small">view frame</a>` : ""}</td></tr>`;
  }).join("")}</tbody></table>`;
}
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".fcauto");
  if (!b) return;
  const card = b.closest(".scard"), slot = card.dataset.slot;
  const s = (await api("/api/streamers")).streamers.find((x) => String(x.slot) === slot);
  try {
    await api(`/api/facecam/${slot}/auto`, { method: "POST", body: { source: s && s.has_recording ? "recording" : "live" } });
    toast("Auto-detect added to the queue (about 40 s)."); pollJobs();
  } catch (err) { toast(err.message, true); }
});
$("#fcAutoAll").onclick = async () => {
  try {
    const d = await api("/api/facecam/auto_all", { method: "POST", body: {} });
    toast(`Queued: ${d.queued.join(", ") || "none"}.` + (d.skipped.length ? ` No recording yet: ${d.skipped.join(", ")}.` : "")); pollJobs();
  } catch (err) { toast(err.message, true); }
};
$("#fcReset").onclick = async () => {
  if (!(await confirmBox("Clear ALL saved facecam boxes? They are copied to a backup table first. Clips use the Blurred layout until new boxes are saved."))) return;
  try { const d = await api("/api/facecam/reset_all", { method: "POST", body: {} }); toast(`Cleared: ${d.cleared.join(", ") || "none"}.`); editing = false; loadStreamers(); }
  catch (err) { toast(err.message, true); }
};
$("#checkLive").onclick = async () => { await api("/api/streamers/check", { method: "POST" }).catch((e) => toast(e.message, true)); editing = false; loadStreamers(); };

// ---------- clip a VOD ----------
async function loadVodPage() {
  const [s, d, ss] = await Promise.all([api("/api/streamers"), api("/api/defaults"), api("/api/sessions")]).catch((e) => { toast(e.message, true); return []; });
  if (!s) return;
  const prev = $("#vodStreamer").value;
  $("#vodStreamer").innerHTML = s.streamers.filter((x) => x.username && !x.archived && (x.platform || "twitch") === "twitch").map((x) =>
    `<option value="${x.slot}" ${x.permission ? "" : "disabled"}>${esc(x.username)}${x.permission ? "" : " (permission not confirmed)"}</option>`).join("")
    || '<option value="">No streamers - add one on the Streamers page</option>';
  if (prev && [...$("#vodStreamer").options].some((o) => o.value === prev && !o.disabled)) $("#vodStreamer").value = prev;
  else { const first = [...$("#vodStreamer").options].find((o) => !o.disabled); if (first) $("#vodStreamer").value = first.value; }
  for (const [id, k] of [["#sTop", "top"], ["#sBefore", "before"], ["#sAfter", "after"], ["#sGap", "gap"]]) if (!$(id).value) $(id).value = d.settings[k];
  const pv = $("#vidStreamer").value;
  $("#vidStreamer").innerHTML = '<option value="">Pick a creator</option>' + s.streamers.filter((x) => x.username && !x.archived).map((x) =>
    `<option value="${esc(x.username)}" ${x.permission ? "" : "disabled"}>${esc(x.display_name || x.username)} (${esc(x.platform || "twitch")})${x.permission ? "" : " - permission not confirmed"}</option>`).join("");
  $("#vidStreamer").value = pv && [...$("#vidStreamer").options].some((o) => o.value === pv && !o.disabled) ? pv : "";
  vidKindUi();
  window._sessions = ss.sessions;
  $("#sessionPick").innerHTML = ss.sessions.map((x) => `<option value="${x.id}">${esc(x.streamer)} · VOD ${esc(x.vod)} · ${new Date(x.created * 1000).toLocaleString()}</option>`).join("") || '<option value="">none yet</option>';
  if (currentSession && ss.sessions.some((x) => x.id === currentSession)) $("#sessionPick").value = currentSession;
  showSession(Number($("#sessionPick").value) || null);
  renderVodJob();
}
const VID_SRC = {
  file: ["Video file on this PC (full path)", "C:\\Videos\\creator.mp4"],
  youtube: ["YouTube video link", "https://www.youtube.com/watch?v=..."],
  ytlive: ["YouTube live link", "https://www.youtube.com/live/..."],
};
function vidKindUi() {
  const k = $("#vidKind").value, [label, ph] = VID_SRC[k] || VID_SRC.file;
  $("#vidSrcLabel").textContent = label; $("#vidSource").placeholder = ph;
  $("#vidMinBox").classList.toggle("hidden", k !== "ytlive");     // only a live stream needs "how long"
}
$("#vidKind").onchange = () => { vidKindUi(); vidSuggest(); };
$("#vidWhy").onclick = () => { const t = $("#vidWhyText"); t.classList.toggle("hidden"); $("#vidWhy").setAttribute("aria-expanded", String(!t.classList.contains("hidden"))); };
async function vidSuggest() {
  const src = $("#vidSource").value.trim(), out = $("#vidSuggest");
  out.innerHTML = "";
  if (!src) return;
  const d = await api(`/api/video/suggest?source=${encodeURIComponent(src)}`).catch(() => null);
  if (!d || !d.streamer || $("#vidSource").value.trim() !== src) return;
  const sel = $("#vidStreamer"), opt = [...sel.options].find((o) => o.value === d.streamer && !o.disabled);
  if (!opt) return;
  if (!sel.value) { sel.value = d.streamer; out.textContent = `Picked ${opt.textContent} (${d.why}). Change it if that is wrong.`; return; }
  if (sel.value === d.streamer) return;
  out.innerHTML = `Maybe ${esc(opt.textContent)}? (${esc(d.why)}) <button class="linkbtn" type="button" id="vidUseSug">Use</button>`;
  $("#vidUseSug").onclick = () => { sel.value = d.streamer; out.textContent = ""; };
}
$("#vidSource").addEventListener("input", () => { clearTimeout(timers.vidsug); timers.vidsug = setTimeout(vidSuggest, 450); });
$("#vidGo").onclick = async () => {
  const m = $("#vidMsg");
  if (!$("#vidStreamer").value) { m.className = "msg err"; m.textContent = "Pick a creator first (only creators who gave you permission)."; return; }
  try {
    const d = await api("/api/video", { method: "POST", body: { streamer: $("#vidStreamer").value, kind: $("#vidKind").value,
      source: $("#vidSource").value, top: $("#vidTop").value, minutes: $("#vidMin").value } });
    m.className = "msg ok"; m.textContent = "Added to the queue. Clips appear in the Library as Needs review."; pollJobs();
  } catch (err) { m.className = "msg err"; m.textContent = err.message; }
};
$("#sessionPick").onchange = () => showSession(Number($("#sessionPick").value) || null);

function showSession(id) {
  currentSession = id;
  const s = (window._sessions || []).find((x) => x.id === id);
  $("#cutTopBtn").disabled = !s;
  if (!s) { $("#sessionInfo").textContent = ""; $("#moments").innerHTML = '<p class="muted">No moments yet. Paste a VOD link above and press Find moments.</p>'; return; }
  const i = s.info || {};
  $("#sessionInfo").innerHTML = `<b>${esc(i.display_name || s.streamer)}</b> · ${esc(s.title || "untitled")} · ${i.messages != null ? i.messages.toLocaleString() + " chat messages" : "messages N/A"} · length ${esc(i.length || "N/A")} · found with top ${s.settings.top}, gap ${s.settings.gap}s`;
  const byScore = [...s.moments].sort((a, b) => b.score - a.score).map((m) => m.t);
  $("#moments").innerHTML = s.moments.length ? `<table><thead><tr><th>Rank</th><th>Time</th><th>Messages (10 s)</th><th>Score</th><th>Clip (with settings above)</th><th></th></tr></thead><tbody>${
    s.moments.map((m) => `<tr><td>#${byScore.indexOf(m.t) + 1}</td><td><b>${hms(m.t)}</b></td><td>${m.msgs}</td><td>${m.score}x normal</td>
      <td class="muted cliprange" data-t="${m.t}"></td><td><button class="btn small primary cut1" data-t="${m.t}">Cut clip</button></td></tr>`).join("")}</tbody></table>`
    : '<p class="muted">No clear chat spikes were found in this VOD.</p>';
  $$(".cut1").forEach((b) => (b.onclick = () => cutOne(Number(b.dataset.t))));
  updateRanges();
}
function updateRanges() {
  const b = Number($("#sBefore").value) || 0, a = Number($("#sAfter").value) || 0;
  $$(".cliprange").forEach((td) => { const t = Number(td.dataset.t); td.textContent = `${hms(t - b)} to ${hms(t + a)} (${Math.min(t, b) + a}s)`; });
}
["#sBefore", "#sAfter"].forEach((id) => $(id).addEventListener("input", updateRanges));

const vodSettings = () => ({ top: $("#sTop").value, before: $("#sBefore").value, after: $("#sAfter").value, gap: $("#sGap").value, hook: $("#sHook").value });

async function startFind(confirm = false) {
  $("#vodErr").textContent = "";
  try {
    const d = await api("/api/find", { method: "POST", body: { slot: $("#vodStreamer").value, vod: $("#vodLink").value, settings: vodSettings(), confirm } });
    watchJob = d.job_id; toast("Added to the queue."); pollJobs();
  } catch (err) { $("#vodErr").textContent = err.message; }
}
$("#findBtn").onclick = () => startFind(false);

async function cutOne(t) {
  try {
    const d = await api("/api/cut_one", { method: "POST", body: { session_id: currentSession, t, settings: vodSettings() } });
    watchJob = d.job_id; toast(`Clip at ${hms(t)} added to the queue.`); pollJobs();
  } catch (err) { toast(err.message, true); }
}
$("#cutTopBtn").onclick = async () => {
  try {
    const d = await api("/api/cut_top", { method: "POST", body: { session_id: currentSession, settings: vodSettings() } });
    watchJob = d.job_id; toast("Cut top N added to the queue."); pollJobs();
  } catch (err) { toast(err.message, true); }
};

function renderVodJob() {
  const box = $("#vodJob"), j = lastJobs.find((x) => x.id === watchJob);
  if (!j) { box.classList.add("hidden"); return; }
  box.classList.remove("hidden");
  box.className = `card jobbox ${j.status}`;
  const words = { queued: "Waiting in the queue...", running: "Working...", done: "Done", failed: "Something went wrong", cancelled: "Cancelled", needs_ok: "Please check" };
  box.innerHTML = `<div class="row between"><h2>${esc(j.title)}</h2><span class="badge">${esc(words[j.status] || j.status)}</span></div>
    ${j.status === "running" ? `<div class="bar"><span></span></div><p class="small">${esc(j.progress || "")}</p>` : ""}
    ${j.message ? `<p class="${j.status === "failed" ? "err" : ""}">${esc(j.message)}</p>` : ""}
    <div class="row end">
      ${j.status === "needs_ok" ? '<button class="btn primary" id="contBtn">Continue anyway</button>' : ""}
      ${j.status === "done" && j.result && j.result.clips ? '<button class="btn" id="toLib">Open Clip Library</button>' : ""}
      ${["queued", "running"].includes(j.status) ? `<button class="btn ghost" id="jobCancel">Cancel</button>` : ""}
    </div>
    ${j.log ? `<details><summary>Technical details</summary><pre>${esc(j.log)}</pre></details>` : ""}`;
  const c = $("#contBtn"); if (c) c.onclick = () => startFind(true);
  const l = $("#toLib"); if (l) l.onclick = () => go("library");
  const x = $("#jobCancel"); if (x) x.onclick = () => cancelJob(j.id);
}

// ---------- clip old content ----------
let oldPaused = false;
function oldTicked() { return $$("#oldList input:checked").map((x) => x.value); }
async function loadOld(full) {
  const d = await api("/api/old").catch(() => null);
  if (!d) return;
  if (full || !$("#oldList").children.length) {
    $("#oldList").innerHTML = d.streamers.length ? d.streamers.map((s) => `<label class="check small" title="${s.permission ? "" : "Permission not confirmed: tick it on the Streamers page first"}">
      <input type="checkbox" value="${esc(s.username)}" ${s.ticked ? "checked" : ""} ${s.permission ? "" : "disabled"}> ${esc(s.display)}
      <span class="muted">${s.platform === "youtube" ? "YouTube" : "Twitch"}${s.permission ? "" : ", no permission"}</span></label>`).join("")
      : '<p class="muted">No streamers yet. Press "+ Add streamer".</p>';
  }
  oldPaused = d.paused;
  $("#oldPause").textContent = d.paused ? "Resume" : "Pause";
  const c = d.counts || {};
  $("#oldProgress").textContent = d.total ? `${d.done} of ${d.total} done · ${d.made} clip(s) made · ${c.not_made || 0} not made · ${c.skipped || 0} skipped · ${c.failed || 0} failed${d.paused ? " · PAUSED" : ""}` : "Nothing started yet.";
  $("#oldMsg").textContent = d.message || "";
  $("#oldNotes").innerHTML = (d.notes || []).map((n) => `<div>${esc(n)}</div>`).join("");
  const word = { queued: "waiting", running: "working", made: "made", not_made: "not made", skipped: "skipped", failed: "failed", cancelled: "cancelled" };
  $("#oldItems").innerHTML = d.items.length ? `<ul>${d.items.map((i) => `<li><b>${esc(word[i.status] || i.status)}</b> ${esc(i.title)}${i.score != null ? ` · score ${Math.round(i.score)}` : ""}${i.reason ? ` <span class="muted">(${esc(i.reason)})</span>` : ""}</li>`).join("")}</ul><p class="muted">Last 60 items shown.</p>` : '<p class="muted">None.</p>';
  $("#oldNmSum").textContent = `Not made (score under ${d.min_score}): ${d.not_made.length}`;
  $("#oldNm").innerHTML = d.not_made.length ? `<ul>${d.not_made.map((i) => `<li><b>${i.score != null ? Math.round(i.score) : "N/A"}</b> ${esc(i.title)} <span class="muted">${esc(i.reason || "")}</span></li>`).join("")}</ul>` : '<p class="muted">Nothing yet.</p>';
}
document.addEventListener("change", (ev) => {
  if (!ev.target.closest("#oldList")) return;
  api("/api/old/select", { method: "POST", body: { selected: oldTicked() } }).catch((e) => toast(e.message, true));
});
$("#oldAll").onclick = () => { $$("#oldList input:not(:disabled)").forEach((x) => (x.checked = true)); api("/api/old/select", { method: "POST", body: { selected: oldTicked() } }); };
$("#oldNone").onclick = () => { $$("#oldList input").forEach((x) => (x.checked = false)); api("/api/old/select", { method: "POST", body: { selected: [] } }); };
$("#oldAdd").onclick = () => { go("streamers"); setTimeout(() => $("#addStreamer").click(), 300); };
$("#oldStart").onclick = async () => {
  try {
    const d = await api("/api/old/start", { method: "POST", body: { selected: oldTicked(), links: $("#oldLinks").value, recordings: $("#oldRec").checked, vods: $("#oldVods").checked } });
    toast(d.notes[0] || "Started."); $("#oldLinks").value = ""; loadOld(false); pollJobs();
  } catch (e) { toast(e.message, true); }
};
$("#oldPause").onclick = async () => {
  await api("/api/old/pause", { method: "POST", body: { paused: !oldPaused } }).catch((e) => toast(e.message, true));
  toast(oldPaused ? "Resumed." : "Paused: the clip being made now finishes, then it waits."); loadOld(false);
};

// ---------- queue polling ----------
let lastEditKey = "", lastRev = null;
async function pollJobs() {
  clearTimeout(timers.jobs);
  if (!CSRF) return;
  try {
    const d = await api("/api/jobs");
    const before = lastJobs.find((x) => x.id === watchJob);
    lastJobs = d.jobs;
    const run = d.jobs.find((x) => x.id === d.current);
    $("#qdot").className = "qdot" + (run ? " run" : "");
    $("#queuebar").classList.toggle("busy", !!run);
    const L = d.lanes || {};
    const lanes = (L.heavy_running || L.heavy_waiting || L.light_running || L.light_waiting)
      ? ` · Heavy: ${L.heavy_running || 0} running, ${L.heavy_waiting || 0} waiting · Light: ${L.light_running || 0} running, ${L.light_waiting || 0} waiting` : "";
    $("#qtext").textContent = (run ? `Working on: ${run.title} - ${run.progress || "starting"}` : d.waiting ? "Waiting to start..." : "Nothing running right now") + lanes;
    $("#qcancel").classList.toggle("hidden", !run);
    $("#qcancel").onclick = run ? () => cancelJob(run.id) : null;
    const now = d.jobs.find((x) => x.id === watchJob);
    const eKey = d.jobs.filter((x) => x.kind === "edit_save" && ["queued", "running"].includes(x.status)).map((x) => `${x.id}:${x.status}:${editPct(x)}`).join(",");
    let libDue = false;
    if (eKey !== lastEditKey) { const had = lastEditKey; lastEditKey = eKey; if (had || eKey) libDue = true; }   // editor Save ring on the card
    if (d.rev != null && d.rev !== lastRev) { if (lastRev !== null) libDue = true; lastRev = d.rev; }   // something changed anywhere
    if (page === "library") { if (libDue) refreshLibraryLive(); else if (libPending) renderLibrary(); }
    else if (libDue || ed.otherDue) livePageRefresh(libDue);                  // Review, Social hub, Ready to post, editor
    if (page === "vod") renderVodJob();
    if (before && now && before.status !== now.status && now.status === "done") {
      if (now.result.session_id) { currentSession = now.result.session_id; if (page === "vod") loadVodPage(); }
      toast(now.message);
    }
    timers.jobs = setTimeout(pollJobs, run || d.waiting ? 1500 : 5000);
  } catch { timers.jobs = setTimeout(pollJobs, 5000); }
}
async function cancelJob(id) {
  if (!(await confirmBox("Cancel this job? A half-made clip will be removed."))) return;
  await api(`/api/jobs/${id}/cancel`, { method: "POST" }).then(() => toast("Cancelled.")).catch((e) => toast(e.message, true));
  pollJobs();
}

// ---------- library ----------
let libClips = [], libChannels = [];
async function loadLibrary() {
  if (!favs.size) await loadFavs();
  if (!libClips.length) $("#libGrid").innerHTML = '<div class="skelcard tall"></div>'.repeat(6);
  const d = await api("/api/clips").catch((e) => toast(e.message, true));
  if (!d) return;
  libClips = d.clips; libChannels = d.channels || [];
  const sel = $("#libChannel"), keep = sel.value;
  sel.innerHTML = '<option value="all">All channels</option>' + libChannels.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("") + '<option value="unsorted">Unsorted</option>';
  sel.value = [...sel.options].some((o) => o.value === keep) ? keep : "all";
  renderLibrary();
}
function renderLibrary() {
  const only = $("#libOnlyReview").checked, chf = $("#libChannel").value, onlyAp = $("#libOnlyApproved").checked;
  const list = libClips.filter((c) => !c.merged_into && galleryMatch(c) && (!only || (c.review !== "reviewed" && c.review !== "rejected")) &&
    (!onlyAp || c.approved_post || c.review === "reviewed") &&
    (chf === "all" || (chf === "unsorted" ? !c.channel : String(c.channel) === chf)));
  if ($("#libSort").value === "score") {           // best post-worthy score first; not scored yet at the end
    list.sort((a, b) => (b.pw_score ?? -1) - (a.pw_score ?? -1) || b.id - a.id);
  }
  if (list.length) libGridUpdate(list);
  else { libHtml.clear(); $("#libGrid").innerHTML = `<div class="empty">${emptyArt(libFilter === "fav" ? "star" : "film")}<p>${libClips.length ? (libFilter === "fav" ? "No favourites yet. Press the ★ on a clip to keep it here." : onlyAp ? "No clips are ticked “Ready to post” yet." : "No clips need review right now.") : "No clips yet."}</p>
       <p class="muted">${libClips.length ? "Untick the filters above to see all clips." : "Add a streamer and turn on Live clipping, or clip a video yourself."}</p>
       ${libClips.length ? "" : '<button class="btn primary" type="button" data-go="vod">Clip a video</button>'}</div>`;
    $$("#libGrid [data-go]").forEach((b) => (b.onclick = () => go(b.dataset.go))); }
  pollCardThumbs();
}
// Live Library (2026-11-20): only cards whose content changed are rebuilt; the others stay as they are (an open
// "More details", a title being typed, the player). A card being used is updated as soon as it is free again.
let libHtml = new Map(), libPending = false;
function cardBusy(el) {
  const a = document.activeElement;
  return !!(a && el.contains(a) && ["INPUT", "TEXTAREA", "SELECT"].includes(a.tagName));
}
function libGridUpdate(list) {
  const grid = $("#libGrid"), html = list.map(clipCard);
  const old = new Map($$("#libGrid > .clip").map((el) => [el.dataset.id, el]));
  const fresh = !old.size, out = [];
  libPending = false;
  list.forEach((c, i) => {
    const id = String(c.id), h = html[i], el = old.get(id);
    if (el && libHtml.get(id) === h) { out.push(el); return; }
    if (el && cardBusy(el)) { libPending = true; out.push(el); return; }
    const t = document.createElement("template"); t.innerHTML = h.trim();
    const n = t.content.firstElementChild;
    if (el) {                                         // keep which boxes were open
      const was = $$("details", el).map((d) => d.open), now = $$("details", n);
      if (was.length === now.length) now.forEach((d, k) => (d.open = was[k]));
      n.classList.add("refreshed", "noanim");
    } else if (!fresh) n.classList.add("noanim");
    n.style.setProperty("--i", Math.min(i, 12));
    libHtml.set(id, h); wireCard(n); out.push(n);
    const pp = n.querySelector(".ppbox");
    if (pp && pp.open) loadPack(pp);
  });
  grid.replaceChildren(...out);
  for (const id of [...libHtml.keys()]) if (!list.some((c) => String(c.id) === id)) libHtml.delete(id);
}
function wireCard(card) {
  const ph = card.querySelector(".ph");
  card.querySelector(".play")?.addEventListener("click", (e) => {      // click = the real player, with sound
    e.stopPropagation(); stopHover(ph); openPlayer(ph.dataset.id, card.querySelector(".cardtitle")?.textContent || "");
  });
  const so = card.querySelector(".showorig");
  if (so) so.onchange = () => {
    ph.dataset.id = so.checked ? ph.dataset.orig : ph.dataset.cap;
    const lab = card.querySelector(".showing");
    if (lab) lab.textContent = so.checked ? "Showing: the original (no captions). Click the picture to play it." : "Showing: the version with captions.";
  };
  card.querySelector(".reveal")?.addEventListener("click", () => api(`/api/clips/${ph.dataset.id}/reveal`, { method: "POST" }).catch((e) => toast(e.message, true)));
  card.querySelector(".del")?.addEventListener("click", async () => {
    const id = ph.dataset.id;
    const which = ph.dataset.cap ? (id === ph.dataset.cap ? "the CAPTIONED copy shown here" : "the ORIGINAL (no captions) shown here") : "this clip";
    if (!(await confirmBox(`Delete ${which} and its info file from your disk?${ph.dataset.cap ? " The other version stays." : ""} This cannot be undone.`))) return;
    if ($("#plVideo").dataset.id === id) closePlayer();
    try { await api(`/api/clips/${id}`, { method: "DELETE" }); toast("Deleted."); loadLibrary(); }
    catch (err) { toast(err.message, true); }
  });
  card.querySelector(".metaform")?.addEventListener("submit", saveMeta);
  if (window.EmojiPicker) card.querySelectorAll('.metaform textarea[name="description"]').forEach((t) => EmojiPicker.attach(t));
  $$(".postit, .skipit", card).forEach((b) => (b.onclick = () => {
    const id = Number(card.dataset.id), act = b.classList.contains("postit") ? "post" : "skip";
    decide(id, act, () => { card.classList.add("decided"); card.querySelector(".mainacts").innerHTML = `<span class="tag state-${act === "post" ? "line" : "skipped"}">${act === "post" ? "In posting line" : "Skipped"}</span>`; },
      () => renderLibrary());
  }));
  card.querySelector(".unlinebtn")?.addEventListener("click", () => unline(Number(card.dataset.id)));
  card.querySelector(".editbtn")?.addEventListener("click", () => openEditor(Number(card.dataset.id)));
  wireGalleryCard(card);
}
// Other pages follow changes too (2026-11-20). A page is never rebuilt while you type in it or a video plays:
// it catches up as soon as you stop.
let liveBusyT = 0;
function liveBusy(scope) {
  const a = document.activeElement;
  if (a && scope && scope.contains(a) && ["INPUT", "TEXTAREA", "SELECT"].includes(a.tagName)) return true;
  if (scope && [...scope.querySelectorAll("video")].some((v) => !v.paused)) return true;
  return !$("#shWizard").classList.contains("hidden") || !$("#playerModal").classList.contains("hidden");
}
const rvSig = (c) => c ? JSON.stringify([c.id, c.title, c.hook_now, c.review, c.channel, c.description, c.hashtags, c.cap && c.cap.id, c.pw_score, c.approved_post, c.edit_job]) : "";
async function livePageRefresh(changed) {
  if (changed) ed.otherDue = true;
  if (!ed.otherDue) return;
  if (page === "review") {
    if (liveBusy($("#rvBox"))) return;
    ed.otherDue = false;
    const id = rv.ids[rv.i];
    const cur = (libClips.find((x) => x.id === id) || {});
    const before = rvSig(cur.merged_into ? libClips.find((x) => x.id === cur.merged_into) : cur);
    const d = await api("/api/clips").catch(() => null); if (!d) return;
    libClips = d.clips; libChannels = d.channels || [];
    const nc = libClips.find((x) => x.id === id) || {};
    if (rvSig(nc.merged_into ? libClips.find((x) => x.id === nc.merged_into) : nc) !== before) { delete packCache[id]; showReview(); }
  } else if (page === "social") {
    if (liveBusy($("#page-social"))) return;
    ed.otherDue = false; loadSocial();
  } else if (page === "posting") {
    if (liveBusy($("#page-posting"))) return;
    ed.otherDue = false; loadPosting();
  } else if (page === "editor") {
    ed.otherDue = false;
    const d = await api("/api/clips").catch(() => null); if (!d) return;
    libClips = d.clips;
    const c = libClips.find((x) => x.id === ed.rootId), t = $("#edTitle");
    if (c && t && document.activeElement !== t && t.value !== (c.title || "")) t.value = c.title || "";   // title changed elsewhere
  } else ed.otherDue = false;                       // the page loads fresh data when you open it
}
let libLoading = false, libAgain = false;
async function refreshLibraryLive() {                 // "something changed" signal from the studio
  if (libLoading) { libAgain = true; return; }
  libLoading = true;
  try { await loadLibrary(); } finally { libLoading = false; }
  if (libAgain) { libAgain = false; refreshLibraryLive(); }
}

// ---------- clip player: click a clip = sound + normal controls (Space, arrows, M, F, Esc) ----------
function openPlayer(id, title) {
  const m = $("#playerModal"), v = $("#plVideo");
  $("#plTitle").textContent = title || "Clip";
  v.dataset.id = id; v.src = `/media/${id}`; v.muted = false;
  const vol = Number(localStorage.getItem("plVol")); v.volume = vol > 0 && vol <= 1 ? vol : 1;
  m.classList.remove("hidden"); v.focus({ preventScroll: true });
  v.play().catch(() => {});
}
function closePlayer() {
  const v = $("#plVideo");
  v.pause(); v.removeAttribute("src"); v.dataset.id = ""; v.load();
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  $("#playerModal").classList.add("hidden");
  if (libPending && page === "library") renderLibrary();
}
function playerKeys(e, v) {                           // shared by the player window and the Review page
  const k = e.key.toLowerCase();
  if (e.key === " " || k === "k") v.paused ? v.play().catch(() => {}) : v.pause();
  else if (e.key === "ArrowRight") v.currentTime = Math.min(v.duration || 0, v.currentTime + 5);
  else if (e.key === "ArrowLeft") v.currentTime = Math.max(0, v.currentTime - 5);
  else if (k === "m") v.muted = !v.muted;
  else if (k === "f") { document.fullscreenElement ? document.exitFullscreen().catch(() => {}) : v.requestFullscreen().catch(() => {}); }
  else return false;
  e.preventDefault(); e.stopPropagation(); return true;
}
$("#plClose").onclick = closePlayer;
$("#playerModal").addEventListener("click", (e) => { if (e.target.id === "playerModal") closePlayer(); });
$("#plVideo").addEventListener("volumechange", (e) => { if (!e.target.muted) localStorage.setItem("plVol", String(e.target.volume)); });
document.addEventListener("keydown", (e) => {
  if ($("#playerModal").classList.contains("hidden") || e.ctrlKey || e.altKey || e.metaKey) return;
  if (e.key === "Escape") { if (document.fullscreenElement) return; e.preventDefault(); e.stopImmediatePropagation(); closePlayer(); return; }
  if (playerKeys(e, $("#plVideo"))) e.stopImmediatePropagation();
}, true);
// Card thumbnails are made in the background (one at a time, when RAM is free); swap them in when ready.
function pollCardThumbs() {
  clearTimeout(timers.thumbs);
  const ids = $$("#libGrid .thumbbtn.pending").map((b) => b.dataset.tid);
  if (!ids.length || page !== "library") return;
  timers.thumbs = setTimeout(async () => {
    const d = await api(`/api/cardthumbs?ids=${ids.join(",")}`).catch(() => null);
    if (d && page === "library") {
      for (const [id, v] of Object.entries(d.ready || {})) {
        const b = $(`#libGrid .thumbbtn.pending[data-tid="${id}"]`);
        if (b) { b.classList.remove("pending"); b.innerHTML = cardImg(id, v); }
      }
    }
    pollCardThumbs();
  }, 8000);
}
function cardImg(id, v) {
  return `<img src="/cardthumb/${id}?v=${v}" loading="lazy" decoding="async" width="216" height="384" alt="clip thumbnail"><span class="playicon">&#9654;</span><span class="playhint">Click to play with sound</span>`;
}
$("#libOnlyReview").onchange = renderLibrary;
$("#libOnlyApproved").onchange = renderLibrary;
$("#libSort").onchange = renderLibrary;
$("#rescoreBtn").onclick = async () => {
  try { await api("/api/clips/rescore", { method: "POST" }); toast("Re-scoring all clips (one at a time). The Library re-sorts when you press Refresh."); pollJobs(); }
  catch (err) { toast(err.message, true); }
};
const PW_LAYOUTS = { reaction: "Reaction", spectacle: "Spectacle", cinematic: "Cinematic", blur: "Blurred", centretop: "Centre-top", viral: "Viral", split: "Split 40/60", face: "Face-follow" };
function pwBox(c) {
  const p = c.pw;
  const lp = c.layout_pick, sug = p && p.layout_pick;
  const sel = `<div class="row tight"><select class="laypick small"><option value="auto">Auto (best for this clip)</option>${Object.entries(PW_LAYOUTS).map(([k, n]) => `<option value="${k}">${n}</option>`).join("")}</select>
    <button class="btn small laygo" type="button" title="Makes a NEW copy in this layout (captions follow). The old copies are kept, never overwritten.">Change layout</button></div>`;
  const layLine = `<p class="small">Layout: <b>${esc(PW_LAYOUTS[lp ? lp.layout : ""] || LAYOUT_NAMES[c.layout] || c.layout)}</b>${lp ? ` <span class="muted">(${esc(lp.by || "")}: ${esc(lp.why || "")})</span>` : ' <span class="muted">(made before per-clip layouts)</span>'}
    ${sug && (!lp || sug.layout !== lp.layout) ? `<br><span class="muted">Best for this clip now: <b>${esc(PW_LAYOUTS[sug.layout] || sug.layout)}</b> (${esc(sug.why)})</span>` : ""}
    ${c.layout_keeps ? `<br><span class="muted">Kept clear: ${esc(c.layout_keeps)}</span>` : ""}</p>`;
  if (!p) return `<div class="pwbox">${c.pw_score != null
    ? `<span class="pw ${c.pw_score < 70 ? "weak" : c.pw_score >= 85 ? "strong" : "good"}">${Math.round(c.pw_score)}</span> <span class="small muted">score of this moment (details on its original's card)</span>`
    : '<span class="tag">Not scored yet</span>'}${layLine}${sel}</div>`;
  const cls = p.rejected || p.weak ? "pw weak" : p.score >= 85 ? "pw strong" : "pw good";
  const sigs = Object.entries(p.signals || {}).map(([k, s]) => `<li class="${s.on ? "ok-text" : "muted"}">${s.on ? "&#10003;" : "&middot;"} ${esc(k)}: ${esc(s.why)}</li>`).join("");
  const bl = p.best_line;
  return `<div class="pwbox"><span class="${cls}">${p.score}</span> <b class="${p.weak ? "warn-text" : "ok-text"}">${esc(p.label)}</b>
    <details class="small"><summary>Why (${p.signals_on} of 6 signals)</summary><ul class="pwsig">${sigs}</ul>
      <p>${(p.reasons || []).map(esc).join("<br>")}</p>
      ${bl ? `<p>Best line: <b>${esc(bl.text)}</b> <span class="muted">said at ${bl.at} s: "${esc(bl.sentence)}" (${esc(bl.why)})</span></p>` : '<p class="muted">No strong line in the transcript (neutral hook).</p>'}
      ${p.comment_prompt ? `<p>Comment prompt: ${esc(p.comment_prompt)}</p>` : ""}
      <p class="muted">Scored ${esc(p.at || "")}</p></details>${layLine}${sel}</div>`;
}
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".clip .laygo");
  if (!b) return;
  const card = b.closest(".clip"), lay = card.querySelector(".laypick").value;
  b.disabled = true;
  try {
    await api(`/api/clips/${card.dataset.id}/layout`, { method: "POST", body: { layout: lay } });
    toast("New layout version added to the queue. The old copy is kept; the new one shows in the Library when done."); pollJobs();
  } catch (err) { toast(err.message, true); }
  b.disabled = false;
});
$("#libChannel").onchange = renderLibrary;
$("#refreshLib").onclick = loadLibrary;
const VARIANT = { captions: "CAPTIONS", hook: "HOOK VERSION", remake: "CHANNEL LOOK", recut: "RE-CUT", layout: "NEW LAYOUT", edit: "EDITED" };
// ---------- post pack ----------
async function copyText(t) {
  try { await navigator.clipboard.writeText(t); toast("Copied."); }
  catch { const a = document.createElement("textarea"); a.value = t; document.body.appendChild(a); a.select(); document.execCommand("copy"); a.remove(); toast("Copied."); }
}
function packHtml(d) {
  const t = d.texts, pk = d.pack, id = d.clip_id;
  const th = pk && pk.thumbs && pk.thumbs.length ? `<div class="row tight thumbs">${pk.thumbs.map((x, i) =>
      `<figure class="thumb ${i === pk.chosen ? "chosen" : ""}" title="${esc(x.why)}"><img src="/thumb/${id}/${i}?v=${encodeURIComponent(pk.made_at || "")}" alt="thumbnail ${i + 1}" loading="lazy">
        <figcaption><button class="btn small ppPick" data-n="${i}" type="button">${i === pk.chosen ? "Chosen" : "Use this"}</button></figcaption></figure>`).join("")}</div>
      <p class="muted">Picked automatically: not blank/black, sharp, good brightness, face or action, after the hook text. Hover for the numbers.</p>`
    : `<p class="muted">${d.job ? "Post pack is being made..." : "No thumbnails yet."}</p>`;
  const row = (label, key, text) => `<div class="pprow"><b>${label}</b> <button class="btn small ppCopy" data-k="${key}" type="button">Copy</button><pre>${esc(text)}</pre></div>`;
  return `${th}
    ${row("Title", "title", t.title)}
    ${row("YouTube Shorts description", "yt_description", t.yt_description)}
    ${row("Instagram Reels caption", "ig_caption", t.ig_caption)}
    ${row("Hashtags", "hashtags", t.hashtags)}
    ${row("Comment prompt (pin as first comment)", "comment_prompt", t.comment_prompt || "")}
    ${t.save_line ? row("Save line (Secrets)", "save_line", t.save_line) : ""}
    <div class="row tight"><button class="btn small ppCopy" data-k="all" type="button">Copy all</button>
      ${pk && pk.thumbs && pk.thumbs.length ? `<a class="btn small" href="/thumb/${id}/${pk.chosen || 0}?dl=1">Download thumbnail</a>` : ""}
      <a class="btn small" href="/download/${d.best_id}" download>Download clip</a>
      <button class="btn small ppMake" type="button">${pk ? "Make thumbnails again" : "Make post pack"}</button></div>
    <p class="muted">File to post: ${esc(d.best_name)}. A text file "_postpack.txt" is written next to it.</p>`;
}
const packCache = {};
async function loadPack(box) {
  const id = box.dataset.id;
  try {
    const d = await api(`/api/clips/${id}/postpack`);
    packCache[id] = d;
    box.querySelector(".ppin").classList.remove("muted");
    box.querySelector(".ppin").innerHTML = packHtml(d);
  } catch (err) { box.querySelector(".ppin").textContent = err.message; }
}
document.addEventListener("toggle", (ev) => { const b = ev.target; if (b.classList && b.classList.contains("ppbox") && b.open) loadPack(b); }, true);
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".ppCopy, .ppPick, .ppMake");
  if (!b) return;
  const box = b.closest(".ppbox, #rvBox"), id = box.dataset.id, d = packCache[id];
  try {
    if (b.classList.contains("ppCopy")) {
      const t = d.texts;
      const all = `TITLE:\n${t.title}\n\nYOUTUBE SHORTS:\n${t.yt_description}\n\nINSTAGRAM REELS:\n${t.ig_caption}`;
      copyText(b.dataset.k === "all" ? all : t[b.dataset.k]);
    } else if (b.classList.contains("ppPick")) {
      await api(`/api/clips/${id}/thumb`, { method: "POST", body: { n: Number(b.dataset.n) } });
      if (box.id === "rvBox") showReview(); else loadPack(box);
    } else {
      await api(`/api/clips/${id}/postpack`, { method: "POST" }); toast("Post pack added to the queue."); pollJobs();
    }
  } catch (err) { toast(err.message, true); }
});

// ---------- fast review ----------
const rv = { ids: [], i: 0 };
async function loadReview() {
  const d = await api("/api/review/queue").catch((e) => toast(e.message, true));
  if (!d) return;
  rv.ids = d.ids; rv.i = Math.min(rv.i, Math.max(0, rv.ids.length - 1));
  const c = await api("/api/clips").catch(() => null);
  if (c) { libClips = c.clips; libChannels = c.channels || []; }
  showReview();
}
async function showReview() {
  const box = $("#rvBox");
  $("#rvCount").textContent = rv.ids.length ? `${rv.i + 1} of ${rv.ids.length} need review` : "";
  if (!rv.ids.length) { box.innerHTML = '<div class="empty">' + emptyArt("done") + '<p><b>All caught up!</b></p><p class="muted">New clips show up here by themselves. Want more? Add a streamer or clip a video.</p><button class="btn primary" type="button" id="rvEmptyGo">Add a link or a name</button></div>'; $("#rvEmptyGo").onclick = openLinkBox; return; }
  const id = rv.ids[rv.i];
  box.dataset.id = id;
  if (!box.querySelector(".rvgrid")) box.innerHTML = '<div class="rvgrid"><div class="skelcard tall"></div><div><div class="skel"></div><div class="skel"></div><div class="skel short"></div></div></div>';
  const d = await api(`/api/clips/${id}/postpack`).catch((e) => { box.textContent = e.message; });
  if (!d) return;
  packCache[id] = d;
  let c = libClips.find((x) => x.id === id) || {};
  if (c.merged_into) c = libClips.find((x) => x.id === c.merged_into) || c;   // the moment's one card (best copy)
  box.innerHTML = `<div class="rvgrid"><div class="rvplayer"><video controls preload="metadata" src="/media/${d.best_id}"></video><button class="bigplay" type="button" aria-label="Play with sound" title="Play with sound (Space)">&#9654;</button></div>
    <div><h2>${esc(c.display || c.streamer || "")}${c.game ? " · " + esc(c.game) : ""}</h2>
      <label>Title <input id="rvTitle" maxlength="100" value="${esc(c.title || d.texts.title)}"></label>
      <div class="row tight"><button id="rvSaveT" class="btn small" type="button">Save title</button>
      <label class="inline small">Channel <select id="rvCh"><option value="unsorted">Unsorted</option>${libChannels.map((x) => `<option value="${x.id}" ${c.channel === x.id ? "selected" : ""}>${esc(x.name)}</option>`).join("")}</select></label></div>
      <label>Hook <input id="rvHook" maxlength="80" value="${esc(c.hook_now || "")}" placeholder="3-6 words"></label>
      <div class="row tight"><button id="rvHookGo" class="btn small" type="button" title="Makes a new hook version (old one kept)">Make hook version</button></div>
      ${otherVersions(c)}
      <p class="small">${esc((c.smart_length || {}).reason || "")}</p>
      <div class="row tight rvbtns"><button id="rvA" class="btn primary big" type="button">Post it <kbd>P</kbd></button><button id="rvR" class="btn big" type="button">Skip <kbd>S</kbd></button>
        <button id="rvEdit" class="btn ghost" type="button">Edit</button><button id="rvP" class="btn ghost" type="button">&larr; Previous</button><button id="rvN" class="btn ghost" type="button">Next &rarr;</button></div>
    </div></div>
    <details class="small" open><summary>Post pack</summary>${packHtml(d)}</details>`;
  const rvV = box.querySelector(".rvplayer video"), rvB = box.querySelector(".bigplay");
  const rvSync = () => rvB.classList.toggle("hidden", !rvV.paused);
  rvV.addEventListener("play", rvSync); rvV.addEventListener("pause", rvSync); rvV.addEventListener("ended", rvSync);
  rvB.onclick = () => { rvV.muted = false; rvV.play().catch(() => {}); };
  $("#rvA").onclick = () => rvAct("post"); $("#rvR").onclick = () => rvAct("skip");
  $("#rvN").onclick = () => rvMove(1); $("#rvP").onclick = () => rvMove(-1);
  $("#rvEdit").onclick = () => openEditor(id);
  const refresh = async () => { const cc = await api("/api/clips"); libClips = cc.clips; showReview(); };
  $("#rvSaveT").onclick = async () => { try { await api(`/api/clips/${id}/meta`, { method: "PUT", body: { title: $("#rvTitle").value, description: c.description || "", hashtags: c.hashtags || "" } }); toast("Title saved."); refresh(); } catch (e) { toast(e.message, true); } };
  $("#rvCh").onchange = async () => { try { await api(`/api/clips/${id}/channel`, { method: "POST", body: { channel: $("#rvCh").value } }); toast("Channel saved (set by me)."); refresh(); } catch (e) { toast(e.message, true); } };
  if (window.EmojiPicker) EmojiPicker.attach($("#rvHook"));
  $("#rvHookGo").onclick = async () => { try { await api(`/api/clips/${id}/hook`, { method: "POST", body: { text: $("#rvHook").value, edited: true } }); toast("Hook version added to the queue."); pollJobs(); } catch (e) { toast(e.message, true); } };
}
function rvMove(k) { if (!rv.ids.length) return; rv.i = (rv.i + k + rv.ids.length) % rv.ids.length; showReview(); }
function rvAct(a) {
  const id = rv.ids[rv.i];
  if (id == null) return;
  const at = rv.i;
  decide(id, a, () => {
    $("#rvBox").classList.add(a === "post" ? "fly-up" : "fly-left");
    setTimeout(() => { $("#rvBox").classList.remove("fly-up", "fly-left");
      rv.ids.splice(at, 1); if (rv.i >= rv.ids.length) rv.i = Math.max(0, rv.ids.length - 1); showReview(); }, 260);
  }, () => { rv.ids.splice(at, 0, id); rv.i = at; showReview(); });
}
$("#rvReload").onclick = loadReview;
document.addEventListener("keydown", (ev) => {
  if (page !== "review" || ev.ctrlKey || ev.altKey || ev.metaKey) return;
  if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) { if (ev.key === "Escape") document.activeElement.blur(); return; }
  if (!$("#playerModal").classList.contains("hidden")) return;
  const rvV = $("#rvBox .rvplayer video");
  if (rvV && (ev.key === " " || ["m", "f", "k"].includes(ev.key.toLowerCase()))) { playerKeys(ev, rvV); return; }
  const k = ev.key.toLowerCase();
  if (k === "p") rvAct("post"); else if (k === "s") rvAct("skip");
  else if (ev.key === "ArrowRight") rvMove(1); else if (ev.key === "ArrowLeft") rvMove(-1);
  else if (k === "e") { ev.preventDefault(); $("#rvTitle")?.focus(); } else if (k === "h") { ev.preventDefault(); $("#rvHook")?.focus(); }
});
function lenBox(c) {
  const sl = c.smart_length;
  const head = sl ? (sl.mode === "fixed" ? "Fixed length" : sl.mode === "re-cut by you" ? "Re-cut by you" : "Smart length")
    : "Length";
  const len = c.start != null && c.end != null ? `${(c.end - c.start).toFixed(1)} s of source` : "";
  return `<details class="small lenbox"><summary>${esc(head)}: ${c.duration != null ? c.duration.toFixed(1) + " s" : "N/A"}${len ? " (" + esc(len) + ")" : ""} (why)</summary>
    ${sl ? `<p>${esc(sl.reason || "")}</p>${sl.speech ? `<p class="muted">${esc(sl.speech)}</p>` : ""}${sl.trimmed_to_max ? '<p class="warn-text">Trimmed to the maximum length.</p>' : ""}` : '<p class="muted">Made before smart length existed.</p>'}
    ${c.variant !== "captions" ? `<div class="row tight recut"><label class="inline">Start <input class="rcA" type="number" step="0.5" value="0" data-wem="5"> s</label>
      <label class="inline">End <input class="rcB" type="number" step="0.5" value="${c.start != null && c.end != null ? (c.end - c.start).toFixed(1) : 30}" data-wem="5"> s</label>
      <button class="btn small rcGo" type="button" title="Makes a NEW version with your start/end (seconds from this clip's current start; negative = earlier). The old one is kept.">Re-cut</button></div>
      <p class="muted">Seconds from this clip's current start (negative = earlier). New version, the old one is kept.</p>` : ""}
  </details>`;
}
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".clip .rcGo");
  if (!b) return;
  const card = b.closest(".clip"), id = card.dataset.id;
  try {
    const r = await api(`/api/clips/${id}/recut`);
    const a = r.start + Number(card.querySelector(".rcA").value), e2 = r.start + Number(card.querySelector(".rcB").value);
    await api(`/api/clips/${id}/recut`, { method: "POST", body: { start: a, end: e2 } });
    toast(`Re-cut (${(e2 - a).toFixed(1)} s) added to the queue. The new version shows in the Library when done.`); pollJobs();
  } catch (err) { toast(err.message, true); }
});
function channelBox(c) {
  const h = c.channel_hint || {};
  const sug = h.channel ? (libChannels.find((x) => x.id === h.channel) || {}).name : null;
  const src = c.channel_src === "manual" ? "set by me" : c.channel_src === "suggested" ? "set automatically (clearly ahead); change it if you like"
    : c.channel_src === "top score" ? `suggested: top score ${h.top_score ?? ""} but not clearly ahead; please check` : c.channel_src === "streamer default" ? "streamer default (no clear winner)" : "";
  const sc = h.scores ? Object.entries(h.scores).map(([k, v]) => `${k} ${v}`).join(" · ") : "";
  return `<div class="chbox"><label class="inline small">Channel <select class="chpick">
      <option value="unsorted" ${!c.channel ? "selected" : ""}>Unsorted</option>
      ${libChannels.map((x) => `<option value="${x.id}" ${c.channel === x.id ? "selected" : ""}>${esc(x.name)}</option>`).join("")}</select></label>
    ${src ? `<span class="muted small">${esc(src)}</span>` : ""}
    ${sc ? `<p class="small"><b>Scores:</b> ${esc(sc)} <span class="muted">(needs 50 and 15 ahead)</span></p>` : ""}
    <details class="small"><summary class="${c.channel ? "" : "warn-text"}">${h.reason ? `Suggestion: <b>${esc(sug || "Unsorted")}</b> (why)` : "No suggestion yet (it is made after the clip is cut)."}</summary>${h.reason ? `<p>${esc(h.reason)}</p>` : ""}</details>
    <div class="row tight"><button class="btn small chsug" type="button" title="Run the rules again with the latest transcript">Check suggestion again</button>
    ${c.channel && c.variant !== "captions" ? '<button class="btn small chremake" type="button" title="New copy with this channel\'s hook and layout; captions in its style follow. Old copies are kept.">Remake in channel look</button>' : ""}
    ${c.variant !== "captions" && c.look !== "viral" ? '<button class="btn small viralgo" type="button" title="New copy: facecam on top, gameplay fills the rest, big headline, bold captions, plus a copy under 9 MB. The old copies are kept.">Re-render in Viral style</button>' : ""}
    ${c.look === "viral" ? '<span class="muted small">Viral style</span>' : ""}</div></div>`;
}
// ---------- Approved to post (tick box, saved in the database; rewrites Approved to post\queue.csv) ----------
function apprBox(c) {
  if (!c || c.id == null) return "";
  const posted = c.posted_text ? `<span class="tag done" title="From Approved to post\posted_log.csv">Posted to ${esc(c.posted_text)}</span>` : "";
  return `<div class="row tight apprline"><label class="check small"><input type="checkbox" class="apprPost" data-id="${c.id}" ${c.approved_post ? "checked" : ""}> <b>Ready to post</b></label>${posted}</div>`;
}
document.addEventListener("change", async (ev) => {
  const t = ev.target.closest(".apprPost");
  if (!t) return;
  const id = Number(t.dataset.id), c = libClips.find((x) => x.id === id) || {};
  if (t.checked && c.posted_text && !(await confirmBox(`This clip is already logged as posted to ${c.posted_text}. Tick it anyway?`))) { t.checked = false; return; }
  t.disabled = true;
  try {
    const d = await api(`/api/clips/${id}/approved`, { method: "POST", body: { on: t.checked } });
    c.approved_post = t.checked ? 1 : 0;
    toast(d.warning ? d.warning : `${t.checked ? "Approved to post" : "Removed"}. queue.csv now has ${d.rows} clip(s).`, !!d.warning);
    if (page === "library" && $("#libOnlyApproved").checked) renderLibrary();
  } catch (err) { t.checked = !t.checked; toast(err.message, true); }
  t.disabled = false;
});
// One card per moment: every other copy of the moment stays on disk and is listed here (collapsed).
function otherVersions(c) {
  const o = c.other_versions || [];
  if (!o.length) return "";
  const label = (v) => v.previous ? `previous version (${v.variant === "captions" ? "with captions" : "no captions"}, in Removed clips)`
    : v.variant === "upload" ? `upload copy (under 9 MB) of #${v.of}`
    : v.variant === "captions" ? "captioned copy" : v.variant === "remake" && v.look === "viral" ? "viral style"
    : v.variant ? (VARIANT[v.variant] || v.variant).toLowerCase() : "original (raw)";
  return `<details class="small others"><summary>Other versions (${o.length}, kept on disk)</summary><ul class="small">${o.map((v) =>
    `<li>${v.id != null ? `#${v.id} · ` : ""}${esc(label(v))}: ${esc(v.name)}${v.exists ? "" : ' <span class="err">(file missing)</span>'}
      ${v.id != null && v.exists ? ` <a href="/media/${v.id}" target="_blank" rel="noopener">play</a> · <a href="/download/${v.id}" download>download</a>` : ""}</li>`).join("")}</ul></details>`;
}
function clipCard(c) {
  const e = c.event || {};
  const capInfo = c.cap ? c.cap.captions : c.captions;
  const capState = capInfo ? `Captions: ${capInfo.words} words, confidence ${capInfo.avg_word_confidence ?? "N/A"}`
    : c.caption_job ? `Captions ${c.caption_job === "running" ? "being made now" : "waiting in the queue"}` : "";
  const hasCap = !!c.cap || c.variant === "captions";
  const capBadge = hasCap ? '<span class="tag done capbadge">Captions &#10003;</span>'
    : c.caption_job ? '<span class="tag review capbadge">Captioning&hellip;</span>' : '<span class="tag capbadge">Original</span>';
  const showId = c.cap ? c.cap.id : c.id, playable = c.exists || !!c.cap;
  const thumb = !playable ? '<span class="err small">File missing</span>'
    : c.thumb ? `<button class="play thumbbtn" type="button" title="Play with sound" aria-label="Play with sound">${cardImg(c.thumb_id ?? c.id, c.thumb)}</button>`
    : `<button class="play thumbbtn pending" type="button" data-tid="${c.thumb_id ?? c.id}" title="Play with sound" aria-label="Play with sound"><span class="small muted">Making thumbnail&hellip;</span><span class="playicon">&#9654;</span></button>`;
  const tr = c.transcript ? `<details class="tr"><summary>Captions text (${c.transcript.split(/\s+/).length} words, automatic)</summary><p>${esc(c.transcript)}</p></details>`
    : `<p class="muted small">No captions text yet${c.caption_job ? " (captions are being made)" : ""}.</p>`;
  const when = c.kind === "live" ? esc((c.event_time || "").replace("T", " ")) : `past stream ${esc(c.vod)} at ${hms(c.moment)}`;
  const sw = scoreWords(c);
  const ls = lineState(c);
  const status = `<span class="tag state-${ls.k}">${esc(ls.text)}</span>`;
  return `<div class="card clip" data-id="${c.id}">
    <div class="ph thumbbox" data-id="${showId}" data-orig="${c.id}" data-cap="${c.cap ? c.cap.id : ""}">${thumb}${c.edit_job ? `<div class="editring" title="Your editor changes are being saved (one render). This card then shows the new version.">${ringSvg(editPct(c.edit_job))}<span>${c.edit_job.status === "running" ? "Saving edits" : "Save waiting"}</span></div>` : ""}</div>
    <h3 class="cardtitle">${esc(c.title || c.name)}</h3>
    <p class="cardline"><b>${esc(c.display || c.streamer)}</b>${c.game ? " · " + esc(c.game) : ""}${c.duration != null ? ` · ${Math.round(c.duration)} s` : ""}</p>
    <div class="row tight capline">${(c.cap && c.cap.voice_effect) || c.voice_effect ? '<span class="tag state-skipped" title="A voice effect was used on one line">VOICE FX</span>' : ""}<span class="scorew ${sw.cls}" title="How likely this moment is to do well (score ${sw.n ?? "not measured"} of 100)">${esc(sw.text)}</span>${status}${capBadge}</div>
    <div class="actions mainacts">
      ${ls.k === "new" ? '<button class="btn small primary postit" type="button">Post it</button><button class="btn small skipit" type="button">Skip</button>'
        : ls.k === "line" ? '<button class="linkbtn unlinebtn" type="button">Remove from posting line</button>'
        : ls.k === "skipped" ? '<button class="linkbtn unlinebtn" type="button">Bring back to Review</button>' : ""}
      ${c.cap ? `<a class="btn small" href="/download/${c.cap.id}" download>Download</a>` : c.exists ? `<a class="btn small" href="/download/${c.id}" download>Download</a>` : ""}
      ${playable ? '<button class="btn small ghost editbtn" type="button" title="Open in the editor: trim, preview, export">Edit</button>' : ""}
    </div>
    <details class="moredet"><summary>More details</summary>
    ${c.cap ? `<p class="small muted showing">Showing: the version with captions.</p>` : ""}
    ${c.cap && c.exists ? '<label class="check small"><input type="checkbox" class="showorig"> Show original (no captions)</label>' : ""}
    ${pwBox(c)}
    ${channelBox(c)}
    ${hookBox(c)}
    ${lenBox(c)}
    <details class="small ppbox" data-id="${c.id}"><summary>Post pack (thumbnail, title, captions, hashtags)</summary><div class="ppin muted">Loading...</div></details>
    <form class="metaform">
      <input name="title" class="ctitle" maxlength="100" value="${esc(c.title || "")}" placeholder="Title" title="Edit and press Save. The file is renamed to match.">
      <details class="dmeta"><summary>Description and hashtags</summary>
        <textarea name="description" maxlength="2200" rows="5">${esc(c.description || "")}</textarea>
        <input name="hashtags" value="${esc(c.hashtags || "")}" placeholder="#streamer #game">
        <p class="muted small">${c.title_src === "auto" ? "Made automatically from the transcript and chat (local rules, no AI)." : c.title_src === "pasted" ? "From a pasted publishing sheet." : "Edited by you."}
          Saving applies to all copies of this moment.</p>
      </details>
      <div class="row end tight"><span class="msg small"></span><button class="btn small primary">Save</button></div>
    </form>
    <div class="meta">
      <span class="tag ${c.kind === "live" ? "live" : ""}" title="${c.kind === "live" ? "Cut while the stream was live" : "Cut from a past stream (VOD)"}">${c.kind === "live" ? "FROM LIVE" : "FROM PAST STREAM"}</span>${VARIANT[c.variant] && c.variant !== "captions" ? `<span class="tag">${c.variant === "remake" && c.look === "viral" ? "VIRAL STYLE" : VARIANT[c.variant]}</span>` : ""}<br>
      <b>${esc(c.display || c.streamer)}</b>${c.game ? " · " + esc(c.game) : ""} · ${when}<br>
      ${c.source_link ? `<a href="${esc(c.source_link)}" target="_blank" rel="noopener noreferrer" class="small">${esc(c.source_link)}</a><br>` : ""}
      ${c.kind === "live" ? `<span class="small">Chat ${e.messages_10s ?? "N/A"} msgs/10 s (${e.x_normal ?? "N/A"}x normal)</span><br>` : ""}
      ${tr}
      ${c.width && c.height ? `${c.width}x${c.height}` : "size N/A"} · ${c.duration != null ? c.duration.toFixed(1) + " s" : "N/A"} · ${gb(c.size)}
      ${c.hook ? `<br>Hook: ${esc(c.hook)}` : ""}<br>Layout: ${esc(LAYOUT_NAMES[c.layout] || c.layout)}
      ${c.note ? `<br><span class="err small">${esc(c.note)}</span>` : c.layout_note ? `<br><span class="warn-text small">${esc(c.layout_note)}</span>` : ""}
      ${capState ? "<br>" + capState : ""}
      <br><span class="small">#${c.id} · ${esc(c.folder)}/${esc(c.name)}</span>
      ${c.cap ? `<br><span class="small">#${c.cap.id} · ${esc(c.cap.name)} (captioned copy)</span>` : ""}
      ${c.original_file_name && c.original_file_name !== c.name ? `<br><span class="small muted">Original name: ${esc(c.original_file_name)}</span>` : ""}
    </div>
    ${otherVersions(c)}
    <div class="actions">
      ${c.cap && c.exists ? `<a class="btn small" href="/download/${c.id}" download>Download original (no captions)</a>` : ""}
      ${playable ? '<button class="btn small reveal">Show in folder</button>' : ""}
      ${c.exists && c.variant !== "captions" && !c.has_captioned_copy && !c.caption_job ? '<button class="btn small capbtn" title="Backup button: captions are added automatically. Makes a new copy; this clip is kept.">Add captions</button>' : ""}
      <button class="btn small danger del">Delete</button>
    </div>
    ${c.kind === "live" && c.hook_options && c.hook_options.length > 1 && !(c.hook_options_v2 || []).length ? `<div class="hooksel"><select class="hookpick">${c.hook_options.map((h, i) =>
      `<option value="${i}" title="${esc(h.why)}" ${h.text === c.hook ? "disabled" : ""}>${esc(h.text)}${h.text === c.hook ? " (used)" : ""}</option>`).join("")}</select>
      <button class="btn small rehook" title="Makes a new copy with this hook. The original is kept.">Make version</button></div>` : ""}
    </details>
  </div>`;
}
function scoreWords(c) {
  const p = c.pw, n = p ? p.score : c.pw_score != null ? Math.round(c.pw_score) : null;
  if (n == null) return { text: "Not rated yet", cls: "", n };
  if ((p && (p.rejected || p.weak)) || n < 70) return { text: "Weak moment", cls: "weak", n };
  return n >= 85 ? { text: "Great moment", cls: "strong", n } : { text: "Good moment", cls: "good", n };
}
async function saveMeta(e) {
  e.preventDefault();
  const f = e.target, id = f.closest(".clip").dataset.id, m = f.querySelector(".msg");
  try {
    const d = await api(`/api/clips/${id}/meta`, { method: "PUT", body: { title: f.title.value, description: f.description.value, hashtags: f.hashtags.value } });
    toast("Saved." + (d.warnings && d.warnings.length ? " " + d.warnings.join(" ") : "") + (d.notes && d.notes.length ? " " + d.notes.join(" ") : ""));
    loadLibrary();
  } catch (err) { m.className = "err small"; m.textContent = err.message; }
}
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".clip .rev, .clip .rehook");
  if (!b) return;
  const id = b.closest(".clip").dataset.id;
  try {
    if (b.classList.contains("rev")) {
      const card = libClips.find((x) => String(x.id) === String(id)) || {};
      const ids = card.family_ids && card.family_ids.length ? card.family_ids : [id];   // every copy of the moment
      for (const x of ids) await api(`/api/clips/${x}/review`, { method: "POST", body: { reviewed: b.textContent === "Approve" } });
      loadLibrary();
    } else {
      const idx = Number(b.closest(".clip").querySelector(".hookpick").value);
      await api(`/api/clips/${id}/rehook`, { method: "POST", body: { index: idx } });
      toast("New version added to the queue. It shows in the Library when done."); pollJobs();
    }
  } catch (err) { toast(err.message, true); }
});

document.addEventListener("change", async (ev) => {
  const sel = ev.target.closest(".clip .chpick");
  if (!sel) return;
  try {
    const d = await api(`/api/clips/${sel.closest(".clip").dataset.id}/channel`, { method: "POST", body: { channel: sel.value } });
    toast("Channel saved. Files moved to its folder; titles and hashtags remade." + (d.notes && d.notes.length ? " " + d.notes.join(" ") : ""));
    loadLibrary();
  } catch (err) { toast(err.message, true); loadLibrary(); }
});
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".clip .viralgo");
  if (!b) return;
  b.disabled = true;
  try {
    await api(`/api/clips/${b.closest(".clip").dataset.id}/viral`, { method: "POST" });
    toast("Viral re-render added to the queue. The new copy (with captions) shows in the Library when done."); pollJobs();
  } catch (err) { toast(err.message, true); b.disabled = false; }
});
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".clip .chsug, .clip .chremake");
  if (!b) return;
  const id = b.closest(".clip").dataset.id;
  b.disabled = true;
  try {
    if (b.classList.contains("chsug")) { await api(`/api/clips/${id}/suggest`, { method: "POST" }); toast("Suggestion updated."); loadLibrary(); }
    else { await api(`/api/clips/${id}/remake`, { method: "POST" }); toast("Remake added to the queue. The new copy shows in the Library when done."); pollJobs(); }
  } catch (err) { toast(err.message, true); b.disabled = false; }
});

// ---------- channels (Settings) ----------
const CH_KEYS = ["name", "profile", "tone", "hashtags", "gta_hashtags", "title_style", "hook_mode", "hook_font", "hook_color",
  "cap_font", "cap_size", "cap_color", "cap_highlight", "cap_outline", "cap_words", "sound_dir", "layout", "cap_effect", "look"];
async function loadChannels() {
  const d = await api("/api/channels").catch((e) => toast(e.message, true));
  if (!d) return;
  const opt = (obj, v) => Object.entries(obj).map(([k, n]) => `<option value="${esc(k)}" ${k === v ? "selected" : ""}>${esc(n)}</option>`).join("");
  const fonts = Object.fromEntries(d.fonts.map((f) => [f, f]));
  $("#chAutoRemake").checked = d.auto_remake;
  $("#chViral").innerHTML = `<label>Unsorted clips look <select id="vUnsorted">${opt(d.looks, d.unsorted_look)}</select></label>
    <label>Viral font <select id="vFont">${d.viral_fonts.map((f) => `<option ${f === d.viral_font ? "selected" : ""}>${esc(f)}</option>`).join("")}</select></label>`;
  $$("#vUnsorted, #vFont").forEach((el) => el.addEventListener("change", () => api("/api/channels/viral", { method: "PUT", body: { unsorted_look: $("#vUnsorted").value, viral_font: $("#vFont").value } })
    .then(() => toast("Saved.")).catch((err) => toast(err.message, true))));
  $("#chForms").innerHTML = d.channels.map((c) => `<form class="card chform" data-id="${c.id}">
    <h2>Channel ${c.id}</h2>
    <label>Name <input name="name" maxlength="40" value="${esc(c.name)}"></label>
    <label>Profile <textarea name="profile" maxlength="400" rows="2">${esc(c.profile)}</textarea></label>
    <label>Tone / style note <textarea name="tone" maxlength="400" rows="2">${esc(c.tone)}</textarea></label>
    <label>Hashtags (always) <input name="hashtags" value="${esc(c.hashtags)}"></label>
    <label title="Example: #gta6 #gtavi, used only when the clip\'s game really is GTA 6">Extra hashtags for one game only (optional) <input name="gta_hashtags" value="${esc(c.gta_hashtags)}"></label>
    <label>Look <select name="look">${opt(d.looks, c.look || "viral")}</select></label>
    <p class="muted small">Viral uses its own fixed look (layout, headline, captions, short titles). The settings below are used when the look is Classic.</p>
    <label>Title style <select name="title_style">${opt(d.title_styles, c.title_style)}</select></label>
    <div class="row"><label>Hook <select name="hook_mode">${opt(d.hook_modes, c.hook_mode)}</select></label>
      <label>Hook font <select name="hook_font">${opt(fonts, c.hook_font)}</select></label>
      <label>Hook colour <input type="color" name="hook_color" value="${esc(c.hook_color)}"></label></div>
    <label>Caption look (v2) <select name="cap_effect">${opt(d.effects, c.cap_effect)}</select></label>
    <div class="row"><label>Caption font <select name="cap_font">${opt(fonts, c.cap_font)}</select></label>
      <label>Size <input type="number" name="cap_size" min="40" max="140" value="${c.cap_size}"></label>
      <label>Words <input type="number" name="cap_words" min="1" max="4" value="${c.cap_words}"></label></div>
    <div class="row"><label>Text <input type="color" name="cap_color" value="${esc(c.cap_color)}"></label>
      <label>Key word <input type="color" name="cap_highlight" value="${esc(c.cap_highlight)}"></label>
      <label>Outline <input type="color" name="cap_outline" value="${esc(c.cap_outline)}"></label></div>
    <label>Layout <select name="layout">${opt(d.layouts, c.layout)}</select></label>
    <label>Music / sound-effect folder (stored for later; not used yet) <input name="sound_dir" value="${esc(c.sound_dir)}" placeholder="empty"></label>
    <div class="row end"><span class="msg small"></span><button class="btn small primary">Save</button></div>
  </form>`).join("");
  $$(".chform").forEach((f) => f.addEventListener("submit", async (e) => {
    e.preventDefault();
    const m = f.querySelector(".msg");
    try { await api(`/api/channels/${f.dataset.id}`, { method: "PUT", body: Object.fromEntries(CH_KEYS.map((k) => [k, f[k].value])) }); m.className = "msg small"; m.textContent = "Saved."; }
    catch (err) { m.className = "err small"; m.textContent = err.message; }
  }));
}

function hookBox(c) {
  if (c.variant === "captions") return "";
  const opts = c.hook_options_v2 || [], chk = c.hook_check;
  const checks = chk ? `<ul class="hchk">${chk.items.map((i) => `<li class="${i.ok ? "ok-text" : "warn-text"}">${i.ok ? "OK" : "CHECK"}: ${esc(i.check)} (${esc(i.why)})</li>`).join("")}</ul>` : "";
  return `<details class="hookbox"><summary>Hook: <b>${esc(c.hook_now || "none")}</b> · ${opts.length} grounded option(s)${chk ? (chk.ok ? ' · <span class="ok-text">first-frame check OK</span>' : ' · <span class="warn-text">first-frame check: see below</span>') : ""}</summary>
    ${c.hook_placement ? `<p class="small muted">Placed: ${esc(c.hook_placement)}</p>` : ""}
    ${c.hook_extras && c.hook_extras.cold_open ? `<p class="small muted">Cold open: ${esc(c.hook_extras.cold_open.why || c.hook_extras.cold_open.skipped || "")}</p>` : ""}
    ${c.hook_extras && c.hook_extras.sound_cue ? `<p class="small muted">Sound cue: ${esc(c.hook_extras.sound_cue.file)} (${c.hook_extras.sound_cue.volume_db} dB)</p>` : ""}
    ${opts.length ? `<ol class="hopts small">${opts.map((o, i) => `<li><label class="check"><input type="radio" name="hk${c.id}" value="${i}" ${i === 0 ? "checked" : ""}> <b>${esc(o.text)}</b></label><span class="muted"> because ${esc(o.support)}</span></li>`).join("")}</ol>`
      : '<p class="small muted">No option has a real signal behind it, so no hook is suggested.</p>'}
    <div class="row tight"><input class="hooktext grow" maxlength="40" value="${esc((opts[0] || {}).text || c.hook_now || "")}" placeholder="Your own hook (A-Z, 0-9, ! ? . -)">
      <button class="btn small hookmake" type="button" title="Makes a new copy with this hook. Old copies are kept.">Make hook version</button></div>
    ${checks}</details>`;
}
document.addEventListener("change", (ev) => {
  const r = ev.target.closest(".hookbox input[type=radio]");
  if (!r) return;
  const card = r.closest(".clip"), c = libClips.find((x) => String(x.id) === card.dataset.id);
  card.querySelector(".hooktext").value = (c.hook_options_v2[Number(r.value)] || {}).text || "";
});
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".hookmake");
  if (!b) return;
  const card = b.closest(".clip"), c = libClips.find((x) => String(x.id) === card.dataset.id);
  const text = card.querySelector(".hooktext").value.trim();
  const r = card.querySelector(".hookbox input[type=radio]:checked"), opt = r ? c.hook_options_v2[Number(r.value)] : null;
  const edited = !opt || opt.text !== text;
  try {
    await api(`/api/clips/${c.id}/hook`, { method: "POST", body: { text, edited, support: opt && !edited ? opt.support : "" } });
    toast("Hook version added to the queue. It shows in the Library when done."); pollJobs();
  } catch (err) { toast(err.message, true); }
});

// ---------- hooks settings ----------
async function loadHooks() {
  const d = await api("/api/hooks/settings").catch((e) => toast(e.message, true));
  if (!d) return;
  const f = $("#hookForm");
  f.hook_engine.value = d.settings.hook_engine; f.hook_cold_open.checked = d.settings.hook_cold_open;
  f.hook_sfx.checked = d.settings.hook_sfx; f.sfx_dir.value = d.settings.sfx_dir; f.sfx_volume_db.value = d.settings.sfx_volume_db;
}
$("#hookForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target, m = $("#hookMsg");
  try {
    await api("/api/hooks/settings", { method: "PUT", body: { hook_engine: f.hook_engine.value, hook_cold_open: f.hook_cold_open.checked,
      hook_sfx: f.hook_sfx.checked, sfx_dir: f.sfx_dir.value, sfx_volume_db: f.sfx_volume_db.value } });
    m.className = "msg"; m.textContent = "Saved.";
  } catch (err) { m.className = "err"; m.textContent = err.message; }
});

$("#chRescore").onclick = () => api("/api/channels/rescore_all", { method: "POST", body: {} })
  .then(() => { toast("Re-scoring added to the queue (low priority)."); pollJobs(); }).catch((e) => toast(e.message, true));
$("#chAutoRemake").addEventListener("change", (e) => api("/api/channels/auto_remake", { method: "PUT", body: { on: e.target.checked } })
  .then(() => toast(e.target.checked ? "Auto remake ON." : "Auto remake OFF.")).catch((err) => toast(err.message, true)));

// ---------- publishing sheet ----------
$("#sheetBtn").onclick = () => { $("#sheetModal").classList.remove("hidden"); if (!$("#sheetDay").value) $("#sheetDay").value = new Date().toISOString().slice(0, 10); };
$$(".sheetClose").forEach((b) => (b.onclick = () => $("#sheetModal").classList.add("hidden")));
$("#sheetMake").onclick = async () => {
  const mode = document.querySelector('input[name="sheetMode"]:checked').value;
  try {
    const d = await api("/api/sheet/export", { method: "POST", body: { mode, day: $("#sheetDay").value } });
    $("#sheetText").value = d.text;
    $("#sheetInfo").className = "small msg"; $("#sheetInfo").textContent = `${d.clips} clip(s). Saved as ${d.file}`;
    $("#sheetDl").href = `/api/sheet/download/${encodeURIComponent(d.name)}`; $("#sheetDl").classList.remove("hidden");
  } catch (err) { $("#sheetInfo").className = "small err"; $("#sheetInfo").textContent = err.message; }
};
$("#sheetCopy").onclick = async () => {
  const t = $("#sheetText"); if (!t.value) return;
  try { await navigator.clipboard.writeText(t.value); toast("Copied. Paste it into Claude chat."); }
  catch { t.select(); document.execCommand("copy"); toast("Copied."); }
};
$("#pasteBtn").onclick = () => { $("#pasteModal").classList.remove("hidden"); $("#pasteSave").disabled = true; };
$$(".pasteClose").forEach((b) => (b.onclick = () => $("#pasteModal").classList.add("hidden")));
$("#pasteText").addEventListener("input", () => { $("#pasteSave").disabled = true; $("#pastePreview").innerHTML = ""; });
$("#pasteCheck").onclick = async () => {
  const m = $("#pasteMsg");
  try {
    const d = await api("/api/sheet/check", { method: "POST", body: { text: $("#pasteText").value } });
    const okItems = d.items.filter((x) => !x.errors.length);
    const diff = (a, b) => a === b ? `<span class="muted">(no change)</span> ${esc(b)}` : `<del>${esc(a) || "<i>empty</i>"}</del><br><ins>${esc(b)}</ins>`;
    $("#pastePreview").innerHTML = (d.errors.length ? `<div class="warn">${d.errors.map(esc).join("<br>")}</div>` : "") + d.items.map((x) => `
      <div class="card pv ${x.errors.length ? "bad" : ""}"><b>Clip ${x.id}</b> · ${esc(x.streamer)}${x.asked_id !== x.id ? ` <span class="muted small">(you wrote ${x.asked_id}: a copy of clip ${x.id}, saved for all copies)</span>` : ""}
        ${x.errors.length ? `<p class="err">Will NOT be saved: ${x.errors.map(esc).join(" ")}</p>` : ""}
        ${x.warnings.length ? `<p class="warn-text small">${x.warnings.map(esc).join(" ")}</p>` : ""}
        ${x.channel_new ? `<p class="small"><b>Channel</b><br>${diff(x.channel_old, x.channel_new)}</p>` : ""}
        <p class="small"><b>Title</b><br>${diff(x.old.title, x.new.title)}</p>
        <p class="small"><b>Description</b><br>${diff(x.old.description, x.new.description).replace(/\n/g, "<br>")}</p>
        <p class="small"><b>Hashtags</b><br>${diff(x.old.hashtags, x.new.hashtags)}</p>
        <p class="small"><b>Files</b><br>${x.files.map((f) => f.new && f.new !== f.old ? `${esc(f.old)} → <b>${esc(f.new)}</b>` : `${esc(f.old)} (keeps its name)`).join("<br>")}</p></div>`).join("");
    $("#pasteSave").disabled = !okItems.length;
    m.className = okItems.length ? "small msg" : "small err";
    m.textContent = `${okItems.length} of ${d.items.length} block(s) can be saved.` + (d.errors.length ? ` ${d.errors.length} problem(s) above.` : "");
  } catch (err) { m.className = "small err"; m.textContent = err.message; $("#pasteSave").disabled = true; }
};
$("#pasteSave").onclick = async () => {
  if (!(await confirmBox("Save these titles, descriptions and hashtags, and rename the files to match? Nothing is posted."))) return;
  try {
    const d = await api("/api/sheet/apply", { method: "POST", body: { text: $("#pasteText").value } });
    $("#pasteMsg").className = "small msg";
    $("#pasteMsg").textContent = `Saved ${d.saved.length} clip(s).` + (d.skipped.length ? ` Skipped ${d.skipped.length} with errors.` : "") + (d.notes.length ? " " + d.notes.join(" ") : "");
    $("#pasteSave").disabled = true; loadLibrary();
  } catch (err) { $("#pasteMsg").className = "small err"; $("#pasteMsg").textContent = err.message; }
};

// ---------- live ----------
const BADGES = {
  recording: '<span class="badge rec">RECORDING</span>', waiting: '<span class="badge wait">WAITING (OFFLINE)</span>',
  connecting: '<span class="badge wait">CONNECTING</span>', reconnecting: '<span class="badge wait">RECONNECTING</span>',
  starting: '<span class="badge wait">STARTING</span>', error: '<span class="badge live">ERROR</span>',
  offline: '<span class="badge live">OFFLINE: NO INTERNET</span>',
  stopped: '<span class="badge">STOPPED</span>', off: '<span class="badge">OFF</span>',
};
const stateBadge = (st) => BADGES[st] || `<span class="badge">${esc(st)}</span>`;
const clockT = (t) => (t ? new Date(t * 1000).toLocaleTimeString() : "N/A");
const dateT = (t) => (t ? new Date(t * 1000).toLocaleString() : "N/A");
const durT = (s) => { s = Math.max(0, Math.round(s)); return s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${Math.floor(s / 3600)} h ${Math.floor(s / 60) % 60} min`; };
let feedKey = "", lastLiveFeed = [];

async function loadLive() {
  const d = await api("/api/live").catch((e) => { toast(e.message, true); return null; });
  if (!d) return;
  const y = d.system;
  const pill = (label, val, hot) => `<span class="pill ${hot ? "hot" : ""}">${label}<b>${val}</b></span>`;
  $("#liveSys").innerHTML = [
    pill("CPU", y.cpu == null ? "N/A" : y.cpu.toFixed(0) + "%", y.cpu > 85),
    pill("RAM free", gb(y.ram_free) + " of " + gb(y.ram_total), y.ram_free < 600e6),
    pill("Recordings disk free", gb(y.rec_free), false),
    pill("Clips disk free", gb(y.clips_free), false),
    pill("Running", `${d.active} of ${d.limit}`, false),
    pill("Disk", d.health ? `${d.health.disk.gb_per_hour} GB/h, ${d.health.disk.hours_left == null ? "N/A" : d.health.disk.hours_left + " h left"}` : "N/A", d.health && d.health.disk.warn),
    pill("Internet need", d.health ? `${d.health.net.now_mbps} Mbit/s` + (d.health.net.connection_mbps ? ` of ${d.health.net.connection_mbps}` : "") : "N/A", d.health && d.health.net.warn_now),
    pill("Chat connection", esc(d.chat.state) + (d.chat.detail ? " · " + esc(d.chat.detail) : ""), d.chat.state === "reconnecting"),
  ].join("");
  renderHealth(d);
  renderNet(d.net, d.chat);
  renderRecovery(d.recovery, d.gaps);
  $("#liveWarn").innerHTML = d.warnings.slice(-3).reverse().map((w) => `<div class="warn">${clockT(w.t)}: ${esc(w.msg)}</div>`).join("");
  lastLiveFeed = d.feed;
  const openDet = new Set($$("#liveGrid .lcard details[open]").map((x) => x.closest(".lcard").dataset.slot + ":" + x.dataset.k));   // keep open panels open
  $("#liveGrid").innerHTML = d.streamers.map(liveCard).join("") || `<div class="empty">${emptyArt("people")}<p>No streamers. Add them on the Streamers page.</p></div>`;
  $$("#liveGrid .lcard details").forEach((x) => { if (openDet.has(x.closest(".lcard").dataset.slot + ":" + x.dataset.k)) x.open = true; });
  renderAuto(d.auto);

  const ids = d.feed.map((c) => c.id).join(",");
  if (ids !== feedKey) {                      // only redraw the feed when it changes (keeps videos playing)
    feedKey = ids;
    $("#liveFeed").innerHTML = d.feed.length ? d.feed.map((c) => `<div class="fitem">
      <div class="ph" data-id="${c.id}">${c.exists ? '<button class="btn small fplay">Preview</button>' : '<span class="err small">File missing</span>'}</div>
      <b>${esc(c.streamer)}</b> · ${clockT(c.moment)}<br>${c.duration != null ? c.duration.toFixed(1) + " s" : "N/A"} · ${gb(c.size)}
      ${c.review === "reviewed" ? '<span class="tag done">Reviewed</span>' : '<span class="tag review">Needs review</span>'}</div>`).join("")
      : '<p class="muted">No live clips yet.</p>';
    $$(".fplay").forEach((b) => (b.onclick = () => {
      const ph = b.closest(".ph"), v = document.createElement("video");
      v.controls = true; v.autoplay = true; v.src = `/media/${ph.dataset.id}`; ph.replaceWith(v);
    }));
  }
  if (typeof snLive === "function") snLive(d);
}

function renderNet(n, ch) {
  if (!n) return;
  const now = Date.now() / 1000;
  let h = "";
  if (!n.online) {
    h = `<div class="offline"><b>OFFLINE: waiting for internet</b> since ${clockT(n.since)} (${durT(now - n.since)}).
      Last check ${clockT(n.last_check)} failed${n.error ? ": " + esc(n.error) : ""}.<br>
      Recording, chat and download jobs retry with growing waits and carry on by themselves when the internet is back.
      Video from the time the internet is down cannot be recorded.${n.fake ? " <i>(test: fake outage)</i>" : ""}</div>`;
  } else if (n.history && n.history.length) {
    const o = n.history[n.history.length - 1];
    if (now - o.end < 3600) h = `<div class="warn">Internet was down from ${clockT(o.start)} to ${clockT(o.end)} (${durT(o.end - o.start)}). Everything reconnected by itself.</div>`;
  }
  if (ch && ch.gave_up) h += `<div class="offline">${esc(ch.gave_up)}</div>`;
  $("#netBanner").innerHTML = h;
}
const RKIND = { startup: "App", interrupted: "Interrupted", restart: "Restarted", resume: "Resumed", resumed: "Recording again",
  gap: "Gap", internet: "Internet", chat: "Chat", job: "Queue", giveup: "GAVE UP" };
let recKey = "";
function renderRecovery(log, gaps) {
  const key = JSON.stringify([log && log[0] && log[0].id, gaps && gaps.map((g) => [g.id, g.end, g.reason])]);
  if (key === recKey) return;
  recKey = key;
  $("#recoveryLog").innerHTML = log && log.length ? `<table><thead><tr><th>Time</th><th>What</th><th>Streamer</th><th>Details</th></tr></thead><tbody>${
    log.map((r) => `<tr><td class="small">${dateT(r.t)}</td><td><span class="tag ${r.kind === "giveup" || r.kind === "interrupted" ? "review" : "done"}">${esc(RKIND[r.kind] || r.kind)}</span></td>
      <td>${esc(r.streamer || "")}</td><td class="small">${esc(r.msg)}</td></tr>`).join("")}</tbody></table>` : '<p class="muted">Nothing yet.</p>';
  $("#gapList").innerHTML = gaps && gaps.length ? `<table><thead><tr><th>Streamer</th><th>From</th><th>To</th><th>Length</th><th>Why</th></tr></thead><tbody>${
    gaps.map((g) => `<tr><td>${esc(g.streamer)}</td><td class="small">${dateT(g.start)}</td><td class="small">${g.open ? "<b>still no video</b>" : dateT(g.end)}</td>
      <td>${durT((g.open ? Date.now() / 1000 : g.end) - g.start)}</td><td class="small">${esc(g.reason)}</td></tr>`).join("")}</tbody></table>` : '<p class="muted">No gaps logged.</p>';
}

function renderAuto(a) {
  if (!a) return;
  if (!autoBusy) $("#autoSwitch").checked = a.on;
  $("#autoLabel").textContent = a.on ? "ON" : "OFF";
  $(".autocard").classList.toggle("on", a.on);
  $("#autoDetail").textContent = !a.on ? "Off. Use Start on a card to run a streamer by hand."
    : a.checking ? `Checking ${a.checking} now...`
    : a.last_check ? `Last check ${clockT(a.last_check)}, next about ${clockT(a.next_check)}. ${a.detail}` : "Starting the first check...";
  $("#autoLog").innerHTML = a.log.map((x) => `<li>${clockT(x.t)}: ${esc(x.msg)}</li>`).join("");
}
let autoBusy = false;
$("#autoSwitch").addEventListener("change", async (e) => {
  autoBusy = true;
  try {
    const d = await api("/api/live/auto", { method: "POST", body: { on: e.target.checked } });
    toast(e.target.checked ? "Auto mode ON. Checking LIVE streamers now." : "Auto mode OFF. Running streamers keep running.");
    renderAuto(d.auto);
  } catch (err) { toast(err.message, true); e.target.checked = !e.target.checked; }
  autoBusy = false;
  setTimeout(loadLive, 1500);
});

function liveCard(s) {                               // Signal Noir channel monitor (all old fields kept under "Technical details")
  const c = s.chat, le = s.last_event, r = s.rules || {};
  const chat = !c ? "N/A (no chat counted yet)" : `${c.n} msgs (${c.users} chatters)`;
  const normal = !c ? "N/A" : c.warm ? `${c.base} msgs / 10 s (median of the last 5 min)` : `learning (${c.hist ?? 0} of 12 buckets)`;
  const xn = !c || c.x == null ? "N/A" : `${c.x}x`;
  const ev = !le ? "none yet" : `${clockT(le.t)} · ${le.msgs} msgs · ${le.x}x · ${esc(le.status || "")}${le.message ? " · " + esc(le.message) : ""}`;
  const buttons = s.running
    ? `<button class="btn small lclip" ${s.state === "recording" ? "" : "disabled"} title="Cut the last seconds now">Clip now</button><button class="btn small danger lstop">Stop</button>`
    : `<button class="btn small primary lstart" ${s.permission ? "" : "disabled"}>Start</button>`;
  const hot = c && c.x != null && r.threshold && c.x >= r.threshold;
  const scanning = s.state === "recording";
  const latest = (lastLiveFeed || []).find((x) => x.streamer === s.username && x.exists && !(window.snNoThumb && window.snNoThumb.has(x.id)));
  return `<div class="card lcard mon st-${esc(s.state || "off")} ${scanning ? "live-rec" : ""}" data-slot="${s.slot}">
    <div class="mon-h"><span class="light" aria-hidden="true"></span><span class="name">${esc(s.username)}</span>${s.auto ? '<span class="tag done">AUTO</span>' : ""}<span class="sp"></span>${stateBadge(s.state)}</div>
    ${s.permission ? "" : '<p class="err small">Permission not confirmed (Streamers page). Cannot start.</p>'}
    <div class="mon-screen ${scanning ? "scan" : ""} ${hot ? "hot" : ""}" data-css="--scan-delay:-${((Date.now() % 2600) / 1000).toFixed(2)}s">
      <div class="mon-reads">
        <div class="mread"><b class="mono">${xn}</b><span>x normal</span></div>
        <div class="mread"><b class="mono">${c ? c.n : "N/A"}</b><span>msgs / 10 s</span></div>
        <div class="mread"><b class="mono">${r.threshold ? r.threshold + "x" : "N/A"}</b><span>clip at</span></div>
        ${latest ? `<img class="mon-thumb" alt="Latest clip" title="Latest clip ${esc(clockT(latest.moment))}" loading="lazy" src="/cardthumb/${latest.id}">` : ""}
      </div>
      ${s.running ? `<div class="spk" data-u="${esc(s.username)}"></div>` : '<div class="spk"><p class="spark-empty small">Not running: chat is not being watched.</p></div>'}
      <p class="mon-title small">${s.title ? esc(s.title) + (s.category ? ` <span class="muted">· ${esc(s.category)}</span>` : "") : '<span class="muted">No stream title</span>'}</p>
    </div>
    <div class="mon-stats">
      <span><small>Status</small>${esc(s.detail || (s.running ? "" : "Not started"))}${s.next_try ? ` <span class="muted">(next try ${clockT(s.next_try)})</span>` : ""}</span>
      <span><small>Clips made</small><b class="mono">${s.clips_made}</b></span>
      <span><small>Recorded</small><b class="mono">${s.session_size != null ? gb(s.session_size) : "N/A"}</b></span>
    </div>
    ${s.gave_up ? `<p class="err small"><b>${esc(s.gave_up)}</b></p>` : ""}
    ${s.running ? `<div class="why"><span class="ai-tag mono">DETECTOR</span> <b>Why no clip right now:</b> ${esc(s.reason || "N/A")}</div>` : ""}
    ${s.manual_stop ? '<p class="muted small">You stopped this one, so Auto mode leaves it alone until Auto is switched off and on again.</p>' : ""}
    <details class="mon-more" data-k="more"><summary>Technical details</summary>
    <dl>
      <dt>Status</dt><dd>${esc(s.detail || (s.running ? "" : "Not started"))}</dd>
      ${s.last_data ? `<dt>Last video received</dt><dd>${clockT(s.last_data)}</dd>` : ""}
      ${s.restarts ? `<dt>Auto restarts</dt><dd>${s.restarts} in the last 30 min (limit 6)</dd>` : ""}
      <dt>Stream</dt><dd>${s.title ? esc(s.title) + (s.category ? " · " + esc(s.category) : "") : "N/A"}</dd>
      <dt>Quality</dt><dd>${esc(s.quality || "N/A")}</dd>
      <dt>Current file</dt><dd>${s.file ? esc(s.file) + " · " + gb(s.file_size) : "N/A"}</dd>
      <dt>Recorded (session)</dt><dd>${s.session_size != null ? gb(s.session_size) : "N/A"}</dd>
      <dt>Chat connection</dt><dd>${esc(s.chat_conn || "N/A")}</dd>
      <dt>Last 10 s</dt><dd>${chat}</dd>
      <dt>Normal level</dt><dd>${normal}</dd>
      <dt>x normal</dt><dd>${xn}</dd>
      <dt>Clip rules</dt><dd>≥ ${r.threshold}x normal and ≥ ${r.min_msgs} msgs / 10 s, ${r.gap} s apart</dd>
      <dt>Last event</dt><dd>${ev}</dd>
      <dt>Clips made</dt><dd>${s.clips_made}</dd>
      <dt>Facecam box</dt><dd>${s.facecam ? "saved" : '<span class="warn-text">not set: Split clips use Blurred</span>'}</dd>
    </dl></details>
    ${s.errors.length ? `<details data-k="errs"><summary>Errors (${s.errors.length})</summary><ul class="errs">${s.errors.map((e) => `<li>${esc(e)}</li>`).join("")}</ul></details>` : ""}
    <div class="row end">${buttons}</div></div>`;
}

document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".lstart, .lstop, .lclip");
  if (!b) return;
  const slot = b.closest(".lcard").dataset.slot;
  const act = b.classList.contains("lstart") ? "start" : b.classList.contains("lstop") ? "stop" : "clipnow";
  if (act === "stop" && !(await confirmBox("Stop recording this streamer? The recording so far is kept."))) return;
  b.disabled = true;
  try {
    await api(`/api/live/${slot}/${act}`, { method: "POST" });
    toast(act === "start" ? "Started." : act === "stop" ? "Stopping..." : "Clip added. It will be cut in a moment.");
  } catch (err) { toast(err.message, true); }
  loadLive();
});

async function loadRecordings() {
  const d = await api("/api/recordings").catch((e) => { toast(e.message, true); return null; });
  if (!d) return;
  $("#recInfo").textContent = `Folder: ${d.rec_dir} · ${d.recordings.length} file(s), ${gb(d.total)} total · ${gb(d.free)} free on that disk. ` +
    "Recordings are never deleted automatically unless you turn on retention in Settings.";
  $("#recList").innerHTML = d.recordings.length
    ? `<table><thead><tr><th>Streamer</th><th>File</th><th>Size</th><th>Last written</th><th></th></tr></thead><tbody>${
      d.recordings.map((r) => `<tr><td>${esc(r.streamer)}</td><td class="small">${esc(r.name)}${r.status === "interrupted" ? ` <span class="tag review" title="${esc(r.note || "")}">INTERRUPTED</span><br><span class="muted">${esc(r.note || "")}</span>` : ""}</td><td>${gb(r.size)}</td>
        <td class="small">${new Date(r.modified * 1000).toLocaleString()}</td>
        <td>${r.in_use ? '<span class="badge rec">IN USE</span>' : `<button class="btn small danger recdel" data-path="${esc(r.path)}">Delete</button>`}</td></tr>`).join("")}</tbody></table>`
    : '<p class="muted">No recordings yet.</p>';
  $$(".recdel").forEach((b) => (b.onclick = async () => {
    if (!(await confirmBox(`Delete the recording ${b.dataset.path}? Clips already made are kept, but new hook versions can no longer be made from it. This cannot be undone.`))) return;
    try { await api("/api/recordings/delete", { method: "POST", body: { path: b.dataset.path } }); toast("Deleted."); }
    catch (err) { toast(err.message, true); }
    loadRecordings();
  }));
}
$("#recRefresh").onclick = loadRecordings;

const LIVE_KEYS = ["live_max", "live_quality", "live_part_min", "live_min_free_gb", "live_threshold", "live_min_msgs",
  "live_gap", "live_delay", "live_before", "live_after", "live_retention_days", "rec_dir"];
async function loadLiveSettings() {
  const d = await api("/api/live/settings").catch((e) => toast(e.message, true));
  if (!d) return;
  for (const k of LIVE_KEYS) $("#liveSetForm")[k].value = d.settings[k];
  $("#liveSetMsg").textContent = "";
}
$("#liveSetForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target, m = $("#liveSetMsg");
  try {
    await api("/api/live/settings", { method: "PUT", body: Object.fromEntries(LIVE_KEYS.map((k) => [k, f[k].value])) });
    m.className = "msg"; m.textContent = "Saved.";
  } catch (err) { m.className = "err"; m.textContent = err.message; }
});

// ---------- system ----------
async function loadSystem() {                        // Signal Noir instruments: ring gauges + the same readings as before
  const d = await api("/api/system").catch(() => null);
  if (!d) { $("#sysGrid").innerHTML = '<p class="err">Could not read this PC right now. Trying again in 3 seconds.</p>'; return; }
  const meter = (p) => `<div class="meter"><span class="${p > 85 ? "hot" : ""}" data-w="${p}"></span></div>`;
  const G = (label, pct, val, sub) => (typeof snGauge === "function" ? snGauge(label, pct, val, sub) : `<div class="big">${val}</div>`);
  const cards = [
    d.cpu == null ? `<div class="card stat inst"><span class="ilab">Processor</span>${G("CPU", null, "N/A", "")}<p class="small muted">First reading in 2 seconds...</p></div>`
      : `<div class="card stat inst"><span class="ilab">Processor · ${d.cores} threads</span>${G("CPU", d.cpu, d.cpu.toFixed(0) + "%", "last reading")}${meter(d.cpu)}</div>`,
    `<div class="card stat inst"><span class="ilab">Memory</span>${G("RAM", d.ram_percent, d.ram_percent.toFixed(0) + "%", gb(d.ram_free) + " free")}${meter(d.ram_percent)}
      <p class="small muted">${gb(d.ram_used)} used of ${gb(d.ram_total)} · <b>${gb(d.ram_free)} free</b></p>
      ${d.ram_free < 700e6 ? '<p class="small err">Free memory is low. Close other programs before finding moments in big chats.</p>' : ""}</div>`,
    ...d.disks.map((k) => k.total == null ? `<div class="card stat inst"><span class="ilab">${esc(k.label)}</span>${G("Disk", null, "N/A", "")}</div>`
      : `<div class="card stat inst"><span class="ilab">Disk · ${esc(k.label)}</span>${G("Used", k.percent, k.percent.toFixed(0) + "%", gb(k.free) + " free")}${meter(k.percent)}<p class="small muted">${gb(k.free)} free of ${gb(k.total)}</p></div>`),
    d.gpu ? `<div class="card stat inst"><span class="ilab">GPU · ${esc(d.gpu.name)}</span>${G("GPU", d.gpu.percent, d.gpu.percent + "%", `${d.gpu.used_mb} / ${d.gpu.total_mb} MB`)}${meter(d.gpu.percent)}<p class="small muted">${d.gpu.used_mb} / ${d.gpu.total_mb} MB</p></div>`
      : `<div class="card stat inst"><span class="ilab">GPU</span>${G("GPU", null, "N/A", "")}<p class="small muted">No tool on this PC can read the GPU honestly (nvidia-smi not found).</p></div>`,
    `<div class="card stat inst"><span class="ilab">This app (incl. running tools)</span><div class="big mono">${gb(d.app_ram)}</div><p class="small muted">Saved chats: ${gb(d.chat_cache)} · ${d.current_job ? "1 job running" : "no job running"}, ${d.waiting} waiting</p></div>`,
  ];
  $("#sysGrid").innerHTML = cards.join("");
  requestAnimationFrame(() => $$(".meter span").forEach((s) => (s.style.width = Math.min(100, Number(s.dataset.w)) + "%")));
}

// ---------- settings ----------
async function loadSettings() {
  if (window.EmojiPicker) EmojiPicker.syncStyleSelect();
  const d = await api("/api/settings").catch((e) => toast(e.message, true));
  if (!d) return;
  const f = $("#setForm");
  for (const k of ["top", "before", "after", "gap", "clips_dir"]) f[k].value = d.settings[k];
  $("#dataDir").textContent = `Database and saved chats: ${d.data_dir}`;
  $("#setMsg").textContent = "";
}
$("#setForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target, m = $("#setMsg");
  try {
    await api("/api/settings", { method: "PUT", body: Object.fromEntries(["top", "before", "after", "gap", "clips_dir"].map((k) => [k, f[k].value])) });
    m.className = "msg"; m.textContent = "Saved.";
    ["#sTop", "#sBefore", "#sAfter", "#sGap"].forEach((id) => ($(id).value = ""));   // VOD page picks up the new defaults
  } catch (err) { m.className = "err"; m.textContent = err.message; }
});
$("#pwForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target, m = $("#pwMsg");
  try {
    await api("/api/password", { method: "POST", body: { old: f.old.value, password: f.password.value, confirm: f.confirm.value } });
    f.reset(); m.className = "msg"; m.textContent = "Password changed.";
  } catch (err) { m.className = "err"; m.textContent = err.message; }
});

// ---------- clip layout settings ----------
const LAYOUT_NAMES = { split: "Split", blur: "Blurred", centre: "Centre crop", viral: "Viral", viral_full: "Viral (full frame)",
  reaction: "Reaction", spectacle: "Spectacle", cinematic: "Cinematic", blur2: "Blurred", centretop: "Centre-top", face: "Face-follow" };
const LAYOUT_KEYS = ["layout_auto", "layout", "split_top_pct", "gameplay", "hook_pos"];
async function loadLayout() {
  const d = await api("/api/layout").catch((e) => toast(e.message, true));
  if (!d) return;
  for (const k of LAYOUT_KEYS) $("#layoutForm")[k].value = d.settings[k];
  $("#layoutMsg").textContent = "";
}
$("#layoutForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target, m = $("#layoutMsg");
  try {
    await api("/api/layout", { method: "PUT", body: Object.fromEntries(LAYOUT_KEYS.map((k) => [k, f[k].value])) });
    m.className = "msg"; m.textContent = "Saved. New clips use this layout.";
  } catch (err) { m.className = "err"; m.textContent = err.message; }
});

// ---------- facecam box editor ----------
const face = { slot: null, img: null, box: null, lay: null, drag: null, job: null };
const fc = $("#faceCanvas"), fctx = fc.getContext("2d"), fp = $("#facePrev"), pctx = fp.getContext("2d");

document.addEventListener("click", (ev) => {
  const b = ev.target.closest(".facebtn");
  if (b) openFace(Number(b.closest(".scard").dataset.slot));
});
async function openFace(slot) {
  const d = await api(`/api/facecam/${slot}`).catch((e) => { toast(e.message, true); return null; });
  if (!d) return;
  editing = true;                                   // pause Streamers page redraws while the editor is open
  Object.assign(face, { slot, img: null, drag: null, job: null, lay: d.layout,
    box: d.box ? { x: d.box.x, y: d.box.y, w: d.box.w, h: d.box.h } : null });
  $("#faceKeep").checked = d.box ? !!d.box.keep_shape : true;
  $("#faceTitle").textContent = `Facecam box: ${d.streamer}`;
  $("#faceSrc").value = d.has_recording ? "recording" : "live";
  showVodFields();
  $("#faceMsg").textContent = "";
  $("#faceStatus").textContent = d.box ? "A box is saved. Get a frame to see or change it." : "No box saved yet. Get a frame first.";
  $("#faceModal").classList.remove("hidden");
  if (d.frame) loadFrame(`Frame from ${new Date(d.frame_time * 1000).toLocaleString()}.`);
  else drawFace();
}
$("#faceClose").onclick = () => { $("#faceModal").classList.add("hidden"); editing = false; loadStreamers(); };
const showVodFields = () => $$(".vodonly").forEach((x) => x.classList.toggle("hidden", $("#faceSrc").value !== "vod"));
$("#faceSrc").onchange = showVodFields;

function loadFrame(note) {
  const im = new Image();
  im.onload = () => {
    face.img = im; fc.width = im.naturalWidth; fc.height = im.naturalHeight;
    if (face.box && $("#faceKeep").checked) face.box = shapeBox(face.box);
    $("#faceStatus").textContent = `${note} (${im.naturalWidth}x${im.naturalHeight})` + (face.box ? "" : " Drag a box around the camera.");
    drawFace();
  };
  im.onerror = () => { $("#faceStatus").textContent = "Could not load the frame."; };
  im.src = `/api/facecam/${face.slot}/frame.jpg?v=${Date.now()}`;
}

$("#faceGrab").onclick = async () => {
  try {
    const d = await api(`/api/facecam/${face.slot}/frame`, { method: "POST", body: { source: $("#faceSrc").value, vod: $("#faceVod").value, t: $("#faceT").value } });
    face.job = d.job_id; $("#faceGrab").disabled = true; $("#faceStatus").textContent = "Waiting in the queue..."; pollJobs(); waitFrame();
  } catch (err) { $("#faceStatus").textContent = err.message; }
};
async function waitFrame() {
  if (!face.job || $("#faceModal").classList.contains("hidden")) { $("#faceGrab").disabled = false; return; }
  const d = await api("/api/jobs").catch(() => null);
  const j = d && d.jobs.find((x) => x.id === face.job);
  if (j && ["done", "failed", "cancelled"].includes(j.status)) {
    $("#faceGrab").disabled = false; face.job = null;
    if (j.status === "done") loadFrame(j.message); else $("#faceStatus").textContent = j.message || "Failed.";
    return;
  }
  if (j) $("#faceStatus").textContent = j.status === "queued" ? "Waiting in the queue (one job at a time)..." : (j.progress || "Working...");
  setTimeout(waitFrame, 1200);
}

// panel shape: width/height in pixels of the top part (1080 x top_px)
const panelAspect = () => face.lay.width / face.lay.top_px;
function shapeBox(b) {
  const W = fc.width, H = fc.height, A = panelAspect();
  const cx = (b.x + b.w / 2) * W, cy = (b.y + b.h / 2) * H;
  let w = Math.sqrt(b.w * W * b.h * H * A), h = w / A;
  if (w > W) { w = W; h = w / A; }
  if (h > H) { h = H; w = h * A; }
  const x = Math.min(Math.max(0, cx - w / 2), W - w), y = Math.min(Math.max(0, cy - h / 2), H - h);
  return { x: x / W, y: y / H, w: w / W, h: h / H };
}
$("#faceKeep").onchange = () => { if (face.box && face.img && $("#faceKeep").checked) face.box = shapeBox(face.box); drawFace(); };

function canvasPoint(e) {
  const r = fc.getBoundingClientRect();
  return { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) };
}
fc.addEventListener("pointerdown", (e) => {
  if (!face.img) return;
  const p = canvasPoint(e), b = face.box;
  fc.setPointerCapture(e.pointerId);
  if (b && p.x > b.x && p.x < b.x + b.w && p.y > b.y && p.y < b.y + b.h) face.drag = { mode: "move", dx: p.x - b.x, dy: p.y - b.y };
  else face.drag = { mode: "draw", sx: p.x, sy: p.y };
});
fc.addEventListener("pointermove", (e) => {
  if (!face.drag) return;
  const p = canvasPoint(e), d = face.drag;
  if (d.mode === "move") {
    const b = face.box;
    b.x = Math.min(1 - b.w, Math.max(0, p.x - d.dx)); b.y = Math.min(1 - b.h, Math.max(0, p.y - d.dy));
  } else {
    let w = Math.abs(p.x - d.sx), h = Math.abs(p.y - d.sy);
    if ($("#faceKeep").checked) {                         // lock to the top panel's shape
      const A = panelAspect() * fc.height / fc.width;     // the same shape in 0..1 units
      h = w / A;
      const maxH = p.y >= d.sy ? 1 - d.sy : d.sy;
      if (h > maxH) { h = maxH; w = h * A; }
      const maxW = p.x >= d.sx ? 1 - d.sx : d.sx;
      if (w > maxW) { w = maxW; h = w / A; }
    }
    face.box = { x: p.x >= d.sx ? d.sx : d.sx - w, y: p.y >= d.sy ? d.sy : d.sy - h, w, h };
  }
  drawFace();
});
fc.addEventListener("pointerup", () => { face.drag = null; drawFace(); });

function drawFace() {
  const W = fc.width, H = fc.height, b = face.box;
  fctx.clearRect(0, 0, W, H);
  if (!face.img) {
    fctx.fillStyle = "var(--muted)"; fctx.font = `${Math.round(W / 30)}px Segoe UI`; fctx.textAlign = "center";
    fctx.fillText("No frame yet. Press Get frame.", W / 2, H / 2);
  } else {
    fctx.drawImage(face.img, 0, 0);
    if (b) {
      fctx.fillStyle = "rgba(0,0,0,.5)";
      fctx.fillRect(0, 0, W, b.y * H); fctx.fillRect(0, (b.y + b.h) * H, W, H);
      fctx.fillRect(0, b.y * H, b.x * W, b.h * H); fctx.fillRect((b.x + b.w) * W, b.y * H, W, b.h * H);
      fctx.strokeStyle = getComputedStyle(document.documentElement).getPropertyValue("--gold").trim() || "#C5FF50"; fctx.lineWidth = Math.max(2, W / 400); fctx.strokeRect(b.x * W, b.y * H, b.w * W, b.h * H);
    }
  }
  drawPreview();
}

// Rough preview of the 1080x1920 result (the real clip is made by ffmpeg with the same rules).
function drawPreview() {
  const PW = fp.width, PH = fp.height, s = PW / face.lay.width, top = Math.round(face.lay.top_px * s);
  pctx.fillStyle = "#000"; pctx.fillRect(0, 0, PW, PH);
  const im = face.img, b = face.box;
  if (!im) return;
  const IW = im.naturalWidth, IH = im.naturalHeight;
  const fit = (sx, sy, sw, sh, dx, dy, dw, dh, cover) => {
    if (cover) {
      const k = Math.max(dw / sw, dh / sh), cw = dw / k, ch = dh / k;
      pctx.drawImage(im, sx + (sw - cw) / 2, sy + (sh - ch) / 2, cw, ch, dx, dy, dw, dh);
      return;
    }
    const k = Math.min(dw / sw, dh / sh);
    pctx.globalAlpha = 0.35; pctx.drawImage(im, sx, sy, sw, sh, dx, dy, dw, dh); pctx.globalAlpha = 1;   // stands in for the blur
    pctx.drawImage(im, sx, sy, sw, sh, dx + (dw - sw * k) / 2, dy + (dh - sh * k) / 2, sw * k, sh * k);
  };
  const mode = face.lay.layout;
  if (mode === "centre") fit(0, 0, IW, IH, 0, 0, PW, PH, true);
  else if (mode === "blur" || !b) fit(0, 0, IW, IH, 0, 0, PW, PH, false);
  else {
    fit(b.x * IW, b.y * IH, b.w * IW, b.h * IH, 0, 0, PW, top, false);
    fit(0, 0, IW, IH, 0, top, PW, PH - top, face.lay.gameplay === "crop");
    pctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--gold").trim() || "#C5FF50"; pctx.fillRect(0, top - 1, PW, 2);
  }
  const split = mode === "split" && b;
  const hy = !split ? PH * 0.12 : face.lay.hook_pos === "facecam_top" ? 40 * s : top - 14 * s - 72 * s;
  pctx.fillStyle = "rgba(255,255,255,.85)"; pctx.fillRect(PW * 0.22, hy, PW * 0.56, 72 * s);
  pctx.fillStyle = "#000"; pctx.font = "bold 9px Segoe UI"; pctx.textAlign = "center"; pctx.fillText("HOOK (first 3 s)", PW / 2, hy + 72 * s * 0.65);
  pctx.setLineDash([4, 3]); pctx.strokeStyle = "var(--amber)"; pctx.strokeRect(6, 1300 * s, PW - 12, 300 * s); pctx.setLineDash([]);
  pctx.fillStyle = "var(--amber)"; pctx.fillText("captions (later)", PW / 2, 1300 * s + 34);
  if (mode === "split" && !b) pctx.fillText("No box: Blurred layout", PW / 2, 14);
}

$("#faceSave").onclick = async () => {
  if (!face.box || !face.img) { $("#faceMsg").className = "err small"; $("#faceMsg").textContent = "Get a frame and draw a box first."; return; }
  try {
    await api(`/api/facecam/${face.slot}`, { method: "PUT", body: { ...face.box, keep_shape: $("#faceKeep").checked, src_w: fc.width, src_h: fc.height, source: $("#faceStatus").textContent.slice(0, 200) } });
    $("#faceMsg").className = "msg small"; $("#faceMsg").textContent = "Saved. New clips of this streamer use the Split layout.";
  } catch (err) { $("#faceMsg").className = "err small"; $("#faceMsg").textContent = err.message; }
};
$("#faceDel").onclick = async () => {
  if (!(await confirmBox("Remove the saved facecam box? This streamer's clips will use the Blurred layout until you draw a new one."))) return;
  try {
    await api(`/api/facecam/${face.slot}`, { method: "DELETE" });
    face.box = null; drawFace(); $("#faceMsg").className = "msg small"; $("#faceMsg").textContent = "Removed.";
  } catch (err) { toast(err.message, true); }
};

// ---------- captions ----------
const CAP_KEYS = ["caption_words", "caption_size", "caption_color", "caption_highlight", "caption_outline", "caption_min_free_mb",
  "caption_engine", "caption_effect", "caption_font"];
async function loadCaptions() {
  const d = await api("/api/captions/settings").catch((e) => toast(e.message, true));
  if (!d) return;
  const f = $("#capForm");
  const opts = (o) => (Array.isArray(o) ? o.map((x) => [x, x]) : Object.entries(o)).map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join("");
  f.caption_engine.innerHTML = opts(d.engines); f.caption_effect.innerHTML = opts(d.effects); f.caption_font.innerHTML = opts(d.fonts);
  for (const k of CAP_KEYS) f[k].value = d.settings[k];
  f.caption_auto.checked = d.settings.caption_auto;
  f.caption_model.value = d.tools.default_model || "base";
  f.caption_backfill.checked = d.settings.caption_backfill; f.caption_backfill_idle_min.value = d.settings.caption_backfill_idle_min;
  $("#capBackfill").textContent = "Older clips: " + (d.backfill_status || "N/A");
  const m = Object.entries(d.tools.models).map(([k, v]) => `${k}: ${v.file} ${v.found ? "found" : "MISSING"}`).join(", ");
  $("#capTools").textContent = `whisper.cpp: ${d.tools.whisper ? "found" : "NOT FOUND"} (${d.tools.whisper_path}). Models: ${m}.`;
  $("#capMsg").textContent = "";
}
$("#capForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target, m = $("#capMsg");
  try {
    await api("/api/captions/settings", { method: "PUT", body: { ...Object.fromEntries(CAP_KEYS.map((k) => [k, f[k].value])), caption_auto: f.caption_auto.checked,
      caption_backfill: f.caption_backfill.checked, caption_backfill_idle_min: f.caption_backfill_idle_min.value, caption_model: f.caption_model.value } });
    m.className = "msg"; m.textContent = "Saved.";
  } catch (err) { m.className = "err"; m.textContent = err.message; }
});
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".clip .capbtn");
  if (!b) return;
  try {
    await api(`/api/clips/${b.closest(".clip").dataset.id}/caption`, { method: "POST" });
    toast("Captions added to the queue. The new copy shows in the Library when done."); pollJobs();
  } catch (err) { toast(err.message, true); }
});

// ---------- Auto VOD ----------
const AV_STATE = { ok: "OK", no_vods: "NO VODS", error: "ERROR", live_recorded: "RECORDED LIVE", no_permission: "NO PERMISSION", not_checked: "NOT CHECKED" };
const AV_STATUS = { new: "queued", waiting_broadcast: "waiting: broadcast not ended", chat: "downloading chat", finding: "finding moments",
  cutting: "cutting clips", done: "done", failed: "failed", skipped: "skipped" };
let avBusy = false, avKey = "";
async function loadAutoVod(first) {
  const d = await api("/api/autovod").catch((e) => { toast(e.message, true); return null; });
  if (!d) return;
  if (!avBusy) $("#avSwitch").checked = d.on;
  $("#avLabel").textContent = d.on ? "ON" : "OFF";
  $("#avCard").classList.toggle("on", d.on);
  const a = d.activity || {};
  $("#avNow").innerHTML = !d.on ? "Off." : a.vod ? `<b>Working on VOD ${esc(a.vod)}</b> (${esc(a.streamer || "")}): ${esc(AV_STATUS[a.stage] || a.stage || "")}. ${esc(a.detail || "")}`
    : `<b>Waiting:</b> ${esc(d.waiting || "N/A")}`;
  if (d.on && a.vod && d.waiting) $("#avNow").innerHTML += `<br><b>Paused:</b> ${esc(d.waiting)}`;
  $("#avKey").innerHTML = d.key ? '<span class="ok-text">Twitch key saved: new VODs are found by themselves.</span>'
    : '<span class="warn-text">No Twitch developer key: new VODs are NOT found by themselves. Add VOD links by hand, or add a free key in the settings below.</span>';
  const pill = (l, v, hot) => `<span class="pill ${hot ? "hot" : ""}">${l}<b>${v}</b></span>`;
  const st = d.settings;
  $("#avSys").innerHTML = [pill("RAM free", gb(d.ram_free), d.ram_free < st.autovod_min_free_mb * 1e6), pill("CPU", d.cpu == null ? "N/A" : d.cpu.toFixed(0) + "%", d.cpu > st.autovod_max_cpu),
    pill("Allowed hours", `${String(st.autovod_start_h).padStart(2, "0")}:00-${String(st.autovod_end_h).padStart(2, "0")}:00 ${d.in_hours ? "(now: yes)" : "(now: no)"}`, !d.in_hours),
    pill("Clips per VOD", st.autovod_max_clips, false)].join("");
  $("#avStreamers").innerHTML = `<table><thead><tr><th>Streamer</th><th>State</th><th>Details</th><th>Last check</th><th>Next check</th></tr></thead><tbody>${
    d.streamers.map((x) => `<tr><td>${esc(x.streamer)}</td><td><span class="tag ${x.state === "ok" ? "done" : x.state === "error" || x.state === "no_vods" ? "review" : ""}">${esc(AV_STATE[x.state] || x.state)}</span></td>
      <td class="small">${esc(x.detail)}</td><td class="small">${x.last_check ? dateT(x.last_check) : "N/A"}</td><td class="small">${x.next_check && d.key ? clockT(x.next_check) : "N/A"}</td></tr>`).join("")}</tbody></table>`;
  const key = JSON.stringify(d.vods.map((v) => [v.vod, v.status, v.message, v.clips_made]));
  if (key !== avKey) {
    avKey = key;
    $("#avVods").innerHTML = d.vods.length ? `<table><thead><tr><th>VOD</th><th>Streamer</th><th>Title</th><th>Length</th><th>Status</th><th>Clips</th><th>Details</th><th></th></tr></thead><tbody>${
      d.vods.map((v) => `<tr><td><a class="small" href="https://www.twitch.tv/videos/${esc(v.vod)}" target="_blank" rel="noopener noreferrer">${esc(v.vod)}</a></td><td>${esc(v.streamer)}</td>
        <td class="small">${esc(v.title || "N/A")}</td><td>${v.length ? hms(v.length) : "N/A"}</td>
        <td><span class="tag ${v.status === "done" ? "done" : v.status === "failed" ? "live" : "review"}">${esc(AV_STATUS[v.status] || v.status)}</span></td>
        <td>${v.planned && v.planned.length ? `${v.clips_made || 0} of ${v.planned.length}` : v.status === "done" ? "0" : "N/A"}</td>
        <td class="small">${esc(v.message || "")}${v.chat_mb ? `<br><span class="muted">chat ${v.chat_mb} MB; downloader peak RAM ${v.chat_peak_mb ?? "N/A"} MB</span>` : ""}</td>
        <td>${["failed", "skipped"].includes(v.status) ? `<button class="btn small avretry" data-vod="${esc(v.vod)}">Try again</button>` : !["done"].includes(v.status) ? `<button class="btn small ghost avskip" data-vod="${esc(v.vod)}">Skip</button>` : ""}</td></tr>`).join("")}</tbody></table>`
      : '<p class="muted">No VODs yet.</p>';
  }
  if (first) {
    const s = await api("/api/streamers").catch(() => null);
    if (s) $("#avSlot").innerHTML = s.streamers.filter((x) => x.username && !x.archived && (x.platform || "twitch") === "twitch").map((x) => `<option value="${x.slot}" ${x.permission ? "" : "disabled"}>${esc(x.username)}${x.permission ? "" : " (permission not confirmed)"}</option>`).join("");
    const f = $("#avSetForm");
    for (const k of AV_KEYS) f[k].value = st[k] ?? "";
  }
}
const AV_KEYS = ["autovod_check_min", "autovod_start_h", "autovod_end_h", "autovod_max_clips", "autovod_min_free_mb", "autovod_max_cpu", "autovod_days", "twitch_client_id", "twitch_client_secret"];
$("#avSwitch").addEventListener("change", async (e) => {
  avBusy = true;
  try { await api("/api/autovod/on", { method: "POST", body: { on: e.target.checked } }); toast(e.target.checked ? "Auto VOD ON." : "Auto VOD OFF."); }
  catch (err) { toast(err.message, true); e.target.checked = !e.target.checked; }
  avBusy = false; loadAutoVod(false);
});
$("#avAdd").onclick = async () => {
  const m = $("#avAddMsg");
  try { await api("/api/autovod/add", { method: "POST", body: { slot: $("#avSlot").value, vod: $("#avVod").value } }); m.className = "small msg"; m.textContent = "Added."; $("#avVod").value = ""; loadAutoVod(false); }
  catch (err) { m.className = "small err"; m.textContent = err.message; }
};
$("#avSetForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target, m = $("#avSetMsg");
  try { await api("/api/autovod/settings", { method: "PUT", body: Object.fromEntries(AV_KEYS.map((k) => [k, f[k].value])) }); m.className = "msg"; m.textContent = "Saved."; loadAutoVod(true); }
  catch (err) { m.className = "err"; m.textContent = err.message; }
});
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".avretry, .avskip");
  if (!b) return;
  if (b.classList.contains("avskip") && !(await confirmBox(`Skip VOD ${b.dataset.vod}? Clips already made are kept.`))) return;
  try { await api(`/api/autovod/${b.dataset.vod}/${b.classList.contains("avretry") ? "retry" : "skip"}`, { method: "POST" }); loadAutoVod(false); }
  catch (err) { toast(err.message, true); }
});

// ---------- start with Windows ----------
const LEN_KEYS = ["clip_len_mode", "clip_min", "clip_max", "clip_lead", "clip_tail", "clip_search_before", "clip_search_after", "clip_live_safety"];
async function loadLen() {
  const d = await api("/api/smartlen").catch((e) => toast(e.message, true));
  if (!d) return;
  const f = $("#lenForm");
  LEN_KEYS.forEach((k) => (f[k].value = d.settings[k]));
  f.clip_use_speech.checked = !!d.settings.clip_use_speech;
  f.clip_payoff_first.checked = d.settings.clip_payoff_first !== false;
  f.clip_loop_end.checked = d.settings.clip_loop_end !== false;
}
$("#lenForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target, m = $("#lenMsg"), b = {};
  LEN_KEYS.forEach((k) => (b[k] = f[k].value));
  b.clip_use_speech = f.clip_use_speech.checked;
  b.clip_payoff_first = f.clip_payoff_first.checked; b.clip_loop_end = f.clip_loop_end.checked;
  try { await api("/api/smartlen", { method: "PUT", body: b }); m.className = "msg ok"; m.textContent = "Saved."; }
  catch (err) { m.className = "msg err"; m.textContent = err.message; }
});
let HL = null;
async function loadHookLib() {
  const d = await api("/api/hooklib").catch((e) => toast(e.message, true));
  if (!d) return;
  HL = d;
  const sel = $("#hlGrp"), keep = sel.value;
  sel.innerHTML = d.themes.map((t) => `<option value="${esc(t.grp)}">${esc(t.grp)} (${d.hooks.filter((h) => h.grp === t.grp).length})</option>`).join("");
  sel.value = keep && d.themes.some((t) => t.grp === keep) ? keep : (d.themes[0] || {}).grp;
  const sigOpts = (cur) => Object.keys(d.signals).map((k) => `<option value="${k}" ${k === cur ? "selected" : ""}>${k}</option>`).join("");
  $("#hlNewSig").innerHTML = sigOpts("any");
  $("#hlOn").checked = d.on; $("#hlListOn").checked = d.list_on !== false; $("#hlDays").value = d.repeat_days; $("#hlLoud").value = d.loud_db;
  renderHookLib();
}
function renderHookLib() {
  const g = $("#hlGrp").value, t = HL.themes.find((x) => x.grp === g) || {};
  $("#hlTheme").value = t.theme || ""; $("#hlThemeOn").checked = t.enabled !== 0; $("#hlNewGrp").value = g || "";
  const sigOpts = (cur) => Object.keys(HL.signals).map((k) => `<option value="${k}" ${k === cur ? "selected" : ""}>${k}</option>`).join("");
  const rows = HL.hooks.filter((h) => h.grp === g).map((h) => `<tr data-id="${h.id}">
    <td><input class="hlT" maxlength="48" value="${esc(h.text)}"></td><td><select class="hlS">${sigOpts(h.signal)}</select></td>
    <td><input class="hlE" type="checkbox" ${h.enabled ? "checked" : ""} title="enabled"></td>
    <td><button class="btn small hlSave" type="button">Save</button> <button class="btn small danger hlDel" type="button">Delete</button></td></tr>`).join("");
  $("#hlList").innerHTML = `<table><thead><tr><th>Hook</th><th>Signal</th><th>On</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
}
$("#hlGrp")?.addEventListener("change", renderHookLib);
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest("#hlList .hlSave, #hlList .hlDel, #hlAdd, #hlThemeSave, #hlSaveSet");
  if (!b) return;
  const m = $("#hlMsg");
  try {
    if (b.id === "hlAdd") await api("/api/hooklib", { method: "POST", body: { text: $("#hlNewText").value, signal: $("#hlNewSig").value, grp: $("#hlNewGrp").value } });
    else if (b.id === "hlThemeSave") await api("/api/hooklib/theme", { method: "PUT", body: { grp: $("#hlGrp").value, theme: $("#hlTheme").value, enabled: $("#hlThemeOn").checked } });
    else if (b.id === "hlSaveSet") await api("/api/hooklib/settings", { method: "PUT", body: { on: $("#hlOn").checked, list_on: $("#hlListOn").checked, hook_repeat_days: $("#hlDays").value, hook_loud_db: $("#hlLoud").value } });
    else {
      const tr = b.closest("tr"), id = tr.dataset.id;
      if (b.classList.contains("hlDel")) { if (!(await confirmBox("Delete this hook?"))) return; await api(`/api/hooklib/${id}`, { method: "DELETE" }); }
      else await api(`/api/hooklib/${id}`, { method: "PUT", body: { text: tr.querySelector(".hlT").value, signal: tr.querySelector(".hlS").value, enabled: tr.querySelector(".hlE").checked, grp: $("#hlGrp").value } });
    }
    m.className = "msg ok"; m.textContent = "Saved."; if (b.id === "hlAdd") $("#hlNewText").value = "";
    loadHookLib();
  } catch (err) { m.className = "msg err"; m.textContent = err.message; }
});
const LP_NAMES = { split: "Split", blur: "Blurred", centre: "Centre crop", face: "Face-follow" };
async function loadLayoutProfiles() {
  const d = await api("/api/layoutprof").catch(() => null);
  if (!d) return;
  const v = Date.now();
  $("#lpList").innerHTML = d.streamers.filter((s) => s.permission).map((s) => {
    const p = s.profile;
    const st = !p ? '<span class="badge off">NO PROFILE</span>' : p.status === "confirmed" ? '<span class="badge ok">CONFIRMED</span>'
      : p.status === "flagged" ? '<span class="badge live">FLAGGED</span>' : '<span class="badge no">AUTO: please confirm</span>';
    return `<div class="lprow" data-slot="${s.slot}"><div class="row between"><b>${esc(s.streamer)}</b> ${st}
      <span class="small muted">${p ? esc(LP_NAMES[p.layout] || p.layout) + " · " + esc(p.layout_why || "") : s.has_recording ? "" : "no recordings on this PC yet"}</span></div>
      ${p ? `<p class="small">${esc((p.details || {}).borders || "")}. Focus ${p.focus_x} (${esc((p.details || {}).focus_why || "")})${p.flag ? `<br><span class="err">${esc(p.flag)}</span>` : ""}</p>` : ""}
      ${s.before ? `<div class="row tight"><img class="lpimg" src="/api/layoutprof/${s.slot}/before.jpg?v=${v}" alt="before"><img class="lpimg tall" src="/api/layoutprof/${s.slot}/after.jpg?v=${v}" alt="after"></div>` : ""}
      <div class="row tight">
        <button class="btn small lpDet" type="button" ${s.has_recording ? "" : "disabled"}>${s.job ? "Detecting..." : p ? "Detect again" : "Detect"}</button>
        ${p ? `<label class="inline small">Layout <select class="lpLay">${Object.entries(LP_NAMES).map(([k, n]) => `<option value="${k}" ${p.layout === k ? "selected" : ""}>${n}</option>`).join("")}</select></label>
        <label class="inline small">Focus <input class="lpFocus" type="range" min="0" max="1" step="0.05" value="${p.focus_x}"></label>
        <button class="btn small lpSave" type="button">Save + preview</button><button class="btn small primary lpOk" type="button">Confirm</button>` : ""}
      </div></div>`;
  }).join("") || '<p class="muted small">Tick Permission confirmed for a streamer first.</p>';
}
$("#lpReload")?.addEventListener("click", loadLayoutProfiles);
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest(".lpDet, .lpSave, .lpOk");
  if (!b) return;
  const row = b.closest(".lprow"), slot = row.dataset.slot;
  try {
    if (b.classList.contains("lpDet")) { await api(`/api/layoutprof/${slot}/detect`, { method: "POST" }); toast("Detection added to the queue (about 30-60 s)."); pollJobs(); }
    else {
      const body = { focus_x: row.querySelector(".lpFocus").value, layout: row.querySelector(".lpLay").value };
      if (b.classList.contains("lpOk")) body.confirm = true;
      await api(`/api/layoutprof/${slot}`, { method: "PUT", body }); toast(body.confirm ? "Profile confirmed." : "Saved; preview updated.");
    }
    loadLayoutProfiles();
  } catch (err) { toast(err.message, true); }
});
async function loadWords() {
  const d = await api("/api/wordlists").catch(() => null);
  if (!d) return;
  $("#wordLists").innerHTML = Object.entries(d.lists).map(([k, v]) => `<label>Your own list: ${esc(d.names[k])} <textarea class="wl" data-k="${k}" rows="2">${esc(v)}</textarea></label>`).join("");
  const L = d.learned || {};
  $("#wordLearned").innerHTML = L.updated
    ? `<p><b>Learned from your clips</b> (${L.from_good} strong vs ${L.from_weak} weak moments, ${new Date(L.updated * 1000).toLocaleString()}):<br>
       Excitement: ${esc((L.excite || []).join(", ") || "none yet")}<br>Laughter: ${esc((L.laugh || []).join(", ") || "none yet")}</p>`
    : '<p class="muted">Nothing learned yet: the studio learns after it has a few scored clips.</p>';
}
$("#wordSave")?.addEventListener("click", async () => {
  const b = {}; $$("#wordLists .wl").forEach((t) => (b[t.dataset.k] = t.value));
  try { await api("/api/wordlists", { method: "PUT", body: b }); $("#wordMsg").className = "msg ok"; $("#wordMsg").textContent = "Saved."; }
  catch (e) { $("#wordMsg").className = "msg err"; $("#wordMsg").textContent = e.message; }
});
function renderHealth(d) {
  const h = d.health; if (!h) return;
  $("#liveHealth").innerHTML = h.ok ? '<span class="ok-text">New recordings allowed.</span>'
    : `<span class="err">New recordings PAUSED: ${esc(h.reasons.join("; "))}. Running recordings keep going.</span>`;
}
$("#startAll")?.addEventListener("click", async () => {
  try { const r = await api("/api/live/start_all", { method: "POST" }); toast(`Started: ${r.started.join(", ") || "none"}` + (r.skipped.length ? `. Not started: ${r.skipped.join(" | ")}` : "")); loadLive(); }
  catch (e) { toast(e.message, true); }
});
$("#stopAll")?.addEventListener("click", async () => {
  if (!(await confirmBox("Stop ALL live recordings? (Recordings so far are kept.)"))) return;
  try { const r = await api("/api/live/stop_all", { method: "POST" }); toast(`Stopped: ${r.stopped.join(", ") || "none"}`); loadLive(); }
  catch (e) { toast(e.message, true); }
});
const HW_KEYS = ["live_max", "jobs_parallel", "ffmpeg_threads", "pause_ram_mb", "pause_cpu_pct", "connection_mbps", "queue_max_live"];
let HW_FS_DEF = [];
$("#hwFsReset")?.addEventListener("click", () => { $("#hwForm").fullscreen_never.value = HW_FS_DEF.join("\n"); $("#hwMsg").className = "msg"; $("#hwMsg").textContent = "Default list put back. Press Save."; });
async function loadHardware() {
  const d = await api("/api/hardware").catch(() => null);
  if (!d) return;
  const f = $("#hwForm"); HW_KEYS.forEach((k) => (f[k].value = d.settings[k]));
  const fs = d.fullscreen || {}; HW_FS_DEF = fs.defaults || [];
  f.heavy_wait_fullscreen.checked = !!fs.wait; f.fullscreen_never.value = (fs.never || []).join("\n");
  const nw = fs.now || {};
  $("#hwFsNow").textContent = nw.name ? `Right now in front: ${nw.name} (${nw.game ? "counts as a game or video: big renders wait" : nw.never ? "on the never list: does not count" : "not a game or video: does not count"}).` : "";
  const x = d.detected, h = d.health;
  $("#hwInfo").innerHTML = `This PC: ${x.threads} CPU threads, ${x.ram_gb} GB RAM, ${x.disk_free_gb ?? "N/A"} GB free on the recordings disk.
    Suggested for it: ${d.defaults.live_max} recordings, ${d.defaults.jobs_parallel} job(s) at once. Running now: ${d.threads_running} job thread(s).
    Disk: ${h.disk.gb_per_hour} GB/hour now, ${h.disk.hours_left == null ? "N/A" : h.disk.hours_left + " h"} until the stop limit.
    ${h.ok ? "" : `<br><span class="err">New recordings paused: ${esc(h.reasons.join("; "))}</span>`}`;
}
$("#hwForm")?.addEventListener("submit", async (e) => {
  e.preventDefault(); const f = e.target, b = {}; HW_KEYS.forEach((k) => (b[k] = f[k].value));
  b.heavy_wait_fullscreen = f.heavy_wait_fullscreen.checked; b.fullscreen_never = f.fullscreen_never.value;
  try { const r = await api("/api/hardware", { method: "PUT", body: b }); $("#hwMsg").className = "msg ok"; $("#hwMsg").textContent = "Saved. " + (r.note || ""); loadHardware(); }
  catch (err) { $("#hwMsg").className = "msg err"; $("#hwMsg").textContent = err.message; }
});
$("#sSearch")?.addEventListener("input", () => loadStreamers(true));
$("#sSort")?.addEventListener("change", () => loadStreamers(true));
async function loadUpdate() {
  const d = await api("/api/update").catch(() => null);
  if (!d) return;
  $("#updInfo").textContent = d.ok ? `Version ${d.head || "N/A"} · ${d.remote ? "linked to GitHub" : "no GitHub link yet"}` : d.why;
  $("#updCheck").disabled = !d.ok || !d.remote;
  $("#updAuto").checked = !!d.auto;
  const la = d.last_auto;
  $("#updPending").innerHTML = (d.pending ? `<span class="warn-text">New version ready (${d.pending.behind}): ${esc(d.pending.notes.join(" | "))}. ${d.auto ? "It installs automatically the next time you start the studio." : "Press Check for updates to install it."}</span><br>` : "")
    + (la ? `<span class="muted">Last automatic update: ${new Date(la.t * 1000).toLocaleString()}: ${esc(la.message)}</span>` : "");
}
$("#updAuto")?.addEventListener("change", async (ev) => {
  try { await api("/api/update/auto", { method: "PUT", body: { on: ev.target.checked } }); toast(ev.target.checked ? "Updates install automatically when the studio starts." : "Automatic updates are off."); loadUpdate(); }
  catch (e) { ev.target.checked = !ev.target.checked; toast(e.message, true); }
});
// Once after the studio opens: say if it updated itself at this start, or if a new version is waiting.
var updNoticeDone = false;   // var: showPage may run before this line
async function updateNotice() {
  if (updNoticeDone) return;
  updNoticeDone = true;
  const d = await api("/api/update").catch(() => null);
  if (!d) return;
  const la = d.last_auto;
  if (la && !la.seen && Date.now() / 1000 - la.t < 86400) {
    toast(la.ok ? `The studio updated itself: ${la.message}` : `Automatic update skipped: ${la.message}`, !la.ok);
    api("/api/update/seen", { method: "POST" }).catch(() => {});
  }
}
let updNotes = null;
$("#updCheck")?.addEventListener("click", async () => {
  const m = $("#updMsg"); m.className = "msg"; m.textContent = "Checking...";
  try {
    const c = await api("/api/update/check", { method: "POST" });
    updNotes = c;
    m.className = "msg ok"; m.textContent = c.behind ? `${c.behind} new version(s): ${c.notes.join(" | ")}${c.needs_packages ? " (installs new packages)" : ""}` : "Up to date.";
    $("#updApply").classList.toggle("hidden", !c.behind);
  } catch (e) { m.className = "msg err"; m.textContent = e.message; }
});
$("#updApply")?.addEventListener("click", async () => {
  const c = updNotes || {};
  if (!(await confirmBox(`Apply ${c.behind} update(s)? Your database is backed up first and a failed update is rolled back.${c.needs_packages ? " New Python packages will be installed from pypi.org." : ""}`))) return;
  const m = $("#updMsg"); m.className = "msg"; m.textContent = "Updating (backup, download, self-test)...";
  try { const r = await api("/api/update/apply", { method: "POST", body: { confirm: true } }); m.className = "msg ok"; m.textContent = r.message; $("#updApply").classList.add("hidden"); }
  catch (e) { m.className = "msg err"; m.textContent = e.message; }
});
async function loadDoctor() {
  try {
    const d = await api("/api/doctor");
    const rows = d.items.map((i) => `<tr><td>${i.ok ? '<span class="badge ok">OK</span>' : i.required ? '<span class="badge live">MISSING</span>' : '<span class="badge wait">missing</span>'}</td>
      <td><b>${esc(i.name)}</b><br><span class="muted small">for ${esc(i.what_for)}${i.required ? "" : " (optional)"}</span></td>
      <td class="small">${i.ok ? "" : esc(i.how)}</td></tr>`).join("");
    const pc = d.pc ? `<p class="${d.pc.ok ? "small" : "bad small"}"><b>PC check:</b> ${esc(d.pc.text)}</p>` : "";
    $("#doctorList").innerHTML = pc + `<table class="tbl"><tbody>${rows}</tbody></table>` +
      (d.missing_required.length ? `<p class="bad small">Needed before the studio works fully: ${esc(d.missing_required.join(", "))}</p>` : '<p class="small">All needed tools found.</p>');
  } catch (e) { $("#doctorList").textContent = "Tools check failed: " + e.message; }
}
$("#doctorBtn")?.addEventListener("click", loadDoctor);
let startupOn = false;
async function loadStartup() {
  const d = await api("/api/startup").catch((e) => toast(e.message, true));
  if (!d) return;
  startupOn = d.exists;
  $("#startupInfo").innerHTML = d.exists ? `<span class="ok-text">ON.</span> Shortcut: ${esc(d.path)}`
    : `OFF. The shortcut would be created here: ${esc(d.path)} (runs ${esc(d.target)})`;
  $("#startupBtn").textContent = d.exists ? "Remove shortcut" : "Create startup shortcut";
  $("#startupBtn").className = d.exists ? "btn danger" : "btn primary";
}
$("#startupBtn").onclick = async () => {
  const q = startupOn ? "Remove the startup shortcut? The studio will no longer start when you log in."
    : "Create a shortcut in your Windows Startup folder so the studio starts (minimized) when you log in? You can remove it any time here.";
  if (!(await confirmBox(q))) return;
  try {
    await api("/api/startup", { method: "POST", body: { on: !startupOn } });
    $("#startupMsg").className = "msg"; $("#startupMsg").textContent = startupOn ? "Removed." : "Created.";
  } catch (err) { $("#startupMsg").className = "err"; $("#startupMsg").textContent = err.message; }
  loadStartup();
};

// ---------- start ----------
(async () => {
  try {
    const s = await api("/api/state");
    if (s.logged_in) { CSRF = s.csrf; enterApp(); } else showAuth(s.setup);
  } catch (err) { document.body.textContent = err.message; }
})();
