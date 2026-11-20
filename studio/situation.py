"""Situation-based hooks, post captions and comment questions (2026-11-20). Local rules only (free, no AI model).

1. READ THE SITUATION of one moment, only from what was measured or recorded:
   transcript around the moment (the streamer's exact words, questions, words said again and again), chat in the
   spike (most repeated words / emotes, what kind: laugh / hype / shock, how much faster than normal), the game,
   and what the picture and sound show (crash, fail, reveal, punchline, laughter, loudness: post-worthy signals).
2. WRITE hooks that use those real details (max 6 words, the streamer's own words first), a post caption that is
   NOT the hook, and a comment question tied to the situation.
3. KEEP THEM UNIQUE: a hook text already used on any clip is never offered again, and the same template is not used
   twice in a row for one streamer. Every option comes with a one-line "why".
"""
import re
import time

import store

MAX_WORDS, MAX_CHARS = 6, 36
_USED = {"rev": None, "texts": set(), "at": 0}
DANGLING = {"a", "an", "the", "to", "of", "and", "or", "but", "my", "your", "i", "you", "is", "are", "do", "did", "so",
            "if", "in", "on", "at", "for", "with", "we", "he", "she", "they", "was", "were", "be", "need", "want", "gonna"}
REACT = re.compile(r"\b(what|wait|no way|bro|oh my god|how|why|who|yo|nah|dude|holy|look|stop|run|help|bruh)\b", re.I)


def enabled():
    return bool(store.get_setting("hook_situation", True))


def _norm(t):
    return re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).strip()


def _ok_hook(t):
    """On-screen rules: 2-6 words, 36 characters, characters ffmpeg can draw (store.parse_hook), no swearing."""
    import publish
    t = re.sub(r"\s+", " ", str(t or "")).strip().strip(",.").upper()
    t = t.replace('"', "").replace(":", " -").replace("'", "’")
    t = re.sub(r"[^A-Z0-9 !?.,’\-]", "", t).strip()
    ws = t.split()
    if not 2 <= len(ws) <= MAX_WORDS or len(t) > MAX_CHARS or any(publish.SWEAR.search(w) for w in ws):
        return ""
    try:
        return store.parse_hook(t)
    except store.Bad:
        return ""


# ---------------------------------------------------------------- 1. read the situation
def _phrases(words, lo, hi):
    """Short phrases really said between lo and hi seconds (split at pauses and punctuation)."""
    out, cur = [], []
    for w in words:
        a, b, tx = w.get("a", 0), w.get("b", 0), str(w.get("w", "")).strip()
        if not tx or b < lo or a > hi:
            continue
        if cur and a - cur[-1]["b"] > 0.6:
            out.append(cur); cur = []
        cur.append({"t": tx, "a": a, "b": b, "p": w.get("p")})
        if re.search(r"[.!?]$", tx):
            out.append(cur); cur = []
    if cur:
        out.append(cur)
    res = []
    for ph in out:
        toks = [re.sub(r"[^\w’'?!-]", "", x["t"]) for x in ph]
        keep = [(t, x) for t, x in zip(toks, ph) if t]
        if not keep:
            continue
        text = " ".join(t for t, _ in keep)
        sure = all((x["p"] is None or x["p"] >= 0.4) for _, x in keep)
        res.append({"text": text, "at": keep[0][1]["a"], "q": text.endswith("?"), "n": len(keep), "sure": sure})
        if len(keep) > 6:                            # a long sentence: the punchy part from a reaction word on
            for i, (t, x) in enumerate(keep):
                if REACT.match(t.lower().strip("?!")) and i + 2 <= len(keep):
                    cut = keep[i:i + 6]
                    nxt = keep[i + 1:i + 7]                    # a sentence end = punctuation or a short pause after it
                    end = next((j + 1 for j, (tt, x) in enumerate(cut) if re.search(r"[?!.]$", tt) or
                                (j < len(nxt) and nxt[j][1]["a"] - x["b"] > 0.3)), None)
                    if end is None:                    # no clear end: keep it only if it does not stop mid-thought
                        last = cut[-1][0].lower().strip("’'")
                        if len(cut) < 4 or last in DANGLING:
                            break
                        end = len(cut)
                    cut = cut[:end]
                    if len(cut) >= 2:
                        ct = " ".join(tt for tt, _ in cut)
                        res.append({"text": ct, "at": cut[0][1]["a"], "q": ct.endswith("?"), "n": len(cut),
                                    "sure": all((xx["p"] is None or xx["p"] >= 0.4) for _, xx in cut), "cut": True})
                    break
    return res


