"""Hooks v2: three hook options per clip in the clip's channel style, every one backed by a real signal.

Signals (nothing else is used): chat's most repeated words/emotes in the spike, how much louder chat was (x normal),
the transcript (whisper.cpp), measured motion of the footage, the game (Twitch category), the streamer name and
where the moment sits in the clip. Templates are local rules. An option whose signal is missing is never made, and
the GROUNDING CHECK re-checks every option against the signals before it can be used.

Also here: hook placement (cover as little gameplay/HUD as possible), the optional cold open, the optional sound
cue from your own sound-effect folder, and the first-frame check (reported, never silently "fixed").
Placement rules for the safe zone come from OpenShorts hook_placement.py (MIT): keep out of the top ~6% and the
bottom ~20% (platform UI) and off the caption band.
"""
import json
import random
import re
import subprocess
from pathlib import Path

import jobs
import store

ALLOWED = re.compile(r"[^A-Za-z0-9 !?.,’\-]")
MIN_WORDS, MAX_WORDS, MAX_CHARS = 2, 6, 32
CHECK_MAX_WORDS, CHECK_MAX_CHARS = 7, 40      # first-frame check: your 2026 list has a few 7-word / 35-char hooks
SURPRISE_RE = re.compile(r"\b(what|no way|oh my god|wait|how|bro|dude|holy)\b", re.I)
TIP_RE = re.compile(r"\b(tips?|tricks?|how to)\b", re.I)     # not "make sure": that is usually a game callout
HOOK_BLOCK = re.compile(r"^(ass|asses|booty|sexy|sex|kill|die|dead|damn|hell|stupid|retarded|gay)$", re.I)
HIDDEN_RE = re.compile(r"\b(hidden|secrets?|easter eggs?|nobody knows)\b", re.I)
MISS_RE = re.compile(r"\b(most people|nobody|no one|everyone misses|people miss|you missed)\b", re.I)
THEORY_RE = re.compile(r"\b(theor(y|ies))\b", re.I)
DYK_RE = re.compile(r"\bdid you know\b", re.I)
SFX_EXT = {".wav", ".mp3", ".ogg", ".flac", ".m4a"}
SETTINGS = {"hook_cold_open": False, "hook_sfx": True, "sfx_dir": "", "sfx_volume_db": -8}


def settings():
    return {k: store.get_setting(k, v) for k, v in SETTINGS.items()}


def parse_settings(src):
    out = {"hook_cold_open": bool(src.get("hook_cold_open")), "hook_sfx": bool(src.get("hook_sfx"))}
    d = str(src.get("sfx_dir", "")).strip().strip('"')
    if d and not (Path(d).is_absolute() and Path(d).is_dir()):
        raise store.Bad("Sound-effect folder: enter a full path to a folder that exists, or leave it empty.")
    out["sfx_dir"] = d
    try:
        v = int(src.get("sfx_volume_db"))
    except (TypeError, ValueError):
        raise store.Bad("Sound volume must be a whole number (dB).")
    if not -30 <= v <= 0:
        raise store.Bad("Sound volume must be between -30 and 0 dB.")
    out["sfx_volume_db"] = v
    return out


def clean(text):
    t = re.sub(r"\s+", " ", ALLOWED.sub("", text.replace("'", "’"))).strip().upper()
    return t


SHORT_GAMES = {"GRAND THEFT AUTO VI": "GTA 6", "GRAND THEFT AUTO V": "GTA 5", "TOM CLANCYS RAINBOW SIX SIEGE": "R6",
               "RAINBOW SIX SIEGE": "R6 SIEGE", "COUNTER-STRIKE": "CS2", "LEAGUE OF LEGENDS": "LEAGUE"}


def short_game(name):
    g = clean(name or "")
    return SHORT_GAMES.get(g, g if len(g) <= 14 else "")


# ===================== signals =====================
def signals_from_facts(f, motion=None, peak_pos=None, loud_db=None):
    return {"msgs": f.get("msgs") or 0, "x": f.get("x") or 0, "base": f.get("base"), "top": f.get("top") or [],
            "transcript": f.get("transcript") or "", "words": f.get("words") or [], "game": f.get("game") or "",
            "display": f.get("display") or "", "motion": motion, "peak_pos": peak_pos,
            "streamer": f.get("streamer") or "", "loud_db": loud_db, "duration": f.get("duration")}


