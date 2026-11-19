"""Hook list 2026 (setting hook_list_on, default on): your own hook list, editable in Settings > Hook library
(themes named list-curiosity, list-payoff, list-stakes, list-reaction, list-chat, list-save, list-cinematic,
list-comments). The old library hooks and the Hooks v3 templates are switched OFF, never deleted.

Same grounding rule as before: a hook is offered only when its signal is really in the clip.
  any      always allowed (lowest priority)
  payoff   a detected crash, fail or reveal (post-worthy payoff) or a big picture change in the gameplay
  fail     a detected fail/crash, or fail words in the transcript at a loud moment / chat spike
  loud     loudest moment >= hook_loud_db (15 dB) above the clip's normal level
  laugh    laughter in chat or the transcript
  chat4    chat at 4x normal or more (>= 5 messages)
  tip      tip / secret / hidden / trick words in the transcript
  calm     low chat, quiet, calm footage
  debate   the transcript asks a right/wrong, fair, "would you", "should I" kind of question
{name} = the streamer's display name, {game} = short game name. Hooks 3-6 words (a few 2/7 allowed), on screen from
0 s (first 2 s guaranteed). The transcript's real best line still goes first (hooks_v2.with_best_line).
A "Comments" hook always comes with a matching comment prompt in the caption (paired_prompt).
"""
import random
import re
import time

import store

# (theme/category, signal, text) exactly as given on 2026-11-19
LIST_2026 = [
    ("list-curiosity", "any", "WAIT FOR THE ENDING"),
    ("list-curiosity", "any", "WATCH WHAT HAPPENS NEXT"),
    ("list-curiosity", "any", "WAIT, WHAT?!"),
    ("list-curiosity", "any", "NOBODY SAW THIS COMING"),
    ("list-curiosity", "any", "DID THAT JUST HAPPEN?"),
    ("list-payoff", "payoff", "THIS SHOULDN’T BE POSSIBLE IN {game}"),
    ("list-payoff", "payoff", "NOBODY EXPECTED THIS IN {game}"),
    ("list-payoff", "payoff", "THE CRAZIEST {game} MOMENT YET"),
    ("list-stakes", "fail", "{name} ALMOST LOST IT ALL"),
    ("list-stakes", "fail", "ONE MISTAKE CHANGED EVERYTHING"),
    ("list-stakes", "fail", "THIS WENT WRONG INSTANTLY"),
    ("list-reaction", "loud", "{name}’S REACTION IS UNREAL"),
    ("list-reaction", "loud", "{name} COULDN’T BELIEVE IT"),
    ("list-reaction", "loud", "THE SCREAM SAYS IT ALL"),
    ("list-reaction", "laugh", "{name} CAN’T STOP LAUGHING"),
    ("list-reaction", "laugh", "HE COULDN’T HOLD IT IN"),
    ("list-chat", "chat4", "CHAT LOST IT AT THIS"),
    ("list-chat", "chat4", "CHAT WENT INSTANTLY CRAZY"),
    ("list-save", "tip", "SAVE THIS FOR YOUR PLAYTHROUGH"),
    ("list-save", "tip", "MOST PLAYERS MISS THIS"),
    ("list-save", "tip", "THIS {game} TRICK WORKS"),
    ("list-save", "tip", "A DETAIL YOU MISSED"),
    ("list-cinematic", "calm", "THE DETAIL IN THIS IS INSANE"),
    ("list-cinematic", "calm", "{game} LOOKS UNREAL HERE"),
    ("list-comments", "any", "WOULD YOU DO THIS?"),
    ("list-comments", "debate", "RIGHT OR WRONG?"),
]
THEMES = {"list-curiosity": "Curiosity", "list-payoff": "Payoff", "list-stakes": "Stakes", "list-reaction": "Reaction",
          "list-chat": "Chat", "list-save": "Save", "list-cinematic": "Cinematic", "list-comments": "Comments"}
PROMPTS = {"WOULD YOU DO THIS?": "Would you do this? Yes or no 👇",
           "RIGHT OR WRONG?": "Right or wrong? Tell us why 👇"}
# strongest evidence first; [any] hooks last
SIGNAL_RANK = {"payoff": 0, "fail": 1, "loud": 2, "laugh": 2, "chat4": 3, "tip": 3, "debate": 3, "calm": 4, "any": 9}
MAX_CHARS = 40
STILL_OK = {"tip", "calm", "debate"}      # on a still menu/lobby picture only these can be true
CINEMATICS_OK = {"list-cinematic", "list-curiosity", "list-comments", "list-payoff"}


