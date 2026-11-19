"""Small Library card thumbnails: <clip>_card.jpg (216x384) next to the clip.

Source: the clip's saved post-pack thumbnail if it has one, else one good frame pulled with ffmpeg
(not black, not blank, the sharpest of a few). Made in a background thread, ONE AT A TIME, only while
enough RAM is free, with ffmpeg at low priority and one thread. Never deletes or renames any clip file.
"""
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

import psutil

import jobs
import store

W, H = 216, 384
MIN_FREE = 600e6                 # wait while less RAM than this is free
SAMPLES = 5
LOW_PRIO = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | jobs.NO_WINDOW

_q, _queued, _lock = deque(), set(), threading.Lock()
_wake = threading.Event()
_failed = {}                     # clip id -> time of failure (retry after 10 min)
status = {"made": 0, "waiting_for_ram": False, "last": ""}


def card_path(c):
    p = Path(c["path"])
    return p.with_name(p.stem + "_card.jpg")


def ready(c):
    f = card_path(c)
    return int(f.stat().st_mtime) if f.exists() else None


def video_for(c):
    """The file to take the frame from: the version WITHOUT burned captions when there is one."""
    if c.get("variant") == "captions" and c.get("parent_id"):
        p = store.clip(c["parent_id"])
        if p and Path(p["path"]).exists():
            return Path(p["path"]), p.get("duration")
    return Path(c["path"]), c.get("duration")


def _score(jpg):
    """Higher is better; -1 for black / white / blank frames. Uses Pillow only (light on RAM)."""
    from PIL import Image, ImageFilter, ImageStat
    with Image.open(jpg) as im:
        g = im.convert("L")
        st = ImageStat.Stat(g)
        mean, std = st.mean[0], st.stddev[0]
        if mean < 35 or mean > 225 or std < 18:     # dark/blank: still ranked, so the least bad one wins
            return -1.0 + min(mean, 255 - mean) / 1000 + std / 1000
        sharp = ImageStat.Stat(g.filter(ImageFilter.FIND_EDGES)).var[0]
    return min(1.0, sharp / 900) * 0.6 + (1 - abs(mean - 120) / 120) * 0.25 + min(1.0, std / 60) * 0.15


def make(c):
    """Make the small card thumbnail for clip row c. Returns the path or None."""
    out = card_path(c)
    if out.exists():
        return out
    from PIL import Image
    import postpack
    try:
        saved = postpack.thumb_path(c)          # the post-pack thumbnail picked for this moment
    except Exception:
        saved = None
    if saved and saved.exists():
        with Image.open(saved) as im:
            im.convert("RGB").resize((W, H), Image.LANCZOS).save(out, quality=82)
        return out
    src, dur = video_for(c)
    if not src.exists():
        return None
    dur = dur or jobs.ffprobe(src).get("duration") or 0
    lo = 3.2 if dur > 8 else 0.3                 # hook text sits on screen for the first 3 s
    hi = max(lo, dur - 0.5)
    times = [lo + (hi - lo) * k / (SAMPLES - 1) for k in range(SAMPLES)] if dur > 1 else [0]
    extra = [lo + (hi - lo) * (k + 0.5) / (SAMPLES - 1) for k in range(SAMPLES - 1)] if dur > 1 else []
    best, best_s, tmps = None, -9.0, []
    try:
        for k, t in enumerate(times + extra):
            if k >= len(times) and best_s >= 0:      # extra frames only when every frame so far was dark/blank
                break
            f = out.with_name(f"{out.stem}_tmp{k}.jpg")
            tmps.append(f)
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-threads", "1", "-ss", f"{t:.2f}", "-i", str(src),
                            "-frames:v", "1", "-vf", f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
                            f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2", "-q:v", "4", str(f)],
                           capture_output=True, timeout=60, creationflags=LOW_PRIO)
            if not f.exists():
                continue
            s = _score(f)
            if s > best_s:
                best, best_s = f, s
        if best is None:
            return None
        best.replace(out)
        return out
    finally:
        for f in tmps:
            f.unlink(missing_ok=True)


def want(cid):
    """Ask for a card thumbnail (background, one at a time)."""
    if time.time() - _failed.get(cid, 0) < 600:
        return
    with _lock:
        if cid in _queued:
            return
        _queued.add(cid)
        _q.append(cid)
    _wake.set()


def _loop():
    while True:
        _wake.wait(30)
        _wake.clear()
        while True:
            with _lock:
                if not _q:
                    break
                cid = _q[0]
            free = psutil.virtual_memory().available
            import loadgate
            why = loadgate.idle_reason()
            if free < MIN_FREE or why:           # background extra: only when the PC is idle
                status["waiting_for_ram"] = True
                status["waiting_why"] = why or "little free memory"
                time.sleep(15)
                continue
            status["waiting_for_ram"] = False
            with _lock:
                _q.popleft()
                _queued.discard(cid)
            c = store.clip(cid)
            if not c:
                continue
            try:
                if make(c):
                    status["made"] += 1
                    status["last"] = Path(c["path"]).name
                else:
                    _failed[cid] = time.time()
            except Exception as e:
                _failed[cid] = time.time()
                print(f"[cardthumbs] {cid}: {e}")
            time.sleep(0.5)                      # gentle: leave the PC breathing room


def start():
    threading.Thread(target=_loop, name="cardthumbs", daemon=True).start()
