"""Post-worthy score (0-100): will people watch this clip to the end, share, save and comment on it?

Not "was chat busy". A clip needs at least 3 of these signals TOGETHER (all measured, nothing invented):
  chat       chat at 4x normal or more (2x is just a busy chat)
  loud       a loudness peak (+8 dB or more over the clip's normal level)
  laugh      laughter or shouting (transcript: [laughs], haha, lmao...; very loud speech; chat laugh emotes)
  speech     fast excited speech (3.2+ words per second over 3 s)
  picture    big motion or a sudden picture change (scene jump)
  payoff     a clear payoff: a punchline (laugh right after a line), a crash / impact (picture jump + loud peak),
             a fail, a reveal ("no way", "found it", "oh my god"...) said at a loud moment
Rejected: the picture is mostly a still menu / map / shop / loading screen, or nothing happens.
Under 70 = "Weak: don't post". Everything (signals, reasons, best line, layout choice) is saved in the clip's info file
under "post_worthy" and the score in the clips table (pw_score), so the Library can sort by it.
Also here: the best line of the transcript (the hook), the comment prompt, and the layout choice for a clip.
Free and local: ffmpeg + numpy, one small grey 96x54 picture 4 times per second (about 1 MB per clip).
"""
import json
import re
import statistics
import subprocess
import time
from pathlib import Path

import jobs
import loadgate
import store


class _LazyNumpy:
    """numpy is loaded the first time a clip is measured, not when the studio starts (less memory while idle)."""
    def __getattr__(self, name):
        import numpy
        globals()["np"] = numpy
        return getattr(numpy, name)


np = _LazyNumpy()

CHAT_X = 4.0                 # chat must be at least 4x normal to count (was 2x)
MIN_SIGNALS = 3
WEAK_BELOW = 70
LOUD_DB = 8.0
FAST_WPS = 4.2
GW, GH, FPS = 96, 54, 4
VERSION = 1

LAUGH_RE = re.compile(r"(\[(laugh|laughs|laughing|laughter)[^\]]*\]|\((laugh|laughs|laughing|laughter)[^)]*\)|"
                      r"\*laugh\w*\*|\b(ha){2,}h?\b|\bhehe\w*\b|\blmao+\b|\blmfao\b|\blol\b|\bahaha\w*\b)", re.I)
SHOUT_RE = re.compile(r"(\[(shout|shouting|yell|yelling|scream|screaming)[^\]]*\]|\((shout|yell|scream)\w*\))", re.I)
PAYOFF_RE = re.compile(r"\b(no way|oh my god|oh my gosh|what the|are you serious|let'?s go+|finally|found it|there it is|"
                       r"look at (this|that)|did you see|i can'?t believe|it worked|we did it|he died|i died|we died|"
                       r"crash(ed)?|exploded|blew up|got (caught|busted|arrested|wasted)|missed|fail(ed)?|ruined|"
                       r"oh no|no no no|bro what|wait what|holy)\b", re.I)
SECRET_RE = re.compile(r"\b(secret|hidden|easter egg|did you know|tip|trick|how to|theory)\b", re.I)


# ===================== measuring =====================
def _run(cmd, timeout=300, cwd=None):
    return subprocess.run(loadgate.cap_cmd(cmd), capture_output=True, timeout=timeout, cwd=cwd,
                          creationflags=jobs.NO_WINDOW | loadgate.priority_now())