def enabled():
    return bool(store.get_setting("hook_list_on", True))


def seed():
    """Once: add the list (themes list-*) and switch every OLD library hook off (kept, not deleted)."""
    import hooklib
    hooklib.ready()
    with store.connect() as con:
        if con.execute("SELECT value FROM settings WHERE key='hooklist2026_seeded'").fetchone():
            return
        old = con.execute("UPDATE hook_library SET enabled=0 WHERE grp NOT LIKE 'list-%' AND enabled=1").rowcount
        for grp, sig, text in LIST_2026:
            h = hooklib.parse_hook({"text": text, "signal": sig, "grp": grp})
            if not con.execute("SELECT 1 FROM hook_library WHERE grp=? AND text=?", (grp, h["text"])).fetchone():
                con.execute("INSERT INTO hook_library (grp, text, signal, enabled, created) VALUES (?, ?, ?, 1, ?)",
                            (grp, h["text"], h["signal"], time.time()))
        for grp, theme in THEMES.items():
            con.execute("INSERT OR IGNORE INTO hook_themes (grp, theme) VALUES (?, ?)", (grp, theme))
        con.execute("INSERT OR REPLACE INTO settings VALUES ('hooklist2026_seeded', 'true')")
        con.execute("INSERT OR REPLACE INTO settings VALUES ('hooklist2026_old_disabled', ?)", (str(old),))
    print(f"[hooks] hook list 2026 added; {old} old library hooks switched off (kept)")


GENERAL_V1 = [("THIS SHOULDN’T BE POSSIBLE IN GTA 6", "THIS SHOULDN’T BE POSSIBLE IN {game}"),
              ("NOBODY EXPECTED THIS IN GTA 6", "NOBODY EXPECTED THIS IN {game}"),
              ("THE CRAZIEST GTA 6 MOMENT YET", "THE CRAZIEST {game} MOMENT YET"),
              ("THIS GTA 6 TRICK WORKS", "THIS {game} TRICK WORKS"), ("GTA 6 LOOKS UNREAL HERE", "{game} LOOKS UNREAL HERE"),
              ("WOULD YOU DO THIS IN GTA 6?", "WOULD YOU DO THIS?")]


def generalise():
    """Once: the hook list's GTA 6 lines name whatever game is really played (GTA 6 stays one example)."""
    with store.connect() as con:
        if con.execute("SELECT value FROM settings WHERE key='hooks_general_v1'").fetchone():
            return
        for old, new in GENERAL_V1:
            if not con.execute("SELECT 1 FROM hook_library WHERE text=?", (new,)).fetchone():
                con.execute("UPDATE hook_library SET text=? WHERE text=? AND grp LIKE 'list-%'", (new, old))
        con.execute("INSERT OR REPLACE INTO settings VALUES ('hooks_general_v1', 'true')")


_ready = False


def ready():
    global _ready
    if not _ready:
        seed()
        generalise()
        _ready = True


def enrich(sig, pm=None, words=None):
    """Add what the post-worthy check measured (payoff, loudness, words) to the hook signals. Never invents."""
    if pm:
        s = pm.get("signals") or {}
        if s.get("payoff"):
            sig["payoff"] = s["payoff"]
        if sig.get("loud_db") is None and (s.get("loud") or {}).get("value") is not None:
            sig["loud_db"] = s["loud"]["value"]
        if s.get("picture", {}).get("value") is not None and sig.get("motion") is None:
            sig["pw_motion"] = s["picture"]["value"]
    if words and not sig.get("words"):
        sig["words"] = words
        if not sig.get("transcript"):
            sig["transcript"] = " ".join(w["w"] for w in words)
    return sig


def _rows():
    ready()
    with store.connect() as con:
        off = {r[0] for r in con.execute("SELECT grp FROM hook_themes WHERE enabled=0")}
        rows = [dict(r) for r in con.execute("SELECT * FROM hook_library WHERE enabled=1 AND grp LIKE 'list-%'")]
    return [r for r in rows if r["grp"] not in off]


def _fill(tmpl, name, game):
    if ("{name}" in tmpl and not name) or ("{game}" in tmpl and not game):
        return ""
    return tmpl.replace("{name}", name).replace("{game}", game).strip()