def read(c):
    """Everything known about the moment of this clip, plain values only."""
    import hooks_v2
    import publish
    root = store.family_root(c) or c
    info = publish.read_info(root)
    f = publish.facts(root)
    pw = info.get("post_worthy") or {}
    sig = pw.get("signals") or {}
    peak = hooks_v2.peak_of(root, info)
    payoff = sig.get("payoff") or {}
    if peak is None and payoff.get("at") is not None:
        peak = payoff["at"]
    words = f.get("words") or []
    lo, hi = (max(0, peak - 8), peak + 4) if peak is not None else (0, 1e9)
    phrases = _phrases(words, lo, hi) or _phrases(words, 0, 1e9)
    # the streamer said the same word again and again ("wait wait wait")
    cnt = {}
    for w in words:
        k = _norm(w.get("w"))
        if k and len(k) >= 3 and (peak is None or lo <= w.get("a", 0) <= hi):
            cnt[k] = cnt.get(k, 0) + 1
    rep = max(((k, n) for k, n in cnt.items() if n >= 3 and REACT.search(k)), key=lambda x: x[1], default=None)
    return {"root_id": root["id"], "streamer": root["streamer"], "name": hooks_v2.clean(f.get("display") or root["streamer"]),
            "display": f.get("display") or root["streamer"],
            "game": hooks_v2.short_game(f.get("game") or ""), "game_full": f.get("game") or "",
            "top": [(str(w), int(n)) for w, n in (f.get("top") or [])], "msgs": f.get("msgs") or 0, "x": f.get("x") or 0,
            "phrases": phrases, "best_line": pw.get("best_line"), "repeat": rep, "peak": peak,
            "payoff": payoff.get("value") if payoff.get("on") else None, "payoff_at": payoff.get("at"),
            "laughter": bool((sig.get("laugh") or {}).get("laughter")),
            "loud_db": (sig.get("loud") or {}).get("value") if (sig.get("loud") or {}).get("on") else None,
            "duration": root.get("duration") or f.get("duration"), "transcript": f.get("transcript") or ""}


def _chat(s):
    """Most repeated chat word / emote in the spike and what kind it is."""
    import live
    msgs = max(1, s["msgs"])
    junk = re.compile(r"^(THE|TO|IS|IT|AND|OF|IN|ON|AT|MY|ME|YOU|HE|SHE|WE|ABOVE|THIS|THAT|JUST|LIKE|CREDIT)$")
    said = {_norm(x) for x in s.get("transcript", "").split()}
    for w, n in s["top"]:
        if n < 4 or n / msgs < 0.08 or len(w) > 14 or junk.match(w):
            continue
        kind = next((k for k, rx, _ in live.CATEGORIES if rx.match(w)), "word")
        meaningful = (kind != "word" or w in ("W", "L", "?", "GG") or
                      (w.isalpha() and len(w) >= 3 and (w.lower() in said or len(w) >= 4)))
        if meaningful:
            return {"w": w, "n": n, "share": n / msgs, "kind": kind, "echo": w.lower() in said}
    return None