def signals_from_event(ev, game, display, peak_pos, streamer=None, loud_db=None):
    return {"msgs": ev.get("msgs") or 0, "x": ev.get("x") or 0, "base": ev.get("baseline"), "top": ev.get("top") or [],
            "transcript": "", "words": [], "game": game or "", "display": display or "", "motion": None,
            "peak_pos": peak_pos, "streamer": streamer or ev.get("streamer") or (display or "").lower(),
            "loud_db": loud_db}


def _share(sig, rx):
    hits = [(w, n) for w, n in sig["top"] if rx.match(w)]
    return sum(n for _, n in hits) / max(1, sig["msgs"]), hits


def _quotes(sig, max_words=MAX_WORDS, reactions_only=True):
    """Short phrases really said (whisper words with confidence >= 0.55). As a hook only reactions (! or ?) with
    3+ words and no crude words: a calm sentence out of context reads like a claim, not a quote."""
    import publish
    words = sig["words"]
    low = {re.sub(r"[^\w']", "", w["w"]).lower() for w in words if w.get("p") is not None and w["p"] < 0.55}
    out = []
    for sent in re.split(r"(?<=[.!?])\s+", sig["transcript"].strip()):
        sent = sent.strip(" -\"'")
        ws = [re.sub(r"[^\w']", "", w).lower() for w in sent.split()]
        if not 3 <= len(ws) <= max_words or any(w in low for w in ws):
            continue
        if any(publish.SWEAR.search(w) or HOOK_BLOCK.match(w) for w in ws) or len(set(ws)) < 0.7 * len(ws):
            continue
        if reactions_only and not sent.endswith(("!", "?")):
            continue
        out.append((2 if sent.endswith("!") else 1 if sent.endswith("?") else 0, sent))
    out.sort(key=lambda x: -x[0])
    return [s for _, s in out]


