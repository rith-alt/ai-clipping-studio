"""Slowly caption older clips that have no captions, only when the PC is idle (one job at a time, newest first).

Idle = no job waiting or running for N minutes (setting), free RAM above the caption limit + 200 MB, CPU below 60%.
A clip whose captions were skipped for low RAM is tried again after an hour; clips with no speech, a caption language
set to 'No captions' or no speech model are not tried again. Never overwrites: the caption job makes a new copy.
"""
import threading
import time
from pathlib import Path

import psutil

import jobs
import store

DEFAULTS = {"caption_backfill": True, "caption_backfill_idle_min": 5}
NO_RETRY = ("No speech", "No captions", "no speech model", "Already captioned", "already has captions")


def settings():
    return {k: store.get_setting(k, v) for k, v in DEFAULTS.items()}


class Backfill:
    def __init__(self, worker, cpu_ref):
        self.worker, self.cpu_ref = worker, cpu_ref
        self.idle_since = None
        self.status = "Not started."
        self.thread = threading.Thread(target=self._loop, daemon=True, name="caption-backfill")

    def start(self):
        self.thread.start()

    def missing(self):
        """Clips with no captioned copy, newest first, with the last caption result for each."""
        allc = store.clips()
        have = {c["parent_id"] for c in allc if c.get("variant") == "captions"}
        last = {}
        for j in store.recent_jobs(400):
            if j["kind"] == "caption":
                last.setdefault(j["params"].get("clip_id"), j)
        out = []
        for c in sorted(allc, key=lambda x: -x["created"]):
            if c.get("variant") == "captions" or c["id"] in have or not Path(c["path"]).exists()                     or "removed clips" in str(c["path"]).lower():      # replaced by an editor Save
                continue
            out.append((c, last.get(c["id"])))
        return out

    def pick(self):
        for c, j in self.missing():
            if store.streamer_language(c["streamer"]) == "off" or not store.has_permission(c["streamer"]):
                continue
            if j:
                msg = j.get("message") or ""
                if j["status"] in ("queued", "running"):
                    return None                       # one at a time
                if any(k in msg for k in NO_RETRY):
                    continue
                if "RAM" in msg and time.time() - (j.get("finished") or 0) < 3600:
                    continue                          # skipped for low memory: try again after an hour
                if j["status"] == "failed" and time.time() - (j.get("finished") or 0) < 6 * 3600:
                    continue
            return c
        return None

    def _loop(self):
        time.sleep(30)
        while True:
            try:
                self._tick()
            except Exception as e:
                self.status = f"Backfill error: {e}"
            time.sleep(60)

    def _tick(self):
        cfg = settings()
        cap = store.caption_settings()
        todo = len(self.missing())
        if not cfg["caption_backfill"] or not cap["caption_auto"]:
            self.status, self.idle_since = f"Off. {todo} older clip(s) have no captions.", None
            return
        busy = store.open_jobs()
        if busy:
            self.idle_since = None
            self.status = f"Waiting: the queue is busy. {todo} older clip(s) have no captions."
            return
        self.idle_since = self.idle_since or time.time()
        wait = cfg["caption_backfill_idle_min"] * 60 - (time.time() - self.idle_since)
        if wait > 0:
            self.status = f"Waiting for {int(wait // 60) + 1} more idle minute(s). {todo} older clip(s) have no captions."
            return
        free = psutil.virtual_memory().available
        if free < (cap["caption_min_free_mb"] + 200) * 1e6:
            self.status = f"Waiting: only {free / 1e6:.0f} MB RAM free. {todo} older clip(s) have no captions."
            return
        import loadgate
        why = loadgate.idle_reason(self.worker, "caption")
        if why:
            self.status = f"Waiting for an idle PC ({why}). {todo} older clip(s) have no captions."
            return
        cpu = self.cpu_ref.get("value")
        if cpu is not None and cpu > 60:
            self.status = f"Waiting: CPU busy ({cpu:.0f}%). {todo} older clip(s) have no captions."
            return
        c = self.pick()
        if not c:
            self.status = f"Nothing to do ({todo} without captions are skipped: no speech / language off / tried)."
            return
        import captions
        captions.queue(self.worker, c, why="idle backfill")
        self.status = f"Captioning older clip {Path(c['path']).name} (machine idle). {todo - 1} left after this."
        self.idle_since = None

