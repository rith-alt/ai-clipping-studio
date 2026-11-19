"""Smart clip length (Stage 5B): find the main moment, start a few seconds before it, end when the reaction is over.

All local and transparent: loudness (ffmpeg ebur128), scene change / motion (ffmpeg scene score), chat rate,
whisper.cpp word times (optional). Every decision is written into the plan's "reason" so the Library can show it.
Hard limits min/max (default 15 / 59 s) are settings. The old fixed rule (N s before / M s after) stays as a setting.
"""
import json
import re
import statistics
import time
from pathlib import Path

import psutil

import jobs
import store

STEP = 0.5
# Post-worthy lengths (2026-11-19): aim 15-35 s, max 45 s; up to clip_max (59) only when the payoff comes late.
# Start at the setup just before the payoff (lead 5 s), end 1.5 s after the reaction. Never padded.
TARGET_MAX = 35.0
SOFT_MAX = 45.0
DEFAULTS = {"clip_len_mode": "smart", "clip_min": 15, "clip_max": 59, "clip_lead": 5, "clip_tail": 1.5,
            "clip_search_before": 40, "clip_search_after": 45, "clip_use_speech": True, "clip_live_safety": 5,
            "clip_payoff_first": True, "clip_loop_end": True}
PAYOFF_LATE = 3.0            # payoff-first: the main moment must land within the first 3 s
PAYOFF_LEAD = 1.5            # ...with as little setup as possible (grows to 3 s only to reach the minimum length)
LOOP_SEARCH = 3.0            # loop ending: look for a frame matching the opening in the last 3 s
LOOP_DIFF = 9.0              # mean grey difference (0-255) that counts as "the same picture"
LIMITS = {"clip_min": (5, 59, float), "clip_max": (15, 180, float), "clip_lead": (2, 15, float),
          "clip_tail": (0, 6, float), "clip_search_before": (10, 90, float), "clip_search_after": (15, 120, float),
          "clip_live_safety": (0, 60, float)}


def settings():
    s = {k: store.get_setting(k, v) for k, v in DEFAULTS.items()}
    if s["clip_max"] < s["clip_min"]:
        s["clip_max"] = s["clip_min"]
    return s


def parse_settings(d):
    out = {}
    if "clip_len_mode" in d:
        if d["clip_len_mode"] not in ("smart", "fixed"):
            raise store.Bad("Clip length must be 'smart' or 'fixed'.")
        out["clip_len_mode"] = d["clip_len_mode"]
    for k, (lo, hi, typ) in LIMITS.items():
        if k in d:
            try:
                v = typ(d[k])
            except (TypeError, ValueError):
                raise store.Bad(f"{k} must be a number.")
            if not lo <= v <= hi:
                raise store.Bad(f"{k} must be between {lo:g} and {hi:g}.")
            out[k] = v
    for k in ("clip_use_speech", "clip_payoff_first", "clip_loop_end"):
        if k in d:
            out[k] = bool(d[k])
    mn = out.get("clip_min", settings()["clip_min"])
    mx = out.get("clip_max", settings()["clip_max"])
    if mx < mn:
        raise store.Bad("Maximum length must be at least the minimum length.")
    return out


def smart_on(s=None):
    return (s or settings())["clip_len_mode"] == "smart"


def window(spike, s=None):
    """Source window to fetch around a chat spike (bucket start): enough for the search + the reaction."""
    s = s or settings()
    return max(0.0, spike - s["clip_search_before"] - s["clip_lead"] - 2), spike + 10 + s["clip_search_after"]


