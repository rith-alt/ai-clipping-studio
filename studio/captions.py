"""Burned-in word-by-word captions with whisper.cpp (free, local, CPU only).

A "caption" job runs in the same one-at-a-time queue as the clip jobs:
  1. checks the streamer's caption language and free RAM (skips with a clear message if too low),
  2. takes the clip's audio (16 kHz mono WAV) and transcribes it with whisper-cli + ggml-base.en.bin,
  3. groups the words 1-4 at a time, highlights one key word per group, and shows each word as it is spoken,
  4. burns them into a NEW file <clip>_captions.mp4 (the clip without captions is always kept).
The words with their times are saved as <clip>.transcript.json next to the clip.
"""
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

import psutil

import jobs
import store

import toolpaths  # noqa: E402
WHISPER_DIR = toolpaths.whisper_dir()     # setup tools folder first, else %USERPROFILE%\ClipStudio\whisper
CLI = WHISPER_DIR / "bin" / "Release" / "whisper-cli.exe"
MODELS = {"en": WHISPER_DIR / "models" / "ggml-base.en.bin"}      # English-only model (best for English on base)
MODEL_FILES = {"base.en": "ggml-base.en.bin", "base": "ggml-base.bin", "small": "ggml-small.bin",
               "medium": "ggml-medium.bin", "large-v3-turbo": "ggml-large-v3-turbo.bin"}
WHISPER_LANG = {"hinglish": "hi", "other": "auto", "auto": "auto"}       # studio language -> whisper -l value
# free RAM needed before whisper starts (measured on this PC: base ~330 MB peak; small passed 540 MB and kept growing
# while loading, so it needs about 1.2 GB free). Bigger models: strong PCs only.
MODEL_NEED_MB = {"ggml-base.en.bin": 500, "ggml-base.bin": 500, "ggml-small.bin": 1300, "ggml-medium.bin": 2800,
                 "ggml-large-v3-turbo.bin": 3500}
THREADS = 4                        # leaves CPU for the recorders
CAPTION_Y = 1450                   # centre of the caption area (y 1300-1600): lower-middle, below facecam + hook
FONT = "Arial"
STOP = set("""A AN THE TO IS IT IT'S ITS I I'M IM YOU YOUR AND OF IN ON AT FOR THAT THIS BE ARE WAS WERE AM SO
BUT OR IF WE HE SHE THEY ME MY US OUR HIM HER THEM DO DID DOES DONT DON'T JUST LIKE GOT GET HAVE HAS HAD WITH
FROM UP OUT ABOUT WHAT WHY HOW WHO WHEN THEN THAN THERE HERE CAN WILL WOULD COULD SHOULD GONNA WANNA OH UH UM
YEAH YES NO OK OKAY""".split())


def model_path(key):
    return WHISPER_DIR / "models" / MODEL_FILES[key]


def multilingual_models():
    return [k for k in ("base", "small", "medium", "large-v3-turbo") if model_path(k).exists()]


def model_for(lang, streamer=None):
    """Model file for this language (+ the streamer's own choice). English on 'base' uses base.en (better);
    other languages need a multilingual model. Returns None if none is downloaded."""
    choice = (store.streamer_caption_prefs(streamer)["model"] if streamer else "") or \
        store.get_setting("caption_model", "base")
    if lang == "en" and choice in ("base", "base.en") and model_path("base.en").exists():
        return model_path("base.en")
    if choice in MODEL_FILES and choice != "base.en" and model_path(choice).exists():
        return model_path(choice)
    have = multilingual_models()
    if have:
        return model_path(have[0])
    return model_path("base.en") if lang == "en" and model_path("base.en").exists() else None


def available_languages():
    langs = ["en"] if model_path("base.en").exists() else []
    if multilingual_models():
        langs = sorted(set(langs) | (set(store.CAPTION_LANGS) - {"off"}))
    return langs


def tool_status():
    return {"whisper": CLI.exists(), "whisper_path": str(CLI),
            "models": {k: {"file": MODEL_FILES[k], "found": model_path(k).exists()} for k in MODEL_FILES},
            "model_choices": store.CAPTION_MODEL_CHOICES, "outputs": store.CAPTION_OUTPUTS,
            "default_model": store.get_setting("caption_model", "base")}


