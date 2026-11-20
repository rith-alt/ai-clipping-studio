"""Clips from a video file, a past YouTube video or a YouTube live (Stage 5F-2). No chat: moments are found from
the picture and the sound only, with a transparent score and reasons.

Sources, safest first:
  file      a video the creator gave you (path on this PC). Read in place, in pieces (ffmpeg streams it).
  youtube   a YouTube video link -> yt-dlp downloads it (only for creators who gave permission; nothing is bypassed:
            no cookies, no logins, no age-gate or DRM tricks). A blocked/failed download says so and suggests a file.
  ytlive    a YouTube live link -> Streamlink records up to N minutes, then the recording is clipped like a file.
Detection without chat (honest: finds fewer good moments than chat does, so review more):
  loudness peaks (laughing / shouting / big moments), scene changes and motion bursts (one fast ffmpeg pass on
  reference frames), then whisper on the best candidates: speech speed/density and laugh / hype / tip words.
"""
import json
import os
import re
import shutil
import statistics
import subprocess
import time
from datetime import datetime
from pathlib import Path

import psutil

import jobs
import store

TOOLS = Path(os.path.expandvars(r"%USERPROFILE%\ClipStudio\tools"))
import toolpaths  # noqa: E402
YTDLP = toolpaths.ytdlp()
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".ts", ".webm", ".m4v", ".avi"}
TERMS = ("YouTube's terms limit downloading videos without permission. Only use creators who gave you permission, "
         "and keep proof in the streamer's note. If a download is blocked, ask the creator for the file instead.")
LAUGH_RE = re.compile(r"\b(haha+|lol|lmao|laugh\w*|funny)\b", re.I)
HYPE_RE = re.compile(r"\b(no way|oh my god|what|insane|crazy|let'?s go|wow|bro)\b", re.I)


def suggest_creator(src):
    """Best guess of the creator for a pasted link / file, only from what the studio already knows (nothing is
    downloaded): the channel in the link, the same video clipped before, or the creator's name in the file name."""
    src = str(src or "").strip().strip('"')
    out = {"streamer": "", "why": ""}
    if not src:
        return out
    rows = [r for r in store.all_streamers() if r.get("username") and not r.get("archived")]
    low = src.lower()

    def key(r):
        return r["username"].lower().lstrip("@").removeprefix("yt-")

    h = re.search(r"youtube\.com/(@[A-Za-z0-9._-]+)", src)
    c = re.search(r"youtube\.com/channel/(UC[A-Za-z0-9_-]{20,})", src)
    for r in rows:
        u, known = r["username"].lower(), (r.get("source") or "").lower()
        if h and (u == h.group(1).lower() or h.group(1).lower() in known):
            return {"streamer": r["username"], "why": "the channel in the link"}
        if c and (u == "yt-" + c.group(1).lower() or c.group(1).lower() in known):
            return {"streamer": r["username"], "why": "the channel in the link"}
    v = re.search(r"(?:[?&]v=|youtu\.be/|/live/|/shorts/)([A-Za-z0-9_-]{11})", src)
    if v:
        with store.connect() as con:
            for (params,) in con.execute("SELECT params FROM jobs WHERE kind='clip_video' AND params LIKE ? "
                                         "ORDER BY id DESC LIMIT 5", (f"%{v.group(1)}%",)):
                try:
                    name = json.loads(params or "{}").get("streamer", "")
                except ValueError:
                    continue
                if any(r["username"] == name for r in rows):
                    return {"streamer": name, "why": "this video was clipped for them before"}
        return out
    if "://" in low:
        return out
    stem = Path(src).stem.lower()
    best = None
    for r in rows:
        for k in {key(r), (r.get("display_name") or "").lower().strip()}:
            if len(k) >= 3 and k in stem and (best is None or len(k) > best[0]):
                best = (len(k), r["username"])
    if best:
        out = {"streamer": best[1], "why": "their name is in the file name"}
    return out


