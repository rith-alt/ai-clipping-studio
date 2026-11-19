"""Hooks v3: three hook options per clip, one per form, every one TRUE and backed by a signal in the clip.

  curiosity  a reason to keep watching: "WAIT FOR WHAT XQC SAYS", "WATCH THE LAST SECONDS", "WAIT FOR THE TIP"
  stake      something is at stake: "KAICENAT DID NOT EXPECT THIS", "THIS WENT WRONG FAST"
  detail     a specific real detail: a name or number that was said, chat's own emote with its count, spike size

Signals read from the clip (nothing is invented):
  chat        spike strength (x normal, messages in 10 s), repeated words/emotes and what kind they are
              (laugh / shock / hype / sad)
  transcript  words said in the 6 s before the peak, questions, names, numbers, surprise and fail words
              (only words whisper was sure about)
  loudness    how far the loudest moment is above the clip's normal level
  gameplay    measured from the clip file when it exists: motion, still picture (menu / lobby), scene change,
              letterbox bars (cutscene)
The streamer is named instead of "he"/"she" (true, and more specific). A hook is never repeated for the same
streamer within the repeat setting (2 days). Nothing strong found -> a neutral hook (claims nothing).
"""
import re
import subprocess
from pathlib import Path

import jobs
import store

MIN_W, MAX_W, MAX_C = 3, 6, 32
SURPRISE = re.compile(r"\b(what|wait|no way|oh my god|omg|bro|dude|holy|how|why|huh|yo|nah)\b", re.I)
FAIL = re.compile(r"\b(died|dead|die|crash(ed)?|lost|fail(ed)?|broke|missed|oh no|no no|ruined|stuck|wasted|"
                  r"busted|arrested|caught)\b", re.I)
TIP = re.compile(r"\b(tips?|tricks?|secrets?|hidden|how to|did you know|easter eggs?)\b", re.I)
NUM_WORDS = ("one two three four five six seven eight nine ten eleven twelve fifteen twenty thirty forty fifty "
             "hundred thousand million billion").split()
NUM_RE = re.compile(r"^(\d[\d,.]*k?|" + "|".join(NUM_WORDS) + r")$", re.I)
NOT_NAMES = {"I", "I'M", "I'LL", "I'VE", "I'D", "OK", "OKAY", "GOD", "BRO", "YO", "OH", "HEY", "YES", "NO",
             "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"}


def _clean(t):
    import hooks_v2
    return hooks_v2.clean(t)


def _ok(t):
    n = len(t.split())
    return MIN_W <= n <= MAX_W and len(t) <= MAX_C