def read_phrases(json_file, duration, max_words=5):
    """Segment-level output (used for TRANSLATED text): each segment is split into short phrases of up to
    max_words words, timed evenly inside the segment. Not matched word by word to the speech."""
    d = json.loads(Path(json_file).read_text("utf-8"))
    out = []
    for seg in d.get("transcription", []):
        text = re.sub(r"\s+", " ", seg.get("text", "")).strip()
        if not text or re.fullmatch(r"[\[(].*[\])]", text) or re.fullmatch(r"[-\W_]+", text):
            continue
        a, b = seg["offsets"]["from"] / 1000, min(seg["offsets"]["to"] / 1000, duration)
        if a >= duration - 0.05 or b <= a:
            continue
        ps = [t["p"] for t in seg.get("tokens", []) if not t.get("text", "").startswith("[_")]
        conf = round(sum(ps) / len(ps), 2) if ps else None
        ws = text.split()
        chunks = [" ".join(ws[i:i + max_words]) for i in range(0, len(ws), max_words)]
        step = (b - a) / len(chunks)
        for k, ch in enumerate(chunks):
            out.append({"w": ch, "a": round(a + k * step, 2), "b": round(a + (k + 1) * step, 2), "p": conf,
                        "phrase": True, "low": conf is not None and conf < 0.5})
    return out


def whisper_lang(lang):
    return WHISPER_LANG.get(lang, lang)


def auto_after_clip(worker, cid):
    """After-clip step for EVERY new clip (live, VOD, Cut top N, new hook versions): queue captions when
    automatic captions are on. Captioned copies themselves are skipped."""
    c = store.clip(cid)
    if c and c.get("variant") != "captions" and store.caption_settings()["caption_auto"]:
        queue(worker, c)


def pending_job(clip_id):
    return next((j["id"] for j in store.open_jobs("caption") if j["params"].get("clip_id") == clip_id), None)


def captioned_copy(clip_id):
    return next((x for x in store.clip_children(clip_id, "captions") if Path(x["path"]).exists()), None)


def queue(worker, clip, why="automatic"):
    """Add a caption job unless one is already waiting/running or a captioned copy exists."""
    jid = pending_job(clip["id"])
    if jid:
        return jid
    name = Path(clip["path"]).name
    prio = jobs.LOW if why == "idle backfill" else 1      # background work never gets in front of new clips
    if why == "automatic" and clip.get("job_id"):     # captions wait behind live work like the clip that needed them
        prio = (store.job(clip["job_id"]) or {}).get("params", {}).get("_prio", 1)
    return worker.submit("caption", f"Captions: {name}", {"clip_id": clip["id"], "why": why}, prio=prio)


# ---------------- job ----------------
def apply_caption_pos(cfg, pos):
    """Captions moved / resized by you in the editor (this clip's "caption_pos", or the channel's default for new
    clips): {x, y (centre of the line, 0-1 of the frame), s (size, 1 = default)}. Used by the caption job AND the
    editor preview (editpreview.caption_cfg), so both draw the captions in the same place and size."""
    import viral
    pos = viral.clean_pos(pos)
    if not pos:
        return cfg
    cfg["caption_engine"] = "v2"
    cfg["caption_x"] = round(pos["x"] * 1080)
    cfg["caption_y"] = round(pos["y"] * 1920)
    if cfg.get("caption_size") and abs(pos["s"] - 1) > 0.001:
        cfg["caption_size"] = max(20, round(float(cfg["caption_size"]) * pos["s"]))
    cfg["caption_pos"] = pos
    return cfg


