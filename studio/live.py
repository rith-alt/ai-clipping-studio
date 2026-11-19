"""Live mode: record live streams with Streamlink, read public chat, and cut a clip when chat spikes.

Pieces:
  Recorder   one per streamer. Streamlink copies the stream (no re-encoding) into .ts parts. A small
             .idx file next to each part says "at this wall-clock time the file had this many bytes",
             so a clip can be cut from a file that is still being written.
  ChatHub    ONE anonymous, read-only connection to Twitch chat for all streamers (asyncio thread).
  Detector   counts chat per 10 s and compares it with the previous 5 minutes.
  make_hooks 3 hook texts built only from real signals (chat words, spike strength, game).
  live_clip  a job in the existing one-at-a-time queue: cuts the clip with ffmpeg.
Nothing is ever posted anywhere. Clips land in the Library as "Needs review".
"""
import asyncio
import bisect
import json
import random
import re
import shutil
import ssl
import statistics
import subprocess
import threading
import time
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path

import psutil

import captions
import jobs
import layout
import recovery
import store
from recovery import NET

TS = 188                         # MPEG-TS packet size
CHUNK = TS * 512                 # ~96 KB per read
BUCKET = 10                      # seconds per chat bucket
HISTORY = 30                     # 30 x 10 s = the previous 5 minutes
WARMUP = 12                      # need 2 minutes of chat before judging
LIVE_CHAT_DIR = store.DATA / "live_chat"
READING = set()                  # recording files a clip job is reading right now

# Accounts that are bots on most channels (their messages are not "chat excitement").
BOTS = {"nightbot", "streamelements", "moobot", "fossabot", "streamlabs", "wizebot", "soundalerts", "sery_bot",
        "botrixoficial", "kofistreambot", "commanderroot", "pokemoncommunitygame", "blerp", "own3d",
        "streamstickers", "frostytoolsdotcom", "tangiabot", "creatisbot", "lumiastream", "deepbot", "coebot",
        "phantombot", "ankhbot", "vivbot", "supibot", "potatbotat", "fischl_bot", "songlistbot"}
INVISIBLE = re.compile("[͏­​-‏⁠-⁤﻿\U000e0000-\U000e007f]")   # anti-dup tricks
URL_RE = re.compile(r"(https?://|www\.|\b[a-z0-9-]+\.(com|net|org|gg|tv|ly|io|xyz|ru)\b/?)", re.I)
STOP = set("""I A AN THE TO IS IT IT'S ITS YOU YOUR U AND OF IN THAT THIS HE HIS SHE HER WE MY ME SO ON FOR BE ARE WAS
JUST LIKE BUT AT WITH HAVE HAS DO DOES DID IM I'M GET GOT CAN WILL ALL OR IF THEY THEM THERE WHAT'S HOW WHY WHO
WHEN BEEN AM AS BY FROM UP OUT ABOUT ONE YEAH YES YA OK OKAY DONT DON'T THATS THAT'S HES HE'S CHAT NOT HIM
THEN THAN TOO VERY REALLY GONNA WANNA SEE SAY SAID OUR US HERE WOULD COULD SHOULD THEIR""".split())


def utc_iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def local_iso(t):
    return datetime.fromtimestamp(t).isoformat(timespec="seconds")


def clock(t):
    return datetime.fromtimestamp(t).strftime("%H:%M:%S")


# ===================== chat words =====================
def norm_token(tok):
    """'LMAOOOO' -> 'LMAO', 'www' -> laugh marker, '???' -> '?'. Returns '' for tokens to ignore."""
    tok = INVISIBLE.sub("", tok)
    if not tok or tok.startswith("@") or URL_RE.search(tok):
        return ""
    if re.fullmatch(r"[wｗ]{2,}", tok) or re.fullmatch(r"ｗ+", tok):      # Japanese laughing (lower-case w)
        return "ｗ"
    t = tok.strip(".,;:\"'()[]{}<>*~`").upper() or tok
    if re.fullmatch(r"[?!]+", t):
        return "?" if "?" in t else "!"
    t = re.sub(r"(.)\1{2,}", r"\1", t)          # collapse 3+ repeats
    if re.fullmatch(r"([WLF])\1+", t):           # 'WW' -> 'W' (but keep 'GG')
        t = t[0]
    if t in STOP or len(t) > 30:
        return ""
    return t


def tokens(text, emotes=()):
    out = {norm_token(w) for w in text.split()}
    out.update(e.upper() for e in emotes)
    if "草" in text:                              # Japanese laughing
        out.add("草")
    out.discard("")
    return out


