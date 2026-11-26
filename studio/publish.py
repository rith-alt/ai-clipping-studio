"""Names, titles, descriptions, hashtags and the publishing sheet. All local: no AI services, nothing is posted.

  facts(c)            everything known for a clip: streamer, game, times, source link, chat words, x normal, transcript
  make_meta(f)        plain, truthful title / description / hashtags made from those facts only
  clean_stem(c)       file name: <streamer>_<short-title>_<date>[_hook2][_cap]
  rename_family(c)    gives a clip and all its copies (captions / hook versions) clean names; never overwrites
  on_new_clip()       after-clip step: game, transcript, title, clean name
  export_sheet()      one text file for clips that need review (or a date), to paste into Claude chat
  parse_sheet()       reads Claude's answer back, validates it and shows what would change before saving

A "family" is an original clip plus the copies made from it. They share one title, description and hashtags.
"""
import json
import re
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import jobs
import store

GTA6_NAMES = {"grand theft auto vi", "gta vi", "gta 6", "grand theft auto 6"}
LOCK = threading.Lock()                 # one rename at a time


def is_gta6(game):
    return (game or "").strip().lower() in GTA6_NAMES


# ===================== reading what is known about a clip =====================
def read_info(c):
    f = Path(c["path"]).with_suffix(".info.json")
    try:
        return json.loads(f.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def write_info(path, info):
    f = Path(path).with_suffix(".info.json")
    if not Path(path).exists() and not f.exists():
        # the clip is not (or no longer) here: it was renamed/moved. Writing would leave a stray .info.json that
        # makes the next rename add "_2", "_3". Skip it (logged).
        print(f"[publish] info not written: no clip at {path}")
        return False
    f.write_text(json.dumps(info, indent=2, ensure_ascii=False), "utf-8")
    return True


def chat_head(chat_path):
    """streamer + chapters (game per time) from the start of a TwitchDownloader chat file."""
    try:
        with open(chat_path, "rb") as fh:
            head = fh.read(65536).decode("utf-8", "replace")
    except OSError:
        return {}
    out = {}
    m = re.search(r'"chapters":(\[.*?\])\}?,"', head)
    if m:
        try:
            out["chapters"] = json.loads(m.group(1))
        except ValueError:
            pass
    m = re.search(r'"video":\{.*?"game":"((?:[^"\\]|\\.)*)"', head)
    if m:
        out["game"] = json.loads(f'"{m.group(1)}"')
    return out


def vod_game(chat_path, t):
    """The game (Twitch category) at second t of a VOD, from the chat file's chapter list."""
    h = chat_head(chat_path)
    for ch in h.get("chapters") or []:
        a = ch.get("startMilliseconds", 0) / 1000
        if a <= t < a + ch.get("lengthMilliseconds", 0) / 1000:
            return ch.get("gameDisplayName") or ch.get("description") or ""
    return h.get("game", "")


_SPIKE_CACHE = {}


def vod_spike_words(chat_path, t, width=10):
    """Top 10 chat words/emotes in the 10 s spike of a VOD (same word rules and spam limits as Live mode).
    The chat file is read in 4 MB pieces (autovod.spike_words), never loaded whole."""
    key = (str(chat_path), round(t))
    if key not in _SPIKE_CACHE:
        import autovod
        try:
            _SPIKE_CACHE[key] = autovod.spike_words(chat_path, [t], width)[t]
        except (OSError, ValueError):
            return None
    return _SPIKE_CACHE[key]


def transcript_of(c, info=None):
    """(text, words with confidence) from the DB or the transcript file of this clip or its family."""
    info = info if info is not None else read_info(c)
    files = []
    tf = (info.get("captions") or {}).get("transcript_file")
    if tf:
        files.append(Path(c["path"]).with_name(tf))
    files.append(Path(c["path"]).with_suffix(".transcript.json"))
    for f in files:
        try:
            d = json.loads(f.read_text("utf-8"))
            return d.get("text") or "", d.get("words") or []
        except (OSError, ValueError):
            continue
    return c.get("transcript") or "", []


def hms(s):
    return jobs.hms(s)


def facts(c):
    """Everything the sheet and the title maker may use. Only things that were measured or recorded."""
    info = read_info(c)
    root = store.family_root(c) or c
    rinfo = info if root["id"] == c["id"] else read_info(root)
    f = {"id": root["id"], "clip_id": c["id"], "streamer": c["streamer"], "kind": c.get("kind") or "vod",
         "display": info.get("streamer_display_name") or c["streamer"], "duration": c.get("duration")}
    text = c.get("transcript") or root.get("transcript") or ""
    words = []
    if not text:
        for x in [c, root] + store.clip_children(root["id"]):
            text, words = transcript_of(x)
            if text:
                break
    if text and not words:                  # word timings (hooks need them), from the transcript files
        for x in [c, root] + store.clip_children(root["id"]):
            _, words = transcript_of(x)
            if words:
                break
    f["transcript"], f["words"] = text, words
    if f["kind"] == "live":
        ev = info.get("event") or rinfo.get("event") or {}
        f.update(game=info.get("game") or c.get("game") or "", title_src=info.get("stream_title") or "",
                 source=info.get("source_stream_link") or f"https://www.twitch.tv/{c['streamer']}",
                 source_note="live recording (the Twitch VOD timestamp is not known here)",
                 start_local=(info.get("clip_start_utc") and
                              datetime.fromisoformat(info["clip_start_utc"]).astimezone().strftime("%Y-%m-%d %H:%M:%S")),
                 start_utc=info.get("clip_start_utc"), end_utc=info.get("clip_end_utc"),
                 date=datetime.fromtimestamp(c["moment"]).strftime("%Y%m%d"),
                 when=datetime.fromtimestamp(c["moment"]).strftime("%Y%m%d-%H%M"),
                 day=datetime.fromtimestamp(c["moment"]).strftime("%d %b %Y"),
                 x=ev.get("x_normal"), msgs=ev.get("messages_10s"), base=ev.get("normal_10s"),
                 chatters=ev.get("chatters_10s"), top=ev.get("top_chat_words") or [],
                 why=ev.get("why") or "")
    else:
        ses = store.session(c["session_id"]) if c.get("session_id") else None
        t = c.get("moment") or 0
        moms = (ses or {}).get("moments") or []
        mom = next((m for m in moms if m.get("t") == t), None) or             min((m for m in moms if abs((m.get("t") or 0) - t) <= 10), key=lambda m: abs(m["t"] - t), default={})
        created = ((ses or {}).get("info") or {}).get("created_at")
        day = when = date = ""
        if created:
            dt = datetime.fromisoformat(created.replace("Z", "+00:00")).astimezone()
            date, day = dt.strftime("%Y%m%d"), dt.strftime("%d %b %Y")
            when = f"{date}_t{int(t // 3600)}h{int(t // 60 % 60):02d}m{int(t % 60):02d}s"
        spike = vod_spike_words(ses["chat"], t) if ses and ses.get("chat") and Path(ses["chat"]).exists() else None
        game = c.get("game") or (vod_game(ses["chat"], t) if ses and ses.get("chat") else "")
        f.update(game=game, title_src=info.get("vod_title") or "",
                 source=info.get("vod_link") or f"https://www.twitch.tv/videos/{c['vod']}",
                 source_note=f"VOD {c['vod']} at {info.get('clip_start_in_vod') or hms(c.get('start') or 0)}",
                 start_local=f"VOD time {info.get('clip_start_in_vod') or hms(c.get('start') or 0)} to "
                             f"{info.get('clip_end_in_vod') or hms(c.get('end') or 0)} (stream started {created or 'N/A'})",
                 date=date, when=when or datetime.fromtimestamp(c["created"]).strftime("%Y%m%d"), day=day,
                 x=mom.get("score"), msgs=(spike or {}).get("msgs") or mom.get("msgs"), base=None,
                 chatters=(spike or {}).get("chatters"), top=(spike or {}).get("top") or [],
                 why=f"chat-clips-safe.mjs moment: {mom.get('msgs')} messages in 10 s, score {mom.get('score')}x"
                 if mom else "")
    return f


# ===================== title / description / hashtags =====================
FILLER = set("""A AN THE TO IS IT IT'S ITS I I'M IM YOU YOUR AND OF IN ON AT FOR THAT THIS BE ARE WAS WERE AM SO
BUT OR IF WE HE SHE THEY ME MY US OUR HIM HER THEM DO DID DOES DONT DON'T JUST LIKE GOT GET HAVE HAS HAD WITH
FROM UP OUT ABOUT WHAT WHY HOW WHO WHEN THEN THAN THERE HERE CAN WILL WOULD COULD SHOULD GONNA WANNA OH UH UM
YEAH YES NO OK OKAY""".split())


SWEAR = re.compile(r"^(fuck|shit|bitch|cunt|nigg|fag|retard|motherf|dick|pussy|whore|slut)", re.I)


def best_quote(text, words):
    """A short phrase that was really said (from the automatic transcript), or ''."""
    if not text:
        return ""
    low = {re.sub(r"[^\w']", "", w["w"]).lower() for w in words if w.get("p") is not None and w["p"] < 0.45}
    best, best_score = "", 0
    for sent in re.split(r"(?<=[.!?])\s+", text.strip()):
        sent = sent.strip(" -\"'")
        ws = sent.split()
        if not 3 <= len(ws) <= 10 or len(sent) > 60:
            continue
        clean = [re.sub(r"[^\w']", "", w).lower() for w in ws]
        if any(w in low for w in clean):          # whisper was unsure about a word: do not quote it
            continue
        if len(set(clean)) < 0.7 * len(clean):    # "he's really, he's really, he's really": not a good title
            continue
        if any(SWEAR.search(w) for w in clean):    # keep automatic titles plain (captions still show what was said)
            continue
        content = sum(1 for w in clean if w.upper() not in FILLER and len(w) > 2)
        score = content + (3 if sent.endswith("!") else 0) + (1 if sent.endswith("?") else 0)
        if content >= 2 and score > best_score:
            best, best_score = sent, score
    return best


def chat_mood(f):
    """('laugh'|'hype'|'shock'|'sad', words) only if chat was really >= 2x normal and the words are >= 15%."""
    import live
    x, msgs = f.get("x") or 0, f.get("msgs") or 0
    if x < live.SPIKE_X or msgs < 5:
        return None, []
    best = None
    for cat, rx, _ in live.CATEGORIES:
        hits = [(w, n) for w, n in f.get("top") or [] if rx.match(w)]
        share = sum(n for _, n in hits) / max(1, msgs)
        if hits and share >= 0.15 and (best is None or share > best[1]):
            best = (cat, share, hits)
    return (best[0], best[2]) if best else (None, [])


def tag(text):
    t = re.sub(r"[^A-Za-z0-9]", "", text or "").lower()
    return f"#{t}" if 2 <= len(t) <= 40 else ""


def secret_sentence(text, words):
    """A sentence that really contains a tip/secret word (for the Secrets channel), or ''."""
    import channels
    for sent in re.split(r"(?<=[.!?])\s+", (text or "").strip()):
        sent = sent.strip(" -\"'")
        n = len(sent.split())
        if 3 <= n <= 14 and len(sent) <= 80 and channels.SECRET_RE.search(sent) and \
                not any(SWEAR.search(re.sub(r"[^\w']", "", w)) for w in sent.split()):
            return sent
    return ""


def make_meta(f, ch=None):
    """Title / description / hashtags. ch = the clip's channel profile: each channel has its own style, so the
    three pages do not look like copies. Everything still comes only from the transcript, chat and stream info."""
    disp, game = f["display"], (f.get("game") or "").strip()
    quote = best_quote(f.get("transcript"), f.get("words") or [])
    mood, hits = chat_mood(f)
    on = f" ({game})" if game else ""
    if ch:
        return channel_meta(f, ch, disp, game, quote, mood)
    if quote:
        title = f'{disp}: "{quote}"'
    elif mood == "laugh":
        title = f"Chat lost it during {disp}'s stream{on}"
    elif mood == "hype":
        title = f"Chat went wild on {disp}'s stream{on}"
    elif mood == "shock":
        title = f"Chat couldn't believe this: {disp}{on}"
    elif mood == "sad":
        title = f"Chat felt this one: {disp}{on}"
    else:
        spam = next((w for w, n in f.get("top") or []
                     if n >= 5 and n / max(1, f.get("msgs") or 1) >= 0.2 and re.fullmatch(r"[A-Z0-9]{1,14}", w)), "")
        if spam:
            title = f'Chat spammed "{spam}": {disp}{on}'
        else:
            title = f"{disp} {game + ' ' if game else ''}moment, {f.get('day') or 'stream'}".strip()
    title = title[:100]

    lines = [f"{disp} streaming {game or 'live'} on Twitch{', ' + f['day'] if f.get('day') else ''}."]
    if quote:
        lines.append(f'Said in the clip: "{quote}"')
    if f.get("msgs") and f.get("x"):
        top = ", ".join(w for w, _ in (f.get("top") or [])[:5] if w not in ("?", "!"))
        lines.append(f"Chat at that moment: {f['msgs']} messages in 10 s ({f['x']}x normal)"
                     + (f". Most repeated: {top}." if top else "."))
    lines.append(f"Source: {f['source']}")
    lines.append(f"Clip from twitch.tv/{f['streamer']}."
                 + (" Captions are automatic and may contain mistakes." if f.get("transcript") else ""))
    desc = "\n".join(lines)

    import contentkind
    kind = contentkind.detect(game, store.streamer_content_type(f["streamer"]), f.get("transcript"))
    tags = [tag(f["streamer"])] + contentkind.hashtags(kind, game)    # game tags only for that real game
    tags += {"laugh": ["#funny"], "hype": ["#hype"], "shock": ["#reaction"]}.get(mood, [])
    tags += ["#twitch", "#twitchclips"] if f.get("platform", "twitch") == "twitch" else ["#shorts"]
    seen, out = set(), []
    for t in tags:
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return {"title": title, "description": desc, "hashtags": " ".join(out[:10])}


def channel_meta(f, ch, disp, game, quote, mood):
    day = f.get("day") or ""
    st = ch["title_style"]
    secret = secret_sentence(f.get("transcript"), f.get("words") or []) if st == "explain" else ""
    if st == "scene":
        title = f"{game or 'Gameplay'}: cinematic moment from {disp}'s stream" + (f", {day}" if day else "")
        lines = [f"{game or 'Gameplay'} footage from {disp}'s Twitch stream" + (f", {day}." if day else ".")]
    elif st == "quote":
        if quote:
            title = f'"{quote}" | {disp}' + (f" ({game})" if game else "")
        elif mood == "laugh":
            title = f"{disp} had chat laughing" + (f" ({game})" if game else "")
        else:
            title = f"{disp} on stream" + (f" ({game})" if game else "") + (f", {day}" if day else "")
        lines = [f"{disp} on Twitch" + (f", {day}" if day else "") + (f" ({game})." if game else ".")]
        if quote:
            lines.append(f'Said in the clip: "{quote}"')
        if mood == "laugh":
            top = ", ".join(w for w, _ in (f.get("top") or [])[:4])
            lines.append(f"Chat reaction: {f['msgs']} messages in 10 s ({f['x']}x normal): {top}.")
    else:  # explain
        if secret:
            title = f'{disp}: "{secret}"' + (f" ({game})" if game else "")
        elif quote:
            title = f'{disp}: "{quote}"' + (f" ({game})" if game else "")
        else:
            title = f"From {disp}'s {game + ' ' if game else ''}stream" + (f", {day}" if day else "")
        lines = [f"From {disp}'s {game + ' ' if game else ''}stream on Twitch" + (f", {day}." if day else ".")]
        if secret:
            lines.append(f'Explained in the clip: "{secret}"')
        elif quote:
            lines.append(f'Said in the clip: "{quote}"')
    lines.append(f"Source: {f['source']}")
    lines.append(f"Clip from twitch.tv/{f['streamer']}."
                 + (" Captions are automatic and may contain mistakes." if f.get("transcript") else ""))
    import contentkind
    kind = contentkind.detect(game, store.streamer_content_type(f["streamer"]), f.get("transcript"))
    tags = [tag(f["streamer"])]
    if is_gta6(game) and ch.get("gta_hashtags"):
        tags += ch["gta_hashtags"].split()           # the channel's own game-only tags (example: GTA 6)
    else:
        tags += contentkind.hashtags(kind, game)[:2]
    if st == "quote" and mood == "laugh":
        tags.append("#funny")
    tags += ch["hashtags"].split()
    seen, out = set(), []
    for t in tags:
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return {"title": title[:100], "description": "\n".join(lines), "hashtags": " ".join(out[:12])}


# ===================== clean file names =====================
def slug(text, n=40):
    t = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    if len(t) > n:
        t = t[:n].rsplit("-", 1)[0]
    return t or "clip"


def suffix(c):
    """'' for the original, '_hook2' for a hook version, '_cap' for a captioned copy (they can stack)."""
    parts, seen = [], set()
    while c and c.get("parent_id") and c["id"] not in seen:
        seen.add(c["id"])
        if c["variant"] == "captions":
            parts.append("_cap")
        elif c["variant"] == "remake":
            parts.append("_viral" if (read_info(c).get("layout") or {}).get("look") == "viral" else "_styled")
        elif c["variant"] == "recut":
            parts.append("_recut")
        elif c["variant"] == "hook":
            info = read_info(c)
            opts = [h.get("text") for h in info.get("hook_options") or []]
            k = opts.index(info.get("hook_used")) + 1 if info.get("hook_used") in opts else 0
            parts.append(f"_hook{k}" if k else "_alt")
        c = store.clip(c["parent_id"])
    return "".join(reversed(parts))


def clean_stem(c, title, f=None):
    f = f or facts(c)
    who = slug(c["streamer"], 25)
    t = slug(title, 60)
    for p in (who, slug(f.get("display") or "", 25)):
        if t.startswith(p + "-"):
            t = t[len(p) + 1:]                 # the title usually starts with the streamer: do not repeat it
    t = slug(t)
    base = f"{who}_{t}_{f.get('when') or f.get('date') or 'nodate'}"
    return base + suffix(c)


def busy_paths(worker):
    """Files the running job may be reading or writing (renaming them now could break the job)."""
    out = set()
    for _rj in (list(worker.running) if worker else []):
        j = store.job(_rj)
        cid = (j or {}).get("params", {}).get("clip_id")
        if cid and store.clip(cid):
            out.update(x["path"] for x in store.family(store.clip(cid)))
    return out


def rename_clip(c, stem, worker=None, folder=None):
    """Rename (and with folder=..., move) one clip + its info and transcript to <folder>/<stem>.mp4.
    Never overwrites. Returns (new path, message)."""
    src = Path(c["path"])
    folder = Path(folder) if folder else src.parent
    if folder == src.parent and (src.stem == stem or re.fullmatch(re.escape(stem) + r"_\d+", src.stem)):
        return src, ""
    if not store.inside(folder / "x.mp4", store.clips_dir()):
        return src, "target folder is outside the clips folder"
    if not src.exists():
        return src, "file missing"
    if c["path"] in busy_paths(worker):
        return src, "a job is using this file right now; it keeps its name for now"
    with LOCK:
        folder.mkdir(parents=True, exist_ok=True)
        dst = jobs.free_path(folder / (stem + ".mp4"))
        info = read_info(c)
        try:
            src.rename(dst)
        except OSError as e:
            return src, f"could not rename (file open somewhere?): {e.strerror or e}"
        old_info = src.with_suffix(".info.json")
        if old_info.exists():
            try:
                old_info.rename(dst.with_suffix(".info.json"))
            except OSError:
                pass
        old_tr = src.with_suffix(".transcript.json")
        if old_tr.exists() and not dst.with_suffix(".transcript.json").exists():
            try:
                old_tr.rename(dst.with_suffix(".transcript.json"))
            except OSError:
                pass
        for suf in (".transcript_original.txt", ".transcript_english.txt", "_postpack.txt", "_card.jpg"):   # sidecar files
            old = src.with_name(src.stem + suf)
            if old.exists() and not dst.with_name(dst.stem + suf).exists():
                try:
                    old.rename(dst.with_name(dst.stem + suf))
                except OSError:
                    pass
        if folder != src.parent:                  # thumbnails keep their names, they move with the clip
            pk = info.get("post_pack") or {}
            for th in pk.get("thumbs") or []:
                f = src.parent / th["file"]
                if f.exists() and not (folder / th["file"]).exists():
                    try:
                        f.rename(folder / th["file"])
                    except OSError:
                        pass
        info.setdefault("original_file_name", src.name)
        info["file_name"] = dst.name
        cap = info.get("captions")
        if cap and cap.get("transcript_file") and folder != src.parent:
            extra_tr = src.parent / cap["transcript_file"]
            if extra_tr.exists() and extra_tr.name != old_tr.name:
                target = jobs.free_path(folder / extra_tr.name) if (folder / extra_tr.name).exists() else folder / extra_tr.name
                try:
                    extra_tr.rename(target)
                    cap["transcript_file"] = target.name
                except OSError:
                    pass
        if cap and cap.get("transcript_file") and not dst.with_name(cap["transcript_file"]).exists():
            parent = store.clip(c["parent_id"]) if c.get("parent_id") else None
            if parent and Path(parent["path"]).with_suffix(".transcript.json").exists():
                cap["transcript_file"] = Path(parent["path"]).with_suffix(".transcript.json").name
        write_info(dst, info)
        store.update_clip(c["id"], path=str(dst.resolve()), orig_name=c.get("orig_name") or src.name)
        # children that point at this file's transcript by name
        for ch in store.clip_children(c["id"], "captions"):
            ci = read_info(ch)
            if (ci.get("captions") or {}).get("transcript_file") == old_tr.name:
                ci["captions"]["transcript_file"] = dst.with_suffix(".transcript.json").name
                ci["captioned_from"] = dst.name
                write_info(ch["path"], ci)
    return dst, ""


def set_family_meta(c, meta, source, worker=None):
    """Save title/description/hashtags on a clip and all its copies, and give them clean names."""
    fam = store.family(c)
    root = fam[0]
    f = facts(root)
    notes = []
    for x in fam:
        store.update_clip(x["id"], title=meta["title"], description=meta["description"], hashtags=meta["hashtags"],
                          title_src=source, game=f.get("game") or x.get("game"),
                          transcript=x.get("transcript") or f.get("transcript") or None)
        x = store.clip(x["id"])
        info = read_info(x)
        info.update(title=meta["title"], description=meta["description"], hashtags=meta["hashtags"],
                    title_made_by={"auto": "studio (local rules, from transcript + chat)", "manual": "you (Library)",
                                   "pasted": "pasted publishing sheet"}.get(source, source))
        info.setdefault("original_file_name", Path(x["path"]).name)
        write_info(x["path"], info)
        _, msg = rename_clip(x, clean_stem(x, meta["title"], f), worker)
        if msg:
            notes.append(f"{Path(x['path']).name}: {msg}")
    return notes


def refresh_auto(c, worker=None):
    """Make the automatic title again (e.g. once the transcript exists) unless you edited it."""
    fam = store.family(c)
    if any(x.get("title_src") in ("manual", "pasted") for x in fam):
        root = next(x for x in fam if x.get("title_src") in ("manual", "pasted"))
        return set_family_meta(c, {k: root[k] or "" for k in ("title", "description", "hashtags")},
                               root["title_src"], worker)
    import channels
    ch = channels.channel(fam[0].get("channel"))
    if channels.look_of(fam[0].get("channel")) == "viral":      # short title (<= 60), 3-5 hashtags, credit
        import viral
        return set_family_meta(c, viral.make_meta(facts(fam[0]), ch, viral.grounded_hook(fam[0])), "auto", worker)
    return set_family_meta(c, make_meta(facts(fam[0]), ch), "auto", worker)


def on_new_clip(worker, cid):
    """After-clip step (runs before captions are queued): transcript from the family, title, clean name."""
    c = store.clip(cid)
    if not c:
        return
    if c.get("parent_id") and not c.get("transcript"):
        p = store.family_root(c)
        if p and p.get("transcript") and c["variant"] == "captions":
            store.update_clip(cid, transcript=p["transcript"])
    refresh_auto(c, None)          # runs inside the job that made the clip, so its files are free


def on_transcript(worker, cid, text):
    """Captions finished: keep the transcript on the original and the captioned copy, then update titles."""
    c = store.clip(cid)
    if not c:
        return
    for x in store.family(c):
        if not x.get("transcript"):
            store.update_clip(x["id"], transcript=text)
    try:
        import channels                # the transcript can make the channel clearer (e.g. "did you know")
        channels.on_new_clip(worker, (store.family_root(c) or c)["id"])
    except Exception as e:
        print(f"[publish] channel suggestion failed: {e}")
    refresh_auto(store.clip(cid), None)   # runs at the end of the caption job, which no longer uses the files
    try:
        import hooks_v2                    # the transcript can support new hook options (quotes, tips)
        hooks_v2.after_clip(worker, (store.family_root(store.clip(cid)) or store.clip(cid))["id"])
    except Exception as e:
        print(f"[publish] hook options update failed: {e}")


# ===================== one-time upgrade of existing clips =====================
def migrate(worker=None):
    """Give old clips families (captioned copy / hook version -> original), 'Needs review', titles and clean names.
    Runs once (setting 'names_v1'). Files are renamed, never overwritten or deleted; old names go in the info file."""
    if store.get_setting("names_v1"):
        return None
    done, notes = 0, []
    allc = store.clips()
    by_name = {Path(c["path"]).name: c for c in allc}
    for c in allc:
        p = Path(c["path"])
        info = read_info(c)
        upd = {}
        if c.get("review") in ("", None):
            upd["review"] = "needs_review"
        if not c.get("variant") and not c.get("parent_id"):
            src = info.get("remade_from") or ""
            if src and src in by_name:
                upd.update(variant="hook", parent_id=by_name[src]["id"])
                if "captions" in info:            # old bug: a hook version copied the captions info of its source
                    info.pop("captions", None)
                    info.pop("captioned_from", None)
                    write_info(p, info)
            elif info.get("captioned_from") and info["captioned_from"] in by_name:
                upd.update(variant="captions", parent_id=by_name[info["captioned_from"]]["id"])
        if upd:
            store.update_clip(c["id"], **upd)
    # hook versions of captioned copies belong to the original
    for c in store.clips():
        if c["variant"] == "hook":
            root = store.family_root(c)
            if root and root["id"] != c["parent_id"]:
                store.update_clip(c["id"], parent_id=root["id"])
    # transcripts
    for c in store.clips():
        if c.get("transcript"):
            continue
        text, _ = transcript_of(c)
        if text:
            store.update_clip(c["id"], transcript=text)
            if c["variant"] == "captions" and c.get("parent_id"):
                par = store.clip(c["parent_id"])
                if par and not par.get("transcript"):
                    store.update_clip(par["id"], transcript=text)
    roots = [c for c in store.clips() if not c.get("parent_id")]
    for c in roots:
        if not Path(c["path"]).exists():
            continue
        notes += refresh_auto(c, worker)
        done += 1
    store.set_setting("names_v1", True)
    store.log_recovery("job", f"Library upgrade: {done} clip families got titles, descriptions, hashtags and clean "
                              f"file names (old names kept in each .info.json)."
                       + (f" Not renamed: {len(notes)}." if notes else ""))
    return done, notes


# ===================== publishing sheet =====================
SHEET_HELP = """INSTRUCTIONS FOR CLAUDE
Below are short Twitch clips that still need review. For each clip, write a better TITLE, DESCRIPTION and HASHTAGS.
Rules: use only the facts in this sheet. Do not invent events, scores, wins, reactions or people that are not in
the transcript or the chat words. The transcript is automatic speech recognition and can be wrong. Keep the credit to
the streamer and the source link in the description. Use #gta6 only if "Game" is Grand Theft Auto VI.
Titles: max 100 characters. Hashtags: max 15, each like #word (letters, numbers, _).

REPLY IN EXACTLY THIS FORMAT (one block per clip, keep the ID number):

=== CLIP <ID> ===
TITLE: <one line>
DESCRIPTION: <one or more lines>
HASHTAGS: #tag1 #tag2 #tag3
"""


def channel_help():
    import channels
    out = ["MY CHANNELS (write each clip in the style of ITS channel; the three pages must not look like copies)"]
    for ch in channels.all_channels():
        out += [f"- {ch['name']}: {ch['profile']}", f"  Tone: {ch['tone']}",
                f"  Hashtags: {ch['hashtags']} (GTA tags only if the game is GTA 6: {ch['gta_hashtags']})"]
    out.append("- You may add a line  CHANNEL: <channel name or Unsorted>  to a block to suggest a channel. "
               "Every clip belongs to ONE channel only.")
    return "\n".join(out) + "\n"


def sheet_families(mode, day=None):
    fams, seen = [], set()
    for c in sorted(store.clips(), key=lambda x: x["id"]):
        root = store.family_root(c)
        if not root or root["id"] in seen:
            continue
        fam = store.family(root)
        if mode == "review" and not any(x.get("review") != "reviewed" for x in fam):
            continue
        if mode == "date":
            f_day = datetime.fromtimestamp(root.get("moment") if root.get("kind") == "live" else root["created"])
            if f_day.strftime("%Y-%m-%d") != day:
                continue
        if not any(Path(x["path"]).exists() for x in fam):
            continue
        seen.add(root["id"])
        fams.append(fam)
    return fams


def export_sheet(mode="review", day=None):
    if mode == "date" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        raise store.Bad("Pick a date.")
    fams = sheet_families(mode, day)
    if not fams:
        raise store.Bad("No clips match (nothing that needs review" + (f" on {day}" if mode == "date" else "") + ").")
    now = datetime.now()
    out = ["AI CLIPPING STUDIO: PUBLISHING SHEET",
           f"Made {now:%Y-%m-%d %H:%M}. {len(fams)} clip(s): "
           + ("all that need review." if mode == "review" else f"clips from {day}."),
           "Nothing has been posted. Every clip stays 'Needs review' until it is approved in the Library.", "",
           SHEET_HELP, channel_help(), "=" * 70, ""]
    for fam in fams:
        root = fam[0]
        best = next((x for x in fam if x["variant"] == "captions" and Path(x["path"]).exists()), root)
        f = facts(best)
        files = ", ".join(f"#{x['id']} {Path(x['path']).name}"
                          + (" (captions)" if "_cap" in suffix(x) else "") for x in fam if Path(x["path"]).exists())
        top = ", ".join(f"{w} ({n})" for w, n in (f.get("top") or [])[:10]) or "N/A"
        xs = (f"{f['x']}x normal" if f.get("x") is not None else "N/A")
        if f.get("msgs"):
            xs += f" ({f['msgs']} messages in 10 s" + (f" vs normal {f['base']}" if f.get("base") is not None else "") + ")"
        import channels
        ch = channels.channel(root.get("channel"))
        hint = channels.hint_of(root) or {}
        out += [f"=== CLIP {root['id']} ===",
                f"Channel: {ch['name'] if ch else 'UNSORTED (not chosen yet; suggest a channel)'}"
                + (f" (chosen by: {root.get('channel_src') or 'N/A'})" if ch else ""),
                (f"Why this channel: chosen by you (the studio's own suggestion was: {hint.get('reason') or 'N/A'})"
                 if root.get("channel_src") == "manual" else f"Why this channel: {hint.get('reason') or 'N/A'}"),
                f"Streamer: {f['display']} (twitch.tv/{f['streamer']})",
                f"Game (Twitch category): {f.get('game') or 'N/A'}",
                f"Stream title: {f.get('title_src') or 'N/A'}",
                f"Timestamp: {f.get('start_local') or 'N/A'}" + (f" (UTC {f['start_utc']})" if f.get("start_utc") else ""),
                f"Source link: {f['source']} ({f['source_note']})",
                f"Clip length: {f['duration']:.1f} s" if f.get("duration") else "Clip length: N/A",
                f"x normal (chat spike): {xs}",
                f"Top chat words/emotes in the spike: {top}",
                f"Why it was clipped: {f.get('why') or 'N/A'}",
                f"Files: {files}",
                "Transcript (automatic, may contain mistakes):",
                f"  {f['transcript']}" if f.get("transcript") else "  (none yet: no captions made for this clip)",
                f"Current title: {best.get('title') or ''}",
                "Current description:",
                *[f"  {ln}" for ln in (best.get("description") or "").splitlines()],
                f"Current hashtags: {best.get('hashtags') or ''}",
                ""]
    text = "\n".join(out)
    folder = store.clips_dir() / "publishing_sheets"
    folder.mkdir(parents=True, exist_ok=True)
    path = jobs.free_path(folder / f"publishing_sheet_{now:%Y%m%d-%H%M%S}.txt")
    path.write_text(text, "utf-8")
    return {"text": text, "file": str(path), "name": path.name, "clips": len(fams)}


HASHTAG_RE = re.compile(r"^#[^\W][\w]{0,49}$")


def parse_sheet(text):
    """Read pasted text. Returns {"items": [...], "errors": [...]} without saving anything."""
    if not isinstance(text, str) or not text.strip():
        raise store.Bad("Paste the text first.")
    if len(text) > 400_000:
        raise store.Bad("That text is too long.")
    import textsafe
    text = textsafe.clean(text, multiline=True)        # bug 2: invisible characters never saved or posted
    blocks = re.split(r"^\s*=+\s*CLIP\s+#?(\d+)\s*=+\s*$", text, flags=re.M | re.I)
    errors, items, seen = [], [], set()
    if len(blocks) < 3:
        raise store.Bad("No '=== CLIP <ID> ===' blocks found. Paste the answer in the format from the sheet.")
    for i in range(1, len(blocks), 2):
        cid, body = int(blocks[i]), blocks[i + 1]
        errs, warns = [], []
        if cid in seen:
            errors.append(f"Clip {cid} appears twice. Keep one block per clip.")
            continue
        seen.add(cid)
        c = store.clip(cid)
        if not c:
            errors.append(f"Clip {cid}: no clip with this ID in the Library.")
            continue
        fields, cur = {}, None
        for ln in body.split("\n"):
            m = re.match(r"^\s*\**\s*(TITLE|DESCRIPTION|HASHTAGS|CHANNEL)\s*\**\s*:\s*(.*)$", ln, re.I)
            if m:
                cur = m.group(1).upper()
                fields[cur] = [m.group(2)]
            elif cur:
                fields[cur].append(ln)
        title = " ".join(x.strip() for x in fields.get("TITLE", [])).strip()
        if len(title) > 1 and title[0] == title[-1] == '"' and title.count('"') == 2:
            title = title[1:-1].strip()           # "whole title in quotes" -> title (quotes inside are kept)
        desc = "\n".join(fields.get("DESCRIPTION", [])).strip()
        tags_raw = " ".join(fields.get("HASHTAGS", [])).strip()
        ch_raw = " ".join(fields.get("CHANNEL", [])).strip().lower()
        new_ch = "keep"
        if ch_raw:
            import channels
            match = [x for x in channels.all_channels()
                     if ch_raw in (x["name"].lower(), str(x["id"])) or ch_raw in x["name"].lower().split()
                     or x["name"].lower().endswith(ch_raw)]
            if ch_raw == "unsorted":
                new_ch = None
            elif len(match) == 1:
                new_ch = match[0]["id"]
            else:
                errs.append(f"CHANNEL '{ch_raw}' is not one of your channels.")
        if not title:
            errs.append("TITLE is missing.")
        elif len(title) > 100:
            errs.append(f"TITLE is {len(title)} characters (max 100).")
        if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", title + desc):
            errs.append("Contains control characters.")
        if not desc:
            errs.append("DESCRIPTION is missing.")
        elif len(desc) > 2200:
            errs.append(f"DESCRIPTION is {len(desc)} characters (max 2200).")
        tags = []
        for t in re.split(r"[\s,]+", tags_raw):
            if not t:
                continue
            if not t.startswith("#"):
                t = "#" + t
            if not HASHTAG_RE.match(t):
                errs.append(f"Hashtag '{t}' is not valid (letters, numbers and _ only).")
            elif t.lower() not in {x.lower() for x in tags}:
                tags.append(t)
        if not tags and not errs:
            errs.append("HASHTAGS is missing.")
        if len(tags) > 15:
            errs.append(f"{len(tags)} hashtags (max 15).")
        root = store.family_root(c)
        f = facts(root)
        if not is_gta6(f.get("game")):
            bad = [t for t in tags if t.lower() in ("#gta6", "#gtavi", "#gta", "#grandtheftauto", "#grandtheftautovi")]
            if bad:
                tags = [t for t in tags if t not in bad]
                warns.append(f"Removed {' '.join(bad)}: this clip's game is '{f.get('game') or 'unknown'}', not GTA 6.")
        fam = store.family(root)
        meta = {"title": title, "description": desc, "hashtags": " ".join(tags)}
        import channels as _ch
        old_ch = _ch.channel(root.get("channel"))
        items.append({"id": root["id"], "asked_id": cid, "errors": errs, "warnings": warns, "new": meta,
                      "channel_old": old_ch["name"] if old_ch else "Unsorted",
                      "channel_new": ("Unsorted" if new_ch is None else _ch.channel(new_ch)["name"])
                      if new_ch != "keep" else None, "channel_id": new_ch,
                      "old": {k: root.get(k) or "" for k in ("title", "description", "hashtags")},
                      "files": [{"id": x["id"], "old": Path(x["path"]).name,
                                 "new": clean_stem(x, title, f) + ".mp4" if title else None} for x in fam],
                      "streamer": root["streamer"]})
    return {"items": items, "errors": errors}


def apply_sheet(text, worker=None):
    res = parse_sheet(text)
    saved, skipped, notes = [], [], []
    for it in res["items"]:
        if it["errors"]:
            skipped.append(it["id"])
            continue
        c = store.clip(it["id"])
        if it["channel_id"] != "keep":
            import channels
            notes += channels.assign(c, it["channel_id"], "manual", "set by pasted publishing sheet", worker)
            c = store.clip(it["id"])
        notes += set_family_meta(c, it["new"], "pasted", worker)
        saved.append(it["id"])
    store.log_recovery("job", f"Publishing sheet pasted back: saved {len(saved)} clip(s)"
                              + (f", skipped {len(skipped)} with errors" if skipped else "") + ".")
    return {"saved": saved, "skipped": skipped, "notes": notes, "errors": res["errors"]}