# ===================== gameplay =====================
def gameplay(path, lower=0.6):
    """Measured from the clip file: {"motion", "still", "scene_change_at", "letterbox"} or {} if not measured.
    Motion = average change between frames (4 per second) in the gameplay part (lower 60%)."""
    if not path or not Path(path).exists():
        return {}
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-threads", "2", "-i", str(path), "-an", "-vf",
                            f"fps=4,crop=iw:ih*{lower}:0:ih*{1 - lower},scale=160:-2,signalstats,"
                            "metadata=print:key=lavfi.signalstats.YDIF:file=-", "-f", "null", "-"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
                           creationflags=jobs.NO_WINDOW)
        lb = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-threads", "1", "-i", str(path), "-an", "-vf",
                             f"fps=1,crop=iw:ih*{lower}:0:ih*{1 - lower},cropdetect=limit=24:round=2:reset=0",
                             "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=240, creationflags=jobs.NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return {}
    ts, vals, t = [], [], None
    for line in r.stdout.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
        m = re.search(r"YDIF=([\d.]+)", line)
        if m and t is not None:
            ts.append(t)
            vals.append(float(m.group(1)))
    if len(vals) < 4:
        return {}
    import channels
    mot = round(sum(vals[1:]) / len(vals[1:]), 2)
    out = {"motion": mot, "still": mot < channels.STILL}
    med = sorted(vals[1:])[len(vals[1:]) // 2]
    jumps = [(v, tt) for v, tt in zip(vals[1:], ts[1:]) if v > max(25.0, med * 4)]
    if jumps:
        out["scene_change_at"] = round(max(jumps)[1], 1)
    m = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", lb.stderr)
    hh = re.search(r"Stream.*Video:.* (\d+)x(\d+)", lb.stderr)
    if m and hh:
        h_in = int(int(hh.group(2)) * lower)
        ch = int(m[-1][1])
        out["letterbox"] = h_in > 0 and ch < h_in * 0.84       # black bars top + bottom: likely a cutscene
    return out


# ===================== transcript helpers =====================
def _sure(words, min_p=0.55):
    return [w for w in words if w.get("p") is None or w["p"] >= min_p]


def before_peak(words, peak, span=6.0):
    """Words said in the span seconds before the peak (and up to 1 s after)."""
    if peak is None:
        return []
    return [w for w in words if w.get("a") is not None and peak - span <= w["a"] <= peak + 1.0]


def sentences(words, min_p=0.55):
    """Split whisper words into sentences [(start time, [words])], each marked sure=True only if every word in it
    was heard confidently. Words are never skipped inside a sentence (that would change what was said)."""
    out, cur = [], []
    for w in words:
        if w.get("a") is None:
            continue
        cur.append(w)
        if re.search(r"[.!?]$", w["w"]):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return [{"t": s[0]["a"], "words": s, "text": " ".join(x["w"] for x in s).strip(),
             "sure": all(x.get("p") is None or x["p"] >= min_p for x in s)} for s in out]


COMMON = None


def _common():
    global COMMON
    if COMMON is None:
        import captions
        import publish
        COMMON = set(captions.STOP) | set(publish.FILLER) | NOT_NAMES | set(
            """LIKE HOLD COME LOOK LET LETS LET'S WAIT STOP SORRY THANKS THANK PLEASE RIGHT WELL ALRIGHT AIGHT
            SO NOW GO GOING GONNA OKAY YEAH YEP NOPE WHOA WOW DAMN SHIT BRO DUDE MAN GUYS CHAT ONE""".split())
    return COMMON


def detail_phrase(words, swear):
    """A whole short sentence (3-6 words, every word heard confidently) that holds a number (2 or more, or digits)
    or a name (a capitalised word inside the sentence that is not a common word). (text, kind, word) or None."""
    best = None
    for s in sentences(words):
        toks = [re.sub(r"[^\w'’]", "", x["w"]) for x in s["words"]]
        toks = [t for t in toks if t]
        if not s["sure"] or not MIN_W <= len(toks) <= MAX_W or any(swear.search(t) for t in toks):
            continue
        for i, (t, w) in enumerate(zip(toks, s["words"])):
            kind = None
            if re.fullmatch(r"\d[\d,.]*k?", t) or (NUM_RE.match(t) and t.lower() != "one"):
                kind = "number"
            elif i > 0 and t[0].isupper() and t.upper() not in _common() and len(t) > 2 \
                    and not re.search(r"[.,!?]$", s["words"][i - 1]["w"]):
                kind = "name"
            if kind:
                text = _clean(" ".join(toks))
                if _ok(text) and best is None:
                    best = (text, kind, t)
                break
    return best


STRONG_SURPRISE = re.compile(r"\b(no way|oh my god|holy|what the|are you serious|i can't believe|wait what)\b", re.I)


def strong_line(words, swear, after=3.0):
    """The strongest short reaction said after the headline: ends with "!" (or a short "?" of 2-6 words), every word
    heard confidently. (time, sentence) or None."""
    best = None
    for s in sentences(words, 0.5):
        toks = [re.sub(r"[^\w']", "", x["w"]) for x in s["words"]]
        toks = [t for t in toks if t]
        if not s["sure"] or s["t"] < after or any(swear.search(t) for t in toks):
            continue
        ex, q = s["text"].endswith("!"), s["text"].endswith("?")
        if not (ex and 2 <= len(toks) <= 10) and not (q and 2 <= len(toks) <= 6):
            continue
        score = (3 if STRONG_SURPRISE.search(s["text"]) else 0) + (2 if ex else 1) + len(toks) / 10
        if best is None or score > best[0]:
            best = (score, s["t"], s["text"])
    return (best[1], best[2]) if best else None


# ===================== options =====================
def options(sig, channel_id=None, streamer=None):
    """Up to 3 options [{"text", "form", "support"}], one per form, all grounded. Neutral fills a missing form."""
    import live
    import publish
    import viral
    cats = {n: rx for n, rx, _ in live.CATEGORIES}
    x, msgs, top = sig.get("x") or 0, sig.get("msgs") or 0, sig.get("top") or []
    spike = x >= live.SPIKE_X and msgs >= 5
    share = {k: sum(n for w, n in top if rx.match(w)) / max(1, msgs) for k, rx in cats.items()}
    hits = {k: [(w, n) for w, n in top if rx.match(w)] for k, rx in cats.items()}
    words = sig.get("words") or []
    text = sig.get("transcript") or ""
    peak = sig.get("peak_pos")
    dur = sig.get("duration")
    loud = sig.get("loud_db")
    gp = sig.get("gameplay") or {}
    still = gp.get("still")
    who = _clean(sig.get("display") or sig.get("streamer") or "")
    if len(who) > 14:
        who = ""
    near = before_peak(_sure(words), peak)
    near_txt = " ".join(w["w"] for w in near)
    out = {"curiosity": [], "stake": [], "detail": []}

    def add(form, t, why, **kw):
        t = _clean(t)
        if _ok(t):
            out[form].append({"text": t, "form": form, "support": why, "grounded": True, "v3": True, **kw})

    # ---- curiosity ----
    if TIP.search(text):
        add("curiosity", "WAIT FOR THE TIP", f"transcript says '{TIP.search(text).group(0)}'")
    line = strong_line(words, publish.SWEAR)
    if line:
        t0, sent = line
        to_chat = re.search(r"\bchat\b", sent, re.I)          # talking to chat: it is the streamer speaking
        add("curiosity", f"WAIT FOR WHAT {who} SAYS" if who and to_chat else "WAIT FOR WHAT GETS SAID",
            f"reaction said {t0:.0f} s in (after the headline): \"{sent[:60]}\""
            + ("" if to_chat else " (speaker not named: it could be a game voice)"))
    if peak is not None and dur and peak >= dur * 0.65 and (spike or (loud or 0) >= 12):
        add("curiosity", "WATCH THE LAST SECOND" if peak >= dur - 3 else "WATCH THE LAST SECONDS",
            f"the peak ({'chat ' + str(x) + 'x' if spike else 'loudness +' + str(loud) + ' dB'}) is at "
            f"{peak:.0f} s of {dur:.0f} s")
    if who and loud is not None and loud >= 15 and peak is not None and peak >= 5:
        add("curiosity", f"WAIT FOR {who}’S REACTION", f"loudest moment +{loud:.1f} dB above normal, {peak:.0f} s in")
    if gp.get("scene_change_at") and 4 <= gp["scene_change_at"] <= (dur or 60) * 0.6 and not still:
        add("curiosity", "WATCH WHAT HAPPENS NEXT", f"big scene change in the gameplay at {gp['scene_change_at']} s")
    if peak is not None and peak >= 8 and spike:
        add("curiosity", "WAIT FOR IT", f"chat reacted {peak:.0f} s into the clip ({x}x normal)")

    # ---- stake ----
    sur_t = [m.group(0) for m in (STRONG_SURPRISE.search(x) or (SURPRISE.search(x) if x.strip().endswith("!") else None)
                                   for x in re.findall(r"[^.!?]*[.!?]", near_txt + " " + text)) if m]
    if who and (share["shock"] >= 0.15 and spike or (sur_t and (loud or 0) >= 10)):
        why = []
        if share["shock"] >= 0.15 and spike:
            why.append("chat shock words " + ", ".join(f"{w} ({n})" for w, n in hits["shock"][:3]))
        if sur_t:
            why.append(f"said before the peak: '{sur_t[0]}'")
        if loud:
            why.append(f"+{loud:.1f} dB")
        add("stake", f"{who} DID NOT EXPECT THIS", "; ".join(why))
    fail_t = FAIL.search(near_txt) or FAIL.search(text)
    if fail_t and (spike or (loud or 0) >= 10 or share["sad"] >= 0.15):
        add("stake", "THIS WENT WRONG FAST", f"transcript says '{fail_t.group(0)}'"
            + (f"; chat {', '.join(w for w, _ in hits['sad'][:2])}" if hits["sad"] else ""))
    if share["sad"] >= 0.2 and spike:
        add("stake", "CHAT FELT THIS ONE", "sad words " + ", ".join(f"{w} ({n})" for w, n in hits["sad"][:3]))
    if spike and x >= 4 and top:
        add("stake", "CHAT DID NOT HOLD BACK", f"chat {x}x normal ({msgs} messages in 10 s), most repeated: "
            + ", ".join(f"{w} ({n})" for w, n in top[:3]))
    if who and share["laugh"] >= 0.15 and spike:
        add("stake", f"{who} MADE CHAT LOSE IT",
            "laugh words " + ", ".join(f"{w} ({n})" for w, n in hits["laugh"][:3]) + f" = {share['laugh']:.0%}")

    # ---- detail ----
    dp = detail_phrase(words, publish.SWEAR)
    if dp:
        add("detail", dp[0], f"said in the clip (the {dp[1]} '{dp[2]}')", quote=dp[0])
    rep = next(((w, n) for w, n in top if n >= 5 and n / max(1, msgs) >= 0.15 and re.fullmatch(r"[A-Z0-9]{2,12}", w)
                and w not in ("WHAT", "BRO")), None)
    if rep:
        add("detail", f"CHAT TYPED {rep[0]} {rep[1]} TIMES", f"chat typed '{rep[0]}' {rep[1]} times in the 10 s spike")
    if spike and x >= 2.5:
        add("detail", f"CHAT GOT {int(x)}X LOUDER", f"{msgs} messages in 10 s = {x}x normal")
    if gp.get("letterbox") and not out["detail"]:
        import hooks_v2
        gs = hooks_v2.short_game(sig.get("game") or "")
        if gs:
            add("detail", f"THIS {gs} CUTSCENE", "black bars top and bottom in the gameplay: a cutscene")

    # ---- calm / menu guard: no stake claims on a still picture without a strong chat reaction ----
    if still and not (spike and x >= 3):
        out["stake"] = []

    # ---- no repeats for this streamer (repeat setting, 2 days) ----
    import hooklib
    used = hooklib.recent_uses(streamer or sig.get("streamer"))
    neutral_txt = viral.neutral_hook(sig.get("display") or sig.get("streamer"), sig.get("game"))
    res = []
    for form in ("curiosity", "stake", "detail"):
        pick = next((o for o in out[form] if o["text"] not in used and o["text"] not in {r["text"] for r in res}), None)
        if pick:
            res.append(pick)
    alts = [neutral_txt, viral.neutral_hook("", sig.get("game")), "WATCH THIS MOMENT"]
    for form in ("curiosity", "stake", "detail"):
        if len(res) >= 3:
            break
        if any(r["form"] == form for r in res):
            continue
        n = next((a for a in alts if a not in {r["text"] for r in res}), None)
        if n:
            res.append({"text": n, "form": f"neutral (no strong {form} signal)", "support":
                        "neutral: names only the streamer/game, promises nothing", "neutral": True,
                        "grounded": True, "v3": True})
    strong = [r for r in res if not r.get("neutral")]
    return strong + [r for r in res if r.get("neutral")]


def enabled():
    return bool(store.get_setting("hook_v3", True))
