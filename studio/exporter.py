"""Export panel: a NEW file in <clips folder>\\Exports with the chosen shape, size, frame rate, format and quality.
The clip itself is never changed. Runs as a normal heavy job (one at a time, below-normal priority, waits while the
PC is busy). Another shape than 9:16 = the whole clip fitted over a soft blurred fill (nothing is cut off)."""
import re
import time
from pathlib import Path

import jobs
import store

ASPECTS = {"9:16": (9, 16), "16:9": (16, 9), "1:1": (1, 1), "4:5": (4, 5)}
RES = {"1080": 1080, "720": 720, "480": 480}           # the SHORT side in pixels
FPS = {"source": None, "30": 30, "60": 60}
FORMATS = {"mp4": ("mp4", ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart"], ["-c:a", "aac", "-b:a", "160k"]),
           "webm": ("webm", ["-c:v", "libvpx-vp9", "-pix_fmt", "yuv420p", "-row-mt", "1", "-b:v", "0"], ["-c:a", "libopus", "-b:a", "128k"])}
QUALITY = {"best": {"crf": 18, "preset": "slow", "vp9": 28}, "balanced": {"crf": 21, "preset": "medium", "vp9": 33},
           "small": {"crf": 26, "preset": "fast", "vp9": 38}}


def size_for(aspect, res):
    a, b = ASPECTS[aspect]
    short = RES[res]
    w, h = (short, round(short * b / a)) if a <= b else (round(short * a / b), short)
    return w - w % 2, h - h % 2


def parse(d):
    out = {k: str(d.get(k) or dflt) for k, dflt in (("aspect", "9:16"), ("res", "1080"), ("fps", "source"),
                                                     ("format", "mp4"), ("quality", "balanced"))}
    for k, table in (("aspect", ASPECTS), ("res", RES), ("fps", FPS), ("format", FORMATS), ("quality", QUALITY)):
        if out[k] not in table:
            raise store.Bad(f"Unknown {k}: {out[k]}")
    return out


def export_job(worker, jid, p):
    import postpack
    c = store.clip(p["clip_id"])
    if not c:
        raise jobs.Fail("That clip is gone.")
    src = Path(postpack.best_file(c)["path"])
    if not src.exists():
        raise jobs.Fail("The clip's video file is missing.")
    w, h = size_for(p["aspect"], p["res"])
    fps = FPS[p["fps"]]
    ext, vargs, aargs = FORMATS[p["format"]]
    q = QUALITY[p["quality"]]
    if p["format"] == "mp4":
        vargs = vargs + ["-crf", str(q["crf"]), "-preset", q["preset"]]
    else:
        vargs = vargs + ["-crf", str(q["vp9"])]
    tail = (f",fps={fps}" if fps else "") + ",format=yuv420p"
    if p["aspect"] == "9:16":
        vf = ["-vf", f"scale={w}:{h}:flags=lanczos{tail}"]
    else:
        vf = ["-filter_complex", f"[0:v]split[a][b];[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                                 f"gblur=sigma=28,eq=brightness=-0.08[bg];[b]scale={w}:{h}:force_original_aspect_ratio=decrease:"
                                 f"flags=lanczos[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2{tail}[v]", "-map", "[v]", "-map", "0:a?"]
    folder = store.clips_dir() / "Exports"
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^\w\-]+", "_", src.stem)[:60]
    out = jobs.free_path(folder / f"{name}_{p['aspect'].replace(':', 'x')}_{min(w, h)}p.{ext}")
    dur = (jobs.ffprobe(src) or {}).get("duration") or c.get("duration") or 0
    store.update_job(jid, result={"duration": dur})
    t0 = time.time()
    code, lines = worker.run(jid, ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-i", src, *vf, *vargs, *aargs,
                                   "-progress", "pipe:1", "-nostats", "-loglevel", "error", out], step="Exporting: ")
    if code != 0 or not out.exists():
        out.unlink(missing_ok=True)
        raise jobs.Fail("The export did not finish: " + jobs.last_error(lines))
    mb = out.stat().st_size / 2**20
    return "done", f"Exported {out.name} ({w}x{h}, {mb:.1f} MB) in {time.time() - t0:.0f} s.", {
        "file": str(out), "name": out.name, "width": w, "height": h, "mb": round(mb, 1), "duration": dur}
