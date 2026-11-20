"""One-at-a-time job queue (find moments / cut clips) and the throttled LIVE checker."""
import gc
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import psutil

import layout
import loadgate
import recovery
import store

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NET_KINDS = {"find", "cut_top", "cut_one", "facecam_frame", "autovod_cut", "facecam_auto"}   # (channel_remake of VOD clips: own check)      # these need the internet
RETRY_KINDS = {"live_clip", "caption", "live_rehook", "cut_one", "cut_top", "find", "facecam_frame", "autovod_cut",
               "channel_remake", "facecam_auto", "facecam_check", "recut", "clip_video", "postpack", "layout_detect",
               "layout_check", "old_prep", "old_cut"}
LIGHT_KINDS = {"postpack", "social_post"}       # small jobs (a few frames + text): run in their own lane, next to the heavy job
LOW = 5                            # priority of Auto VOD work: live and your own jobs (1) always go first
BELOW_NORMAL = 0x00004000          # Windows "below normal" priority for clip work: the PC stays smooth,
                                   # recordings (started elsewhere, normal priority) always go first
WHISPER_LOCK = threading.Lock()    # never two speech models in memory at once
MAX_TRIES = 3                      # a job cut off by a crash this many times is not tried again
CLOSED_MSG = "The app was closed before this job finished."
BIG_CHAT_MB = 150
FONT = "C\\:/Windows/Fonts/arialbd.ttf"     # same font the script uses


class Cancelled(Exception):
    pass


class Fail(Exception):
    """A job failure with a simple message for the screen."""


class NotMade(Exception):
    """Clip old content: the moment scored under the minimum, so nothing was rendered (score + reason kept)."""
    def __init__(self, score, reason):
        super().__init__(reason)
        self.score, self.reason = score, reason


def hms(s):
    s = max(0, round(s))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


