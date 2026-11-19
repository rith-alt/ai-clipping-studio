"""Editable word lists for other languages (Hindi / Hinglish to start), used by the channel score and hook grounding.

Kinds: laugh (laughter / fun), excite (excitement / shock), tip (tips, secrets, theories). Stored as settings
(one space-separated list per kind). These are starting guesses written by an AI: improve them in Settings.
Chat words are matched in upper case (like Twitch emotes); transcript words in any case, Roman or Devanagari.
"""
import re

import store

DEFAULTS = {
    "laugh": "hasi hansi haha hehe mazza mazaa maza lol lmao हँसी हंसी मज़ा मजा हाहा हा_हा",
    "excite": "bhai bhaiya kya kyaa zabardast jabardast kamaal mast pagal arre arey oye wow bawal toofan "
              "भाई क्या ज़बरदस्त जबरदस्त कमाल पागल अरे बवाल",
    "tip": "trick tarika tareeka secret raaz chhupi chupi chhupa hidden jugaad dhyan dekho seekho ट्रिक तरीका राज़ "
           "छुपी छुपा जुगाड़ ध्यान सीखो",
}
NAMES = {"laugh": "Laughter / fun", "excite": "Excitement / shock", "tip": "Tips / secrets / theories"}

# Built in for more languages (always used, next to your own list): Telugu (typed in English letters + script)
BUILTIN = {
    "laugh": "navvu navvulu navvukunna keka hahaha నవ్వు నవ్వులు",
    "excite": "baboi babu ayyo ayya orey ore arey enti emiti em ra keka superu mass kirrak దేవుడా బాబోయ్ అయ్యో ఏంటి ఓరేయ్ కేక",
    "tip": "trick secret chudandi chudu nerchuko teliyadu రహస్యం చూడండి",
}
STOP = set("THE AND YOU FOR ARE BUT NOT THIS THAT WITH WHAT WAS HAVE HIS HER SHE THEY THEM JUST LIKE ITS IT'S DONT "
           "CAN ALL GET GOT ONE OUT NOW HOW WHY WHO YES YEAH OKAY OK CHAT TIME GAME SO TO OF IN ON IS A I ME MY WE BE "
           "DO GO NO UP AT AN OR IF AS BY HE IM DE LA EL".split())
LAUGH_LIKE = re.compile(r"^(?:A?HA(?:HA)+|LOL+|LMAO+|ROFL|KEKW?|OMEGALUL|LULW?|ICANT|💀|😂|🤣|XD+)$", re.I)


def learned(kind=None):
    d = store.get_setting("words_learned", {}) or {}
    return d.get(kind, []) if kind else d


def words(kind):
    raw = store.get_setting(f"words_{kind}", DEFAULTS.get(kind, ""))
    own = [w.replace("_", " ") for w in str(raw).split() if w]
    extra = [w.replace("_", " ") for w in BUILTIN.get(kind, "").split()] + list(learned(kind))
    return own + [w for w in extra if w not in own]


def learn():
    """Learn moment words from your own clips: chat words (emotes, slang, any language) that keep
    showing up in STRONG moments (score 70+) and much less in weak ones. Saved as 'words_learned'; your lists win."""
    import json
    from collections import Counter
    with store.connect() as con:
        rows = con.execute("SELECT c.pw_score, c.transcript, e.top FROM clips c LEFT JOIN live_events e ON e.id=c.event_id "
                           "WHERE c.pw_score IS NOT NULL AND c.parent_id IS NULL").fetchall()
    names = set()
    for x in store.all_streamers():
        for v in (x.get("username"), x.get("display_name")):
            names |= {p.upper() for p in re.split(r"\W+", v or "") if p}
    good, weak, n_good, n_weak = Counter(), Counter(), 0, 0
    for score, tr, top in rows:
        toks = set()
        try:
            toks |= {str(w).upper() for w, n in json.loads(top or "[]") if n >= 2}
        except (ValueError, TypeError):
            pass
        toks = {t for t in toks if t not in STOP and 3 <= len(t) <= 20 and not any(t in nm for nm in names)}   # chat words only, no streamer names
        if score >= 70:
            good.update(toks); n_good += 1
        elif score < 50:
            weak.update(toks); n_weak += 1
    out = {"laugh": [], "excite": [], "from_good": n_good, "from_weak": n_weak}
    if n_good >= 3:
        for w, g in good.most_common(400):
            if g < 3:
                break
            rate_g, rate_w = g / n_good, (weak[w] + 0.5) / max(1, n_weak)
            if rate_g >= 2 * rate_w:
                (out["laugh"] if LAUGH_LIKE.match(w) else out["excite"]).append(w.lower())
    out["laugh"], out["excite"] = out["laugh"][:40], out["excite"][:60]
    import time
    out["updated"] = time.time()
    store.set_setting("words_learned", out)
    return out


def start_learning():
    """Learn once shortly after the start, then every 6 hours (database only, a fraction of a second)."""
    import threading
    import time

    def loop():
        time.sleep(90)
        while True:
            try:
                learn()
            except Exception as e:
                print(f"[words] learning skipped: {e}")
            time.sleep(6 * 3600)
    threading.Thread(target=loop, daemon=True, name="word-learner").start()


def all_lists():
    return {k: " ".join(w.replace(" ", "_") for w in words(k)) for k in DEFAULTS}


def save(d):
    for k in DEFAULTS:
        if k in d:
            txt = " ".join(str(d[k]).split())
            if len(txt) > 4000:
                raise store.Bad("A word list can be at most 4000 characters.")
            if re.search(r"[<>{}\\]", txt):
                raise store.Bad("Word lists: words separated by spaces only (use _ inside a phrase).")
            store.set_setting(f"words_{k}", txt)


def chat_regex(kind):
    ws = [re.escape(w.upper()) for w in words(kind) if " " not in w]
    return re.compile(r"^(" + "|".join(ws) + r")$") if ws else None


def text_hits(kind, text):
    out = []
    for w in words(kind):
        if re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text or "", re.I):
            out.append(w)
    return out