# ---------------- measuring ----------------
def measure(worker, jid, piece, workdir):
    """Momentary loudness (per 0.1 s) and scene score (4 fps) in one fast ffmpeg pass (reference frames only)."""
    workdir = Path(workdir)
    sf, lf = workdir / f"piece_an_{jid}_scene.txt", workdir / f"piece_an_{jid}_loud.txt"
    try:
        code, lines = worker.run(jid, ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "error",
                                       "-skip_loop_filter:v", "all", "-skip_frame:v", "noref", "-i", str(Path(piece).resolve()),
                                       "-filter_complex",
                                       f"[0:v]fps=4,scale=160:-2,select='gte(scene\\,0)',metadata=print:file={sf.name}[v];"
                                       f"[0:a]ebur128=metadata=1,ametadata=print:key=lavfi.r128.M:file={lf.name}[a]",
                                       "-map", "[v]", "-map", "[a]", "-f", "null", "-"],
                                 cwd=workdir, step="Measuring loudness and motion: ")
        scene = _read_meta(sf, "lavfi.scene_score")
        loud = _read_meta(lf, "lavfi.r128.M")
    finally:
        sf.unlink(missing_ok=True)
        lf.unlink(missing_ok=True)
    if not loud and not scene:
        raise jobs.Fail("Could not measure the moment (no audio and no video found). " + jobs.last_error(lines))
    return loud, scene


def _read_meta(path, key):
    out, t = [], None
    try:
        text = Path(path).read_text("utf-8", "replace")
    except OSError:
        return out
    for line in text.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
        elif line.startswith(key + "=") and t is not None:
            try:
                out.append((t, float(line.split("=", 1)[1])))
            except ValueError:
                pass
    return out


def listen(worker, jid, piece, streamer):
    """Word times from whisper.cpp for the whole piece (used to never cut mid-word). None if not possible."""
    import captions
    lang = store.streamer_language(streamer)
    model = captions.model_for(lang) if hasattr(captions, "model_for") else captions.MODELS.get(lang)
    if lang == "off" or not model or not Path(model).exists() or not captions.CLI.exists():
        return None, "speech not used (no speech model for this language)"
    if psutil.virtual_memory().available < 600e6:
        return None, "speech not used (less than 600 MB RAM free)"
    piece = Path(piece)
    wav, base = piece.with_name(f"piece_an_{jid}.wav"), piece.with_name(f"piece_an_{jid}")
    try:
        code, _ = worker.run(jid, ["ffmpeg", "-y", "-loglevel", "error", "-i", piece.name, "-vn", "-ac", "1", "-ar",
                                   "16000", "-c:a", "pcm_s16le", wav.name], cwd=piece.parent, step="Audio: ")
        if code != 0 or not wav.exists():
            return None, "speech not used (no audio)"
        wl = "auto" if lang == "auto" else ("hi" if lang == "hinglish" else lang)
        code, _ = worker.run(jid, [captions.CLI, "-m", model, "-f", wav, "-l", wl, "-t", captions.THREADS, "-ml", "1",
                                   "-sow", "-ojf", "-of", base, "-np"], step="Listening for sentence ends: ")
        jf = base.with_suffix(".json")
        if code != 0 or not jf.exists():
            return None, "speech not used (whisper failed)"
        return captions.read_words(jf, 1e9), "speech used for clean start/end"
    finally:
        for f in (wav, base.with_suffix(".json")):
            f.unlink(missing_ok=True)


# ---------------- chat rate ----------------
def live_chat_rate(streamer, a, b):
    """Per-second chat rate from Live mode's saved 10 s buckets (no usernames). [(t, rate)], normal rate."""
    from datetime import datetime
    import live
    rows = []
    days = {datetime.fromtimestamp(x).strftime("%Y%m%d") for x in (a - 400, b)}
    for day in days:
        f = live.LIVE_CHAT_DIR / f"{streamer}_{day}.jsonl"
        if not f.exists():
            continue
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if a - 400 <= r.get("t", 0) <= b:
                    rows.append(r)
    if not rows:
        return [], None
    rows.sort(key=lambda r: r["t"])
    before = [r["n"] for r in rows if r["t"] < a]
    base = statistics.median(before) / 10 if len(before) >= 6 else None
    return [(r["t"] + 5, r["n"] / 10) for r in rows if a - 10 <= r["t"] <= b], base