# ===================== options per channel style =====================
def options(sig, channel_id=None):
    """List of {"text", "support"} (best first). Channel 1 Cinematics, 2 Funny, 3 Secrets, None = Unsorted."""
    import hooks_v4
    if hooks_v4.enabled():                 # hook list 2026 (your list, editable in Settings; setting hook_list_on)
        try:
            return hooks_v4.options(sig, channel_id, sig.get("streamer"))
        except Exception as e:
            print(f"[hooks] hook list 2026 failed, Hooks v3 used: {e}")
    import hooks_v3
    if hooks_v3.enabled():                 # v3: curiosity / stake / detail, each backed by a signal (setting)
        return hooks_v3.options(sig, channel_id, sig.get("streamer"))
    import live
    import channels
    cats = {name: rx for name, rx, _ in live.CATEGORIES}
    x, msgs = sig["x"], sig["msgs"]
    spike = x >= live.SPIKE_X and msgs >= 5
    laugh, laugh_hits = _share(sig, cats["laugh"])
    shock, shock_hits = _share(sig, cats["shock"])
    hype, hype_hits = _share(sig, cats["hype"])
    words_str = lambda hits: ", ".join(f"{w} ({n})" for w, n in hits[:3])  # noqa: E731
    spam = next(((w, n) for w, n in sig["top"] if n >= 5 and n / max(1, msgs) >= 0.2
                 and re.fullmatch(r"[A-Z0-9]{1,14}", w)), None)
    game = short_game(sig["game"])
    who = clean(sig["display"])
    text = sig["transcript"]
    mot = sig["motion"]
    calm = mot is not None and channels.STILL <= mot < channels.CALM
    late = sig["peak_pos"] is not None and sig["peak_pos"] >= 8
    o = []

    def add(t, why):
        t = clean(t)
        if not t.endswith("?") and not t.endswith("!"):
            t = t.rstrip(".")
        o.append({"text": t, "support": why})

    if channel_id == 2 or channel_id is None:              # Funny / Unsorted: reactions, chat's own words
        if spike and laugh >= 0.15:
            add("CHAT LOST IT", f"laugh words {words_str(laugh_hits)} = {laugh:.0%} of {msgs} messages; chat {x}x normal")
        if spike and shock >= 0.15:
            sur = SURPRISE_RE.findall(text)
            if sur and who:
                add(f"{who} DID NOT SEE THAT COMING",
                    f"chat shock words {words_str(shock_hits)} = {shock:.0%}; transcript says '{sur[0]}'")
            add("CHAT COULD NOT BELIEVE IT", f"shock words {words_str(shock_hits)} = {shock:.0%} of {msgs} messages")
        if spike and hype >= 0.15:
            add("CHAT WENT CRAZY", f"hype words {words_str(hype_hits)} = {hype:.0%}; chat {x}x normal")
        if spam:
            add(f"CHAT SPAMMED {spam[0]}", f"'{spam[0]}' in {spam[1]} of {msgs} messages")
        for q in _quotes(sig, 6)[:1]:
            add(q, f"said in the clip: \"{q}\" (transcript, confident words only)")
            o[-1]["quote"] = q
        if spike and x >= 3:
            add(f"CHAT GOT {int(x)}X LOUDER",
                f"{msgs} messages in 10 s vs normal {sig['base']} ({x}x)" if sig["base"] is not None else
                f"{msgs} messages in 10 s, {x}x the surrounding chat (chat-clips-safe method)")
    if channel_id == 3:                                     # Secrets: only when the transcript really says it
        for rx, tmpl in ((DYK_RE, "DID YOU KNOW?"), (MISS_RE, "MOST PLAYERS MISS THIS"),
                         (HIDDEN_RE, f"A HIDDEN {game or 'GAME'} DETAIL"),
                         (TIP_RE, f"QUICK {game + ' ' if game else ''}TIP"),
                         (THEORY_RE, f"{who + 's' if who else 'A'} THEORY")):
            m = rx.search(text)
            if m:
                add(tmpl, f"transcript says '{m.group(0)}'")
        for q in _quotes(sig, 6, reactions_only=False):
            if TIP_RE.search(q) or HIDDEN_RE.search(q) or THEORY_RE.search(q) or DYK_RE.search(q):
                add(q, f"tip/secret sentence said in the clip: \"{q}\"")
                o[-1]["quote"] = q
                break
    if channel_id == 1:                                     # Cinematics: only when the footage is really calm
        if calm:
            add("LOOK AT THIS DETAIL", f"calm footage: motion {mot} (calm = {channels.STILL}-{channels.CALM})")
            if game:
                add(f"{game} UP CLOSE", f"stream category '{sig['game']}' and calm footage (motion {mot})")
            add("JUST WATCH THIS", f"calm footage (motion {mot})")
    if late and spike and o:
        add("WAIT FOR IT", f"chat reacted {sig['peak_pos']:.0f} s into the clip ({x}x normal), not at the start")
    data = ground(o, sig)
    try:
        import hooklib
        lib = hooklib.options(sig, channel_id, sig.get("streamer"), n=3,
                              seed=f"{sig.get('streamer')}{sig.get('msgs')}{sig.get('x')}{len(sig.get('transcript') or '')}")
    except Exception as e:
        print(f"[hooks] hook library skipped: {e}")
        lib = []
    if not lib:
        return data
    # library hooks (your themes) first, plus the strongest data-based option (a real quote / chat's own word)
    merged, seen = [], set()
    for op in lib[:2] + data[:1] + lib[2:] + data[1:]:
        if op["text"] not in seen:
            seen.add(op["text"])
            merged.append(op)
    return merged[:3]


def ground(opts, sig):
    """GROUNDING CHECK: keep an option only if its support is real and every word it quotes/names exists.
    Returns at most 3, each marked grounded=True."""
    out, seen = [], set()
    top_words = {w for w, _ in sig["top"]}
    text_low = re.sub(r"[^\w\s]", "", sig["transcript"].lower())
    for op in opts:
        t = op["text"]
        n = len(t.split())
        reason = None
        if not op.get("support"):
            reason = "no signal"
        elif not MIN_WORDS <= n <= MAX_WORDS or len(t) > MAX_CHARS:
            reason = f"{n} words / {len(t)} characters (needs {MIN_WORDS}-{MAX_WORDS} words, max {MAX_CHARS})"
        elif t.startswith("CHAT SPAMMED ") and t.split()[-1] not in top_words:
            reason = "that word is not in chat's top words"
        elif op.get("quote") and re.sub(r"[^\w\s]", "", op["quote"].lower()).strip() not in text_low:
            reason = "quote not found in the transcript"
        if reason or t in seen:
            continue
        seen.add(t)
        out.append({**op, "grounded": True})
        if len(out) == 3:
            break
    return out


