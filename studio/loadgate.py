"""Keeps the PC smooth WITHOUT lowering quality: heavy jobs (render, captions, cutting) wait while the PC is busy and
carry on by themselves later. Nothing is skipped, only delayed. Recordings are never touched by this.

Busy = free RAM under 0.9 GB (8 GB PCs) / 1.2 GB (16 GB) / 1.5 GB (bigger), CPU above 85 % for a whole minute, or a full-screen program (a game, a full-screen
video) in front. Background extras (card thumbnails, caption backfill, old-content clipping) wait for 'idle':
not busy, no heavy job running or waiting, CPU under 50 % for a minute."""
import ctypes
import threading
import time
from collections import deque

import psutil

import store

def _default_free_mb():
    """Free RAM a heavy job waits for, matched to the PC: a render needs about 0.6-0.9 GB. On an 8 GB laptop that
    usually has 0.5-1.0 GB free, 1.2 GB would make clips wait for hours, so smaller PCs use 0.9 GB."""
    total = psutil.virtual_memory().total / 2**30
    return 900 if total <= 9 else 1200 if total <= 17 else 1500


DEFAULTS = {"heavy_min_free_mb": _default_free_mb(), "heavy_max_cpu": 85, "heavy_wait_fullscreen": True}
IDLE_MAX_CPU = 50
WINDOW_S = 60                     # CPU is judged over the last minute, not a single spike

_cpu = deque(maxlen=WINDOW_S // 5 + 1)
_started = False
_lock = threading.Lock()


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


# ---------------------------------------------------------------- full-screen check (Windows)
class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", _RECT), ("rcWork", _RECT), ("dwFlags", ctypes.c_ulong)]


def fullscreen_app():
    """Name of the full-screen program in front (a game, a full-screen video), or ''."""
    try:
        u32 = ctypes.windll.user32
        st = ctypes.c_int(0)
        # Windows' own answer: 3 = a Direct3D full-screen game, 4 = presentation mode
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(st)) == 0 and st.value in (3, 4):
            return _front_name() or "a full-screen game"
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return ""
        cls = ctypes.create_unicode_buffer(64)
        u32.GetClassNameW(hwnd, cls, 64)
        if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):      # the desktop itself
            return ""
        r = _RECT()
        u32.GetWindowRect(hwnd, ctypes.byref(r))
        mon = u32.MonitorFromWindow(hwnd, 2)
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not u32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return ""
        m = mi.rcMonitor
        if r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom:
            return _front_name() or "a full-screen program"
    except Exception:
        return ""
    return ""


def _front_name():
    try:
        u32 = ctypes.windll.user32
        pid = ctypes.c_ulong(0)
        u32.GetWindowThreadProcessId(u32.GetForegroundWindow(), ctypes.byref(pid))
        return psutil.Process(pid.value).name().rsplit(".", 1)[0]
    except Exception:
        return ""


# ---------------------------------------------------------------- the checks
def busy_reason():
    """Plain-words reason why heavy work should wait now, or '' when it may start."""
    s = settings()
    free = psutil.virtual_memory().available
    if free < s["heavy_min_free_mb"] * 1e6:
        return f"little free memory ({free / 1e9:.1f} GB free, needs {s['heavy_min_free_mb'] / 1000:.1f} GB)"
    if cpu_all_high(s["heavy_max_cpu"]):
        return f"the processor has been busy for a minute ({cpu_minute():.0f}%)"
    if s["heavy_wait_fullscreen"]:
        fs = fullscreen_app()
        if fs:
            return f"you are using {fs} full screen"
    return ""


def idle_reason(worker=None):
    """'' when background extras may run (PC idle), else why not."""
    why = busy_reason()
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
    why = busy_reason()
    waiting = worker.queued_count() if worker is not None else 0
    running = bool(worker and [r for r in worker.running if r not in worker.light_ids])
    c = cpu_minute()
    vm = psutil.virtual_memory()
    if why:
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
