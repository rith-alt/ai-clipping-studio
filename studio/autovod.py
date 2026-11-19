"""Auto VOD mode: clips the newest finished broadcasts of permitted streamers who are NOT being recorded live.

For each VOD, once (remembered in SQLite table autovod_vods):
  1. final check   TwitchDownloaderCLI info: status must be RECORDED (a VOD still being broadcast is not final)
  2. chat          TwitchDownloaderCLI chatdownload (a chat saved while the stream was still live is not reused)
  3. moments       the SAME method as chat-clips-safe.mjs (10 s buckets, count / (median of +-5 min + 1), top N,
                   >= 5 messages, gap), but the chat file is read in 4 MB pieces, never loaded whole
  4. cut           one low-priority job per moment: hook from real chat signals, your layout, then (as for every
                   clip) title + hashtags + automatic captions; "Needs review". Nothing is posted.
Live work always goes first: VOD jobs have low priority and are only added when no live/own job is waiting, inside
the allowed hours, and when free RAM and CPU allow.

Finding NEW VODs by itself needs Twitch's official API (a free developer key from dev.twitch.tv, entered in the
Auto VOD settings). Without a key, VOD links can be added by hand and are processed the same way.
"""
import json
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import psutil

import jobs
import live
import recovery
import store
from recovery import NET

CHUNK = 4 * 1024 * 1024            # chat files are read 4 MB at a time
OFFSET_RE = re.compile(rb'"content_offset_seconds":(\d+(?:\.\d+)?)')
DEFAULTS = {"autovod_on": False, "autovod_check_min": 15, "autovod_start_h": 0, "autovod_end_h": 24,
            "autovod_max_clips": 5, "autovod_min_free_mb": 700, "autovod_max_cpu": 75, "autovod_days": 2,
            "twitch_client_id": "", "twitch_client_secret": ""}
LIMITS = {"autovod_check_min": (5, 1440), "autovod_start_h": (0, 24), "autovod_end_h": (0, 24),
          "autovod_max_clips": (1, 20), "autovod_min_free_mb": (300, 4000), "autovod_max_cpu": (20, 100),
          "autovod_days": (1, 60)}
MAX_TRIES = 3


def settings():
    return {k: store.get_setting(k, v) for k, v in DEFAULTS.items()}


def parse_settings(src):
    out = {}
    for k, (lo, hi) in LIMITS.items():
        try:
            v = int(src.get(k))
        except (TypeError, ValueError):
            raise store.Bad(f"'{k.replace('autovod_', '').replace('_', ' ')}' must be a whole number.")
        if not lo <= v <= hi:
            raise store.Bad(f"'{k.replace('autovod_', '').replace('_', ' ')}' must be between {lo} and {hi}.")
        out[k] = v
    cid = str(src.get("twitch_client_id") or "").strip()
    if cid and not re.fullmatch(r"[a-z0-9]{20,40}", cid):
        raise store.Bad("The Twitch Client ID looks wrong (letters and numbers, about 30 long).")
    out["twitch_client_id"] = cid
    sec = str(src.get("twitch_client_secret") or "").strip()
    if sec and sec != "(saved)":
        if not re.fullmatch(r"[a-z0-9]{20,40}", sec):
            raise store.Bad("The Twitch Client Secret looks wrong.")
        out["twitch_client_secret"] = sec
    return out


def in_hours(cfg, now=None):
    h = (now or datetime.now()).hour
    a, b = cfg["autovod_start_h"], cfg["autovod_end_h"]
    if a == b or (a == 0 and b == 24):
        return True
    return a <= h < b if a < b else (h >= a or h < b)


