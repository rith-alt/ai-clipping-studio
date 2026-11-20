"""Clip old content (2026-11-19): live recordings you already have, past Twitch VODs and past YouTube videos.

Pick streamers (ticked on the "Clip old content" page; only streamers with "Permission confirmed"), and/or paste
Twitch VOD / YouTube video links. Every moment is scored with the post-worthy score BEFORE anything is rendered:
  >= 70  -> a clip, through the normal pipeline (smart length, layout pick, hook, captions, sync check, upload copy),
            "Needs review". No limit on how many.
  <  70  -> nothing rendered; the score and reason go to the "Not made" list.
Sources:
  rec   your live recordings: the saved per-10 s chat counts (studio_data/live_chat) give the candidate moments,
        the video is copied out of the recording (same as live clips).
  vod   Twitch VOD: the chat is downloaded first, chat spikes are the candidates, and only each moment's time range
        is downloaded (TwitchDownloaderCLI -b/-e). Never the whole VOD.
  yt    YouTube video: there is no chat, so the low-bitrate AUDIO track is downloaded to find loud moments, then only
        each moment's time range of the video is downloaded (yt-dlp --download-sections).
Safety: one item at a time (a heavy job in the shared queue, low priority so live clips go first); before every item
free RAM and free disk are checked and the run waits with a clear message while either is low; Pause / Resume;
nothing is ever deleted by this module (only its own temporary pieces) and nothing is posted.
"""
import json
import re
import shutil
import statistics
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import psutil

import jobs
import store

MIN_SCORE = 70
REC_X = 2.5             # recordings: a 10 s chat bucket this many times the normal level is a candidate
CHAT_X = 2.0            # VODs: same idea on the downloaded chat
YT_DB = 6.0             # YouTube: loudness this many dB over the video's normal level
GAP = 90                # seconds between two candidates of the same source
MAX_CANDS = 150         # per source (a safety cap on how many moments are CHECKED; clips made are not capped)
DEFAULTS = {"old_selected": [], "old_paused": False, "old_min_free_mb": 700, "old_min_disk_gb": 3,
            "old_vod_days": 14, "old_vods_per_streamer": 5, "old_run": 0}
DONE = ("made", "not_made", "skipped", "failed", "cancelled")


def cfg():
    return {k: store.get_setting(k, v) for k, v in DEFAULTS.items()}


