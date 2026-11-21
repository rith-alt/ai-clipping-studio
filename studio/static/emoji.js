"use strict";
// Emoji picker (2026-11-21): a small button next to the hook / caption / text boxes. Search, recent, categories.
// The pictures are the studio's own bundled images (Twemoji or Noto Color Emoji), the same ones the preview and
// the final video use. Typing emoji with the Windows emoji panel (Win + .) works too: the boxes take them as text.
(function () {
  const RECENT_KEY = "cs_emoji_recent";
  const GROUP_ICON = { "Smileys & Emotion": "1f600", "People & Body": "1f44b", "Animals & Nature": "1f43b", "Food & Drink": "1f354",
    "Travel & Places": "1f697", "Activities": "26bd", "Objects": "1f4a1", "Symbols": "2764", "Flags": "1f3c1" };
  let data = null, loading = null, box = null, target = null, tab = "recent";

  const styleList = () => Object.entries(data.styles).sort((a, b) => (a[0] === "twemoji" ? -1 : b[0] === "twemoji" ? 1 : 0));   // Twemoji (default) first
  const imgUrl = (k) => `/emoji/${data ? data.style : "twemoji"}/${k}.png`;
  const recent = () => { try { return JSON.parse(localStorage.getItem(RECENT_KEY) || "[]").slice(0, 32); } catch { return []; } };
  const addRecent = (k, ch) => { const r = recent().filter((x) => x[0] !== k); r.unshift([k, ch]); try { localStorage.setItem(RECENT_KEY, JSON.stringify(r.slice(0, 32))); } catch { /* full */ } };

  async function load(force) {
    if (data && !force) return data;
    if (!loading || force) loading = api("/api/emoji").then((d) => { data = d; data.byKey = new Map(d.items.map((x) => [x[0], x])); return d; }).finally(() => (loading = null));
    return loading;
  }

  function insert(el, ch) {
    const s = el.selectionStart ?? el.value.length, e = el.selectionEnd ?? el.value.length;
    el.focus();
    el.value = el.value.slice(0, s) + ch + el.value.slice(e);
    const p = s + ch.length;
    try { el.setSelectionRange(p, p); } catch { /* number inputs */ }
    el.dispatchEvent(new Event("input", { bubbles: true }));    // the page reacts as if you typed it (preview, undo)
  }

  function cell(it) {
    const b = document.createElement("button");
    b.type = "button"; b.className = "emo-cell"; b.title = it[2] || ""; b.dataset.k = it[0]; b.dataset.ch = it[1];
    const im = document.createElement("img"); im.loading = "lazy"; im.alt = it[1]; im.src = imgUrl(it[0]); im.draggable = false;
    b.appendChild(im);
    return b;
  }

  function grid() {
    const g = box.querySelector(".emo-grid"), q = box.querySelector(".emo-search").value.trim().toLowerCase();
    g.textContent = "";
    let list;
    if (q) {
      const words = q.split(/\s+/);
      list = data.items.filter((x) => !x[4] && words.every((w) => x[2].toLowerCase().includes(w) || data.groups[x[3]].toLowerCase().includes(w))).slice(0, 240);
    } else if (tab === "recent") {
      list = recent().map(([k, ch]) => data.byKey.get(k) || [k, ch, "", 0, 0]);
    } else {
      const gi = data.groups.indexOf(tab);
      list = data.items.filter((x) => x[3] === gi && !x[4]);
    }
    if (!list.length) {
      const p = document.createElement("p"); p.className = "muted small emo-none";
      p.textContent = q ? "No emoji found. Try another word." : "Emoji you pick show up here.";
      g.appendChild(p);
    }
    const frag = document.createDocumentFragment();
    list.forEach((it) => frag.appendChild(cell(it)));
    g.appendChild(frag);
    g.scrollTop = 0;
    box.querySelectorAll(".emo-tab").forEach((t) => t.classList.toggle("active", !q && t.dataset.tab === tab));
  }

  function build() {
    box = document.createElement("div");
    box.className = "emo-pop hidden"; box.setAttribute("role", "dialog"); box.setAttribute("aria-label", "Emoji");
    box.innerHTML = `<div class="emo-head"><input class="emo-search" placeholder="Search emoji (e.g. fire, laugh, heart)" autocomplete="off" spellcheck="false" aria-label="Search emoji">
      <select class="emo-style" aria-label="Emoji style" title="How emoji look in the preview and the final video"></select></div>
      <div class="emo-tabs" role="tablist"></div><div class="emo-grid"></div>
      <p class="emo-foot muted small">Tip: Windows key + . opens the Windows emoji panel too.</p>`;
    document.body.appendChild(box);
    box.addEventListener("keydown", (ev) => {
      ev.stopPropagation();                               // editor / Review shortcut keys stay quiet while you search
      if (ev.key === "Escape") { ev.preventDefault(); close(true); }
      else if (ev.key === "Enter" && ev.target.classList.contains("emo-search")) { ev.preventDefault(); const f = box.querySelector(".emo-cell"); if (f) f.click(); }
    });
    box.addEventListener("click", (ev) => {
      const c = ev.target.closest(".emo-cell");
      if (c && target) { insert(target, c.dataset.ch); addRecent(c.dataset.k, c.dataset.ch); if (!ev.shiftKey) close(false); return; }
      const t = ev.target.closest(".emo-tab");
      if (t) { tab = t.dataset.tab; box.querySelector(".emo-search").value = ""; grid(); }
    });
    box.querySelector(".emo-search").addEventListener("input", grid);
    box.querySelector(".emo-style").addEventListener("change", async (ev) => {
      try { await api("/api/emoji/style", { method: "PUT", body: { style: ev.target.value } }); await load(true); fill(); grid(); syncStyleSelect();
        toast(`Emoji style: ${data.styles[data.style]}. The preview and new videos use it.`);
        document.dispatchEvent(new CustomEvent("emojistyle"));
      } catch (e) { toast(e.message, true); }
    });
    document.addEventListener("mousedown", (ev) => { if (box && !box.classList.contains("hidden") && !box.contains(ev.target) && !ev.target.closest(".emo-btn")) close(false); });
    window.addEventListener("resize", () => close(false));
  }

  function fill() {
    const sel = box.querySelector(".emo-style");
    sel.innerHTML = styleList().map(([k, n]) => `<option value="${k}">${esc(n)}</option>`).join("");
    sel.value = data.style;
    box.querySelector(".emo-foot").textContent = (data.style === "twemoji"
      ? "Twemoji graphics by Twitter, Inc. and contributors, CC-BY 4.0. " : "Noto Color Emoji by Google, OFL 1.1. ")
      + "Tip: Windows key + . opens the Windows emoji panel too.";
    const tabs = box.querySelector(".emo-tabs");
    tabs.textContent = "";
    const mk = (key, title, icon) => {
      const b = document.createElement("button"); b.type = "button"; b.className = "emo-tab"; b.dataset.tab = key; b.title = title; b.setAttribute("aria-label", title);
      if (icon) { const im = document.createElement("img"); im.src = imgUrl(icon); im.alt = ""; b.appendChild(im); } else b.textContent = "Recent";
      tabs.appendChild(b);
    };
    mk("recent", "Recently used", "1f552");
    data.groups.filter((g) => g !== "Component").forEach((g) => mk(g, g, GROUP_ICON[g]));
  }

  function place(btn) {
    const r = rectZ(btn), W = window.innerWidth / zf(), H = window.innerHeight / zf();
    const w = Math.min(360, W - 16), h = Math.min(400, H - 16);
    box.style.width = w + "px"; box.style.height = h + "px";
    let top = r.bottom + 6; if (top + h > H - 8) top = Math.max(8, r.top - h - 6);
    box.style.left = Math.max(8, Math.min(W - w - 8, r.right - w)) + "px"; box.style.top = top + "px";
  }

  async function open(btn, el) {
    if (!box) build();
    if (!box.classList.contains("hidden") && target === el) { close(true); return; }
    target = el;
    try { await load(); } catch (e) { toast(e.message, true); return; }
    fill();
    if (tab === "recent" && !recent().length) tab = "Smileys & Emotion";
    box.querySelector(".emo-search").value = "";
    grid(); place(btn);
    box.classList.remove("hidden");
    box.querySelector(".emo-search").focus();
  }

  function close(refocus) {
    if (!box || box.classList.contains("hidden")) return;
    box.classList.add("hidden");
    if (refocus && target) target.focus();
  }

  // A small emoji button right after an input / textarea (call again after the page re-draws it: it is only added once).
  function attach(el) {
    if (!el || el.dataset.emo) return;
    el.dataset.emo = "1";
    const wrap = document.createElement("span"); wrap.className = "emo-wrap" + (el.tagName === "TEXTAREA" ? " ta" : "");
    el.parentNode.insertBefore(wrap, el);
    wrap.appendChild(el);
    const b = document.createElement("button");
    b.type = "button"; b.className = "emo-btn"; b.title = "Add an emoji (or press Windows key + .)"; b.setAttribute("aria-label", "Add an emoji");
    const im = document.createElement("img"); im.src = "/emoji/twemoji/1f600.png"; im.alt = ""; b.appendChild(im);
    b.addEventListener("mousedown", (ev) => ev.preventDefault());     // keep the text box's cursor where it is
    b.addEventListener("click", (ev) => { ev.preventDefault(); ev.stopPropagation(); open(b, el); });
    wrap.appendChild(b);
  }

  async function syncStyleSelect() {
    const s = document.getElementById("emojiStyle");
    if (!s) return;
    try { await load(true); } catch { return; }      // fresh: the style may have been changed on another device
    if (!s.options.length) s.innerHTML = styleList().map(([k, n]) => `<option value="${k}">${esc(n)}</option>`).join("");
    s.value = data.style;
    if (!s.dataset.wired) {
      s.dataset.wired = "1";
      s.addEventListener("change", async () => {
        try { await api("/api/emoji/style", { method: "PUT", body: { style: s.value } }); await load(true);
          if (box) { fill(); } toast(`Emoji style: ${data.styles[data.style]}. The preview and new videos use it.`);
          document.dispatchEvent(new CustomEvent("emojistyle"));
        } catch (e) { toast(e.message, true); }
      });
    }
  }

  // Counting for the hook boxes: an emoji (with skin tone / ZWJ parts / flag) counts as ONE emoji.
  const EMO_RE = /\p{RI}\p{RI}|(?:\p{Extended_Pictographic}|[#*0-9]️?⃣)(?:️|\p{EMod}|‍\p{Extended_Pictographic}️?\p{EMod}?|[\u{E0020}-\u{E007F}])*/gu;
  function hookOk(val) {               // same rule as the studio: letters ! ? . , ' - plus emoji (each = 2 of 40)
    const t = val.trim(); if (!t) return true;
    const n = (t.match(EMO_RE) || []).length;
    const letters = t.replace(EMO_RE, " ").replace(/\s+/g, " ").trim();
    if (n > 8 || letters.length + 2 * n > 40) return false;
    return !letters || (/^[A-Za-z0-9 !?.,'’\-]+$/.test(letters) && !letters.startsWith("-"));
  }

  window.EmojiPicker = { attach, close, syncStyleSelect, hookOk };
})();
