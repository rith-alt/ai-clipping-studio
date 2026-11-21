"""Three channels (pages): profiles, honest routing suggestions, one channel per clip, folders and styles.

  profiles     saved in SQLite (table channels), edited in Settings -> Channels
  suggest(c)   a channel from REAL signals only, with the reason; "Unsorted" when unclear (never a forced guess)
                 Funny       laugh words/emotes (LMAO, KEKW, LUL, skull ...) in the chat spike
                 Secrets     transcript words: secret, hidden, tip, trick, theory, "did you know", "how to" ...
                 Cinematics  low chat + little talking + calm footage (measured motion in the gameplay part)
  assign()     a clip family (original + its copies) belongs to ONE channel; files move to that channel's folder
               (never overwritten, never deleted)
  style(id)    caption + hook + layout look of a channel (used when clips/captions are made)
"""
import json
import re
import subprocess
import time
from pathlib import Path

import jobs
import store

FONT_DIR = Path(__file__).resolve().parent / "fonts"
FONTS = {   # name -> (font file for the hook, family name for captions). Windows fonts + OFL fonts in studio\fonts.
    "Anton (OFL)": (str(FONT_DIR / "Anton-Regular.ttf"), "Anton"),
    "Montserrat ExtraBold (OFL)": (str(FONT_DIR / "Montserrat-ExtraBold.ttf"), "Montserrat ExtraBold"),
    "Archivo Black (OFL)": (str(FONT_DIR / "ArchivoBlack-Regular.ttf"), "Archivo Black"),
    "Arial Bold": ("arialbd.ttf", "Arial"),
    "Arial Black": ("ariblk.ttf", "Arial Black"),
    "Impact": ("impact.ttf", "Impact"),
    "Georgia Bold": ("georgiab.ttf", "Georgia"),
    "Segoe UI Black": ("seguibl.ttf", "Segoe UI Black"),
    "Bahnschrift": ("bahnschrift.ttf", "Bahnschrift"),
    "Trebuchet MS Bold": ("trebucbd.ttf", "Trebuchet MS"),
    "Verdana Bold": ("verdanab.ttf", "Verdana"),
    "Yu Gothic Bold (has Japanese)": ("YuGothB.ttc", "Yu Gothic"),
}
HOOK_MODES = {"chat": "Hook from real signals (chat, transcript, footage)", "none": "No hook (clean look)"}
TITLE_STYLES = {"scene": "Scene title (no quote)", "quote": "Quote of what was said", "explain": "Explain / tip"}
LAYOUTS = {"default": "Use the main layout setting", "split": "Split", "blur": "Blurred", "centre": "Centre crop"}
LOOKS = {"viral": "Viral (default): facecam top third, gameplay fills the rest, big headline, bold captions",
         "classic": "Classic: this channel's own settings below"}
FIELDS = ["name", "profile", "tone", "hashtags", "gta_hashtags", "title_style", "hook_mode", "hook_font", "hook_color",
          "cap_font", "cap_size", "cap_color", "cap_highlight", "cap_outline", "cap_words", "sound_dir", "layout",
          "cap_effect", "look"]
EFFECT_DEFAULTS = {1: "clean", 2: "pop", 3: "pop"}     # 2026-11-21: no box by default
DEFAULTS = [
    {"id": 1, "name": "Highlights", "profile": "Beautiful, impressive or calm moments worth watching again.",
     "tone": "Calm and visual. Short titles that describe the scene. No shouting, no clickbait.",
     "hashtags": "#highlights #bestmoments #clips", "gta_hashtags": "",
     "title_style": "scene", "hook_mode": "chat", "hook_font": "Georgia Bold", "hook_color": "#FFFFFF",
     "cap_font": "Georgia Bold", "cap_size": 62, "cap_color": "#FFFFFF", "cap_highlight": "#E8D9A8",
     "cap_outline": "#000000", "cap_words": 2, "sound_dir": "", "layout": "blur", "cap_effect": "clean", "look": "viral"},
    {"id": 2, "name": "Funny moments", "profile": "Funny situations, reactions and original commentary.",
     "tone": "Playful and energetic. Quote what was really said. Never invent a joke that did not happen.",
     "hashtags": "#funny #funnymoments #lol", "gta_hashtags": "",
     "title_style": "quote", "hook_mode": "chat", "hook_font": "Impact", "hook_color": "#FFFFFF",
     "cap_font": "Impact", "cap_size": 86, "cap_color": "#FFFFFF", "cap_highlight": "#FFD400",
     "cap_outline": "#000000", "cap_words": 3, "sound_dir": "", "layout": "split", "cap_effect": "pop", "look": "viral"},
    {"id": 3, "name": "Best moments", "profile": "Discoveries, tips, explanations and surprising reveals.",
     "tone": "Clear and informative. Say what is shown or explained. Mark theories as theories.",
     "hashtags": "#didyouknow #tips #bestmoments", "gta_hashtags": "",
     "title_style": "explain", "hook_mode": "chat", "hook_font": "Arial Black", "hook_color": "#35D0FF",
     "cap_font": "Arial Black", "cap_size": 72, "cap_color": "#FFFFFF", "cap_highlight": "#35D0FF",
     "cap_outline": "#001A33", "cap_words": 4, "sound_dir": "", "layout": "default", "cap_effect": "pop", "look": "viral"},
]
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
HASH_RE = re.compile(r"^#[^\W][\w]{0,49}$")