def caption_job(worker, jid, p):
    c = store.clip(p["clip_id"])
    if not c:
        raise jobs.Fail("That clip is gone.")
    src = Path(c["path"])
    if not src.exists():
        raise jobs.Fail("The clip file is missing.")
    if not store.has_permission(c["streamer"]):
        raise jobs.Fail(f"Permission for {c['streamer']} is not confirmed.")
    if c.get("variant") == "captions":
        return "done", "This clip already has captions.", {}
    have = captioned_copy(c["id"])
    if have:
        return "done", f"Already captioned: {Path(have['path']).name}. Not made again.", {}
    lang = store.streamer_language(c["streamer"])
    langs = store.CAPTION_LANGS
    if lang == "off":
        return "done", f"Captions skipped: caption language for {c['streamer']} is set to 'No captions'.", {}
    model = model_for(lang, c["streamer"])
    if not model or not model.exists():
        return "done", (f"Captions skipped: no speech model for {langs.get(lang, lang)} is downloaded "
                        "(ggml-base.en.bin is English only; download ggml-base.bin or ggml-small.bin). "
                        "The clip without captions is kept."), {}
    output = store.streamer_caption_prefs(c["streamer"])["output"] if lang != "en" else "original"
    if output == "roman" and lang not in ("hi", "hinglish", "mr", "te"):
        output = "original"                     # Roman letters only for Devanagari / Telugu
    if not CLI.exists():
        raise jobs.Fail(f"whisper-cli.exe was not found in {CLI.parent}.")
    cfg = store.caption_settings()
    import channels
    import viral
    ch_style = channels.style((store.family_root(c) or c).get("channel"), look=viral.look_of_clip(c))
    if ch_style:
        cfg = {**cfg, **ch_style["captions"]}          # this clip's channel look (font, colours, size, words)
    import viralfx
    _fx = viralfx.settings((json.loads(src.with_suffix(".info.json").read_text("utf-8")).get("fx")
                            if src.with_suffix(".info.json").exists() else None))
    cfg = {**cfg, "fx_keywords": _fx["fx_keywords"], "fx_emoji": _fx["fx_emoji"], "fx_key_extra": sorted(viralfx.learned_key_words())}
    need = max(cfg["caption_min_free_mb"], MODEL_NEED_MB.get(model.name, 500)) * 1e6
    low = wait_for_ram(worker, jid, need, "listening")
    if low is not None:
        return "done", (f"Captions skipped: only {low / 1e6:.0f} MB of RAM free (needs {need / 1e6:.0f} MB, "
                        "change this in Settings). The clip without captions is kept. You can press "
                        "'Add captions' in the Library later."), {}

    info_path = src.with_suffix(".info.json")
    info = json.loads(info_path.read_text("utf-8")) if info_path.exists() else {}
    wav = src.with_name(f"piece_cap_{jid}.wav")
    base = src.with_name(f"piece_cap_{jid}")
    ass = src.with_name(f"piece_cap_{jid}.ass")
    out = free_name(src.with_name(f"{src.stem}_captions.mp4"))
    tfile = free_name(src.with_name(f"{src.stem}.transcript.json"))
    try:
        t0 = time.time()
        worker.step(jid, "Taking the audio out of the clip...")
        import viralfx
        fx = viralfx.settings(info.get("fx"))           # Settings > Clip style, or this clip's own choices
        af = ["-af", viralfx.denoise_af()] if fx["fx_denoise"] else []   # only the audio whisper hears
        code, lines = worker.run(jid, ["ffmpeg", "-n", "-loglevel", "error", "-i", src, "-vn", *af, "-ac", "1",
                                       "-ar", "16000", "-c:a", "pcm_s16le", wav], step="Audio: ")
        if code != 0 or not wav.exists():
            raise jobs.Fail("Could not read the clip's audio (does it have sound?). " + jobs.last_error(lines))
        worker.step(jid, f"Listening with whisper.cpp ({model.name}, {langs.get(lang, lang)})...")
        code, lines = worker.run(jid, [CLI, "-m", model, "-f", wav, "-l", whisper_lang(lang), "-t", THREADS, "-ml", "1",
                                       "-sow", "-ojf", "-of", base, "-np"], step="whisper: ")
        jf = base.with_suffix(".json")
        if code != 0 or not jf.exists():
            raise jobs.Fail("whisper.cpp could not transcribe this clip. " + jobs.last_error(lines))
        dur = c.get("duration") or jobs.ffprobe(src).get("duration") or 9999
        words = read_words(jf, dur)
        orig_words = words
        english_words = None
        if output == "english" and words:
            worker.step(jid, "Translating the speech to English with whisper.cpp (translate mode)...")
            base_en = src.with_name(f"piece_cap_{jid}_en")
            code, lines = worker.run(jid, [CLI, "-m", model, "-f", wav, "-l", whisper_lang(lang), "-tr", "-t", THREADS,
                                           "-ojf", "-of", base_en, "-np"], step="whisper translate: ")
            jfe = base_en.with_suffix(".json")
            try:
                if code == 0 and jfe.exists():
                    english_words = read_phrases(jfe, dur)
            finally:
                jfe.unlink(missing_ok=True)
            if english_words:
                words = english_words
            else:
                output = "original"            # translation failed: original captions, said in the info file
        elif output == "roman" and words:
            import translit
            words = [{**w, "w": translit.roman(w["w"])} for w in words]
        t_listen = time.time() - t0
        if not words:
            return "done", f"No speech found in {src.name}, so no captioned version was made.", {}
        groups = group_words(words, cfg["caption_words"])
        emoji_uses = []
        engine = cfg.get("caption_engine", "v2")
        effect = cfg.get("caption_effect", "pop")
        tdata = {"clip": src.name, "model": model.name, "language": lang, "caption_output": output,
                 "text": " ".join(w["w"] for w in words), "words": words,
                 "groups": [[w["w"] for w in g] for g in groups]}
        if output != "original" or lang != "en":
            tdata["original_text"] = " ".join(w["w"] for w in orig_words)
            tdata["original_words"] = orig_words
        if english_words:
            tdata["english_text"] = " ".join(w["w"] for w in english_words)
            tdata["low_confidence_lines"] = [w["w"] for w in english_words if w.get("low")]
            tdata["note"] = ("English captions are a TRANSLATION: shown as short phrases timed to each spoken segment, "
                             "not matched word by word.")
        tfile.write_text(json.dumps(tdata, indent=1, ensure_ascii=False), "utf-8")

        # Decide the channel from the transcript BEFORE burning, so the captions get that channel's look first time.
        text_all = " ".join(w["w"] for w in words)
        for x in store.family(c):
            if not x.get("transcript"):
                store.update_clip(x["id"], transcript=text_all)
        try:
            channels.on_new_clip(worker, (store.family_root(c) or c)["id"])
        except Exception as e:
            print(f"[captions] channel decision failed: {e}")
        c = store.clip(c["id"]) or c
        if Path(c["path"]) != src:                     # the files moved to the channel folder / got a clean name
            src = Path(c["path"])
            out = free_name(src.with_name(f"{src.stem}_captions.mp4"))
            ass = src.with_name(ass.name)
            if src.with_suffix(".transcript.json").exists():
                tfile = src.with_suffix(".transcript.json")
        ch_style = channels.style((store.family_root(c) or c).get("channel"), look=viral.look_of_clip(c))
        cfg = {**store.caption_settings(), **(ch_style["captions"] if ch_style else {}),
               "fx_keywords": _fx["fx_keywords"], "fx_emoji": _fx["fx_emoji"],      # were lost here before 2026-11-20
               "fx_key_extra": sorted(viralfx.learned_key_words())}
        if ch_style and ch_style.get("look") == "viral":
            cfg["caption_engine"] = "v2"               # the Viral captions are a v2 effect
        lay_now = info.get("layout") or {}
        if lay_now.get("caption_y"):                   # layouts v2: captions go where this layout keeps space free
            cfg["caption_engine"] = "v2"
            cfg["caption_y"] = int(lay_now["caption_y"])
            if lay_now.get("caption_scale") and cfg.get("caption_size"):
                cfg["caption_size"] = round(cfg["caption_size"] * float(lay_now["caption_scale"]))
        apply_caption_pos(cfg, info.get("caption_pos") or (ch_style or {}).get("cap_pos"))
        import captions_v2
        if info.get("caption_style") in captions_v2.EFFECTS:   # chosen for this clip in the editor
            cfg["caption_engine"], cfg["caption_effect"] = "v2", info["caption_style"]
        need = cfg["caption_min_free_mb"] * 1e6
        groups = group_words(words, cfg["caption_words"])
        engine = cfg.get("caption_engine", "v2")
        effect = cfg.get("caption_effect", "pop")
        if english_words:                      # phrases, not words: no word-by-word highlight (it would be wrong)
            import captions_v2
            ass_text, engine_info = captions_v2.make_ass(words, {**cfg, "caption_words": 1}, "clean")
            engine_info["note"] = "translated phrases timed to the speech, not word by word"
        elif engine == "v2":
            import captions_v2
            cap_events = []
            ass_text, engine_info = captions_v2.make_ass(words, cfg, effect, events=cap_events)
            emoji_uses = captions_v2.emoji_uses(cap_events, engine_info.pop("draw", None))   # colour emoji pictures
            if emoji_uses:
                import emoji
                engine_info["emoji"] = f"{len(emoji_uses)} emoji pictures ({emoji.style()})"
        else:
            ass_text, engine_info = make_ass(groups, cfg), {"engine": "classic", "font": cfg.get("caption_font")}
        ass.write_text(ass_text, "utf-8")
        low = wait_for_ram(worker, jid, need, "burning")
        if low is not None:
            return "done", (f"Captions not burned: only {low / 1e6:.0f} MB of RAM free (needs {need / 1e6:.0f} MB). "
                            f"The words were saved in {tfile.name}. The clip without captions is kept; press "
                            "'Add captions' in the Library later."), {}
        t1 = time.time()
        worker.step(jid, f"Burning {len(words)} words into a new copy of the clip...")
        # cwd = the clip folder so the subtitle path has no "C:" (ffmpeg filter strings break on it).
        # -threads 4: ffmpeg's default used ~600 MB here (measured), 4 threads ~370 MB.
        tmp = jobs.temp_name(out)              # a crash leaves only a temp file, never a half clip
        import captions_v2
        fdir = captions_v2.fontsdir_arg(src.parent)  # fonts in studio\fonts, not installed in Windows
        vf = f"ass={ass.name}" + (f":fontsdir={fdir}" if fdir else "")
        if emoji_uses:                                  # emoji pictures on the places the caption lines keep free
            import emoji
            ch = emoji.overlay_chain("cap_txt", emoji_uses, "ce")
            if ch:
                vf = f"{vf}[cap_txt];{ch}"
        fxp =viralfx.plan(src, words, info, dur, info.get("fx"), seed=str(c["id"]))
        extra_in = [x for f in fxp["inputs"] for x in ("-i", str(f))]
        if fxp["vf"] or fxp["afilter"]:                 # viral effects: zoom/shake before the captions, sound mixed
            graph = f"[0:v]{fxp['vf'] + ',' if fxp['vf'] else ''}{vf}[v]" + (";" + fxp["afilter"] if fxp["afilter"] else "")
            amap = ["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"] if fxp["afilter"] else ["-map", "0:a:0?", "-c:a", "copy"]
            cmd = ["ffmpeg", "-n", "-loglevel", "error", "-i", src.name, *extra_in, "-filter_complex", graph,
                   "-map", "[v]", *amap, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                   "-threads", "4", "-movflags", "+faststart", tmp.name]
        else:
            cmd = ["ffmpeg", "-n", "-loglevel", "error", "-i", src.name, "-vf",
                   vf, "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264",
                   "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-threads", "4",
                   "-c:a", "copy", "-movflags", "+faststart", tmp.name]
        code, lines = worker.run(jid, cmd, cwd=src.parent, step="Burning: ")
        if code != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise jobs.Fail("Burning the captions failed. " + jobs.last_error(lines))
        try:
            sync_note = jobs.av_check(tmp, "captioned clip")
        except jobs.Fail as e:
            tmp.unlink(missing_ok=True)
            raise jobs.Fail(f"{e} Re-render this clip (Viral re-render) so its video starts at 0, then caption it.")
        out = jobs.finish_output(tmp, out)
        t_burn = time.time() - t1
    finally:
        for f in (wav, ass, base.with_suffix(".json")):
            f.unlink(missing_ok=True)

    conf = [w["p"] for w in words if w.get("p") is not None]
    cap = {"model": model.name, "language": lang, "output": output, "words": len(words), "groups": len(groups),
           "sync_check": sync_note,
           "low_confidence_lines": [w["w"] for w in words if w.get("low")],
           "avg_word_confidence": round(sum(conf) / len(conf), 2) if conf else None,
           "low_confidence_words": [w["w"] for w in words if w.get("p") is not None and w["p"] < 0.5],
           "seconds_listen": round(t_listen, 1), "seconds_burn": round(t_burn, 1),
           "transcript_file": tfile.name, "settings": cfg, "position_y": cfg.get("caption_y") or CAPTION_Y,
           "channel_style": ch_style["name"] if ch_style else None, "engine": engine_info,
           "effects": fxp["used"], "effect_moments": fxp["moments"], "denoised_for_captions": bool(fx["fx_denoise"]),
           "voice_effect": any(u.startswith("voice effect") for u in fxp["used"]),
           "note": "Automatic speech recognition: check the words before posting."}
    info2 = {**info, "captions": cap, "captioned_from": src.name, "review": "needs_review",
             "made_at": datetime.now().isoformat(timespec="seconds")}
    for k in ("title", "description", "hashtags", "original_file_name", "file_name", "title_made_by"):
        info2.pop(k, None)
    out.with_suffix(".info.json").write_text(json.dumps(info2, indent=2, ensure_ascii=False), "utf-8")
    if english_words or output == "roman":       # both transcripts next to the captioned clip, as plain text too
        out.with_name(f"{out.stem}.transcript_original.txt").write_text(" ".join(w["w"] for w in orig_words), "utf-8")
        if english_words:
            out.with_name(f"{out.stem}.transcript_english.txt").write_text(" ".join(w["w"] for w in english_words), "utf-8")
    probe = jobs.ffprobe(out)
    text = " ".join(w["w"] for w in words)
    store.update_clip(c["id"], transcript=text)
    nid = store.add_clip(path=str(out.resolve()), root=c["root"], streamer=c["streamer"], vod=c["vod"],
                         moment=c["moment"], start=c["start"], end=c["end"], size=out.stat().st_size,
                         duration=probe.get("duration"), width=probe.get("width"), height=probe.get("height"),
                         session_id=c["session_id"], job_id=jid, kind=c.get("kind") or "vod",
                         review="needs_review", event_id=c.get("event_id"), variant="captions", parent_id=c["id"],
                         transcript=text, game=c.get("game"))
    try:
        import publish
        publish.on_transcript(worker, nid, text)      # better title from what was said + clean names
        out = Path(store.clip(nid)["path"])
    except Exception as e:
        print(f"[captions] title/name update failed: {e}")
    try:
        viral.after_captions(worker, nid)            # copy under 9 MB in "Upload copies" (low priority)
    except Exception as e:
        print(f"[captions] upload copy not queued: {e}")
    try:
        import postworthy
        postworthy.after_clip(worker, nid)           # score again: the transcript adds speech / laugh / payoff
    except Exception as e:
        print(f"[captions] post-worthy score not queued: {e}")
    return "done", (f"Made {out.name}: {len(words)} words. Listening {t_listen:.0f} s + burning {t_burn:.0f} s. "
                    "The clip without captions is kept."), {"clips": [out.name]}