# ===================== placement =====================
def placement(lay_used, cfg, top_px):
    """(drawtext y expression, reason). Split: on the divider inside the facecam panel. Blurred: in the blurred band
    above the game picture. Centre crop: just below the top safe margin (no gameplay-free area exists)."""
    if lay_used == "split":
        if cfg.get("hook_pos") == "facecam_top":
            return "40", "top of the facecam panel (your setting): covers no gameplay"
        return f"{top_px}-text_h-14", "on the divider, inside the facecam panel: covers no gameplay or HUD"
    if lay_used == "blur":
        pic_top = int((1920 - 1080 * 9 / 16) / 2)
        return f"{pic_top}-text_h-40", "in the blurred band above the game picture: covers no gameplay"
    return "h*0.08", "centre crop fills the frame: placed at the top safe margin (8%), above most HUDs"


# ===================== sound cue + cold open (finishing pass) =====================
def pick_sfx(folder):
    """A sound file from your folder, never the same one twice in a row. None if the folder is empty."""
    if not folder or not Path(folder).is_dir():
        return None
    files = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() in SFX_EXT and p.is_file())
    if not files:
        return None
    last = store.get_setting("sfx_last", "")
    pool = [p for p in files if p.name != last] or files
    pick = random.choice(pool)
    store.set_setting("sfx_last", pick.name)
    return pick


def audio_peak(path, lo, hi):
    """Loudest second (momentary loudness, 0.4 s windows) between lo and hi seconds. (time, LUFS) or None."""
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af",
                            "ebur128=metadata=1,ametadata=print:key=lavfi.r128.M:file=-", "-f", "null", "-"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                           creationflags=jobs.NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return None
    best = None
    t = None
    for line in r.stdout.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
            continue
        m = re.search(r"lavfi\.r128\.M=(-?[\d.]+)", line)
        if m and t is not None and lo <= t <= hi:
            v = float(m.group(1))
            if best is None or v > best[1]:
                best = (round(t, 2), v)
    return best


def finish(worker, jid, src, plan):
    """Optional second pass. plan: {"hook_filter": drawtext filter (when the hook was left out of the first pass),
    "cold_open": (start, length) or None, "sfx": path or None, "sfx_db": int}. Writes a new temp file, returns it."""
    out = Path(src).with_name(Path(src).stem.replace(".encoding", "") + ".finish.encoding.mp4")
    out.unlink(missing_ok=True)
    co, sfx, hook_f = plan.get("cold_open"), plan.get("sfx"), plan.get("hook_filter")
    args = ["ffmpeg", "-n", "-loglevel", "error", "-i", str(src)]
    fc = []
    if co:
        # The 2 s preview is a SEPARATE input (seeked), so ffmpeg never has to hold ~20 s of raw frames in memory.
        # (Measured: trimming the same input twice dropped free RAM to 3 MB and took 4-5 minutes.)
        a, ln = co
        args += ["-ss", f"{a:.2f}", "-t", f"{ln:.2f}", "-i", str(src)]
        fc.append("[1:v]setpts=PTS-STARTPTS[cv];[1:a]asetpts=PTS-STARTPTS[ca];[0:v]setpts=PTS-STARTPTS[mv];"
                  "[0:a]asetpts=PTS-STARTPTS[ma];[cv][ca][mv][ma]concat=n=2:v=1:a=1[v1][a1]")
        v, a_ = "[v1]", "[a1]"
    else:
        v, a_ = "[0:v]", "[0:a]"
    sfx_in = 2 if co else 1
    if sfx:
        args += ["-i", str(sfx)]
    if hook_f:
        fc.append(f"{v}{hook_f}[v2]")
        v = "[v2]"
    if sfx:
        fc.append(f"[{sfx_in}:a]volume={plan.get('sfx_db', -8)}dB,apad[s];{a_}[s]amix=inputs=2:duration=first:"
                  f"dropout_transition=0:normalize=0[a2]")
        a_ = "[a2]"
    video_copy = not co and not hook_f
    if fc:
        args += ["-filter_complex", ";".join(fc)]
    args += ["-map", v if v != "[0:v]" else "0:v:0", "-map", a_ if a_ != "[0:a]" else "0:a:0?"]
    args += (["-c:v", "copy"] if video_copy else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                                                   "-pix_fmt", "yuv420p", "-threads", "4"])
    args += ["-c:a", "aac", "-movflags", "+faststart", str(out)]
    code, lines = worker.run(jid, args, step="Hook pass: ")
    if code != 0 or not out.exists():
        out.unlink(missing_ok=True)
        raise jobs.Fail("The hook/cold-open/sound pass failed. " + jobs.last_error(lines))
    Path(src).unlink(missing_ok=True)
    return out