# ===================== items (the queue of this feature) =====================
def init_db():
    with store.connect() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS old_items (id INTEGER PRIMARY KEY AUTOINCREMENT, run INTEGER,
            kind TEXT, streamer TEXT, source TEXT, t REAL, title TEXT, status TEXT, score REAL, reason TEXT,
            clip_id INTEGER, job_id INTEGER, data TEXT DEFAULT '{}', created REAL, updated REAL)""")


def _item(r):
    d = dict(r)
    d["data"] = json.loads(d.get("data") or "{}")
    return d


def items(run=None, status=None):
    q, a = "SELECT * FROM old_items WHERE 1=1", []
    if run is not None:
        q += " AND run=?"
        a.append(run)
    if status:
        q += " AND status=?"
        a.append(status)
    with store.connect() as con:
        return [_item(r) for r in con.execute(q + " ORDER BY id", a)]


def item(iid):
    with store.connect() as con:
        r = con.execute("SELECT * FROM old_items WHERE id=?", (iid,)).fetchone()
    return _item(r) if r else None


def add_item(run, kind, streamer, source, t=None, title="", data=None):
    with store._lock, store.connect() as con:
        cur = con.execute("INSERT INTO old_items (run, kind, streamer, source, t, title, status, data, created, updated)"
                          " VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)",
                          (run, kind, streamer, source, t, title, json.dumps(data or {}, ensure_ascii=False),
                           time.time(), time.time()))
        return cur.lastrowid


def update_item(iid, **f):
    if "data" in f:
        f["data"] = json.dumps(f["data"], ensure_ascii=False)
    f["updated"] = time.time()
    with store._lock, store.connect() as con:
        con.execute(f"UPDATE old_items SET {', '.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), iid))


def _exists(kind, source, t):
    with store.connect() as con:
        q = "SELECT 1 FROM old_items WHERE kind=? AND source=? AND status IN ('queued','running','made')"
        rows = con.execute(q + (" AND abs(t-?)<?" if t is not None else ""),
                           (kind, source, t, GAP / 2) if t is not None else (kind, source)).fetchone()
    return rows is not None


# ===================== who may be clipped =====================
def streamer_rows():
    """Every streamer on the Streamers page (not archived), with whether it can be ticked."""
    sel = set(cfg()["old_selected"])
    out = []
    for s in store.all_streamers():
        if not s["username"] or s.get("archived"):
            continue
        out.append({"username": s["username"], "display": s.get("display_name") or s["username"],
                    "platform": s.get("platform") or "twitch", "permission": bool(s["permission"]),
                    "ticked": s["username"] in sel and bool(s["permission"])})
    return out


def allowed(name):
    """Ticked, still on the Streamers page, permission confirmed."""
    return bool(name) and name in set(cfg()["old_selected"]) and store.has_permission(name)


def why_not(name):
    s = store.streamer_by_name(name) if name else None
    if not s or s.get("archived"):
        return f"{name or 'this creator'} is not on your Streamers page (removed or archived)"
    if not s["permission"]:
        return f"permission for {name} is not confirmed"
    return f"{name} is not ticked"


# ===================== candidates =====================
def rec_candidates(name):
    """Chat spikes saved while recording (10 s buckets, no usernames) that the recordings cover. [(t, bucket)]."""
    import live
    folder = live.LIVE_CHAT_DIR
    rows = []
    for f in sorted(folder.glob(f"{name}_*.jsonl")) if folder.is_dir() else []:
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    b = json.loads(line)
                except ValueError:
                    continue
                if b.get("warm") and (b.get("x") or 0) >= REC_X and (b.get("n") or 0) >= 5:
                    rows.append(b)
    rows.sort(key=lambda b: -(b.get("x") or 0))
    picked = []
    for b in rows:
        if len(picked) >= MAX_CANDS:
            break
        if any(abs(b["t"] - p["t"]) < GAP for p in picked):
            continue
        if not live.plan_segments(name, b["t"] - 20, b["t"] + 20):      # the recording was not running then
            continue
        picked.append(b)
    made = [c["moment"] for c in store.clips() if c["streamer"] == name and c.get("kind") == "live"
            and not c.get("parent_id")]
    return sorted([b for b in picked if not any(abs(b["t"] - m) < 45 for m in made)], key=lambda b: b["t"])


def parse_links(text):
    """[(kind, id_or_url)] from pasted lines. Unknown lines are reported."""
    out, bad = [], []
    for line in (text or "").splitlines():
        t = line.strip()
        if not t:
            continue
        m = re.search(r"twitch\.tv/videos/(\d{6,12})", t, re.I)
        if m:
            out.append(("vod", m.group(1)))
            continue
        m = re.search(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|live/|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})", t)
        if m:
            out.append(("yt", f"https://www.youtube.com/watch?v={m.group(1)}"))
            continue
        bad.append(t[:80])
    return out, bad


def yt_owner(url):
    """Which streamer on your page a YouTube video belongs to (yt-dlp reads the page; nothing is downloaded)."""
    import sources
    if not sources.YTDLP.exists():
        return None, "yt-dlp is not installed"
    try:
        r = subprocess.run([str(sources.YTDLP), "--no-playlist", "--skip-download", "--print",
                            "%(channel_id)s|%(uploader_id)s|%(channel)s|%(duration)s|%(title)s", url],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
                           creationflags=jobs.NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError) as e:
        return None, f"could not read the video page ({e})"
    line = (r.stdout or "").strip().splitlines()
    if r.returncode != 0 or not line:
        return None, "YouTube did not return this video (private, removed or blocked?)"
    cid, upl, chan, dur, title = (line[-1].split("|", 4) + [""] * 5)[:5]
    keys = {x.lower() for x in (cid, upl, upl.lstrip("@"), chan) if x and x != "NA"}
    for s in store.all_streamers():
        if (s.get("platform") or "") != "youtube" or not s["username"]:
            continue
        u = s["username"].lower()
        names = {u, u.lstrip("@"), u.replace("yt-", ""), (s.get("display_name") or "").lower()}
        src = (s.get("source") or "").lower()
        if names & keys or any(k and k in src for k in keys if len(k) > 3):
            return {"streamer": s["username"], "title": title, "duration": float(dur) if dur not in ("", "NA") else 0}, ""
    return None, f"the channel '{chan or upl}' is not on your Streamers page"


# ===================== starting a run =====================
def start_run(selected, links, use_recordings=True, use_vods=True):
    """Build the item list. Returns (run id, summary lines). Cheap: no downloads here."""
    import autovod
    run = int(cfg()["old_run"]) + 1
    store.set_setting("old_run", run)
    store.set_setting("old_selected", list(selected))
    store.set_setting("old_paused", False)
    notes, n_rec, n_vod, n_link = [], 0, 0, 0
    for name in selected:
        if not allowed(name):
            notes.append(f"Skipped {name}: {why_not(name)}.")
            continue
        s = store.streamer_by_name(name)
        if use_recordings:
            for b in rec_candidates(name):
                if _exists("rec", name, b["t"]):
                    continue
                add_item(run, "rec", name, name, b["t"], f"{name} recording at {datetime.fromtimestamp(b['t']):%d %b %H:%M}",
                         {"bucket": b})
                n_rec += 1
        if use_vods and (s.get("platform") or "twitch") == "twitch":
            av = autovod.settings()
            if not autovod.HELIX.ready(av):
                notes.append(f"{name}: finding recent VODs by itself needs a free Twitch developer key (Auto VOD "
                             "settings), which is not set. Skipped; paste VOD links instead.")
            else:
                try:
                    users = autovod.HELIX.get(av, "users", login=name).get("data") or []
                    vids = autovod.HELIX.get(av, "videos", user_id=users[0]["id"], type="archive",
                                             first=int(cfg()["old_vods_per_streamer"])).get("data") if users else []
                    cutoff = time.time() - int(cfg()["old_vod_days"]) * 86400
                    for v in vids or []:
                        created = datetime.fromisoformat(v["created_at"].replace("Z", "+00:00")).timestamp()
                        if created >= cutoff and not _exists("vod", v["id"], None):
                            add_item(run, "vod", name, v["id"], None, v.get("title") or f"VOD {v['id']}")
                            n_vod += 1
                except Exception as e:
                    notes.append(f"{name}: could not list VODs ({str(e)[:120]}).")
    parsed, bad = parse_links(links)
    for kind, src in parsed:
        if _exists(kind, src, None):
            notes.append(f"Already in the list: {src}.")
            continue
        add_item(run, kind, "", src, None, f"Pasted link {src}")      # owner is checked when it runs
        n_link += 1
    for b in bad:
        notes.append(f"Not a Twitch VOD or YouTube video link: {b}")
    total = len(items(run))
    notes.insert(0, f"{total} item(s) to do: {n_rec} recording moment(s), {n_vod} VOD(s), {n_link} pasted link(s). "
                    "VODs and links add their moments when their chat/audio has been read.")
    store.set_setting("old_last_notes", notes)
    return run, notes


# ===================== the manager (one item at a time) =====================
class OldContent:
    LOOP = 3

    def __init__(self, worker):
        self.worker = worker
        self.msg = ""
        self.wake = threading.Event()

    def start(self):
        init_db()
        threading.Thread(target=self._loop, daemon=True, name="oldcontent").start()

    def _loop(self):
        while True:
            try:
                self._step()
            except Exception as e:
                self.msg = f"Problem: {e} (trying again)"
                print(f"[oldcontent] {e}")
            self.wake.wait(self.LOOP)
            self.wake.clear()

    def _low(self):
        import loadgate
        why = loadgate.idle_reason(self.worker, "old_cut")
        if why:
            return f"Waiting for an idle PC ({why}). Carries on by itself."
        c = cfg()
        free = psutil.virtual_memory().available / 1e6
        if free < c["old_min_free_mb"]:
            return f"Waiting: only {free:.0f} MB RAM free (needs {c['old_min_free_mb']} MB). Carries on by itself."
        for label, path in (("clips", store.clips_dir()), ("recordings", store.rec_dir())):
            try:
                gb = shutil.disk_usage(path if Path(path).exists() else Path(path).anchor).free / 1e9
            except OSError:
                continue
            if gb < c["old_min_disk_gb"]:
                return (f"Waiting: only {gb:.1f} GB free on the {label} drive (needs {c['old_min_disk_gb']} GB). "
                        "Free some space; nothing is deleted by the studio. Carries on by itself.")
        return ""

    def _step(self):
        c = cfg()
        run = int(c["old_run"])
        cur = [i for i in items(run) if i["status"] == "running"]
        for i in cur:                                  # the job of the running item finished?
            j = store.job(i["job_id"]) if i["job_id"] else None
            if j and j["status"] in ("queued", "running"):
                self.msg = f"Working on: {i['title']}"
                return
            if i["status"] == "running":
                fresh = item(i["id"])
                if fresh["status"] == "running":       # the job ended without saying (cancelled / failed / crash)
                    st = (j or {}).get("status")
                    update_item(i["id"], status="cancelled" if st == "cancelled" else "failed",
                                reason=(j or {}).get("message") or "the job stopped")
        if c["old_paused"]:
            self.msg = "Paused. Press Resume to carry on."
            return
        todo = [i for i in items(run) if i["status"] == "queued"]
        if not todo:
            self.msg = "Nothing waiting." if items(run) else ""
            return
        low = self._low()
        if low:
            self.msg = low
            return
        i = todo[0]
        if i["streamer"] and not allowed(i["streamer"]):
            update_item(i["id"], status="skipped", reason=why_not(i["streamer"]))
            self.wake.set()
            return
        kind = "old_prep" if i["kind"] in ("vod", "yt") and i["t"] is None else "old_cut"
        jid = self.worker.submit(kind, f"Old content: {i['title']}", {"item": i["id"]}, prio=jobs.LOW)
        update_item(i["id"], status="running", job_id=jid)
        self.msg = f"Working on: {i['title']}"

    def status(self):
        c = cfg()
        run = int(c["old_run"])
        its = items(run)
        done = sum(1 for i in its if i["status"] in DONE)
        made = sum(1 for i in its if i["status"] == "made")
        nm = sorted([i for i in items(status="not_made")], key=lambda i: -(i["score"] or 0))[:200]
        return {"streamers": streamer_rows(), "paused": bool(c["old_paused"]), "run": run,
                "total": len(its), "done": done, "made": made, "message": self.msg,
                "notes": store.get_setting("old_last_notes", []),
                "items": [{k: i[k] for k in ("id", "kind", "streamer", "title", "status", "score", "reason", "clip_id")}
                          for i in its[-60:]],
                "counts": {s: sum(1 for i in its if i["status"] == s) for s in ("queued", "running") + DONE},
                "not_made": [{k: i[k] for k in ("id", "kind", "streamer", "title", "score", "reason", "updated")}
                             for i in nm],
                "min_score": MIN_SCORE, "limits": {"ram_mb": c["old_min_free_mb"], "disk_gb": c["old_min_disk_gb"]}}


# ===================== jobs (run in the shared one-at-a-time queue) =====================
def _owner_check(i, name):
    if not allowed(name):
        update_item(i["id"], status="skipped", streamer=name or "", reason=why_not(name))
        return False
    return True


def prep_job(worker, jid, p):
    """VOD: final check, chat download, chat spikes -> moments. YouTube: owner, audio track, loud moments."""
    i = item(p["item"])
    if not i:
        raise jobs.Fail("That old-content item is gone.")
    if i["kind"] == "vod":
        return _prep_vod(worker, jid, i)
    return _prep_yt(worker, jid, i)


def _prep_vod(worker, jid, i):
    import autovod
    import live
    vod = i["source"]
    worker.step(jid, "Checking the VOD with Twitch...")
    info, err = autovod.tdl_info(vod)
    if not info:
        update_item(i["id"], status="failed", reason=err)
        return "done", err, {}
    name = info["owner"]
    if not _owner_check(i, name):
        return "done", f"Skipped: {why_not(name)}.", {}
    if info["status"] != "RECORDED":
        update_item(i["id"], status="skipped", streamer=name, reason="the broadcast is still running (not final)")
        return "done", "Skipped: broadcast still running.", {}
    chat = store.CHATS / f"{vod}.json"
    ci = autovod.chat_info(chat) if chat.exists() else None
    if not ci or ci["login"] != name or ci["length"] < info["length"] - 120:
        store.CHATS.mkdir(parents=True, exist_ok=True)
        part = store.CHATS / f"{vod}.downloading.json"
        part.unlink(missing_ok=True)
        worker.step(jid, "Downloading the chat first (the video is not downloaded)...")
        code, lines = worker.run(jid, [store.TDL, "chatdownload", "--id", vod, "-o", part, "--banner", "false"],
                                 step="Chat download: ")
        if code != 0 or not part.exists():
            part.unlink(missing_ok=True)
            raise jobs.Fail("Chat download failed. " + jobs.last_error(lines))
        part.replace(chat)
    worker.step(jid, "Finding chat spikes (reading the chat in 4 MB pieces)...")
    moments, stats = autovod.find_moments(chat, top=MAX_CANDS, gap=GAP)
    moments = [m for m in moments if m["score"] >= CHAT_X]
    words = autovod.spike_words(chat, [m["t"] for m in moments]) if moments else {}
    from publish import vod_game
    s = store.live_settings()
    folder = store.clips_dir() / f"oldvod_{name}_{vod}"
    folder.mkdir(parents=True, exist_ok=True)
    planned = []
    for m in moments:
        w = words.get(m["t"], {})
        game = vod_game(chat, m["t"]) or info["game"]
        ev = {"msgs": m["msgs"], "x": m["score"], "baseline": m["normal"], "top": w.get("top") or []}
        planned.append({**m, "game": game, "top": ev["top"], "chatters": w.get("chatters"),
                        "hooks": live.make_hooks(ev, game)})
    sid = store.add_session(streamer=name, vod=vod, folder=str(folder), root=str(store.clips_dir()), chat=str(chat),
                            title=info["title"],
                            info={"messages": stats["messages"], "length": jobs.hms(stats["length"]), "login": name,
                                  "display_name": info.get("display") or name, "title": info["title"],
                                  "created_at": info["created_at"], "old_content": True},
                            moments=[{"t": m["t"], "msgs": m["msgs"], "score": m["score"],
                                      "start": max(0, m["t"] - s["live_before"]), "end": m["t"] + s["live_after"]}
                                     for m in moments],
                            settings={"top": len(moments), "before": s["live_before"], "after": s["live_after"],
                                      "gap": GAP})
    for m in planned:
        add_item(i["run"], "vod", name, vod, m["t"], f"{name} VOD {vod} at {jobs.hms(m['t'])}",
                 {"session_id": sid, "moment": m})
    update_item(i["id"], status="made", streamer=name, title=f"{name} VOD {vod}: {info['title'][:60]}",
                reason=f"chat read: {stats['messages']:,} messages, {len(planned)} moment(s) to check (>= {CHAT_X}x)")
    return "done", f"{len(planned)} chat moment(s) to check in VOD {vod}.", {}


def yt_loud_moments(worker, jid, audio):
    """Loud moments of an audio file: 1 s loudness vs the median of +-5 min. [(t, dB over normal)]."""
    per_s, st = {}, {"t": None}

    def feed(line):                       # one line at a time: hours of readings never pile up in memory
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            st["t"] = float(m.group(1))
        elif line.startswith("lavfi.r128.S=") and st["t"] is not None:
            try:
                v = float(line.split("=", 1)[1])
            except ValueError:
                return
            if v > -70:
                k = int(st["t"])
                per_s[k] = max(per_s.get(k, -99), v)

    worker.run(jid, ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "error", "-i", audio, "-vn",
                     "-af", "ebur128=metadata=1,ametadata=print:key=lavfi.r128.S:file=-", "-f", "null", "-"],
               step="Reading the sound: ", on_line=feed)
    if not per_s:
        return []
    ts = sorted(per_s)
    vals = [per_s[k] for k in ts]
    out = []
    for k, (sec, v) in enumerate(zip(ts, vals)):
        win = vals[max(0, k - 300):k + 300]
        base = statistics.median(win)
        if v - base >= YT_DB:
            out.append((sec, round(v - base, 1)))
    out.sort(key=lambda x: -x[1])
    picked = []
    for sec, db in out:
        if len(picked) >= MAX_CANDS:
            break
        if all(abs(sec - p[0]) >= GAP for p in picked):
            picked.append((sec, db))
    return sorted(picked)


def _prep_yt(worker, jid, i):
    import sources
    url = i["source"]
    worker.step(jid, "Finding whose video this is...")
    own, err = yt_owner(url)
    if not own:
        update_item(i["id"], status="skipped", reason=err)
        return "done", f"Skipped: {err}.", {}
    name = own["streamer"]
    if not _owner_check(i, name):
        return "done", f"Skipped: {why_not(name)}.", {}
    vid = url.rsplit("=", 1)[-1]
    folder = store.DATA / "old_audio"
    folder.mkdir(parents=True, exist_ok=True)
    audio = next(iter(sorted(folder.glob(f"yt_{vid}.*"))), None)
    if not audio:
        worker.step(jid, "Downloading only the low-bitrate sound track (to find loud moments; not the video)...")
        code, lines = worker.run(jid, [sources.YTDLP, "--no-playlist", "-f", "wa/ba", "--no-part", "-o",
                                       str(folder / f"yt_{vid}.%(ext)s"), url], step="yt-dlp: ")
        audio = next(iter(sorted(folder.glob(f"yt_{vid}.*"))), None)
        if code != 0 or not audio:
            raise jobs.Fail("Could not get the sound track from YouTube (blocked?). " + jobs.last_error(lines))
    worker.step(jid, "Finding loud moments in the sound...")
    cands = yt_loud_moments(worker, jid, audio)
    for sec, db in cands:
        add_item(i["run"], "yt", name, url, float(sec), f"{name} YouTube {vid} at {jobs.hms(sec)}",
                 {"loud_db": db, "title": own["title"]})
    update_item(i["id"], status="made", streamer=name, title=f"{name} YouTube: {own['title'][:60]}",
                reason=f"sound read: {len(cands)} loud moment(s) to check (>= +{YT_DB:g} dB)")
    return "done", f"{len(cands)} loud moment(s) to check in {vid}.", {}


def cut_job(worker, jid, p):
    """One moment: score first; >= 70 -> clip (normal pipeline); < 70 -> 'Not made' with the score and reason."""
    i = item(p["item"])
    if not i:
        raise jobs.Fail("That old-content item is gone.")
    if not _owner_check(i, i["streamer"]):
        return "done", f"Skipped: {why_not(i['streamer'])}.", {}
    try:
        cid, msg = {"rec": _cut_rec, "vod": _cut_vod, "yt": _cut_yt}[i["kind"]](worker, jid, i)
    except jobs.NotMade as e:
        sc = None if e.score is None else round(float(e.score))
        update_item(i["id"], status="not_made", score=sc, reason=e.reason)
        return "done", f"Not made: score {sc if sc is not None else 'N/A'} (needs {MIN_SCORE}). {e.reason}"[:400], {}
    except jobs.Fail as e:
        update_item(i["id"], status="failed", reason=str(e))
        raise
    c = store.clip(cid) if cid else None
    score = (c or {}).get("pw_score")
    if c and score is None:
        import publish
        score = (publish.read_info(c).get("post_worthy_gate") or {}).get("score")    # the score checked before render
    update_item(i["id"], status="made", clip_id=cid, score=score, reason=msg)
    return "done", msg, {}


def _cut_rec(worker, jid, i):
    import live
    b = i["data"].get("bucket") or {}
    name = i["streamer"]
    s = {**store.live_settings(), "pw_min": MIN_SCORE, "old_content": True}
    eid = i["data"].get("event_id")
    if not eid:
        ev = {"msgs": b.get("n") or 0, "x": b.get("x") or 0, "top": b.get("top") or [], "baseline": b.get("base")}
        eid = store.add_event(streamer=name, t=b["t"], fired=b["t"] + 10, msgs=ev["msgs"], users=b.get("users") or 0,
                              baseline=ev["baseline"], x=ev["x"], top=ev["top"], hooks=live.make_hooks(ev, ""),
                              game="", reason=f"Clip old content: {ev['msgs']} messages in 10 s vs normal "
                                              f"{ev['baseline']} ({ev['x']}x normal), from your recording",
                              status="cutting", message="", settings=s)
        update_item(i["id"], data={**i["data"], "event_id": eid})
    ev = store.event(eid)
    done = store.clip_for_event(eid)
    if done:
        return done["id"], f"Already made: {Path(done['path']).name}."
    try:
        _, msg, _ = live._live_clip(worker, jid, ev, name, s)
    except jobs.NotMade as e:
        store.update_event(eid, status="skipped", message=f"Not made: score {e.score} (needs {MIN_SCORE})")
        raise
    c = store.clip_for_event(eid)
    return (c or {}).get("id"), msg


def _cut_vod(worker, jid, i):
    import channels
    import hooks_v2
    m = i["data"]["moment"]
    ses = store.session(i["data"]["session_id"])
    if not ses:
        raise jobs.Fail("The saved chat for this VOD is gone.")
    done = [c for c in store.clips() if c["session_id"] == ses["id"] and c["moment"] == m["t"] and c["variant"] == ""]
    if done:
        return done[0]["id"], f"Already made: {Path(done[0]['path']).name}."
    ls = store.live_settings()
    style = channels.style(channels.pre_guess({"msgs": m["msgs"], "x": m["score"], "top": m.get("top")}))
    hooks = m.get("hooks") or []
    hook = hooks[0]["text"] if hooks else ""
    if hooks_v2.enabled():
        sig = hooks_v2.signals_from_event({"msgs": m["msgs"], "x": m["score"], "baseline": m["normal"],
                                           "top": m.get("top") or []}, m.get("game") or "",
                                          (ses.get("info") or {}).get("display_name") or ses["streamer"],
                                          ls["live_before"], streamer=ses["streamer"])
        hook, opts = hooks_v2.choose(sig, (style or {}).get("channel"), style)
        hooks = [{"text": o["text"], "why": o["support"], "support": o["support"]} for o in opts]
    s = {"top": 1, "before": ls["live_before"], "after": ls["live_after"], "gap": GAP, "hook": hook, "hook_auto": True,
         "pw_min": MIN_SCORE}
    out = Path(ses["folder"]) / f"oldvod_{jobs.hms(m['t']).replace(':', '-')}.mp4"
    extra = {"game": m.get("game"), "hook_used": hook, "hook_options": hooks,
             "event": {"why": f"{m['msgs']} messages in 10 s vs normal {m['normal']} ({m['score']}x normal)",
                       "messages_10s": m["msgs"], "chatters_10s": m.get("chatters"), "normal_10s": m["normal"],
                       "x_normal": m["score"], "top_chat_words": m.get("top")},
             "review": "needs_review", "old_content": True, "hook_fixed": True}
    lay = worker._cut_piece(jid, ses, m["t"], s, out, f"piece_old_{jid}.mp4", extra=extra,
                            how="Clip old content: past VOD (only this moment's time range was downloaded)", style=style)
    c = store.clip_by_path(worker.last_out.resolve()) or {}
    if c:
        store.update_clip(c["id"], game=m.get("game"))
    return c.get("id"), f"Made {worker.last_out.name}. {lay.get('note') or ''}".strip()


def _cut_yt(worker, jid, i):
    import smartlen
    import sources
    sl = smartlen.settings()
    t = float(i["t"])
    a, b = smartlen.window(t, sl)
    a = max(0.0, a)
    folder = store.clips_dir() / f"video_{i['streamer']}_{datetime.now():%Y%m%d}"
    folder.mkdir(parents=True, exist_ok=True)
    vid = i["source"].rsplit("=", 1)[-1]
    piece = folder / f"piece_yt_{jid}.mp4"
    try:
        worker.step(jid, f"Downloading only {jobs.hms(a)} to {jobs.hms(b)} of the video...")
        code, lines = worker.run(jid, [sources.YTDLP, "--no-playlist", "-f",
                                       "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/b[height<=1080]",
                                       "--download-sections", f"*{a:.0f}-{b + 1:.0f}", "--force-keyframes-at-cuts",
                                       "--merge-output-format", "mp4", "--no-part", "-o", str(piece), i["source"]],
                                 step="yt-dlp: ")
        if code != 0 or not piece.exists():
            raise jobs.Fail("Downloading this part of the YouTube video failed (blocked?). " + jobs.last_error(lines))
        c = {"t": t, "loud_db": i["data"].get("loud_db") or 0, "scenes": 0, "score": i["data"].get("loud_db") or 0,
             "why": [f"loudness peak +{i['data'].get('loud_db')} dB over the video's normal level"]}
        p = {"kind": "youtube", "source": i["source"]}
        name = sources.cut_moment(worker, jid, i["streamer"], piece, c, p, offset=float(round(a)), min_score=MIN_SCORE,
                                  stem=f"yt_{vid}")
    finally:
        piece.unlink(missing_ok=True)                  # our own temporary piece only
    cc = next((x for x in store.clips() if Path(x["path"]).name == name), None)
    return (cc or {}).get("id"), f"Made {name} (from YouTube {vid}, only this time range was downloaded)."