def wait_for_ram(worker, jid, need, phase, max_wait=60):
    """Wait up to max_wait seconds for enough free RAM. Returns None if OK, else the free amount (bytes).
    Never skips just because free RAM is low: after the wait (at once in slow-and-safe mode) it goes ahead as long as
    Windows' committed memory still has 300 MB left after the speech model (slower, but the same captions)."""
    import loadgate
    t = time.time()
    while True:
        free = psutil.virtual_memory().available
        if free >= need:
            return None
        if loadgate.mode()["mode"] == "slow" or time.time() - t >= max_wait:
            if loadgate.commit_free_mb() - need / 2**20 >= loadgate.SLOW_HEADROOM_MB:
                return None
        if time.time() - t >= max_wait:
            return free
        worker.step(jid, f"Waiting for free memory before {phase} ({free / 1e6:.0f} MB free, "
                         f"needs {need / 1e6:.0f} MB)...")
        if jid in worker.cancel_ids:
            raise jobs.Cancelled()
        time.sleep(2)


def free_name(path):
    """Never overwrite: add a time stamp if the name is taken."""
    path = Path(path)
    if not path.exists():
        return path
    stem = path.name[:-len("".join(path.suffixes))] if path.suffixes else path.name
    return path.with_name(f"{stem}_{jobs.stamp()}{''.join(path.suffixes)}")


