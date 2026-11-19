"""Grab one frame for drawing a streamer's facecam box. Runs as a job in the one-at-a-time queue.

Sources: the streamer's newest recording on disk, their live stream right now (5 s with Streamlink),
or a past VOD at a chosen time (5 s with Streamlink). The frame is saved as studio_data/frames/<name>.jpg.
"""
import shutil
import subprocess
import threading
from pathlib import Path

import jobs
import store

FRAMES = store.DATA / "frames"
QUALITY = "720p,720p60,480p,best"        # small is enough for drawing a box; the shape is the same


def frame_path(name):
    return FRAMES / f"{name}.jpg"


def image_size(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=20,
                           creationflags=jobs.NO_WINDOW)
        w, h = r.stdout.strip().split(",")[:2]
        return int(w), int(h)
    except Exception:
        return None, None


def newest_recording(name):
    folder = store.rec_dir() / name
    files = [f for f in folder.glob(f"{name}_*") if f.suffix in (".ts", ".mp4")] if folder.is_dir() else []
    files = [f for f in files if f.stat().st_size > 2_000_000]
    return max(files, key=lambda f: f.stat().st_mtime) if files else None


def _watchdog(worker, seconds):
    """Stop a Streamlink download that hangs (e.g. during an ad break)."""
    def kill():
        if worker.proc:
            jobs.kill_tree(worker.proc.pid)
    t = threading.Timer(seconds, kill)
    t.daemon = True
    t.start()
    return t


def frame_job(worker, jid, p):
    name, src = p["streamer"], p["source"]
    if not store.has_permission(name):
        raise jobs.Fail(f"Permission for {name} is not confirmed.")
    FRAMES.mkdir(parents=True, exist_ok=True)
    out = frame_path(name)
    tmp_jpg = FRAMES / f"{name}.new.jpg"
    piece = FRAMES / f"piece_{name}.ts"
    tmp_jpg.unlink(missing_ok=True)
    piece.unlink(missing_ok=True)
    label = ""
    try:
        if src == "recording":
            f = newest_recording(name)
            if not f:
                raise jobs.Fail(f"No recording of {name} found in {store.rec_dir()}. Use 'Live now' or a past VOD.")
            worker.step(jid, f"Taking a frame from {f.name}...")
            code, lines = worker.run(jid, ["ffmpeg", "-y", "-loglevel", "error", "-sseof", "-8", "-i", f,
                                           "-frames:v", "1", "-q:v", "3", tmp_jpg], step="Frame: ")
            if code != 0 or not tmp_jpg.exists():      # e.g. file just started: try from the start
                code, lines = worker.run(jid, ["ffmpeg", "-y", "-loglevel", "error", "-ss", "3", "-i", f,
                                               "-frames:v", "1", "-q:v", "3", tmp_jpg], step="Frame: ")
            label = f"recording {f.name}"
        else:
            sl = shutil.which("streamlink")
            if not sl:
                raise jobs.Fail("streamlink was not found.")
            if src == "vod":
                vod, t = p["vod"], int(p["t"])
                worker._check_owner(jid, vod, name)
                url = f"https://www.twitch.tv/videos/{vod}"
                extra = ["--hls-start-offset", jobs.hms(t)]
                label = f"VOD {vod} at {jobs.hms(t)}"
            else:
                url, extra, label = f"https://www.twitch.tv/{name}", [], "live stream"
            worker.step(jid, f"Getting 5 seconds of the {label}...")
            dog = _watchdog(worker, 90)
            try:
                code, lines = worker.run(jid, [sl, *extra, "--hls-duration", "00:00:05", "-o", piece,
                                               url, QUALITY], step="Streamlink: ")
            finally:
                dog.cancel()
            if not piece.exists() or piece.stat().st_size < 50_000:
                hint = "Is the streamer live right now?" if src == "live" else "Check the VOD link and time."
                raise jobs.Fail(f"Could not get video from Twitch. {hint} " + jobs.last_error(lines))
            code, lines = worker.run(jid, ["ffmpeg", "-y", "-loglevel", "error", "-ss", "2", "-i", piece,
                                           "-frames:v", "1", "-q:v", "3", tmp_jpg], step="Frame: ")
        if not tmp_jpg.exists():
            raise jobs.Fail("Could not take a frame from the video. " + jobs.last_error(lines))
        tmp_jpg.replace(out)
    finally:
        piece.unlink(missing_ok=True)
        tmp_jpg.unlink(missing_ok=True)
    w, h = image_size(out)
    return "done", f"Frame ready from the {label}. Now draw the box around the facecam.", \
        {"frame": True, "source": label, "width": w, "height": h}
