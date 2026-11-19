"""Crash + internet-loss recovery helpers for AI Clipping Studio.

  NetMonitor          checks every few seconds whether Twitch can be reached. Tells the recorders and the chat
                      connection when the internet comes back, and logs every outage with real times.
  tie_children()      Windows "job object": if this app is killed (crash, Task Manager), Windows also ends the
                      ffmpeg / streamlink / whisper programs it started, so nothing keeps running on its own.
  sweep_orphans()     backup for the above: ends leftover studio programs from a crashed run at start.
  recover_parts()     at start: recordings that were being written when the app died are marked "interrupted"
                      (never deleted) and the missing time is logged.
  startup shortcut    create / remove a shortcut in your Startup folder (only when you press the button).
"""
import os
import socket
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import psutil

import store

TEST = os.environ.get("CLIPSTUDIO_TEST") == "1"
FAKE_OFFLINE = store.DATA / "FAKE_OFFLINE"          # test only: while this file exists, act as if offline
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BREAKAWAY = 0x01000000                              # CREATE_BREAKAWAY_FROM_JOB (for Explorer windows)


def clock(t):
    return datetime.fromtimestamp(t).strftime("%H:%M:%S") if t else "N/A"


def dur_text(sec):
    sec = int(max(0, sec))
    if sec < 60:
        return f"{sec} s"
    if sec < 3600:
        return f"{sec // 60} min {sec % 60} s"
    return f"{sec // 3600} h {sec // 60 % 60} min"


def fake_offline():
    return TEST and FAKE_OFFLINE.exists()


# ===================== internet monitor =====================
class NetMonitor:
    TARGETS = (("irc.chat.twitch.tv", 6697), ("usher.ttvnw.net", 443), ("www.twitch.tv", 443))

    def __init__(self):
        self.online = True
        self.since = time.time()          # when the current state began
        self.last_check = None
        self.last_ok = None
        self.last_error = ""
        self.fails = 0
        self.listeners = []               # called with no arguments when the internet comes back
        self.history = []                 # recent outages: {"start", "end"}
        self.thread = threading.Thread(target=self._loop, daemon=True, name="net")

    def start(self):
        self.thread.start()

    def _probe(self):
        if fake_offline():
            return False, "test: internet switched off (fake)"
        err = ""
        for host, port in self.TARGETS:
            try:
                with socket.create_connection((host, port), timeout=5):
                    return True, ""
            except OSError as e:
                err = f"{host}: {type(e).__name__} {e}".strip()
        return False, err[:160]

    def _loop(self):
        while True:
            try:
                ok, err = self._probe()
                now = time.time()
                self.last_check = now
                if ok:
                    self.last_ok, self.fails = now, 0
                    if not self.online:
                        start = self.since
                        self.online, self.since = True, now
                        self.history = (self.history + [{"start": start, "end": now}])[-10:]
                        store.log_recovery("internet", f"Internet is back. It was down from {clock(start)} to "
                                                       f"{clock(now)} ({dur_text(now - start)}).")
                        for fn in list(self.listeners):
                            try:
                                fn()
                            except Exception as e:      # a listener problem must not stop the monitor
                                print(f"[net] listener error: {e}")
                else:
                    self.fails += 1
                    self.last_error = err
                    if self.online and self.fails >= 2:          # 2 failed checks in a row = offline
                        self.online = False
                        self.since = self.last_ok or now
                        store.log_recovery("internet", f"Internet lost (last good check {clock(self.since)}). "
                                                       f"Error: {err}")
            except Exception as e:
                self.last_error = f"monitor error: {e}"
            time.sleep(10 if self.online else 5)

    def offline_since(self, t):
        """True if the internet was down at any time after t."""
        if not self.online and self.since >= t - 10:
            return True
        return any(o["end"] >= t for o in self.history) or not self.online

    def status(self):
        return {"online": self.online, "since": self.since, "last_check": self.last_check, "last_ok": self.last_ok,
                "error": self.last_error, "history": self.history[-5:], "fake": fake_offline()}


NET = NetMonitor()


# ===================== child programs end with the app =====================
_JOB = None