# ===================== spike detector =====================
class Detector:
    """Counts chat in 10 s buckets. Fires when a bucket is clearly louder than the previous 5 minutes."""

    def __init__(self, name, cfg, on_event=None, log=True):
        self.name, self.cfg, self.on_event = name, cfg, on_event
        self.hist = deque(maxlen=HISTORY)
        self.cur = None
        self.last = None                 # summary of the last closed bucket
        self.last_event_t = -1e18
        if on_event is not None:               # live: never fire twice for the same spike after a restart
            try:
                self.last_event_t = store.last_event_time(name) or -1e18
            except Exception:
                pass
        self.events = 0
        self.lock = threading.Lock()
        self.log_file = None
        if log:
            LIVE_CHAT_DIR.mkdir(parents=True, exist_ok=True)

    def _new(self, t):
        return {"t": t, "n": 0, "raw": 0, "users": Counter(), "words": Counter(), "long": Counter()}

    def _keep(self, b, user, text):
        """Spam / bot-flood filter. Returns False for messages that should not count."""
        if user in BOTS or URL_RE.search(text) or len(text) > 350:
            return False
        if b["users"][user] >= 2:                  # one person spamming counts at most twice per 10 s
            return False
        if len(text) >= 40:
            key = text.strip().lower()
            if b["long"][key] >= 5:                # identical long message flood (bots / copypasta raid)
                return False
            b["long"][key] += 1
        return True

    def add(self, ts, user, text, emotes=()):
        with self.lock:
            self._advance(ts // BUCKET * BUCKET)
            b = self.cur
            b["raw"] += 1
            user = (user or "").lower()
            if not self._keep(b, user, text):
                return
            b["n"] += 1
            b["users"][user] += 1
            b["words"].update(tokens(text, emotes))

    def tick(self, now):
        """Close buckets whose time is over even if nobody is typing."""
        with self.lock:
            if self.cur is not None:
                self._advance((now - 1) // BUCKET * BUCKET)

    def _advance(self, bt):
        if self.cur is None:
            self.cur = self._new(bt)
            return
        if bt <= self.cur["t"]:
            return
        t0 = self.cur["t"]
        self._close(self.cur)
        for k in range(1, min(int((bt - t0) // BUCKET), HISTORY + 1)):
            self._close(self._new(t0 + k * BUCKET))          # quiet buckets count as 0 messages
        self.cur = self._new(bt)

    def _close(self, b):
        cfg = self.cfg()
        n, hist = b["n"], list(self.hist)
        base = statistics.median(hist) if hist else None
        x = round(n / (base + 1), 2) if base is not None else None
        top = [[w, c] for w, c in b["words"].most_common(10)]
        self.last = {"t": b["t"], "n": n, "raw": b["raw"], "users": len(b["users"]), "base": base, "x": x,
                     "top": top, "warm": len(hist) >= WARMUP, "hist": len(hist)}
        self._log(self.last)
        self.hist.append(n)
        if (len(hist) >= WARMUP and x >= cfg["live_threshold"] and n >= cfg["live_min_msgs"]
                and b["t"] - self.last_event_t >= cfg["live_gap"]):
            self.last_event_t = b["t"]
            self.events += 1
            ev = {"streamer": self.name, "t": b["t"], "fired": b["t"] + BUCKET, "msgs": n,
                  "users": len(b["users"]), "baseline": base, "x": x, "top": top,
                  "reason": f"{n} messages in 10 s vs normal {base:g} ({x}x normal)"}
            if self.on_event:
                try:
                    self.on_event(ev)
                except Exception as e:          # never let a clip problem stop chat counting
                    print(f"[live] event handler error: {e}")

    def _log(self, s):
        """Save per-bucket counts (no usernames) so detection can be checked or replayed later."""
        if self.on_event is None or not LIVE_CHAT_DIR.is_dir():
            return
        day = datetime.fromtimestamp(s["t"]).strftime("%Y%m%d")
        try:
            with open(LIVE_CHAT_DIR / f"{self.name}_{day}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(s, ensure_ascii=False) + "\n")
        except OSError:
            pass


# ===================== honest hooks =====================
CATEGORIES = [
    ("laugh", re.compile(r"^(LUL|LULW|LMAO|LMFAO|LOL|KEKW|KEK|OMEGALUL|ICANT|HAHA(HA)*|AHAHA\w*|XD|DEAD|SKULL|"
                         r"KEKL|PEPELAUGH|LAUGH|💀|😂|🤣|草|ｗ|笑)$"),
     ["CHAT LOST IT", "CHAT COULD NOT STOP LAUGHING"]),
    ("hype", re.compile(r"^(POG|POGGERS|POGCHAMP|POGU|PAGMAN|PAGCHOMP|W|LETSGO|LFG|GG|CLUTCH|HUGE|INSANE|GOAT|"
                        r"EZ|HYPE|LETS|🔥|GIGACHAD|CHAD)$"),
     ["CHAT WENT CRAZY", "CHAT EXPLODED"]),
    ("shock", re.compile(r"^(WHAT|WTF|OMG|HUH|BRO|BRUH|NAH|NAHH|MONKAS|MONKAW|D:|\?|WAIT|NOWAY|😳|😱|😨)$"),
     ["CHAT COULD NOT BELIEVE IT", "CHAT WAS SHOCKED"]),
    ("sad", re.compile(r"^(L|F|RIP|SADGE|OOF|NO|NOO|PAIN|BIBLETHUMP|SADDEST|😭|😢)$"),
     ["CHAT FELT THIS ONE", "CHAT WAS IN PAIN"]),
]


def clean_hook(text):
    t = re.sub(r"[^A-Za-z0-9 !?.\-]", "", text).strip().upper()
    t = re.sub(r"\s+", " ", t)
    try:
        return store.parse_hook(t) and t
    except store.Bad:
        return ""


SPIKE_X = 2.0      # hooks that say chat "went wild" / "lost it" need at least this much more chat than normal


def make_hooks(ev, game=""):
    """3 hook options from real signals only. Each comes with the reason it is true.

    Claims about chat reacting strongly are only used when chat really was >= SPIKE_X times normal
    (a manual 'Clip now' in a quiet chat gets neutral hooks)."""
    msgs = max(1, ev.get("msgs") or 0)
    words = [(w, c) for w, c in (ev.get("top") or [])]
    x = ev.get("x") or 0
    spike = x >= SPIKE_X and (ev.get("msgs") or 0) >= 5
    cands = []

    if spike:
        best = None
        for cat, rx, texts in CATEGORIES:
            hits = [(w, c) for w, c in words if rx.match(w)]
            share = sum(c for _, c in hits) / msgs
            if hits and share >= 0.15 and (best is None or share > best[1]):
                best = (cat, share, hits, texts)
        if best:
            cat, share, hits, texts = best
            why = ", ".join(f"{w} in {c} of {msgs} messages" for w, c in hits[:3])
            for t in texts:
                cands.append((t, f"{cat}: {why}; chat was {x}x normal"))

    for w, c in words:                              # chat's own most repeated (English-font-safe) word
        if c >= 5 and c / msgs >= 0.2 and re.fullmatch(r"[A-Z0-9!?]{1,14}", w) and w not in ("?", "!"):
            cands.append((f"CHAT SPAMMED {w}", f"'{w}' was in {c} of {msgs} messages in those 10 s"))
            break

    if spike:
        cands.append((f"CHAT GOT {int(x)}X LOUDER",
                      f"{ev.get('msgs')} messages in 10 s vs a normal {ev.get('baseline')} ({x}x normal)"))

    g = re.sub(r"[^A-Za-z0-9 !?.\-]", "", game or "").strip().upper()
    g = re.sub(r"\s+", " ", g)
    prefix = "CHAT GOES WILD IN " if spike else "THIS "
    suffix = "" if spike else " MOMENT"
    if g and len(prefix + g + suffix) > 40:
        g = g[:40 - len(prefix + suffix)].rsplit(" ", 1)[0]
    if g:
        cands.append((prefix + g + suffix, f"stream category is '{game}'" + (f" and chat was {x}x normal" if spike else "")))

    if spike:
        cands.append(("CHAT WENT WILD", f"chat was {x}x normal"))
        cands.append(("WAIT FOR IT", "the chat spike comes later in the clip, not in the first 3 seconds"))
    else:
        cands.append(("WATCH THIS", "neutral hook: chat was not clearly louder than normal, so no claim is made"))
        cands.append(("CLIP OF THE STREAM", "neutral hook, no claim"))
    out, seen = [], set()
    for t, why in cands:
        t = clean_hook(t)
        if t and t not in seen:
            seen.add(t)
            out.append({"text": t, "why": why})
        if len(out) == 3:
            break
    return out


# ===================== chat connection =====================
class _TestDeath(BaseException):
    """Test only: ends the chat thread the way an unexpected fatal error would."""



class ChatHub:
    """One anonymous, read-only IRC connection to Twitch chat for all watched channels."""
    HOST, PORT = "irc.chat.twitch.tv", 6697

    def __init__(self, on_msg):
        self.on_msg = on_msg
        self.want, self.joined = set(), set()
        self.state, self.detail = "off", ""
        self.thread = None
        self.last_rx = 0.0
        self.reconnects = 0
        self.wake = False                 # set when the internet comes back: retry now instead of waiting
        self.down_since = None            # when the connection was lost (for the recovery log)
        self.next_try = None
        self.kill = False                 # test only: drop the connection now
        self.restarts = deque(maxlen=20)  # watchdog restarts of the chat thread
        NET.listeners.append(self._net_back)

    def _net_back(self):
        self.wake = True

    def alive(self):
        return bool(self.thread and self.thread.is_alive())

    def set_channels(self, names):
        self.want = set(names)
        if self.want and not self.alive():
            self.start_thread()

    def start_thread(self):
        self.thread = threading.Thread(target=self._run, daemon=True, name="chat")
        self.thread.start()

    def _run(self):
        try:
            asyncio.run(self._main())
        except BaseException as e:                     # the watchdog restarts the thread
            self.state, self.detail = "stopped", jobs.short(f"chat stopped: {type(e).__name__}: {e}", 120)

    async def _main(self):
        backoff = 2
        while True:
            if not self.want:
                self.state, self.detail = "off", ""
                self.down_since = None
                await asyncio.sleep(1)
                continue
            try:
                await self._session()
                backoff = 2
            except Exception as e:
                self.detail = jobs.short(f"{type(e).__name__}: {e}", 120)
            self.joined.clear()
            now = time.time()
            if self.down_since is None:
                self.down_since = now
                store.log_recovery("chat", f"Chat connection lost at {clock(now)}: {self.detail or 'closed'}. "
                                           "Reconnecting by itself.")
            self.state = "reconnecting" if NET.online else "offline"
            self.reconnects += 1
            self.next_try = time.time() + backoff
            self.wake = False
            while time.time() < self.next_try and not self.wake:    # growing wait, cut short when internet returns
                await asyncio.sleep(0.5)
            backoff = min(60, backoff * 2)

    async def _session(self):
        if recovery.TEST and (store.DATA / "CRASH_CHAT").exists():
            raise _TestDeath("test: chat thread killed")            # test only
        self.state = "connecting"
        host, port = (("127.0.0.1", 9) if recovery.fake_offline() else (self.HOST, self.PORT))
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=ssl.create_default_context(), server_hostname=self.HOST), 20)

        async def send(line):
            writer.write((line + "\r\n").encode("utf-8"))
            await writer.drain()

        await send("CAP REQ :twitch.tv/tags twitch.tv/commands")
        await send("PASS SCHMOOPIIE")                         # anonymous login (read only)
        await send(f"NICK justinfan{random.randint(10000, 99999)}")
        self.last_rx = time.time()
        sync = asyncio.create_task(self._sync(send))
        try:
            while True:
                if self.kill or recovery.fake_offline():
                    self.kill = False
                    raise ConnectionError("connection dropped (test)")
                if recovery.TEST and (store.DATA / "CRASH_CHAT").exists():
                    raise _TestDeath("test: chat thread killed")
                try:
                    raw = await asyncio.wait_for(reader.readline(), 5 if recovery.TEST else 30)
                except asyncio.TimeoutError:
                    if time.time() - self.last_rx > 100:
                        raise ConnectionError("chat went silent")
                    if time.time() - self.last_rx > 25:
                        await send("PING :tmi.twitch.tv")
                    continue
                if not raw:
                    raise ConnectionError("Twitch closed the chat connection")
                self.last_rx = time.time()
                await self._handle(raw.decode("utf-8", "replace").rstrip("\r\n"), send)
        finally:
            sync.cancel()
            writer.close()

    async def _sync(self, send):
        """Join/leave channels as streamers are started/stopped. Max ~1 join per 0.6 s (limit is 20/10 s)."""
        while True:
            for ch in sorted(self.want - self.joined):
                await send(f"JOIN #{ch}")
                self.joined.add(ch)
                await asyncio.sleep(0.6)
            for ch in sorted(self.joined - self.want):
                await send(f"PART #{ch}")
                self.joined.discard(ch)
            await asyncio.sleep(1)

    async def _handle(self, line, send):
        if line.startswith("PING"):
            await send("PONG" + line[4:])
            return
        tags = {}
        if line.startswith("@"):
            tagstr, _, line = line[1:].partition(" ")
            for kv in tagstr.split(";"):
                k, _, v = kv.partition("=")
                tags[k] = v
        if " 001 " in line[:40]:
            self.state, self.detail = "connected", ""
            if self.down_since is not None:
                now = time.time()
                store.log_recovery("chat", f"Chat reconnected at {clock(now)} after {recovery.dur_text(now - self.down_since)} "
                                           f"(lost at {clock(self.down_since)}). Messages in that time were not counted.")
                self.down_since = None
            return
        if line.split(" ")[1:2] == ["RECONNECT"]:
            raise ConnectionError("Twitch asked to reconnect")
        m = re.match(r"^:([A-Za-z0-9_]+)!\S+ PRIVMSG #([A-Za-z0-9_]+) :(.*)$", line)
        if not m:
            if " NOTICE " in line:
                self.detail = jobs.short(line.split(" :", 1)[-1], 120)
            return
        user, chan, text = m.group(1), m.group(2), m.group(3)
        if text.startswith("\x01ACTION "):
            text = text[8:].rstrip("\x01")
        emotes = []
        if tags.get("emotes"):
            for item in tags["emotes"].split("/"):
                _, _, ranges = item.partition(":")
                first = ranges.split(",")[0]
                try:
                    a, b = (int(v) for v in first.split("-"))
                    emotes.append(text[a:b + 1])
                except ValueError:
                    pass
        self.on_msg(chan, user, text, emotes)


# ===================== video timestamps (so clips are cut by real video time) =====================
def ts_keyframes(buf):
    """[(offset, pts_seconds)] for video keyframes in whole TS packets. Offset = the PAT just before, if close."""
    out, pat = [], None
    for i in range(0, len(buf) - TS + 1, TS):
        b1 = buf[i + 1]
        if not b1 & 0x40:                           # not the start of a payload unit
            continue
        pid = (b1 & 0x1F) << 8 | buf[i + 2]
        if pid == 0:
            pat = i
            continue
        afc = buf[i + 3] >> 4 & 3
        po, rai = 4, False
        if afc & 2:
            al = buf[i + 4]
            rai = bool(al and buf[i + 5] & 0x40)    # random access indicator = keyframe
            po = 5 + al
        if not rai or not afc & 1 or po + 14 > TS:
            continue
        p = i + po
        if buf[p:p + 3] != b"\0\0\1" or not 0xE0 <= buf[p + 3] <= 0xEF or not buf[p + 7] & 0x80:
            continue
        q = p + 9
        pts = ((buf[q] >> 1) & 7) << 30 | buf[q + 1] << 22 | (buf[q + 2] >> 1) << 15 | buf[q + 3] << 7 | buf[q + 4] >> 1
        out.append((pat if pat is not None and i - pat <= TS * 8 else i, pts / 90000))
    return out


def mp4_boxes(data, start=0, end=None):
    end = len(data) if end is None else end
    i = start
    while i + 8 <= end:
        size, hdr = int.from_bytes(data[i:i + 4], "big"), 8
        if size == 1:
            size, hdr = int.from_bytes(data[i + 8:i + 16], "big"), 16
        elif size == 0:
            size = end - i
        if size < hdr:
            return
        yield data[i + 4:i + 8], i + hdr, i + size
        i += size


def mp4_video_info(moov):
    """(video track id, timescale) from an fMP4 'moov' box."""
    for typ, a, b in mp4_boxes(moov, 8):
        if typ != b"trak":
            continue
        tid = scale = None
        vide = False
        for t2, a2, b2 in mp4_boxes(moov, a, b):
            if t2 == b"tkhd":
                tid = int.from_bytes(moov[a2 + 12:a2 + 16] if moov[a2] == 0 else moov[a2 + 20:a2 + 24], "big")
            elif t2 == b"mdia":
                for t3, a3, b3 in mp4_boxes(moov, a2, b2):
                    if t3 == b"mdhd":
                        scale = int.from_bytes(moov[a3 + 12:a3 + 16] if moov[a3] == 0 else moov[a3 + 20:a3 + 24], "big")
                    elif t3 == b"hdlr" and moov[a3 + 8:a3 + 12] == b"vide":
                        vide = True
        if vide and tid and scale:
            return tid, scale
    return None


def moof_video(moof, tid, scale):
    """(start time in seconds, starts with keyframe True/False/None) of the video in an fMP4 'moof' box."""
    for typ, a, b in mp4_boxes(moof, 8):
        if typ != b"traf":
            continue
        track = base = default_flags = first_flags = None
        for t2, a2, b2 in mp4_boxes(moof, a, b):
            if t2 == b"tfhd":
                fl = int.from_bytes(moof[a2 + 1:a2 + 4], "big")
                track = int.from_bytes(moof[a2 + 4:a2 + 8], "big")
                p = a2 + 8 + (8 if fl & 1 else 0) + (4 if fl & 2 else 0) + (4 if fl & 8 else 0) + (4 if fl & 0x10 else 0)
                if fl & 0x20:
                    default_flags = int.from_bytes(moof[p:p + 4], "big")
            elif t2 == b"tfdt":
                base = int.from_bytes(moof[a2 + 4:a2 + 12] if moof[a2] == 1 else moof[a2 + 4:a2 + 8], "big")
            elif t2 == b"trun":
                fl = int.from_bytes(moof[a2 + 1:a2 + 4], "big")
                n = int.from_bytes(moof[a2 + 4:a2 + 8], "big")
                p = a2 + 8 + (4 if fl & 1 else 0)
                if fl & 4:
                    first_flags = int.from_bytes(moof[p:p + 4], "big")
                elif fl & 0x400 and n:
                    q = p + (4 if fl & 0x100 else 0) + (4 if fl & 0x200 else 0)
                    first_flags = int.from_bytes(moof[q:q + 4], "big")
        if track == tid and base is not None:
            f = first_flags if first_flags is not None else default_flags
            return base / scale, (None if f is None else not f & 0x10000)
    return None


# ===================== recorder =====================
def find_pat(buf):
    """Offset of the first TS packet that starts a PAT (a clean place to start a new file), else None."""
    for i in range(0, len(buf) - 3, TS):
        if buf[i] == 0x47 and buf[i + 1] & 0x40 and ((buf[i + 1] & 0x1F) << 8 | buf[i + 2]) == 0:
            return i
    return None


def disk_free(path):
    try:
        return psutil.disk_usage(Path(path).anchor or str(path)).free
    except OSError:
        return None


def proxy_args():
    """Test only: a dead proxy makes streamlink fail exactly like it does without internet."""
    return ["--http-proxy", "http://127.0.0.1:9"] if recovery.fake_offline() else []


def backoff(fails):
    """Growing wait between retries: 5, 10, 20, 40, 60, 60 ... seconds."""
    return min(60, 5 * 2 ** max(0, fails - 1))


def probe(name):
    """Is the channel live? Returns (state, meta or message, quality names). One streamlink call."""
    exe = shutil.which("streamlink")
    if not exe:
        return "error", "streamlink not found", []
    try:
        r = subprocess.run([exe, "--json", *proxy_args(), f"twitch.tv/{name}"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=40, creationflags=jobs.NO_WINDOW)
        d = json.loads(r.stdout or "{}")
    except subprocess.TimeoutExpired:
        return "error", "Live check timed out (internet?)", []
    except OSError as e:
        return "error", f"Could not run streamlink: {e}", []
    except ValueError:
        return "error", "Could not read streamlink output", []
    if d.get("streams"):
        m = d.get("metadata") or {}
        meta = {"title": m.get("title") or "", "category": m.get("category") or "",
                "stream_id": m.get("id") or "", "display_name": m.get("author") or name}
        return "live", meta, list(d["streams"].keys())
    err = d.get("error", "")
    if "No playable streams" in err:
        return "offline", {}, []
    return "error", jobs.short(err or "Unknown streamlink result", 120), []


class Recorder:
    def __init__(self, mgr, name):
        self.mgr, self.name = mgr, name
        self.state, self.detail = "starting", ""
        self.quality = None
        self.meta = {}
        self.part = None                  # file being written now
        self.part_bytes = 0
        self.session_bytes = 0
        self.parts_made = 0
        self.errors = deque(maxlen=6)
        self.log = deque(maxlen=20)
        self.proc = None
        self.started = time.time()
        self.rec_since = None
        self.last_data = time.time()      # watchdog: when video bytes last arrived
        self.ad_until = 0.0               # Twitch ad break: no video expected until then
        self.next_try = None
        self.fails = 0
        self.gave_up = False              # set by the watchdog when it stops restarting this recorder
        self.stop_evt = threading.Event()
        self.wake_evt = threading.Event()  # internet is back: retry now
        self.thread = threading.Thread(target=self._loop, daemon=True, name=f"rec-{name}")
        NET.listeners.append(self.wake_evt.set)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_evt.set()
        self.wake_evt.set()
        p = self.proc
        if p and p.poll() is None:
            jobs.kill_tree(p.pid)
        try:
            NET.listeners.remove(self.wake_evt.set)
        except ValueError:
            pass

    def alive(self):
        return self.thread.is_alive()

    def _err(self, msg):
        self.errors.append(f"{clock(time.time())} {msg}")

    def _wait(self, sec):
        self.next_try = time.time() + sec
        self.wake_evt.clear()
        end = self.next_try
        while not self.stop_evt.is_set() and not self.wake_evt.is_set() and time.time() < end:
            self.wake_evt.wait(min(1.0, end - time.time()))
        self.next_try = None

    def _gap(self, reason):
        """No video is being recorded from now on (until recording starts again)."""
        if self.rec_since:                     # nothing to log if this run never recorded yet
            start = min(self.last_data, getattr(self, "gap_from", None) or self.last_data)
            self.gap_from = None
            self.gap_at = start
            store.open_gap(self.name, start, reason)

    def _offline_wait(self):
        self.fails += 1
        wait = backoff(self.fails)
        self.state = "offline"
        self.detail = (f"OFFLINE: waiting for internet since {clock(NET.since)}. Try {self.fails} failed; "
                       f"next try at {clock(time.time() + wait)} (or as soon as the internet is back).")
        self._wait(wait)

    def _low_disk(self):
        free = disk_free(store.rec_dir())
        need = store.live_settings()["live_min_free_gb"] * 1e9
        return free is not None and free < need, free

    def _loop(self):
        try:
            while not self.stop_evt.is_set():
                low, free = self._low_disk()
                if low:
                    self.state = "stopped"
                    self.detail = f"Stopped: low disk space ({free / 1e9:.1f} GB free)."
                    self.mgr.warn(f"{self.name}: recording stopped because the disk is almost full "
                                  f"({free / 1e9:.1f} GB free).")
                    return
                if not store.has_permission(self.name):
                    self.state, self.detail = "stopped", "Stopped: permission is not confirmed."
                    return
                if not NET.online:
                    self._gap("internet down")
                    self._offline_wait()
                    continue
                st, meta, names = self._probe()
                if self.stop_evt.is_set():
                    break
                if st == "offline":
                    self._gap("stream offline")
                    self.state, self.detail = "waiting", f"Stream offline (checked {clock(time.time())}). Checking again every 60 s."
                    self.fails = 0
                    self._wait(60)
                    continue
                if st != "live":
                    if not NET.online:
                        self._gap("internet down")
                        self._offline_wait()
                        continue
                    self.fails += 1
                    wait = backoff(self.fails)
                    self.state = "error"
                    self.detail = f"{meta} Retry {self.fails} at {clock(time.time() + wait)}."
                    self._err(meta)
                    self._wait(wait)
                    continue
                self.meta = meta
                wanted = store.live_settings()["live_quality"].split(",")
                cap = (store.streamer_by_name(self.name) or {}).get("quality_cap") or ""
                if cap:                                      # per-streamer limit, e.g. many streams at once
                    capn = int(cap.rstrip("p"))
                    wanted = [q for q in wanted if q[:1].isdigit() and int(q.split("p")[0]) <= capn] or [cap, "best"]
                if not any(q in names for q in wanted):
                    self.state = "error"
                    self.detail = (f"None of the qualities {','.join(wanted)} is offered. "
                                   f"Available: {', '.join(n for n in names if n[0].isdigit())}. Retrying in 2 min.")
                    self._err(self.detail)
                    self._wait(120)
                    continue
                got = self._record(",".join(wanted))
                if self.stop_evt.is_set():
                    break
                why = getattr(self, "kill_reason", "") or ("internet down" if not NET.online else "stream dropped")
                self.kill_reason = ""
                self._gap(why)
                if got:
                    self.fails = 0
                    self.state = "reconnecting"
                    self.detail = f"Recording stopped at {clock(self.last_data)} ({why}). Reconnecting..."
                    gap_at = getattr(self, "gap_at", None) or self.last_data
                    self.detail = f"Recording stopped at {clock(gap_at)} ({why}). Reconnecting..."
                    store.log_recovery("gap", f"Recording stopped at {clock(gap_at)} ({why}). "
                                              "Reconnecting by itself.", self.name)
                    self._wait(5)
                else:
                    self.fails += 1
                    wait = backoff(self.fails)
                    self.state = "reconnecting"
                    self.detail = f"Streamlink gave no video ({why}). Retry {self.fails} at {clock(time.time() + wait)}."
                    self._wait(wait)
        except Exception as e:
            self.state, self.detail = "error", f"Recorder crashed: {e}"
            self._err(self.detail)
            self._gap("recorder error")
            return
        if self.state != "error" or self.stop_evt.is_set():
            self.state = "stopped"
            if not self.detail.startswith("Stopped:"):
                self.detail = "Stopped."

    def _probe(self):
        return probe(self.name)

    def _read_err(self, p):
        for raw in p.stderr:
            s = raw.decode("utf-8", "replace").strip()
            if not s:
                continue
            self.log.append(s)
            m = re.search(r"Opening stream: (\S+)", s)
            if m:
                self.quality = m.group(1)
            if "advertisement" in s.lower():
                self.detail = "Twitch ad break: Streamlink skips ads, so the file pauses."
                m = re.search(r"break of (\d+) seconds", s)
                self.ad_until = time.time() + (int(m.group(1)) if m else 90) + 20
            if re.search(r"\berror\b", s, re.I):
                self._err(jobs.short(s, 160))

    def _open_part(self, fmt, init=b""):
        """Start a new part file. fmt is 'ts' or 'fmp4'. An fMP4 part starts with the stream header (init)."""
        folder = store.rec_dir() / self.name
        folder.mkdir(parents=True, exist_ok=True)
        ext = ".mp4" if fmt == "fmp4" else ".ts"
        base = f"{self.name}_{datetime.now():%Y%m%d-%H%M%S}"
        path = folder / f"{base}{ext}"
        k = 2
        while path.exists() or path.with_suffix(".idx").exists():
            path = folder / f"{base}_{k}{ext}"
            k += 1
        f = open(path, "wb")
        idx = open(path.with_suffix(".idx"), "w", encoding="utf-8")
        idx.write("#" + json.dumps({"streamer": self.name, "started": time.time(), "quality": self.quality,
                                    "format": fmt, "file": path.name, **self.meta}, ensure_ascii=False) + "\n")
        self.part, self.part_bytes = path, 0
        if init:
            f.write(init)
            self.part_bytes = len(init)
        idx.write(f"{time.time():.2f} {self.part_bytes}\n")
        idx.flush()
        self.parts_made += 1
        self.mgr.in_use.add(str(path))
        store.add_part(self.name, path, fmt, time.time())       # so a crash can be detected at the next start
        return f, idx

    def _close_part(self, f, idx):
        if f:
            f.flush()
            f.close()
        if idx:
            idx.write(f"{time.time():.2f} {self.part_bytes}\n")
            idx.close()
        if self.part:
            self.mgr.in_use.discard(str(self.part))
            try:
                store.update_part(self.part, status="complete", ended=time.time(), last_write=time.time(),
                                  bytes=self.part_bytes)
            except Exception as e:
                print(f"[live] could not save part state: {e}")
            try:
                import facecam_auto                    # is the saved facecam box still right? (every few hours)
                facecam_auto.maybe_check(self.mgr.worker, self.name)
            except Exception as e:
                print(f"[live] facecam check not queued: {e}")
        self.part = None

    def _record(self, quality):
        exe = shutil.which("streamlink")
        cmd = [exe, "--stdout", "--loglevel", "info", "--retry-open", "3", *proxy_args(),
               f"twitch.tv/{self.name}", quality]
        self.quality = None
        self.last_data = time.time()
        self.state, self.detail = "connecting", "Opening the stream..."
        self.proc = p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         stdin=subprocess.DEVNULL, creationflags=jobs.NO_WINDOW,
                                         bufsize=CHUNK * 8)
        threading.Thread(target=self._read_err, args=(p,), daemon=True, name=f"rec-log-{self.name}").start()
        st = {"f": None, "idx": None, "part_start": 0.0, "last_idx": time.time(), "got": 0,
              "part_len": store.live_settings()["live_part_min"] * 60}
        fmt = None                 # Twitch sends MPEG-TS for most channels, fragmented MP4 for some
        init = b""                 # fMP4 stream header (ftyp + moov), repeated at the start of every part
        vinfo = None               # fMP4 (video track id, timescale)
        buf = b""
        last_disk = time.time()

        def write(out, now, split_ok_at=None):
            """Write bytes; rotate to a new part at a clean point once the part is long enough."""
            if st["f"] is None:
                st["f"], st["idx"] = self._open_part(fmt)
                st["part_start"] = now
                self.state, self.detail = "recording", ""
                self.rec_since = self.rec_since or now
                self.fails = 0
                gap = store.close_gap(self.name, now)
                if gap:
                    store.log_recovery("resumed", f"Recording again at {clock(now)}. No video from {clock(gap[0])} "
                                                  f"to {clock(now)} ({recovery.dur_text(now - gap[0])}, {gap[1]}).",
                                       self.name)
            elif split_ok_at is not None and now - st["part_start"] >= st["part_len"]:
                k = split_ok_at
                if k:
                    st["f"].write(out[:k])
                    self.part_bytes += k
                    self.session_bytes += k
                    out = out[k:]
                self._close_part(st["f"], st["idx"])
                st["f"], st["idx"] = self._open_part(fmt, init if fmt == "fmp4" else b"")
                st["part_start"] = now
                st["part_len"] = store.live_settings()["live_part_min"] * 60
                threading.Thread(target=self._refresh_meta, daemon=True).start()
            if fmt == "ts" and out:                       # note the real video time of each keyframe
                for rel, pts in ts_keyframes(out):
                    st["idx"].write(f"k {self.part_bytes + rel} {pts:.3f} {now:.2f} 1\n")
            st["f"].write(out)
            self.part_bytes += len(out)
            self.session_bytes += len(out)
            st["got"] += len(out)

        try:
            while True:
                data = p.stdout.read(CHUNK)           # buffered: waits for a full ~96 KB chunk (or the end)
                if not data:
                    break
                buf += data
                now = time.time()
                self.last_data = now
                if fmt is None:
                    if len(buf) < 8:
                        continue
                    fmt = "fmp4" if buf[4:8] in (b"ftyp", b"styp") else "ts"
                    if fmt == "ts" and buf[0] != 0x47:
                        self._err("Stream data is neither MPEG-TS nor MP4; recording it as-is.")
                if fmt == "ts":
                    n = len(buf) // TS * TS                # whole 188-byte packets only
                    if n:
                        out, buf = buf[:n], buf[n:]
                        k = None
                        if st["f"] is not None and now - st["part_start"] >= st["part_len"]:
                            k = find_pat(out)              # split where a new Twitch segment starts
                            if k is None and now - st["part_start"] >= st["part_len"] + 20:
                                k = 0                      # no clean point for 20 s: split here anyway
                        write(out, now, k)
                else:
                    # Only whole MP4 boxes are written, so every index offset is a box boundary.
                    pos = 0
                    while len(buf) - pos >= 8:
                        size = int.from_bytes(buf[pos:pos + 4], "big")
                        typ = buf[pos + 4:pos + 8]
                        if size == 1 and len(buf) - pos >= 16:
                            size = int.from_bytes(buf[pos + 8:pos + 16], "big")
                        if size < 8 or size > 512 * 1024 * 1024:
                            raise RuntimeError(f"Broken MP4 data from Streamlink (box size {size}).")
                        if len(buf) - pos < size:
                            break
                        box = buf[pos:pos + size]
                        pos += size
                        if typ in (b"ftyp", b"moov"):
                            if typ == b"ftyp":
                                init = b""
                            else:
                                vinfo = mp4_video_info(box)
                            init += box
                        if typ == b"moof":
                            write(b"", now, 0)             # rotation (if due) happens before a fragment
                            st["idx"].write(f"m {self.part_bytes}\n")
                            mv = moof_video(box, *vinfo) if vinfo else None
                            if mv and mv[1] is not False:          # keyframe fragments only (keeps .idx small)
                                sync = "-" if mv[1] is None else int(mv[1])
                                st["idx"].write(f"k {self.part_bytes} {mv[0]:.3f} {now:.2f} {sync}\n")
                        write(box, now)
                    buf = buf[pos:]
                if st["f"] is not None and now - st["last_idx"] >= 1:
                    st["f"].flush()                        # bytes must be on disk before the index says so
                    st["idx"].write(f"{now:.2f} {self.part_bytes}\n")
                    st["idx"].flush()
                    st["last_idx"] = now
                    if now - st.get("last_db", 0) >= 5:       # crash recovery knows how far the file got
                        st["last_db"] = now
                        store.update_part(self.part, last_write=now, bytes=self.part_bytes)
                        prev = st.get("rate_prev")
                        if prev and now > prev[0]:
                            self.rate_bps = 0.7 * (getattr(self, "rate_bps", 0) or 0) + \
                                0.3 * max(0.0, (self.part_bytes - prev[1]) / (now - prev[0]))
                        st["rate_prev"] = (now, self.part_bytes)
                if now - last_disk >= 10:
                    last_disk = now
                    low, free = self._low_disk()
                    if low:
                        self.mgr.warn(f"{self.name}: recording stopped because the disk is almost full "
                                      f"({free / 1e9:.1f} GB free).")
                        self.detail = f"Stopped: low disk space ({free / 1e9:.1f} GB free)."
                        self.stop_evt.set()
                if self.stop_evt.is_set():
                    jobs.kill_tree(p.pid)
                    break
                if recovery.TEST and (store.DATA / f"CRASH_{self.name}").exists():
                    raise RuntimeError("test: recorder crash")       # test only
        finally:
            self._close_part(st["f"], st["idx"])
            if p.poll() is None:
                jobs.kill_tree(p.pid)
            p.wait()
            self.proc = None
        return st["got"]

    def _refresh_meta(self):
        st, meta, _ = self._probe()
        if st == "live":
            self.meta = meta


# ===================== reading recordings back =====================
def read_idx(path):
    """Returns (meta, walls, offsets). For fMP4 parts meta['moofs'] lists where each fragment starts."""
    meta, walls, offs, moofs, keys = {}, [], [], [], []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("#"):
                    try:
                        meta = json.loads(line[1:])
                    except ValueError:
                        pass
                    continue
                if line.startswith("m "):
                    try:
                        moofs.append(int(line[2:]))
                    except ValueError:
                        pass
                    continue
                if line.startswith("k "):                # keyframe: offset, video time, clock time, sync
                    try:
                        _, o, pts, w, sy = line.split()
                        keys.append((int(o), float(pts), float(w), None if sy == "-" else sy == "1"))
                    except ValueError:
                        pass
                    continue
                a, _, b = line.strip().partition(" ")
                try:
                    w, o = float(a), int(b)
                except ValueError:
                    continue
                if offs and o < offs[-1]:
                    continue
                walls.append(w)
                offs.append(o)
    except OSError:
        pass
    meta["moofs"] = moofs
    meta["keys"] = keys
    return meta, walls, offs


def media_for(idx, meta):
    """The recording file an .idx belongs to (.ts or .mp4)."""
    name = meta.get("file")
    if name and re.fullmatch(r"[A-Za-z0-9_\-]+\.(ts|mp4)", name):
        return idx.with_name(name)
    return idx.with_suffix(".ts")


def offset_at(walls, offs, t):
    """Bytes the file had at wall time t."""
    i = bisect.bisect_right(walls, t) - 1
    return offs[max(0, i)]


def wall_at(walls, offs, off):
    """Approximate wall time when byte `off` arrived (linear between index points)."""
    i = bisect.bisect_right(offs, off) - 1
    if i < 0:
        return walls[0]
    if i >= len(offs) - 1 or offs[i + 1] == offs[i]:
        return walls[i]
    return walls[i] + (off - offs[i]) / (offs[i + 1] - offs[i]) * (walls[i + 1] - walls[i])


def back_to_pat(path, off, max_back=6_000_000):
    """Move a start offset back to the start of a Twitch segment (PAT + keyframe) for a clean first frame."""
    off = off // TS * TS
    start = off - min(off, max_back) // TS * TS        # keep the scan on 188-byte packet boundaries
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            data = fh.read(off - start + TS)
    except OSError:
        return off
    best = None
    i = (off - start) // TS * TS
    while i >= 0:
        if data[i:i + 1] == b"\x47" and len(data) > i + 2 and data[i + 1] & 0x40 and \
                ((data[i + 1] & 0x1F) << 8 | data[i + 2]) == 0:
            best = start + i
            break
        i -= TS
    return best if best is not None else off


def plan_segments(name, a, b):
    """Byte ranges of the recordings that cover wall time a..b (can span two parts).

    MPEG-TS: start moved back to a Twitch segment start (PAT + keyframe).
    fMP4: start at a fragment ('moof') ~3 s early; the part's header (bytes before the first moof)
    is put in front of the piece, because an MP4 cannot be opened without it."""
    folder = store.rec_dir() / name
    segs = []
    for idx in sorted(folder.glob("*.idx")):
        meta, walls, offs = read_idx(idx)
        media = media_for(idx, meta)
        if not media.exists() or len(walls) < 2 or walls[-1] < a or walls[0] > b:
            continue
        size = media.stat().st_size
        eo = min(offset_at(walls, offs, b), size)
        if meta.get("format") == "fmp4":
            moofs = [m for m in meta["moofs"] if m < eo]
            if not moofs:
                continue
            target = offset_at(walls, offs, a - 3) if a - 3 > walls[0] else 0
            so = max([m for m in moofs if m <= target], default=moofs[0])
            prefix = meta["moofs"][0]
        else:
            so = 0 if a <= walls[0] else back_to_pat(media, offset_at(walls, offs, a))
            eo = eo // TS * TS
            prefix = 0
        if eo - so < TS * 100:
            continue
        segs.append({"path": str(media), "start": so, "end": eo, "prefix": prefix,
                     "format": meta.get("format", "ts"), "start_wall": wall_at(walls, offs, so),
                     "end_wall": wall_at(walls, offs, eo), "meta": meta})
    if segs and segs[0]["format"] == "fmp4":
        segs = [x for x in segs if x["format"] == "fmp4"]
    return segs


def plan_clip(name, t0, t1):
    """Plan a cut using the real video timestamps saved while recording.

    Twitch sends video in bursts, so 'when the bytes arrived' is only a rough clock. Instead:
    latency L = smallest (arrival clock - video time) near the event (= how far the newest video lags),
    so clock time T shows video time T - L. The cut starts at the keyframe just before t0 - L and ends
    at the first keyframe after t1 - L. Returns None if the recording has no keyframe times."""
    folder = store.rec_dir() / name
    parts = []
    for idx in sorted(folder.glob("*.idx")):
        meta, walls, offs = read_idx(idx)
        if len(walls) < 2 or walls[-1] < t0 - 600 or walls[0] > t1 + 120 or not meta["keys"]:
            continue
        media = media_for(idx, meta)
        if media.exists():
            parts.append((meta, walls, offs, media))
    if not parts:
        return None
    parts.sort(key=lambda x: x[1][0])
    keys = [(pts, wall, i, off, sync) for i, (meta, _, _, _) in enumerate(parts) for off, pts, wall, sync in meta["keys"]]
    # Stay inside one continuous run of video time (a reconnect starts a new timeline).
    near = min(range(len(keys)), key=lambda j: abs(keys[j][1] - t0))
    lo = hi = near
    while lo > 0 and -0.5 <= keys[lo][0] - keys[lo - 1][0] < 300:
        lo -= 1
    while hi < len(keys) - 1 and -0.5 <= keys[hi + 1][0] - keys[hi][0] < 300:
        hi += 1
    run = keys[lo:hi + 1]
    near_run = [k for k in run if t0 - 120 <= k[1] <= t1 + 120] or run
    lat = min(k[1] - k[0] for k in near_run)
    s, e = t0 - lat, t1 - lat
    starts = [k for k in run if k[0] <= s + 0.05 and k[4] is not False]
    late = not starts
    start = starts[-1] if starts else next((k for k in run if k[4] is not False), run[0])
    ends = [k for k in run if k[0] >= e + 0.3]
    end = ends[0] if ends else None
    ready = end is not None and end[3] <= parts[end[2]][3].stat().st_size
    segs = []
    last_i = end[2] if end else run[-1][2]
    for i in range(start[2], last_i + 1):
        meta, walls, offs, media = parts[i]
        fmt = meta.get("format", "ts")
        prefix = meta["moofs"][0] if fmt == "fmp4" and meta["moofs"] else 0
        a = start[3] if i == start[2] else prefix
        b = end[3] if end and i == end[2] else offs[-1]
        b = min(b, media.stat().st_size)
        if fmt != "fmp4":
            b = b // TS * TS
        if b > a:
            segs.append({"path": str(media), "start": a, "end": b, "prefix": prefix, "format": fmt, "meta": meta,
                         "start_wall": start[0] + lat if i == start[2] else walls[0], "end_wall": walls[-1]})
    if not segs:
        return None
    avail_end = end[0] if end else run[-1][0]
    pre = max(0.0, s - start[0])
    dur = min(t1 - t0, avail_end - start[0] - pre)
    return {"segs": segs, "pre": round(pre, 3), "dur": round(dur, 3), "ready": ready, "late_start": late,
            "latency": round(lat, 2)}


def latest_wall(name):
    folder = store.rec_dir() / name
    best = 0.0
    for idx in folder.glob("*.idx"):
        try:
            if idx.stat().st_mtime < time.time() - 3600:
                continue
        except OSError:
            continue
        _, walls, _ = read_idx(idx)
        if walls:
            best = max(best, walls[-1])
    return best


def copy_segments(segs, piece):
    """Copy the byte ranges into one piece file. For fMP4 the stream header goes first (once)."""
    def copy(fh, start, end, out):
        fh.seek(start)
        left = end - start
        while left > 0:
            data = fh.read(min(1 << 20, left))
            if not data:
                break
            out.write(data)
            left -= len(data)

    with open(piece, "wb") as out:
        for i, s in enumerate(segs):
            READING.add(s["path"])
            try:
                with open(s["path"], "rb") as fh:
                    if i == 0 and s.get("prefix"):
                        copy(fh, 0, s["prefix"], out)
                    copy(fh, s["start"], s["end"], out)
            finally:
                READING.discard(s["path"])


def encode(worker, jid, piece, pre, dur, hook, out, name, style=None, peak_pos=None, pick=None, extra=None):
    """Same x264 settings as the VOD clips, in the chosen layout (one per clip, picked from its signals, or the
    one you chose), hook for the first 3 s. Returns the layout info for the .info.json.
    Optional second pass (Hooks settings): cold open and/or a sound cue from your folder."""
    import hooks_v2
    first_hook, plan = hooks_v2.plan_for(hook, style) if hooks_v2.enabled() else (hook, None)
    args, lay = layout.for_streamer(name, first_hook, style, source=piece, start=pre, dur=dur, pick=pick, extra=extra)
    for _ in range(60):                       # wait (max 2 min) if memory is very low
        if psutil.virtual_memory().available > 350e6:
            break
        worker.step(jid, f"Waiting for free memory ({psutil.virtual_memory().available / 1e6:.0f} MB free)...")
        time.sleep(2)
        if jid in worker.cancel_ids:
            raise jobs.Cancelled()
    worker.step(jid, f"Making the vertical clip ({layout.NAMES[lay['used']]} layout, about a minute)...")
    tmp = jobs.temp_name(out)
    inp, args = jobs.exact_cut(piece, pre, dur, args)     # both streams start at exactly 0, same length
    code, lines = worker.run(jid, ["ffmpeg", "-n", "-loglevel", "error", *inp, *args, tmp], step="Encoding: ")
    if code != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise jobs.Fail("Encoding the clip failed. " + jobs.last_error(lines))
    try:
        lay["sync_check"] = jobs.av_check(tmp, "clip")
    except jobs.Fail:
        tmp.unlink(missing_ok=True)
        raise
    if plan:
        worker.step(jid, "Hook pass (cold open / sound cue)...")
        cfg = {**layout.layout_settings_now(), **({"layout": style["layout"]} if style and style.get("layout") else {})}
        tmp, extras = hooks_v2.run_plan(worker, jid, tmp, plan, lay, cfg, style, peak_pos)
        lay["hook_extras"] = extras
        try:
            lay["sync_check"] = jobs.av_check(tmp, "clip after the hook pass")
        except jobs.Fail:
            tmp.unlink(missing_ok=True)
            raise
        if plan.get("hook_text"):
            lay.setdefault("hook_on_screen", {"text": layout.hook_text(hook), "seconds": 3,
                                              "placement": layout.hook_filter(hook, lay["used"], cfg, style)[1]})
    lay["_out"] = str(jobs.finish_output(tmp, out))      # never overwrites an existing clip
    return lay


def meta_game(name):
    r = MANAGER.recs.get(name) if MANAGER else None
    return (r.meta.get("category") if r else "") or ""


def register_live_clip(jid, ev, out, info, clip_start, clip_end, variant="", parent_id=None):
    probe = jobs.ffprobe(out)
    Path(out).with_suffix(".info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False), "utf-8")
    root = store.clips_dir()
    store.add_clip(path=str(Path(out).resolve()), root=str(root), streamer=ev["streamer"], vod="live",
                   moment=ev["t"], start=clip_start, end=clip_end, size=Path(out).stat().st_size,
                   duration=probe.get("duration"), width=probe.get("width"), height=probe.get("height"),
                   session_id=None, job_id=jid, kind="live", review="needs_review", event_id=ev["id"],
                   variant=variant, parent_id=parent_id, game=info.get("game"))
    return store.clip_by_path(Path(out).resolve()), probe


# ===================== the clip jobs (run in the shared queue) =====================
def live_clip_job(worker, jid, p):
    ev = store.event(p["event_id"])
    if not ev:
        raise jobs.Fail("That live event is gone.")
    name, s = ev["streamer"], ev["settings"]
    done = store.clip_for_event(ev["id"])
    if done:                                  # never cut the same event twice (e.g. resumed after a crash)
        store.update_event(ev["id"], status="clipped", clip_id=done["id"])
        return "done", f"Already cut before: {Path(done['path']).name}. Not cut again.", {}
    store.update_event(ev["id"], status="cutting", job_id=jid)
    try:
        return _live_clip(worker, jid, ev, name, s)
    except jobs.Cancelled:
        store.update_event(ev["id"], status="cancelled", message="Cancelled.")
        raise
    except jobs.Fail as e:
        store.update_event(ev["id"], status="failed", message=str(e))
        raise


def _live_clip(worker, jid, ev, name, s):
    if not store.has_permission(name):
        raise jobs.Fail(f"Permission for {name} is not confirmed.")
    import smartlen
    sl = smartlen.settings()
    smart = smartlen.smart_on(sl)
    if smart:                                 # wide window: search before the spike + room for the reaction
        t0, t1 = smartlen.window(ev["t"], sl)
        wait_s = max(60.0, t1 - time.time() + sl["clip_live_safety"] + 30)
        worker.step(jid, f"Waiting until the recording has the whole moment (smart length: video up to "
                         f"{t1 - ev['t']:.0f} s after the chat spike is needed)...")
    else:
        t0, t1 = ev["t"] - s["live_before"], ev["t"] + s["live_after"]
        wait_s = 60.0
        worker.step(jid, "Waiting until the recording has the whole moment...")
    deadline = time.time() + wait_s
    short_note = ""
    while True:
        plan = plan_clip(name, t0, t1)
        if plan is not None and plan["ready"]:
            break
        if plan is None and latest_wall(name) >= t1 + 1:     # older recordings without keyframe times
            break
        if jid in worker.cancel_ids:
            raise jobs.Cancelled()
        rec = MANAGER.recs.get(name) if MANAGER else None
        if time.time() > deadline or not rec or rec.state != "recording":
            short_note = "The recording did not reach the end of the planned clip, so the clip is shorter."
            break
        time.sleep(1)
    if plan is not None:
        segs, pre, dur = plan["segs"], plan["pre"], plan["dur"]
        if plan["late_start"]:
            short_note = (short_note + " " if short_note else "") + \
                "The recording started after the planned clip start."
    else:
        segs = plan_segments(name, t0 - 1, t1 + 1)
        if not segs:
            raise jobs.Fail("No recorded video covers this moment (the recording was not running then).")
        pre = max(0.0, t0 - segs[0]["start_wall"])
        covered = sum(x["end_wall"] - x["start_wall"] for x in segs)
        dur = min(t1 - t0, covered - pre)
    if dur < 5:
        raise jobs.Fail(f"Only {max(0, dur):.0f} s of video was recorded for this moment. Not enough for a clip.")

    folder = store.clips_dir() / f"live_{name}_{datetime.fromtimestamp(ev['t']):%Y%m%d}"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"live_{name}_{datetime.fromtimestamp(ev['t']):%H%M%S}_e{ev['id']}.mp4"
    if out.exists():
        out = folder / f"{out.stem}_{jobs.stamp()}.mp4"
    piece = folder / f"piece_live_{jid}.{'mp4' if segs[0]['format'] == 'fmp4' else 'ts'}"
    piece2 = folder / f"piece_live_{jid}_cut.mp4"
    worker.step(jid, "Copying the moment out of the recording...")
    sp, peak_pos, enc_piece, pre0 = None, s["live_before"], piece, pre
    pm, pick, best = None, None, None
    try:
        copy_segments(segs, piece)
        if smart:
            chat, base = smartlen.live_chat_rate(name, t0, t1)
            sp = smartlen.analyse(worker, jid, piece, pre + ev["t"] - t0, name,
                                  [(pre + x - t0, r) for x, r in chat], base, sl)
            sp_words, sp_loud = sp.pop("_words", []), sp.pop("_loud", [])
            sp.pop("_scene", None)
            peak_pos = smartlen.main_in_clip(sp)
            try:                                   # post-worthy: 3+ signals together, no menus, best line, layout
                import postworthy
                import channels as _ch
                worker.step(jid, "Checking if the moment is post-worthy (signals, picture, best line)...")
                pm = postworthy.plan_moment(
                    piece, sp["start"], sp["end"] - sp["start"], name,
                    {"x": ev.get("x"), "msgs": ev.get("msgs"), "top": ev.get("top") or [], "display": name},
                    postworthy.words_in(sp_words, sp["start"], sp["end"]),
                    postworthy.loud_in(sp_loud, sp["start"], sp["end"]), _ch.pre_guess(ev), peak_pos)
                pm["_words"] = postworthy.words_in(sp_words, sp["start"], sp["end"])   # for the hook (not saved)
            except Exception as e:
                print(f"[live] post-worthy check failed (clip made anyway): {e}")
            if s.get("pw_min") and (not pm or pm["score"] < s["pw_min"]):     # Clip old content: >= 70 only
                raise jobs.NotMade((pm or {}).get("score"), "; ".join((pm or {}).get("reasons") or []) or
                                   "could not be scored")
            if pm:
                go, why = postworthy.gate(pm)
                if not go:
                    store.update_event(ev["id"], status="skipped", message=f"Not post-worthy: {why}")
                    return "done", f"Skipped: not post-worthy ({why}). No clip made.", {}
                pick = {"layout": pm["layout"], "why": pm["why"], "by": "auto (this clip's signals)"}
                best = pm.get("best_line")
            if sp["keep"]:
                enc_piece = smartlen.cut_dead_air(worker, jid, piece, sp["keep"], piece2)
                pre, dur = 0.0, sp["length"]
            else:
                pre, dur = sp["start"], sp["end"] - sp["start"]
            if sp["piece_seconds"] < (t1 - t0) - 5:
                short_note = (short_note + " " if short_note else "") +                     f"Only {sp['piece_seconds']:.0f} s of video was there to choose from (wanted {t1 - t0:.0f} s)."
        if s.get("pw_min") and not pm:
            raise jobs.NotMade(None, "could not be scored (smart length is off)")
        hooks = ev["hooks"] or []
        import channels
        import hooks_v2
        guess = channels.pre_guess(ev)
        style = channels.style(guess)                    # a clear Funny chat spike gets the Funny look now
        if hooks_v2.enabled():                           # 3 grounded options in the channel's style
            sig = hooks_v2.signals_from_event(ev, ev.get("game") or meta_game(name), name, peak_pos)
            if pm:                                       # payoff, loudness, transcript (best line) for the hook list
                import hooks_v4
                hooks_v4.enrich(sig, pm, pm.get("_words"))
            hook, opts = hooks_v2.choose(sig, guess, style)
            hooks = [{"text": o["text"], "why": o["support"], "support": o["support"]} for o in opts]
        else:
            hook = "" if style and style["hook_mode"] == "none" else (hooks[0]["text"] if hooks else "")
        hook_source = None
        if best and not (style and style.get("hook_mode") == "none"):     # the real best line of the transcript
            hook = best["text"]
            hook_source = f"best line of the transcript, said at {best['at']:.0f} s: \"{best['sentence']}\" ({best['why']})"
            hooks = [{"text": best["text"], "why": hook_source, "support": hook_source, "quote": True}] + \
                [h for h in hooks if h["text"] != best["text"]][:2]
        elif pm:
            hook_source = "no strong line in the transcript: " + ("neutral/grounded hook" if hook else "no hook")
        lay = encode(worker, jid, enc_piece, pre, dur, hook, out, name, style, peak_pos=peak_pos, pick=pick,
                     extra={"comment_prompt": (pm or {}).get("comment_prompt"), "rows": (pm or {}).get("rows")})
        out = Path(lay.pop("_out"))
    finally:
        piece.unlink(missing_ok=True)
        piece2.unlink(missing_ok=True)

    real = jobs.ffprobe(out).get("duration")
    if real is not None and real < dur * 0.9:
        short_note = (short_note + " " if short_note else "") + \
            f"Clip is {real:.1f} s, shorter than the planned {dur:.0f} s (less video was recorded than expected)."
    clip_start = segs[0]["start_wall"] + pre if not sp else t0 + sp["start"] - pre0
    clip_end = clip_start + dur if not sp else t0 + sp["end"] - pre0
    meta = segs[0]["meta"]
    first = segs[0]
    info = {
        "credit": f"Clip from twitch.tv/{name}",
        "streamer": name,
        "streamer_display_name": meta.get("display_name"),
        "source_stream_link": f"https://www.twitch.tv/{name}",
        "stream_id": meta.get("stream_id"),
        "stream_title": meta.get("title"),
        "game": ev.get("game") or meta.get("category"),
        "vod_note": "Recorded live. A Twitch VOD (if the streamer keeps one) will appear on the channel's "
                    "Videos page; its exact timestamp is not known here.",
        "event_time_local": local_iso(ev["t"]),
        "event_time_utc": utc_iso(ev["t"]),
        "clip_start_utc": utc_iso(clip_start),
        "clip_end_utc": utc_iso(clip_end),
        "clip_seconds": round(dur, 2),
        "seconds_into_recording_file": round(clip_start - float(meta.get("started") or first["start_wall"]), 1),
        "recording_files": [Path(x["path"]).name for x in segs],
        "event": {"why": ev["reason"], "messages_10s": ev["msgs"], "chatters_10s": ev["users"],
                  "normal_10s": ev["baseline"], "x_normal": ev["x"], "top_chat_words": ev["top"]},
        "hook_used": hook,
        "hook_options": hooks,
        "hook_source": hook_source,
        "hook_peak_pos": peak_pos,
        "post_worthy_gate": {k: (pm or {}).get(k) for k in ("score", "label", "signals_on", "reasons", "layout", "why",
                                                            "best_line", "comment_prompt")} if pm else None,
        "smart_length": sp or {"mode": "fixed", "reason": f"fixed rule: {s['live_before']} s before, "
                                                            f"{s['live_after']} s after the chat spike"},
        "layout": lay,
        "hook_note": "Hooks are made only from chat words, spike strength and the stream category. "
                     "No speech or captions yet.",
        "settings": s,
        "note": short_note,
        "source": {"segments": [{k: x[k] for k in ("path", "start", "end", "prefix", "format")} for x in segs],
                   "pre": round(sp["start"] if sp else pre, 3),
                   "dur": round((sp["end"] - sp["start"]) if sp else dur, 3),
                   "window_start_wall": t0, "window_pre": round(pre0, 3)},
        "review": "needs_review",
        "made_by": "Studio Live mode (automatic)",
        "made_at": datetime.now().isoformat(timespec="seconds"),
        "permission_note": next((x["note"] for x in store.streamers() if x["username"] == name), ""),
    }
    c, probe = register_live_clip(jid, ev, out, info, clip_start, clip_end)
    if lay["note"]:
        short_note = (short_note + " " if short_note else "") + lay["note"]
        info["note"] = short_note
        Path(out).with_suffix(".info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False), "utf-8")
    store.update_event(ev["id"], status="clipped", clip_id=c["id"] if c else None, message=short_note)
    if MANAGER:
        MANAGER.clips_made[name] += 1
    if c:
        worker.clip_made(c["id"])             # names, title, automatic captions (queued after this job)
        c = store.clip(c["id"])
    return "done", f"Made {Path(c['path']).name if c else out.name} ({probe.get('duration', 'N/A')} s).",         {"clips": [Path(c["path"]).name if c else out.name]}


def rehook_job(worker, jid, p):
    """Make a new version of a live clip with another of its hook options (the original is kept)."""
    c = store.clip(p["clip_id"])
    if not c:
        raise jobs.Fail("That clip is gone.")
    src = Path(c["path"])
    info = json.loads(src.with_suffix(".info.json").read_text("utf-8"))
    if not store.has_permission(info["streamer"]):
        raise jobs.Fail(f"Permission for {info['streamer']} is not confirmed.")
    opts = info.get("hook_options") or []
    k = int(p["index"])
    if not 0 <= k < len(opts):
        raise jobs.Fail("Unknown hook option.")
    segs = info["source"]["segments"]
    for x in segs:
        f = Path(x["path"])
        if not f.exists() or f.stat().st_size < x["end"]:
            raise jobs.Fail("The recording this clip came from was deleted, so it cannot be re-made.")
        if not store.inside(f, store.rec_dir()):
            raise jobs.Fail("The recording is outside the recordings folder.")
    root = store.family_root(c)
    done = [x for x in store.clip_children(root["id"], "hook") if x["job_id"] == jid]
    if done:                                  # finished before a crash
        return "done", f"Already made: {Path(done[0]['path']).name}.", {}
    # Named after the original clip (a version of a captioned copy has no captions until they are added).
    out = Path(root["path"]).with_name(f"{Path(root['path']).stem}_hook{k + 1}.mp4")
    piece = src.with_name(f"piece_live_{jid}.{'mp4' if segs[0].get('format') == 'fmp4' else 'ts'}")
    worker.step(jid, "Copying the moment out of the recording...")
    try:
        copy_segments(segs, piece)
        import channels
        lay = encode(worker, jid, piece, info["source"]["pre"], info["source"]["dur"], opts[k]["text"], out,
                     info["streamer"], channels.style(root.get("channel")))
        out = Path(lay.pop("_out"))
    finally:
        piece.unlink(missing_ok=True)
    old_note = info.get("note") or ""
    prev_lay_note = (info.get("layout") or {}).get("note")
    if prev_lay_note:
        old_note = old_note.replace(prev_lay_note, "").strip()
    info2 = {k2: v for k2, v in info.items() if k2 not in ("captions", "captioned_from", "original_file_name",
                                                            "title", "description", "hashtags")}
    info2.update({"hook_used": opts[k]["text"], "layout": lay, "note": (old_note + " " + lay["note"]).strip(),
                  "review": "needs_review", "made_at": datetime.now().isoformat(timespec="seconds"),
                  "remade_from": Path(root["path"]).name})
    ev = store.event(c["event_id"]) or {"id": c["event_id"], "streamer": c["streamer"], "t": c["moment"]}
    nc, _ = register_live_clip(jid, ev, out, info2, c["start"], c["end"], variant="hook", parent_id=root["id"])
    if nc:
        worker.clip_made(nc["id"])
        out = Path(store.clip(nc["id"])["path"])
    return "done", f"Made {out.name} with hook '{opts[k]['text']}'.", {"clips": [out.name]}


# ===================== manager =====================
MANAGER = None


class LiveManager:
    def __init__(self, worker, cpu_ref):
        global MANAGER
        MANAGER = self
        self.worker, self.cpu_ref = worker, cpu_ref
        self.recs, self.detectors = {}, {}
        self.in_use = set()
        self.clips_made = Counter()
        self.last_event = {}
        self.warnings = deque(maxlen=8)
        self.lock = threading.Lock()
        self.chat = ChatHub(self._on_msg)
        saved = store.live_states()      # survives crashes / power loss
        self.auto_started = {n for n, x in saved.items() if x["running"] and x["auto"]}
        self.manual_stop = {n for n, x in saved.items() if x["manual_stop"]}
        self.restarts = {}               # watchdog: streamer -> times of automatic restarts
        self.gave_up = {}                # streamer -> message (watchdog stopped restarting it)
        self.auto_info = {"last_check": None, "detail": "", "checking": None, "log": deque(maxlen=12)}
        self.auto_wake = threading.Event()
        self.ready = threading.Event()      # set when start-up recovery is done
        NET.listeners.append(self.auto_wake.set)          # internet back: check right away
        worker.extra["live_clip"] = live_clip_job
        worker.extra["live_rehook"] = rehook_job
        try:
            store.rec_dir().mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        threading.Thread(target=self._housekeeping, daemon=True, name="live-house").start()
        threading.Thread(target=self._auto_loop, daemon=True, name="live-auto").start()

    def warn(self, msg):
        self.warnings.append({"t": time.time(), "msg": msg})

    def active(self):
        return [n for n, r in self.recs.items() if r.alive()]

    # ---- start / stop ----
    def start_all(self):
        """Start every permitted Twitch streamer (up to the limit; health checks still apply)."""
        started, skipped = [], []
        for x in store.streamers():
            n = x["username"]
            if not n or not x["permission"] or n in self.active() or (x.get("platform") or "twitch") != "twitch":
                continue
            try:
                self.start(n)
                started.append(n)
            except store.Bad as e:
                skipped.append(f"{n}: {e}")
        return started, skipped

    def stop_all(self):
        stopped = []
        for n in list(self.active()):
            try:
                self.stop(n)
                stopped.append(n)
            except Exception:
                pass
        return stopped

    def start(self, name, auto=False, resumed=False):
        if not auto:
            self.manual_stop.discard(name)
        with self.lock:
            if not store.has_permission(name):
                raise store.Bad(f"Permission for {name} is not confirmed. Tick the box on the Streamers page.")
            if name in self.active():
                raise store.Bad(f"{name} is already running.")
            limit = store.live_settings()["live_max"]
            if limit and len(self.active()) >= limit:
                raise store.Bad(f"Limit reached: {limit} streamer(s) at once. Stop one, or raise the limit "
                                "(or choose Unlimited) in Settings after testing your PC.")
            import hwprofile
            h = hwprofile.health([self.recs[n] for n in self.active() if n in self.recs])
            if not h["ok"] and not resumed:
                raise store.Bad("New recordings are paused: " + "; ".join(h["reasons"]) +
                                ". Running recordings are not stopped. (Limits: Settings -> Hardware.)")
            low, free = self._low_disk()
            if low:
                raise store.Bad(f"Not enough free disk space ({free / 1e9:.1f} GB free).")
            r = Recorder(self, name)
            self.recs[name] = r
            if name not in self.detectors or not resumed:
                self.detectors[name] = Detector(name, store.live_settings, on_event=self._on_event)
            r.start()
            self.chat.set_channels(self.active())
            self.gave_up.pop(name, None)
            store.set_live_state(name, running=1, auto=1 if auto else 0, manual_stop=0)

    def stop(self, name, auto=False):
        r = self.recs.get(name)
        if not r or not r.alive():
            raise store.Bad(f"{name} is not running.")
        r.stop()
        self.chat.set_channels([n for n in self.active() if n != name])
        if not auto:
            self.manual_stop.add(name)      # Auto mode must not restart something you stopped
        self.auto_started.discard(name)
        store.set_live_state(name, running=0, auto=0, manual_stop=0 if auto else 1)

    def stop_all(self):
        """App closing: stop recorders cleanly (parts are closed and marked complete). Their 'running' flag is
        kept, so they are resumed at the next start."""
        for r in list(self.recs.values()):
            r.stop()
        t = time.time() + 6
        for r in list(self.recs.values()):
            r.thread.join(max(0.1, t - time.time()))

    # ---- crash recovery ----
    def recover(self):
        """At start: cut-off recordings -> interrupted, unfinished events -> cut, streamers that were on -> on."""
        recovery.recover_parts()
        for e in store.events_with_status("waiting"):
            if store.clip_for_event(e["id"]):
                store.update_event(e["id"], status="clipped")
                continue
            self._submit(e["id"], e["streamer"], e["t"])
            store.log_recovery("job", f"Event at {clock(e['t'])} had not been cut yet: queued now.", e["streamer"])
        for e in store.events_with_status("queued", "cutting"):
            j = store.job(e["job_id"]) if e["job_id"] else None
            if j and j["status"] in ("failed", "cancelled") and not store.clip_for_event(e["id"]):
                store.update_event(e["id"], status=j["status"], message=j["message"])
        saved = store.live_states()
        todo = [n for n, x in saved.items() if x["running"] and n not in self.active()]
        for name in todo:
            if not store.has_permission(name):
                store.set_live_state(name, running=0)
                store.log_recovery("resume", f"{name} was on before, but Permission is no longer confirmed: not "
                                             "resumed.", name)
                continue
            try:
                self.start(name, auto=bool(saved[name]["auto"]))
                if saved[name]["auto"]:
                    self.auto_started.add(name)
                store.log_recovery("resume", f"{name} was on when the app stopped: resumed. It records again as soon "
                                             "as the stream is LIVE.", name)
            except store.Bad as e:
                store.log_recovery("resume", f"{name} was on before but could not be resumed: {e}", name)
        self.ready.set()

    # ---- watchdog ----
    WATCH_STALL = 60                 # seconds without video while 'recording' = stuck connection
    RESTART_LIMIT = 6                # automatic restarts allowed ...
    RESTART_WINDOW = 1800            # ... per 30 minutes, then it gives up with a message

    def _budget(self, name):
        now = time.time()
        ts = [t for t in self.restarts.get(name, []) if now - t < self.RESTART_WINDOW]
        self.restarts[name] = ts
        return len(ts) < self.RESTART_LIMIT

    def _give_up(self, name, what):
        msg = (f"Gave up on {what} after {self.RESTART_LIMIT} automatic restarts in "
               f"{self.RESTART_WINDOW // 60} min. Press Start to try again.")
        self.gave_up[name] = msg
        self.warn(f"{name}: {msg}" if not name.startswith("_") else msg)
        store.log_recovery("giveup", msg, "" if name.startswith("_") else name)

    def _watchdog(self):
        now = time.time()
        for name, r in list(self.recs.items()):
            if name in self.gave_up:
                continue
            if r.alive():
                if recovery.fake_offline() and r.proc and r.proc.poll() is None:
                    r.kill_reason = "internet down"          # test only: a fake outage drops the connection
                    jobs.kill_tree(r.proc.pid)
                    continue
                # 1) connected but no video for too long (and no ad break / internet outage explains it)
                stall = now - r.last_data
                if (r.state == "recording" and stall > self.WATCH_STALL and now > r.ad_until and r.proc
                        and r.proc.poll() is None):
                    offline = not NET.online
                    if not offline and not self._budget(name):
                        self._give_up(name, "the recording")
                        r.stop()
                        continue
                    if not offline:
                        self.restarts.setdefault(name, []).append(now)
                    r.kill_reason = "internet down" if offline else f"no video for {int(stall)} s (stuck connection)"
                    r.gap_from = r.last_data          # data still in the pipe arrives late; the gap starts here
                    store.log_recovery("restart", f"Watchdog: no video for {int(stall)} s while recording"
                                                  f"{' (internet is down)' if offline else ''}. Restarted the "
                                                  "recording connection.", name)
                    jobs.kill_tree(r.proc.pid)
                continue
            # 2) the recorder stopped by itself (not Stop, low disk or permission): start it again
            if r.stop_evt.is_set() or r.detail.startswith("Stopped:"):
                continue
            if store.live_states().get(name, {}).get("running") != 1:
                continue
            if not self._budget(name):
                self._give_up(name, "the recording")
                continue
            self.restarts.setdefault(name, []).append(now)
            store.log_recovery("restart", f"Watchdog: the recorder stopped without being asked "
                                          f"({r.state}: {r.detail or 'no message'}). Restarted it.", name)
            try:
                self.start(name, auto=name in self.auto_started, resumed=True)
            except store.Bad as e:
                store.log_recovery("restart", f"Watchdog restart failed: {e}", name)
        # 3) chat thread died while channels are wanted
        if self.chat.want and not self.chat.alive():
            if self._budget("_chat"):
                self.restarts.setdefault("_chat", []).append(now)
                store.log_recovery("restart", f"Watchdog: the chat connection stopped "
                                              f"({self.chat.detail or 'no error'}). Restarted it.")
                self.chat.start_thread()
            elif "_chat" not in self.gave_up:
                self._give_up("_chat", "the chat connection")

    def _low_disk(self):
        free = disk_free(store.rec_dir())
        return (free is not None and free < store.live_settings()["live_min_free_gb"] * 1e9), free

    # ---- chat -> detector -> event ----
    def _on_msg(self, chan, user, text, emotes):
        d = self.detectors.get(chan)
        if d is not None and chan in self.chat.want:
            d.add(time.time(), user, text, emotes)

    def _on_event(self, ev, manual=False):
        name = ev["streamer"]
        r = self.recs.get(name)
        s = store.live_settings()
        game = (r.meta.get("category") if r else "") or ""
        hooks = make_hooks(ev, game)
        status, msg = "waiting", ""
        if not r or r.state != "recording":
            status, msg = "skipped", "Not recording at that moment, so no clip."
        elif not store.has_permission(name):
            status, msg = "skipped", "Permission not confirmed."
        eid = store.add_event(streamer=name, t=ev["t"], fired=ev["fired"], msgs=ev["msgs"], users=ev["users"],
                              baseline=ev["baseline"], x=ev["x"], top=ev["top"], hooks=hooks, game=game,
                              reason=ev["reason"], status=status, message=msg, settings=s)
        self.last_event[name] = {**ev, "id": eid, "status": status}
        if status == "waiting":
            delay = 2 if manual else s["live_delay"]
            threading.Timer(delay, self._submit, args=(eid, name, ev["t"])).start()
        return eid

    def _submit(self, eid, name, t):
        """Fair queue: a streamer with many clips already waiting goes behind the others (priority 2). When the
        queue is longer than the limit, the WEAKEST waiting event (lowest x normal) is dropped, with the reason.
        Recording is never blocked by the queue."""
        import hwprofile
        waiting = [j for j in store.open_jobs("live_clip") if j["status"] == "queued"]
        mine = sum(1 for j in waiting if (store.event(j["params"].get("event_id")) or {}).get("streamer") == name)
        prio = 1 if mine < 3 else 2
        jid = self.worker.submit("live_clip", f"Live clip: {name} at {clock(t)}", {"event_id": eid}, prio=prio)
        store.update_event(eid, status="queued", job_id=jid)
        limit = hwprofile.settings()["queue_max_live"]
        waiting = [j for j in store.open_jobs("live_clip") if j["status"] == "queued"]
        if len(waiting) > limit:
            evs = [(store.event(j["params"].get("event_id")) or {}, j) for j in waiting]
            ev, j = min(evs, key=lambda x: (x[0].get("x") or 0, -x[1]["id"]))
            self.worker.cancel(j["id"])
            why = (f"Dropped: the clip queue was full ({len(waiting)} waiting, limit {limit}); this was the weakest "
                   f"event ({ev.get('x')}x normal). Raise 'Live clips waiting' or 'Jobs at the same time' in Settings.")
            store.update_event(ev.get("id"), status="dropped", message=why)
            store.update_job(j["id"], message=why)
            self.warn(f"{ev.get('streamer')}: {why}")

    def clip_now(self, name):
        """Manual clip of the last moments (uses the real chat numbers of the last 10 s for the hook)."""
        r = self.recs.get(name)
        if not r or r.state != "recording":
            raise store.Bad(f"{name} is not recording right now.")
        s = store.live_settings()
        d = self.detectors.get(name)
        last = (d.last if d else None) or {}
        now = time.time()
        ev = {"streamer": name, "t": now - s["live_after"], "fired": now, "msgs": last.get("n") or 0,
              "users": last.get("users") or 0, "baseline": last.get("base"), "x": last.get("x") or 0,
              "top": last.get("top") or [],
              "reason": f"Manual 'Clip now' button. Last 10 s of chat: {last.get('n', 'N/A')} messages, "
                        f"{last.get('x', 'N/A')}x normal."}
        return self._on_event(ev, manual=True)


    # ---- Auto mode ----
    AUTO_EVERY = 120                 # seconds between live checks
    AUTO_OFFLINE_STOP = 600          # an auto-started streamer offline this long is stopped (frees the slot)

    def set_auto(self, on):
        store.set_setting("live_auto", bool(on))
        if on:
            for n in self.manual_stop:
                store.set_live_state(n, manual_stop=0)
            self.manual_stop.clear()
            self.auto_info["detail"] = "Checking which streamers are LIVE now..."
            self._auto_log("Auto mode switched ON.")
        else:
            self._auto_log("Auto mode switched OFF. Streamers already running keep running (press Stop to end).")
        self.auto_wake.set()

    def _auto_log(self, msg):
        self.auto_info["log"].appendleft({"t": time.time(), "msg": msg})

    def _auto_loop(self):
        self.ready.wait(60)                 # let start-up recovery resume streamers first
        time.sleep(5)
        while True:
            try:
                if store.get_setting("live_auto", False):
                    self._auto_pass()
                else:
                    self.auto_info["detail"] = "Off."
            except Exception as e:                       # never let Auto mode crash the app
                self.auto_info["detail"] = f"Auto mode error: {e}"
            self.auto_wake.wait(self.AUTO_EVERY)
            self.auto_wake.clear()

    def _auto_pass(self):
        now = time.time()
        s = store.live_settings()
        if not NET.online:
            self.auto_info["detail"] = (f"OFFLINE: waiting for internet since {clock(NET.since)}. Auto mode checks "
                                        "again as soon as it is back.")
            self.auto_info["last_check"] = now
            return
        # 1) free the slot of auto-started streamers that have been offline for a while
        for name in list(self.auto_started):
            r = self.recs.get(name)
            if not r or not r.alive():
                self.auto_started.discard(name)
                continue
            if r.state == "waiting":
                r.offline_since = getattr(r, "offline_since", None) or now
                if now - r.offline_since >= self.AUTO_OFFLINE_STOP:
                    self.stop(name, auto=True)
                    self._auto_log(f"{name}: offline for {self.AUTO_OFFLINE_STOP // 60} min, stopped (slot freed). "
                                   "Recordings are kept.")
            else:
                r.offline_since = None
        # 2) start permitted streamers that are LIVE, while there is a free slot
        names = [x["username"] for x in store.streamers() if x["username"] and x["permission"]]
        todo = [n for n in names if n not in self.active() and n not in self.manual_stop]
        skipped = [n for n in names if n in self.manual_stop and n not in self.active()]
        started, offline, problems, no_slot = [], [], [], []
        for name in todo:
            if not store.get_setting("live_auto", False):
                break
            if s["live_max"] and len(self.active()) >= s["live_max"]:
                no_slot.append(name)
                continue
            import hwprofile
            h = hwprofile.health([self.recs[n] for n in self.active() if n in self.recs])
            if not h["ok"]:
                problems.append(f"{name}: new recordings paused ({'; '.join(h['reasons'])})")
                if not getattr(self, "_pause_warned", 0) or time.time() - self._pause_warned > 600:
                    self._pause_warned = time.time()
                    self.warn("New recordings paused: " + "; ".join(h["reasons"]) + ". Running ones keep going.")
                continue
            free = psutil.virtual_memory().available
            if free < 300e6:
                problems.append(f"{name}: not checked, free memory very low ({free / 1e6:.0f} MB)")
                continue
            self.auto_info["checking"] = name
            st, meta, _ = probe(name)
            self.auto_info["checking"] = None
            if st == "offline":
                offline.append(name)
            elif st != "live":
                problems.append(f"{name}: {meta}")
            else:
                try:
                    self.start(name, auto=True)
                    self.auto_started.add(name)
                    started.append(name)
                    self._auto_log(f"{name} is LIVE ({meta.get('category') or 'no category'}): started recording, "
                                   "chat watching and automatic clipping.")
                except store.Bad as e:
                    if name not in self.active():          # 'already running' is not a problem
                        problems.append(f"{name}: {e}")
        parts = []
        if started:
            parts.append("Started: " + ", ".join(started) + ".")
        if offline:
            parts.append("Offline: " + ", ".join(offline) + ".")
        if no_slot:
            parts.append(f"Not checked (limit of {s['live_max']} at once reached): " + ", ".join(no_slot) + ".")
        if skipped:
            parts.append("Left alone because you pressed Stop: " + ", ".join(skipped) + ".")
        if problems:
            parts.append("Problems: " + "; ".join(problems) + ".")
        if not names:
            parts.append("No streamer has Permission confirmed ticked.")
        elif not todo and not skipped:
            parts.append("All permitted streamers are already running.")
        self.auto_info["detail"] = " ".join(parts)
        self.auto_info["last_check"] = time.time()

    def auto_status(self):
        on = bool(store.get_setting("live_auto", False))
        nxt = (self.auto_info["last_check"] + self.AUTO_EVERY) if on and self.auto_info["last_check"] else None
        return {"on": on, "detail": self.auto_info["detail"], "last_check": self.auto_info["last_check"],
                "next_check": nxt, "checking": self.auto_info["checking"], "every": self.AUTO_EVERY,
                "log": list(self.auto_info["log"])[:6], "auto_started": sorted(self.auto_started)}

    # ---- plain-language reason why no clip is being made ----
    def quiet_reason(self, name, r, d, s):
        if not r or not r.alive():
            return "Not started."
        if r.state != "recording":
            return f"Not recording right now ({r.state}), so no clips can be cut."
        if self.chat.state != "connected" or name not in self.chat.joined:
            return "Chat is not connected for this channel yet, so nothing can be counted."
        last = d.last if d else None
        if not last:
            return "Counting the first 10 seconds of chat..."
        if not last["warm"]:
            left = max(0, WARMUP - last["hist"]) * BUCKET
            return (f"Warming up: learning what normal chat looks like. Needs 2 minutes of chat "
                    f"(about {left} s left).")
        gap_left = s["live_gap"] - (last["t"] - d.last_event_t)
        if gap_left > 0:
            return (f"A clip was just triggered (see Last event). The next one is allowed in about "
                    f"{int(gap_left)} s (minimum gap).")
        if last["n"] < s["live_min_msgs"] and last["x"] < s["live_threshold"]:
            return (f"Chat is at its normal level: {last['n']} messages in the last 10 s (needs {s['live_min_msgs']}) "
                    f"and {last['x']}x normal (needs {s['live_threshold']}x).")
        if last["n"] < s["live_min_msgs"]:
            return (f"Chat is louder than normal ({last['x']}x) but too few messages: {last['n']} in 10 s, "
                    f"needs {s['live_min_msgs']}.")
        if last["x"] < s["live_threshold"]:
            return (f"Enough messages ({last['n']}) but not louder than normal: {last['x']}x, "
                    f"needs {s['live_threshold']}x.")
        return "The last 10 s met all the rules, so a clip was triggered."

    # ---- background ----
    def _housekeeping(self):
        last_ret = 0.0
        last_watch = 0.0
        while True:
            now = time.time()
            for d in list(self.detectors.values()):
                d.tick(now)
            if now - last_watch >= 5:
                last_watch = now
                try:
                    self._watchdog()
                except Exception as e:                  # never let the watchdog crash the app
                    print(f"[live] watchdog error: {e}")
            if now - last_ret > 3600:
                last_ret = now
                self._retention()
            time.sleep(1)

    def _retention(self):
        days = store.live_settings()["live_retention_days"]
        if not days:
            return                                      # off by default: never delete automatically
        cutoff = time.time() - days * 86400
        for f in [f for ext in ("ts", "mp4") for f in store.rec_dir().glob(f"*/*.{ext}")]:
            try:
                if f.stat().st_mtime < cutoff and str(f) not in self.in_use and str(f) not in READING:
                    f.unlink()
                    f.with_suffix(".idx").unlink(missing_ok=True)
            except OSError:
                pass

    # ---- status for the GUI ----
    def status(self, name):
        r, d = self.recs.get(name), self.detectors.get(name)
        out = {"running": bool(r and r.alive()), "state": "off", "detail": "", "quality": None, "file": None,
               "file_size": None, "session_size": None, "errors": [], "chat": None, "last_event": None,
               "clips_made": self.clips_made[name], "title": None, "category": None, "since": None}
        if r:
            out.update(state=r.state, detail=r.detail, quality=r.quality, errors=list(r.errors),
                       file=r.part.name if r.part else None, file_size=r.part_bytes if r.part else None,
                       session_size=r.session_bytes, title=r.meta.get("title"), category=r.meta.get("category"),
                       since=r.rec_since)
        if d and d.last:
            out["chat"] = {**d.last, "warm": d.last["warm"], "events": d.events}
        s = store.live_settings()
        out["rules"] = {"threshold": s["live_threshold"], "min_msgs": s["live_min_msgs"], "gap": s["live_gap"]}
        out["reason"] = self.quiet_reason(name, r, d, s)
        out["chat_conn"] = (("joined" if name in self.chat.joined else self.chat.state) if out["running"]
                            else "not watching")
        out["auto"] = name in self.auto_started
        out["manual_stop"] = name in self.manual_stop
        out["gave_up"] = self.gave_up.get(name)
        out["restarts"] = len([t for t in self.restarts.get(name, []) if time.time() - t < self.RESTART_WINDOW])
        out["next_try"] = r.next_try if r else None
        out["last_data"] = r.last_data if r and r.rec_since else None
        le = self.last_event.get(name)
        if le:
            e = store.event(le["id"]) or {}
            out["last_event"] = {"t": le["t"], "x": le["x"], "msgs": le["msgs"], "status": e.get("status"),
                                 "message": e.get("message")}
        return out


# ===================== recordings list / delete =====================
def recordings():
    root = store.rec_dir()
    out = []
    if not root.is_dir():
        return out
    files = [f for ext in ("ts", "mp4") for f in root.glob(f"*/*.{ext}")]
    parts = {x["path"]: x for x in store.parts()}
    for f in sorted(files, key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            st = f.stat()
        except OSError:
            continue
        use = MANAGER is not None and str(f) in MANAGER.in_use
        part = parts.get(str(f), {})
        out.append({"path": str(f.relative_to(root)).replace("\\", "/"), "streamer": f.parent.name,
                    "name": f.name, "size": st.st_size, "modified": st.st_mtime,
                    "in_use": use or str(f) in READING, "status": part.get("status"), "note": part.get("note")})
    return out


def delete_recording(rel):
    root = store.rec_dir()
    if not isinstance(rel, str) or not re.fullmatch(r"[A-Za-z0-9_]{3,25}/[A-Za-z0-9_\-]+\.(ts|mp4)", rel):
        raise store.Bad("Unknown recording.")
    f = (root / rel)
    if not store.inside(f, root) or not f.exists():
        raise store.Bad("That recording was not found.")
    if (MANAGER and str(f) in MANAGER.in_use) or str(f) in READING:
        raise store.Bad("This recording is being written or read right now. Stop the streamer first.")
    tmp = f.with_name(f.name + ".deleting")
    try:
        f.rename(tmp)
    except PermissionError:
        raise store.Bad("This recording is open in another program. Close it and try again.")
    try:
        tmp.unlink()
    except PermissionError:
        tmp.rename(f)
        raise store.Bad("This recording is in use. Close it and try again.")
    f.with_suffix(".idx").unlink(missing_ok=True)
