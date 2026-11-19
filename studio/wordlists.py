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


def words(kind):
    raw = store.get_setting(f"words_{kind}", DEFAULTS.get(kind, ""))
    return [w.replace("_", " ") for w in str(raw).split() if w]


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