# ===================== profiles =====================
def init_db():
    with store._lock, store.connect() as con:
        con.execute(f"CREATE TABLE IF NOT EXISTS channels (id INTEGER PRIMARY KEY, "
                    f"{', '.join(f + ' TEXT' for f in FIELDS)}, updated REAL)")
        if con.execute("SELECT COUNT(*) FROM channels").fetchone()[0] == 0:
            for d in DEFAULTS:
                con.execute(f"INSERT INTO channels (id, {', '.join(FIELDS)}, updated) VALUES (?, {', '.join('?' * len(FIELDS))}, ?)",
                            (d["id"], *[str(d[f]) for f in FIELDS], time.time()))
        chcols = {r[1] for r in con.execute("PRAGMA table_info(channels)")}
        if "cap_effect" not in chcols:                 # added with Captions v2
            con.execute("ALTER TABLE channels ADD COLUMN cap_effect TEXT")
            for cid, eff in EFFECT_DEFAULTS.items():
                con.execute("UPDATE channels SET cap_effect=? WHERE id=?", (eff, cid))
        if "look" not in chcols:                       # added with the Viral look: Viral is the new default
            con.execute("ALTER TABLE channels ADD COLUMN look TEXT")
            con.execute("UPDATE channels SET look='viral'")
        if not con.execute("SELECT value FROM settings WHERE key='hooks_v2_ch1'").fetchone():
            # Hooks v2 adds calm Cinematics hooks; switch the PRE-SET "no hook" on, unless you changed the profile.
            con.execute("UPDATE channels SET hook_mode='chat' WHERE id=1 AND hook_mode='none' AND tone=?",
                        (DEFAULTS[0]["tone"],))
            con.execute("INSERT OR REPLACE INTO settings VALUES ('hooks_v2_ch1', 'true')")
        if not con.execute("SELECT value FROM settings WHERE key='nobox_default_ch3'").fetchone():
            # 2026-11-21: no box behind caption words by default. Channel 3's PRE-SET Classic caption look was "box";
            # it becomes "pop" once, only while it is still that pre-set (a look you picked yourself is kept after).
            con.execute("UPDATE channels SET cap_effect='pop' WHERE id=3 AND cap_effect='box' AND cap_highlight=?",
                        (DEFAULTS[2]["cap_highlight"],))
            con.execute("INSERT OR REPLACE INTO settings VALUES ('nobox_default_ch3', 'true')")
        cols = {r[1] for r in con.execute("PRAGMA table_info(clips)")}
        for col, typ in (("channel", "INTEGER"), ("channel_src", "TEXT NOT NULL DEFAULT ''"), ("channel_hint", "TEXT")):
            if col not in cols:
                con.execute(f"ALTER TABLE clips ADD COLUMN {col} {typ}")


def _fix(d):
    d = dict(d)
    for k in ("cap_size", "cap_words"):
        d[k] = int(d[k])
    return d


def all_channels():
    with store.connect() as con:
        return [_fix(r) for r in con.execute("SELECT * FROM channels ORDER BY id")]


def channel(cid):
    if not cid:
        return None
    with store.connect() as con:
        r = con.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
    return _fix(r) if r else None


def parse_profile(src):
    out = {}
    for k, n in (("name", 40), ("profile", 400), ("tone", 400)):
        v = str(src.get(k, "")).strip()
        if not v and k == "name":
            raise store.Bad("A channel needs a name.")
        if len(v) > n:
            raise store.Bad(f"'{k}' is too long (max {n} characters).")
        out[k] = v
    for k in ("hashtags", "gta_hashtags"):
        tags = [t if t.startswith("#") else "#" + t for t in re.split(r"[\s,]+", str(src.get(k, ""))) if t]
        bad = [t for t in tags if not HASH_RE.match(t)]
        if bad:
            raise store.Bad(f"Hashtag '{bad[0]}' is not valid (letters, numbers and _ only).")
        if len(tags) > 10:
            raise store.Bad("Max 10 hashtags per set.")
        out[k] = " ".join(tags)
    if [t for t in out["hashtags"].split() if t.lower() in ("#gta6", "#gtavi", "#gta")]:
        raise store.Bad("Put GTA tags in 'Hashtags only when the game is GTA 6', so they are never used on other games.")
    import captions_v2
    for k, choices in (("title_style", TITLE_STYLES), ("hook_mode", HOOK_MODES), ("hook_font", FONTS),
                       ("cap_font", FONTS), ("layout", LAYOUTS), ("cap_effect", captions_v2.EFFECTS),
                       ("look", LOOKS)):
        v = str(src.get(k, ""))
        if v not in choices:
            raise store.Bad(f"Unknown choice for '{k}'.")
        out[k] = v
    for k in ("hook_color", "cap_color", "cap_highlight", "cap_outline"):
        v = str(src.get(k, ""))
        if not COLOR_RE.match(v):
            raise store.Bad("Colours must look like #FFFFFF.")
        out[k] = v.upper()
    for k, lo, hi in (("cap_size", 40, 140), ("cap_words", 1, 4)):
        try:
            v = int(src.get(k))
        except (TypeError, ValueError):
            raise store.Bad(f"'{k}' must be a whole number.")
        if not lo <= v <= hi:
            raise store.Bad(f"'{k}' must be between {lo} and {hi}.")
        out[k] = v
    sd = str(src.get("sound_dir", "")).strip().strip('"')
    if sd:
        p = Path(sd)
        if not p.is_absolute() or not p.is_dir():
            raise store.Bad("Music/sound folder: enter a full path to a folder that exists (or leave it empty).")
    out["sound_dir"] = sd
    return out