# ---------------- whisper output -> words ----------------
def read_words(json_file, duration):
    d = json.loads(Path(json_file).read_text("utf-8"))
    words = []
    for seg in d.get("transcription", []):
        text = seg.get("text", "").strip()
        if not text or re.fullmatch(r"[-\W_]+", text) or re.fullmatch(r"[\[(].*[\])]", text):
            continue                                   # empty, "-", [MUSIC], (laughs)
        a, b = seg["offsets"]["from"] / 1000, seg["offsets"]["to"] / 1000
        if a >= duration - 0.05:
            continue
        ps = [t["p"] for t in seg.get("tokens", []) if not t.get("text", "").startswith("[_")]
        words.append({"w": text, "a": round(a, 2), "b": round(min(max(b, a + 0.08), duration), 2),
                      "p": round(min(ps), 2) if ps else None})
    return words


def group_words(words, max_words):
    groups, cur = [], []
    for w in words:
        if cur:
            gap = w["a"] - cur[-1]["b"]
            chars = sum(len(x["w"]) + 1 for x in cur) + len(w["w"])
            if (len(cur) >= max_words or gap > 0.6 or chars > 22
                    or re.search(r"[.!?]$", cur[-1]["w"])):
                groups.append(cur)
                cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


def key_index(group):
    """The word to highlight: shouted/!/? words first, else the longest word that is not a filler word."""
    def clean(w):
        return re.sub(r"[^\w']", "", w).upper()
    for i, w in enumerate(group):
        if w["w"].endswith("!") and clean(w["w"]) not in STOP:
            return i
    best, best_len = None, 0
    for i, w in enumerate(group):
        c = clean(w["w"])
        if c and c not in STOP and len(c) > best_len:
            best, best_len = i, len(c)
    return best


