"""Hook library (Stage 5D): editable hooks per streamer theme / channel, offered ONLY when their signal is in the clip.

Signals (grounding rule):
  any    always allowed, lowest priority
  chat   chat spike at or over the threshold (x normal >= the live threshold and >= 5 messages)
  laugh  laugh words/emotes in chat (>= 8% of the spike) or laugh words in the transcript
  loud   loudest moment clearly above the clip's normal level (>= hook_loud_db, default 15 dB)
  calm   low chat (< 1.5x normal) and quiet (< 10 dB peak) or calm footage
  tip    transcript has tip / secret / hidden / trick / theory words (English, Hindi/Hinglish lists too)
  speech transcript has enough words (>= 25)
Never the same hook for the same streamer within 2 days (setting). Data lives in SQLite (tables hook_library,
hook_themes, hook_usage), seeded once from studio/data/hooks_default.json.
"""
import json
import random
import re
import time
from pathlib import Path

import store

DEFAULT_FILE = Path(__file__).resolve().parent / "data" / "hooks_default.json"
SIGNALS = ("any", "chat", "laugh", "loud", "calm", "tip", "speech", "payoff", "fail", "chat4", "debate")
SIGNAL_NAMES = {"any": "always allowed", "chat": "chat spike", "laugh": "laughter", "loud": "loud reaction",
                "calm": "calm moment", "tip": "tip/secret words", "speech": "enough talking",
                "payoff": "payoff (crash, fail, reveal or big picture change)", "fail": "a fail",
                "chat4": "chat at 4x or more", "debate": "debate-style question"}
DEBATE_RE = re.compile(r"\b(right or wrong|was (that|i|he|she) wrong|is (that|this) fair|was (that|it) fair|"
                       r"should (i|we|he|she|they) have|would you|what would you do|who(?:'s| is| was) right|"
                       r"whose fault|my fault|his fault|her fault|agree or|do you agree|good or bad)\b", re.I)
HOOK_RE = re.compile(r"^([^\[\]]+?)\s*\[(\w+)\]\s*$")
TEXT_OK = re.compile(r"^[A-Za-z0-9 !?.,'’\-:{}]{2,48}$")   # {name} = streamer, {game} = short game name
TIP_RE = re.compile(r"\b(tips?|tricks?|secrets?|hidden|theor(y|ies)|easter eggs?|did you know|how to)\b", re.I)
LAUGH_TEXT_RE = re.compile(r"\b(haha+|hahaha\w*|lol|lmao|laughing)\b", re.I)
REPEAT_DAYS = 2


