"""Layout profile per streamer (Stage 5E): facecam, real game area (no black borders / still overlay frames),
gameplay focus, chosen layout. Filled in by local detection, always confirmable, flagged when a new recording looks
different. Never stretches the video.

Profile (SQLite table layout_profiles, one JSON per streamer):
  layout        split | blur | centre | face  (chosen automatically: facecam box -> split, else blur;
                 'face' = face-follow for talking/vlog creators, see facefollow.py)
  game_area     {x, y, w, h} 0..1 of the frame: the moving picture without borders/overlays (None = whole frame)
  focus_x       0..1 horizontal centre used when the gameplay is cropped (motion centre, or your slider)
  status        auto | confirmed | flagged (+ flag text)
"""
import json
import subprocess
import time
from pathlib import Path

import jobs
import store

FRAMES_N = 16
TRIM_MAX = 0.22          # never trim more than 22% from one side
STATIC_STD = 7.0         # grey-level change over time below this = still (border, overlay frame)
CHANGE_TOL = 0.05        # a game-area edge moving more than 5% of the frame = "looks different"


def _table(con):
    con.execute("CREATE TABLE IF NOT EXISTS layout_profiles (streamer TEXT PRIMARY KEY, profile TEXT, status TEXT, "
                "flag TEXT, updated REAL)")


def get(name):
    with store.connect() as con:
        _table(con)
        r = con.execute("SELECT * FROM layout_profiles WHERE streamer=?", (name,)).fetchone()
    if not r:
        return None
    p = json.loads(r["profile"] or "{}")
    p.update(status=r["status"], flag=r["flag"], updated=r["updated"])
    return p


def save(name, prof, status=None, flag=None):
    old = get(name) or {}
    status = status or old.get("status") or "auto"
    keep = {k: v for k, v in prof.items() if k not in ("status", "flag", "updated")}
    with store.connect() as con:
        _table(con)
        con.execute("INSERT INTO layout_profiles (streamer, profile, status, flag, updated) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(streamer) DO UPDATE SET profile=excluded.profile, status=excluded.status, "
                    "flag=excluded.flag, updated=excluded.updated",
                    (name, json.dumps(keep, ensure_ascii=False), status, flag, time.time()))


def all_profiles():
    with store.connect() as con:
        _table(con)
        rows = con.execute("SELECT streamer FROM layout_profiles").fetchall()
    return {r[0]: get(r[0]) for r in rows}


def usable(name):
    """The profile to apply to clips, or None. A flagged profile's game area is not used (the whole frame is)."""
    p = get(name)
    if not p:
        return None
    if p.get("status") == "flagged":
        return {**p, "game_area": None, "note": f"layout profile FLAGGED ({p.get('flag')}): whole frame used"}
    return p