def tie_children():
    """Put this process in a Windows job object that kills all its child programs when the app ends."""
    global _JOB
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXT(ctypes.Structure):
            _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        job = k32.CreateJobObjectW(None, None)
        if not job:
            return False
        info = EXT()
        info.Basic.LimitFlags = 0x2000 | 0x800        # KILL_ON_JOB_CLOSE | BREAKAWAY_OK
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return False
        if not k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()):
            return False
        _JOB = job                                    # keep the handle open for the life of the app
        return True
    except Exception as e:
        print(f"[recovery] could not tie child programs to the app: {e}")
        return False


TOOLS = {"ffmpeg.exe", "ffprobe.exe", "streamlink.exe", "whisper-cli.exe", "twitchdownloadercli.exe"}


def sweep_orphans():
    """End studio programs left running by a crashed run (their parent app is gone). Returns their names."""
    marks = [str(store.clips_dir()).lower(), str(store.rec_dir()).lower(), str(store.BASE).lower(), "piece_"]
    gone = []
    for p in psutil.process_iter(["name", "ppid", "cmdline", "create_time"]):
        try:
            name = (p.info["name"] or "").lower()
            if name not in TOOLS:
                continue
            try:
                par = psutil.Process(p.info["ppid"])
                if par.create_time() <= p.info["create_time"]:
                    continue                           # its parent is still running: not an orphan
            except psutil.Error:
                pass                                   # parent is gone: orphan
            cmd = " ".join(p.info["cmdline"] or []).lower()
            ours = any(m in cmd for m in marks) or (name == "streamlink.exe" and "--stdout" in cmd
                                                    and "twitch.tv/" in cmd)
            if ours:
                p.kill()
                gone.append(name)
        except psutil.Error:
            continue
    return gone


# ===================== recordings cut off by a crash =====================
def recover_parts():
    """Mark recording parts that were still being written when the app died. Never deletes anything."""
    out = []
    for part in store.parts("recording"):
        f = Path(part["path"])
        size = f.stat().st_size if f.exists() else 0
        last = part["last_write"] or part["started"]
        notes = [f"The app closed or crashed while this was being recorded. Video after {clock(last)} "
                 "was not recorded (it cannot be recovered)."]
        if not f.exists():
            notes.append("The file is missing.")
        elif part["format"] == "ts" and size % 188:
            notes.append("The last few bytes are an incomplete packet; players skip them.")
        store.update_part(f, status="interrupted", ended=last, bytes=size, note=" ".join(notes))
        store.open_gap(part["streamer"], last, "app was closed or crashed")
        store.log_recovery("interrupted", f"{f.name}: marked INTERRUPTED (kept, {size / 1e6:.0f} MB). Recording "
                                          f"stopped at about {clock(last)} when the app closed or crashed.",
                           part["streamer"])
        out.append(f.name)
    return out


# ===================== start with Windows (only when you press the button) =====================
LNK_NAME = "AI Clipping Studio.lnk"


def startup_dir():
    over = os.environ.get("CLIPSTUDIO_STARTUP_DIR")          # tests use a scratch folder
    if over:
        return Path(over)
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def startup_status():
    lnk = startup_dir() / LNK_NAME
    return {"exists": lnk.exists(), "path": str(lnk), "target": str(store.BASE / "start_studio.bat"),
            "folder": str(startup_dir())}


def create_startup():
    folder = startup_dir()
    if not folder.is_dir():
        raise store.Bad(f"Your Startup folder was not found ({folder}).")
    lnk = folder / LNK_NAME
    env = {**os.environ, "CS_LNK": str(lnk), "CS_TARGET": str(store.BASE / "start_studio.bat"),
           "CS_DIR": str(store.BASE), "CS_ARGS": "--minimized"}
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:CS_LNK);"
          "$s.TargetPath=$env:CS_TARGET;$s.Arguments=$env:CS_ARGS;$s.WorkingDirectory=$env:CS_DIR;"
          "$s.WindowStyle=7;$s.Description='Starts AI Clipping Studio when you log in. Delete this shortcut to stop it.';"
          "$s.Save()")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], env=env,
                       capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
    if r.returncode != 0 or not lnk.exists():
        raise store.Bad("Could not create the shortcut. " + (r.stderr or "")[:200])
    store.log_recovery("startup", f"Startup shortcut created: {lnk}")
    return startup_status()


def remove_startup():
    lnk = startup_dir() / LNK_NAME
    if lnk.exists():
        lnk.unlink()
        store.log_recovery("startup", f"Startup shortcut removed: {lnk}")
    return startup_status()
