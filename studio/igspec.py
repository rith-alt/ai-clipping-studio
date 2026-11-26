"""Instagram Reels upload copy (2026-11-26). Checks a video against Meta's Reels specs and makes a clean upload copy.

Meta's Reels specs (developers.facebook.com, ig-user/media "Reel Specifications", API v27.0, read 2026-11-26):
MOV/MP4, no edit lists, moov atom at the front; H.264 or HEVC, progressive, closed GOP, 4:2:0; 23-60 FPS; at most
1920 px wide; AAC, 48 kHz max, mono/stereo; video 25 Mbps max; 3 s - 15 min; 300 MB max.

prepare() ALWAYS re-packs the file without re-encoding the picture (-c copy, +faststart, no edit list): no quality
loss. Only the sound is re-made (AAC 48 kHz stereo) when it is not AAC, above 48 kHz or more than 2 channels.
A picture that breaks the specs is NOT re-encoded here (posting is a light job): it fails with a plain reason."""
import json
import os
import struct
import subprocess
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_BYTES = 300 * 1024 * 1024


class SpecError(Exception):
    """A plain-words reason why this video cannot go to Instagram as it is."""


def top_atoms(path, limit=16):
    """The top-level boxes of an MP4 in order, e.g. ['ftyp', 'moov', 'mdat'] (faststart = moov before mdat)."""
    out, pos, total = [], 0, os.path.getsize(path)
    with open(path, "rb") as f:
        while pos < total and len(out) < limit:
            f.seek(pos)
            h = f.read(16)
            if len(h) < 8:
                break
            size, typ = struct.unpack(">I4s", h[:8])
            if size == 1 and len(h) >= 16:
                size = struct.unpack(">Q", h[8:16])[0]
            elif size == 0:
                size = total - pos
            if size < 8:
                break
            out.append(typ.decode("latin1"))
            pos += size
    return out


def has_edit_list(path):
    """True when the moov box contains an edit list (elst)."""
    total = os.path.getsize(path)
    pos = 0
    with open(path, "rb") as f:
        while pos < total:
            f.seek(pos)
            h = f.read(16)
            if len(h) < 8:
                return False
            size, typ = struct.unpack(">I4s", h[:8])
            if size == 1:
                size = struct.unpack(">Q", h[8:16])[0]
            elif size == 0:
                size = total - pos
            if typ == b"moov":
                f.seek(pos)
                return b"elst" in f.read(min(size, 64 * 1024 * 1024))
            if size < 8:
                return False
            pos += size
    return False


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=index,codec_type,codec_name,pix_fmt,width,height,avg_frame_rate,r_frame_rate,"
                        "sample_rate,channels,field_order:format=duration,format_name", "-of", "json", str(path)],
                       capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
    try:
        d = json.loads(r.stdout or "{}")
    except ValueError:
        d = {}
    if not d.get("streams"):
        raise SpecError("The video file could not be read (it may be damaged or still being written).")
    return d


def _fps(s):
    for k in ("avg_frame_rate", "r_frame_rate"):
        try:
            a, b = str(s.get(k) or "0/0").split("/")
            if float(b):
                return float(a) / float(b)
        except ValueError:
            pass
    return 0.0


def check(path):
    """{"problems": [plain words], "fixable_audio": bool, "faststart": bool, "edit_list": bool, "info": {...}}.
    problems = things this module cannot fix without re-encoding the picture."""
    p = Path(path)
    if not p.exists():
        raise SpecError("The video file is missing.")
    d = probe(p)
    v = next((s for s in d["streams"] if s.get("codec_type") == "video"), None)
    a = next((s for s in d["streams"] if s.get("codec_type") == "audio"), None)
    dur = float((d.get("format") or {}).get("duration") or 0)
    size = p.stat().st_size
    problems = []
    if v is None:
        problems.append("the file has no picture")
    else:
        if v.get("codec_name") not in ("h264", "hevc"):
            problems.append(f"the picture is {v.get('codec_name')} (Instagram needs H.264 or HEVC)")
        if v.get("pix_fmt") not in ("yuv420p", "yuvj420p", "yuv420p10le"):
            problems.append(f"the colour format is {v.get('pix_fmt')} (Instagram needs 4:2:0)")
        if str(v.get("field_order") or "progressive") not in ("progressive", "unknown"):
            problems.append("the picture is interlaced (Instagram needs progressive)")
        fps = _fps(v)
        if not 23 <= round(fps, 2) <= 60.01:
            problems.append(f"the frame rate is {fps:.1f} FPS (Instagram allows 23-60)")
        if int(v.get("width") or 0) > 1920:
            problems.append(f"the picture is {v.get('width')} px wide (Instagram allows 1920 at most)")
    if dur and dur < 3:
        problems.append(f"the clip is {dur:.1f} s long (Instagram needs at least 3 s)")
    if dur > 15 * 60:
        problems.append("the clip is longer than 15 minutes (Instagram's limit)")
    if size > MAX_BYTES:
        problems.append(f"the file is {size / 1e6:.0f} MB (Instagram allows 300 MB)")
    fix_audio = bool(a) and (a.get("codec_name") != "aac" or int(a.get("sample_rate") or 0) > 48000
                             or int(a.get("channels") or 0) > 2)
    atoms = top_atoms(p)
    fast = "moov" in atoms and ("mdat" not in atoms or atoms.index("moov") < atoms.index("mdat"))
    info = {"video": v and {k: v.get(k) for k in ("codec_name", "pix_fmt", "width", "height")},
            "fps": round(_fps(v), 3) if v else None,
            "audio": a and {k: a.get(k) for k in ("codec_name", "sample_rate", "channels")},
            "duration": round(dur, 2), "bytes": size, "atoms": atoms}
    return {"problems": problems, "fixable_audio": fix_audio, "faststart": fast, "edit_list": has_edit_list(p),
            "info": info}


def prepare(path, out_dir):
    """A clean upload copy in out_dir: same picture (no re-encode), moov at the front, no edit lists, AAC 48 kHz.
    Returns (copy_path, report). Raises SpecError with plain words when the picture itself breaks the specs."""
    c = check(path)
    if c["problems"]:
        raise SpecError("This video does not meet Instagram's Reels rules: " + "; ".join(c["problems"]) +
                        ". Nothing was sent. Re-make the clip (or its upload copy) and try again.")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / (Path(path).stem[:80] + "_ig.mp4")
    audio = (["-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "128k"] if c["fixable_audio"] else ["-c:a", "copy"])
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy",
           *audio, "-movflags", "+faststart", "-use_editlist", "0", "-f", "mp4", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL,
                       creationflags=NO_WINDOW)
    if r.returncode != 0 or not out.exists() or out.stat().st_size == 0:
        try:
            out.unlink()
        except OSError:
            pass
        raise SpecError("The Instagram upload copy could not be made (ffmpeg: "
                        f"{(r.stderr or '').strip()[-200:] or r.returncode}). Nothing was sent.")
    after = check(out)
    if after["problems"] or not after["faststart"] or after["fixable_audio"]:
        raise SpecError("The Instagram upload copy still breaks the Reels rules: " +
                        "; ".join(after["problems"] or ["moov box or sound not fixed"]) + ". Nothing was sent.")
    return str(out), {"before": c, "after": after, "audio_remade": c["fixable_audio"]}