# ---------------- detection ----------------
def analyse_frames(frames, face_box=None):
    """frames: list of BGR arrays (same size). Returns (game_area, focus_x, details)."""
    import cv2
    import numpy as np
    small = [cv2.cvtColor(cv2.resize(f, (192, 108), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY).astype(np.float32)
             for f in frames]
    st = np.stack(small)
    std = st.std(axis=0)
    mean = st.mean(axis=0)
    mask = np.ones_like(std, bool)
    if face_box:                                   # the facecam moves (a person) but is not game area
        x0, y0 = int(face_box["x"] * 192), int(face_box["y"] * 108)
        x1, y1 = int((face_box["x"] + face_box["w"]) * 192) + 1, int((face_box["y"] + face_box["h"]) * 108) + 1
        mask[max(0, y0):y1, max(0, x0):x1] = False
    still = (std < STATIC_STD) | (mean < 14)
    H, W = std.shape

    def frac(sl):
        m = mask[sl]
        return float(still[sl][m].mean()) if m.any() else 0.0

    top = 0
    while top < H * TRIM_MAX and frac((slice(top, top + 1), slice(None))) > 0.9:
        top += 1
    bot = H
    while H - bot < H * TRIM_MAX and frac((slice(bot - 1, bot), slice(None))) > 0.9:
        bot -= 1
    left = 0
    while left < W * TRIM_MAX and frac((slice(top, bot), slice(left, left + 1))) > 0.9:
        left += 1
    right = W
    while W - right < W * TRIM_MAX and frac((slice(top, bot), slice(right - 1, right))) > 0.9:
        right -= 1
    area = {"x": left / W, "y": top / H, "w": (right - left) / W, "h": (bot - top) / H}
    trimmed = left + top + (W - right) + (H - bot) > 0
    # motion centre (where the action is), inside the game area, facecam excluded
    diffs = np.abs(np.diff(st, axis=0)).mean(axis=0)
    diffs[~mask] = 0
    sub = diffs[top:bot, left:right]
    col = sub.mean(axis=0)
    if col.sum() > 0 and col.max() > 1.2 * max(1e-6, col.mean()):
        cx = float((col * np.arange(len(col))).sum() / col.sum()) / max(1, len(col) - 1)
        focus = round(min(0.8, max(0.2, cx)), 2)
        why_f = f"motion centre at {cx:.0%} of the game width"
    else:
        focus, why_f = 0.5, "motion is spread evenly: centre"
    det = {"trimmed_px_192x108": {"left": left, "top": top, "right": W - right, "bottom": H - bot},
           "borders": "still borders/overlays found and cut off" if trimmed else "no borders found: whole frame",
           "focus_why": why_f}
    return (area if trimmed else None), focus, det


def detect_job(worker, jid, p):
    """Fill in (or refresh) a streamer's profile from the newest recordings."""
    import facecam_auto
    name = p["streamer"]
    if not store.has_permission(name):
        raise jobs.Fail(f"Permission for {name} is not confirmed.")
    files = facecam_auto.recordings_of(name)
    if not files:
        raise jobs.Fail(f"No recordings of {name} on this PC yet. Record them live first (or use the box editor).")
    ok, why = facecam_auto.available()
    if not ok:
        raise jobs.Fail(why)
    t0 = time.time()
    fc = store.facecam(name)
    face_note = ""
    if not fc or fc.get("flag"):
        worker.step(jid, "No usable facecam box: running auto facecam first...")
        try:
            msg = facecam_auto.auto_job(worker, jid, {"streamer": name, "source": "recording"})[1]
            face_note = msg
        except jobs.Fail as e:
            face_note = f"auto facecam: {e}"
        fc = store.facecam(name)
    pairs = facecam_auto.sample_times(files, FRAMES_N)
    frames = []
    for k, (f, t) in enumerate(pairs):
        worker.step(jid, f"Reading frame {k + 1} of {len(pairs)}...")
        img = facecam_auto._frame(f, t)
        if img is not None:
            frames.append(img)
    if len(frames) < 5:
        raise jobs.Fail("Could not read enough frames from the recordings.")
    content = store.streamer_content_type(name) if hasattr(store, "streamer_content_type") else "gaming"
    area, focus, det = analyse_frames(frames, fc if fc and not fc.get("flag") else None)
    old = get(name) or {}
    if content in ("irl", "talk"):
        lay, why_l = "face", f"content type '{content}': face-follow layout (no gameplay to show)"
    elif fc and not fc.get("flag"):
        lay, why_l = "split", "facecam box found: Split 40/60 (streamer on top 40%, gameplay below)"
    else:
        lay, why_l = "blur", "no facecam box: Blurred full-gameplay layout"
    prof = {"layout": lay, "layout_why": why_l, "game_area": area, "focus_x": old.get("focus_x_manual") or focus,
            "focus_auto": focus, "focus_x_manual": old.get("focus_x_manual"), "details": det,
            "facecam": {k: fc[k] for k in ("x", "y", "w", "h")} if fc else None, "facecam_note": face_note,
            "text_zones": "hook: on the divider (Split) / blurred band (Blurred); captions: lower-middle area above "
                          "the Shorts/TikTok buttons. Neither covers the facecam panel or the gameplay HUD band.",
            "source": [f.name for f in files], "frames": len(frames), "seconds": round(time.time() - t0, 1)}
    prof["preview_src"], prof["preview_t"] = str(files[0]), pairs[len(pairs) // 2][1]
    for f, t in pairs:                     # the preview frame comes from the newest recording
        if f == files[0]:
            prof["preview_t"] = t
            break
    save(name, prof, status="auto", flag=None)
    preview(name)
    return "done", (f"{name}: {why_l}. Game area: {det['borders']}. Focus {prof['focus_x']} ({det['focus_why']}). "
                    "Check the preview and press Confirm."), {}


def preview(name):
    """Before (source frame, game area green, facecam purple) and after (the real filter on that frame)."""
    import cv2
    import facecam_auto
    import layout
    p0 = get(name) or {}
    src_file, t = p0.get("preview_src"), p0.get("preview_t") or 30
    if not src_file or not Path(src_file).exists():
        return None
    frame = facecam_auto._frame(src_file, t)
    if frame is None:
        return None
    out_dir = store.DATA / "frames"
    out_dir.mkdir(parents=True, exist_ok=True)
    img = frame.copy()
    h, w = img.shape[:2]
    p = get(name) or {}
    ga = p.get("game_area")
    if ga:
        cv2.rectangle(img, (int(ga["x"] * w), int(ga["y"] * h)), (int((ga["x"] + ga["w"]) * w) - 1,
                      int((ga["y"] + ga["h"]) * h) - 1), (0, 220, 0), 3)
    fc = store.facecam(name)
    if fc:
        cv2.rectangle(img, (int(fc["x"] * w), int(fc["y"] * h)), (int((fc["x"] + fc["w"]) * w),
                      int((fc["y"] + fc["h"]) * h)), (230, 60, 200), 3)
    cv2.imwrite(str(out_dir / f"{name}_profile_before.jpg"), img)
    args, info = layout.for_streamer(name, "HOOK PREVIEW", None)
    fi = args.index("-filter_complex")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(src_file), "-filter_complex",
                    args[fi + 1], "-map", "[vout]", "-frames:v", "1", str(out_dir / f"{name}_profile_after.jpg")],
                   capture_output=True, creationflags=jobs.NO_WINDOW)
    return info