def parse_request(d):
    name = str(d.get("streamer") or "").strip()
    s = store.streamer_by_name(name)
    if not s:
        raise store.Bad("Choose a streamer/creator from your list.")
    if not s["permission"] or s.get("archived"):
        raise store.Bad(f"Permission for {name} is not confirmed (or archived). Tick it on the Streamers page first.")
    kind = d.get("kind")
    src = str(d.get("source") or "").strip().strip('"')
    if kind == "file":
        p = Path(src)
        if not p.is_absolute() or not p.is_file():
            raise store.Bad("That file was not found. Paste the full path, e.g. C:\\Videos\\creator_clip.mp4")
        if p.suffix.lower() not in VIDEO_EXT:
            raise store.Bad("That does not look like a video file (.mp4, .mkv, .mov, .ts, .webm).")
        src = str(p.resolve())
    elif kind in ("youtube", "ytlive"):
        m = re.match(r"^(?:https?://)?(?:www\.|m\.)?(?:youtube\.com/(?:watch\?(?:.*&)?v=|live/|shorts/)|youtu\.be/)"
                     r"([A-Za-z0-9_-]{11})", src)
        if not m:
            raise store.Bad("Paste a YouTube video or live link (https://www.youtube.com/watch?v=...).")
        src = f"https://www.youtube.com/watch?v={m.group(1)}"
        if kind == "youtube" and not YTDLP.exists():
            raise store.Bad(f"yt-dlp.exe is not installed ({YTDLP}). Use a video file instead.")
        if kind == "ytlive" and not shutil.which("streamlink"):
            raise store.Bad("Streamlink is not installed.")
    else:
        raise store.Bad("Choose: video file, YouTube video, or YouTube live.")
    try:
        top = int(d.get("top") or 5)
        minutes = int(d.get("minutes") or 60)
    except (TypeError, ValueError):
        raise store.Bad("Clips and minutes must be whole numbers.")
    if not 1 <= top <= 20 or not 5 <= minutes <= 480:
        raise store.Bad("Clips: 1-20. Live minutes: 5-480.")
    return {"streamer": name, "kind": kind, "source": src, "top": top, "minutes": minutes}


# ---------------- getting the video ----------------
def _dest(name, stem, ext=".mp4"):
    folder = store.rec_dir() / name
    folder.mkdir(parents=True, exist_ok=True)
    return jobs.free_path(folder / f"{stem}{ext}")


def download_youtube(worker, jid, name, url):
    from recovery import NET
    if not NET.online:
        raise jobs.Fail("OFFLINE: waiting for internet is not possible for this job. Try again when it is back.")
    vid = url.rsplit("=", 1)[-1]
    out = _dest(name, f"yt_{vid}")
    tmpl = str(out.with_suffix("")) + ".%(ext)s"
    worker.step(jid, "Downloading the YouTube video with yt-dlp (max 1080p)...")
    code, lines = worker.run(jid, [YTDLP, "--no-playlist", "--no-cookies-from-browser", "-f",
                                   "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/b[height<=1080]",
                                   "--merge-output-format", "mp4", "--no-part", "-o", tmpl, url], step="yt-dlp: ")
    got = sorted(out.parent.glob(out.stem + ".*"), key=lambda f: f.stat().st_mtime, reverse=True)
    got = [f for f in got if f.suffix.lower() in VIDEO_EXT]
    if code != 0 or not got:
        err = jobs.last_error(lines)
        raise jobs.Fail(f"The YouTube download failed or was blocked ({err}). The studio does not get around blocks, "
                        "logins or age checks. Ask the creator for the video file and use 'Video file' instead.")
    return got[0]


