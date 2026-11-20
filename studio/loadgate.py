"""Keeps the PC smooth WITHOUT lowering quality (same 1080p, same caption model, same look): clip work waits while the
PC is busy and carries on by itself later. Nothing is skipped, only delayed. Recordings are never touched by this.

Memory, per job kind (8 GB laptops, 2026-11-20):
  * Every job kind has its OWN memory need (NEED_MB below, replaced by the real peak measured on this PC after a job
    of that kind ran alone). A small job (post-worthy score, post pack) starts as soon as there is room for IT, not
    after a fixed 0.9 GB.
  * Room = free RAM minus RESERVE_MB (kept for Windows and the recordings).
  * Lots of room: normal speed. A bit of room: helper programs get 2 threads (less memory, same output quality).
  * Never wait forever: a job that waited SLOW_AFTER_S (20 min) runs in "slow and safe" mode (1 ffmpeg thread,
    2 whisper threads, Windows' lowest priority) as long as Windows' committed memory keeps SLOW_HEADROOM_MB (300 MB)
    free after the job's need. Recordings run at normal priority, so they always come first.
Also busy = CPU above 85 % for a whole minute. HEAVY work (renders, captions, whisper) also waits while a real
game or video player is full screen; normal maximised apps (Claude, Chrome, Explorer, Office...) never count.
Background extras (card thumbnails, caption backfill, old-content clipping) wait for 'idle': not busy, no clip job
running or waiting, CPU under 50 % for a minute."""
import ctypes
import os
import threading
import time
from collections import deque
from pathlib import Path

import psutil

import store

DEFAULTS = {"heavy_max_cpu": 85, "heavy_wait_fullscreen": True}
IDLE_MAX_CPU = 50
WINDOW_S = 60                     # CPU is judged over the last minute, not a single spike
RESERVE_MB = 250                  # always left free for Windows and the recordings
SLOW_AFTER_S = 20 * 60            # waited this long: run it slowly instead of waiting more
SLOW_HEADROOM_MB = 300            # slow mode only while Windows' committed memory keeps this much free
BELOW_NORMAL = 0x00004000         # Windows priority classes for helper programs
IDLE_PRIO = 0x00000040            # "low" in Task Manager: only uses the PC when nothing else wants it

# Peak RAM (MB) of each job kind at normal speed: the studio's helper programs (ffmpeg, whisper.cpp, node...) plus
# what the studio itself adds while the job runs. These are first estimates (render ~0.6-0.9 GB measured 2026-11-19,
# whisper base ~330 MB); the real peak measured on this PC replaces them (setting "mem_peaks").
RENDER_MB = 750
NEED_MB = {
    "pw_score": 200, "postpack": 220, "social_post": 120, "channel_sort": 150, "card_thumbs": 150,
    "facecam_frame": 200, "facecam_auto": 350, "facecam_check": 350, "layout_detect": 350, "layout_check": 350,
    "find": 600, "old_prep": 300, "upload_copy": 600, "caption": 750,
    "live_clip": RENDER_MB, "live_rehook": RENDER_MB, "cut_one": RENDER_MB, "cut_top": RENDER_MB,
    "autovod_cut": RENDER_MB, "old_cut": RENDER_MB, "recut": RENDER_MB, "channel_remake": RENDER_MB,
    "edit_save": RENDER_MB, "clip_video": RENDER_MB, "export": RENDER_MB,
}
LOW_SHARE, SLOW_SHARE = 0.75, 0.6  # estimated need with 2 threads / 1 thread (until measured on this PC)
METERED = ("ffmpeg", "ffprobe", "whisper-cli", "node", "twitchdownloadercli", "yt-dlp")