def grey_frames(path, start=0.0, dur=None, crop=None):
    """(frames n x GH x GW int16, fps). crop = (x, y, w, h) fractions of the picture."""
    vf = _grey_filter(crop)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-threads", "2", "-skip_loop_filter", "all"]
    if start:
        cmd += ["-ss", f"{start:.2f}"]
    cmd += ["-i", str(path)]
    if dur:
        cmd += ["-t", f"{dur:.2f}"]
    cmd += ["-an", "-vf", ",".join(vf), "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    try:
        r = _run(cmd)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return _frames_from(r.stdout)


def _grey_filter(crop=None):
    vf = []
    if crop:
        x, y, w, h = crop
        vf.append(f"crop=trunc(iw*{w:.4f}/2)*2:trunc(ih*{h:.4f}/2)*2:trunc(iw*{x:.4f}):trunc(ih*{y:.4f})")
    return vf + [f"fps={FPS}", f"scale={GW}:{GH}:flags=area", "format=gray"]


def _frames_from(raw):
    a = np.frombuffer(raw, np.uint8)
    n = len(a) // (GW * GH)
    if n < 4:
        return None
    return a[:n * GW * GH].reshape(n, GH, GW).astype(np.int16)


def _r128_reader(out, key="lavfi.r128.M"):
    """Line handler that collects (t, loudness) from ffmpeg's ametadata print, one line at a time."""
    st = {"t": None}
    pre = key + "="

    def feed(line):
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            st["t"] = float(m.group(1))
        elif line.startswith(pre) and st["t"] is not None:
            try:
                out.append((st["t"], float(line.split("=", 1)[1])))
            except ValueError:
                pass
    return feed


def loudness(path, start=0.0, dur=None):
    """[(t, momentary LUFS)] every 0.1 s (ffmpeg ebur128)."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "error"]
    if start:
        cmd += ["-ss", f"{start:.2f}"]
    cmd += ["-i", str(path)]
    if dur:
        cmd += ["-t", f"{dur:.2f}"]
    cmd += ["-vn", "-af", "ebur128=metadata=1,ametadata=print:key=lavfi.r128.M:file=-", "-f", "null", "-"]
    out = []
    jobs.stream_lines(cmd, _r128_reader(out), timeout=180)      # read line by line, never the whole output
    return out


def picture(frames, mask=None, skip_s=0.0):
    """What the picture does. mask: True = pixel to use (facecam / hook area left out)."""
    if frames is None or len(frames) < 4:
        return {}
    m = mask if mask is not None else np.ones(frames.shape[1:], bool)
    if m.sum() < 50:
        m = np.ones(frames.shape[1:], bool)
    k0 = min(len(frames) - 3, int(skip_s * FPS))
    f = frames[k0:]
    d = np.abs(np.diff(f, axis=0))[:, m].mean(axis=1)           # change between samples (0-255)
    lum = f[:, m].mean(axis=1)
    sd = f[:, m].std(axis=1)
    med = float(np.median(d))
    jumps = [i for i, v in enumerate(d) if v > max(18.0, med * 4)]
    still_share = float((d < 1.6).mean())
    dark_share = float(((lum < 28) & (sd < 14)).mean())
    # left / centre / right thirds (for "would cropping cut off the action?")
    thirds = []
    w = f.shape[2]
    for a, b in ((0, w // 3), (w // 3, 2 * w // 3), (2 * w // 3, w)):
        mm = m[:, a:b]
        if mm.sum() < 20:
            thirds.append(0.0)
            continue
        thirds.append(float(np.abs(np.diff(f[:, :, a:b], axis=0))[:, mm].mean()))
    # where in the picture the action is (rows, middle third = what a 9:16 crop keeps): captions avoid it
    dd = np.abs(np.diff(f[:, :, w // 3:2 * w // 3], axis=0)).mean(axis=(0, 2))
    rows = [round(float(x), 2) for x in dd]
    return {"rows": rows, "motion": round(float(d.mean()), 2), "motion_peak": round(float(d.max()), 1),
            "still_share": round(still_share, 2), "dark_share": round(dark_share, 2),
            "jumps_at": [round((k0 + i + 1) / FPS, 1) for i in jumps][:8], "thirds": [round(x, 2) for x in thirds],
            "series": [round(float(x), 1) for x in d], "t0": (k0 + 1) / FPS}


def audio(loud):
    vals = [v for _, v in loud if v > -70]
    if len(vals) < 10:
        return {}
    base = statistics.median(vals)
    sm = []
    for i in range(len(loud)):                                  # 0.5 s average: one click is not a peak
        w = [max(-70, v) for _, v in loud[max(0, i - 2):i + 3]]
        sm.append(sum(w) / len(w))
    i = max(range(len(sm)), key=lambda k: sm[k])
    long_loud = sum(1 for v in sm if v - base >= 10) * 0.1      # seconds at +10 dB or more (shouting)
    return {"normal_lufs": round(base, 1), "peak_db": round(sm[i] - base, 1), "peak_at": round(loud[i][0], 1),
            "loud_seconds": round(long_loud, 1), "_sm": sm, "_t": [t for t, _ in loud]}


def _loud_at(a, t, span=1.5):
    if not a or "_sm" not in a:
        return None
    vals = [s for tt, s in zip(a["_t"], a["_sm"]) if abs(tt - t) <= span]
    return (max(vals) - a["normal_lufs"]) if vals else None


def speech(words):
    ws = [w for w in words or [] if w.get("a") is not None]
    if not ws:
        return {"words": 0}
    best, best_t = 0.0, None
    for w in ws:                                                # most words in any 3 s window
        n = sum(1 for x in ws if w["a"] <= x["a"] < w["a"] + 3)
        if n / 3 > best:
            best, best_t = n / 3, w["a"]
    span = max(1.0, ws[-1]["b"] - ws[0]["a"]) if ws[-1].get("b") else 1.0
    return {"words": len(ws), "fast_wps": round(best, 1), "fast_at": round(best_t or 0, 1),
            "avg_wps": round(len(ws) / span, 2)}


# ===================== best line (hook) =====================
FILL_EDGE = {"and", "so", "but", "like", "um", "uh", "the", "a", "to", "of", "it", "is", "just", "or", "then",
             "because", "cuz", "that"}


def _toks(s):
    return [t for t in (re.sub(r"[^\w'’?!]", "", x["w"]) for x in s["words"]) if t.strip("?!")]


END_BAD = {"my", "the", "a", "an", "your", "his", "her", "our", "their", "this", "that", "to", "of", "in", "on",
           "with", "for", "at", "i", "we", "you", "he", "she", "they", "is", "was", "are", "all", "and", "but", "so"}


def _phrase_inner(toks):
    """Token indexes that are INSIDE a key phrase ('no WAY', 'oh MY GOD'): a hook never starts or ends there."""
    import hooks_v3
    low = " ".join(t.lower() for t in toks)
    starts, pos = [], 0
    for t in toks:
        starts.append(pos)
        pos += len(t) + 1
    inner = set()
    for rx in (hooks_v3.STRONG_SURPRISE, PAYOFF_RE):
        for m in rx.finditer(low):
            idx = [i for i, s in enumerate(starts) if m.start() <= s < m.end()]
            inner.update(idx[1:])
    return inner


def shorten(toks, key_i=None):
    """3-6 words from a sentence, never cutting a phrase in half: whole sentence if it fits, else the best window
    (has the key words, ends where the sentence ends or on a real word, starts at a clean place)."""
    toks = [t.strip("?!") for t in toks]
    if len(toks) <= 6:
        win = toks
    else:
        inner = _phrase_inner(toks)
        k = key_i if key_i is not None else -1
        best = None
        for a in range(0, len(toks) - 2):
            if a in inner:
                continue
            for n in (6, 5, 4, 3):
                b = a + n
                if b > len(toks) or (b < len(toks) and b in inner):
                    continue
                part = toks[a:b]
                sc = n * 0.2
                sc += 2 if a <= k < b else 0
                sc += 2.5 if b == len(toks) else 0
                sc -= 3 if part[-1].lower() in END_BAD else 0
                sc -= 2 if part[0].lower() in FILL_EDGE else 0
                sc -= 0.5 if a > 0 and not toks[a - 1].endswith(",") else 0
                if best is None or sc > best[0]:
                    best = (sc, part)
        win = best[1] if best else toks[:6]
    win = [t.rstrip(",.") for t in win]
    while len(win) > 3 and win[-1].lower() in FILL_EDGE:
        win = win[:-1]
    while len(win) > 3 and win[0].lower() in FILL_EDGE:
        win = win[1:]
    return win


def best_line(words, peak=None, aud=None, min_score=4.0):
    """The funniest / most surprising sentence said in the clip, shortened to 3-6 words.
    {"text", "sentence", "at", "score", "why"} or None (then a neutral hook is used)."""
    import hooks_v3
    import publish
    import captions
    best = None
    for s in hooks_v3.sentences(words or [], 0.5):
        toks = _toks(s)
        if len(toks) < 2 or not s["sure"] or any(publish.SWEAR.search(t) for t in toks):
            continue
        text = s["text"]
        why, sc = [], 0.0
        if hooks_v3.STRONG_SURPRISE.search(text):
            sc += 3
            why.append(f"surprise ('{hooks_v3.STRONG_SURPRISE.search(text).group(0)}')")
        elif hooks_v3.SURPRISE.search(text) and text.endswith(("!", "?")):
            sc += 1.5
            why.append(f"reaction ('{hooks_v3.SURPRISE.search(text).group(0)}')")
        if PAYOFF_RE.search(text):
            sc += 2
            why.append(f"payoff words ('{PAYOFF_RE.search(text).group(0)}')")
        if hooks_v3.FAIL.search(text):
            sc += 1
        if text.endswith("!"):
            sc += 1.5
            why.append("said with '!'")
        if any(hooks_v3.NUM_RE.match(t) and t.lower() != "one" for t in toks):
            sc += 1
            why.append("has a number")
        later = [w for w in words if s["words"][-1].get("b") is not None and
                 s["words"][-1]["b"] <= w.get("a", -1) <= s["words"][-1]["b"] + 2.5]
        if any(LAUGH_RE.search(w["w"]) for w in later):
            sc += 3
            why.append("laughter right after it (punchline)")
        la = _loud_at(aud, s["t"] + 0.5) if aud else None
        if la is not None and la >= 6:
            sc += min(2.5, la / 5)
            why.append(f"said loud (+{la:.0f} dB)")
        if peak is not None and abs(s["t"] - peak) <= 5:
            sc += 1.5
            why.append("at the main moment")
        content = [t for t in toks if t.upper() not in captions.STOP and len(t) > 2]
        if not content:
            continue
        if len(toks) > 14:
            sc -= 1
        key_i = next((i for i, t in enumerate(toks) if hooks_v3.STRONG_SURPRISE.search(t) or PAYOFF_RE.search(t)
                      or hooks_v3.SURPRISE.search(t)), None)
        short = shorten(toks, key_i)
        if not 3 <= len(short) <= 6:
            continue
        hook = re.sub(r"\s+", " ", " ".join(short)).upper().replace("’", "'")
        if len(hook) > 32:
            continue
        if best is None or sc > best["score"]:
            best = {"text": hook, "sentence": text[:160], "at": round(s["t"], 1), "score": round(sc, 1),
                    "why": ", ".join(why) or "plain line"}
    if best and best["score"] >= min_score:
        return best
    return None


# ===================== the score =====================
def analysis_region(lay):
    """Part of a FINISHED clip that shows the gameplay (facecam panel and hook left out)."""
    used = (lay or {}).get("used") or "centre"
    if used == "viral":
        return (0, 640 / 1920, 1, 1280 / 1920)
    if used == "split":
        top = (lay.get("top_px") or 640) / 1920           # old clips 640 (1/3), new 40/60 clips 768
        return (0, top, 1, 1 - top)
    if used in ("blur", "blur2", "centretop"):
        b = lay.get("game_box") or {"y": 656 / 1920, "h": 608 / 1920}
        return (0, b["y"], 1, b["h"])
    if used == "reaction":
        return (0, 0.5, 1, 0.5)
    return None


def signals(fr_pic, aud, sp, words, f, length, chat_top=None):
    """All 6 signals: {name: {"on", "value", "why", "points"}}."""
    import live
    x = f.get("x") or 0
    msgs = f.get("msgs") or 0
    top = f.get("top") or []
    laugh_chat = sum(n for w, n in top if live.CATEGORIES[0][1].match(str(w))) / max(1, msgs)
    out = {}
    # chat
    on = x >= CHAT_X
    out["chat"] = {"on": on, "value": x, "points": (12 + min(8, (x - CHAT_X) * 2)) if on else 0,
                   "why": f"chat {x}x normal" + ("" if on else f" (needs {CHAT_X:g}x)") if x else "no chat data"}
    # loudness peak
    pk = (aud or {}).get("peak_db")
    on = pk is not None and pk >= LOUD_DB
    out["loud"] = {"on": on, "value": pk, "points": (8 + min(7, (pk - LOUD_DB) * 0.7)) if on else 0,
                   "why": (f"loudness peak +{pk} dB at {aud['peak_at']} s" if pk is not None else "no audio")
                   + ("" if on or pk is None else f" (needs +{LOUD_DB:g} dB)")}
    # laughter / shouting
    lw = [w for w in words if LAUGH_RE.search(w["w"])]
    sw = [w for w in words if SHOUT_RE.search(w["w"])]
    shout = (aud or {}).get("loud_seconds", 0) >= 1.0 and sp.get("words", 0) >= 5
    laugh = bool(lw) or laugh_chat >= 0.2
    why = []
    if lw:
        why.append(f"laughter in the transcript ({len(lw)}x, first at {lw[0]['a']:.0f} s)")
    if laugh_chat >= 0.2:
        why.append(f"chat laughing ({laugh_chat:.0%} laugh emotes)")
    if sw or shout:
        why.append("shouting" + (f" ({aud['loud_seconds']} s at +10 dB)" if shout else " (transcript)"))
    on = laugh or bool(sw) or shout
    out["laugh"] = {"on": on, "value": len(lw), "laughter": laugh, "points": (10 + (5 if laugh and (sw or shout) else 0)) if on else 0,
                    "why": "; ".join(why) or "no laughter or shouting found"}
    # fast EXCITED speech: fast (4.2+ words/s over 3 s) AND louder than normal (+4 dB) at the same time.
    # (Some streamers always talk fast: speed alone is not excitement.)
    ex_wps, ex_t, ex_db = 0.0, None, None
    ws = [w for w in words if w.get("a") is not None]
    for w in ws:
        n3 = sum(1 for x in ws if w["a"] <= x["a"] < w["a"] + 3) / 3
        if n3 >= FAST_WPS:
            la = _loud_at(aud, w["a"] + 1.5, 1.5)
            if la is not None and la >= 4 and n3 > ex_wps:
                ex_wps, ex_t, ex_db = n3, w["a"], la
    on = ex_wps >= FAST_WPS
    out["speech"] = {"on": on, "value": round(ex_wps, 1) if on else sp.get("fast_wps"),
                     "points": (6 + min(4, (ex_wps - FAST_WPS) * 2)) if on else 0,
                     "why": (f"fast excited speech {ex_wps:.1f} words/s at {ex_t:.0f} s (+{ex_db:.0f} dB)" if on else
                             f"speech {sp.get('fast_wps')} words/s at most, not loud/excited (needs {FAST_WPS} words/s "
                             "at +4 dB)" if sp.get("words") else "no transcript yet")}
    # big motion / picture change
    mot = (fr_pic or {}).get("motion")
    jumps = (fr_pic or {}).get("jumps_at") or []
    on = bool(jumps) or (mot or 0) >= 12
    out["picture"] = {"on": on, "value": mot, "points": (8 + min(7, len(jumps) * 3 + max(0, (mot or 0) - 12) * 0.5))
                      if on else 0,
                      "why": (f"picture change at {', '.join(str(j) for j in jumps[:3])} s" if jumps else
                              f"motion {mot}" if mot is not None else "picture not measured")
                      + ("" if on or mot is None else " (calm picture)")}
    # payoff
    pay, ptype, pt = None, None, None
    for j in jumps:                                             # crash / impact: picture jump + loud at once
        la = _loud_at(aud, j, 1.5)
        if la is not None and la >= 10:
            pay, ptype, pt = f"impact/crash: picture jump + loud (+{la:.0f} dB) at {j} s", "crash", j
            break
    if not pay:
        import hooks_v3
        for s in hooks_v3.sentences(words, 0.5):
            m = PAYOFF_RE.search(s["text"])
            if not m or len(s["words"]) > 12:          # a payoff line is short, not a long ramble
                continue
            la = _loud_at(aud, s["t"] + 0.5, 2.0)
            after = [w for w in words if s["words"][-1].get("b") is not None
                     and s["words"][-1]["b"] <= w.get("a", -1) <= s["words"][-1]["b"] + 2.5]
            if (la is not None and la >= 6) or any(LAUGH_RE.search(w["w"]) for w in after) or s["text"].endswith("!"):
                ptype = "fail" if hooks_v3.FAIL.search(s["text"]) else "reveal"
                pay, pt = f"{ptype}: '{s['text'][:60]}' at {s['t']:.0f} s", s["t"]
                break
    if not pay:
        for w in lw:                                            # punchline: laugh right after a sentence
            prev = [x for x in words if x.get("b") is not None and w["a"] - 2.5 <= x["b"] <= w["a"]
                    and not LAUGH_RE.search(x["w"])]
            if len(prev) >= 3:
                pay, ptype, pt = f"punchline: laughter at {w['a']:.0f} s right after a line", "punchline", w["a"]
                break
    on = bool(pay)
    late = bool(pt is not None and length and pt >= length * 0.35)
    out["payoff"] = {"on": on, "value": ptype, "at": pt, "points": (20 + (5 if late else 0)) if on else 0,
                     "why": (pay + (" (after a setup)" if late else "")) if pay else "no clear payoff found"}
    return out


def score_from(sig, pic, length, words_known, kind="gaming"):
    raw = sum(s["points"] for s in sig.values())
    n = sum(1 for s in sig.values() if s["on"])
    score = raw * 1.2
    reasons, reject = [], None
    on = [k for k, s in sig.items() if s["on"]]
    reasons.append(f"{n} signal(s) together: {', '.join(on) or 'none'}")
    if n < MIN_SIGNALS:
        score = min(score, 59)
        reasons.append(f"needs at least {MIN_SIGNALS} signals together" +
                       ("" if words_known else " (no transcript yet: speech/laugh/payoff not checked)"))
    import contentkind
    calm_ok = contentkind.still_picture_ok(kind)       # talk / chatting / music / education / vlog: a still picture is normal
    talking = sig["speech"]["on"] or sig["laugh"]["on"] or sig["loud"]["on"] or sig["chat"]["on"]
    if pic:
        if pic.get("dark_share", 0) >= 0.5:
            reject = f"mostly a loading/black screen ({pic['dark_share']:.0%} of the clip)"
        elif calm_ok and talking:
            pass                                           # e.g. a podcast: people talking over a still picture
        elif calm_ok and not talking:
            reject = "nothing happens: no excited talking, no laughter, no loud moment and chat is calm"
        elif pic.get("still_share", 0) >= 0.6:
            reject = (f"mostly a still screen: menu, map, shop or loading ({pic['still_share']:.0%} of the clip "
                      "barely moves)")
        elif not pic.get("jumps_at") and (pic.get("motion") or 0) < 6 and not sig["loud"]["on"] \
                and not sig["laugh"]["on"] and not sig["payoff"]["on"]:
            reject = "nothing happens: calm picture, no loud moment, no reaction, no payoff (e.g. just walking)"
    if reject:
        score = min(score, 25)
        reasons.append("REJECTED: " + reject)
    if length:
        if length > 45 and not (sig["payoff"].get("at") and sig["payoff"]["at"] > 35):
            score -= 8
            reasons.append(f"long ({length:.0f} s) without a late payoff: people swipe away")
        elif length > 35:
            score -= 3
            reasons.append(f"a bit long ({length:.0f} s; aim 15-35 s)")
        elif length < 12:
            score -= 5
            reasons.append(f"very short ({length:.0f} s)")
    score = int(max(0, min(100, round(score))))
    label = "Rejected: don't post" if reject else ("Weak: don't post" if score < WEAK_BELOW else
                                                   "Strong: post it" if score >= 85 else "Good: post it")
    return score, label, reasons, reject, n


# ===================== comment prompt =====================
def comment_prompt(sig, f, line=None, channel=None):
    """A short question tied to what happens in the clip (true: from the signals)."""
    who = (f.get("display") or f.get("streamer") or "they").strip()
    p = (sig.get("payoff") or {}).get("value")
    text = f.get("transcript") or ""
    if SECRET_RE.search(text):
        return "Did you know this one? Drop another secret below 👇"
    if p == "crash":
        return "Whose fault was that crash? 👇"
    if p == "fail":
        return f"Would you have done better than {who}? Be honest 👇"
    if p == "punchline" or (sig.get("laugh") or {}).get("laughter"):
        return f"Rate this from 1 to 10 😂 Who laughed harder, you or {who}?"
    if (sig.get("laugh") or {}).get("on"):
        return f"Why is {who} yelling? Wrong answers only 👇"
    if p == "reveal":
        return "Did you see that coming? 👀"
    if (sig.get("chat") or {}).get("on"):
        return f"Chat went {f.get('x')}x on this. What would you have done? 👇"
    if line:
        return f"\"{line['text'].capitalize()}\": what would you say here? 👇"
    return "What would you have done here? 👇"


# ===================== layout choice =====================
LAYOUTS = {"reaction": "Reaction", "spectacle": "Spectacle", "cinematic": "Cinematic", "blur": "Blurred",
           "centretop": "Centre-top", "viral": "Viral", "split": "Split 40/60", "face": "Face-follow"}


def people(source, start, dur):
    """Who is in the picture: share of samples with one BIG face (talking head, vlog, podcast) and with two faces.
    YuNet on 2 small frames per second (light). None if it cannot be measured."""
    try:
        import facefollow
        smp = facefollow.sample_faces(source, start, min(dur, 20.0))
    except Exception:
        return None
    if not smp:
        return None
    big = sum(1 for _, fs in smp if fs and fs[0][3] >= 0.18) / len(smp)
    two = sum(1 for _, fs in smp if len([f for f in fs if f[3] >= 0.10]) >= 2) / len(smp)
    anyf = sum(1 for _, fs in smp if fs) / len(smp)
    return {"big_face": round(big, 2), "two_people": round(two, 2), "any_face": round(anyf, 2), "samples": len(smp)}


def pick_layout(sig, pic_src, face_ok, sp, streamer_default=None, channel=None, letterbox=False, gaming=True,
                ppl=None):
    """(layout, reason). Who is in the picture first (talking head / two people without a webcam box -> the crop
    follows the face), then the clip's own signals; nothing clear -> the streamer's default; gaming streamer with a
    usable facecam -> Split 40/60; no usable facecam -> Cinematic (or Blurred when the action is wide)."""
    if ppl and not face_ok:
        if ppl.get("two_people", 0) >= 0.5:
            return "face", f"two people on screen in {ppl['two_people']:.0%} of the moment: one face per half"
        if ppl.get("big_face", 0) >= 0.5:
            return "face", (f"a talking head: a big face in {ppl['big_face']:.0%} of the moment and no webcam box, "
                            "so the crop follows the face")
    laugh, speech_on = sig["laugh"]["on"], sig["speech"]["on"]
    pay = sig["payoff"].get("value")
    mot =sig["picture"]["value"] or 0
    big_pic = pay == "crash" or (sig["picture"]["on"] and mot >= 20)
    th = (pic_src or {}).get("thirds") or []
    wide = len(th) == 3 and th[1] > 0.5 and (th[0] + th[2]) / 2 >= th[1] * 0.95
    calm = not sig["loud"]["on"] and not laugh and not speech_on and not big_pic
    talky = (sp.get("avg_wps") or 0) >= 2.4 and (sp.get("words") or 0) >= 50
    if (laugh or speech_on) and face_ok and pay != "crash":
        return "reaction", ("mostly the streamer's reaction (" + "; ".join(
            s["why"] for k, s in sig.items() if k in ("laugh", "speech") and s["on"]) + ") and the face is clear")
    if big_pic:
        return "spectacle", (f"the picture is the payoff ({sig['payoff']['why'] if pay == 'crash' else sig['picture']['why']})"
                             + ("; small facecam bubble" if face_ok else "; no clear face, so no bubble"))
    if wide:
        return "blur", (f"action is spread across the whole frame (sides {th[0]}/{th[2]} vs centre {th[1]}): "
                        "a crop would cut it off")
    if talky and not face_ok:
        return "centretop", f"lots of talking ({sp['avg_wps']} words/s, {sp['words']} words): captions need room"
    if calm and (letterbox or channel == 1):
        return "cinematic", "calm moment" + (" with cutscene bars" if letterbox else " (Cinematics channel)")
    if streamer_default and streamer_default in LAYOUTS:
        if streamer_default in ("split", "reaction") and not face_ok:
            return "cinematic", f"streamer's default is {LAYOUTS[streamer_default]} but there is no usable facecam"
        return streamer_default, "no clear signal for a special layout: the streamer's default"
    if face_ok and gaming:
        return "split", "gaming streamer with a usable facecam: Split 40/60 (face on top, gameplay below)"
    if calm:
        return "cinematic", "calm moment (no loud peak, no reaction, no big picture change)"
    if face_ok:
        return "reaction" if laugh or speech_on else "spectacle", "default with a clear facecam"
    return "cinematic", "no clear facecam: gameplay full screen"


# ===================== a moment BEFORE it is encoded (source piece, 16:9) =====================
def face_mask(face):
    m = np.ones((GH, GW), bool)
    if face and not face.get("flag"):
        x0, y0 = int(float(face["x"]) * GW), int(float(face["y"]) * GH)
        x1 = int(np.ceil((float(face["x"]) + float(face["w"])) * GW))
        y1 = int(np.ceil((float(face["y"]) + float(face["h"])) * GH))
        m[max(0, y0):y1, max(0, x0):x1] = False
    return m


def plan_moment(source, start, dur, streamer, f=None, words=None, loud=None, channel=None, peak=None):
    """Signals, gate, best line, comment prompt and layout for a moment that is about to be encoded.
    words / loud: in CLIP time (0 = clip start). Missing loud is measured; missing words = not checked."""
    t0 = time.time()
    f = dict(f or {})
    face = store.facecam(streamer)
    frames = grey_frames(source, start, dur)
    pic = picture(frames, face_mask(face))
    if loud is None:
        loud = loudness(source, start, dur)
    aud = audio(loud)
    words = words or []
    f.setdefault("transcript", " ".join(w["w"] for w in words))
    sp = speech(words)
    sig = signals(pic, aud, sp, words, f, dur)
    import contentkind
    kind = contentkind.detect(f.get("game"), store.streamer_content_type(streamer), f.get("transcript"))
    score, label, reasons, reject, n = score_from(sig, pic, dur, bool(words), kind)
    line = best_line(words, peak, aud) if words else None
    face_ok = bool(face) and not face.get("flag")
    ppl = people(source, start, dur) if not face_ok else None
    lay, why = pick_layout(sig, pic, face_ok, sp, streamer_layout_default(streamer), channel,
                           gaming=kind == "gaming", ppl=ppl)
    return {"rows": (pic or {}).get("rows"),
            "score": score, "label": label, "rejected": reject, "signals_on": n, "words_known": bool(words),
            "signals": sig, "reasons": reasons, "best_line": line, "comment_prompt": comment_prompt(sig, f, line, channel),
            "layout": lay, "why": why, "people": ppl, "picture": {k: v for k, v in (pic or {}).items() if k != "series"},
            "seconds": round(time.time() - t0, 1)}


def gate(pm):
    """Live mode: (make it?, reason). Only rejects when the transcript was available (else speech, laughter and payoff
    could not be checked: the clip is made and scored after its captions)."""
    if not store.get_setting("pw_gate", True):
        return True, "post-worthy gate is off (Settings)"
    if pm.get("rejected"):
        return False, pm["rejected"]
    if pm["signals_on"] < MIN_SIGNALS and pm["words_known"]:
        on = [k for k, s in pm["signals"].items() if s["on"]]
        return False, f"only {pm['signals_on']} signal(s) together ({', '.join(on) or 'none'}); needs {MIN_SIGNALS}"
    return True, "; ".join(pm["reasons"])


def words_in(sp_words, a, b):
    """Whisper words of a source piece -> clip time (a..b in piece time)."""
    return [{**w, "a": round(w["a"] - a, 2), "b": round(w["b"] - a, 2)} for w in sp_words or []
            if a - 0.1 <= w["a"] <= b]


def loud_in(sp_loud, a, b):
    return [(t - a, v) for t, v in sp_loud or [] if a <= t <= b]


# ===================== whole clip =====================
def _orig_file(c):
    """The version WITHOUT burned captions (moving captions would count as motion)."""
    if c.get("variant") == "captions" and c.get("parent_id"):
        p = store.clip(c["parent_id"])
        if p and Path(p["path"]).exists():
            return p
    return c


def score_clip(cid, save=True):
    """Measure one clip (its uncaptioned file) and save the result. Returns the post_worthy dict."""
    import publish
    c = store.clip(cid)
    if not c:
        return None
    base = _orig_file(c)
    path = Path(base["path"])
    if not path.exists():
        return None
    t0 = time.time()
    info = publish.read_info(base)
    lay = info.get("layout") or {}
    f = publish.facts(base)
    words = f.get("words") or []
    length = base.get("duration") or jobs.ffprobe(path).get("duration") or 0
    # two light passes (picture at 96x54, then sound). Tested 2026-11-20: one combined ffmpeg pass gave identical numbers
    # but was not lighter (69 vs 64 MB) or faster (8.1 vs 7.4 s) on a 34 s clip, so the simpler way is kept.
    frames = grey_frames(path, crop=analysis_region(lay))
    pic = picture(frames, skip_s=3.2 if lay.get("hook_on_screen") else 0.0)
    aud = audio(loudness(path))
    sp = speech(words)
    sig = signals(pic, aud, sp, words, f, length)
    import contentkind
    kind = contentkind.detect(f.get("game"), store.streamer_content_type(base["streamer"]), f.get("transcript"))
    score, label, reasons, reject, n = score_from(sig, pic, length, bool(words), kind)
    peak = info.get("hook_peak_pos")
    line = best_line(words, peak, aud) if words else None
    ch = (store.family_root(base) or base).get("channel")
    face_ok = bool(store.facecam(base["streamer"])) and ((lay.get("facecam_check") or {}).get("face_in_box") is not False)
    letterbox = False
    pick, why = pick_layout(sig, None, face_ok, sp, streamer_layout_default(base["streamer"]), ch, letterbox,
                            gaming=kind == "gaming")
    pw = {"version": VERSION, "kind": kind, "score": score, "label": label, "weak": score < WEAK_BELOW, "rejected": reject,
          "signals_on": n, "signals": sig, "reasons": reasons,
          "picture": {k: v for k, v in (pic or {}).items() if k != "series"},
          "audio": {k: v for k, v in (aud or {}).items() if not k.startswith("_")},
          "speech": sp, "length": round(length, 1),
          "best_line": line, "hook_now": ((lay.get("hook_on_screen") or {}).get("text") or info.get("hook_used") or ""),
          "comment_prompt": comment_prompt(sig, f, line, ch),
          "save_line": ("Save this for when you play 📌" if kind == "gaming" else "Save this for later 📌") if ch == 3 else None,
          "layout_pick": {"layout": pick, "why": why, "made_in": lay.get("used")},
          "measured_file": path.name, "seconds": round(time.time() - t0, 1),
          "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    if save:
        for x in store.family(base):                    # every copy of this moment shows the same score
            store.update_clip(x["id"], pw_score=score)
            xi = publish.read_info(x)
            if xi or Path(x["path"]).with_suffix(".info.json").exists():
                xi["post_worthy"] = pw
                publish.write_info(x["path"], xi)
    return pw


def streamer_layout_default(name):
    try:
        s = store.streamer_by_name(name) or {}
        v = s.get("layout_default") or ""
        return v if v in LAYOUTS else None
    except Exception:
        return None


# ===================== jobs =====================
def rescore_job(worker, jid, p):
    """Score clips (one at a time, waits while RAM is low). p: {"ids": [...]} or {"all": True}."""
    import psutil
    if p.get("ids"):
        roots = [store.clip(i) for i in p["ids"]]
    else:
        roots = [c for c in store.clips() if c.get("variant") != "captions" and Path(c["path"]).exists()]
    roots = [c for c in roots if c]
    done, fails, seen = 0, 0, set()
    for k, c in enumerate(roots, 1):
        root = store.family_root(c) or c
        if root["id"] in seen and not p.get("ids"):
            continue
        seen.add(root["id"])
        if jid in worker.cancel_ids:
            raise jobs.Cancelled()
        for _ in range(60):
            if psutil.virtual_memory().available > 350e6:
                break
            worker.step(jid, f"Waiting for free memory ({psutil.virtual_memory().available / 1e6:.0f} MB free)...")
            time.sleep(2)
        worker.step(jid, f"Post-worthy score: clip {k} of {len(roots)} ({Path(c['path']).name})...")
        try:
            if score_clip(c["id"]):
                done += 1
        except Exception as e:
            fails += 1
            print(f"[postworthy] clip {c['id']}: {e}")
    if not p.get("ids"):
        store.set_setting("pw_scored_v1", True)
    return "done", f"Scored {done} clip(s)" + (f", {fails} could not be measured" if fails else "") + ".", {}


def after_clip(worker, cid):
    """New clip: score it (low priority). Captions finished: score again (transcript = more signals)."""
    if worker is None:
        return
    if any(j["kind"] == "pw_score" and cid in (j["params"].get("ids") or []) for j in store.open_jobs("pw_score")):
        return
    worker.submit("pw_score", f"Post-worthy score for clip #{cid}", {"ids": [cid]}, prio=jobs.LOW)