# ---------------------------------------------------------------- 2. write
def candidates(s):
    """All hook ideas for this situation: (template, text, why, score). Only from real details."""
    out = []
    name, game = s["name"].upper(), (s["game"] or "").upper()
    first = name.split()[0] if name else ""

    def add(tpl, text, why, score):
        t = _ok_hook(text)
        if t:
            out.append({"template": tpl, "text": t, "why": why, "score": score})

    bl = s.get("best_line")
    if bl and bl.get("text"):
        add("quote", bl["text"], f"{s['name']} said it at {bl['at']:.0f} s: \"{bl['sentence']}\" ({bl['why']})", 10)
    for ph in sorted(s["phrases"], key=lambda p: (-(bool(REACT.search(p["text"])) + p["q"]), abs((p["at"] or 0) - (s["peak"] or 0)))):
        if not ph["sure"] or not 2 <= ph["n"] <= 6:
            continue
        if REACT.search(ph["text"]) or ph["q"] or ph["text"].endswith("!"):
            add("quote", ph["text"], f"{s['name']}'s own words at {ph['at']:.0f} s", 9)
            if ph["n"] <= 4 and first:
                add("quote_name", f"{ph['text']} - {first}", f"what {s['name']} said at {ph['at']:.0f} s", 8)
        if ph["q"] and ph["n"] <= 4 and first:
            add("question", f"{first} ASKED {ph['text']}", f"{s['name']} asked this at {ph['at']:.0f} s", 8)
    near = sorted((p for p in s["phrases"] if p["sure"] and 3 <= p["n"] <= 5),
                  key=lambda p: abs((p["at"] or 0) - (s["peak"] or 0)))
    if near:
        add("quote_plain", near[0]["text"], f"{s['name']}'s own words at {near[0]['at']:.0f} s (closest to the moment)", 5)
    ch = _chat(s)
    if ch:
        w, n, pct = ch["w"], ch["n"], round(ch["share"] * 100)
        why = f"chat typed '{w}' {n} times in the 10 s spike ({pct}% of messages)"
        if w == "?":
            add("chat_spam", "CHAT WAS SO CONFUSED HERE", f"chat sent '?' {n} times in the spike ({pct}%)", 8)
        elif w in ("W", "L"):
            add("chat_spam", f"CHAT SPAMMED {w} FOR THIS", why, 8)
            add("chat_verdict", f"{w} OR L? CHAT DECIDED" if w == "W" else "W OR L? CHAT SAID L", why, 6)
        else:
            add("chat_spam", f"CHAT SPAMMED {w}", why, 8)
            add("chat_typing", f"CHAT TYPED {w} {n} TIMES" if n >= 6 else f"CHAT KEPT TYPING {w}", why, 7)
        if ch["kind"] == "laugh":
            add("chat_laugh", f"CHAT COULD NOT BREATHE", f"{why}: laughing", 6)
        q = next((p for p in s["phrases"] if p["sure"] and 1 <= p["n"] <= 3 and
                  (REACT.search(p["text"]) or p["text"].endswith(("!", "?")))), None)
        if ch.get("echo") and first:
            add("chat_echo", f"{first} SAID IT, CHAT SPAMMED {w}", f"'{w}' was said on stream and chat typed it {n} times", 9)
        if q and w not in ("?",):
            add("combo", f"{q['text']} - CHAT SAID {w}", f"{s['name']} said \"{q['text']}\", chat answered '{w}' x{n}", 9)
    if s["x"] and s["x"] >= 2 and s["msgs"] >= 8:
        why, sc = f"chat {s['x']}x its normal speed ({s['msgs']} messages in 10 s)", 6 if s["x"] >= 3 else 4
        for v in (f"CHAT WENT {round(s['x'])}X FASTER HERE", f"{s['msgs']} MESSAGES IN 10 SECONDS",
                  f"{first}’S CHAT HIT {round(s['x'])}X SPEED" if first else "", f"CHAT SPEED X{round(s['x'])} RIGHT HERE"):
            if v:
                add("chat_x", v, why, sc)
    p, at = s.get("payoff"), s.get("payoff_at")
    late = at is not None and s.get("duration") and at >= 5
    why_at = f" at {at:.0f} s" if at is not None else ""
    variants = {
        "crash": (["WAIT FOR THE CRASH", "THIS ENDS IN A CRASH", "WATCH THE LAST SECONDS"] if late else []) +
                 [f"{first} CRASHES IN {game}" if game else "", f"{first} VS THE CRASH", f"THE {game} CRASH" if game else ""],
        "fail": [f"WATCH {first} FAIL THIS", "THIS GOES WRONG FAST", f"{first} TRIED. IT FAILED", "WAIT FOR THE FAIL" if late else ""],
        "reveal": ["WAIT FOR THE REVEAL" if late else "", "THE REVEAL HITS FAST", "WATCH WHAT SHOWS UP"],
        "punchline": ["WAIT FOR THE PUNCHLINE", f"{first}'S PUNCHLINE LANDS", "WAIT FOR THE LAST LINE"],
    }
    for v in variants.get(p or "", []):
        if v:
            add(p, v, f"{p} detected{why_at} (picture + sound)", 7)
    if s["laughter"] and first:
        add("laugh", f"{first} COULD NOT STOP LAUGHING", "laughter found in the sound", 6)
    if s.get("repeat") and first:
        k, n = s["repeat"]
        add("repeat", f"{first} SAID {k.upper()} {n} TIMES", f"\"{k}\" said {n} times around the moment", 7)
    if s.get("loud_db") and s["loud_db"] >= 15:
        add("loud", "TURN YOUR SOUND UP FOR THIS", f"loudness peak +{s['loud_db']:.0f} dB above the clip's normal level", 4)
    return out