# ===================== database =====================
def init_db():
    with store._lock, store.connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS autovod_vods (vod TEXT PRIMARY KEY, streamer TEXT, title TEXT, created_at TEXT,
            length INTEGER, game TEXT, status TEXT, message TEXT DEFAULT '', planned TEXT, session_id INTEGER,
            clips_made INTEGER DEFAULT 0, tries INTEGER DEFAULT 0, source TEXT, found REAL, updated REAL,
            chat_mb REAL, chat_peak_mb REAL);
        CREATE TABLE IF NOT EXISTS autovod_streamers (streamer TEXT PRIMARY KEY, last_check REAL, state TEXT,
            detail TEXT, newest TEXT);
        """)


def vod_row(vod):
    with store.connect() as con:
        r = con.execute("SELECT * FROM autovod_vods WHERE vod=?", (vod,)).fetchone()
    return _row(r) if r else None


def _row(r):
    d = dict(r)
    d["planned"] = json.loads(d["planned"]) if d.get("planned") else []
    return d


def vods(limit=40):
    with store.connect() as con:
        return [_row(r) for r in con.execute("SELECT * FROM autovod_vods ORDER BY found DESC LIMIT ?", (limit,))]


def add_vod(vod, streamer, source, **f):
    with store._lock, store.connect() as con:
        cur = con.execute("INSERT OR IGNORE INTO autovod_vods (vod, streamer, status, source, found, updated, title, "
                          "created_at, length, game) VALUES (?, ?, 'new', ?, ?, ?, ?, ?, ?, ?)",
                          (vod, streamer, source, time.time(), time.time(), f.get("title"), f.get("created_at"),
                           f.get("length"), f.get("game")))
        return cur.rowcount == 1


def update_vod(vod, **f):
    if "planned" in f:
        f["planned"] = json.dumps(f["planned"], ensure_ascii=False)
    f["updated"] = time.time()
    with store._lock, store.connect() as con:
        con.execute(f"UPDATE autovod_vods SET {', '.join(k + '=?' for k in f)} WHERE vod=?", (*f.values(), vod))


def set_streamer(name, **f):
    with store._lock, store.connect() as con:
        con.execute("INSERT OR IGNORE INTO autovod_streamers (streamer) VALUES (?)", (name,))
        con.execute(f"UPDATE autovod_streamers SET {', '.join(k + '=?' for k in f)} WHERE streamer=?",
                    (*f.values(), name))


def streamer_rows():
    with store.connect() as con:
        return {r["streamer"]: dict(r) for r in con.execute("SELECT * FROM autovod_streamers")}


# ===================== reading big chat files in pieces =====================
def chat_info(path):
    """streamer login, VOD length and chapters from the first 64 KB of a TwitchDownloader chat file."""
    with open(path, "rb") as fh:
        head = fh.read(65536).decode("utf-8", "replace")
    out = {}
    m = re.search(r'"streamer":\{[^}]*"login":"([^"]+)"', head)
    out["login"] = m.group(1).lower() if m else None
    m = re.search(r'"video":\{.*?"length":(\d+)', head)
    out["length"] = int(m.group(1)) if m else 0
    m = re.search(r'"video":\{.*?"end":(\d+)', head)
    out["end"] = int(m.group(1)) if m else 0
    return out


def iter_offsets(path):
    """Every message time (seconds into the VOD), reading the file 4 MB at a time."""
    tail = b""
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK)
            if not chunk:
                break
            buf = tail + chunk
            last = 0
            for m in OFFSET_RE.finditer(buf):
                if m.end() >= len(buf) - 1:           # the number may continue in the next piece
                    break
                last = m.end()
                yield float(m.group(1))
            tail = buf[max(last, len(buf) - 64):]


def find_moments(path, top=5, gap=90, bucket=10):
    """The same method as chat-clips-safe.mjs, with only the per-10 s counts in memory."""
    info = chat_info(path)
    counts = Counter()
    n = 0
    mx = 0.0
    for t in iter_offsets(path):
        counts[int(t // bucket)] += 1
        n += 1
        mx = max(mx, t)
    if n == 0:
        return [], {"messages": 0, "length": 0}
    length = max(mx, info["length"])
    size = int(-(-length // bucket)) + 1                  # Math.ceil(length / BUCKET) + 1
    arr = [counts.get(i, 0) for i in range(size)]
    around = round(300 / bucket)
    scores, medians = [], []
    for i in range(size):
        win = sorted(arr[max(0, i - around):i + around + 1])
        med = win[len(win) // 2] if win else 0
        medians.append(med)
        scores.append(arr[i] / (med + 1))
    order = sorted(range(size), key=lambda i: -scores[i])  # stable, like JS sort
    peaks = []
    for i in order:
        if len(peaks) >= top:
            break
        t = i * bucket
        if arr[i] < 5 or any(abs(p["t"] - t) < gap for p in peaks):
            continue
        peaks.append({"t": t, "msgs": arr[i], "score": float(f"{scores[i]:.1f}"), "normal": medians[i]})
    peaks.sort(key=lambda p: p["t"])
    return peaks, {"messages": n, "length": length}


def spike_words(path, times, width=10):
    """Top 10 chat words/emotes in each 10 s spike (Live mode word rules + spam limits), one pass in 4 MB pieces."""
    want = sorted(times)
    res = {t: {"words": Counter(), "users": Counter(), "msgs": 0} for t in want}
    dec = json.JSONDecoder()
    end_all = want[-1] + width if want else 0
    tail = b""
    done = False
    with open(path, "rb") as fh:
        while not done:
            chunk = fh.read(CHUNK)
            eof = not chunk
            buf = tail + chunk
            keep_from = max(0, len(buf) - 64)
            for m in OFFSET_RE.finditer(buf):
                off = float(m.group(1))
                if off >= end_all:
                    done = True
                    break
                hit = next((t for t in want if t <= off < t + width), None)
                if hit is None:
                    continue
                if m.end() + 8000 > len(buf) and not eof:
                    keep_from = m.start()                # not enough of this message yet: read the next piece
                    break
                seg = buf[m.end():m.end() + 8000].decode("utf-8", "replace")
                nm = re.search(r'"name":"([^"]*)"', seg)
                user = (nm.group(1) if nm else "").lower()
                i = seg.find('"message":')
                if i < 0:
                    continue
                try:
                    msg, _ = dec.raw_decode(seg, i + len('"message":'))
                except ValueError:
                    continue
                body = msg.get("body") or ""
                r = res[hit]
                if user in live.BOTS or live.URL_RE.search(body) or len(body) > 350 or r["users"][user] >= 2:
                    continue
                r["users"][user] += 1
                r["msgs"] += 1
                emotes = [f.get("text", "") for f in msg.get("fragments") or [] if f.get("emoticon")]
                r["words"].update(live.tokens(body, emotes))
            if eof:
                break
            tail = buf[keep_from:]
    return {t: {"msgs": r["msgs"], "chatters": len(r["users"]), "top": [[w, c] for w, c in r["words"].most_common(10)]}
            for t, r in res.items()}


# ===================== Twitch: official API (needs your free key) + TwitchDownloaderCLI =====================
class Helix:
    def __init__(self):
        self.token, self.expires, self.key = None, 0, None

    def _req(self, url, data=None, headers=None, timeout=20):
        req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data else "GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def ready(self, cfg):
        return bool(cfg["twitch_client_id"] and cfg["twitch_client_secret"])

    def _auth(self, cfg):
        key = (cfg["twitch_client_id"], cfg["twitch_client_secret"])
        if self.token and self.key == key and time.time() < self.expires - 300:
            return
        q = urllib.parse.urlencode({"client_id": key[0], "client_secret": key[1], "grant_type": "client_credentials"})
        d = self._req("https://id.twitch.tv/oauth2/token", data=q.encode(),
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.token, self.expires, self.key = d["access_token"], time.time() + int(d.get("expires_in", 3600)), key

    def get(self, cfg, path, **params):
        self._auth(cfg)
        url = f"https://api.twitch.tv/helix/{path}?{urllib.parse.urlencode(params)}"
        return self._req(url, headers={"Client-Id": cfg["twitch_client_id"], "Authorization": f"Bearer {self.token}"})


HELIX = Helix()


def helix_duration(text):
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", text or "")
    return sum(int(x or 0) * k for x, k in zip(m.groups(), (3600, 60, 1))) if m else 0


def tdl_info(vod):
    """(owner login, status 'RECORDED'/'RECORDING', length s, title, game, created_at) via TwitchDownloaderCLI."""
    try:
        r = subprocess.run([str(store.TDL), "info", "--id", vod, "--format", "raw"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=90, creationflags=jobs.NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError) as e:
        return None, f"Could not read the VOD info: {e}"
    for line in r.stdout.splitlines():
        if line.startswith('{"data":{"video":{"title"'):
            try:
                v = json.loads(line)["data"]["video"]
            except (ValueError, KeyError, TypeError):
                continue
            if not v:
                break
            return {"owner": ((v.get("owner") or {}).get("login") or "").lower(),
                    "display": (v.get("owner") or {}).get("displayName") or "", "status": v.get("status") or "",
                    "length": v.get("lengthSeconds") or 0, "title": v.get("title") or "",
                    "game": (v.get("game") or {}).get("displayName") or "", "created_at": v.get("createdAt")}, ""
    return None, "Twitch did not return this VOD (deleted, sub-only or wrong link?)."


# ===================== the manager =====================
class AutoVod:
    LOOP = 20

    def __init__(self, worker, livemgr, cpu_ref):
        self.worker, self.livemgr, self.cpu_ref = worker, livemgr, cpu_ref
        self.activity = {"vod": None, "stage": None, "detail": "", "since": None}
        self.waiting = ""                      # why nothing is being processed right now
        self.proc = None
        self.wake = threading.Event()
        init_db()
        worker.extra["autovod_cut"] = self.cut_job
        NET.listeners.append(self.wake.set)
        self.thread = threading.Thread(target=self._loop, daemon=True, name="autovod")

    def start(self):
        # After a crash: a VOD that was half-way is simply continued (chat download restarts; finished clips are kept).
        for v in vods(200):
            if v["status"] in ("chat", "finding"):
                update_vod(v["vod"], status="new", message="The app restarted during this step: starting it again.")
                store.log_recovery("job", f"Auto VOD: {v['vod']} ({v['streamer']}) continues after the restart.",
                                   v["streamer"])
        self.thread.start()

    def stop_tool(self):
        p = self.proc
        if p and p.poll() is None:
            jobs.kill_tree(p.pid)

    # ---- status for the GUI ----
    def status(self):
        cfg = settings()
        live_names = set(self.livemgr.active())
        srows = streamer_rows()
        out = []
        for s in store.streamers():
            n = s["username"]
            if not n:
                continue
            r = srows.get(n, {})
            if not s["permission"]:
                state, detail = "no_permission", "Permission not confirmed: skipped."
            elif n in live_names:
                state, detail = "live_recorded", "Recorded live right now, so its VODs are not needed."
            elif not r.get("state") and not HELIX.ready(cfg):
                state, detail = "not_checked", "Not checked automatically: no Twitch developer key. Add VOD links by hand."
            else:
                state, detail = r.get("state") or "not_checked", r.get("detail") or "Not checked yet."
            out.append({"streamer": n, "state": state, "detail": detail, "last_check": r.get("last_check"),
                        "next_check": (r["last_check"] + cfg["autovod_check_min"] * 60) if r.get("last_check") else None})
        cfg_out = {k: v for k, v in cfg.items() if k != "twitch_client_secret"}
        cfg_out["twitch_client_secret"] = "(saved)" if cfg["twitch_client_secret"] else ""
        return {"on": cfg["autovod_on"], "settings": cfg_out, "key": HELIX.ready(cfg), "activity": self.activity,
                "waiting": self.waiting, "streamers": out, "vods": vods(30), "in_hours": in_hours(cfg),
                "ram_free": psutil.virtual_memory().available, "cpu": self.cpu_ref.get("value")}

    # ---- adding VODs ----
    def add_manual(self, name, vod):
        if not store.has_permission(name):
            raise store.Bad(f"Permission for {name} is not confirmed.")
        row = vod_row(vod)
        if row:
            raise store.Bad(f"VOD {vod} is already in the Auto VOD list ({row['status']}). Each VOD is processed once.")
        add_vod(vod, name, "manual")
        update_vod(vod, message="Added by you. The owner and 'finished' status are checked before anything else.")
        self.wake.set()

    def _discover(self, cfg):
        """Ask Twitch's official API for new past broadcasts (gently: one streamer at a time, every N minutes each)."""
        if not HELIX.ready(cfg) or not NET.online:
            return
        live_names = set(self.livemgr.active())
        rows = streamer_rows()
        for s in store.streamers():
            n = s["username"]
            if not n or not s["permission"] or n in live_names:
                continue
            last = (rows.get(n) or {}).get("last_check") or 0
            if time.time() - last < cfg["autovod_check_min"] * 60:
                continue
            try:
                users = HELIX.get(cfg, "users", login=n).get("data") or []
                if not users:
                    set_streamer(n, last_check=time.time(), state="error", detail="Twitch says this channel does not exist.")
                    continue
                uid = users[0]["id"]
                vids = HELIX.get(cfg, "videos", user_id=uid, type="archive", first=5).get("data") or []
                stream = (HELIX.get(cfg, "streams", user_id=uid).get("data") or [None])[0]
            except Exception as e:
                msg = str(e)
                if "401" in msg or "400" in msg:
                    msg = "Twitch refused the developer key (check Client ID and Secret in Auto VOD settings)."
                set_streamer(n, last_check=time.time(), state="error", detail=f"Check failed: {msg[:160]}")
                continue
            if not vids:
                set_streamer(n, last_check=time.time(), state="no_vods",
                             detail="No past broadcasts found: this channel's VODs are turned off, or none are saved.")
                continue
            new, cutoff = 0, time.time() - cfg["autovod_days"] * 86400
            for v in vids:
                created = datetime.fromisoformat(v["created_at"].replace("Z", "+00:00")).timestamp()
                if created < cutoff:
                    continue
                if add_vod(v["id"], n, "auto", title=v.get("title"), created_at=v["created_at"],
                           length=helix_duration(v.get("duration")), game=""):
                    new += 1
            live_note = " Live now: the newest VOD waits until the broadcast ends." if stream else ""
            set_streamer(n, last_check=time.time(), state="ok", newest=vids[0]["id"],
                         detail=f"{len(vids)} recent VOD(s) on Twitch, {new} new.{live_note}")
            time.sleep(2)

    # ---- the loop ----
    def _loop(self):
        while True:
            try:
                cfg = settings()
                if not cfg["autovod_on"]:
                    self.waiting = "Auto VOD is OFF."
                else:
                    self._discover(cfg)
                    self._step(cfg)
            except Exception as e:                       # never let Auto VOD crash the app
                self.waiting = f"Auto VOD error: {e}"
                print(f"[autovod] {e}")
            self.wake.wait(self.LOOP)
            self.wake.clear()

    def _blocked(self, cfg):
        """Why VOD work may not start right now ('' = it may)."""
        if not NET.online:
            return f"OFFLINE: waiting for internet since {recovery.clock(NET.since)}."
        if not in_hours(cfg):
            return f"Outside the allowed hours ({cfg['autovod_start_h']:02d}:00-{cfg['autovod_end_h']:02d}:00)."
        if self.worker.has_priority_work():
            return "Live clips or your own jobs are in the queue: they go first."
        free = psutil.virtual_memory().available
        if free < cfg["autovod_min_free_mb"] * 1e6:
            return f"Free RAM is {free / 1e6:.0f} MB (needs {cfg['autovod_min_free_mb']} MB)."
        cpu = self.cpu_ref.get("value")
        if cpu is not None and cpu > cfg["autovod_max_cpu"]:
            return f"CPU is busy ({cpu:.0f}%, limit {cfg['autovod_max_cpu']}%)."
        return ""

    def _step(self, cfg):
        todo = [v for v in reversed(vods(200)) if v["status"] in ("new", "waiting_broadcast", "cutting")]
        if not todo:
            self.waiting = "Nothing to do." + ("" if HELIX.ready(cfg) else
                                               " (No Twitch developer key: add VOD links by hand, or add a key.)")
            self.activity = {"vod": None, "stage": None, "detail": "", "since": None}
            return
        why = self._blocked(cfg)
        if why:
            self.waiting = why
            return
        self.waiting = ""
        live_names = set(self.livemgr.active())
        # finish a VOD that is already being cut before starting another (one VOD at a time)
        todo.sort(key=lambda v: (v["status"] != "cutting", v["found"]))
        for v in todo:
            if v["streamer"] in live_names and v["status"] != "cutting":
                update_vod(v["vod"], message="Streamer is being recorded live: this VOD waits.")
                continue
            if v["status"] == "waiting_broadcast" and time.time() - (v["updated"] or 0) < cfg["autovod_check_min"] * 60:
                continue
            self.activity = {"vod": v["vod"], "stage": v["status"], "detail": "", "since": time.time(),
                             "streamer": v["streamer"]}
            if v["status"] == "cutting":
                self._cut_next(v, cfg)
            else:
                self._prepare(v, cfg)
            return
        self.waiting = "Waiting: VODs are still being broadcast or their streamers are recorded live."

    def _fail(self, v, msg, count=True):
        tries = (v.get("tries") or 0) + (1 if count else 0)
        if tries >= MAX_TRIES:
            update_vod(v["vod"], status="failed", tries=tries, message=f"Gave up after {tries} tries: {msg}")
            store.log_recovery("job", f"Auto VOD gave up on {v['vod']}: {msg}", v["streamer"])
        else:
            update_vod(v["vod"], status="new", tries=tries, message=f"{msg} Will try again.")

    def _prepare(self, v, cfg):
        vod, name = v["vod"], v["streamer"]
        if not store.has_permission(name):
            update_vod(vod, status="skipped", message="Permission is no longer confirmed.")
            return
        # 1) final check: owner + finished
        self.activity["detail"] = "Checking the VOD with Twitch..."
        info, err = tdl_info(vod)
        if not info:
            return self._fail(v, err, count=NET.online)
        if info["owner"] != name:
            update_vod(vod, status="skipped", message=f"This VOD belongs to '{info['owner']}', not {name}.")
            return
        update_vod(vod, title=info["title"], length=info["length"], created_at=info["created_at"], game=info["game"])
        if info["status"] != "RECORDED":
            update_vod(vod, status="waiting_broadcast",
                       message=f"Broadcast still running ({jobs.hms(info['length'])} so far). Not final yet: it is "
                               f"processed after the stream ends (checked again every {cfg['autovod_check_min']} min).")
            return
        # 2) chat (a chat saved while the stream was still live is incomplete: download again)
        chat = store.CHATS / f"{vod}.json"
        if chat.exists():
            ci = chat_info(chat)
            if ci["login"] != name or ci["length"] < info["length"] - 120:
                self.activity["detail"] = (f"The saved chat stops at {jobs.hms(ci['length'])} (saved while live); "
                                           "downloading the full chat again.")
                chat_ok = False
            else:
                chat_ok = True
        else:
            chat_ok = False
        if not chat_ok:
            update_vod(vod, status="chat", message="Downloading the chat...")
            self.activity["stage"] = "chat"
            ok, msg, peak = self._download_chat(vod, chat)
            if not ok:
                return self._fail(v, msg, count=NET.online)
            update_vod(vod, chat_peak_mb=round(peak / 1e6), chat_mb=round(chat.stat().st_size / 1e6, 1))
        # 3) moments (same method as the script, read in pieces)
        update_vod(vod, status="finding", message="Finding the loudest chat moments (reading the chat in 4 MB pieces)...")
        self.activity.update(stage="finding", detail="Finding moments...")
        t0 = time.time()
        moments, stats = find_moments(chat, top=cfg["autovod_max_clips"], gap=store.clip_defaults()["gap"])
        words = spike_words(chat, [m["t"] for m in moments]) if moments else {}
        from publish import vod_game
        planned = []
        for m in moments:
            w = words.get(m["t"], {})
            game = vod_game(chat, m["t"]) or info["game"]
            ev = {"msgs": m["msgs"], "x": m["score"], "baseline": m["normal"], "top": w.get("top") or []}
            planned.append({**m, "game": game, "top": ev["top"], "chatters": w.get("chatters"),
                            "hooks": live.make_hooks(ev, game)})
        s = store.live_settings()
        folder = store.clips_dir() / f"autovod_{name}_{vod}"
        folder.mkdir(parents=True, exist_ok=True)
        sid = store.add_session(streamer=name, vod=vod, folder=str(folder), root=str(store.clips_dir()),
                                chat=str(chat), title=info["title"],
                                info={"messages": stats["messages"], "length": jobs.hms(stats["length"]),
                                      "login": name, "display_name": info.get("display") or name,
                                      "title": info["title"],
                                      "created_at": info["created_at"], "auto_vod": True},
                                moments=[{"t": m["t"], "msgs": m["msgs"], "score": m["score"],
                                          "start": max(0, m["t"] - s["live_before"]), "end": m["t"] + s["live_after"]}
                                         for m in moments],
                                settings={"top": cfg["autovod_max_clips"], "before": s["live_before"],
                                          "after": s["live_after"], "gap": store.clip_defaults()["gap"]})
        if not moments:
            update_vod(vod, status="done", session_id=sid, planned=[],
                       message=f"No clear chat spikes ({stats['messages']} messages): no clips.")
            return
        update_vod(vod, status="cutting", session_id=sid, planned=planned,
                   message=f"{stats['messages']:,} messages, {jobs.hms(stats['length'])}: {len(moments)} moments found "
                           f"in {time.time() - t0:.0f} s. Cutting them one at a time (live work goes first).")

    def _download_chat(self, vod, chat):
        part = store.CHATS / f"{vod}.downloading.json"
        part.unlink(missing_ok=True)
        store.CHATS.mkdir(parents=True, exist_ok=True)
        try:
            env = None
            if recovery.fake_offline():                     # test only: dead proxy = no internet for the downloader
                import os
                env = {**os.environ, "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}
            self.proc = p = subprocess.Popen([str(store.TDL), "chatdownload", "--id", vod, "-o", str(part),
                                              "--banner", "false"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                             stdin=subprocess.DEVNULL, creationflags=jobs.NO_WINDOW, env=env)
        except OSError as e:
            return False, f"Could not start TwitchDownloaderCLI: {e}", 0
        peak, last = 0, ""
        threading.Thread(target=self._read_progress, args=(p,), daemon=True).start()
        while p.poll() is None:
            try:
                peak = max(peak, psutil.Process(p.pid).memory_info().rss)
            except psutil.Error:
                pass
            time.sleep(2)
        self.proc = None
        if p.returncode != 0 or not part.exists():
            part.unlink(missing_ok=True)
            return False, "Chat download failed (internet? VOD deleted?).", peak
        part.replace(chat)
        return True, "", peak

    def _read_progress(self, p):
        buf = b""
        while True:
            chunk = p.stdout.read1(4096) if hasattr(p.stdout, "read1") else p.stdout.read(4096)
            if not chunk:
                break
            buf = (buf + chunk)[-4096:]
            parts = [x.strip() for x in re.split(rb"[\r\n]|(?=\[STATUS\])", buf) if x.strip()]
            if parts:
                self.activity["detail"] = "Chat download: " + jobs.short(parts[-1].decode("utf-8", "replace"), 100)

    def _cut_next(self, v, cfg):
        """Add the next moment as ONE low-priority job (never several at once, so live work is never stuck behind)."""
        if any(j["kind"] == "autovod_cut" for j in store.open_jobs()):
            self.activity["detail"] = "A clip of this VOD is being made."
            return
        made = {c["moment"] for c in store.clips() if c["session_id"] == v["session_id"] and c["variant"] == ""}
        left = [m for m in v["planned"] if m["t"] not in made]
        if not left:
            update_vod(v["vod"], status="done", clips_made=len(made),
                       message=f"Done: {len(made)} clip(s). Captions, titles and hashtags are added automatically.")
            store.log_recovery("job", f"Auto VOD finished {v['vod']} ({v['streamer']}): {len(made)} clip(s).",
                               v["streamer"])
            return
        m = left[0]
        update_vod(v["vod"], clips_made=len(made))
        self.activity["detail"] = f"Cutting moment {jobs.hms(m['t'])} ({len(made) + 1} of {len(v['planned'])})."
        self.worker.submit("autovod_cut", f"Auto VOD: {v['streamer']} VOD {v['vod']} at {jobs.hms(m['t'])}",
                           {"vod": v["vod"], "t": m["t"]}, prio=jobs.LOW)

    # ---- the cut job (runs in the shared one-at-a-time queue) ----
    def cut_job(self, worker, jid, p):
        v = vod_row(p["vod"])
        if not v or not v["session_id"]:
            raise jobs.Fail("That Auto VOD entry is gone.")
        m = next((x for x in v["planned"] if x["t"] == p["t"]), None)
        if not m:
            raise jobs.Fail("That moment is no longer planned.")
        ses = store.session(v["session_id"])
        if not store.has_permission(ses["streamer"]):
            raise jobs.Fail(f"Permission for {ses['streamer']} is not confirmed.")
        done = [c for c in store.clips() if c["session_id"] == ses["id"] and c["moment"] == m["t"] and c["variant"] == ""]
        if done:                                    # never cut twice (e.g. resumed after a crash)
            return "done", f"Already cut: {Path(done[0]['path']).name}.", {}
        ls = store.live_settings()
        hooks = m.get("hooks") or []
        import channels
        import hooks_v2
        style = channels.style(channels.pre_guess({"msgs": m["msgs"], "x": m["score"], "top": m.get("top")}))
        hook = hooks[0]["text"] if hooks else ""
        if hooks_v2.enabled():
            sig = hooks_v2.signals_from_event({"msgs": m["msgs"], "x": m["score"], "baseline": m["normal"],
                                               "top": m.get("top") or []}, m.get("game") or "",
                                              (ses.get("info") or {}).get("display_name") or ses["streamer"],
                                              ls["live_before"], streamer=ses["streamer"])
            hook, opts = hooks_v2.choose(sig, (style or {}).get("channel"), style)
            hooks = [{"text": o["text"], "why": o["support"], "support": o["support"]} for o in opts]
        s = {"top": len(v["planned"]), "before": ls["live_before"], "after": ls["live_after"],
             "gap": store.clip_defaults()["gap"], "hook": hook, "hook_auto": True}
        out = Path(ses["folder"]) / f"autovod_{jobs.hms(m['t']).replace(':', '-')}.mp4"
        extra = {"game": m.get("game"), "hook_used": s["hook"], "hook_options": hooks,
                 "event": {"why": f"chat-clips-safe method: {m['msgs']} messages in 10 s vs normal {m['normal']} "
                                  f"({m['score']}x normal)", "messages_10s": m["msgs"], "chatters_10s": m.get("chatters"),
                           "normal_10s": m["normal"], "x_normal": m["score"], "top_chat_words": m.get("top")},
                 "review": "needs_review", "auto_vod": True, "hook_fixed": True}
        lay = worker._cut_piece(jid, ses, m["t"], s, out, f"piece_av_{jid}.mp4", extra=extra,
                                how="Auto VOD mode (same layout, hook and captions as live clips)", style=style)
        c = store.clip_by_path(worker.last_out.resolve()) or {}
        if c:
            store.update_clip(c["id"], game=m.get("game"))
        self.wake.set()                             # queue the next moment right away
        return "done", f"Made {worker.last_out.name}. {lay['note']}".strip(), {"clips": [worker.last_out.name]}
