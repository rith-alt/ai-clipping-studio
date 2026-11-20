"""Automatic facecam box with OpenCV's YuNet face detector (free, local, CPU, ~230 KB model, MIT licence).

How (every decision gets a reason):
  1. Sample ~36 frames spread over the streamer's newest recordings (or 25 s of the live stream). Not every frame.
  2. YuNet finds faces in each frame (score >= 0.75).
  3. Faces are grouped by position. The group seen in the most frames wins; it must be in at least half of the
     frames that were read ("stable"), small (an inset, not a full-screen camera) and in a corner/edge area.
  4. The face box is grown to a camera rectangle (a webcam shows head and shoulders: about 3x the face width),
     snapped to the frame edge when it is close. The layout then fits it to the top panel without stretching.
  5. No stable face -> no box: the clip uses the Blurred layout and you are asked to draw the box by hand.
Check: on new recordings (at most every few hours per streamer) 8 frames are sampled again. If the face is no longer
inside the saved box, the box is FLAGGED and not used (Blurred layout) until you confirm or redraw it.
"""
import json
import os
import shutil
import statistics
import subprocess
import threading
import time
from pathlib import Path

import jobs
import store

import toolpaths  # noqa: E402
MODEL = toolpaths.yunet_model()           # setup tools folder first, else %USERPROFILE%\ClipStudio\models
MODEL_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
FRAMES = store.DATA / "frames"
SAMPLE_W, SAMPLE_H = 960, 540
SCORE = 0.75
MIN_SHARE = 0.5          # stable = the face is in at least half of the frames that were read
MAX_FACE_H = 0.35        # a face taller than this share of the frame is a full-screen camera, not an inset
EDGE = 0.30              # "corner or edge area": face centre within 30% of a frame edge
CHECK_EVERY_H = 6        # re-check a saved box on new recordings at most this often


def available():
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
    except ImportError:
        return False, "OpenCV is not installed (pip install opencv-python-headless numpy in .venv)."
    if not MODEL.exists():
        return False, f"YuNet model not found: {MODEL}"
    return True, ""


def _detector(w, h):
    """A fresh YuNet model for one run; it is let go as soon as the run returns (not kept in memory)."""
    import cv2
    import loadgate
    cv2.setNumThreads(loadgate.threads_now())     # fewer threads = less memory; same faces found
    return cv2.FaceDetectorYN.create(str(MODEL), "", (w, h), SCORE, 0.3, 50)


def _length(path):
    """Real length in seconds: from the .idx (clock times) if there is one, else ffprobe."""
    import live
    idx = Path(path).with_suffix(".idx")
    if idx.exists():
        _, walls, _ = live.read_idx(idx)
        if len(walls) >= 2:
            return walls[-1] - walls[0]
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=start_time,duration", "-of", "csv=p=0",
                            str(path)], capture_output=True, text=True, timeout=30, creationflags=jobs.NO_WINDOW)
        st, du = (float(v) for v in r.stdout.strip().split(",")[:2])
        return du - st if Path(path).suffix == ".mp4" and du > st > 0 else du
    except Exception:
        return 0


def _frame(path, t):
    """One frame at t seconds, as a numpy BGR array of SAMPLE_W x SAMPLE_H. None if it could not be read."""
    import numpy as np
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1", "-vf",
                            f"scale={SAMPLE_W}:{SAMPLE_H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                           capture_output=True, timeout=60, creationflags=jobs.NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None
    if len(r.stdout) != SAMPLE_W * SAMPLE_H * 3:
        return None
    return np.frombuffer(r.stdout, np.uint8).reshape(SAMPLE_H, SAMPLE_W, 3)


def recordings_of(name, n=3):
    folder = store.rec_dir() / name
    files = [f for f in folder.glob(f"{name}_*") if f.suffix in (".ts", ".mp4") and f.stat().st_size > 20_000_000] \
        if folder.is_dir() else []
    return sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)[:n]


