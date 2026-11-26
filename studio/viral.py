"""Viral look (default for every channel; the older channel looks stay as "Classic").

  layout     facecam box -> top third (1080x640), cropped to that shape (never stretched);
             gameplay -> bottom two thirds (1080x1280), scaled to fill the height and cropped sideways
             around the streamer's focus slider. No blurred bands. No facecam box: the gameplay fills the
             whole frame (centre crop with the focus slider).
  headline   3-6 words, ALL CAPS, Anton (or Montserrat ExtraBold), very large, white with a thick black outline,
             one key word in yellow, just under the facecam panel (never over the face), first 3 s. Grounded hooks only;
             nothing fits (or the picture is a still menu/lobby) -> a neutral hook (streamer + game).
  captions   2-3 words at a time, letters about 100 px tall, lower part of the gameplay, same font,
             current word yellow with a small pop-in (captions_v2 effect "viral").
  titles     max 60 characters, from the transcript or the grounded hook, never the raw stream title,
             never cut with "...", 3-5 hashtags + streamer credit.
  upload     each captioned clip also gets a 30 fps two-pass H.264 copy of about 9.3 MiB (max 9.5) in "Upload copies".
"""
import json
import re
import subprocess
import time
from pathlib import Path

import jobs
import store

YELLOW = "#FFD400"
FONT_DIR = Path(__file__).resolve().parent / "fonts"
FONTS = {"Anton": ("Anton (OFL)", FONT_DIR / "Anton-Regular.ttf"),
         "Montserrat ExtraBold": ("Montserrat ExtraBold (OFL)", FONT_DIR / "Montserrat-ExtraBold.ttf")}
TOP_H, BOT_H = 640, 1280
HOOK_GAP = 30                        # hook top this far under the facecam panel (same gap as Split 40/60)
CAP_LETTER_PX = 100                  # caption capital letters about 100 px tall
CAPTION_Y = 1400                     # centre of the caption line: lower part of the gameplay, above platform buttons
TITLE_MAX = 60
UPLOAD_MAX = 9_000_000               # bytes ("under 9 MB", counted as 9,000,000 to be safe)
NEUTRAL_SKIP = {"WATCH", "THIS", "MOMENT", "IN", "ON", "STREAM", "FROM", "THE", "A"}


def font_name():
    f = store.get_setting("viral_font", "Anton")
    return f if f in FONTS else "Anton"


def font_file():
    return FONTS[font_name()][1]


def look_setting_unsorted():
    v = store.get_setting("unsorted_look", "viral")
    return v if v in ("viral", "classic") else "viral"


def caption_cfg():
    import captions_v2
    fam = font_name()
    # captions_v2 scales sizes so capitals are as tall as Arial Bold's: capital height = size * REF_CAP
    size = round(CAP_LETTER_PX / captions_v2.REF_CAP)
    return {"caption_font": fam, "caption_size": size, "caption_color": "#FFFFFF", "caption_highlight": YELLOW,
            "caption_outline": "#000000", "caption_words": 3, "caption_effect": "viral",
            "caption_y": CAPTION_Y}


def look_of_clip(c):
    """'viral' / 'classic' for a clip that was already made (from its info file). Old clips made before the Viral
    look have no 'look' saved: they count as classic, so their captions match how they were rendered."""
    import publish
    lay = publish.read_info(c).get("layout") or {}
    if not lay:
        return None
    return lay.get("look") or "classic"


# ===================== headline =====================
def key_index(words):
    """The word shown in yellow: a number / emotion word first, else the longest word that is not filler."""
    import captions
    def clean(w):
        return re.sub(r"[^\w']", "", w.replace("’", "'")).upper()
    if is_neutral(" ".join(words)):                    # neutral hook: the streamer's name (or the game) is the key
        return next((i for i, w in enumerate(words) if clean(w) not in NEUTRAL_SKIP), len(words) - 1)
    for i, w in enumerate(words):
        if re.search(r"\d", w) and clean(w) not in NEUTRAL_SKIP:
            return i
    best, best_len = None, 0
    for i, w in enumerate(words):
        c = clean(w)
        if c and c not in captions.STOP and c not in NEUTRAL_SKIP and len(c) >= best_len:
            best, best_len = i, len(c)
    return best if best is not None else len(words) - 1


def _wlen(font, w):
    """Width of one hook word (emoji count as pictures sized from the capital letters, emoji.py)."""
    import emoji
    return emoji.measure(w, font)