_cpu = deque(maxlen=WINDOW_S // 5 + 1)
_started = False
_lock = threading.Lock()
_ctx = threading.local()          # the speed mode of the job this thread runs
slow_running = set()              # job ids running in slow mode now (for the Home page)


def settings():
    return {k: store.get_setting(k, v) for k, v in DEFAULTS.items()}


def _sampler():
    psutil.cpu_percent(interval=None)
    while True:
        time.sleep(5)
        with _lock:
            _cpu.append(psutil.cpu_percent(interval=None))


def start():
    global _started
    if not _started:
        _started = True
        threading.Thread(target=_sampler, daemon=True, name="load-sampler").start()


def cpu_minute():
    """Average CPU % over the last minute (None until 30 s of readings exist)."""
    with _lock:
        xs = list(_cpu)
    return sum(xs) / len(xs) if len(xs) >= 6 else None


def cpu_all_high(limit):
    """True only if EVERY reading of the last minute was above the limit (a full minute busy)."""
    with _lock:
        xs = list(_cpu)
    return len(xs) >= WINDOW_S // 5 and min(xs) > limit


# ---------------------------------------------------------------- memory readings
class _MEMSTATUS(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def free_mb():
    return psutil.virtual_memory().available / 2**20


def commit_free_mb():
    """How much more memory Windows can promise to programs (commit limit minus committed). If this runs out, programs
    crash, so slow mode keeps SLOW_HEADROOM_MB of it free."""
    try:
        m = _MEMSTATUS()
        m.dwLength = ctypes.sizeof(_MEMSTATUS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return m.ullAvailPageFile / 2**20
    except Exception:
        pass
    sw = psutil.swap_memory()
    return (psutil.virtual_memory().available + sw.free) / 2**20


def full_threads():
    try:
        return max(1, int(store.get_setting("ffmpeg_threads", 4)))
    except (TypeError, ValueError):
        return 4


# ---------------------------------------------------------------- memory need per job kind
def _peaks():
    p = store.get_setting("mem_peaks", {})
    return p if isinstance(p, dict) else {}


def need_mb(kind, threads=None):
    """Peak RAM this kind of job needs with this many helper threads (default: normal speed)."""
    full = full_threads()
    threads = full if threads is None else threads
    seen = _peaks().get(kind) or {}
    exact = seen.get(f"t{threads}") or []
    if exact:
        return round(max(exact) * 1.15)            # the real peak on this PC + 15 % margin
    base = NEED_MB.get(kind, RENDER_MB)
    if seen.get(f"t{full}"):
        base = max(seen[f"t{full}"]) * 1.15
    if threads >= full:
        return round(base)
    return round(base * (SLOW_SHARE if threads <= 1 else LOW_SHARE))


def record_peak(kind, mb, threads):
    """Keep the last 8 measured peaks of a job kind (per thread count)."""
    if not kind or mb <= 0:
        return
    p = _peaks()
    k = p.setdefault(kind, {})
    k[f"t{threads}"] = (k.get(f"t{threads}") or [])[-7:] + [round(mb)]
    store.set_setting("mem_peaks", p)


class Meter:
    """Peak memory of one job: the studio's helper programs (ffmpeg, whisper.cpp, node...; recordings are not counted)
    plus what the studio process itself grew by. sample() is called every 0.5 s while the job runs."""

    def __init__(self):
        self.me = psutil.Process()
        self.base = self._own()
        self.peak = 0.0
        self.single = 0.0

    def _own(self):
        mi = self.me.memory_info()
        return getattr(mi, "private", mi.rss) / 2**20

    def sample(self):
        tot = 0.0
        try:
            kids = self.me.children(recursive=True)
        except psutil.Error:
            kids = []
        for ch in kids:
            try:
                if not ch.name().lower().startswith(METERED):
                    continue
                mi = ch.memory_info()
                tot += mi.rss / 2**20
                self.single = max(self.single, getattr(mi, "peak_wset", mi.rss) / 2**20)
            except psutil.Error:
                pass
        try:
            own = max(0.0, self._own() - self.base)
        except psutil.Error:
            own = 0.0
        self.peak = max(self.peak, tot + own, self.single + own)
        return self.peak


# ---------------------------------------------------------------- the speed mode of the running job
def set_mode(mode):
    _ctx.mode = mode


def mode():
    return getattr(_ctx, "mode", None) or {"mode": "normal", "threads": full_threads(), "whisper_threads": 4,
                                           "priority": BELOW_NORMAL}


def threads_now():
    return mode()["threads"]


def priority_now():
    return mode()["priority"]


def cap_cmd(cmd, m=None):
    """Same command with the thread caps of the current speed mode. Fewer threads = less memory; the output quality is
    the same (decoding is identical; x264 keeps its CRF/preset)."""
    m = m or mode()
    cmd = [str(c) for c in cmd]
    if not cmd:
        return cmd
    name = Path(cmd[0]).name.lower()
    if name.startswith("whisper-cli"):
        out = list(cmd)
        for i, c in enumerate(out[:-1]):
            if c in ("-t", "--threads"):
                try:
                    out[i + 1] = str(max(1, min(int(out[i + 1]), m["whisper_threads"])))
                except ValueError:
                    pass
        if "-t" not in out and "--threads" not in out:
            out[1:1] = ["-t", str(m["whisper_threads"])]
        return out
    if not name.startswith("ffmpeg") or "-i" not in cmd:
        return cmd
    n = m["threads"]
    out = list(cmd)
    for i, c in enumerate(out[:-1]):               # cap threads that are already set
        if c in ("-threads", "-filter_threads", "-filter_complex_threads"):
            try:
                v = int(out[i + 1])
                out[i + 1] = str(n if v == 0 else min(v, n))
            except ValueError:
                pass
    # decoder threads for every input that has none
    i, seg = 1, 1
    while i < len(out) - 1:
        if out[i] == "-i":
            if "-threads" not in out[seg:i]:
                out[i:i] = ["-threads", str(n)]
                i += 2
            seg = i + 2
            i += 2
            continue
        i += 1
    # encoder threads for the (last) output
    if seg < len(out) and "-threads" not in out[seg:-1]:
        out[-1:-1] = ["-threads", str(n)]
    for opt in ("-filter_complex_threads", "-filter_threads"):
        if opt not in out:
            out[1:1] = [opt, str(n)]
    return out


# ---------------------------------------------------------------- full-screen check (Windows)
class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", _RECT), ("rcWork", _RECT), ("dwFlags", ctypes.c_ulong)]


# Only HEAVY work waits while a game or video is full screen (renders, captions, whisper). Light jobs (posting, scores,
# thumbnails, checks) never wait for it.
HEAVY_FS = {k for k, v in NEED_MB.items() if v >= RENDER_MB} | {"caption", "upload_copy", "find"}
# Normal maximised programs are never a "game", even when they cover the whole screen. The owner can edit this list
# (Settings > PC limits > "Never treat these as games"). Program names without ".exe", any case.
NEVER_DEFAULT = ["claude", "chrome", "msedge", "firefox", "brave", "opera", "explorer", "winword", "excel", "powerpnt",
                 "outlook", "onenote", "ms-teams", "teams", "code", "python", "pythonw", "msedgewebview2",
                 "windowsterminal", "cmd", "powershell", "notepad", "applicationframehost", "clipstudio"]
VIDEO_PLAYERS = {"vlc", "mpc-hc", "mpc-hc64", "mpc-be", "mpc-be64", "potplayer", "potplayermini", "potplayermini64",
                 "mpv", "wmplayer", "video.ui", "microsoft.media.player", "kmplayer", "kmplayer64x", "gom", "smplayer",
                 "mediaplayer", "netflix", "primevideo", "disneyplus"}
GAME_NAMES = {"fortniteclient-win64-shipping", "valorant-win64-shipping", "cs2", "csgo", "gta5", "gta5_enhanced",
              "gtavi", "rocketleague", "minecraft.windows", "robloxplayerbeta", "r5apex", "overwatch", "eldenring",
              "league of legends", "dota2", "rdr2", "cod", "bf2042", "fifa", "fc25", "fc26", "pubg", "tslgame",
              "destiny2", "eurotrucks2", "forzahorizon5", "cyberpunk2077", "witcher3", "starfield", "marvelrivals"}
GAME_DIRS = ("\\steamapps\\", "\\epic games\\", "\\riot games\\", "\\xboxgames\\", "\\gog galaxy\\games\\", "\\gog games\\",
             "\\ubisoft game launcher\\games\\", "\\ea games\\", "\\electronic arts\\", "\\rockstar games\\",
             "\\battle.net\\", "\\blizzard entertainment\\", "\\games\\", "\\modifiablewindowsapps\\")


def never_list():
    v = store.get_setting("fullscreen_never", None)
    if not isinstance(v, list):
        v = NEVER_DEFAULT
    return [_norm(x) for x in v if _norm(x)]


def _norm(name):
    n = str(name or "").strip().strip("\"'").lower().replace("/", "\\").rsplit("\\", 1)[-1]
    return n[:-4] if n.endswith(".exe") else n


def parse_never(text):
    """Settings box text (one name per line or comma separated) -> clean list."""
    items = [_norm(x) for x in str(text or "").replace(",", "\n").splitlines()]
    out = []
    for x in items:
        if x and x not in out and len(x) <= 80:
            out.append(x)
    return out[:200]


def _front():
    """(program name without .exe, full exe path), lower case, of the window in front; ('', '') if unknown."""
    try:
        u32 = ctypes.windll.user32
        pid = ctypes.c_ulong(0)
        u32.GetWindowThreadProcessId(u32.GetForegroundWindow(), ctypes.byref(pid))
        p = psutil.Process(pid.value)
        try:
            path = p.exe().lower()
        except Exception:
            path = ""
        return _norm(p.name()), path
    except Exception:
        return "", ""


def _covers_screen():
    try:
        u32 = ctypes.windll.user32
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return False
        cls = ctypes.create_unicode_buffer(64)
        u32.GetClassNameW(hwnd, cls, 64)
        if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):      # the desktop itself
            return False
        r = _RECT()
        u32.GetWindowRect(hwnd, ctypes.byref(r))
        mon = u32.MonitorFromWindow(hwnd, 2)
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not u32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return False
        m = mi.rcMonitor
        return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom
    except Exception:
        return False


def _exclusive():
    """Windows' own answer: 3 = a Direct3D game in exclusive full screen."""
    try:
        st = ctypes.c_int(0)
        return ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(st)) == 0 and st.value == 3
    except Exception:
        return False


def is_game(name, path, exclusive, covers, never=None):
    """The rule, without Windows calls (so it can be tested): a real game or video in front, full screen?"""
    never = never_list() if never is None else never
    if name and name in never:
        return False
    if exclusive:
        return True
    if not covers or not name:
        return False
    return name in VIDEO_PLAYERS or name in GAME_NAMES or any(d in (path or "") for d in GAME_DIRS)


def fullscreen_app():
    """Name of the game / video player in front, full screen, or ''. Normal maximised apps never count."""
    name, path = _front()
    ex = _exclusive()
    if is_game(name, path, ex, _covers_screen() if not ex else True):
        return name or "a full-screen game"
    return ""


def front_info():
    """For Settings: what is in front now and whether it counts as a game."""
    name, path = _front()
    return {"name": name, "game": bool(fullscreen_app()), "never": name in never_list()}


# ---------------------------------------------------------------- the checks
def _other_reason(kind="live_clip"):
    s = settings()
    if cpu_all_high(s["heavy_max_cpu"]):
        return f"the processor has been busy for a minute ({cpu_minute():.0f}%)"
    if s["heavy_wait_fullscreen"] and kind in HEAVY_FS:
        fs = fullscreen_app()
        if fs:
            return f"you are using {fs} full screen"
    return ""


def decide(kind, waited_s=0.0):
    """May a job of this kind start now, and how fast? Returns
    {"ok", "mode": normal|slow, "threads", "whisper_threads", "priority", "reason", "need_mb"}."""
    full = full_threads()
    room = free_mb() - RESERVE_MB
    other = _other_reason(kind)
    need_full, need_low, need_slow = need_mb(kind, full), need_mb(kind, 2), need_mb(kind, 1)
    base = {"ok": True, "mode": "normal", "whisper_threads": 4, "priority": BELOW_NORMAL, "reason": ""}
    if not other:
        if room >= need_full:
            return {**base, "threads": full, "need_mb": need_full}
        if room >= need_low:
            return {**base, "threads": min(2, full), "whisper_threads": 2, "need_mb": need_low}
    why = other or f"little free memory ({free_mb():.0f} MB free, this task needs about " \
                   f"{need_low + RESERVE_MB:.0f} MB)"
    if waited_s >= SLOW_AFTER_S:
        headroom = commit_free_mb() - need_slow
        if headroom >= SLOW_HEADROOM_MB:
            return {"ok": True, "mode": "slow", "threads": 1, "whisper_threads": 2, "priority": IDLE_PRIO,
                    "reason": why, "need_mb": need_slow}
        why += "; Windows' memory is nearly full, so it cannot even run slowly yet"
    return {"ok": False, "mode": "wait", "threads": 1, "whisper_threads": 2, "priority": IDLE_PRIO, "reason": why,
            "need_mb": need_low}


def busy_reason(kind="live_clip"):
    """Plain-words reason why a job of this kind should wait now, or '' when it may start at some speed."""
    d = decide(kind)
    return "" if d["ok"] else d["reason"]


def idle_reason(worker=None, kind="card_thumbs"):
    """'' when background extras may run (PC idle), else why not."""
    why = busy_reason(kind)
    if why:
        return why
    if (worker.running or worker.queued_count()) if worker is not None else store.open_jobs():
        return "clips are being made"
    c = cpu_minute()
    if c is not None and c > IDLE_MAX_CPU:
        return f"the processor is in use ({c:.0f}%)"
    return ""


def status(worker=None):
    """For the Home page: the PC load in plain words."""
    waiting = worker.queued_count() if worker is not None else 0
    running = bool(worker and [r for r in worker.running if r not in worker.light_ids])
    slow = bool(worker and [r for r in worker.running if r in slow_running])
    left = waiting + (len(worker.running) if worker is not None else 0)
    c = cpu_minute()
    vm = psutil.virtual_memory()
    why = busy_reason("pw_score") or (busy_reason() if waiting else "")
    low_mem = "memory" in why
    if slow:
        text = f"Low memory: making clips slowly ({left} left). Recordings always go first."
        level = "slow"
    elif why and low_mem and waiting:
        text = (f"Low memory: {waiting} task{'s' if waiting != 1 else ''} waiting. Each one starts when there is room "
                f"for it, or slowly after 20 minutes.")
        level = "busy"
    elif why:
        text = f"Your PC is busy: {why}."
        if waiting:
            text += f" {waiting} task{'s' if waiting != 1 else ''} will be done when it is free."
        level = "busy"
    elif running:
        text = "Making clips now. Recordings always go first, and the clip work runs gently in the background."
        if waiting:
            text += f" {waiting} more waiting."
        level = "working"
    else:
        text = "Your PC has room: new clips are made right away."
        level = "free"
    return {"level": level, "text": text, "reason": why, "waiting": waiting, "cpu": None if c is None else round(c),
            "free_gb": round(vm.available / 1e9, 1)}


# ---------------------------------------------------------------- PC check (setup + Tools check)
def pc_check():
    """The PC's memory in plain words. 8 GB is the minimum (works, clips a bit slower); 16 GB is smoother."""
    gb = psutil.virtual_memory().total / 2**30      # an "8 GB" laptop shows about 7.2-7.9 GB usable
    shown = round(gb, 1)
    if gb < 6:
        return {"ok": False, "ram_gb": shown,
                "text": f"{shown} GB memory: too little. The studio needs at least 8 GB."}
    if gb < 12:
        return {"ok": True, "ram_gb": shown,
                "text": f"8 GB memory ({shown} GB usable): works, clips are a bit slower. 16 GB is smoother."}
    return {"ok": True, "ram_gb": shown, "text": f"{shown:.0f} GB memory: good, clips are made quickly."}