# ===================== job queue =====================
class Worker:
    """Job queue. 'Jobs at the same time' (Settings -> Hardware, default from the detected PC: 1 on a laptop) worker
    threads take jobs from one priority queue. Each job's helper program is tracked per job, so Cancel stops the right
    one. A second job only starts while enough RAM is free."""
    PAR_MIN_FREE = 1000e6

    def __init__(self):
        self.q = queue.PriorityQueue()   # (priority, job id): lower runs first
        self.lq = queue.PriorityQueue()  # light lane (post packs): one small job at a time, beside the heavy ones
        self.light_ids = set()           # running job ids that are light
        self._tl = threading.local()     # which job this thread runs
        self.procs = {}                  # job id -> running helper program
        self.running = []                # job ids running now
        self.cancel_ids = set()
        self.lock = threading.Lock()
        self.extra = {}              # more job kinds, added by live.py: kind -> fn(worker, jid, params)
        self.after_clip = []         # called with a clip id after every new clip is registered
        self.deferred = []           # jobs waiting for the internet to come back
        self.meters = {}             # job id -> peak-memory meter of the running job
        self._heavy_gate, self._light_gate = threading.Lock(), threading.Lock()
        recovery.NET.listeners.append(self._net_back)
        loadgate.start()

    # current / proc: per thread inside a job, else the first running job (for the screen)
    @property
    def current(self):
        jid = getattr(self._tl, "jid", None)
        if jid is not None:
            return jid
        heavy = [r for r in self.running if r not in self.light_ids]
        return heavy[0] if heavy else (self.running[0] if self.running else None)

    @current.setter
    def current(self, v):
        self._tl.jid = v

    @property
    def proc(self):
        jid = getattr(self._tl, "jid", None)
        if jid is not None:
            return self.procs.get(jid)
        return next(iter(self.procs.values()), None)

    @proc.setter
    def proc(self, p):
        jid = getattr(self._tl, "jid", None)
        if jid is None:
            return
        if p is None:
            self.procs.pop(jid, None)
        else:
            self.procs[jid] = p

    def all_procs(self):
        return list(self.procs.values())

    def start(self):
        """Put jobs that did not finish (app closed / crashed / power loss) back in the queue."""
        self._clean_pieces()
        todo = []
        for j in sorted(store.open_jobs(), key=lambda x: x["id"]):
            todo.append((j, j["status"] == "running"))
        # One-time: clip/caption jobs from before this version that were marked failed when the app closed.
        for j in store.jobs_with("failed", time.time() - 48 * 3600):
            if j["message"] == CLOSED_MSG and j["kind"] in ("live_clip", "caption") \
                    and not j["params"].get("_requeued_old"):
                j["params"]["_requeued_old"] = True
                todo.append((j, True))
        for j, was_running in sorted(todo, key=lambda x: x[0]["id"]):
            p = j["params"]
            tries = p.get("_tries", 0) + (1 if was_running else 0)
            p["_tries"] = tries
            if j["kind"] not in RETRY_KINDS and j["kind"] not in self.extra:
                store.update_job(j["id"], status="failed", finished=time.time(), message=CLOSED_MSG, params=p)
                continue
            if tries >= MAX_TRIES:
                store.update_job(j["id"], status="failed", finished=time.time(), params=p,
                                 message=f"Not retried: the app closed {tries} times while this job ran.")
                store.log_recovery("job", f"Gave up on job {j['id']} ({j['title']}): cut off {tries} times.")
                continue
            store.update_job(j["id"], status="queued", progress="", params=p, finished=None,
                             message="Put back in the queue after the app restarted." if was_running else
                             "Still waiting (the app restarted).")
            self._q(j["kind"]).put((p.get("_prio", 1), j["id"]))
            store.log_recovery("job", f"Re-queued job {j['id']}: {j['title']}"
                                      + (" (it was cut off mid-way)" if was_running else " (it had not started)"))
        try:
            import hwprofile
            n = max(1, int(hwprofile.settings()["jobs_parallel"]))
        except Exception:
            n = 1
        self.threads = n
        for k in range(n):
            threading.Thread(target=self._loop, args=(k,), daemon=True, name=f"clip-worker-{k}").start()
        threading.Thread(target=self._loop, args=(0, True), daemon=True, name="light-worker").start()
        threading.Thread(target=self._meter_loop, daemon=True, name="job-meter").start()

    def _q(self, kind):
        return self.lq if kind in LIGHT_KINDS else self.q

    def submit(self, kind, title, params, prio=1):
        """prio 1 = live clips and anything you started; LOW (5) = Auto VOD work, runs only when nothing else waits."""
        if prio != 1:
            params = {**params, "_prio": prio}
        same = self._same_open_job(kind, params)
        if same:
            return same                       # never render the same thing twice
        jid = store.add_job(kind, title, params)
        self._q(kind).put((prio, jid))
        return jid

    @staticmethod
    def _same_open_job(kind, params):
        """Id of a queued/running job of the same kind with the same settings (keys starting with _ ignored)."""
        key = json.dumps({k: v for k, v in params.items() if not k.startswith("_")}, sort_keys=True, default=str)
        for j in store.open_jobs(kind):
            if json.dumps({k: v for k, v in j["params"].items() if not k.startswith("_")}, sort_keys=True,
                          default=str) == key:
                return j["id"]
        return None

    def has_priority_work(self):
        """True if a normal-priority (live / your own) job is waiting or running."""
        return any(j["params"].get("_prio", 1) < LOW for j in store.open_jobs())

    def _net_back(self):
        with self.lock:
            waiting, self.deferred = self.deferred, []
        for jid in waiting:
            store.update_job(jid, message="Internet is back: running again.")
            j = store.job(jid)
            self._q((j or {}).get("kind")).put(((j or {}).get("params", {}).get("_prio", 1), jid))
        if waiting:
            store.log_recovery("job", f"Internet back: {len(waiting)} waiting download job(s) resumed.")

    def cancel(self, jid):
        j = store.job(jid)
        if not j or j["status"] not in ("queued", "running"):
            return False
        with self.lock:
            self.cancel_ids.add(jid)
            p = self.procs.get(jid)
            if p:
                kill_tree(p.pid)
        if j["status"] == "queued":
            store.update_job(jid, status="cancelled", finished=time.time(), message="Cancelled.")
        return True

    def queued_count(self):
        return self.q.qsize() + self.lq.qsize()

    def _family_busy(self, j):
        """True if a heavy job (captions, re-cut...) is still open for this clip or one of its copies."""
        c = store.clip(j["params"].get("clip_id"))
        if not c:
            return False
        ids = {x["id"] for x in store.family(c)}
        return any(o["kind"] not in LIGHT_KINDS and o["params"].get("clip_id") in ids for o in store.open_jobs())

    def lane_counts(self):
        """Heavy / light jobs running and waiting (from the job list, so cancelled ones are not counted)."""
        out = {"heavy_running": 0, "heavy_waiting": 0, "light_running": 0, "light_waiting": 0}
        for j in store.open_jobs():
            lane = "light" if j["kind"] in LIGHT_KINDS else "heavy"
            out[f"{lane}_{'running' if j['status'] == 'running' else 'waiting'}"] += 1
        return out

    def _pick(self, q, light):
        """The best job that may start now (priority order) + its speed mode, or None. Each job kind has its own memory
        need, so a small job runs as soon as there is room for IT, even while a big one waits. The rest go back."""
        items = [q.get()]                         # blocks until there is work
        while True:
            try:
                items.append(q.get_nowait())
            except queue.Empty:
                break
        items.sort()
        heavy_busy = not light and any(r not in self.light_ids for r in self.running)
        chosen, keep = None, []
        for prio, jid in items:
            if jid in self.cancel_ids:
                continue
            j = store.job(jid)
            if not j or j["status"] != "queued":
                continue
            if chosen or heavy_busy:              # only ONE heavy job (render / captions) at a time
                keep.append((prio, jid))
                continue
            if light and self._family_busy(j):    # e.g. captions of this clip not done yet: try the next one
                keep.append((prio, jid))
                continue
            waited = time.time() - (j.get("created") or time.time())
            d = loadgate.decide(j["kind"], waited)
            if not d["ok"]:                       # wait, never skip: it starts by itself later
                msg = f"Waiting: {d['reason']}. Starts by itself when there is room" + \
                      (" (or slowly, after 20 minutes of waiting)." if waited < loadgate.SLOW_AFTER_S else ".")
                if j["message"] != msg:
                    store.update_job(jid, message=msg)
                keep.append((prio, jid))
                continue
            chosen = (prio, jid, j, d)
        for x in keep:
            q.put(x)
        return chosen

    def _meter_loop(self):
        """Measures the peak memory of every running job (twice a second)."""
        while True:
            time.sleep(0.5)
            for m in list(self.meters.values()):
                try:
                    m["meter"].sample()
                except Exception:
                    pass

    def _loop(self, k=0, light=False):
        q = self.lq if light else self.q
        while True:
            gate = self._light_gate if light else self._heavy_gate
            gate.acquire()                        # pick + mark running in one step: never two heavy jobs at once
            try:
                got = self._pick(q, light)
                if got and not (got[2]["kind"] in NET_KINDS and got[2]["params"].get("source") != "recording"
                                and not recovery.NET.online):
                    with self.lock:
                        self.running.append(got[1])
            finally:
                gate.release()
            if not got:
                heavy_on = any(r not in self.light_ids for r in self.running)
                time.sleep((3 if heavy_on else 10) if q.qsize() else 1)
                continue
            prio, jid, j, d = got
            needs_net = j["kind"] in NET_KINDS and j["params"].get("source") != "recording"
            if needs_net and not recovery.NET.online:
                with self.lock:
                    self.deferred.append(jid)
                store.update_job(jid, message="OFFLINE: waiting for internet. This job runs by itself when it is back.")
                continue
            self.current = jid
            loadgate.set_mode(d)
            with self.lock:
                alone = self.running == [jid]
                for m in self.meters.values():   # another job runs too: neither peak is that job's alone
                    m["alone"] = False
                self.meters[jid] = {"meter": loadgate.Meter(), "kind": j["kind"], "threads": d["threads"],
                                    "alone": alone}
                if light:
                    self.light_ids.add(jid)
                if d["mode"] == "slow":
                    loadgate.slow_running.add(jid)
            started = time.time()
            store.update_job(jid, status="running", started=started, progress="Starting...",
                             message="Low memory: running slowly and safely (lowest priority, recordings go first)."
                             if d["mode"] == "slow" else "")
            try:
                fn = {"find": self._find, "cut_top": self._cut_top, "cut_one": self._cut_one}.get(j["kind"])
                if fn is None:
                    extra = self.extra[j["kind"]]
                    fn = lambda a, b: extra(self, a, b)  # noqa: E731
                status, msg, result = fn(jid, j["params"])
                store.update_job(jid, status=status, message=msg, result=result, progress="",
                                 finished=time.time())
            except Cancelled:
                store.update_job(jid, status="cancelled", message="Cancelled.", progress="", finished=time.time())
            except Fail as e:
                p = j["params"]
                if needs_net and recovery.NET.offline_since(started) and p.get("_net_tries", 0) < 3:
                    p["_net_tries"] = p.get("_net_tries", 0) + 1     # the internet dropped: try again later
                    store.update_job(jid, status="queued", params=p, progress="",
                                     message=f"Internet dropped during this job ({e}). It runs again when the "
                                             "internet is back.")
                    with self.lock:
                        self.deferred.append(jid)
                    if recovery.NET.online:
                        self._net_back()
                else:
                    store.update_job(jid, status="failed", message=str(e), progress="", finished=time.time())
            except Exception as e:          # unexpected: still show something useful
                store.update_job(jid, status="failed", message=f"Unexpected error: {e}", progress="",
                                 finished=time.time())
            finally:
                self.proc = None
                with self.lock:
                    if jid in self.running:
                        self.running.remove(jid)
                    self.light_ids.discard(jid)
                    loadgate.slow_running.discard(jid)
                    m = self.meters.pop(jid, None)
                    idle = not self.running
                self.current = None
                loadgate.set_mode(None)
                self._note_peak(jid, m)
                gc.collect()                      # give the job's memory back right away
                if idle:                          # never delete another running job's temp files
                    self._clean_pieces()

    def _note_peak(self, jid, m):
        """Remember the real peak memory of a job that ran alone and finished (its kind's memory need)."""
        if not m:
            return
        try:
            peak = m["meter"].sample()
            j = store.job(jid) or {}
            if m["alone"] and j.get("status") == "done" and peak > 0:
                loadgate.record_peak(m["kind"], peak, m["threads"])
                print(f"[jobs] job {jid} ({m['kind']}, {m['threads']} thread(s)): peak memory {peak:.0f} MB")
        except Exception as e:
            print(f"[jobs] memory peak not saved for job {jid}: {e}")

    # ---------- running tools ----------
    def run(self, jid, cmd, cwd=None, step="", on_line=None):
        """Run a program (no shell), stream its output into the job progress. Returns the full output.
        on_line: called with every output line instead of keeping them all (long outputs, e.g. hours of loudness
        readings, never pile up in memory); then only the last 30 lines are returned."""
        if jid in self.cancel_ids:
            raise Cancelled()
        if Path(str(cmd[0])).name.lower().startswith("whisper-cli"):
            with WHISPER_LOCK:                # never two speech models in memory
                return self._run(jid, cmd, cwd, step, on_line)
        return self._run(jid, cmd, cwd, step, on_line)

    def _run(self, jid, cmd, cwd, step, on_line=None):
        try:
            p = subprocess.Popen(loadgate.cap_cmd(cmd), cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, creationflags=NO_WINDOW | loadgate.priority_now())
        except FileNotFoundError:
            raise Fail(f"Could not start {Path(str(cmd[0])).name}. Is it installed?")
        with self.lock:
            self.proc = p
        lines, buf, last = [], b"", 0.0
        while True:
            chunk = p.stdout.read1(4096) if hasattr(p.stdout, "read1") else p.stdout.read(4096)
            if not chunk:
                break
            buf += chunk
            parts = re.split(rb"[\r\n]", buf)
            buf = parts.pop()
            for raw in parts:
                s = raw.decode("utf-8", "replace").strip()
                if s:
                    lines.append(s)
                    if on_line:
                        on_line(s)
            if on_line and len(lines) > 200:
                del lines[:-30]
            if lines and time.time() - last > 0.5:
                last = time.time()
                store.update_job(jid, progress=f"{step}{short(lines[-1])}", log="\n".join(lines[-30:]))
        if buf.strip():
            lines.append(buf.decode("utf-8", "replace").strip())
            if on_line:
                on_line(lines[-1])
        p.wait()
        store.update_job(jid, log="\n".join(lines[-30:]))
        if jid in self.cancel_ids:
            raise Cancelled()
        return p.returncode, lines

    def step(self, jid, text):
        store.update_job(jid, progress=text)

    # ---------- shared checks ----------
    def _check_permission(self, name):
        if not store.has_permission(name):
            raise Fail(f"Permission for {name} is not confirmed. Tick the box on the Streamers page first.")

    def _check_owner(self, jid, vod, name):
        self.step(jid, "Checking who owns this VOD...")
        code, lines = self.run(jid, [store.TDL, "info", "--id", vod, "--format", "raw"], step="Checking VOD: ")
        m = re.search(r'"owner":\{[^}]*"login":"([^"]+)"', "\n".join(lines))
        if code != 0 or not m:
            raise Fail("Could not read this VOD from Twitch. Check the link and your internet. "
                       "(Twitch deletes old VODs after a while.)")
        store.update_job(jid, log="")           # the raw VOD info is noise in "Technical details"
        owner = m.group(1).lower()
        if owner != name:
            raise Fail(f"This VOD belongs to '{owner}', not '{name}'. Pick the right streamer.")

    # ---------- job: find moments ----------
    def _find(self, jid, p):
        name, vod = p["streamer"], p["vod"]
        self._check_permission(name)
        self._check_owner(jid, vod, name)

        chat = store.CHATS / f"{vod}.json"
        if chat.exists():
            self.step(jid, "Using the chat already saved for this VOD.")
        else:
            part = store.CHATS / f"{vod}.downloading.json"
            part.unlink(missing_ok=True)
            code, lines = self.run(jid, [store.TDL, "chatdownload", "--id", vod, "-o", part, "--banner", "false"],
                                   step="Downloading chat: ")
            if code != 0 or not part.exists():
                part.unlink(missing_ok=True)
                raise Fail("Chat download failed. Check your internet and that the VOD still exists. "
                           + last_error(lines))
            part.replace(chat)

        head = read_chat_head(chat)
        if head.get("login") and head["login"] != name:
            raise Fail(f"The saved chat belongs to '{head['login']}', not '{name}'.")

        mb = chat.stat().st_size / 1e6
        free_mb = psutil.virtual_memory().available / 1e6
        need_mb = max(600, mb * 7)            # the script keeps ~5-7x the file size in memory
        warn = []
        if mb > BIG_CHAT_MB:
            warn.append(f"This chat file is big ({mb:.0f} MB).")
        if free_mb < need_mb:
            warn.append(f"Free memory is low ({free_mb:.0f} MB free, about {need_mb:.0f} MB needed).")
        if warn and not p.get("confirm"):
            return ("needs_ok", " ".join(warn) + " Close other programs, then press Continue.",
                    {"chat_mb": round(mb), "free_mb": round(free_mb)})

        root = store.clips_dir()
        root.mkdir(parents=True, exist_ok=True)
        folder = root / f"{name}_{vod}_{stamp()}"
        folder.mkdir()
        s = p["settings"]
        cmd = ["node", store.SCRIPT, chat.resolve(), "--top", s["top"], "--before", s["before"],
               "--after", s["after"], "--gap", s["gap"], "--out", "moments"]
        code, lines = self.run(jid, cmd, cwd=folder, step="Finding moments: ")
        mfile = folder / "moments" / "moments.json"
        if code != 0 or not mfile.exists():
            raise Fail("Finding moments failed. " + last_error(lines))
        moments = json.loads(mfile.read_text("utf-8"))
        info = {"messages": None, "length": None}
        for ln in lines:
            m = re.match(r"^(\d+) chat messages, ([\d:]+) of stream", ln)
            if m:
                info = {"messages": int(m.group(1)), "length": m.group(2)}
        info.update(head)
        sid = store.add_session(streamer=name, vod=vod, folder=str(folder), root=str(root), chat=str(chat),
                                title=head.get("title", ""), info=info, moments=moments, settings=s)
        msg = f"Found {len(moments)} moments." if moments else "No clear chat spikes found (need 5+ messages)."
        return "done", msg, {"session_id": sid}

    # ---------- job: cut top N ----------
    def _cut_top(self, jid, p):
        ses = self._session(p)
        self._check_permission(ses["streamer"])
        s = p["settings"]
        out = f"top{s['top']}_{stamp()}"
        folder = Path(ses["folder"])
        outdir = folder / out
        cfg = store.layout_settings()
        done_before = {c["moment"] for c in store.clips() if c["job_id"] == jid}   # resumed after a crash
        if cfg["layout"] == "centre" and done_before:
            raise Fail(f"This job was cut off after {len(done_before)} clip(s) (app closed). They are in the "
                       "Library. Press Cut top N again for the rest (it cuts all of them again).")
        if cfg["layout"] == "centre":
            # Centre crop = the script's own look: run chat-clips-safe.mjs exactly as before.
            cmd = ["node", store.SCRIPT, Path(ses["chat"]).resolve(), "--vod", ses["vod"], "--tdl", store.TDL,
                   "--top", s["top"], "--before", s["before"], "--after", s["after"], "--gap", s["gap"], "--out", out]
            if s.get("hook"):
                cmd += ["--hook", s["hook"]]
            code, lines = self.run(jid, cmd, cwd=folder, step="Cutting top clips: ")
            made = []
            mfile = outdir / "moments.json"
            moments = json.loads(mfile.read_text("utf-8")) if mfile.exists() else []
            for k, m in enumerate(moments, start=1):
                f = outdir / f"clip_{k:02d}.mp4"
                if f.exists() and f.stat().st_size > 0:
                    lay = {"requested": "centre", "used": "centre", "note": "", "made_with": "chat-clips-safe.mjs"}
                    self._register(jid, ses, f, m["t"], m["start"], m["end"], s,
                                   "chat-clips-safe.mjs (Cut top N)", lay)
                    made.append(self.last_out.name)
            if code != 0:
                raise Fail(f"Cutting stopped with an error after {len(made)} clip(s). " + last_error(lines))
            return "done", f"Made {len(made)} clip(s).", {"clips": made}

        # Split / Blurred: the script only picks the moments (unchanged, no --vod), the studio cuts them.
        cmd = ["node", store.SCRIPT, Path(ses["chat"]).resolve(), "--top", s["top"], "--before", s["before"],
               "--after", s["after"], "--gap", s["gap"], "--out", out]
        code, lines = self.run(jid, cmd, cwd=folder, step="Picking top moments: ")
        mfile = outdir / "moments.json"
        if code != 0 or not mfile.exists():
            raise Fail("Picking the top moments failed. " + last_error(lines))
        moments = json.loads(mfile.read_text("utf-8"))
        made, notes = [], set()
        for k, m in enumerate(moments, start=1):
            if m["t"] in done_before:
                notes.add("Clips made before the app restarted were kept, not cut again.")
                continue
            f = outdir / f"clip_{k:02d}.mp4"
            self.step(jid, f"Clip {k} of {len(moments)}...")
            lay = self._cut_piece(jid, ses, m["t"], s, f, f"piece_{k}.mp4")
            if lay["note"]:
                notes.add(lay["note"])
            made.append(self.last_out.name)
        return "done", f"Made {len(made)} clip(s). " + " ".join(notes), {"clips": made}

    # ---------- job: cut one moment ----------
    def _cut_one(self, jid, p):
        ses = self._session(p)
        self._check_permission(ses["streamer"])
        s, t = p["settings"], float(p["t"])
        made = [c for c in store.clips() if c["job_id"] == jid and c["variant"] == ""]
        if made:                                    # finished before a crash, only the job status was lost
            return "done", f"Already made before the app restarted: {Path(made[0]['path']).name}.", {}
        out = Path(ses["folder"]) / f"one_{hms(t).replace(':', '-')}_{stamp()}.mp4"
        lay = self._cut_piece(jid, ses, t, s, out, f"piece_one_{jid}.mp4")
        out = self.last_out
        return "done", f"Made {out.name}. {lay['note']}".strip(), {"clips": [out.name]}

    def _cut_piece(self, jid, ses, t, s, out, piece_name, extra=None, how=None, style=None, fields=None):
        """Download one moment with TwitchDownloader and encode it in the chosen layout."""
        import smartlen
        sl = smartlen.settings()
        smart = smartlen.smart_on(sl) and not s.get("fixed")
        if smart:                              # wider piece: search before the spike + room for the reaction
            start, wend = smartlen.window(t, sl)
            dur = wend - start
        else:
            start, dur = max(0, t - s["before"]), s["before"] + s["after"]
        piece = out.parent / piece_name
        piece2 = out.parent / (Path(piece_name).stem + "_cut.mp4")
        out.parent.mkdir(parents=True, exist_ok=True)
        self.step(jid, f"Downloading {hms(start)} to {hms(start + dur)} from Twitch...")
        code, lines = self.run(jid, [store.TDL, "videodownload", "--id", ses["vod"], "-b", round(start),
                                     "-e", round(start + dur), "-o", piece], step="Downloading video: ")
        if code != 0 or not piece.exists():
            piece.unlink(missing_ok=True)
            raise Fail("Video download from Twitch failed. " + last_error(lines))
        extra = dict(extra or {})
        ss, enc_piece = 0.0, piece
        if smart:
            try:
                chat, base = ([], None)
                if ses.get("chat") and Path(ses["chat"]).exists():
                    chat, base = smartlen.vod_chat_rate(ses["chat"], start, start + dur)
                sp = smartlen.analyse(self, jid, piece, t - start, ses["streamer"],
                                      [(x - start, r) for x, r in chat], base, sl)
                sp_words, sp_loud = sp.pop("_words", []), sp.pop("_loud", [])
                sp.pop("_scene", None)
                try:                               # post-worthy: signals, best line, one layout for this clip
                    import postworthy
                    self.step(jid, "Checking the moment (signals, picture, best line, layout)...")
                    sig0 = vod_signals(ses, t, s)
                    pw_words = postworthy.words_in(sp_words, sp["start"], sp["end"])
                    pm = postworthy.plan_moment(piece, sp["start"], sp["end"] - sp["start"], ses["streamer"],
                                                {"x": sig0.get("x"), "msgs": sig0.get("msgs"), "top": sig0.get("top")},
                                                pw_words, postworthy.loud_in(sp_loud, sp["start"], sp["end"]),
                                                (style or {}).get("channel"), smartlen.main_in_clip(sp))
                    extra["layout_pick"] = {"layout": pm["layout"], "why": pm["why"], "by": "auto (this clip's signals)"}
                    extra["comment_prompt"] = pm["comment_prompt"]
                    extra["_rows"] = pm.get("rows")
                    extra["_words"] = pw_words
                    extra["_pm"] = {"signals": pm.get("signals")}        # payoff / loudness for the hook list
                    extra["post_worthy_gate"] = {k: pm.get(k) for k in ("score", "label", "signals_on", "reasons",
                                                                        "best_line")}
                except Exception as e:
                    print(f"[vod] post-worthy check failed (old rules used): {e}")
                if sp["keep"]:
                    enc_piece = smartlen.cut_dead_air(self, jid, piece, sp["keep"], piece2)
                    dur = sp["length"]
                else:
                    ss, dur = sp["start"], sp["end"] - sp["start"]
                extra["smart_length"] = sp
                extra["hook_peak_pos"] = smartlen.main_in_clip(sp)
                clip_a, clip_b = start + sp["start"], start + sp["end"]
            except Exception:
                piece.unlink(missing_ok=True)
                piece2.unlink(missing_ok=True)
                raise
        else:
            clip_a, clip_b = start, start + dur
            extra.setdefault("smart_length", {"mode": "fixed", "reason": f"fixed rule: {s['before']} s before, "
                                                                         f"{s['after']} s after the chat spike"})
        if s.get("pw_min"):                    # Clip old content: never render a moment under the minimum score
            g = extra.get("post_worthy_gate") or {}
            if g.get("score") is None or g["score"] < s["pw_min"]:
                piece.unlink(missing_ok=True)
                piece2.unlink(missing_ok=True)
                raise NotMade(g.get("score"), "; ".join(g.get("reasons") or []) or
                              "could not be scored (smart length off or the check failed)")
        import hooks_v2
        hook = s.get("hook", "")
        repick = bool(s.get("hook_auto") and extra.get("_pm"))
        if (not hook or repick) and hooks_v2.enabled() and (repick or not extra.get("hook_fixed")):
            # no hook typed (or one picked from chat only by Auto VOD / Clip old content): pick the best grounded
            # option from this moment's real data (chat, transcript, payoff, loudness)
            sig = vod_signals(ses, t, s)
            sig["words"] = extra.get("_words") or []          # the best line of the transcript can be the hook
            import hooks_v4
            hooks_v4.enrich(sig, extra.get("_pm"))
            hook, opts = hooks_v2.choose(sig, (style or {}).get("channel"), style)
            if s.get("hook_auto"):                            # replace the chat-only pick
                extra.pop("hook_options", None)
                extra.pop("hook_used", None)
            if opts and opts[0].get("best_line") and hook == opts[0]["text"]:
                extra.setdefault("hook_source", opts[0]["support"])
            extra.setdefault("hook_options", [{"text": o["text"], "why": o["support"], "support": o["support"]}
                                              for o in opts])
            extra.setdefault("hook_used", hook)
        extra.setdefault("hook_peak_pos", s["before"] if t >= s["before"] else t)
        first_hook, plan = hooks_v2.plan_for(hook, style) if hooks_v2.enabled() else (hook, None)
        extra.pop("_words", None)
        extra.pop("_pm", None)
        args, lay = layout.for_streamer(ses["streamer"], first_hook, style, source=enc_piece, start=ss, dur=dur,
                                        pick=extra.get("layout_pick"),
                                        extra={"comment_prompt": extra.get("comment_prompt"),
                                               "rows": extra.pop("_rows", None)})
        self.step(jid, f"Making the vertical clip ({layout.NAMES[lay['used']]} layout, about a minute)...")
        tmp = temp_name(out)
        inp, args = exact_cut(enc_piece, ss, dur, args)       # both streams start at 0, same length
        code, lines = self.run(jid, ["ffmpeg", "-n", "-loglevel", "error", *inp, *args, tmp], step="Encoding: ")
        piece.unlink(missing_ok=True)
        piece2.unlink(missing_ok=True)
        if code != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise Fail("Encoding the clip failed. " + last_error(lines))
        try:
            lay["sync_check"] = av_check(tmp, "clip")
        except Fail:
            tmp.unlink(missing_ok=True)
            raise
        if plan:
            self.step(jid, "Hook pass (cold open / sound cue)...")
            cfg = {**layout.layout_settings_now(), **({"layout": style["layout"]} if style and style.get("layout") else {})}
            tmp, lay["hook_extras"] = hooks_v2.run_plan(self, jid, tmp, plan, lay, cfg, style, extra["hook_peak_pos"])
            if plan.get("hook_text"):
                lay["hook_on_screen"] = {"text": layout.hook_text(hook), "seconds": 3,
                                         "placement": layout.hook_filter(hook, lay["used"], cfg, style)[1]}
        out = finish_output(tmp, out)
        self._register(jid, ses, out, t, clip_a, clip_b, s,
                       how or f"Studio cut ({layout.NAMES[lay['used']]} layout, same x264 settings as the script)", lay,
                       extra=extra, fields=fields)
        return lay

    # ---------- helpers ----------
    def _session(self, p):
        ses = store.session(p["session_id"])
        if not ses or not Path(ses["folder"]).is_dir():
            raise Fail("That search result no longer exists. Press Find moments again.")
        return ses

    def _register(self, jid, ses, f, t, start, end, s, how, lay=None, extra=None, fields=None):
        probe = ffprobe(f)
        info = {
            "credit": f"Clip from twitch.tv/{ses['streamer']}",
            "streamer": ses["streamer"],
            "streamer_display_name": (ses["info"] or {}).get("display_name"),
            "vod_id": ses["vod"],
            "vod_link": f"https://www.twitch.tv/videos/{ses['vod']}?t={hms(start).replace(':', 'h', 1).replace(':', 'm', 1)}s",
            "vod_title": ses["title"],
            "moment_in_vod": hms(t),
            "clip_start_in_vod": hms(start),
            "clip_end_in_vod": hms(end),
            "settings": s,
            "made_by": how,
            "layout": lay,
            "made_at": datetime.now().isoformat(timespec="seconds"),
            "permission_note": next((x["note"] for x in store.streamers() if x["username"] == ses["streamer"]), ""),
            **(extra or {}),
        }
        f.with_suffix(".info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False), "utf-8")
        cid = store.add_clip(path=str(f.resolve()), root=ses["root"], streamer=ses["streamer"], vod=ses["vod"],
                             moment=t, start=start, end=end, size=f.stat().st_size, duration=probe.get("duration"),
                             width=probe.get("width"), height=probe.get("height"), session_id=ses["id"], job_id=jid,
                             kind="vod", review="needs_review", **(fields or {}))
        self.clip_made(cid)                    # title, clean name, automatic captions
        c = store.clip(cid)
        self.last_out = Path(c["path"]) if c else f
        return cid

    def clip_made(self, cid):
        """Run the after-clip steps (names, titles, automatic captions). Never fails the clip job."""
        for fn in self.after_clip:
            try:
                fn(self, cid)
            except Exception as e:
                print(f"[jobs] after-clip step failed for clip {cid}: {e}")

    def _clean_pieces(self):
        """Remove half-made temporary files (pieces, unfinished encodes) left by a stopped or crashed job.
        Finished clips and recordings are never touched."""
        root = store.clips_dir()
        if not root.is_dir():
            return
        pats = ("*/piece_*.mp4", "*/*/piece_*.mp4", "*/piece_*.ts", "*/*/piece_*.ts", "*/piece_cap_*",
                "*/*.encoding.mp4", "*/*/*.encoding.mp4", "*/piece_*.mkv", "*/*/piece_*.mkv", "*/*/*/piece_*.mp4",
                "*/*/*/*.encoding.mp4", "*/*/piece_cap_*")
        files = [f for pat in pats for f in root.glob(pat)]
        tmp = store.DATA / "tmp"                 # analysis temp files (never your videos)
        if tmp.is_dir():
            files += list(tmp.glob("piece_*"))
        for f in files:
            try:
                f.unlink()
            except OSError:
                pass
        import shutil
        for d in list(root.glob("*/piece_th_*")) + list(root.glob("*/*/piece_th_*")):   # thumbnail temp folders
            shutil.rmtree(d, ignore_errors=True)


def vod_signals(ses, t, s):
    """Hook signals for a VOD moment: chat words in the 10 s spike (read in pieces), x normal, game, streamer."""
    import hooks_v2
    import publish
    mom = next((m for m in (ses.get("moments") or []) if m.get("t") == t), {})
    spike = publish.vod_spike_words(ses["chat"], t) if ses.get("chat") and Path(ses["chat"]).exists() else None
    game = publish.vod_game(ses["chat"], t) if ses.get("chat") and Path(ses["chat"]).exists() else ""
    ev = {"msgs": mom.get("msgs") or (spike or {}).get("msgs") or 0, "x": mom.get("score") or 0, "baseline": None,
          "top": (spike or {}).get("top") or []}
    disp = (ses.get("info") or {}).get("display_name") or ses["streamer"]
    return hooks_v2.signals_from_event(ev, game, disp, s["before"] if t >= s["before"] else t, streamer=ses["streamer"])


def temp_name(out):
    """ffmpeg writes here first; only a finished file gets the real name (a crash leaves only a temp file)."""
    out = Path(out)
    t = out.with_name(out.stem + ".encoding.mp4")
    t.unlink(missing_ok=True)                 # a leftover from a crashed run (never a finished clip)
    return t


def free_path(path):
    """Never overwrite: add _2, _3 ... if the name is taken (sidecar files count too)."""
    path = Path(path)
    stem, ext = path.stem, path.suffix
    k = 2
    while path.exists() or path.with_suffix(".info.json").exists():
        path = path.with_name(f"{stem}_{k}{ext}")
        k += 1
    return path


def finish_output(tmp, out):
    """Give a finished temp file its real name without ever overwriting an existing clip."""
    final = free_path(out)
    os.rename(tmp, final)                     # rename never replaces an existing file on Windows
    return final


def stream_lines(cmd, on_line, timeout=300, cwd=None):
    """Run a helper program and hand every line of its standard output to on_line (nothing is kept in memory).
    Uses the thread caps + priority of the running job. Returns the exit code (None = timed out / not started)."""
    try:
        p = subprocess.Popen(loadgate.cap_cmd(cmd), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, cwd=cwd, creationflags=NO_WINDOW | loadgate.priority_now())
    except OSError:
        return None
    end = time.time() + timeout
    timer = threading.Timer(timeout, lambda: p.poll() is None and p.kill())
    timer.start()
    try:
        for raw in p.stdout:
            on_line(raw.decode("utf-8", "replace").rstrip())
        p.wait()
    finally:
        timer.cancel()
    return None if time.time() > end else p.returncode


def kill_tree(pid):
    try:
        parent = psutil.Process(pid)
        for c in parent.children(recursive=True):
            c.kill()
        parent.kill()
    except psutil.Error:
        pass


def short(s, n=140):
    return s if len(s) <= n else s[:n] + "..."


def last_error(lines):
    useful = [l for l in lines if not l.startswith("at ") and "node:internal" not in l]
    tail = [l for l in useful if re.search(r"error|fail|not |invalid|denied|exception", l, re.I)][-2:]
    return ("Details: " + " | ".join(short(l, 200) for l in tail)) if tail else ""


def read_chat_head(path):
    """Read streamer and VOD info from the start of a chat file without loading the whole file."""
    with open(path, "rb") as fh:
        head = fh.read(8192).decode("utf-8", "replace")
    out = {}
    for key, pat in (("login", r'"streamer":\{[^}]*"login":"([^"]+)"'),
                     ("display_name", r'"streamer":\{"name":"((?:[^"\\]|\\.)*)"'),
                     ("title", r'"video":\{"title":"((?:[^"\\]|\\.)*)"'),
                     ("created_at", r'"video":\{[^}]*?"created_at":"([^"]+)"')):
        m = re.search(pat, head)
        if m:
            try:
                out[key] = json.loads(f'"{m.group(1)}"')
            except ValueError:
                out[key] = m.group(1)
    if "login" in out:
        out["login"] = out["login"].lower()
    return out


def stream_times(path):
    """{"video": (start, duration), "audio": (start, duration)} from ffprobe (streams that exist only)."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time,duration",
                            "-of", "json", str(path)], capture_output=True, text=True, timeout=30,
                           creationflags=NO_WINDOW)
        out = {}
        for st in json.loads(r.stdout).get("streams") or []:
            k = st.get("codec_type")
            if k in ("video", "audio") and k not in out:
                out[k] = (float(st.get("start_time") or 0), float(st.get("duration") or 0))
        return out
    except Exception:
        return {}


AV_START_TOL = 0.03      # video and audio must start within 30 ms of each other
AV_LEN_TOL = 0.10        # and have the same length (AAC frames are 21 ms, so allow a little)


def av_check(path, what="clip"):
    """Fail if the video and audio do not start together at 0 or do not have the same length. Returns a note."""
    t = stream_times(path)
    if "video" not in t:
        raise Fail(f"Sync check: no video stream in the {what}.")
    if "audio" not in t:
        return f"sync check: {what} has no audio (video starts at {t['video'][0]:.3f} s)"
    (vs, vd), (as_, ad) = t["video"], t["audio"]
    if abs(vs - as_) >= AV_START_TOL or max(vs, as_) >= AV_START_TOL:
        raise Fail(f"Sync check failed for the {what}: video starts at {vs:.3f} s, audio at {as_:.3f} s "
                   f"(must both be 0, less than {AV_START_TOL} s apart).")
    if vd and ad and abs(vd - ad) > AV_LEN_TOL:
        raise Fail(f"Sync check failed for the {what}: video is {vd:.2f} s, audio {ad:.2f} s long.")
    return f"sync check OK: video {vs:.3f}/{vd:.2f} s, audio {as_:.3f}/{ad:.2f} s"


def exact_cut(piece, pre, dur, args, margin=5.0):
    """Input args + rewritten layout args so the clip is cut exactly at pre..pre+dur and BOTH streams start at 0
    with the same length. A fast input seek on a .ts piece can land just after a keyframe, so the decoder dropped
    video up to the next keyframe (video started ~1.9 s after the audio). Now: seek `margin` s early (keeping the
    original timestamps), then trim/atrim at the exact time and reset timestamps with setpts/asetpts."""
    import shlex  # noqa: F401
    args = list(args)
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=start_time:stream=codec_type",
                            "-of", "json", str(piece)], capture_output=True, text=True, timeout=30,
                           creationflags=NO_WINDOW)
        d = json.loads(r.stdout)
        st0 = float((d.get("format") or {}).get("start_time") or 0)
        has_a = any(s.get("codec_type") == "audio" for s in d.get("streams") or [])
    except Exception:
        st0, has_a = 0.0, True
    seek0 = max(0.0, pre - margin)
    a, b = st0 + pre, dur
    i = args.index("-filter_complex")
    g = args[i + 1]
    n = g.count("[0:v]")
    head = [f"[0:v]trim=start={a:.3f}:duration={b:.3f},setpts=PTS-STARTPTS" + (f",split={n}" if n > 1 else "")
            + "".join(f"[vx{k}]" for k in range(max(1, n)))]
    for k in range(max(1, n)):
        g = g.replace("[0:v]", f"[vx{k}]", 1)
    af = None
    if "-af" in args:
        j = args.index("-af")
        af = args[j + 1]
        del args[j:j + 2]
    k = args.index("0:a:0?")
    if has_a:
        head.append(f"[0:a:0]atrim=start={a:.3f}:duration={b:.3f},asetpts=PTS-STARTPTS"
                    + (f",{af}" if af else "") + "[ax]")
        args[k] = "[ax]"
    else:
        del args[k - 1:k + 1]
    args[i + 1] = ";".join(head + [g])
    # no -avoid_negative_ts here: with -copyts it shifts both streams by the B-frame delay (measured: video 0.033 s,
    # audio 0.012 s). setpts/asetpts already make both start at exactly 0.
    return ["-ss", f"{seek0:.3f}", "-copyts", "-i", str(piece)], args


def ffprobe(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height:format=duration", "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
        d = json.loads(r.stdout)
        st = (d.get("streams") or [{}])[0]
        return {"width": st.get("width"), "height": st.get("height"),
                "duration": round(float(d["format"]["duration"]), 2)}
    except Exception:
        return {}


# ===================== LIVE / OFFLINE checker =====================
class LiveChecker:
    """Checks streamers one after another with streamlink. Each streamer at most once per MIN_AGE seconds."""
    MIN_AGE = 60
    PAUSE = 3

    def __init__(self):
        self.status = {}             # username -> dict
        self.lock = threading.Lock()
        self.running = False

    def get(self, name):
        return self.status.get(name, {"state": "N/A", "detail": "Not checked yet", "checked": None})

    def request(self):
        with self.lock:
            if self.running:
                return False
            self.running = True
        threading.Thread(target=self._run, daemon=True, name="live-check").start()
        return True

    def _run(self):
        try:
            for s in store.streamers():
                name = s["username"]
                if not name:
                    continue
                old = self.status.get(name)
                if old and old.get("checked") and time.time() - old["checked"] < self.MIN_AGE:
                    continue
                if psutil.virtual_memory().available < 400e6:
                    self.status[name] = {**self.get(name), "detail": "Skipped: free memory is very low"}
                    continue
                self.status[name] = {**self.get(name), "checking": True}
                self.status[name] = self._check(name)
                time.sleep(self.PAUSE)
        finally:
            self.running = False

    def _check(self, name):
        now = time.time()
        exe = shutil.which("streamlink")
        if not exe:
            return {"state": "N/A", "detail": "streamlink not found", "checked": now}
        try:
            r = subprocess.run([exe, "--json", f"twitch.tv/{name}"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=40, creationflags=NO_WINDOW)
            d = json.loads(r.stdout or "{}")
        except subprocess.TimeoutExpired:
            return {"state": "N/A", "detail": "Check timed out", "checked": now}
        except ValueError:
            return {"state": "N/A", "detail": "Could not read streamlink output", "checked": now}
        if d.get("streams"):
            meta = d.get("metadata") or {}
            return {"state": "LIVE", "detail": meta.get("title") or "", "category": meta.get("category") or "",
                    "checked": now}
        err = d.get("error", "")
        if "No playable streams" in err:
            return {"state": "OFFLINE", "detail": "", "checked": now}
        return {"state": "N/A", "detail": short(err or "Unknown streamlink result", 120), "checked": now}