def _lines(words, font, max_w):
    """Best split into 1 or 2 lines (balanced). None if a line is wider than max_w."""
    sp = font.getlength(" ")
    widths = [_wlen(font, w) for w in words]
    total = sum(widths) + sp * (len(words) - 1)
    if total <= max_w:
        return [words]
    best = None
    for k in range(1, len(words)):
        a = sum(widths[:k]) + sp * (k - 1)
        b = sum(widths[k:]) + sp * (len(words) - k - 1)
        if max(a, b) <= max_w and (best is None or max(a, b) < best[0]):
            best = (max(a, b), [words[:k], words[k:]])
    return best[1] if best else None


# Safe area of the 9:16 frame for text you move in the editor (1080x1920 px): left, top, right, bottom.
# Bottom = 80% (the apps cover the lowest ~20% with buttons and the caption), top 5%, 40 px at the sides.
SAFE = (40, 96, 1040, 1536)


def clean_pos(p):
    """A position/size you set in the editor: {x, y (centre, 0-1 of the frame), s (size, 1 = default)} or None."""
    if not isinstance(p, dict):
        return None
    try:
        x, y, s = float(p.get("x")), float(p.get("y")), float(p.get("s", 1) or 1)
    except (TypeError, ValueError):
        return None
    if not all(v == v and abs(v) < 1e6 for v in (x, y, s)):     # NaN / silly numbers
        return None
    return {"x": round(min(1.0, max(0.0, x)), 5), "y": round(min(1.0, max(0.0, y)), 5),
            "s": round(min(2.5, max(0.4, s)), 3)}