def save_profile(cid, prof):
    if not channel(cid):
        raise store.Bad("Unknown channel.")
    with store._lock, store.connect() as con:
        con.execute(f"UPDATE channels SET {', '.join(k + '=?' for k in FIELDS)}, updated=? WHERE id=?",
                    (*[str(prof[k]) for k in FIELDS], time.time(), cid))


def look_of(cid):
    ch = channel(cid)
    if ch:
        return ch.get("look") if ch.get("look") in LOOKS else "viral"
    import viral
    return viral.look_setting_unsorted()


def style(cid, look=None):
    """Look of a channel for hooks, layout and captions. look: force 'viral' / 'classic' (else the channel's own
    setting; Unsorted uses the 'Unsorted look' setting). None = old default look (Unsorted + Classic)."""
    ch = channel(cid)
    look = look if look in LOOKS else look_of(cid)
    if look == "viral":
        import viral
        return {"channel": ch["id"] if ch else None, "name": f"{ch['name'] if ch else 'Unsorted'} (Viral)",
                "look": "viral", "hook_mode": "chat",
                "hook_fontfile": hook_fontfile(viral.FONTS[viral.font_name()][0]), "hook_color": "#FFFFFF",
                "hook_key_color": viral.YELLOW, "layout": None, "sound_dir": (ch or {}).get("sound_dir") or "",
                "captions": viral.caption_cfg(), **text_pos_default(ch["id"] if ch else None)}
    if not ch:
        return None
    return {"look": "classic", "channel": ch["id"], "name": ch["name"], "hook_mode": ch["hook_mode"],
            "hook_fontfile": hook_fontfile(ch["hook_font"]), "hook_color": ch["hook_color"],
            "layout": None if ch["layout"] == "default" else ch["layout"],
            "captions": {"caption_font": FONTS[ch["cap_font"]][1], "caption_size": ch["cap_size"],
                         "caption_color": ch["cap_color"], "caption_highlight": ch["cap_highlight"],
                         "caption_outline": ch["cap_outline"], "caption_words": ch["cap_words"],
                         "caption_effect": ch.get("cap_effect") or EFFECT_DEFAULTS.get(ch["id"], "pop")}}


def text_pos_default(cid):
    """Your default hook / caption position + size for NEW clips of this channel (editor: "Use as my default for
    new clips"). {"hook_pos": {x, y, s}, "cap_pos": {x, y, s}}, only the ones you set. Viral look only."""
    import viral
    d = store.get_setting(f"text_pos_default:{cid or 'unsorted'}", None) or {}
    out = {}
    for k in ("hook_pos", "cap_pos"):
        v = viral.clean_pos(d.get(k)) if isinstance(d, dict) else None
        if v:
            out[k] = v
    return out


def set_text_pos_default(cid, hook_pos, cap_pos):
    import viral
    val = {k: v for k, v in (("hook_pos", viral.clean_pos(hook_pos)), ("cap_pos", viral.clean_pos(cap_pos))) if v}
    store.set_setting(f"text_pos_default:{cid or 'unsorted'}", val)
    return val


def hook_fontfile(name):
    """Font path for ffmpeg drawtext ('C:' written as 'C\\:' so the filter string does not break)."""
    f = FONTS.get(name, FONTS["Arial Bold"])[0]
    path = f if (":" in f or f.startswith("/")) else "C:/Windows/Fonts/" + f
    return path.replace("\\", "/").replace(":", "\\:", 1)


# ===================== honest routing =====================
SECRET_WORDS = [r"secrets?", r"hidden", r"tips?", r"tricks?", r"theor(y|ies)", r"did you know", r"how to",
                r"easter eggs?", r"you can actually", r"nobody knows", r"discover(ed|y)?"]
SECRET_RE = re.compile(r"\b(" + "|".join(SECRET_WORDS) + r")\b", re.I)


def motion(path):
    """Average change between frames in the lower 60% of the picture (the gameplay part in Split), 4 frames per s.
    0 = still picture; fast action / camera spins give high values. None if it could not be measured."""
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-an", "-vf",
                            "fps=4,crop=iw:ih*0.6:0:ih*0.4,scale=160:-2,signalstats,"
                            "metadata=print:key=lavfi.signalstats.YDIF:file=-", "-f", "null", "-"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
                           creationflags=jobs.NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return None
    vals = [float(v) for v in re.findall(r"YDIF=([\d.]+)", r.stdout)]
    return round(sum(vals[1:]) / len(vals[1:]), 2) if len(vals) > 2 else None