# ===================== first-frame check =====================
def _stats(path, start, dur):
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-ss", str(start), "-t", str(dur), "-i", str(path),
                            "-an", "-vf", "scale=270:-2,signalstats,metadata=print:file=-", "-f", "null", "-"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                           creationflags=jobs.NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return []
    frames, cur = [], {}
    for line in r.stdout.splitlines():
        if line.startswith("frame:"):
            if cur:
                frames.append(cur)
            cur = {}
        m = re.match(r"lavfi\.signalstats\.(YAVG|YMIN|YMAX|YDIF)=([\d.]+)", line)
        if m:
            cur[m.group(1)] = float(m.group(2))
    if cur:
        frames.append(cur)
    return frames


def first_frame_check(path, hook_text, hook_seconds=3.0):
    """Report (never fixes): hook visible, motion or text in the first 2 s, hook length, first frame not blank/black."""
    res = []
    n = len(hook_text.split()) if hook_text else 0
    res.append({"check": "hook visible", "ok": bool(hook_text) and hook_seconds >= 2,
                "why": f"'{hook_text}' on screen for {hook_seconds:.0f} s" if hook_text else
                "no hook on screen (no supported option, or the channel uses no hook)"})
    fr = _stats(path, 0, 2)
    mot = sum(f.get("YDIF", 0) for f in fr[1:]) / max(1, len(fr) - 1) if len(fr) > 1 else 0
    res.append({"check": "first 2 s have motion or text", "ok": mot >= 1.0 or bool(hook_text),
                "why": f"average change between frames {mot:.1f}" + (" + hook text" if hook_text else "")})
    res.append({"check": "hook length", "ok": (not hook_text) or (MIN_WORDS <= n <= CHECK_MAX_WORDS and len(hook_text) <= CHECK_MAX_CHARS),
                "why": f"{n} words, {len(hook_text or '')} characters (range {MIN_WORDS}-{CHECK_MAX_WORDS} words, max {CHECK_MAX_CHARS})"})
    f0 = fr[0] if fr else {}
    rng = f0.get("YMAX", 0) - f0.get("YMIN", 0)
    ok = bool(f0) and 16 <= f0.get("YAVG", 0) <= 240 and rng >= 40
    res.append({"check": "first frame usable as thumbnail", "ok": ok,
                "why": f"brightness {f0.get('YAVG', 0):.0f}/255, contrast range {rng:.0f}" if f0 else "could not read it"})
    return {"ok": all(r["ok"] for r in res), "items": res}


# ===================== used by the clip jobs =====================
def enabled():
    return store.get_setting("hook_engine", "v2") == "v2"


def with_best_line(opts, sig):
    """Post-worthy hooks: the real best line of the transcript (funniest / most surprising sentence, 3-6 words) goes
    first, with where it was said. Nothing strong -> the options stay as they were (neutral fallback)."""
    words = sig.get("words") or []
    if not words:
        return opts
    try:
        import postworthy
        bl = postworthy.best_line(words, sig.get("peak_pos"))
    except Exception as e:
        print(f"[hooks] best line failed: {e}")
        return opts
    if not bl:
        return opts
    why = f"best line of the transcript, said at {bl['at']:.0f} s: \"{bl['sentence']}\" ({bl['why']})"
    top = {"text": bl["text"], "form": "best line", "support": why, "quote": bl["text"], "grounded": True,
           "v3": True, "best_line": bl}
    return [top] + [o for o in opts if o.get("text") != bl["text"]]


def choose(sig, channel_id, style=None):
    """(hook text or '', options). The channel's 'no hook' setting is respected; the best grounded option wins."""
    opts = with_best_line(options(sig, channel_id), sig)
    try:
        import situation
        if situation.enabled():                            # situation hooks (2026-11-20): unique, from real details
            sit = situation.for_new_clip(sig)
            have = {o["text"] for o in sit}
            opts = sit + [o for o in opts if o.get("text") not in have]
    except Exception as e:
        print(f"[hooks] situation hooks skipped: {e}")
    if style is None:
        import channels
        style = channels.style(channel_id)                 # Unsorted: the "Unsorted look" setting (Viral default)
    if style and style.get("look") == "viral":
        import viral
        kept, neutral = viral.filter_options(opts, sig)
        style["_neutral_hook"] = neutral["text"]           # used if the picture turns out to be a still menu
        opts = kept[:3] if kept else [neutral]
        if kept and len(opts) < 3:
            opts.append(neutral)
    if style and style.get("hook_mode") == "none":         # the channel profile says: no hook
        return "", opts
    if opts and opts[0].get("situation"):
        try:
            import situation
            situation.record(sig.get("streamer") or "", opts[0]["situation"], opts[0]["text"])
        except Exception as e:
            print(f"[hooks] situation record skipped: {e}")
    if opts and (opts[0].get("source") == "hook library" or opts[0].get("v3")) and not opts[0].get("neutral"):
        try:
            import hooklib
            hooklib.record_use(sig.get("streamer"), opts[0]["text"])   # not again for this streamer for 2 days
        except Exception:
            pass
    return (opts[0]["text"] if opts else ""), opts