def sample_times(files, total=36):
    """(file, time) pairs spread evenly over the files (skipping the first and last 10 s of each)."""
    lens = [(f, _length(f)) for f in files]
    lens = [(f, L) for f, L in lens if L > 30]
    if not lens:
        return []
    out = []
    per = max(4, total // len(lens))
    for f, L in lens:
        for k in range(per):
            out.append((f, 10 + (L - 20) * (k + 0.5) / per))
    return out[:total]


EDGE_W, EDGE_H = 480, 270
_last_edges = {}


def detect(pairs, step=None):
    """Run YuNet on the sampled frames. Returns (faces per frame, frames read, one sample frame with a face).
    Also keeps small grey copies so the borders that never move (camera frame, overlays) can be found."""
    import cv2
    import numpy as np
    det = _detector(SAMPLE_W, SAMPLE_H)
    per, read, sample = [], 0, None
    edges = []
    for k, (f, t) in enumerate(pairs):
        if step:
            step(f"Looking for faces: frame {k + 1} of {len(pairs)}...")
        img = _frame(f, t)
        if img is None:
            continue
        read += 1
        g = cv2.cvtColor(cv2.resize(img, (EDGE_W, EDGE_H), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        edges.append((np.abs(cv2.Sobel(g, cv2.CV_16S, 1, 0)).astype(np.uint16),
                      np.abs(cv2.Sobel(g, cv2.CV_16S, 0, 1)).astype(np.uint16)))
        _, faces = det.detect(img)
        found = []
        for row in (faces if faces is not None else []):
            x, y, w, h, score = float(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[-1])
            found.append({"x": x / SAMPLE_W, "y": y / SAMPLE_H, "w": w / SAMPLE_W, "h": h / SAMPLE_H, "score": score})
        per.append(found)
        if found and sample is None:
            sample = img.copy()
    if len(edges) >= 5:
        # median over time: moving gameplay averages out, still borders (camera frame, overlays) stay strong
        _last_edges["v"] = np.median(np.stack([e[0] for e in edges]), axis=0)
        _last_edges["h"] = np.median(np.stack([e[1] for e in edges]), axis=0)
    else:
        _last_edges.clear()
    return per, read, sample


def _line(profile, lo, hi, prefer):
    """Strongest still line in profile[lo:hi] (indices); None unless clearly stronger than its surroundings."""
    import numpy as np
    lo, hi = max(1, int(lo)), min(len(profile) - 1, int(hi))
    if hi - lo < 3:
        return None
    seg = profile[lo:hi]
    base = float(np.median(profile)) + 1.0
    i = int(np.argmax(seg))
    if seg[i] < 4.0 * base or seg[i] < 25:
        return None
    # several strong lines: take the one nearest the face (the inner camera border, not a far-away HUD line)
    strong = [k for k in range(len(seg)) if seg[k] >= 0.6 * seg[i]]
    k = max(strong) if prefer == "near_high" else min(strong)
    return lo + k


def refine(box, face):
    """Move each side of the estimated box to a still straight line near it, if one is clearly there.
    Returns (box, list of sides that came from a detected line)."""
    if not _last_edges:
        return box, []
    v, h = _last_edges["v"], _last_edges["h"]
    W, H = EDGE_W, EDGE_H
    fx0, fx1 = face["x"] * W, (face["x"] + face["w"]) * W
    fy0, fy1 = face["y"] * H, (face["y"] + face["h"]) * H
    fw, fh = fx1 - fx0, fy1 - fy0
    rows = slice(int(max(0, fy0 - fh)), int(min(H, fy1 + fh)))
    cols = slice(int(max(0, fx0 - fw)), int(min(W, fx1 + fw)))
    colp = v[rows, :].mean(axis=0)       # vertical lines
    rowp = h[:, cols].mean(axis=1)       # horizontal lines
    x0, y0, x1, y1 = box["x"] * W, box["y"] * H, (box["x"] + box["w"]) * W, (box["y"] + box["h"]) * H
    used = []
    left = _line(colp, fx0 - 4 * fw, fx0 - 0.4 * fw, "near_high")
    right = _line(colp, fx1 + 0.4 * fw, fx1 + 4 * fw, "near_low")
    top = _line(rowp, fy0 - 3 * fh, fy0 - 0.3 * fh, "near_high")
    bottom = _line(rowp, fy1 + 0.6 * fh, fy1 + 4 * fh, "near_low")
    if left is not None:
        x0, used = left, used + ["left"]
    if right is not None:
        x1, used = right, used + ["right"]
    if top is not None:
        y0, used = top, used + ["top"]
    if bottom is not None:
        y1, used = bottom, used + ["bottom"]
    if x1 - x0 < 1.5 * fw or y1 - y0 < 1.5 * fh:      # nonsense: keep the estimate
        return box, []
    # plausibility: a webcam inset is landscape-ish (0.9-2.4 wide per 1 tall, in pixels) and about the size the face
    # suggests (0.4-2.5x the estimate). Otherwise the "lines" were HUD/overlay edges: keep the estimate.
    est_area = box["w"] * W * box["h"] * H
    aspect = (x1 - x0) / max(1e-6, y1 - y0)          # the sample image is 16:9 like the video, so this is pixels
    if not (0.9 <= aspect <= 2.4 and 0.4 <= (x1 - x0) * (y1 - y0) / est_area <= 2.5):
        return box, []
    return {"x": round(x0 / W, 4), "y": round(y0 / H, 4), "w": round((x1 - x0) / W, 4),
            "h": round((y1 - y0) / H, 4)}, used


def stable_face(per, read):
    """The face position seen in the most frames, with the numbers that justify it."""
    groups = []                                   # each: list of (frame index, face)
    for i, faces in enumerate(per):
        for fc in faces:
            cx, cy = fc["x"] + fc["w"] / 2, fc["y"] + fc["h"] / 2
            for g in groups:
                gx = statistics.median(f["x"] + f["w"] / 2 for _, f in g)
                gy = statistics.median(f["y"] + f["h"] / 2 for _, f in g)
                if abs(gx - cx) < 0.05 and abs(gy - cy) < 0.07:
                    g.append((i, fc))
                    break
            else:
                groups.append([(i, fc)])
    if not groups:
        return None
    best = max(groups, key=lambda g: len({i for i, _ in g}))
    frames = len({i for i, _ in best})
    med = {k: statistics.median(f[k] for _, f in best) for k in ("x", "y", "w", "h")}
    cxs = [f["x"] + f["w"] / 2 for _, f in best]
    cys = [f["y"] + f["h"] / 2 for _, f in best]
    spread = max(statistics.pstdev(cxs), statistics.pstdev(cys))
    return {"face": med, "frames": frames, "read": read, "share": frames / max(1, read), "spread": spread,
            "score": statistics.median(f["score"] for _, f in best), "groups": len(groups)}


def camera_box(face):
    """Estimate a webcam rectangle (head and shoulders) around a face, snapped to nearby frame edges.
    Webcam insets are usually landscape, so the width is at least the 4:3 width for that height."""
    fw, fh = face["w"], face["h"]
    cx, cy = face["x"] + fw / 2, face["y"] + fh / 2
    h = min(1.0, fh * 2.6)
    w = min(1.0, max(fw * 3.0, h * 0.75))      # 0.75 in frame units = 4:3 in pixels on a 16:9 frame
    x = cx - w / 2
    y = cy - h * 0.45                          # face a little above the middle of the camera
    x, y = max(0.0, min(x, 1 - w)), max(0.0, min(y, 1 - h))
    snap = 0.04
    if x < snap:
        x = 0.0
    if 1 - (x + w) < snap:
        x = 1 - w
    if y < snap:
        y = 0.0
    if 1 - (y + h) < snap:
        y = 1 - h
    return {"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)}


def decide(st):
    """(box or None, reason) from the stable-face numbers."""
    if not st:
        return None, "No face found in any sampled frame (camera off, hidden, or no facecam)."
    f = st["face"]
    cx, cy = f["x"] + f["w"] / 2, f["y"] + f["h"] / 2
    nums = (f"face in {st['frames']} of {st['read']} frames ({st['share']:.0%}), position spread {st['spread']:.3f}, "
            f"face height {f['h']:.0%} of the frame, centre at ({cx:.2f}, {cy:.2f})")
    if st["share"] < MIN_SHARE:
        return None, f"No STABLE face: {nums}. Needs at least {MIN_SHARE:.0%} of frames."
    if f["h"] > MAX_FACE_H:
        return None, f"The camera fills the screen (not an inset): {nums}. A Split layout is not needed."
    near_edge = min(cx, 1 - cx) < EDGE or min(cy, 1 - cy) < EDGE
    if not near_edge:
        return None, f"The face is in the middle of the picture, not in a corner or edge inset: {nums}."
    est = camera_box(f)
    box, sides = refine(est, f)
    how = (f"camera borders found as still lines on the {', '.join(sides)} side(s); other sides estimated from the face size"
           if sides else "camera rectangle estimated from the face size (no clear still border found)")
    return box, f"Stable face in a corner/edge area: {nums}. Box: {how}."


def draw(img, box, face, path, label):
    """Save the frame with the camera box (purple) and the face (green) drawn on it."""
    from PIL import Image, ImageDraw
    im = Image.fromarray(img[:, :, ::-1])
    d = ImageDraw.Draw(im)
    W, H = im.size
    if box:
        d.rectangle([box["x"] * W, box["y"] * H, (box["x"] + box["w"]) * W, (box["y"] + box["h"]) * H],
                    outline=(139, 92, 246), width=4)
    if face:
        d.rectangle([face["x"] * W, face["y"] * H, (face["x"] + face["w"]) * W, (face["y"] + face["h"]) * H],
                    outline=(34, 197, 94), width=2)
    d.rectangle([0, 0, W, 22], fill=(0, 0, 0))
    d.text((6, 4), label[:150], fill=(255, 255, 255))
    im.save(path, quality=88)


def _grab_live(worker, jid, name, out):
    exe = shutil.which("streamlink")
    if not exe:
        raise jobs.Fail("streamlink not found.")
    t = threading.Timer(60, lambda: worker.proc and jobs.kill_tree(worker.proc.pid))
    t.daemon = True
    t.start()
    try:
        worker.run(jid, [exe, "--hls-duration", "00:00:25", "--force", "-o", out, f"twitch.tv/{name}",
                         "720p,720p60,480p,best"], step="Recording 25 s of the live stream: ")
    finally:
        t.cancel()
    if not Path(out).exists() or Path(out).stat().st_size < 500_000:
        raise jobs.Fail("Could not get 25 s of the live stream (offline? ad break?).")


# ===================== jobs =====================
def auto_job(worker, jid, p):
    name = p["streamer"]
    ok, why = available()
    if not ok:
        raise jobs.Fail(why)
    if not store.has_permission(name):
        raise jobs.Fail(f"Permission for {name} is not confirmed.")
    FRAMES.mkdir(parents=True, exist_ok=True)
    piece = None
    t0 = time.time()
    if p.get("source") == "live":
        piece = FRAMES / f"piece_auto_{name}.ts"
        piece.unlink(missing_ok=True)
        _grab_live(worker, jid, name, piece)
        L = _length(piece)
        pairs = [(piece, 1 + (L - 2) * (k + 0.5) / 12) for k in range(12)]
        src_desc = "25 s of the live stream (12 frames)"
    else:
        files = recordings_of(name)
        if not files:
            raise jobs.Fail(f"No recordings of {name} on this PC yet. Try 'Live stream now' when they are live, "
                            "or draw the box by hand.")
        pairs = sample_times(files)
        src_desc = f"{len(pairs)} frames from {len(files)} recording(s): " + ", ".join(f.name for f in files)
    try:
        per, read, sample = detect(pairs, lambda s: worker.step(jid, s))
        st = stable_face(per, read)
        box, reason = decide(st)
        src_w, src_h = _video_size(pairs[0][0]) if pairs else (1920, 1080)
        report = {"when": time.time(), "source": src_desc, "frames_read": read, "result": "box" if box else "none",
                  "reason": reason, "seconds": round(time.time() - t0, 1),
                  "face": st["face"] if st else None, "score": round(st["score"], 2) if st else None}
        img = sample if sample is not None else (_frame(*pairs[len(pairs) // 2]) if pairs else None)
        if img is not None:
            label = f"{name}: " + ("AUTO BOX (purple), face (green)" if box else "NO BOX: draw it by hand")
            draw(img, box, st["face"] if st else None, FRAMES / f"{name}_auto.jpg", label)
            # the box editor opens this frame, so you can confirm or adjust the box straight away
            from PIL import Image
            Image.fromarray(img[:, :, ::-1]).save(FRAMES / f"{name}.jpg", quality=90)
        store.set_facecam_auto(name, report)
        if box:
            store.save_facecam(name, {**box, "keep_shape": True, "src_w": src_w, "src_h": src_h,
                                      "source": f"auto (YuNet): {reason}"[:200]})
            store.set_facecam_auto(name, report)
            return "done", f"{name}: facecam box found automatically. {reason} Check it in the box editor.", {}
        return "done", f"{name}: no box. {reason} Clips use the Blurred layout until you draw the box by hand.", {}
    finally:
        if piece:
            piece.unlink(missing_ok=True)


def check_job(worker, jid, p):
    """Is the face still inside the saved box? Flag it (and stop using it) if not."""
    name = p["streamer"]
    fc = store.facecam(name)
    ok, why = available()
    if not fc or not ok:
        return "done", "Nothing to check." if fc is None else why, {}
    files = recordings_of(name, 1)
    if not files:
        return "done", "No recording to check.", {}
    pairs = sample_times(files, 8)
    per, read, _ = detect(pairs, lambda s: worker.step(jid, s))
    with_face = [faces for faces in per if faces]
    inside = sum(1 for faces in with_face if any(
        fc["x"] <= f["x"] + f["w"] / 2 <= fc["x"] + fc["w"] and fc["y"] <= f["y"] + f["h"] / 2 <= fc["y"] + fc["h"]
        for f in faces))
    when = time.strftime("%Y-%m-%d %H:%M")
    if read and not with_face:
        flag = f"{when}: no face found in {read} frames of {files[0].name}: camera hidden or off?"
    elif with_face and inside < 0.5 * len(with_face):
        flag = (f"{when}: the face was inside the saved box in only {inside} of {len(with_face)} frames with a face "
                f"({files[0].name}): the camera may have moved.")
    else:
        flag = None
    store.set_facecam_flag(name, flag, checked=time.time())
    try:
        import layoutprof
        pflag = layoutprof.quick_check(name, files)   # did the game area / overlay change too?
    except Exception as e:
        pflag = None
        print(f"[layout] profile check failed: {e}")
    if pflag and not flag:
        return "done", f"{name}: facecam fine, but the layout profile is FLAGGED. {pflag}", {}
    if flag:
        store.log_recovery("job", f"Facecam box FLAGGED (not used until you confirm): {flag}", name)
        return "done", f"{name}: FLAGGED. {flag}", {}
    return "done", f"{name}: box still fits (face inside in {inside} of {len(with_face)} frames).", {}


def maybe_check(worker, name):
    """Called when a recording part is finished: queue a check at most every CHECK_EVERY_H hours."""
    fc = store.facecam(name)
    if not fc or fc.get("flag") or not available()[0]:
        try:                                         # no box: still check the layout profile now and then
            import layoutprof
            p = layoutprof.get(name)
            if p and p.get("status") != "flagged" and time.time() - (p.get("checked") or 0) > CHECK_EVERY_H * 3600:
                layoutprof.save(name, {**p, "checked": time.time()}, status=p.get("status"), flag=p.get("flag"))
                worker.submit("layout_check", f"Check layout profile: {name}", {"streamer": name}, prio=jobs.LOW)
        except Exception:
            pass
        return
    if time.time() - (fc.get("checked") or 0) < CHECK_EVERY_H * 3600:
        return
    store.set_facecam_flag(name, None, checked=time.time())
    worker.submit("facecam_check", f"Check facecam box: {name}", {"streamer": name}, prio=jobs.LOW)


def _video_size(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=20,
                           creationflags=jobs.NO_WINDOW)
        w, h = r.stdout.strip().split(",")[:2]
        return int(w), int(h)
    except Exception:
        return 1920, 1080


def box_has_face(source, box, start=0.0, dur=30.0):
    """Per clip: is there a face inside the saved box in this exact moment? Looks at 3 frames.
    Returns (True/False/None, reason). None = could not check (OpenCV missing or frames unreadable)."""
    if not available()[0]:
        return None, "not checked (OpenCV not available)"
    pairs = [(source, start + dur * k) for k in (0.2, 0.5, 0.8)]
    per, read, _ = detect(pairs)
    _last_edges.clear()
    if not read:
        return None, "not checked (frames could not be read)"
    inside = sum(1 for faces in per if any(
        box["x"] <= f["x"] + f["w"] / 2 <= box["x"] + box["w"] and box["y"] <= f["y"] + f["h"] / 2 <= box["y"] + box["h"]
        for f in faces))
    if inside == 0:
        return False, f"no face inside the facecam box in {read} frames of this moment (camera hidden, off or moved)"
    return True, f"face inside the facecam box in {inside} of {read} frames of this moment"