def record_youtube_live(worker, jid, name, url, minutes):
    out = _dest(name, f"ytlive_{datetime.now():%Y%m%d-%H%M%S}", ".ts")
    worker.step(jid, f"Recording the YouTube live for up to {minutes} min (Cancel = stop and clip what was recorded)...")
    exe = shutil.which("streamlink")
    p = subprocess.Popen([exe, "--hls-live-restart", "--retry-streams", "10", "--retry-max", "3", url, "best", "-o",
                          str(out)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=jobs.NO_WINDOW)
    t0 = time.time()
    cancelled = False
    while p.poll() is None:
        if time.time() - t0 > minutes * 60:
            break
        if jid in worker.cancel_ids:
            cancelled = True
            break
        size = out.stat().st_size if out.exists() else 0
        worker.step(jid, f"Recording YouTube live: {int(time.time() - t0) // 60} min, {size / 1e6:.0f} MB "
                         "(Cancel = stop and clip what was recorded)")
        time.sleep(5)
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
    if cancelled:
        worker.cancel_ids.discard(jid)
    err = (p.stderr.read() or b"").decode("utf-8", "replace")[-300:] if p.stderr else ""
    if not out.exists() or out.stat().st_size < 5_000_000:
        raise jobs.Fail(f"Nothing (or too little) was recorded from the YouTube live. Is it live and public? {err}")
    return out


# ---------------- finding moments without chat ----------------
def scan(worker, jid, path):
    """Loudness (per 0.1 s) + scene score (2 fps) for the whole video in one streaming ffmpeg pass."""
    import smartlen
    worker.step(jid, "Scanning the whole video for loud moments and scene changes (about 4 min per hour)...")
    tmp = store.DATA / "tmp"                 # never write next to your own video file
    tmp.mkdir(exist_ok=True)
    return smartlen.measure(worker, jid, path, tmp)


def candidates(loud, scene, dur, n, gap=90):
    """10 s windows scored by loudness peak over the video's normal level + scene changes. Reasons kept."""
    vals = [v for _, v in loud if v > -70]
    if not vals:
        return []
    base = statistics.median(vals)
    nb = int(dur // 10) + 1
    lmax = [-99.0] * nb
    sc = [0] * nb
    for t, v in loud:
        i = int(t // 10)
        if 0 <= i < nb:
            lmax[i] = max(lmax[i], v)
    for t, v in scene:
        i = int(t // 10)
        if 0 <= i < nb and v >= 0.12:
            sc[i] += 1
    out = []
    for i in range(nb):
        if i * 10 < 20 or i * 10 > dur - 20:
            continue
        loud_db = lmax[i] - base
        score = min(1.0, max(0.0, loud_db) / 15) * 0.7 + min(1.0, sc[i] / 3) * 0.3
        out.append({"t": i * 10.0, "score": round(score, 3), "loud_db": round(loud_db, 1), "scenes": sc[i]})
    out.sort(key=lambda x: -x["score"])
    picked = []
    for c in out:
        if all(abs(c["t"] - p["t"]) >= gap for p in picked):
            picked.append(c)
        if len(picked) >= n:
            break
    return picked


def speech_check(worker, jid, path, cands, streamer):
    """whisper on 20 s around each candidate: words/s and laugh/hype/tip words. Adds to the score with reasons."""
    import captions
    import wordlists
    lang = store.streamer_language(streamer)
    model = captions.model_for(lang, streamer)
    if not model or not captions.CLI.exists() or lang == "off":
        for c in cands:
            c["why"] = c.get("why") or []
            c["why"].append("speech not checked (no speech model for this language)")
        return
    for k, c in enumerate(cands):
        c.setdefault("why", [])
        if psutil.virtual_memory().available < captions.MODEL_NEED_MB.get(model.name, 500) * 1e6:
            c["why"].append("speech not checked (not enough free RAM)")
            continue
        worker.step(jid, f"Listening to candidate {k + 1} of {len(cands)}...")
        tmpd = store.DATA / "tmp"
        tmpd.mkdir(exist_ok=True)
        wav = tmpd / f"piece_src_{jid}_{k}.wav"
        base = tmpd / f"piece_src_{jid}_{k}"
        try:
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{max(0, c['t'] - 8):.1f}", "-i", str(path),
                            "-t", "22", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)],
                           capture_output=True, creationflags=jobs.NO_WINDOW)
            if not wav.exists():
                continue
            code, _ = worker.run(jid, [captions.CLI, "-m", model, "-f", wav, "-l", captions.whisper_lang(lang), "-t",
                                       captions.THREADS, "-ojf", "-of", base, "-np"], step="whisper: ")
            jf = base.with_suffix(".json")
            text = ""
            if code == 0 and jf.exists():
                text = " ".join(s["text"] for s in json.loads(jf.read_text("utf-8")).get("transcription", []))
            words = len(text.split())
            wps = words / 22
            laugh = LAUGH_RE.findall(text) + wordlists.text_hits("laugh", text)
            hype = HYPE_RE.findall(text) + wordlists.text_hits("excite", text)
            tip = wordlists.text_hits("tip", text) + re.findall(r"\b(tip|trick|secret|hidden|did you know)\b", text, re.I)
            bonus = min(0.2, max(0.0, wps - 2) * 0.1) + (0.15 if laugh else 0) + (0.1 if hype else 0) + (0.1 if tip else 0)
            c["score"] = round(c["score"] + bonus, 3)
            c["speech"] = {"words_per_s": round(wps, 1), "laugh": laugh[:3], "hype": hype[:3], "tip": tip[:3],
                           "text": text.strip()[:300]}
            if wps >= 2.5:
                c["why"].append(f"fast talking ({wps:.1f} words/s)")
            if laugh:
                c["why"].append(f"laugh words: {', '.join(map(str, laugh[:2]))}")
            if hype:
                c["why"].append(f"excited words: {', '.join(map(str, hype[:2]))}")
            if tip:
                c["why"].append(f"tip words: {', '.join(map(str, tip[:2]))}")
        finally:
            for f in (wav, base.with_suffix(".json")):
                f.unlink(missing_ok=True)


# ---------------- the job ----------------
def video_job(worker, jid, p):
    name = p["streamer"]
    if not store.has_permission(name):
        raise jobs.Fail(f"Permission for {name} is not confirmed.")
    t_start = time.time()
    state = p.get("_state") or {}
    path = state.get("path")
    if not path or not Path(path).exists():
        if p["kind"] == "file":
            path = p["source"]
        elif p["kind"] == "youtube":
            path = str(download_youtube(worker, jid, name, p["source"]))
        else:
            path = str(record_youtube_live(worker, jid, name, p["source"], p["minutes"]))
        store.update_job(jid, params={**p, "_state": {"path": path}})   # a restart does not download again
    path = Path(path)
    dur = jobs.ffprobe(path).get("duration") or 0
    if dur < 30:
        raise jobs.Fail("The video is shorter than 30 s.")
    loud, scene = scan(worker, jid, path)
    dur = max(dur, loud[-1][0] if loud else 0)
    cands = candidates(loud, scene, dur, p["top"] * 2)
    if not cands:
        raise jobs.Fail("No loud or busy moments found (no audio?).")
    for c in cands:
        c["why"] = []
        if c["loud_db"] >= 6:
            c["why"].append(f"loudness peak +{c['loud_db']} dB over the video's normal level")
        if c["scenes"]:
            c["why"].append(f"{c['scenes']} scene change(s)")
    speech_check(worker, jid, path, cands, name)
    cands.sort(key=lambda c: -c["score"])
    chosen = cands[:p["top"]]
    made, notes = [], []
    done_t = {round(x["moment"]) for x in store.clips() if x["job_id"] == jid}      # resumed after a crash
    for k, c in enumerate(sorted(chosen, key=lambda c: c["t"])):
        if round(c["t"]) in done_t:
            continue
        worker.step(jid, f"Cutting moment {k + 1} of {len(chosen)} at {jobs.hms(c['t'])}...")
        try:
            made.append(cut_moment(worker, jid, name, path, c, p))
        except jobs.Fail as e:
            notes.append(f"{jobs.hms(c['t'])}: {e}")
    return "done", (f"Made {len(made)} clip(s) from {path.name} in {time.time() - t_start:.0f} s. No chat: moments come "
                    "from sound and picture only, so please review them. " + " ".join(notes)).strip(), {"clips": made}


def cut_moment(worker, jid, name, src, c, p, offset=0.0, min_score=None, stem=None):
    """offset: src starts at this second of the video (a downloaded time range). min_score: score the moment first
    and raise jobs.NotMade (nothing rendered) when it is under this."""
    import channels
    import hooks_v2
    import layout
    import smartlen
    sl = smartlen.settings()
    a, b = smartlen.window(c["t"], sl)
    folder = store.clips_dir() / f"video_{name}_{datetime.now():%Y%m%d}"
    folder.mkdir(parents=True, exist_ok=True)
    piece = folder / f"piece_src_{jid}_{int(c['t'])}.mkv"
    piece2 = folder / f"piece_src_{jid}_{int(c['t'])}_cut.mp4"
    out = jobs.free_path(folder / f"{stem or Path(src).stem}_{jobs.hms(c['t']).replace(':', '-')}.mp4")
    pick, gate, pextra, pm = None, None, None, None
    try:
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{max(0.0, a - offset):.2f}", "-i", str(src),
                            "-t", f"{b - a:.2f}",
                            "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", str(piece)], capture_output=True, text=True,
                           creationflags=jobs.NO_WINDOW)
        if r.returncode != 0 or not piece.exists():
            raise jobs.Fail("Could not copy the moment out of the video. " + r.stderr[-200:])
        if smartlen.smart_on(sl):
            sp = smartlen.analyse(worker, jid, piece, c["t"] - a, name, [], None, sl)
            if min_score is not None:
                import postworthy
                worker.step(jid, "Checking the post-worthy score...")
                pm = postworthy.plan_moment(piece, sp["start"], sp["end"] - sp["start"], name, {},
                                            postworthy.words_in(sp.get("_words"), sp["start"], sp["end"]),
                                            postworthy.loud_in(sp.get("_loud"), sp["start"], sp["end"]), None,
                                            smartlen.main_in_clip(sp))
                if pm["score"] < min_score:
                    raise jobs.NotMade(pm["score"], "; ".join(pm.get("reasons") or []))
                pick = {"layout": pm["layout"], "why": pm["why"], "by": "auto (this clip's signals)"}
                gate = {k: pm.get(k) for k in ("score", "label", "signals_on", "reasons", "best_line")}
                pextra = {"comment_prompt": pm.get("comment_prompt"), "rows": pm.get("rows")}
            for k in ("_words", "_loud", "_scene"):
                sp.pop(k, None)
        else:
            if min_score is not None:
                raise jobs.NotMade(None, "could not be scored (smart length is off)")
            s = store.clip_defaults()
            sp = {"start": max(0.0, c["t"] - a - s["before"]), "end": c["t"] - a + s["after"], "keep": None,
                  "main": c["t"] - a, "reason": "fixed rule", "mode": "fixed"}
            sp["length"] = sp["end"] - sp["start"]
        enc, ss, dur = piece, sp["start"], sp["end"] - sp["start"]
        if sp.get("keep"):
            enc, ss, dur = smartlen.cut_dead_air(worker, jid, piece, sp["keep"], piece2), 0.0, sp["length"]
        peak = smartlen.main_in_clip(sp) if sp.get("mode") != "fixed" else c["t"] - a - sp["start"]
        sig = hooks_v2.signals_from_facts({"streamer": name, "display": (store.streamer_by_name(name) or {}).get(
            "display_name") or name, "transcript": (c.get("speech") or {}).get("text", ""), "game": ""}, None, peak,
            c["loud_db"])
        if pm:                                   # payoff / loudness for the hook list 2026
            import hooks_v4
            hooks_v4.enrich(sig, pm)
        hook, opts = hooks_v2.choose(sig, None, None) if hooks_v2.enabled() else ("", [])
        first_hook, plan = hooks_v2.plan_for(hook, None) if hooks_v2.enabled() else (hook, None)
        args, lay = layout.for_streamer(name, first_hook, None, source=enc, start=ss, dur=dur, pick=pick, extra=pextra)
        tmp = jobs.temp_name(out)
        code, lines = worker.run(jid, ["ffmpeg", "-n", "-loglevel", "error", "-ss", f"{ss:.2f}", "-i", enc, "-t",
                                       f"{dur:.2f}", *args, tmp], step="Encoding: ")
        if code != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise jobs.Fail("Encoding failed. " + jobs.last_error(lines))
        if plan:
            cfg = layout.layout_settings_now()
            tmp, lay["hook_extras"] = hooks_v2.run_plan(worker, jid, tmp, plan, lay, cfg, None, peak)
        out = jobs.finish_output(tmp, out)
    finally:
        piece.unlink(missing_ok=True)
        piece2.unlink(missing_ok=True)
    s_ = store.streamer_by_name(name) or {}
    link = p["source"] if p["kind"] != "file" else (s_.get("source") or "")
    info = {"credit": f"Clip from {s_.get('display_name') or name}" + (f" ({link})" if link else ""),
            "streamer": name, "streamer_display_name": s_.get("display_name") or name,
            "source_kind": p["kind"], "source": p["source"] if p["kind"] != "file" else Path(src).name,
            "vod_link": p["source"] if p["kind"] == "youtube" else None,
            "source_stream_link": link or None, "moment_in_video": jobs.hms(c["t"]),
            "clip_start_in_video": jobs.hms(a + sp["start"]), "clip_end_in_video": jobs.hms(a + sp["end"]),
            "detection": {"score": c["score"], "why": c.get("why"), "loud_db": c["loud_db"], "scenes": c["scenes"],
                          "speech": c.get("speech"),
                          "note": "No chat: found from sound and picture only. Review it."},
            "smart_length": sp, "hook_used": hook, "hook_peak_pos": peak, "post_worthy_gate": gate,
            "hook_options": [{"text": o["text"], "why": o["support"], "support": o["support"]} for o in opts],
            "layout": lay, "review": "needs_review", "made_by": "Studio: clip from video/file",
            "made_at": datetime.now().isoformat(timespec="seconds"), "permission_note": s_.get("note", "")}
    out.with_suffix(".info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False), "utf-8")
    probe = jobs.ffprobe(out)
    cid = store.add_clip(path=str(out.resolve()), root=str(store.clips_dir()), streamer=name,
                         vod=p["source"][-11:] if p["kind"] != "file" else Path(src).name[:60], moment=c["t"],
                         start=a + sp["start"], end=a + sp["end"], size=out.stat().st_size,
                         duration=probe.get("duration"), width=probe.get("width"), height=probe.get("height"),
                         session_id=None, job_id=jid, kind="video", review="needs_review")
    worker.clip_made(cid)
    cc = store.clip(cid)
    return Path(cc["path"]).name if cc else out.name