def plan_for(hook, channel_style):
    """What the optional second pass must do. Returns (hook for the first pass, plan or None)."""
    cfg = settings()
    folder = (channel_style or {}).get("sound_dir") or cfg["sfx_dir"]
    sfx = pick_sfx(folder) if cfg["hook_sfx"] and hook else None
    plan = {"cold_open": cfg["hook_cold_open"], "sfx": str(sfx) if sfx else None, "sfx_db": cfg["sfx_volume_db"],
            "hook_text": hook if cfg["hook_cold_open"] else ""}
    if not plan["cold_open"] and not plan["sfx"]:
        return hook, None
    return ("" if plan["cold_open"] else hook), plan


def run_plan(worker, jid, tmp, plan, lay, cfg, style, peak_pos):
    """Do the second pass. Returns (new temp file, report for the info file)."""
    import layout
    rep = {"cold_open": None, "sound_cue": None}
    if plan.get("cold_open"):
        pk = audio_peak(tmp, max(0.0, (peak_pos or 0) - 10), (peak_pos or 0) + 1) if peak_pos else None
        if pk and pk[0] > 8:
            start = max(0.0, pk[0] - 0.5)
            plan["cold_open"] = (start, 2.0)
            rep["cold_open"] = {"from": start, "seconds": 2.0,
                                "why": f"loudest moment near the chat spike is {pk[0]:.1f} s in ({pk[1]:.1f} LUFS)"}
        else:
            plan["cold_open"] = None
            rep["cold_open"] = {"skipped": "peak is in the first 8 s or no audio peak found" if peak_pos
                                else "moment position unknown"}
        if plan.get("hook_text"):
            plan["hook_filter"] = layout.hook_filter(plan["hook_text"], lay["used"], cfg, style)[0]
    if plan.get("sfx"):
        rep["sound_cue"] = {"file": Path(plan["sfx"]).name, "volume_db": plan["sfx_db"], "at": 0.0,
                            "note": "mixed under the original audio (streamer audio kept)"}
    if not plan.get("cold_open") and not plan.get("sfx") and not plan.get("hook_filter"):
        return tmp, rep
    return finish(worker, jid, tmp, plan), rep


def peak_of(c, info):
    """Where the moment sits in the clip (seconds): saved value, else moment time minus clip start."""
    v = info.get("hook_peak_pos")
    if v is None and c.get("moment") is not None and c.get("start") is not None:
        d = float(c["moment"]) - float(c["start"])
        v = round(d, 2) if 0 <= d <= 120 else None
    return v


def after_clip(worker, cid):
    """After-clip step: store the 3 grounded options (with every signal known now) and the first-frame check."""
    import publish
    import channels
    c = store.clip(cid)
    if not c or c.get("variant") == "captions":
        return
    root = store.family_root(c) or c
    info = publish.read_info(c)
    hint = channels.hint_of(root) or {}
    f = publish.facts(root)
    peak = peak_of(root, publish.read_info(root))
    loud = (hint.get("signals") or {}).get("loudness")
    sig = signals_from_facts(f, (hint.get("signals") or {}).get("motion"), peak, loud[2] if loud else None)
    try:
        import hooks_v3
        if hooks_v3.enabled():
            sig["gameplay"] = hooks_v3.gameplay(c["path"])     # motion, menu, scene change, cutscene bars
    except Exception as e:
        print(f"[hooks] gameplay not measured: {e}")
    pw = publish.read_info(root).get("post_worthy") or info.get("post_worthy") or {}
    if (pw.get("signals") or {}).get("payoff"):
        sig["payoff"] = pw["signals"]["payoff"]            # detected crash / fail / reveal (hook list 2026)
    opts = with_best_line(options(sig, root.get("channel")), sig)
    used = info.get("hook_used") or (info.get("settings") or {}).get("hook") or ""
    info["hook_options_v2"] = opts
    info["hook_check"] = first_frame_check(c["path"], used)
    publish.write_info(c["path"], info)
