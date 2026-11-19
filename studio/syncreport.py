"""Audio/video + caption sync report for a finished captioned clip (free, local: ffprobe, whisper.cpp, OpenCV).

  1. streams   ffprobe start time + length of the video and audio (must both start at 0, < 0.03 s apart)
  2. speech    the final clip's audio is transcribed AGAIN with whisper (word times)
  3. burned    the caption band of the final video is read frame by frame: the moment each yellow (current) word
               lights up is found from the pixels, so this measures what a viewer really sees
  4. compare   burned word start (from the frames) vs the speech word start (from the new transcription), matched
               word by word; the biggest and the typical offset are reported. Captions must be within 0.15 s.
"""
import difflib
import json
import re
import subprocess
from pathlib import Path

import jobs

LIMIT = 0.15


def _norm(w):
    return re.sub(r"[^a-z0-9']", "", (w or "").lower().replace("’", "'"))


def transcribe(path, workdir, model=None, lang="en"):
    """Word times [{w, a, b, p}] of the clip's audio (whisper.cpp, same settings as the captions)."""
    import captions
    path, workdir = Path(path), Path(workdir)
    model = model or captions.MODELS.get(lang) or next(iter(captions.MODELS.values()))
    wav, base = workdir / f"{path.stem}_sync.wav", workdir / f"{path.stem}_sync"
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
                        "-c:a", "pcm_s16le", str(wav)], check=True, creationflags=jobs.NO_WINDOW)
        subprocess.run([str(captions.CLI), "-m", str(model), "-f", str(wav), "-l", lang, "-t", str(captions.THREADS),
                        "-ml", "1", "-sow", "-ojf", "-of", str(base), "-np"], check=True, capture_output=True,
                       creationflags=jobs.NO_WINDOW)
        return captions.read_words(base.with_suffix(".json"), 1e9)
    finally:
        wav.unlink(missing_ok=True)
        base.with_suffix(".json").unlink(missing_ok=True)


def highlight_times(path, y0=1270, h=260):
    """Times (s) when a new yellow word lights up in the caption band, read from the video frames."""
    import numpy as np
    W, H = 540, h // 2
    t0 = (jobs.stream_times(path).get("video") or (0.0, 0))[0]      # frame n is shown at t0 + n / fps
    cmd = ["ffmpeg", "-loglevel", "error", "-i", str(path), "-an", "-fps_mode", "passthrough", "-vf",
           f"crop=1080:{h}:0:{y0},scale={W}:{H}:flags=area,format=rgb24", "-f", "rawvideo", "-"]
    rate = _fps(path)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=jobs.NO_WINDOW)
    size = W * H * 3
    out, prev, n = [], None, 0
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            f = np.frombuffer(buf, dtype=np.uint8).reshape(H, W, 3).astype(np.int16)
            m = (f[:, :, 0] > 200) & (f[:, :, 1] > 160) & (f[:, :, 2] < 90)       # the yellow current word
            cnt = int(m.sum())
            cx = float(np.nonzero(m)[1].mean()) if cnt > 60 else None
            if cnt > 60 and (prev is None or prev[1] is None or abs(cx - prev[1]) > 20 or prev[0] < 30):
                out.append(round(t0 + n / rate, 3))
            prev = (cnt, cx)
            n += 1
    finally:
        p.kill()
        p.wait()
    return out


def _fps(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True, creationflags=jobs.NO_WINDOW)
    a, b = (r.stdout.strip() or "30/1").split("/")
    return float(a) / float(b or 1)


def report(final, burned_words, workdir, lang="en", model=None):
    """Full check of one captioned clip. burned_words = the words the captions were made from."""
    t = jobs.stream_times(final)
    st = {k: {"start": round(v[0], 3), "duration": round(v[1], 3)} for k, v in t.items()}
    start_ok = "audio" in t and "video" in t and abs(t["video"][0] - t["audio"][0]) < jobs.AV_START_TOL
    speech = transcribe(final, workdir, model, lang)
    lights = highlight_times(final)
    # match the new transcription to the burned words, word by word
    # pair each burned word with the SAME word in the new transcription, the nearest one within 1 s (a word-order
    # alignment can pair a common word like "there" with another "there" 14 s away when the two transcriptions
    # differ a little, e.g. after the audio was re-encoded at 96 kbit/s)
    pairs, used = [], set()
    for bw in burned_words:
        nb = _norm(bw["w"])
        if not nb:
            continue
        cands = [(abs(sw["a"] - bw["a"]), j) for j, sw in enumerate(speech)
                 if j not in used and _norm(sw["w"]) == nb and abs(sw["a"] - bw["a"]) <= 1.0]
        if cands:
            j = min(cands)[1]
            used.add(j)
            pairs.append((bw, speech[j]))
    offs, plan_offs, unseen, worst = [], [], 0, []
    for bw, sw in pairs:
        plan_offs.append(bw["a"] - sw["a"])                 # caption file time vs speech
        near = [x for x in lights if abs(x - bw["a"]) <= 0.5]
        if not near:
            unseen += 1
            continue
        seen = min(near, key=lambda x: abs(x - bw["a"]))
        offs.append(seen - sw["a"])                          # what is SEEN vs what is SAID
        worst.append((round(seen - sw["a"], 3), sw["w"], round(sw["a"], 2)))
    mx = max((abs(o) for o in offs), default=None)
    med = sorted(abs(o) for o in offs)[len(offs) // 2] if offs else None
    return {"file": Path(final).name, "streams": st, "start_ok": start_ok,
            "speech_words": len(speech), "burned_words": len(burned_words), "matched": len(pairs),
            "seen_on_frames": len(offs), "not_seen": unseen,
            "max_offset_s": round(mx, 3) if mx is not None else None,
            "median_offset_s": round(med, 3) if med is not None else None,
            "max_caption_file_offset_s": round(max((abs(o) for o in plan_offs), default=0), 3),
            "worst_words": sorted(worst, key=lambda x: -abs(x[0]))[:4],
            "within_limit": mx is not None and mx <= LIMIT and start_ok}


def audio_shift(a, b, seconds=30, rate=8000):
    """How many ms the audio of file b is shifted against file a (cross-correlation of the first 30 s)."""
    import numpy as np

    def pcm(f):
        r = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(f), "-t", str(seconds), "-vn", "-ac", "1", "-ar",
                            str(rate), "-f", "s16le", "-"], capture_output=True, creationflags=jobs.NO_WINDOW)
        return np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32)
    x, y = pcm(a), pcm(b)
    n = min(len(x), len(y))
    if n < rate:
        return None
    x, y = x[:n] - x[:n].mean(), y[:n] - y[:n].mean()
    size = 1 << (2 * n - 1).bit_length()
    c = np.fft.irfft(np.fft.rfft(y, size) * np.conj(np.fft.rfft(x, size)), size)
    lag = int(np.argmax(np.concatenate([c[-(n - 1):], c[:n]]))) - (n - 1)
    return round(lag / rate * 1000, 1)


def burned_words_of(cap_info, clip_path):
    """The words the captions were made from: the transcript saved next to the clip that was captioned."""
    src = Path(clip_path)
    for f in (src.with_suffix(".transcript.json"),):
        if f.exists():
            d = json.loads(f.read_text("utf-8"))
            return d.get("words") if isinstance(d, dict) else d
    return None