def used_texts():
    """Every hook text already on a clip (cached until something changes)."""
    rev = store.change_rev()
    if _USED["rev"] == rev and time.time() - _USED["at"] < 300:
        return _USED["texts"]
    import publish
    texts = set()
    for c in store.clips():
        try:
            info = publish.read_info(c)
        except Exception:
            continue
        for t in (((info.get("layout") or {}).get("hook_on_screen") or {}).get("text"), info.get("hook_used")):
            if t:
                texts.add(_norm(t))
    for t in (store.get_setting("situation_used", []) or []):
        texts.add(_norm(t))
    _USED.update(rev=rev, texts=texts, at=time.time())
    return texts


def last_templates(streamer):
    return (store.get_setting("situation_last", {}) or {}).get(streamer, [])


def record(streamer, template, text):
    """Remember what was used: the text is never offered again, the template not twice in a row for this streamer."""
    last = store.get_setting("situation_last", {}) or {}
    last[streamer] = ([template] + [t for t in last.get(streamer, []) if t != template])[:3]
    store.set_setting("situation_last", last)
    used = (store.get_setting("situation_used", []) or [])
    if text and text not in used:
        store.set_setting("situation_used", (used + [text])[-3000:])
    _USED["rev"] = None


FAMILY = {"chat_spam": "chat", "chat_typing": "chat", "chat_echo": "chat", "chat_verdict": "chat", "chat_laugh": "chat",
          "quote": "quote", "quote_name": "quote", "quote_plain": "quote", "question": "quote"}


def options(s, keep_text=None, n=3):
    """The best n hook options: unique across all clips, different templates, not the streamer's last template."""
    used = used_texts() - ({_norm(keep_text)} if keep_text else set())
    last = last_templates(s["streamer"])
    seen_t, seen_x, out = set(), set(), []
    cands = sorted(candidates(s), key=lambda o: -o["score"])
    seen_f = set()
    for strict in (2, 1, 0):                         # 2: new family, not last template; 1: new template; 0: anything
        for o in cands:
            k, fam = _norm(o["text"]), FAMILY.get(o["template"], o["template"])
            if k in used or k in seen_x or (last and o["template"] == last[0] and strict):
                continue
            if (strict == 2 and fam in seen_f) or (strict >= 1 and o["template"] in seen_t):
                continue
            out.append(o); seen_t.add(o["template"]); seen_x.add(k); seen_f.add(fam)
            if len(out) >= n:
                return out
    return out


def caption(s):
    """A post caption that is not the hook: the situation in one or two plain sentences."""
    name, game = s.get("display") or s["name"].title(), s["game_full"] or s["game"]
    bl = s.get("best_line")
    import publish
    clean = lambda t: not any(publish.SWEAR.search(w) for w in re.findall(r"[A-Za-z]+", t))   # noqa: E731
    said = bl["sentence"] if bl and bl.get("sentence") else next(
        (p["text"][0].upper() + p["text"][1:] for p in s["phrases"] if p["sure"] and 3 <= p["n"] <= 12 and clean(p["text"])), "")
    if said and not re.search(r"[.!?]$", said):
        said += "."
    parts = [f"{name}{' in ' + game if game else ''}: \"{said}\"" if said else f"{name}{' in ' + game if game else ''}."]
    ch = _chat(s)
    if s.get("payoff") == "crash":
        parts.append("It ends in a crash.")
    elif s.get("payoff") == "fail":
        parts.append("It does not go to plan.")
    elif s.get("payoff") == "reveal":
        parts.append("Wait for the reveal.")
    if ch and ch["w"] == "?":
        parts.append(f"Chat had questions ({ch['n']} question marks in 10 seconds).")
    elif ch:
        parts.append(f"Chat answered with {ch['w']} x{ch['n']}.")
    elif s["x"] and s["x"] >= 2:
        parts.append(f"Chat went {s['x']}x faster than normal.")
    return " ".join(parts)