# ---------------- subtitles (ASS) ----------------
def ass_color(hex_rgb, alpha="00"):
    r, g, b = hex_rgb[1:3], hex_rgb[3:5], hex_rgb[5:7]
    return f"&H{alpha}{b}{g}{r}".upper()


def inline_color(hex_rgb):
    """Colour for an inline tag: &HBBGGRR& (no alpha)."""
    return f"&H{hex_rgb[5:7]}{hex_rgb[3:5]}{hex_rgb[1:3]}&".upper()


def ts(sec):
    sec = max(0.0, sec)
    h, m = int(sec // 3600), int(sec % 3600 // 60)
    return f"{h}:{m:02d}:{sec % 60:05.2f}"


def esc(text):
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def make_ass(groups, cfg):
    size = cfg["caption_size"]
    outline = max(3, round(size / 12))
    white = ass_color(cfg["caption_color"])
    c_white, c_hi = inline_color(cfg["caption_color"]), inline_color(cfg["caption_highlight"])
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{cfg.get('caption_font') or FONT},{size},{white},{white},{ass_color(cfg['caption_outline'])},&H64000000,-1,0,0,0,100,100,0,0,1,{outline},0,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for gi, g in enumerate(groups):
        k = key_index(g)
        nxt = groups[gi + 1][0]["a"] if gi + 1 < len(groups) else None
        g_end = g[-1]["b"] + 0.25
        if nxt is not None:
            g_end = min(g_end, nxt) if nxt - g[-1]["b"] < 0.6 else min(g[-1]["b"] + 0.4, nxt)
        # one event per spoken word: words already said are visible, the rest are invisible (layout does not jump)
        for wi, w in enumerate(g):
            a = w["a"]
            b = g[wi + 1]["a"] if wi + 1 < len(g) else g_end
            if b - a < 0.04:
                continue
            parts = []
            for j, x in enumerate(g):
                t = esc(x["w"].upper())
                if j > wi:
                    parts.append("{\\alpha&HFF&}" + t + "{\\alpha&H00&}")
                elif j == k:
                    parts.append("{\\c" + c_hi + "}" + t + "{\\c" + c_white + "}")
                else:
                    parts.append(t)
            text = "{\\pos(540," + str(CAPTION_Y) + ")}" + " ".join(parts)
            lines.append(f"Dialogue: 0,{ts(a)},{ts(b)},Cap,,0,0,0,,{text}")
    return head + "\n".join(lines) + "\n"