def _init():
    with store.connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS hook_library (id INTEGER PRIMARY KEY AUTOINCREMENT, grp TEXT NOT NULL,
            text TEXT NOT NULL, signal TEXT NOT NULL DEFAULT 'any', enabled INTEGER NOT NULL DEFAULT 1, created REAL);
        CREATE TABLE IF NOT EXISTS hook_themes (grp TEXT PRIMARY KEY, theme TEXT, enabled INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS hook_usage (id INTEGER PRIMARY KEY AUTOINCREMENT, streamer TEXT, text TEXT, t REAL);
        """)
        seeded = con.execute("SELECT value FROM settings WHERE key='hooklib_seeded'").fetchone()
        if seeded:
            return
        d = json.loads(DEFAULT_FILE.read_text("utf-8"))
        for grp, theme in d["themes"].items():
            con.execute("INSERT OR IGNORE INTO hook_themes (grp, theme) VALUES (?, ?)", (grp, theme))
        for grp, items in d["hooks"].items():
            for raw in items:
                m = HOOK_RE.match(raw)
                text, sig = (m.group(1), m.group(2)) if m else (raw, "any")
                con.execute("INSERT INTO hook_library (grp, text, signal, created) VALUES (?, ?, ?, ?)",
                            (grp, text.strip(), sig, time.time()))
        con.execute("INSERT OR REPLACE INTO settings VALUES ('hooklib_seeded', 'true')")


_ready = False


def ready():
    global _ready
    if not _ready:
        _init()
        _ready = True


def enabled():
    return bool(store.get_setting("hook_library_on", True))


# ---------------- data access ----------------
def all_hooks():
    ready()
    with store.connect() as con:
        rows = con.execute("SELECT * FROM hook_library ORDER BY grp, id").fetchall()
        themes = con.execute("SELECT * FROM hook_themes ORDER BY grp").fetchall()
    return [dict(r) for r in rows], [dict(t) for t in themes]


def parse_hook(d):
    text = str(d.get("text", "")).strip().replace("'", "’").upper().replace("{NAME}", "{name}").replace("{GAME}", "{game}")
    sig = str(d.get("signal", "any")).strip().lower()
    grp = str(d.get("grp", "")).strip().lower()
    if not TEXT_OK.match(text.replace("’", "'")):
        raise store.Bad("Hook: 2-48 English letters, numbers, spaces and ! ? . , ' - : only ({name} for the streamer).")
    n = len(text.replace("{name}", "X").split())
    if not 2 <= n <= 7:
        raise store.Bad("A hook should be 3 to 6 words (2-7 allowed).")
    if sig not in SIGNALS:
        raise store.Bad(f"Signal must be one of: {', '.join(SIGNALS)}.")
    if not re.fullmatch(r"[a-z0-9_@\-.]{1,40}", grp):
        raise store.Bad("Theme name: a streamer name (e.g. xqc) or ch1 / ch3 / general / hinglish.")
    return {"text": text, "signal": sig, "grp": grp, "enabled": 1 if d.get("enabled", True) else 0}


def add_hook(d):
    h = parse_hook(d)
    ready()
    with store.connect() as con:
        con.execute("INSERT INTO hook_library (grp, text, signal, enabled, created) VALUES (?, ?, ?, ?, ?)",
                    (h["grp"], h["text"], h["signal"], h["enabled"], time.time()))
        con.execute("INSERT OR IGNORE INTO hook_themes (grp, theme) VALUES (?, ?)", (h["grp"], ""))


def edit_hook(hid, d):
    h = parse_hook(d)
    ready()
    with store.connect() as con:
        n = con.execute("UPDATE hook_library SET grp=?, text=?, signal=?, enabled=? WHERE id=?",
                        (h["grp"], h["text"], h["signal"], h["enabled"], hid)).rowcount
        con.execute("INSERT OR IGNORE INTO hook_themes (grp, theme) VALUES (?, ?)", (h["grp"], ""))
    if not n:
        raise store.Bad("That hook is gone.")


def delete_hook(hid):
    ready()
    with store.connect() as con:
        con.execute("DELETE FROM hook_library WHERE id=?", (hid,))


def set_theme(grp, theme, on=True):
    grp = str(grp).strip().lower()
    if not re.fullmatch(r"[a-z0-9_@\-.]{1,40}", grp):
        raise store.Bad("Theme name: a streamer name or ch1 / ch3 / general / hinglish.")
    theme = str(theme or "").strip()[:80]
    ready()
    with store.connect() as con:
        con.execute("INSERT INTO hook_themes (grp, theme, enabled) VALUES (?, ?, ?) ON CONFLICT(grp) DO UPDATE SET "
                    "theme=excluded.theme, enabled=excluded.enabled", (grp, theme, 1 if on else 0))


def record_use(streamer, text):
    if not streamer or not text:
        return
    ready()
    with store.connect() as con:
        con.execute("INSERT INTO hook_usage (streamer, text, t) VALUES (?, ?, ?)", (streamer.lower(), text, time.time()))


def recent_uses(streamer):
    ready()
    days = float(store.get_setting("hook_repeat_days", REPEAT_DAYS))
    with store.connect() as con:
        rows = con.execute("SELECT text FROM hook_usage WHERE streamer=? AND t>=?",
                           ((streamer or "").lower(), time.time() - days * 86400)).fetchall()
    return {r[0] for r in rows}


# ---------------- grounding ----------------
def evidence(sig):
    """Which signals are really present in this clip, with the proof for each. {signal: "why"}."""
    import live
    import hooks_v2
    cats = {name: rx for name, rx, _ in live.CATEGORIES}
    ev = {"any": "always allowed (lowest priority)"}
    x, msgs = sig.get("x") or 0, sig.get("msgs") or 0
    thr = float(store.get_setting("live_threshold", live.SPIKE_X) or live.SPIKE_X)
    if x >= thr and msgs >= 5:
        ev["chat"] = f"chat spike {x}x normal ({msgs} messages in 10 s)"
    laugh, hits = hooks_v2._share(sig, cats["laugh"])
    text = sig.get("transcript") or ""
    extra_laugh = _word_list("laugh")
    tl = LAUGH_TEXT_RE.findall(text) + [w for w in extra_laugh if re.search(rf"\b{re.escape(w)}\b", text, re.I)]
    if laugh >= 0.08 and hits:
        ev["laugh"] = "laugh words in chat: " + ", ".join(f"{w} ({n})" for w, n in hits[:3]) + f" = {laugh:.0%}"
    elif tl:
        ev["laugh"] = f"laughter in the transcript: '{tl[0]}'"
    loud_db = sig.get("loud_db")
    need = float(store.get_setting("hook_loud_db", 15))
    if loud_db is not None and loud_db >= need:
        ev["loud"] = f"loudest moment +{loud_db:.1f} dB above the clip's normal level"
    calm_mot = sig.get("motion")
    import channels
    if (x < 1.5 and (loud_db is None or loud_db < 10)) and (calm_mot is None or channels.STILL <= calm_mot < channels.CALM):
        if x or loud_db is not None or calm_mot is not None:
            ev["calm"] = (f"low chat ({x}x normal)" + (f", quiet (+{loud_db:.1f} dB peak)" if loud_db is not None else "")
                          + (f", calm footage (motion {calm_mot})" if calm_mot is not None else ""))
    m = TIP_RE.search(text) or next((re.search(rf"\b{re.escape(w)}\b", text, re.I) for w in _word_list("tip")
                                     if re.search(rf"\b{re.escape(w)}\b", text, re.I)), None)
    if m:
        ev["tip"] = f"transcript says '{m.group(0)}'"
    n_words = len(text.split())
    if n_words >= 25:
        ev["speech"] = f"{n_words} words spoken in the clip"
    # ---- hook list 2026 signals ----
    if x >= 4 and msgs >= 5:
        ev["chat4"] = f"chat {x}x normal ({msgs} messages in 10 s; needs 4x)"
    pay = sig.get("payoff") or {}
    ptype = pay.get("value") if pay.get("on", True) else None
    if ptype in ("crash", "fail", "reveal"):
        ev["payoff"] = f"detected {pay.get('why') or ptype}"
    elif (sig.get("gameplay") or {}).get("scene_change_at") is not None and not (sig.get("gameplay") or {}).get("still"):
        ev["payoff"] = f"big picture change in the gameplay at {sig['gameplay']['scene_change_at']} s"
    if ptype in ("crash", "fail"):
        ev["fail"] = f"detected {pay.get('why') or ptype}"
    else:
        import hooks_v3
        fm = hooks_v3.FAIL.search(text)
        if fm and ((loud_db or 0) >= 10 or (x >= thr and msgs >= 5)):
            ev["fail"] = (f"transcript says '{fm.group(0)}'" + (f" at a loud moment (+{loud_db:.0f} dB)"
                                                                if (loud_db or 0) >= 10 else f" during a {x}x chat spike"))
    dm = DEBATE_RE.search(text)
    if dm:
        ev["debate"] = f"debate-style question in the transcript: '{dm.group(0)}'"
    return ev


def _word_list(kind):
    """Extra editable word lists (Hindi / Hinglish ...) from Settings, used by grounding and channel scores."""
    try:
        import wordlists
        return wordlists.words(kind)
    except Exception:
        return []


def groups_for(streamer, channel_id, language=None):
    grps = []
    if streamer:
        grps.append(streamer.lower())
    grps.append({1: "ch1", 3: "ch3"}.get(channel_id, "general"))
    if language in ("hi", "hinglish"):
        grps.append("hinglish")
    return grps


def options(sig, channel_id=None, streamer=None, n=3, seed=None):
    """Up to n grounded library hooks: streamer theme + channel group (+ Hinglish for Hindi/Hinglish streamers).
    Specific signals (chat/laugh/loud/calm/tip/speech) before [any]; no repeat for the streamer within the setting."""
    if not enabled():
        return []
    ready()
    ev = evidence(sig)
    lang = store.streamer_language(streamer) if streamer else None
    grps = groups_for(streamer, channel_id, lang)
    with store.connect() as con:
        themes_off = {r[0] for r in con.execute("SELECT grp FROM hook_themes WHERE enabled=0")}
        rows = [dict(r) for r in con.execute(
            f"SELECT * FROM hook_library WHERE enabled=1 AND grp IN ({','.join('?' * len(grps))})", grps)]
    used = recent_uses(streamer)
    name = (sig.get("display") or streamer or "").upper()
    import hooks_v2
    game = hooks_v2.short_game(sig.get("game") or "")
    is_gta6 = bool(re.search(r"GRAND THEFT AUTO VI\b|GTA ?(6|VI)\b", (sig.get("game") or "").upper()))
    rnd = random.Random(seed)
    cand = []
    for r in rows:
        if r["grp"] in themes_off or r["signal"] not in ev:
            continue
        text = r["text"].replace("{name}", name).replace("{game}", game).strip()
        if not text or text in used or (not name and "{name}" in r["text"]) or (not game and "{game}" in r["text"]):
            continue
        if re.search(r"\bGTA ?(6|VI)\b", text) and not is_gta6:
            continue                                   # truth rule: never say GTA 6 when the game is something else
        if channel_id == 1 and r["grp"] != "ch1" and r["signal"] not in ("calm", "any"):
            continue                                   # Cinematics: calm hooks only
        pri = (0 if r["signal"] != "any" else 2) + (0 if r["grp"] == (streamer or "").lower() else 1)
        cand.append((pri, rnd.random(), {"text": text, "support": f"[{r['signal']}] {ev[r['signal']]}",
                                         "signal": r["signal"], "library_id": r["id"], "theme": r["grp"],
                                         "grounded": True, "source": "hook library"}))
    cand.sort(key=lambda c: (c[0], c[1]))
    out, seen = [], set()
    for _, _, o in cand:
        if o["text"] in seen:
            continue
        seen.add(o["text"])
        out.append(o)
        if len(out) == n:
            break
    return out