def vod_chat_rate(chat_path, a, b):
    """Per-second chat rate from a VOD chat file, read in 4 MB pieces. Normal = median 10 s count before a."""
    import autovod
    lo = max(0.0, a - 300)
    counts = {}
    tail = b""
    with open(chat_path, "rb") as fh:
        while True:
            chunk = fh.read(autovod.CHUNK)
            buf = tail + chunk
            last_end = 0
            stop = False
            for m in autovod.OFFSET_RE.finditer(buf):
                off = float(m.group(1))
                last_end = m.end()
                if off > b:
                    stop = True
                    break
                if off >= lo:
                    counts[int(off)] = counts.get(int(off), 0) + 1
            if stop or not chunk:
                break
            tail = buf[max(last_end, len(buf) - 64):]
    tens = {}
    for sec, n in counts.items():
        tens[sec // 10] = tens.get(sec // 10, 0) + n
    before = [tens.get(k, 0) for k in range(int(lo) // 10, int(a) // 10)]
    base = statistics.median(before) / 10 if len(before) >= 6 else None
    rate = []
    for k in range(int(a) // 10, int(b) // 10 + 1):
        rate.append((k * 10 + 5, tens.get(k, 0) / 10))
    return rate, base


# ---------------- deciding ----------------
def _grid(points, n, agg=max, default=None):
    vals = [[] for _ in range(n)]
    for t, v in points:
        i = int(t / STEP)
        if 0 <= i < n:
            vals[i].append(v)
    return [agg(x) if x else default for x in vals]


def _in_word(t, words):
    return next((w for w in words or [] if w["a"] < t < w["b"]), None)


def _snap_start(t, words, lo):
    """Move a start back so it does not begin mid-word: to the nearest gap at or before t."""
    w = _in_word(t, words)
    if w:
        t = w["a"] - 0.12
    return max(lo, t)


def _snap_end(t, words, hi):
    w = _in_word(t, words)
    if w:
        t = w["b"] + 0.1
    return min(hi, t)


def plan(dur, spike, loud, scene, words=None, chat=None, chat_base=None, s=None):
    """Decide start/end inside a piece of `dur` seconds whose chat spike (bucket start) is at `spike` (piece time).

    chat: [(piece_time, msgs per second)] or []. Returns a dict with start, end, main, keep (dead-air cuts), reason."""
    s = s or settings()
    n = max(1, int(dur / STEP) + 1)
    L = _grid(loud, n, agg=lambda v: sum(v) / len(v))
    sc = _grid(scene, n, default=0.0)
    valid = [x for x in L if x is not None and x > -70]
    base_l = statistics.median(valid) if valid else None
    # Twitch ad/silence frames (-120 LUFS) count as very quiet, not as "missing"
    Lx = [(x if x is not None else -70) for x in L]
    exc = [(max(-30.0, x - base_l) if base_l is not None else 0.0) for x in Lx]
    words = words or []
    wps = [0.0] * n
    for w in words:
        i = int(w["a"] / STEP)
        if 0 <= i < n:
            wps[i] += 1
    chat_t = _grid(chat or [], n, agg=lambda v: sum(v) / len(v))
    for i in range(n):                                  # chat is per 10 s: carry the value forward
        if chat_t[i] is None and i > 0:
            chat_t[i] = chat_t[i - 1]

    spike_c = min(dur, spike + 5)                       # middle of the 10 s chat bucket
    lo_i = max(0, int((spike_c - s["clip_search_before"]) / STEP))
    hi_i = max(lo_i + 1, min(n, int(spike_c / STEP) + 1))
    best, best_i, parts_best = -1.0, lo_i, {}
    for i in range(lo_i, hi_i):
        t = i * STEP
        lead = spike_c - t                              # chat usually reacts 5-15 s after the action
        prior = 1.0 if 5 <= lead <= 15 else (0.3 + 0.7 * lead / 5 if lead < 5 else max(0.1, 1 - (lead - 15) / 20 * 0.9))
        loud_p = min(1.0, max(0.0, exc[i]) / 12)
        scene_p = min(1.0, max(sc[max(0, i - 1):i + 2]) / 0.35)
        sp = sum(wps[max(0, i - 2):i + 3]) / 2.5        # words per second around t
        speech_p = min(1.0, max(0.0, sp - 1.5) / 2.5)
        score = (0.5 * loud_p + 0.3 * scene_p + 0.2 * speech_p) * (0.4 + 0.6 * prior)
        if score > best:
            best, best_i = score, i
            parts_best = {"loud_db": round(exc[i], 1), "scene": round(max(sc[max(0, i - 1):i + 2]), 3),
                          "words_per_s": round(sp, 1), "s_before_chat": round(lead, 1)}
    main = best_i * STEP
    why = []
    if parts_best.get("loud_db", 0) >= 4:
        why.append(f"loudness peak +{parts_best['loud_db']} dB over normal")
    if parts_best.get("scene", 0) >= 0.12:
        why.append(f"sudden picture change (scene {parts_best['scene']})")
    if parts_best.get("words_per_s", 0) >= 2.5:
        why.append(f"fast excited speech ({parts_best['words_per_s']} words/s)")
    rise = None
    if chat_base is not None:
        for i in range(hi_i - 1, lo_i - 1, -1):
            if chat_t[i] is not None and chat_t[i] >= 1.5 * max(chat_base, 0.1):
                rise = i * STEP
            elif rise is not None:
                break
    if not why:
        if rise is not None:
            main = max(0.0, rise - 6)
            why.append(f"no clear sound/picture peak; chat started rising at {rise - spike_c:+.0f} s, action assumed ~6 s earlier")
        else:
            main = max(0.0, spike_c - 8)
            why.append("no clear sound/picture peak; assumed 8 s before the spike")
    anchor = "the chat spike" if chat_base is not None or chat else "the detected peak (no chat)"
    reason_main = f"Main moment {spike_c - main:.1f} s before {anchor}: " + ", ".join(why)

    start = _snap_start(max(0.0, main - s["clip_lead"]), words, 0.0)

    # smoothed loudness (2 s) for "back near normal": talking goes up and down all the time
    k = int(1 / STEP)
    sm = [sum(exc[max(0, i - k):i + k + 1]) / len(exc[max(0, i - k):i + k + 1]) for i in range(n)]
    # end: after the reaction, chat back under 1.5x normal and loudness near normal for 3 s
    e_i = int(max(main + 3, spike_c) / STEP)
    need = int(3 / STEP)
    lag = int(5 / STEP)                                 # chat calms ~5 s after the picture/sound does
    peak_chat = max([c for c in chat_t[lo_i:] if c is not None] or [0])
    chat_calm = max(1.5 * max(chat_base or 0, 0.1), 0.4 * peak_chat) if chat_base is not None else None
    end, calm_at = None, None
    for i in range(e_i, n - need):
        ok = True
        for j in range(i, i + need):
            if sm[j] > 3:
                ok = False
                break
            cj = chat_t[min(n - 1, j + lag)]
            if chat_calm is not None and cj is not None and cj >= chat_calm:
                ok = False
                break
        if ok:
            calm_at = i * STEP
            break
    end_why = []
    if calm_at is None:
        end = dur
        end_why.append("reaction did not calm down inside the window")
    else:
        end = calm_at
        end_why.append(f"reaction over at {calm_at - main:+.1f} s from the main moment ("
                       + ("chat under 1.5x normal or under 40% of its peak, " if chat_calm is not None else "")
                       + "loudness near normal for 3 s)")
        # finish the sentence being spoken (word runs with gaps < 0.6 s), max 8 s more
        run_end = end
        for w in words:
            if w["a"] <= run_end + 0.6 and w["b"] > run_end and w["a"] >= end - 3:
                run_end = w["b"]
        if run_end > end:
            run_end = min(run_end, end + 8)
            end_why.append(f"sentence finished (+{run_end - end:.1f} s)")
            end = run_end
    end = _snap_end(min(dur, end + s["clip_tail"]), words, dur)
    notes, keep = [], None

    # fit the limits: aim 15-35 s, max 45 s (up to clip_max only for a late payoff). NEVER padded.
    if end - start < s["clip_min"]:
        lo = max(0.0, end - s["clip_min"])
        talk = [w for w in words if lo <= w["a"] < start]       # the setup only grows back into real talking
        if talk:
            start = _snap_start(talk[0]["a"], words, 0.0)
            notes.append("setup extended back to where the talking starts")
        if end - start < s["clip_min"]:
            notes.append(f"short on purpose ({end - start:.1f} s): nothing more happens around it, so it is not padded")
    pay_i = max(range(int(main / STEP), max(int(main / STEP) + 1, min(n, int(end / STEP) + 1))),
                key=lambda i: sm[min(i, n - 1)])
    pay_t = pay_i * STEP                                      # the payoff: loudest moment after the main moment
    late = pay_t - max(start, main - 3) > SOFT_MAX - 5
    cap = s["clip_max"] if late else min(s["clip_max"], SOFT_MAX)
    target = min(cap, TARGET_MAX)
    if late:
        notes.append(f"payoff comes late ({pay_t - start:.0f} s in), so up to {cap:g} s is allowed")
    if end - start > target:
        start = max(start, _snap_start(max(0.0, main - 3), words, 0.0))
        notes.append("setup shortened to 3 s")
    if end - start > target:
        keep = dead_air_keep(start, end, Lx, base_l, sc, words)
        if keep and sum(b - a for a, b in keep) < end - start - 0.5:
            notes.append(f"dead air cut: {end - start - sum(b - a for a, b in keep):.1f} s of silence + still picture removed")
        else:
            keep = None
    total = sum(b - a for a, b in keep) if keep else end - start
    trimmed = False
    if total > cap:
        keep = None
        start = _snap_start(max(0.0, main - 3), words, 0.0)
        end = _snap_end(min(end, start + cap), words, dur)
        if end - start > cap:
            end = start + cap
        trimmed = True
        notes.append(f"arc longer than {cap:g} s: kept the best {cap:g} s (setup + payoff + reaction)")
    # payoff-first opener: when the main moment is later than 3 s into the clip, cut the setup to the minimum
    if s.get("clip_payoff_first", True) and main - start > PAYOFF_LATE:
        lead = min(PAYOFF_LATE, max(PAYOFF_LEAD, s["clip_min"] - (end - main)))
        new_start = _snap_start(max(0.0, main - lead), words, 0.0)
        if main - new_start > PAYOFF_LATE + 0.01:          # a long word at the cut: cut on time instead
            new_start = max(0.0, main - PAYOFF_LATE)
        if new_start > start:
            was = main - start
            start = round(new_start, 2)
            if keep:
                keep = [[max(a, start), b] for a, b in keep if b > start + 0.3]
            notes.append(f"payoff first: setup cut from {was:.1f} s to {main - start:.1f} s, so the moment lands "
                         f"in the first {PAYOFF_LATE:g} s")
    total = sum(b - a for a, b in keep) if keep else end - start
    return {"start": round(start, 2), "end": round(end, 2), "main": round(main, 2), "spike": round(spike_c, 2),
            "length": round(total, 2), "keep": [[round(a, 2), round(b, 2)] for a, b in keep] if keep else None,
            "trimmed_to_max": trimmed, "payoff": round(pay_t, 2), "reason_main": reason_main, "reason_end": "; ".join(end_why),
            "notes": notes, "signals": parts_best, "loud_normal_lufs": round(base_l, 1) if base_l is not None else None,
            "chat_normal_per_s": chat_base, "words": len(words),
            "reason": f"{reason_main}. Start {main - start:.1f} s before it. End: {'; '.join(end_why)}."
                      + (f" ({'; '.join(notes)})" if notes else "")}


def dead_air_keep(a, b, L, base_l, sc, words):
    """Keep-ranges in a..b without true dead air (>= 1.5 s quiet + almost no motion + no words)."""
    if base_l is None:
        return None
    quiet = lambda i: (L[i] if L[i] is not None else -70) < base_l - 10 and sc[i] < 0.02
    spoken = set()
    for w in words or []:
        for i in range(int(w["a"] / STEP), int(w["b"] / STEP) + 1):
            spoken.add(i)
    keep, cur = [], a
    i, end_i = int(a / STEP), int(b / STEP)
    while i < end_i:
        if quiet(i) and i not in spoken:
            j = i
            while j < end_i and quiet(j) and j not in spoken:
                j += 1
            if (j - i) * STEP >= 1.5:
                cut_a, cut_b = i * STEP + 0.25, j * STEP - 0.25
                if cut_a > cur:
                    keep.append((cur, cut_a))
                cur = cut_b
            i = j
        else:
            i += 1
    if b > cur:
        keep.append((cur, b))
    return keep


def analyse(worker, jid, piece, spike, streamer, chat=None, chat_base=None, s=None):
    """Measure + decide. spike = chat bucket start in piece time. Returns the plan (with timing info)."""
    s = s or settings()
    t0 = time.time()
    for _ in range(60):                       # wait (max 2 min) if memory is very low, like the encoder does
        free = psutil.virtual_memory().available
        if free > 350e6:
            break
        worker.step(jid, f"Waiting for free memory before measuring ({free / 1e6:.0f} MB free)...")
        if jid in worker.cancel_ids:
            raise jobs.Cancelled()
        time.sleep(2)
    worker.step(jid, "Finding the main moment (loudness, motion, chat)...")
    loud, scene = measure(worker, jid, piece, Path(piece).parent)
    # length from what was really decoded (a copied fMP4 piece's header still states the whole recording)
    dur = max([t for t, _ in loud[-1:]] + [t + 0.25 for t, _ in scene[-1:]] + [0])
    if dur < 5:
        raise jobs.Fail("The video piece is too short to clip.")
    words, speech_note = (None, "speech not used (setting off)")
    if s["clip_use_speech"]:
        words, speech_note = listen(worker, jid, piece, streamer)
    p = plan(dur, spike, loud, scene, words, chat, chat_base, s)
    if s.get("clip_loop_end", True):
        try:
            loop_end(piece, p, words or [], s)
        except Exception as e:                     # never blocks the clip
            p["loop"] = {"used": False, "why": f"loop check failed: {e}"}
    p["speech"] = speech_note
    p["_words"], p["_loud"], p["_scene"] = words or [], loud, scene   # for the post-worthy gate (never saved)
    p["seconds_analysis"] = round(time.time() - t0, 1)
    p["piece_seconds"] = round(dur, 1)
    return p


def loop_end(piece, p, words, s):
    """Loop ending (only where it fits): if a frame in the last 3 s looks like the opening frame, end right there so
    the clip connects back to its start when it replays. Never cuts into the payoff, a word or below the minimum.
    Only plain cuts (no dead-air cuts). Writes p["loop"] with the reason either way."""
    import numpy as np
    import postworthy
    if p.get("keep"):
        p["loop"] = {"used": False, "why": "dead air was cut (several pieces): no loop ending"}
        return
    a, b, main = p["start"], p["end"], p["main"]
    lo = max(main + 2.0, a + s["clip_min"], b - LOOP_SEARCH)          # never before the payoff + reaction
    if b - lo < 0.5:
        p["loop"] = {"used": False, "why": "no room: the last seconds are the payoff/reaction or the minimum length"}
        return
    head = postworthy.grey_frames(piece, a, 1.0)
    tail = postworthy.grey_frames(piece, lo, b - lo)
    if head is None or tail is None:
        p["loop"] = {"used": False, "why": "frames could not be read"}
        return
    ref = head[:2].mean(axis=0)
    diffs = [float(np.abs(f - ref).mean()) for f in tail]
    i = int(np.argmin(diffs))
    t = lo + i / postworthy.FPS
    best = round(diffs[i], 1)
    if best > LOOP_DIFF:
        p["loop"] = {"used": False, "why": f"no ending frame matches the opening (closest difference {best}, "
                                           f"needs {LOOP_DIFF:g} or less)"}
        return
    if _in_word(t, words) or any(t < w["a"] < b for w in words):      # would cut speech: keep the full ending
        p["loop"] = {"used": False, "why": f"a matching frame at {t - a:.1f} s, but cutting there would cut speech"}
        return
    p["end"] = round(t + 1 / postworthy.FPS, 2)
    p["length"] = round(p["end"] - a, 2)
    p["loop"] = {"used": True, "at": round(p["end"] - a, 2), "difference": best,
                 "why": f"ends on a frame that matches the opening (difference {best}), so it loops"}
    p.setdefault("notes", []).append(f"loop ending: cut {b - p['end']:.1f} s early on a frame matching the opening")
    p["reason"] = p.get("reason", "") + f" Loop ending: {p['loop']['why']}."


def cut_dead_air(worker, jid, piece, keep, out_piece):
    """Make a new piece without dead air (hard cuts, audio and video together). Small, fast, high quality."""
    expr = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in keep)
    code, lines = worker.run(jid, ["ffmpeg", "-y", "-loglevel", "error", "-i", Path(piece).name,
                                   "-vf", f"select='{expr}',setpts=N/FRAME_RATE/TB",
                                   "-af", f"aselect='{expr}',asetpts=N/SR/TB",
                                   "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14", "-c:a", "aac", "-b:a", "192k",
                                   Path(out_piece).name], cwd=Path(piece).parent, step="Cutting dead air: ")
    if code != 0 or not Path(out_piece).exists():
        raise jobs.Fail("Cutting the dead air failed. " + jobs.last_error(lines))
    return out_piece


def main_in_clip(p):
    """Where the main moment lands in the finished clip (for hooks / cold open)."""
    if p.get("keep"):
        pos = 0.0
        for a, b in p["keep"]:
            if a <= p["main"] <= b:
                return round(pos + p["main"] - a, 2)
            pos += b - a
    return round(max(0.0, p["main"] - p["start"]), 2)


# ---------------- Re-cut (Library): your own start/end, a NEW version, the old one is kept ----------------
def recut_bounds(c):
    """Allowed range for a re-cut of this clip's family (source times: wall clock for live, VOD seconds)."""
    root = store.family_root(c) or c
    if root.get("kind") == "live":
        import live
        lo, hi = None, None
        folder = store.rec_dir() / root["streamer"]
        for idx in folder.glob("*.idx"):
            _, walls, _ = live.read_idx(idx)
            if walls and walls[0] - 1 <= root["moment"] <= walls[-1] + 1:
                lo = walls[0] if lo is None else min(lo, walls[0])
                hi = walls[-1] if hi is None else max(hi, walls[-1])
        return root, lo, hi
    ses = store.session(root["session_id"]) if root.get("session_id") else None
    length = ((ses or {}).get("info") or {}).get("length") if ses else None
    if isinstance(length, str):                 # "3:41:57" (from the chat file; may be shorter than the VOD)
        try:
            length = sum(int(x) * 60 ** i for i, x in enumerate(reversed(length.split(":"))))
        except ValueError:
            length = None
    return root, 0.0, None if not length else max(float(length), root["end"])


def parse_recut(c, d):
    root, lo, hi = recut_bounds(c)
    try:
        a, b = float(d.get("start")), float(d.get("end"))
    except (TypeError, ValueError):
        raise store.Bad("Start and end must be numbers.")
    s = settings()
    if b - a < 3:
        raise store.Bad("The clip must be at least 3 seconds long.")
    if b - a > s["clip_max"] + 0.01:
        raise store.Bad(f"The clip can be at most {s['clip_max']:g} s (Settings -> Clip length).")
    if lo is None and root.get("kind") == "live":
        raise store.Bad("The recording this clip came from is gone, so it cannot be re-cut.")
    if (lo is not None and a < lo - 0.5) or (hi is not None and b > hi + 0.5) or a < 0:
        raise store.Bad("That start/end is outside the source recording or VOD.")
    return root, round(a, 2), round(b, 2)


def recut_job(worker, jid, p):
    import channels
    import live
    import publish
    c = store.clip(p["clip_id"])
    if not c:
        raise jobs.Fail("That clip is gone.")
    root = store.family_root(c) or c
    if not store.has_permission(root["streamer"]):
        raise jobs.Fail(f"Permission for {root['streamer']} is not confirmed.")
    done = [x for x in store.clip_children(root["id"], "recut") if x["job_id"] == jid]
    if done:
        return "done", f"Already made: {Path(done[0]['path']).name}.", {}
    a, b = float(p["start"]), float(p["end"])
    info = publish.read_info(root)
    hook = info.get("hook_used") or ""
    st = channels.style(root.get("channel"))
    peak = max(0.0, min(b - a, root["moment"] + (5 if root.get("kind") == "live" else 0) - a - 6))
    sl = {"mode": "re-cut by you", "start": a, "end": b, "length": round(b - a, 2),
          "reason": f"You chose start/end in the Library: {b - a:.1f} s, "
                    f"{(a - root['start']):+.1f} s / {(b - root['end']):+.1f} s compared with the first cut."}
    out = Path(root["path"]).with_name(Path(root["path"]).stem + "_recut.mp4")
    if root.get("kind") == "live":
        pl = live.plan_clip(root["streamer"], a, b)
        if not pl or pl["dur"] < 3:
            raise jobs.Fail("The recording does not cover that start/end any more.")
        piece = out.with_name(f"piece_live_{jid}.{'mp4' if pl['segs'][0]['format'] == 'fmp4' else 'ts'}")
        worker.step(jid, "Copying your chosen part out of the recording...")
        try:
            live.copy_segments(pl["segs"], piece)
            lay = live.encode(worker, jid, piece, pl["pre"], pl["dur"], hook, out, root["streamer"], st, peak_pos=peak)
            out = Path(lay.pop("_out"))
        finally:
            piece.unlink(missing_ok=True)
        info2 = {k: v for k, v in info.items() if k not in ("captions", "captioned_from", "title", "description",
                                                           "hashtags", "original_file_name", "file_name")}
        info2.update(layout=lay, review="needs_review", smart_length=sl, remade_from=Path(root["path"]).name,
                     source={"segments": [{k: x[k] for k in ("path", "start", "end", "prefix", "format")}
                                          for x in pl["segs"]], "pre": pl["pre"], "dur": pl["dur"]},
                     clip_seconds=pl["dur"])
        ev = store.event(root["event_id"]) or {"id": root["event_id"], "streamer": root["streamer"], "t": root["moment"]}
        nc, _ = live.register_live_clip(jid, ev, out, info2, a, a + pl["dur"], variant="recut", parent_id=root["id"])
        if nc:
            worker.clip_made(nc["id"])
    else:
        from recovery import NET
        if not NET.online:
            raise jobs.Fail("OFFLINE: this VOD clip is downloaded again from Twitch. Try when the internet is back.")
        ses = store.session(root["session_id"]) if root.get("session_id") else None
        if not ses:
            raise jobs.Fail("The search result this VOD clip came from is gone, so it cannot be re-cut.")
        t = root["moment"]
        s = {"before": max(0.0, t - a), "after": max(1.0, b - t), "hook": hook, "top": 1, "gap": 90, "fixed": True}
        if a > t:                                   # start after the spike: download from a
            s = {**s, "before": 0.0, "after": b - a}
            t = a
        worker._cut_piece(jid, ses, t, s, out, f"piece_recut_{jid}.mp4",
                          extra={"smart_length": sl, "event": info.get("event"), "hook_fixed": True,
                                 "hook_used": hook, "hook_options": info.get("hook_options"), "hook_peak_pos": peak},
                          how="Re-cut by you in the Library", style=st,
                          fields={"variant": "recut", "parent_id": root["id"], "game": root.get("game")})
    made = [x for x in store.clip_children(root["id"], "recut") if x["job_id"] == jid]
    name = Path(made[0]["path"]).name if made else out.name
    return "done", f"Made {name} ({b - a:.1f} s). The old version is kept.", {"clips": [name]}
