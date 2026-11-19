"""Hardware-aware limits (Stage 6). Nothing here is hard-coded to one PC: every limit is a setting, and the defaults
are picked once from the detected CPU threads, RAM and free disk. Anyone can raise them (or choose Unlimited).

  live_max          max simultaneous live recordings (0 = Unlimited)
  jobs_parallel     clip / caption / ffmpeg jobs at the same time (whisper RAM needs are still checked per job)
  ffmpeg_threads    threads per ffmpeg encode
  pause_ram_mb      below this free RAM, NEW recordings are paused (running ones are never stopped)
  pause_cpu_pct     above this CPU (sustained 1 min), NEW recordings are paused
  connection_mbps   your internet download speed (optional, 0 = unknown) for the network warning
  queue_max_live    live clip jobs waiting before a notice is shown (nothing is dropped: clips are only delayed)
"""
import shutil
import time

import psutil

import store

GB_PER_HOUR_1080P60 = 3.6
MBPS_PER_STREAM = 8.0         # a Twitch 1080p60 stream is about 6-8 Mbit/s
KEYS = ("live_max", "jobs_parallel", "ffmpeg_threads", "pause_ram_mb", "pause_cpu_pct", "connection_mbps",
        "queue_max_live")
LIMITS = {"live_max": (0, 1000), "jobs_parallel": (1, 32), "ffmpeg_threads": (1, 64), "pause_ram_mb": (100, 64000),
          "pause_cpu_pct": (50, 100), "connection_mbps": (0, 100000), "queue_max_live": (3, 1000)}


def detect():
    disk = shutil.disk_usage(store.rec_dir().anchor or str(store.rec_dir())) if store.rec_dir().exists() else None
    return {"threads": psutil.cpu_count() or 2, "cores": psutil.cpu_count(logical=False) or 1,
            "ram_gb": round(psutil.virtual_memory().total / 1e9, 1),
            "disk_free_gb": round(disk.free / 1e9) if disk else None}


def defaults_for(hw):
    """Safe defaults for this hardware. A ~8 GB / 8-thread laptop gets 2 recordings and 1 job; a strong PC more."""
    t, ram = hw["threads"], hw["ram_gb"]
    if ram <= 10 or t <= 8:
        live, par, thr = 2, 1, min(4, t)
    elif ram <= 20 or t <= 12:
        live, par, thr = 4, 2, 4
    else:
        live = max(4, min(t // 2, int(ram // 3)))
        par = max(2, min(t // 6, int(ram // 8), 6))
        thr = max(4, min(8, t // par))
    disk = hw.get("disk_free_gb")
    if disk is not None and disk < 100:
        live = min(live, 2)            # little disk: recordings would fill it fast
    return {"live_max": live, "jobs_parallel": par, "ffmpeg_threads": thr,
            "pause_ram_mb": 400 if ram <= 10 else 1000, "pause_cpu_pct": 92, "connection_mbps": 0,
            "queue_max_live": max(10, live * 6)}


def settings():
    d = defaults_for(detect())
    return {k: store.get_setting(k, d[k]) for k in KEYS}


def apply_first_start():
    """Once: pick the defaults from this PC. An existing limit you changed yourself is kept."""
    if store.get_setting("hw_v1"):
        return None
    hw = detect()
    d = defaults_for(hw)
    for k, v in d.items():
        cur = store.get_setting(k)
        if cur is None or (k == "live_max" and cur == 2):     # 2 was the old fixed default: replace by the detected one
            store.set_setting(k, v)
    store.set_setting("hw_v1", {"detected": hw, "defaults": d, "t": time.time()})
    return hw, d


def parse(d):
    out = {}
    for k in KEYS:
        if k not in d:
            continue
        v = d[k]
        if k == "live_max" and str(v).lower() in ("unlimited", "0", ""):
            out[k] = 0
            continue
        try:
            v = int(float(v))
        except (TypeError, ValueError):
            raise store.Bad(f"{k} must be a number.")
        lo, hi = LIMITS[k]
        if not lo <= v <= hi:
            raise store.Bad(f"{k} must be between {lo} and {hi}.")
        out[k] = v
    return out


def unlimited(n):
    return not n


# ---------------- health: may a NEW recording start? ----------------
_cpu_hist = []


def note_cpu(pct):
    _cpu_hist.append((time.time(), pct))
    while _cpu_hist and _cpu_hist[0][0] < time.time() - 60:
        _cpu_hist.pop(0)


def health(active_recorders=None):
    """{'ok': bool, 'reasons': [...], numbers...}. Never stops running recordings: only blocks NEW ones."""
    s = settings()
    vm = psutil.virtual_memory()
    reasons = []
    if vm.available < s["pause_ram_mb"] * 1e6:
        reasons.append(f"free RAM very low ({vm.available / 1e6:.0f} MB, limit {s['pause_ram_mb']} MB)")
    if len(_cpu_hist) >= 20 and min(p for _, p in _cpu_hist) >= s["pause_cpu_pct"]:
        reasons.append(f"CPU above {s['pause_cpu_pct']}% for a minute")
    n = len(active_recorders or [])
    disk = disk_estimate(active_recorders)
    if disk["free_gb"] is not None and disk["free_gb"] < store.live_settings()["live_min_free_gb"]:
        reasons.append(f"disk nearly full ({disk['free_gb']:.0f} GB free)")
    net = network_estimate(active_recorders)
    if net["too_slow"]:
        reasons.append(f"internet too slow: {n + 1} streams need about {net['need_next_mbps']:.0f} Mbit/s, your "
                       f"connection is set to {s['connection_mbps']} Mbit/s")
    return {"ok": not reasons, "reasons": reasons, "ram_free_mb": round(vm.available / 1e6), "disk": disk, "net": net}


def _rec_rate(r):
    """Measured bytes per second of one recorder (from its part file), or None."""
    try:
        return getattr(r, "rate_bps", None)
    except Exception:
        return None


def disk_estimate(active_recorders=None):
    recs = active_recorders or []
    try:
        free = shutil.disk_usage(store.rec_dir()).free / 1e9 if store.rec_dir().exists() else None
    except OSError:
        free = None
    per_h = 0.0
    measured = 0
    for r in recs:
        rate = _rec_rate(r)
        if rate:
            per_h += rate * 3600 / 1e9
            measured += 1
        else:
            per_h += GB_PER_HOUR_1080P60
    hours_left = (free - store.live_settings()["live_min_free_gb"]) / per_h if free is not None and per_h else None
    return {"free_gb": round(free, 1) if free is not None else None, "gb_per_hour": round(per_h, 1),
            "measured_streams": measured, "hours_left": round(hours_left, 1) if hours_left is not None else None,
            "warn": hours_left is not None and hours_left < 6}


def network_estimate(active_recorders=None):
    recs = active_recorders or []
    s = settings()
    now = sum((_rec_rate(r) or MBPS_PER_STREAM * 1e6 / 8) * 8 / 1e6 for r in recs)
    nxt = now + MBPS_PER_STREAM
    cap = s["connection_mbps"]
    return {"now_mbps": round(now, 1), "need_next_mbps": round(nxt, 1), "connection_mbps": cap or None,
            "too_slow": bool(cap) and nxt > cap * 0.85,
            "warn_now": bool(cap) and now > cap * 0.85}