# Measured on 17 real clips: 0.2-1.4 were scoreboards, lobbies and menus (almost still), 2-8 slow scenes or
# talking, 10-30 fights and fast gameplay. So "calm" = moving, but slowly. Below STILL is never called cinematic.
STILL, CALM = 1.5, 8.0


WIN_SCORE, WIN_LEAD = 50, 15   # a channel needs >= 50 points and 15 more than the next one, else Unsorted
TOP_MIN = 20                   # no clear winner: the top-scoring channel is still shown (and used) if it has >= 20


def loudness(path):
    """(loudest moment, typical level, difference in dB) from momentary loudness (0.4 s windows). None if no audio.
    A big difference = shouting / laughing / a loud reaction; a small one = calm."""
    vals = []

    def feed(line):                       # read line by line (the whole output is never kept)
        m = re.match(r"lavfi\.r128\.M=(-?[\d.]+)", line)
        if m and float(m.group(1)) > -70:
            vals.append(float(m.group(1)))

    jobs.stream_lines(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af",
                       "ebur128=metadata=1,ametadata=print:key=lavfi.r128.M:file=-", "-f", "null", "-"], feed, 180)
    if len(vals) < 10:
        return None
    vals.sort()
    peak, typical = vals[int(len(vals) * 0.98)], vals[len(vals) // 2]
    return round(peak, 1), round(typical, 1), round(peak - typical, 1)


def _pts(v, full, cap):
    return round(max(0.0, min(cap, v / full * cap)), 1)


def suggest(c, measure=True, known_motion=None, known_loud=None):
    """Transparent score per channel (0-100, with the parts that make it). {"channel", "reason", "signals", "scores"}.
    Only a clear winner gets a channel; otherwise Unsorted with all scores shown."""
    import live
    import publish
    root = store.family_root(c) or c
    f = publish.facts(root)
    x_known = f.get("x") is not None
    msgs, x = f.get("msgs") or 0, f.get("x") or 0
    top = f.get("top") or []
    cats = {n: rx for n, rx, _ in live.CATEGORIES}
    import wordlists                                  # your editable Hindi / Hinglish lists (Settings)
    xl, xe = wordlists.chat_regex("laugh"), wordlists.chat_regex("excite")
    is_laugh = lambda w: bool(cats["laugh"].match(w) or (xl and xl.match(w.upper())))  # noqa: E731
    share = lambda rx: sum(n for w, n in top if rx.match(w)) / max(1, msgs)  # noqa: E731
    laugh_share = sum(n for w, n in top if is_laugh(w)) / max(1, msgs)
    react_share = share(cats["shock"]) + share(cats["hype"]) + (
        sum(n for w, n in top if xe.match(w.upper())) / max(1, msgs) if xe else 0)
    laugh = [(w, n) for w, n in top if is_laugh(w)]
    text = f.get("transcript") or ""
    words = len(text.split())
    have_text = bool(text)
    secret_hits = [m.group(0).lower() for m in SECRET_RE.finditer(text)] + wordlists.text_hits("tip", text)
    src = next((x2 for x2 in store.family(root) if x2["variant"] == "" and Path(x2["path"]).exists()), None)
    mot, loud = known_motion, known_loud
    if mot is None and measure and src:
        mot = motion(src["path"])
    if loud is None and measure and src:
        loud = loudness(src["path"])
    gap = loud[2] if loud else None
    dur = max(10.0, float(root.get("duration") or 30))
    wpm30 = words / dur * 30                                   # words per 30 s
    sig = {"x_normal": x, "messages_10s": msgs, "laugh_words": laugh[:4], "laugh_share": round(laugh_share, 2),
           "reaction_share": round(react_share, 2), "transcript_words": words, "secret_words": secret_hits[:5],
           "motion": mot, "loudness": loud}
    spike = msgs >= 5
    parts = {
        2: {"laugh words in chat": _pts(laugh_share, 0.30, 40),
            "chat spike": _pts(x - 1, 4, 20) if spike and x_known else 0.0,
            "loud reaction": _pts((gap or 0) - 6, 12, 25),
            "shock/hype words": _pts(react_share, 0.30, 15)},
        3: {"tip/secret words in transcript": min(60.0, sum(30 if h in ("did you know", "how to") else 20
                                                             for h in secret_hits)),
            "amount of speech": _pts(wpm30, 80, 25),
            "calm talking": 15.0 if have_text and gap is not None and gap < 10 and secret_hits else 0.0},
        1: {"calm footage": (35.0 if mot is not None and STILL <= mot < CALM else
                             10.0 if mot is not None and CALM <= mot < 12 else 0.0),
            "low chat": (25.0 if (f.get("msgs") is not None and msgs <= 6) or (x_known and x < 1.5) else
                         12.0 if x_known and x < 2 else 0.0),
            "little speech": (25.0 if words <= 10 else 15.0 if words <= 20 else 5.0 if words <= 40 else 0.0)
            if have_text else 0.0,
            "quiet audio": 15.0 if gap is not None and gap < 8 else 7.0 if gap is not None and gap < 12 else 0.0},
    }
    if have_text and wpm30 > 40:                       # someone talking all the time is not a cinematic shot
        parts[1]["lots of talking"] = -25.0
    scores = {k: round(sum(v.values())) for k, v in parts.items()}
    low_chat = (f.get("msgs") is not None and msgs <= 6) or (x_known and x < 1.5)   # unknown is NOT low
    if not low_chat and scores[1] > 30:                # your rule: Cinematics needs LOW chat AND calm footage
        parts[1]["cap: chat spiked, so at most 30"] = 30 - scores[1]
        scores[1] = 30
    if not secret_hits and scores[3] > 30:             # Secrets needs real tip/secret words, speech alone is not enough
        parts[3]["cap: no tip/secret words, so at most 30"] = 30 - scores[3]
        scores[3] = 30
    scores = {k: max(0, v) for k, v in scores.items()}
    names = {1: "Cinematics", 2: "Funny", 3: "Secrets"}
    order = sorted(scores, key=lambda k: -scores[k])
    best, second = order[0], order[1]
    detail = "; ".join(f"{names[k]} {scores[k]} (" + ", ".join(f"{n} {v:g}" for n, v in parts[k].items()) + ")"
                       for k in order)
    facts_line = (f"chat {str(x) + 'x normal' if x_known else 'x normal unknown'} ({msgs} msgs/10 s), laugh words {laugh_share:.0%}, "
                  f"loudness {'+%.1f dB above normal' % gap if gap is not None else 'N/A'}, motion "
                  f"{mot if mot is not None else 'N/A'}, {words if have_text else 'no'} transcript words"
                  + (f", tip/secret words: {', '.join(secret_hits[:3])}" if secret_hits else ""))
    if mot is not None and mot < STILL:
        facts_line += " (almost still picture: menu/lobby/scoreboard?)"
    out = {"signals": sig, "scores": {names[k]: scores[k] for k in order}, "parts": {names[k]: parts[k] for k in order},
           "facts": facts_line}
    if scores[best] >= WIN_SCORE and scores[best] - scores[second] >= WIN_LEAD:
        out.update(channel=best, reason=f"{names[best]} is clearly ahead: {detail}. Signals: {facts_line}.")
    else:
        why = (f"no channel reaches {WIN_SCORE} points" if scores[best] < WIN_SCORE else
               f"{names[best]} is only {scores[best] - scores[second]} points ahead of {names[second]} "
               f"(needs {WIN_LEAD})")
        out.update(channel=None, reason=f"Unsorted: {why}. {detail}. Signals: {facts_line}. Please choose.")
        top_min = store.get_setting("channel_top_min", TOP_MIN)
        if scores[best] >= top_min and scores[best] > scores[second] and x_known:   # no chat data: no weak guess
            out.update(top=best, top_score=scores[best],
                       reason=f"Suggested channel: {names[best]} ({scores[best]} points, top score but not clearly "
                              f"ahead: {why}). {detail}. Signals: {facts_line}. Please check.")
    if not have_text:
        out["reason"] += " (No transcript yet: checked again after captions.)"
    return out


def pre_guess(ev):
    """Before a live/Auto VOD clip is cut only chat is known: a clear Funny spike gets the Funny look right away."""
    import live
    msgs, x = ev.get("msgs") or 0, ev.get("x") or 0
    laugh = sum(n for w, n in ev.get("top") or [] if live.CATEGORIES[0][1].match(w))
    return 2 if msgs and laugh / msgs >= 0.15 and x >= 2 else None


# ===================== one channel per clip: assign + folders =====================
def folder_for(cid):
    ch = channel(cid)
    import publish
    name = f"{cid}_{publish.slug(ch['name'], 30)}" if ch else "unsorted"
    return store.clips_dir() / "channels" / name if ch else store.clips_dir() / "unsorted"


def sub_folder(cur):
    """The clip's original sub-folder name (e.g. live_valkyrae_20261118), kept inside the channel folder."""
    cd, par = store.clips_dir(), Path(cur).parent
    if par.parent == cd / "unsorted" or par.parent.parent == cd / "channels":
        return par.name
    try:
        rel = par.relative_to(cd)
    except ValueError:
        return par.name
    return "_".join(rel.parts) or "clips"


def assign(c, cid, source, reason="", worker=None):
    """Put a clip family in ONE channel (or None = Unsorted), move its files, remake titles/hashtags for it."""
    import publish
    if cid is not None and not channel(cid):
        raise store.Bad("Unknown channel.")
    fam = store.family(c)
    notes = []
    for x in fam:
        store.update_clip(x["id"], channel=cid, channel_src=source)
        cur = Path(x["path"])
        sorted_now = cur.parent.parent == store.clips_dir() / "unsorted" or \
            cur.parent.parent.parent == store.clips_dir() / "channels"
        if cid is None and not sorted_now:
            continue                                   # never sorted: an Unsorted clip stays where it is
        dest = folder_for(cid) / sub_folder(cur)
        if cur.parent == dest:
            continue
        _, msg = publish.rename_clip(store.clip(x["id"]), cur.stem, worker, folder=dest)
        if msg:
            notes.append(f"{cur.name}: {msg}")
    for x in store.family(c):
        info = publish.read_info(x)
        ch = channel(cid)
        info["channel"] = {"id": cid, "name": ch["name"] if ch else "Unsorted", "chosen_by": source,
                           "reason": reason or (json.loads(x["channel_hint"]).get("reason") if x.get("channel_hint") else "")}
        publish.write_info(x["path"], info)
    notes += publish.refresh_auto(store.clip(c["id"]), worker)
    return notes


def on_new_clip(worker, cid, measure=True):
    """After-clip step (before titles): suggest a channel; clear cases go to that channel, others stay Unsorted.
    A channel you chose yourself is never changed."""
    c = store.clip(cid)
    if not c:
        return
    root = store.family_root(c) or c
    if c.get("parent_id"):                             # a copy always joins its original's channel
        if root.get("channel_hint") and c.get("channel_hint") != root["channel_hint"]:
            store.update_clip(c["id"], channel_hint=root["channel_hint"])
        if c.get("channel") != root.get("channel") or root.get("channel"):
            assign(c, root.get("channel"), root.get("channel_src") or "", worker=None)
        return
    if root.get("channel_src") == "manual":           # your choice stays; copies made later join it too
        if any(x.get("channel") != root.get("channel") for x in store.family(root)):
            assign(root, root.get("channel"), "manual", worker=None)
        return
    old = (hint_of(root) or {}).get("signals") or {}          # motion and loudness do not change: measure once
    s = suggest(c, measure=measure, known_motion=old.get("motion"),
                known_loud=tuple(old["loudness"]) if old.get("loudness") else None)
    hint = json.dumps({"channel": s["channel"] or s.get("top"), "top_score": s.get("top_score"), "reason": s["reason"], "signals": s["signals"], "scores": s["scores"],
                       "parts": s["parts"], "t": time.time()}, ensure_ascii=False)
    for x in store.family(c):
        store.update_clip(x["id"], channel_hint=hint)
    dflt = store.streamer_default_channel(c["streamer"]) if not s["channel"] else None
    if dflt and channel(dflt):                         # no clear winner: the streamer's default channel (if set)
        assign(c, dflt, "streamer default", f"{s['reason']} No clear winner, so the streamer's default channel "
               f"({channel(dflt)['name']}) is used.", worker=None)
    elif not s["channel"] and s.get("top"):            # not clear, but one channel scores best (>= 20): show it
        assign(c, s["top"], "top score", s["reason"], worker=None)
    else:
        assign(c, s["channel"], "suggested" if s["channel"] else "", s["reason"], worker=None)
    maybe_auto_remake(worker, store.clip(root["id"]))


def maybe_auto_remake(worker, root):
    """Setting (off by default): when the channel is decided after the clip was cut in another look, make a copy in
    the channel's hook/layout look automatically (low priority, once). Titles, hashtags, folder and caption look are
    applied anyway; only the burned-in hook and layout need this second encode."""
    import publish
    if not root or not root.get("channel") or not store.get_setting("channel_auto_remake", False) or worker is None:
        return
    if store.clip_children(root["id"], "remake") or any(j["kind"] == "channel_remake" and
                                                       j["params"].get("clip_id") == root["id"]
                                                       for j in store.open_jobs()):
        return
    made_in = ((publish.read_info(root).get("layout") or {}).get("channel_style") or {}).get("channel")
    if made_in == root["channel"]:
        return
    worker.submit("channel_remake", f"Auto remake in channel look: {Path(root['path']).name}",
                  {"clip_id": root["id"], "hook_source": "automatic after the channel was decided"}, prio=jobs.LOW)


def remake_job(worker, jid, p):
    """New copy of a clip in its channel's look (hook font/colour or no hook, layout). The old copies are kept.
    Captions in the channel's caption style are added automatically afterwards."""
    import live
    import publish
    c = store.clip(p["clip_id"])
    if not c:
        raise jobs.Fail("That clip is gone.")
    root = store.family_root(c) or c
    pick = None
    edit = p.get("variant") == "edit"                       # editor Save (editsave.py): trim + look in ONE render
    if p.get("layout"):                                     # "Change layout" in the Library: a NEW copy, old kept
        p = {**p, "look": "viral", "variant": "edit" if edit else "layout"}
        if p["layout"] == "auto":
            import postworthy
            pw = postworthy.score_clip(root["id"]) or {}
            lp = pw.get("layout_pick") or {}
            pick = {"layout": lp.get("layout") or "cinematic", "why": lp.get("why") or "auto", "by": "auto (re-scored)"}
        else:
            import postworthy
            if p["layout"] not in postworthy.LAYOUTS:
                raise jobs.Fail(f"Unknown layout '{p['layout']}'.")
            pick = {"layout": p["layout"], "why": "chosen by you in the Library (Change layout)", "by": "you"}
    viral_look = p.get("look") == "viral"
    st = style(root.get("channel"), look=p.get("look"))
    if st and not viral_look and not st.get("channel") and p.get("variant") not in ("hook", "edit"):
        st = None                                           # "Remake in channel look" still needs a channel
    if not st and p.get("variant") in ("hook", "edit"):
        st = {"channel": None, "name": "Unsorted", "hook_mode": "chat", "hook_fontfile": None, "hook_color": None,
              "layout": None}                               # hook version of an Unsorted clip: default look
    if not st:
        raise jobs.Fail("Choose a channel for this clip first.")
    if not store.has_permission(root["streamer"]):
        raise jobs.Fail(f"Permission for {root['streamer']} is not confirmed.")
    done = [x for x in store.clip_children(root["id"], p.get("variant") or "remake") if x["job_id"] == jid]
    if done:
        return "done", f"Already made: {Path(done[0]['path']).name}.", {}
    info = publish.read_info(root)
    opts = info.get("hook_options") or []
    hook = info.get("hook_used") or (info.get("settings") or {}).get("hook") or (opts[0]["text"] if opts else "")
    import hooks_v2
    if hooks_v2.enabled() and not p.get("hook"):          # 3 grounded options in this channel's style
        hint = hint_of(root) or {}
        f0 = publish.facts(root)
        _loud = (hint.get("signals") or {}).get("loudness")
        sig = hooks_v2.signals_from_facts(f0, (hint.get("signals") or {}).get("motion"), hooks_v2.peak_of(root, info),
                                          _loud[2] if _loud else None)
        hook, v2opts = hooks_v2.choose(sig, st["channel"], st)
        opts = [{"text": o["text"], "why": o["support"], "support": o["support"]} for o in v2opts]
    if p.get("hook") is not None and p.get("hook") != "":
        hook = p["hook"]                                    # chosen or typed by you in the Library
    if not hook and not hooks_v2.enabled() and st["hook_mode"] == "chat":  # older clip without hook options
        f = publish.facts(root)
        opts = live.make_hooks({"msgs": f.get("msgs"), "x": f.get("x"), "baseline": f.get("base"),
                                "top": f.get("top") or []}, f.get("game") or "")
        hook = opts[0]["text"] if opts else ""
    if st["hook_mode"] == "none" and not p.get("hook"):
        hook = ""
    if p.get("hook"):
        st = {**st, "hook_forced": True}                    # your chosen/typed hook is shown even on a no-hook channel
    if p.get("hook_pos"):                                   # editor: you moved / resized the hook
        st = {**st, "hook_pos": p["hook_pos"]}
    if p.get("hook_off"):                                   # editor: you removed the hook
        hook, st = "", {**st, "hook_mode": "none", "hook_forced": False}
    variant = p.get("variant") or "remake"
    out = Path(root["path"]).with_name(Path(root["path"]).stem + (
        "_edit.mp4" if variant == "edit" else f"_{pick['layout']}.mp4" if variant == "layout" else
        "_viral.mp4" if viral_look and variant == "remake" else "_styled.mp4" if variant == "remake" else "_hook.mp4"))
    if edit:
        import captions
        out = captions.free_name(out)                       # every Save is a new file; the old one is moved away later
    trim = (float(p["start"]), float(p["end"])) if p.get("start") is not None and p.get("end") is not None else None
    hsrc = p.get("hook_source") or "best grounded option"
    pwb = (info.get("post_worthy") or {}).get("best_line")      # measured WITH loudness when the clip was scored
    if pwb and not p.get("hook") and not edit and st.get("hook_mode") != "none" and (viral_look or variant == "layout"):
        hook = pwb["text"]
        hsrc = f"best line of the transcript, said at {pwb['at']:.0f} s: \"{pwb['sentence']}\" ({pwb['why']})"
        opts = [{"text": hook, "why": hsrc, "support": hsrc}] + [o for o in opts if o.get("text") != hook][:2]
    elif not p.get("hook") and opts and str(opts[0].get("support", "")).startswith("best line") \
            and hook == opts[0].get("text"):
        hsrc = opts[0]["support"]
    cprompt = ((info.get("post_worthy") or {}).get("comment_prompt"))
    extra_info = {"remade_for_channel": st["name"], "remade_from": Path(root["path"]).name,
                  "hook_options": opts, "hook_used": hook, "hook_peak_pos": hooks_v2.peak_of(root, info),
                  "hook_source": hsrc}
    if pick:
        extra_info.update(layout_pick=pick, comment_prompt=cprompt)
    if root.get("kind") == "live" and trim:                # editor Save with your own start/end
        pl = live.plan_clip(root["streamer"], trim[0], trim[1])
        if not pl or pl["dur"] < 3:
            raise jobs.Fail("The recording does not cover that start/end any more.")
        piece = out.with_name(f"piece_live_{jid}.{'mp4' if pl['segs'][0]['format'] == 'fmp4' else 'ts'}")
        worker.step(jid, "Step 1 of 2: copying your chosen part out of the recording...")
        peak = max(0.0, min(trim[1] - trim[0], root["moment"] + 5 - trim[0] - 6))
        try:
            live.copy_segments(pl["segs"], piece)
            lay = live.encode(worker, jid, piece, pl["pre"], pl["dur"], hook, out, root["streamer"], st,
                              peak_pos=peak, pick=pick, extra={"comment_prompt": cprompt})
            out = Path(lay.pop("_out"))
        finally:
            piece.unlink(missing_ok=True)
        info2 = {k: v for k, v in info.items() if k not in ("captions", "captioned_from", "title", "description",
                                                           "hashtags", "original_file_name", "file_name")}
        info2.update(layout=lay, review="needs_review", **extra_info, clip_seconds=pl["dur"],
                     source={"segments": [{k: x[k] for k in ("path", "start", "end", "prefix", "format")}
                                          for x in pl["segs"]], "pre": pl["pre"], "dur": pl["dur"]})
        ev = store.event(root["event_id"]) or {"id": root["event_id"], "streamer": root["streamer"], "t": root["moment"]}
        nc, _ = live.register_live_clip(jid, ev, out, info2, trim[0], trim[0] + pl["dur"], variant=variant,
                                        parent_id=root["id"])
        if nc:
            worker.clip_made(nc["id"])
    elif root.get("kind") == "live":
        src = info.get("source") or {}
        segs = src.get("segments") or []
        for x in segs:
            f = Path(x["path"])
            if not f.exists() or f.stat().st_size < x["end"]:
                raise jobs.Fail("The recording this clip came from was deleted, so it cannot be re-made.")
            if not store.inside(f, store.rec_dir()):
                raise jobs.Fail("The recording is outside the recordings folder.")
        if not segs:
            raise jobs.Fail("This live clip has no recording information, so it cannot be re-made.")
        piece = out.with_name(f"piece_live_{jid}.{'mp4' if segs[0].get('format') == 'fmp4' else 'ts'}")
        worker.step(jid, f"Copying the moment out of the recording ({st['name']} look)...")
        try:
            live.copy_segments(segs, piece)
            lay = live.encode(worker, jid, piece, src["pre"], src["dur"], hook, out, root["streamer"], st,
                              peak_pos=hooks_v2.peak_of(root, info), pick=pick, extra={"comment_prompt": cprompt})
            out = Path(lay.pop("_out"))
        finally:
            piece.unlink(missing_ok=True)
        info2 = {k: v for k, v in info.items() if k not in ("captions", "captioned_from", "title", "description",
                                                           "hashtags", "original_file_name", "file_name")}
        info2.update(layout=lay, review="needs_review", **extra_info)
        ev = store.event(root["event_id"]) or {"id": root["event_id"], "streamer": root["streamer"], "t": root["moment"]}
        nc, _ = live.register_live_clip(jid, ev, out, info2, root["start"], root["end"], variant=variant,
                                        parent_id=root["id"])
        if nc:
            worker.clip_made(nc["id"])
    else:
        from recovery import NET
        if not NET.online:
            raise jobs.Fail("OFFLINE: this VOD clip is downloaded again from Twitch. Try when the internet is back.")
        ses = store.session(root["session_id"]) if root.get("session_id") else None
        if not ses:
            raise jobs.Fail("The search result this VOD clip came from is gone, so it cannot be re-made.")
        s = {"before": max(0, root["moment"] - root["start"]), "after": max(1, root["end"] - root["moment"]),
             "hook": hook, "top": 1, "gap": 90, "fixed": True}      # same start/end as the original
        t_at = root["moment"]
        if trim:                                            # editor Save with your own start/end (as in a re-cut)
            a, b = trim
            s = {**s, "before": max(0.0, t_at - a), "after": max(1.0, b - t_at)}
            if a > t_at:
                s = {**s, "before": 0.0, "after": b - a}
                t_at = a
            extra_info["smart_length"] = {"mode": "edited by you", "start": a, "end": b, "length": round(b - a, 2),
                                          "reason": f"You chose start/end in the editor: {b - a:.1f} s."}
        worker._cut_piece(jid, ses, t_at, s, out, f"piece_remake_{jid}.mp4",
                          extra={**extra_info, "event": info.get("event"), "hook_fixed": True},
                          how=f"Re-made in the {st['name']} look", style=st,
                          fields={"variant": variant, "parent_id": root["id"], "game": root.get("game")})
    made = [x for x in store.clip_children(root["id"], variant) if x["job_id"] == jid]
    name = Path(made[0]["path"]).name if made else out.name
    if (viral_look or variant == "layout") and made and not edit:   # Viral / layout version: captions follow
        import captions
        captions.queue(worker, made[0], why="viral re-render")
    return "done", f"Made {name} in the {st['name']} look. Captions in its style follow automatically.", {"clips": [name]}


def sort_all_job(worker, jid, p):
    """One time (and from the Library button): suggest channels for clips that have no suggestion yet."""
    roots = [c for c in store.clips() if not c.get("parent_id") and Path(c["path"]).exists()
             and (p.get("all") or not c.get("channel_hint")) and c.get("channel_src") != "manual"]
    counts = {"sorted": 0, "unsorted": 0}
    for k, c in enumerate(roots, 1):
        worker.step(jid, f"Suggesting a channel for clip {k} of {len(roots)} (measuring motion)...")
        if jid in worker.cancel_ids:
            raise jobs.Cancelled()
        on_new_clip(worker, c["id"])
        counts["sorted" if store.clip(c["id"]).get("channel") else "unsorted"] += 1
    store.set_setting("channels_v1", True)
    return "done", (f"Channel suggestions for {len(roots)} clip(s): {counts['sorted']} clearly fit a channel, "
                    f"{counts['unsorted']} are Unsorted (you choose)."), {}


def hint_of(c):
    try:
        return json.loads(c.get("channel_hint") or "null")
    except ValueError:
        return None
