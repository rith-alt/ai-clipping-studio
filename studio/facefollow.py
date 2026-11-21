"""Face-follow layout for talking / vlog / podcast creators (Stage 5F-4). No gameplay: a 9:16 crop that follows the
main face smoothly (YuNet, already installed). Two people visible most of the time -> stacked (one face per half).
No face found -> the Blurred layout, with the reason. Never stretched (crop keeps 9:16, then scales evenly).
"""
import subprocess

import jobs
import layout
import store

FPS = 2                      # face samples per second
SMOOTH = 5                   # moving average over this many samples (~2.5 s): no jitter
MAX_POINTS = 60              # crop path points in the ffmpeg expression
SW, SH = 640, 360            # sample size


def sample_faces(source, start, dur):
    """[(t, [faces])] with faces as (cx, cy, w, h, score) in 0..1, read as a raw stream (no files)."""
    import numpy as np
    import facecam_auto
    det = facecam_auto._detector(SW, SH)
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-i", str(source), "-t", f"{dur:.2f}", "-vf",
           f"fps={FPS},scale={SW}:{SH}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=jobs.NO_WINDOW)
    out, k, size = [], 0, SW * SH * 3
    while True:
        buf = p.stdout.read(size)
        if len(buf) < size:
            break
        img = np.frombuffer(buf, np.uint8).reshape(SH, SW, 3)
        _, faces = det.detect(img)
        fs = []
        for r in (faces if faces is not None else []):
            x, y, w, h, sc = float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[-1])
            if sc >= 0.7:
                fs.append(((x + w / 2) / SW, (y + h / 2) / SH, w / SW, h / SH, sc))
        fs.sort(key=lambda f: -f[2] * f[3])          # biggest face first = main face
        out.append((k / FPS, fs))
        k += 1
    p.wait()
    return out


def _smooth(vals):
    out = []
    for i in range(len(vals)):
        win = [v for v in vals[max(0, i - SMOOTH // 2):i + SMOOTH // 2 + 1] if v is not None]
        out.append(sum(win) / len(win) if win else None)
    # fill gaps (no face for a moment): hold the last known position
    last = next((v for v in out if v is not None), 0.5)
    for i, v in enumerate(out):
        if v is None:
            out[i] = last
        else:
            last = v
    return out


def _path_expr(times, xs):
    """Piecewise-linear crop x (0..1 of the free width) as an ffmpeg expression of t."""
    if len(times) > MAX_POINTS:
        step = len(times) / MAX_POINTS
        idx = [int(i * step) for i in range(MAX_POINTS)] + [len(times) - 1]
        times, xs = [times[i] for i in idx], [xs[i] for i in idx]
    expr = f"{xs[-1]:.3f}"
    for i in range(len(times) - 2, -1, -1):
        t0, t1, a, b = times[i], times[i + 1], xs[i], xs[i + 1]
        if t1 <= t0:
            continue
        expr = f"if(lt(t,{t1:.2f}),{a:.3f}+({b - a:.3f})*(t-{t0:.2f})/{t1 - t0:.2f},{expr})"
    return expr


def plan(samples):
    """Decide single / stacked / none. Returns dict with x paths (0..1 centre of the crop) and the reason."""
    n = len(samples)
    with1 = [s for s in samples if s[1]]
    if n == 0 or len(with1) < 0.3 * n:
        return {"mode": "none", "why": f"a face was found in only {len(with1)} of {n} samples"}
    two = [s for s in samples if len(s[1]) >= 2 and abs(s[1][0][0] - s[1][1][0]) > 0.25]
    times = [t for t, _ in samples]
    if len(two) >= 0.6 * n:
        left = [min(f[1][0][0], f[1][1][0]) if len(f[1]) >= 2 else None for f in samples]
        right = [max(f[1][0][0], f[1][1][0]) if len(f[1]) >= 2 else None for f in samples]
        return {"mode": "stacked", "times": times, "x1": _smooth(left), "x2": _smooth(right),
                "why": f"two people visible in {len(two)} of {n} samples: stacked (left person top, right person bottom)"}
    main = [f[1][0][0] if f[1] else None for f in samples]
    return {"mode": "single", "times": times, "x": _smooth(main),
            "why": f"main face in {len(with1)} of {n} samples: the 9:16 crop follows it smoothly"}


def for_streamer(name, hook, style=None, source=None, start=0.0, dur=30.0, prof=None):
    cfg = layout.layout_settings_now()
    loud = layout.measure_loudness(source, start, dur) if source else None
    pl = {"mode": "none", "why": "no source to look at"}
    if source:
        try:
            pl = plan(sample_faces(source, start, dur))
        except Exception as e:
            pl = {"mode": "none", "why": f"face detection failed: {e}"}
    if pl["mode"] == "none":
        args, info = layout.ffmpeg_args({**cfg, "layout": "blur"}, None, hook, style, loud,
                                        {k: v for k, v in (prof or {}).items() if k != "layout"})
        info["face_follow"] = {"used": False, "why": pl["why"] + ": Blurred layout used"}
        return args, info
    W, H = layout.W, layout.H

    def crop(src, out, xe, w_ratio, h_out):
        # crop width for the panel shape from the full height, centred on the face path, kept inside the frame
        cw = f"min(iw,ih*{W}/{h_out})"
        return (f"[{src}]crop=w='{cw}':h=ih:x='max(0,min(iw-{cw},({xe})*iw-{cw}/2))':y=0,"
                f"scale={W}:{h_out},setsar=1[{out}]")
    if pl["mode"] == "single":
        parts = [crop("0:v", "base", _path_expr(pl["times"], pl["x"]), 9 / 16, H)]
    else:
        half = H // 2
        parts = ["[0:v]split=2[fa][fb]",
                 crop("fa", "top", _path_expr(pl["times"], pl["x1"]), None, half),
                 crop("fb", "bot", _path_expr(pl["times"], pl["x2"]), None, half),
                 "[top][bot]vstack=inputs=2[base]"]
    safe = layout.hook_text(hook)
    info = {"requested": "face", "used": "face", "size": f"{W}x{H}", "note": "",
            "face_follow": {"used": True, "mode": pl["mode"], "why": pl["why"], "samples_per_s": FPS,
                            "smoothing_s": SMOOTH / FPS}}
    if safe:
        hf, why = layout.hook_filter(safe, "centre", cfg, style)
        parts.append(f"[base]{hf}[vout]")
        info["hook_on_screen"] = {"text": safe, "seconds": 3, "placement": why + " (face-follow: top safe margin)",
                                  **({"pos": layout.hook_pos_of(style)} if layout.hook_pos_of(style) else {})}
    else:
        parts.append("[base]null[vout]")
    args = ["-filter_complex", ";".join(parts), "-map", "[vout]", "-map", "0:a:0?", "-map_chapters", "-1",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-threads", str(store.get_setting("ffmpeg_threads", 4)),
            *layout.loudness_args(info, loud), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
    return args, info