def headline_layout(text, anchor="facecam_below", pos=None):
    """Where every word of the headline goes (1080x1920 px): used by the render (headline_filter) AND by the editor's
    live preview (editsave.py), so the preview is drawn exactly like the final video. None if there is no text.
    anchor 'facecam_below': the block starts just under the 640 px facecam panel (never over the face);
    'facecam_edge' = the older place (centred on the panel's lower edge), kept for clips made before.
    anchor 'top': no facecam panel; the block starts at the top safe margin (8%).
    pos: moved/resized by you in the editor ({x, y, s}, see clean_pos): the block's centre goes there and the
    letters are s times the default size; it always stays inside SAFE (made smaller if it would not fit)."""
    from PIL import ImageFont
    words = text.split()
    if not words:
        return None
    ff = font_file()
    max_w = 1080 - 2 * 50
    size, lines, font = 160, None, None
    while size >= 84:
        font = ImageFont.truetype(str(ff), size)
        bw = max(6, round(size / 11))
        lines = _lines(words, font, max_w - 2 * bw)
        if lines:
            break
        size -= 6
    if not lines:                                   # very long words: smallest size, one word per line max 2 lines
        lines = [words[:len(words) // 2 or 1], words[len(words) // 2 or 1:]]
    pos = clean_pos(pos)
    if pos and abs(pos["s"] - 1) > 0.001:           # your size: s x the default, as long as it fits the safe area
        safe_w = SAFE[2] - SAFE[0]
        want = max(40, min(320, round(size * pos["s"])))
        while True:
            f2 = ImageFont.truetype(str(ff), want)
            l2 = _lines(words, f2, safe_w - 2 * (max(6, round(want / 11)) + 2))
            if l2 or want <= 40:
                break
            want -= 4
        if l2:
            size, font, lines = want, f2, l2
    bw = max(6, round(size / 11))
    asc, desc = font.getmetrics()
    cap = font.getbbox("H")[3] - font.getbbox("H")[1]
    line_h = round(cap * 1.18)
    block_h = line_h * (len(lines) - 1) + cap
    cx = 540.0
    if pos:                                         # your place: centre at x, y, kept inside the safe area
        sp0 = font.getlength(" ")
        block_w = max(sum(_wlen(font, w) for w in ln) + sp0 * (len(ln) - 1) for ln in lines)
        # x, y = centre of the drawn box (outline + room under the letters), the same box the editor shows
        edge = max(6, round(size / 11)) + (2 if store.get_setting("fx_hook_anim", True) else 0) + 4
        low = round(size * 0.12)
        half_w, half_h = block_w / 2 + edge, (block_h + low) / 2 + edge
        cx = min(SAFE[2] - half_w, max(SAFE[0] + half_w, pos["x"] * 1080))
        cy = min(SAFE[3] - half_h, max(SAFE[1] + half_h, pos["y"] * 1920))
        if half_w * 2 > SAFE[2] - SAFE[0]:
            cx = 540.0
        top = round(cy - (block_h + low) / 2)
        why = f"placed by you in the editor (centre {cx:.0f}, {cy:.0f}; first 3 s)"
    elif anchor == "facecam_below":                 # 2026-11-26 (RKC bug 1): never over the facecam panel / face
        top = TOP_H + HOOK_GAP
        why = "just under the facecam panel, never over the face (first 3 s)"
    elif anchor == "facecam_edge":                  # clips rendered before 2026-11-26 (editor must find their old hook)
        top = TOP_H - block_h // 2
        why = "centred on the facecam's lower edge (first 3 s)"
    elif anchor.startswith("y:"):                   # layouts v2: the layout says where the free space is
        top = int(float(anchor.split(":")[1]))
        why = f"top at y {top} (free area of this layout, first 3 s)"
    else:
        top = int(1920 * 0.08)
        why = "top safe margin (8%) (no facecam panel in this layout)"
    k = key_index(words)
    sp = font.getlength(" ")
    anim = bool(store.get_setting("fx_hook_anim", True))
    if anim:
        bw += 2                                  # bolder edge
    import emoji
    epx, etop = emoji.box(cap)
    out, idx = [], 0
    for li, ln in enumerate(lines):
        lw = sum(_wlen(font, w) for w in ln) + sp * (len(ln) - 1)
        x = cx - lw / 2
        # drawtext puts the text's top at y using the font ascent: shift so all capitals share one baseline
        y_cap_top = top + li * line_h
        y = y_cap_top - (asc - cap)
        for w in ln:
            ww = _wlen(font, w)
            item = {"t": w, "x": x, "y": y, "w": ww, "key": idx == k}
            if emoji.has(w):                     # letters drawn by drawtext, emoji as pictures (same places)
                item["parts"] = [({**r, "y": y} if "t" in r else {**r, "y": round(y_cap_top + etop, 1)})
                                 for r in emoji.runs(w, font, x)]
            out.append(item)
            x += ww + sp
            idx += 1
    return {"words": out, "size": size, "bw": bw, "anim": anim, "font": str(ff), "top": top, "block_h": block_h,
            "cap": cap, "asc": asc, "pos": pos,
            "why": f"{why}; {font_name()} {size} px, key word '{words[k]}' in yellow"}


def headline_filter(text, anchor="facecam_below", pos=None):
    """drawtext filters (one per word, so one word can be yellow) and the reason for the placement."""
    import channels
    g = headline_layout(text, anchor, pos)
    if not g:
        return "null", ""
    import emoji
    fontfile = channels.hook_fontfile(FONTS[font_name()][0])
    hook_key = YELLOW.replace("#", "0x")
    parts, spots = [], []
    for w in g["words"]:
        colour = hook_key if w["key"] else "0xFFFFFF"
        ya = f"'{w['y']:.0f}+18*max(0,1-t/0.22)'" if g["anim"] else f"{w['y']:.0f}"
        al = ":alpha='min(1,t/0.18)'" if g["anim"] else ""
        for r in w.get("parts") or [{"t": w["t"], "x": w["x"]}]:
            if "e" in r:
                spots.append({"e": r["e"], "x": r["x"], "y": r["y"], "px": r["px"]})
            elif r["t"].strip():
                parts.append(f"drawtext=fontfile='{fontfile}':text='{r['t']}':fontsize={g['size']}:fontcolor={colour}:"
                             f"borderw={g['bw']}:bordercolor=black:x={r['x']:.0f}:y={ya}:y_align=font{al}:enable='lt(t,3)'")
    hf = ",".join(parts) or "null"
    sh = emoji.sheet(spots, prefix="hook") if spots else None
    if sh:                                       # colour emoji: one picture, same slide/fade as the letters
        f, x, y = sh
        ch = emoji.overlay_chain("hk_txt", [(f, x, y, "lt(t,3)")], "hk", anim=g["anim"])
        if ch:
            hf = f"{hf}[hk_txt];{ch}"
    return hf, g["why"] + (f"; {len(spots)} emoji as pictures ({emoji.style()})" if sh else "")


# ===================== hooks =====================
def neutral_hook(display, game=""):
    """A hook that claims nothing: streamer (+ game). 3-6 words."""
    import hooks_v2
    who = hooks_v2.clean(display or "")
    g = hooks_v2.short_game(game or "")
    for t in ([f"WATCH {who} IN {g}"] if who and g else []) + ([f"WATCH THIS {who} MOMENT"] if who else []) + \
            ([f"A MOMENT IN {g}"] if g else []) + ["WATCH THIS MOMENT"]:
        if 3 <= len(t.split()) <= 6 and len(t) <= 32:
            return t
    return "WATCH THIS MOMENT"


NEUTRAL_RE = re.compile(r"^(WATCH .+ IN .+|WATCH THIS .*MOMENT|A MOMENT IN .+)$")


def is_neutral(text):
    return bool(NEUTRAL_RE.match((text or "").upper()))


def filter_options(opts, sig):
    """Viral rules on top of the grounding check: 3-6 words, no 'always allowed' library hooks (they claim things
    the clip may not show). Returns (kept options, neutral option)."""
    if opts and all(o.get("v3") for o in opts):          # v3 already applies these rules (and adds neutral ones)
        kept = [o for o in opts if not o.get("neutral")]
        n = next((o for o in opts if o.get("neutral")), None)
        return kept, n or {"text": neutral_hook(sig.get("display") or sig.get("streamer"), sig.get("game")),
                           "support": "neutral hook", "neutral": True, "grounded": True}
    kept = [o for o in opts if 3 <= len(o["text"].split()) <= 6 and o.get("signal") != "any"]
    mot = sig.get("motion")
    import channels
    if mot is not None and mot < channels.STILL:          # menu / lobby / scoreboard: no hype claims
        kept = [o for o in kept if o.get("quote") or o.get("signal") == "tip"]
    n = neutral_hook(sig.get("display") or sig.get("streamer"), sig.get("game"))
    neutral = {"text": n, "support": "neutral hook: no strong grounded option fits (only the streamer"
                                     + (" and game" if sig.get("game") else "") + " named)",
               "neutral": True, "grounded": True}
    return kept, neutral


def source_motion(source, start, dur, face=None):
    """Average change between key frames of the original 16:9 picture (facecam box blacked out).
    Fast: only key frames are decoded. None if it could not be measured."""
    vf = "scale=192:-2"
    if face and not face.get("flag"):
        vf = (f"drawbox=x=iw*{face['x']:.4f}:y=ih*{face['y']:.4f}:w=iw*{face['w']:.4f}:h=ih*{face['h']:.4f}:"
              f"color=black:t=fill,") + vf
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-skip_frame", "nokey", "-ss", f"{start:.2f}",
                            "-t", f"{dur:.2f}", "-i", str(source), "-an", "-threads", "1", "-vf",
                            vf + ",signalstats,metadata=print:key=lavfi.signalstats.YDIF:file=-", "-f", "null", "-"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                           creationflags=jobs.NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return None
    vals = [float(v) for v in re.findall(r"YDIF=([\d.]+)", r.stdout)]
    return round(sum(vals[1:]) / len(vals[1:]), 2) if len(vals) > 2 else None


# ===================== titles =====================
def _title_case(hook):
    small = {"A", "AN", "THE", "IN", "ON", "OF", "TO", "AND", "OR", "AT"}
    out = []
    for i, w in enumerate(hook.replace("’", "'").split()):
        out.append(w.lower() if i and w in small else (w if re.search(r"\d", w) else w.capitalize()))
    return " ".join(out)


def grounded_hook(c):
    """The hook really shown on the clip (or its best grounded option), unless it is the neutral one."""
    import publish
    for x in [c] + [y for y in store.family(store.family_root(c) or c) if y["id"] != c["id"]]:
        info = publish.read_info(x)
        shown = ((info.get("layout") or {}).get("hook_on_screen") or {})
        if shown.get("text") and not shown.get("neutral"):
            return shown["text"]
        opts = [o for o in info.get("hook_options_v2") or info.get("hook_options") or []
                if o.get("text") and (o.get("support") or o.get("why")) and not o.get("neutral")]
        if opts and 3 <= len(opts[0]["text"].split()) <= 6:
            return opts[0]["text"]
    return ""


def title_options(f, hook=""):
    """Candidate titles (best first), each <= 60 characters, never the raw stream title."""
    import publish
    disp, game = f["display"], (f.get("game") or "").strip()
    import hooks_v2
    g = hooks_v2.short_game(game).title().replace("Gta", "GTA") if game else ""
    quote = publish.best_quote(f.get("transcript"), f.get("words") or [])
    cands = []
    if quote:
        q = quote.rstrip(".")
        cands += [f'{disp}: "{q}"', f'"{q}" ({g})' if g else "", f'"{q}"']
    if hook:
        h = _title_case(hook)
        cands += [f"{h} | {disp}" + (f" ({g})" if g else ""), f"{h} | {disp}", h]
    mood, _ = publish.chat_mood(f)
    if mood == "laugh":
        cands.append(f"{disp} had chat laughing" + (f" in {g}" if g else ""))
    cands += [f"{disp} in {g}" if g else "", f"{disp} on stream", f"{disp} clip"]
    return [c for c in cands if c and len(c) <= TITLE_MAX]


def hashtags(f, ch=None, mood=None):
    """3-5 hashtags: streamer, kind of content / game (game tags only for that real game), mood, channel tags."""
    import publish
    import contentkind
    tags = [publish.tag(f["streamer"])]
    game = (f.get("game") or "").strip()
    kind = contentkind.detect(game, store.streamer_content_type(f["streamer"]), f.get("transcript"))
    if publish.is_gta6(game) and ch and ch.get("gta_hashtags"):
        tags += ch["gta_hashtags"].split()[:2]      # the channel's own game-only tags (example: GTA 6)
    else:
        tags += contentkind.hashtags(kind, game)[:2]
    tags += {"laugh": ["#funny"], "hype": ["#hype"], "shock": ["#reaction"]}.get(mood, [])
    if ch and ch.get("hashtags"):
        tags += ch["hashtags"].split()
    tags += ["#twitch", "#clips"]
    seen, out = set(), []
    for t in tags:
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:5]


def make_meta(f, ch=None, hook=""):
    """Viral title / description / hashtags. Truthful: transcript, chat, grounded hook, stream info."""
    import publish
    disp, game = f["display"], (f.get("game") or "").strip()
    title = title_options(f, hook)[0]
    quote = publish.best_quote(f.get("transcript"), f.get("words") or [])
    mood, _ = publish.chat_mood(f)
    link = f.get("source") or ""
    lines = [f"{disp} on Twitch" + (f" playing {game}" if game else "") + (f", {f['day']}." if f.get("day") else ".")]
    if quote:
        lines.append(f'Said in the clip: "{quote}"')
    lines.append(f"Credit: clip from {disp}'s stream" + (f": {link}" if link else "") + ".")
    if f.get("transcript"):
        lines.append("Captions are automatic and may contain mistakes.")
    return {"title": title, "description": "\n".join(lines), "hashtags": " ".join(hashtags(f, ch, mood))}


def short_title(c):
    """<= 60 characters for the post pack when the saved title is longer (never cut with '...')."""
    import publish
    f = publish.facts(c)
    return title_options(f, grounded_hook(c))[0]


# ===================== upload copies (< 9 MB) =====================
def upload_dir(clip_path):
    return Path(clip_path).parent / "Upload copies"


UPLOAD_TARGET = int(9.3 * 1024 * 1024)        # 9.3 MiB (9,751,756 bytes): the size the two-pass encode aims for
UPLOAD_HARD = int(9.5 * 1024 * 1024)          # never above 9.5 MiB (9,961,472 bytes, still under 10 MB)
UPLOAD_FPS = 30
UPLOAD_AUDIO_K = 96
UPLOAD_SIZES = {"1080": "1080x1920", "720": "720x1280"}


def upload_res():
    v = str(store.get_setting("upload_res", "1080"))
    return v if v in UPLOAD_SIZES else "1080"


def encode_upload(worker, jid, src, out, dur, res="1080", preset="slow"):
    """Two-pass x264 (slow preset), 30 fps, AAC 96 kbit/s, aimed at 9.3 MiB. The full-quality clip is only read.
    Both streams start at 0 (checked). Returns {"file", "size", "video_kbps", "resolution", "tries", ...}."""
    src, out = Path(src), Path(out)
    w, h = UPLOAD_SIZES[res].split("x")
    vf = f"fps={UPLOAD_FPS}" + ("" if res == "1080" else f",scale={w}:{h}:flags=lanczos") + ",setpts=PTS-STARTPTS"
    # container overhead ~0.6%: aim the video so video + audio + mp4 boxes land on the target
    budget = (UPLOAD_TARGET * 0.994 * 8 / dur - UPLOAD_AUDIO_K * 1000) / 1000
    log = out.with_name(f"piece_2pass_{jid}")
    t0 = time.time()
    for attempt in range(3):
        v_k = int(budget * (0.95 ** attempt))
        if v_k < 300:
            raise jobs.Fail(f"The clip is too long ({dur:.0f} s) for a good copy of about 9.3 MiB.")
        common = ["-map", "0:v:0", "-vf", vf, "-c:v", "libx264", "-preset", preset, "-b:v", f"{v_k}k",
                  "-pix_fmt", "yuv420p", "-threads", "3", "-passlogfile", str(log)]
        try:
            worker.step(jid, f"Upload copy {UPLOAD_SIZES[res]} @ {UPLOAD_FPS} fps: pass 1 of 2 ({v_k} kbit/s, "
                             f"try {attempt + 1})...")
            code, lines = worker.run(jid, ["ffmpeg", "-y", "-loglevel", "error", "-i", src, *common, "-pass", "1",
                                           "-an", "-f", "null", "-"], step="Upload copy pass 1: ")
            if code != 0:
                raise jobs.Fail("Upload copy pass 1 failed. " + jobs.last_error(lines))
            tmp = jobs.temp_name(out)
            worker.step(jid, f"Upload copy {UPLOAD_SIZES[res]}: pass 2 of 2...")
            code, lines = worker.run(jid, ["ffmpeg", "-n", "-loglevel", "error", "-i", src, *common, "-pass", "2",
                                           "-map", "0:a:0?", "-af", "asetpts=PTS-STARTPTS", "-c:a", "aac",
                                           "-b:a", f"{UPLOAD_AUDIO_K}k", "-movflags", "+faststart", tmp],
                                     step="Upload copy pass 2: ")   # no avoid_negative_ts: it shifts both streams
        finally:
            for f in out.parent.glob(f"{log.name}*"):
                f.unlink(missing_ok=True)
        if code != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise jobs.Fail("Making the upload copy failed. " + jobs.last_error(lines))
        try:
            sync = jobs.av_check(tmp, "upload copy")
        except jobs.Fail:
            tmp.unlink(missing_ok=True)
            raise
        size = tmp.stat().st_size
        if size <= UPLOAD_HARD:
            final = jobs.finish_output(tmp, out)
            return {"file": final.name, "size": size, "size_mib": round(size / 1048576, 2), "video_kbps": v_k,
                    "audio_kbps": UPLOAD_AUDIO_K, "fps": UPLOAD_FPS, "resolution": UPLOAD_SIZES[res],
                    "encode": f"x264 two-pass, preset {preset}", "tries": attempt + 1, "sync_check": sync,
                    "seconds": round(time.time() - t0, 1)}
        tmp.unlink(missing_ok=True)
    raise jobs.Fail("Could not get the upload copy under 9.5 MiB in 3 tries.")


def after_captions(worker, cid):
    if not store.get_setting("upload_copy_auto", True):
        return
    if any(j["params"].get("clip_id") == cid for j in store.open_jobs("upload_copy")):
        return
    c = store.clip(cid)
    if c:
        worker.submit("upload_copy", f"Upload copy (about 9.3 MiB, 30 fps): {Path(c['path']).name}", {"clip_id": cid}, prio=jobs.LOW)


def upload_copy_job(worker, jid, p):
    """H.264 copy under 9 MB in 'Upload copies' next to the clip / post pack. The original is never touched."""
    import captions
    import publish
    c = store.clip(p["clip_id"])
    if not c or not Path(c["path"]).exists():
        raise jobs.Fail("That clip is gone.")
    src = Path(c["path"])
    probe = jobs.ffprobe(src)
    dur = probe.get("duration") or c.get("duration") or 0
    if not dur:
        raise jobs.Fail("Could not read the clip length.")
    folder = upload_dir(src)
    folder.mkdir(exist_ok=True)
    out = captions.free_name(folder / f"{src.stem}_upload.mp4")
    res = encode_upload(worker, jid, src, out, dur, upload_res())
    out = folder / res["file"]
    info = publish.read_info(c)
    info["upload_copy"] = {**res, "folder": folder.name, "made_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    publish.write_info(c["path"], info)
    return "done", (f"Upload copy: Upload copies\\{out.name} ({res['size'] / 1e6:.1f} MB"
                    + (f", {res.get('resolution')}" if res.get("resolution") else "") + "). Original kept."), {}