def question(s):
    """A comment question tied to this situation (not the same as this streamer's last one when possible)."""
    disp = s.get("display") or s["name"].title()
    name, first = disp, disp.split()[0] if disp else "they"
    q = next((p["text"] for p in s["phrases"] if p["q"] and p["sure"] and 2 <= p["n"] <= 8), None)
    ch = _chat(s)
    pool = []
    if q:
        pool.append(f"Answer {first}: {q[0].upper() + q[1:]} 👇")
    if s.get("payoff") == "crash":
        pool += ["Whose fault was that crash? 👇", f"Rate {first}'s driving from 1 to 10 👇"]
    if s.get("payoff") == "fail":
        pool += [f"Would you have done better than {first}? Be honest 👇", "Where did it go wrong? 👇"]
    if s["laughter"] or (ch and ch["kind"] == "laugh"):
        pool += ["What made you laugh first? 😂", f"Who laughed harder, you or {first}? 😂"]
    if ch and ch["w"] in ("W", "L"):
        pool.append(f"W or L? Tell {first} 👇")
    if ch and ch["w"] == "?":
        pool.append("Can anyone explain what just happened? 👀")
    elif ch and ch["kind"] == "word":
        pool.append(f"Chat spammed {ch['w']}. Why? Wrong answers only 👇")
    if s["x"] and s["x"] >= 2.5:
        pool.append(f"Chat went {s['x']:.1f}x faster here. Would you have reacted the same? 👇")
    bl = s.get("best_line")
    if bl and bl.get("text"):
        pool.append(f"What would you reply to \"{bl['text'].capitalize()}\"? 👇")
    g = s["game_full"] if s["game_full"] and len(s["game_full"]) <= 20 else s["game"]
    pool.append(f"What would you have done here{', ' + g + ' fans' if g else ''}? 👇")
    top = pool[:2] if len(pool) > 2 else pool[:1]      # the two most specific questions take turns between clips
    return top[(s.get("root_id") or 0) % len(top)]


def ideas(c):
    """For the editor / Review: 3 hook options with why, the post caption and the comment question."""
    import publish
    s = read(c)
    root = store.family_root(c) or c
    bi = publish.read_info(root)
    now = ((bi.get("layout") or {}).get("hook_on_screen") or {}).get("text") or bi.get("hook_used") or ""
    return {"hooks": [{"text": o["text"], "why": o["why"], "template": o["template"]} for o in options(s, keep_text=now)],
            "caption": caption(s), "question": question(s), "hook_now": now,
            "situation": {"name": s["name"], "game": s["game_full"], "chat_top": s["top"][:5], "chat_x": s["x"],
                          "payoff": s["payoff"], "laughter": s["laughter"], "loud_db": s["loud_db"],
                          "said": [p["text"] for p in s["phrases"][:4]]}}


def from_sig(sig):
    """Situation from the signals a NEW clip has while it is being made (hooks_v2 sig: chat, transcript, peak)."""
    import hooks_v2
    words = sig.get("words") or []
    peak = sig.get("peak_pos")
    lo, hi = (max(0, peak - 8), peak + 4) if peak is not None else (0, 1e9)
    bl = None
    try:
        import postworthy
        bl = postworthy.best_line(words, peak) if words else None
    except Exception:
        pass
    cnt = {}
    for w in words:
        k = _norm(w.get("w"))
        if k and len(k) >= 3 and lo <= w.get("a", 0) <= hi:
            cnt[k] = cnt.get(k, 0) + 1
    rep = max(((k, n) for k, n in cnt.items() if n >= 3 and REACT.search(k)), key=lambda x: x[1], default=None)
    return {"streamer": sig.get("streamer") or "", "name": hooks_v2.clean(sig.get("display") or sig.get("streamer") or ""),
            "display": sig.get("display") or sig.get("streamer") or "",
            "game": hooks_v2.short_game(sig.get("game") or ""), "game_full": sig.get("game") or "",
            "top": [(str(w), int(n)) for w, n in (sig.get("top") or [])], "msgs": sig.get("msgs") or 0, "x": sig.get("x") or 0,
            "phrases": _phrases(words, lo, hi), "best_line": bl, "repeat": rep, "peak": peak, "payoff": None,
            "payoff_at": None, "laughter": False,
            "loud_db": sig.get("loud_db"), "duration": sig.get("duration"), "transcript": sig.get("transcript") or ""}


def for_new_clip(sig):
    """Hook options in the hooks_v2 format (best first), for a clip being made now."""
    s = from_sig(sig)
    return [{"text": o["text"], "support": o["why"], "grounded": True, "v3": True, "situation": o["template"],
             "form": f"situation: {o['template']}"} for o in options(s)]