def quick_check(name, files):
    """After a new recording: re-measure the game area on 8 frames; flag the profile if it moved."""
    import facecam_auto
    p = get(name)
    if not p or p.get("status") == "flagged" or not files:
        return None
    pairs = facecam_auto.sample_times(files[:1], 8)
    frames = [x for x in (facecam_auto._frame(f, t) for f, t in pairs) if x is not None]
    if len(frames) < 5:
        return None
    fc = store.facecam(name)
    area, _, _ = analyse_frames(frames, fc if fc and not fc.get("flag") else None)
    a = area or {"x": 0, "y": 0, "w": 1, "h": 1}
    b = p.get("game_area") or {"x": 0, "y": 0, "w": 1, "h": 1}
    diff = max(abs(a["x"] - b["x"]), abs(a["y"] - b["y"]), abs(a["x"] + a["w"] - b["x"] - b["w"]),
               abs(a["y"] + a["h"] - b["y"] - b["h"]))
    if diff > CHANGE_TOL:
        flag = (f"{time.strftime('%Y-%m-%d %H:%M')}: the game area in {files[0].name} differs by {diff:.0%} of the "
                f"frame (new overlay or layout?). Detect again or confirm.")
        save(name, p, status="flagged", flag=flag)
        store.log_recovery("job", f"Layout profile FLAGGED: {flag}", name)
        return flag
    return None


def set_manual(name, d):
    p = get(name)
    if not p:
        raise store.Bad("Detect the profile first.")
    if "focus_x" in d:
        try:
            f = float(d["focus_x"])
        except (TypeError, ValueError):
            raise store.Bad("Focus must be a number between 0 and 1.")
        if not 0 <= f <= 1:
            raise store.Bad("Focus must be between 0 and 1.")
        p["focus_x"] = p["focus_x_manual"] = round(f, 2)
    if d.get("layout"):
        if d["layout"] not in ("split", "blur", "centre", "face"):
            raise store.Bad("Unknown layout.")
        p["layout"] = d["layout"]
        p["layout_why"] = "chosen by you"
    if d.get("clear_area"):
        p["game_area"] = None
    status = "confirmed" if d.get("confirm") else (p.get("status") if p.get("status") != "flagged" else "flagged")
    save(name, p, status=status, flag=None if d.get("confirm") else p.get("flag"))
    preview(name)
    return get(name)


def check_job(worker, jid, p):
    import facecam_auto
    name = p["streamer"]
    flag = quick_check(name, facecam_auto.recordings_of(name, 1))
    return "done", (f"{name}: layout profile FLAGGED. {flag}" if flag else f"{name}: layout profile still fits."), {}