def options(sig, channel_id=None, streamer=None, n=3):
    """Up to n grounded hooks from the list, one per category, strongest signal first; a neutral hook only when
    nothing fits. Each option: {"text", "form", "support", "signal", "library_id", "grounded", "v3"}."""
    import hooklib
    import hooks_v2
    import viral
    ev = hooklib.evidence(sig)
    name = hooks_v2.clean(sig.get("display") or streamer or sig.get("streamer") or "")
    import contentkind
    kind = contentkind.detect(sig.get("game"), store.streamer_content_type(streamer or sig.get("streamer") or ""),
                              sig.get("transcript"))
    game = hooks_v2.short_game(contentkind.game_of(sig.get("game"), kind))   # only a real game, else ""
    is_gta6 = bool(re.search(r"GRAND THEFT AUTO VI\b|GTA ?(6|VI)\b", (sig.get("game") or "").upper()))
    gp = sig.get("gameplay") or {}
    mot = sig.get("motion")
    import channels
    still = gp.get("still") or (mot is not None and mot < channels.STILL)
    used = hooklib.recent_uses(streamer or sig.get("streamer"))
    import postworthy
    tr = sig.get("transcript") or ""
    laugh_said = bool(postworthy.LAUGH_RE.search(tr) or hooklib.LAUGH_TEXT_RE.search(tr))
    if laugh_said and "laugh" in ev and not ev["laugh"].startswith("laughter in the transcript"):
        ev = {**ev, "laugh": ev["laugh"] + "; laughter in the transcript too"}
    rnd = random.Random(f"{streamer}{sig.get('msgs')}{sig.get('x')}{len(sig.get('transcript') or '')}{sig.get('peak_pos')}")
    cand = []
    for r in _rows():
        s = r["signal"]
        if s not in ev:
            continue
        if still and s not in STILL_OK and not ("chat4" in ev):
            continue                                     # menu / lobby: no hype claims
        if s == "laugh" and r["grp"] == "list-reaction" and not laugh_said:
            continue                                     # "{name} can't stop laughing": the streamer must laugh, not chat
        if channel_id == 1 and r["grp"] not in CINEMATICS_OK:
            continue                                     # Cinematics: calm / curiosity / comments / payoff only
        if kind != "gaming" and re.search(r"PLAYTHROUGH|PLAYERS|\{game\}", r["text"]):
            continue                                     # game-only hooks never on talk / IRL / sports / music...
        text = _fill(r["text"], name, game)
        if not text or text in used or len(text) > MAX_CHARS:
            continue
        if re.search(r"\bGTA ?(6|VI)\b", text) and not is_gta6:
            continue                                     # truth rule: never say GTA 6 when the game is something else
        cand.append((SIGNAL_RANK.get(s, 5), rnd.random(), r["grp"],
                     {"text": text, "form": THEMES.get(r["grp"], r["grp"]), "support": f"[{s}] {ev[s]}",
                      "signal": s, "library_id": r["id"], "theme": r["grp"], "grounded": True, "v3": True,
                      "source": "hook list 2026"}))
    cand.sort(key=lambda c: (c[0], c[1]))
    out, cats, seen = [], set(), set()
    for _, _, grp, o in cand:                            # one per category first (variety), then the rest
        if grp in cats or o["text"] in seen:
            continue
        cats.add(grp)
        seen.add(o["text"])
        out.append(o)
        if len(out) == n:
            return out
    for _, _, grp, o in cand:
        if o["text"] not in seen:
            seen.add(o["text"])
            out.append(o)
            if len(out) == n:
                return out
    if not out:
        out.append({"text": viral.neutral_hook(sig.get("display") or sig.get("streamer"), sig.get("game")),
                    "form": "neutral", "support": "neutral: no hook in your list has its signal in this clip",
                    "neutral": True, "grounded": True, "v3": True})
    return out


def paired_prompt(hook):
    """The matching comment prompt when the hook is a Comments hook, else None."""
    h = (hook or "").strip().upper().replace("'", "’")
    if not h:
        return None
    if h in PROMPTS:
        return PROMPTS[h]
    try:
        for r in _rows():
            if r["grp"] != "list-comments":
                continue
            rx = re.escape(r["text"]).replace(re.escape("{name}"), ".+").replace(re.escape("{game}"), ".+")
            if re.fullmatch(rx, h):
                return PROMPTS.get(r["text"]) or (h.capitalize().replace("’", "'") + " 👇")
    except Exception:
        return None
    return None
