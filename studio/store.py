"""SQLite storage, paths and input checks for AI Clipping Studio."""
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

import toolpaths   # noqa: E402  (setup tools folder first on this process's PATH)

BASE = Path(__file__).resolve().parent.parent          # the clipper folder
SCRIPT = BASE / "chat-clips-safe.mjs"
TDL = toolpaths.twitch_downloader()
def _default_data():
    """Your data lives OUTSIDE the code folder, so updates (git pull) can never touch it. An older install that already
    has studio_data inside the code folder keeps using it (nothing is moved)."""
    old = BASE / "studio_data"
    if old.exists():
        return old
    return Path(os.path.expandvars(r"%USERPROFILE%\ClipStudio\data"))


DATA = Path(os.environ.get("CLIPSTUDIO_DATA") or _default_data()).resolve()
CHATS = DATA / "chats"
DB_PATH = DATA / "studio.db"

def in_onedrive(path):
    """True if this folder is inside a OneDrive folder (OneDrive would try to upload many GB of video)."""
    p = os.path.normcase(os.path.abspath(str(path)))
    for v in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        od = os.environ.get(v)
        if od:
            od = os.path.normcase(os.path.abspath(od))
            if p == od or p.startswith(od.rstrip("\\/") + os.sep):
                return True
    return False


def _local_folder(name):
    """Default folder for big video files on a NEW install: %USERPROFILE%/ClipStudio/<name>, never inside OneDrive
    (if the user folder itself is synced, C:/ClipStudio/<name> is used instead)."""
    p = Path(os.path.expandvars(r"%USERPROFILE%")) / "ClipStudio" / name
    if in_onedrive(p):
        p = Path(os.environ.get("SystemDrive", "C:") + "\\") / "ClipStudio" / name
    return p


DEFAULT_STREAMERS = []   # a new install starts with an empty list: everyone adds their own streamers
DEFAULT_SETTINGS = {"top": 5, "before": 20, "after": 10, "gap": 90,
                    "clips_dir": str(BASE / "clips") if (BASE / "studio_data").exists() else str(_local_folder("clips"))}
LIMITS = {"top": (1, 20), "before": (0, 120), "after": (1, 120), "gap": (10, 3600)}

_lock = threading.Lock()


CHANGE_DDL = """
CREATE TABLE IF NOT EXISTS change_rev (id INTEGER PRIMARY KEY CHECK (id = 1), rev INTEGER NOT NULL DEFAULT 0);
INSERT OR IGNORE INTO change_rev (id, rev) VALUES (1, 0);
CREATE TRIGGER IF NOT EXISTS clips_rev_i AFTER INSERT ON clips BEGIN UPDATE change_rev SET rev = rev + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS clips_rev_u AFTER UPDATE ON clips BEGIN UPDATE change_rev SET rev = rev + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS clips_rev_d AFTER DELETE ON clips BEGIN UPDATE change_rev SET rev = rev + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS jobs_rev_u AFTER UPDATE OF status ON jobs
  WHEN NEW.status IS NOT OLD.status AND NEW.status IN ('done', 'failed', 'cancelled')
  BEGIN UPDATE change_rev SET rev = rev + 1 WHERE id = 1; END;
"""


def change_rev():
    """The "something changed" number (goes up after every change that can show on a Library card)."""
    try:
        with connect() as con:
            r = con.execute("SELECT rev FROM change_rev WHERE id = 1").fetchone()
            return int(r[0]) if r else 0
    except sqlite3.Error:
        return 0


def bump_rev():
    """For changes that only touch a clip's info file (title, hooks, post pack...)."""
    try:
        with connect() as con:
            con.execute("UPDATE change_rev SET rev = rev + 1 WHERE id = 1")
    except sqlite3.Error:
        pass


def connect():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def init():
    DATA.mkdir(parents=True, exist_ok=True)
    CHATS.mkdir(parents=True, exist_ok=True)
    with _lock, connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS streamers (slot INTEGER PRIMARY KEY, username TEXT NOT NULL DEFAULT '',
            permission INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, status TEXT,
            title TEXT, params TEXT, progress TEXT DEFAULT '', message TEXT DEFAULT '', log TEXT DEFAULT '',
            result TEXT DEFAULT '{}', created REAL, started REAL, finished REAL);
        CREATE TABLE IF NOT EXISTS sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, streamer TEXT, vod TEXT,
            folder TEXT, root TEXT, chat TEXT, title TEXT, info TEXT, moments TEXT, settings TEXT, created REAL);
        CREATE TABLE IF NOT EXISTS clips (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE, root TEXT,
            streamer TEXT, vod TEXT, moment REAL, start REAL, end REAL, size INTEGER, duration REAL,
            width INTEGER, height INTEGER, session_id INTEGER, job_id INTEGER, created REAL);
        """)
        con.executescript("""
        CREATE TABLE IF NOT EXISTS live_events (id INTEGER PRIMARY KEY AUTOINCREMENT, streamer TEXT, t REAL,
            fired REAL, msgs INTEGER, users INTEGER, baseline REAL, x REAL, top TEXT, hooks TEXT, game TEXT,
            reason TEXT, status TEXT, message TEXT DEFAULT '', clip_id INTEGER, job_id INTEGER, settings TEXT);
        """)
        cols = {r[1] for r in con.execute("PRAGMA table_info(clips)")}
        if "kind" not in cols:                       # added for Live mode; old clips are VOD clips
            con.execute("ALTER TABLE clips ADD COLUMN kind TEXT NOT NULL DEFAULT 'vod'")
        if "review" not in cols:
            con.execute("ALTER TABLE clips ADD COLUMN review TEXT NOT NULL DEFAULT ''")
        if "event_id" not in cols:
            con.execute("ALTER TABLE clips ADD COLUMN event_id INTEGER")
        scols = {r[1] for r in con.execute("PRAGMA table_info(streamers)")}
        if "language" not in scols:                  # added for captions
            con.execute("ALTER TABLE streamers ADD COLUMN language TEXT NOT NULL DEFAULT 'en'")
        # ---- any number of streamers / creators, Twitch or YouTube (Stage 5F-1) ----
        for col, typ in (("platform", "TEXT NOT NULL DEFAULT 'twitch'"), ("display_name", "TEXT NOT NULL DEFAULT ''"),
                         ("content_type", "TEXT NOT NULL DEFAULT 'gaming'"), ("default_channel", "INTEGER"),
                         ("caption_output", "TEXT NOT NULL DEFAULT 'original'"), ("caption_model", "TEXT NOT NULL DEFAULT ''"),
                         ("quality_cap", "TEXT NOT NULL DEFAULT ''"), ("layout_default", "TEXT NOT NULL DEFAULT ''"),
                         ("archived", "INTEGER NOT NULL DEFAULT 0"), ("source", "TEXT NOT NULL DEFAULT ''"),
                         ("created", "REAL")):
            if col not in scols:
                con.execute(f"ALTER TABLE streamers ADD COLUMN {col} {typ}")
        con.execute("""CREATE TABLE IF NOT EXISTS streamers_removed (id INTEGER PRIMARY KEY AUTOINCREMENT,
            slot INTEGER, username TEXT, row TEXT, removed REAL)""")
        # ---- crash recovery (added 2026-11-18) ----
        con.executescript("""
        CREATE TABLE IF NOT EXISTS live_state (streamer TEXT PRIMARY KEY, running INTEGER NOT NULL DEFAULT 0,
            auto INTEGER NOT NULL DEFAULT 0, manual_stop INTEGER NOT NULL DEFAULT 0, updated REAL);
        CREATE TABLE IF NOT EXISTS rec_parts (id INTEGER PRIMARY KEY AUTOINCREMENT, streamer TEXT, path TEXT UNIQUE,
            format TEXT, started REAL, last_write REAL, ended REAL, bytes INTEGER DEFAULT 0, status TEXT, note TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS gaps (id INTEGER PRIMARY KEY AUTOINCREMENT, streamer TEXT, start REAL, end REAL,
            reason TEXT, open INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS recovery_log (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, streamer TEXT,
            kind TEXT, msg TEXT);
        """)
        # ---- names, titles, families of copies (added 2026-11-18) ----
        for col, typ in (("variant", "TEXT NOT NULL DEFAULT ''"), ("parent_id", "INTEGER"), ("title", "TEXT"),
                         ("title_src", "TEXT NOT NULL DEFAULT 'auto'"), ("description", "TEXT"),
                         ("hashtags", "TEXT"), ("transcript", "TEXT"), ("orig_name", "TEXT"), ("game", "TEXT"),
                         ("pw_score", "REAL"),                 # post-worthy score (postworthy.py)
                         ("approved_post", "INTEGER NOT NULL DEFAULT 0"), ("approved_at", "REAL")):  # approved.py
            if col not in cols:
                con.execute(f"ALTER TABLE clips ADD COLUMN {col} {typ}")
        if DEFAULT_STREAMERS and con.execute("SELECT COUNT(*) FROM streamers").fetchone()[0] == 0:
            con.executemany("INSERT INTO streamers (slot, username) VALUES (?, ?)",
                            list(enumerate(DEFAULT_STREAMERS, start=1)))
        for k, v in DEFAULT_SETTINGS.items():
            con.execute("INSERT OR IGNORE INTO settings VALUES (?, ?)", (k, json.dumps(v)))
        # ---- "something changed" counter (2026-11-20): the Library refreshes its cards when it goes up. Any change to
        # a clip row (new copy, review, title, score, delete) or a job that finished bumps it, whoever made the change.
        con.executescript(CHANGE_DDL)
        # Recordings folder (2026-11-20): new installs use %USERPROFILE%\ClipStudio\recordings (the Videos folder can be
        # synced by OneDrive). An install that already recorded into the old default (Videos\ClipStudio\recordings)
        # keeps it: nothing is moved.
        old_rec = Path(os.path.expandvars(r"%USERPROFILE%\Videos")) / "ClipStudio" / "recordings"
        rec = old_rec if old_rec.exists() else _local_folder("recordings")
        con.execute("INSERT OR IGNORE INTO settings VALUES (?, ?)", ("rec_dir", json.dumps(str(rec))))


# ---------- settings ----------
def get_setting(key, default=None):
    with connect() as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_setting(key, value):
    with _lock, connect() as con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))


def clip_defaults():
    return {k: get_setting(k, DEFAULT_SETTINGS[k]) for k in ("top", "before", "after", "gap")}


def clips_dir():
    return Path(get_setting("clips_dir", DEFAULT_SETTINGS["clips_dir"]))


# ---------- validation ----------
class Bad(ValueError):
    """A user input problem; the message is shown on screen."""


USER_RE = re.compile(r"^[A-Za-z0-9_]{3,25}$")
RESERVED = {"videos", "directory", "settings", "search", "downloads", "p", "jobs", "turbo", "subscriptions",
            "inventory", "wallet", "friends", "messages", "following", "drops"}


def parse_username(text):
    """Accept 'xqc', '@xqc' or 'https://www.twitch.tv/xqc'. Returns '' for an empty slot."""
    t = (text or "").strip()
    if not t:
        return ""
    m = re.match(r"^(?:https?://)?(?:www\.|m\.)?twitch\.tv/([^/?#\s]+)/?(?:[?#].*)?$", t, re.I)
    if m:
        t = m.group(1)
    t = t.lstrip("@")
    if not USER_RE.match(t) or t.lower() in RESERVED:
        raise Bad("That is not a valid Twitch username or channel link (letters, numbers and _ only, 3-25 long).")
    return t.lower()


YT_HOSTS = r"(?:https?://)?(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)"
YT_HANDLE_RE = re.compile(r"^@[A-Za-z0-9._-]{3,30}$")


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:30]


def parse_youtube(text, display=""):
    """Accept a YouTube @handle, channel link (/@name, /channel/UC..., /c/name, /user/name) or a video/live link.
    Returns (key, source link, kind). Nothing is fetched from the internet here: only the text is checked."""
    t = (text or "").strip()
    if not t:
        raise Bad("Please type a YouTube @handle, channel link or video link.")
    if re.search(r"twitch\.tv", t, re.I):
        raise Bad("That is a Twitch link. Choose platform Twitch.")
    if YT_HANDLE_RE.match(t):
        return t.lower(), f"https://www.youtube.com/{t}", "channel"
    end = r"/?(?:[?#].*)?$"
    m = re.match(YT_HOSTS + r"/(@[A-Za-z0-9._-]{3,30})(?:/(?:live|videos|streams|featured|shorts))?" + end, t, re.I)
    if m:
        return m.group(1).lower(), f"https://www.youtube.com/{m.group(1)}", "channel"
    m = re.match(YT_HOSTS + r"/channel/(UC[A-Za-z0-9_-]{22})(?:/[a-z]+)?" + end, t, re.I)
    if m:
        return "yt-" + m.group(1), f"https://www.youtube.com/channel/{m.group(1)}", "channel"
    m = re.match(YT_HOSTS + r"/(?:c|user)/([A-Za-z0-9._-]{2,60})" + end, t, re.I)
    if m:
        return "yt-" + _slug(m.group(1)), t, "channel"
    m = re.match(YT_HOSTS + r"/(?:watch\?(?:.*&)?v=|live/|shorts/|embed/)([A-Za-z0-9_-]{11})(?:[?&#/].*)?$", t, re.I) \
        or re.match(r"^(?:https?://)?youtu\.be/([A-Za-z0-9_-]{11})(?:[?#].*)?$", t, re.I)
    if m:
        # A video link does not say whose channel it is (nothing is looked up), so the display name names the creator.
        if not _slug(display):
            raise Bad("A video link does not tell me the creator's name. Please fill in the display name too "
                      "(or use their channel link / @handle instead).")
        return "yt-" + _slug(display), f"https://www.youtube.com/watch?v={m.group(1)}", "video"
    raise Bad("That is not a YouTube @handle, channel link or video link. Examples: @creatorname, "
              "https://www.youtube.com/@creatorname, https://www.youtube.com/watch?v=xxxxxxxxxxx")


def parse_vod(text):
    t = (text or "").strip()
    m = re.match(r"^(?:https?://)?(?:www\.|m\.)?twitch\.tv/videos/(\d{6,12})/?(?:[?#].*)?$", t, re.I)
    if m:
        return m.group(1)
    if re.match(r"^\d{6,12}$", t):
        return t
    raise Bad("That is not a Twitch VOD link. It should look like https://www.twitch.tv/videos/1234567890")


def parse_clip_settings(src, need_hook=False):
    out = {}
    for k, (lo, hi) in LIMITS.items():
        v = src.get(k)
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise Bad(f"'{k}' must be a whole number.")
        if not lo <= v <= hi:
            raise Bad(f"'{k}' must be between {lo} and {hi}.")
        out[k] = v
    if out["before"] + out["after"] > 180:
        raise Bad("Seconds before + seconds after must be 180 or less.")
    if need_hook:
        out["hook"] = parse_hook(src.get("hook", ""))
    return out


def parse_hook(text, emoji_ok=False):
    """A hook you can draw. emoji_ok (hooks you type in the editor / Review): colour emoji are allowed too
    (drawn as pictures, emoji.py); each emoji counts as 2 of the 40 characters, at most 8 emoji."""
    import textsafe
    t = textsafe.clean(text)                     # bug 2: invisible / control characters and odd spaces cleaned first
    if not t:
        return ""
    t = t.replace("'", "’")
    if emoji_ok:
        import emoji
        parts = emoji.split(t)
        n = sum(1 for k, _ in parts if k == "e")
        if n:
            letters = re.sub(r"\s+", " ", "".join(s if k == "t" else " " for k, s in parts)).strip()
            t = re.sub(r"[ \t]+", " ", t)
            if n > 8:
                raise Bad("Hook text: at most 8 emoji.")
            if len(letters) + 2 * n > 40 or "\n" in t:
                raise Bad("Hook text is too long: up to 40 characters (an emoji counts as 2).")
            if letters and (not re.match(r"^[A-Za-z0-9 !?.,’\-]{1,40}$", letters) or letters.startswith("-")):
                raise Bad("Hook text: English letters, numbers, spaces, emoji and ! ? . , ' - only "
                          "(other symbols break ffmpeg).")
            return t
    if not re.match(r"^[A-Za-z0-9 !?.,’\-]{1,40}$", t) or t.startswith("-"):
        raise Bad("Hook text: up to 40 English letters, numbers, spaces and ! ? . , ' - only "
                  "(other symbols break ffmpeg).")
    return t


def parse_clips_dir(text):
    t = (text or "").strip().strip('"')
    if not t:
        raise Bad("Please enter a folder.")
    p = Path(t)
    if not p.is_absolute():
        raise Bad("Please enter a full folder path, like C:\\Users\\you\\Videos\\clips")
    p = p.resolve()
    if p.parent == p:
        raise Bad("Please pick a folder, not a whole drive.")
    low = str(p).lower()
    for bad in ("\\windows", "\\program files", "\\programdata", "\\$recycle.bin"):
        if bad in low:
            raise Bad("Please pick a normal folder, not a system folder.")
    if p == DATA or DATA in p.parents:
        raise Bad("Please pick a folder outside studio_data.")
    if not p.exists():
        if not p.parent.is_dir():
            raise Bad("That folder's parent does not exist.")
        p.mkdir()
    if not p.is_dir():
        raise Bad("That path is a file, not a folder.")
    return str(p)


def inside(child, root):
    """True if path child is inside folder root (blocks ../ tricks and symlinks)."""
    try:
        c, r = Path(child).resolve(), Path(root).resolve()
    except OSError:
        return False
    return c != r and r in c.parents


# ---------- streamers ----------
# Each row: slot (just an id now, any number of rows), username (the key used everywhere: a Twitch login, or for
# YouTube "@handle" / "yt-<channel id>" / "yt-<name>"), platform, display_name, language (speech language), content_type,
# default_channel, permission, note, archived, source (the link you typed).
def streamers():
    """Streamers the Twitch machinery (LIVE check, recording, Auto mode, Auto VOD) may use: Twitch, not archived."""
    with connect() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM streamers WHERE username<>'' AND archived=0 AND platform='twitch' ORDER BY slot")]


def all_streamers():
    """Every row, for the Streamers page (archived and YouTube included)."""
    with connect() as con:
        return [dict(r) for r in con.execute("SELECT * FROM streamers ORDER BY archived, slot")]


def streamer(slot):
    with connect() as con:
        r = con.execute("SELECT * FROM streamers WHERE slot=?", (slot,)).fetchone()
    return dict(r) if r else None


def streamer_by_name(username):
    with connect() as con:
        r = con.execute("SELECT * FROM streamers WHERE username=?", (username,)).fetchone()
    return dict(r) if r else None


STREAMER_EXTRA = ("platform", "display_name", "content_type", "default_channel", "source", "caption_output",
                  "caption_model", "quality_cap", "layout_default")
QUALITY_CAPS = {"": "No cap (Settings quality)", "720p": "Max 720p", "480p": "Max 480p"}
CAPTION_OUTPUTS = {"roman": "English letters (recommended): bhai kya scene hai", "original": "Native script (as spoken)",
                   "english": "English translation"}
CAPTION_MODEL_CHOICES = {"": "Default (Settings)", "base": "base (148 MB, light)", "small": "small (488 MB, ~1 GB RAM)",
                         "medium": "medium (1.5 GB, strong PC only)", "large-v3-turbo": "large-v3-turbo (1.6 GB, strong PC only)"}


def save_streamer(slot, username, permission, note, language="en", **extra):
    """Update a row. A changed name/link needs permission ticked again."""
    with _lock, connect() as con:
        old = con.execute("SELECT username FROM streamers WHERE slot=?", (slot,)).fetchone()
        if old and old["username"] != username:
            permission = permission and bool(username)
        con.execute("UPDATE streamers SET username=?, permission=?, note=?, language=? WHERE slot=?",
                    (username, 1 if permission else 0, note[:500], language, slot))
        for k, v in extra.items():
            if k in STREAMER_EXTRA:
                con.execute(f"UPDATE streamers SET {k}=? WHERE slot=?", (v, slot))


def add_streamer(username, permission, note, language, **extra):
    with _lock, connect() as con:
        top = max(con.execute("SELECT COALESCE(MAX(slot), 0) FROM streamers").fetchone()[0],
                  con.execute("SELECT COALESCE(MAX(slot), 0) FROM streamers_removed").fetchone()[0])
        slot = top + 1                              # ids are never reused, so an old page can't edit a new streamer
        con.execute("INSERT INTO streamers (slot, username, permission, note, language, platform, display_name, "
                    "content_type, default_channel, source, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (slot, username, 1 if permission else 0, note[:500], language, extra.get("platform", "twitch"),
                     extra.get("display_name", ""), extra.get("content_type", "gaming"),
                     extra.get("default_channel"), extra.get("source", ""), time.time()))
        for k in ("caption_output", "caption_model", "quality_cap", "layout_default"):
            if extra.get(k) is not None:
                con.execute(f"UPDATE streamers SET {k}=? WHERE slot=?", (extra[k], slot))
    return slot


def set_archived(slot, archived):
    with _lock, connect() as con:
        con.execute("UPDATE streamers SET archived=? WHERE slot=?", (1 if archived else 0, slot))


def remove_streamer(slot):
    """Delete the row, but keep a full copy (incl. the permission note) in streamers_removed. Recordings and clips
    are never touched: they stay in the Library under the streamer's name."""
    with _lock, connect() as con:
        r = con.execute("SELECT * FROM streamers WHERE slot=?", (slot,)).fetchone()
        if not r:
            return None
        con.execute("INSERT INTO streamers_removed (slot, username, row, removed) VALUES (?, ?, ?, ?)",
                    (slot, r["username"], json.dumps(dict(r), ensure_ascii=False), time.time()))
        con.execute("DELETE FROM streamers WHERE slot=?", (slot,))
    return dict(r)


def removed_streamers(limit=20):
    with connect() as con:
        return [dict(r) for r in con.execute("SELECT id, slot, username, row, removed FROM streamers_removed "
                                             "ORDER BY id DESC LIMIT ?", (limit,))]


def streamer_default_channel(username):
    r = streamer_by_name(username)
    return r.get("default_channel") if r and not r.get("archived") else None


def streamer_content_type(username):
    r = streamer_by_name(username)
    return (r.get("content_type") if r else None) or "gaming"


def roman_default_v1():
    """Once: Hindi/Hinglish/Marathi/Telugu streamers that still had the old default (native script) get English
    letters, the way people type. English streamers are not affected (it only applies to those scripts)."""
    with connect() as con:
        if con.execute("SELECT value FROM settings WHERE key='roman_default_v1'").fetchone():
            return
        con.execute("UPDATE streamers SET caption_output='roman' WHERE caption_output='original' "
                    "AND language IN ('hi', 'hinglish', 'mr', 'te')")
        con.execute("INSERT OR REPLACE INTO settings VALUES ('roman_default_v1', 'true')")


def streamer_caption_prefs(username):
    r = streamer_by_name(username) or {}
    return {"output": r.get("caption_output") or "roman", "model": r.get("caption_model") or ""}


def streamer_language(username):
    with connect() as con:
        r = con.execute("SELECT language FROM streamers WHERE username=?", (username,)).fetchone()
    return (r["language"] if r else None) or "en"


# ---------- captions ----------
# Speech language of the streamer (also used for captions). Only languages with a downloaded model get captions;
# the rest are skipped with a plain message ("no speech model for Hindi is downloaded").
CAPTION_LANGS = {"en": "English", "hi": "Hindi", "hinglish": "Hinglish (Hindi + English)", "te": "Telugu",
                 "ta": "Tamil", "kn": "Kannada", "ml": "Malayalam", "bn": "Bengali", "mr": "Marathi",
                 "gu": "Gujarati", "pa": "Punjabi", "ur": "Urdu", "ja": "Japanese", "es": "Spanish", "fr": "French",
                 "de": "German", "pt": "Portuguese", "ko": "Korean", "other": "Other", "auto": "Auto detect",
                 "off": "No captions"}
PLATFORMS = {"twitch": "Twitch", "youtube": "YouTube"}
import contentkind  # noqa: E402
CONTENT_TYPES = dict(contentkind.KINDS)          # gaming, just chatting/IRL, podcast, sports, music, education, vlog, other
CAPTION_DEFAULTS = {"caption_auto": True, "caption_words": 3, "caption_size": 78, "caption_color": "#FFFFFF",
                    "caption_highlight": "#FFD400", "caption_outline": "#000000", "caption_min_free_mb": 500,
                    "caption_engine": "v2", "caption_effect": "pop", "caption_font": "Arial"}
CAPTION_ENGINES = {"v2": "v2: karaoke (spoken word highlighted, one line, measured fonts)",
                   "classic": "Classic (the first version: key word highlighted)"}
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def caption_settings():
    return {k: get_setting(k, v) for k, v in CAPTION_DEFAULTS.items()}


def parse_caption_settings(src):
    out = {"caption_auto": bool(src.get("caption_auto"))}
    for k, lo, hi in (("caption_words", 1, 4), ("caption_size", 40, 140), ("caption_min_free_mb", 300, 4000)):
        try:
            v = int(src.get(k))
        except (TypeError, ValueError):
            raise Bad(f"'{k.replace('caption_', '').replace('_', ' ')}' must be a whole number.")
        if not lo <= v <= hi:
            raise Bad(f"'{k.replace('caption_', '').replace('_', ' ')}' must be between {lo} and {hi}.")
        out[k] = v
    for k in ("caption_color", "caption_highlight", "caption_outline"):
        v = str(src.get(k, ""))
        if not COLOR_RE.match(v):
            raise Bad("Colours must look like #FFFFFF.")
        out[k] = v.upper()
    import captions_v2
    for k, choices in (("caption_engine", CAPTION_ENGINES), ("caption_effect", captions_v2.EFFECTS),
                       ("caption_font", captions_v2.FONT_FILES)):
        v = str(src.get(k, CAPTION_DEFAULTS[k]))
        if v not in choices:
            raise Bad(f"Unknown choice for '{k.replace('caption_', '')}'.")
        out[k] = v
    return out


def has_permission(username):
    with connect() as con:
        r = con.execute("SELECT 1 FROM streamers WHERE username=? AND permission=1 AND archived=0",
                        (username,)).fetchone()
    return r is not None


# ---------- jobs ----------
def add_job(kind, title, params):
    with _lock, connect() as con:
        cur = con.execute("INSERT INTO jobs (kind, status, title, params, created) VALUES (?, 'queued', ?, ?, ?)",
                          (kind, title, json.dumps(params), time.time()))
        return cur.lastrowid


def update_job(job_id, **fields):
    for k in ("result", "params"):
        if k in fields:
            fields[k] = json.dumps(fields[k])
    cols = ", ".join(f"{k}=?" for k in fields)
    with _lock, connect() as con:
        con.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))


def job(job_id):
    with connect() as con:
        r = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return _job_dict(r) if r else None


def recent_jobs(limit=15):
    with connect() as con:
        rows = con.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [_job_dict(r) for r in rows]


def _job_dict(r):
    d = dict(r)
    d["params"] = json.loads(d["params"] or "{}")
    d["result"] = json.loads(d["result"] or "{}")
    return d


# ---------- sessions (one "Find moments" result) ----------
def add_session(**s):
    s = {**s, "info": json.dumps(s["info"]), "moments": json.dumps(s["moments"]),
         "settings": json.dumps(s["settings"]), "created": time.time()}
    with _lock, connect() as con:
        cur = con.execute(f"INSERT INTO sessions ({', '.join(s)}) VALUES ({', '.join('?' * len(s))})",
                          tuple(s.values()))
        return cur.lastrowid


def session(sid):
    with connect() as con:
        r = con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    return _session_dict(r) if r else None


def recent_sessions(limit=20):
    with connect() as con:
        rows = con.execute("SELECT * FROM sessions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [_session_dict(r) for r in rows]


def _session_dict(r):
    d = dict(r)
    for k in ("info", "moments", "settings"):
        d[k] = json.loads(d[k] or "null")
    return d


# ---------- clips ----------
def add_clip(**c):
    """Register a clip. Returns its id (the existing id if this path is already registered)."""
    c["created"] = time.time()
    with _lock, connect() as con:
        con.execute(f"INSERT OR IGNORE INTO clips ({', '.join(c)}) VALUES ({', '.join('?' * len(c))})",
                    tuple(c.values()))
        r = con.execute("SELECT id FROM clips WHERE path=?", (c["path"],)).fetchone()
    return r["id"] if r else None


def update_clip(cid, **fields):
    with _lock, connect() as con:
        con.execute(f"UPDATE clips SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?", (*fields.values(), cid))


def clip_children(cid, variant=None):
    with connect() as con:
        if variant:
            rows = con.execute("SELECT * FROM clips WHERE parent_id=? AND variant=?", (cid, variant)).fetchall()
        else:
            rows = con.execute("SELECT * FROM clips WHERE parent_id=?", (cid,)).fetchall()
    return [dict(r) for r in rows]


def family_root(c):
    """The original clip a copy (captions / hook version) was made from. Always read fresh from the database: a clip
    may have been renamed/moved since the caller read it (an old path made stray .info.json files)."""
    if c and c.get("id") is not None:
        c = clip(c["id"]) or c
    seen = set()
    while c and c.get("parent_id") and c["id"] not in seen:
        seen.add(c["id"])
        p = clip(c["parent_id"])
        if not p:
            break
        c = p
    return c


def family(c):
    """The original clip and all copies made from it."""
    root = family_root(c)
    out, todo = [root], [root["id"]]
    while todo:
        for ch in clip_children(todo.pop()):
            if ch["id"] not in {x["id"] for x in out}:
                out.append(ch)
                todo.append(ch["id"])
    return out


def clip_for_event(eid):
    """The original (not a copy) clip of a live event, if one was made."""
    with connect() as con:
        r = con.execute("SELECT * FROM clips WHERE event_id=? AND variant='' AND kind='live' ORDER BY id LIMIT 1",
                        (eid,)).fetchone()
    return dict(r) if r else None


def open_jobs(kind=None):
    with connect() as con:
        q = "SELECT * FROM jobs WHERE status IN ('queued', 'running')" + (" AND kind=?" if kind else "")
        rows = con.execute(q, (kind,) if kind else ()).fetchall()
    return [_job_dict(r) for r in rows]


def jobs_with(status, since):
    with connect() as con:
        rows = con.execute("SELECT * FROM jobs WHERE status=? AND created>=?", (status, since)).fetchall()
    return [_job_dict(r) for r in rows]


def clips():
    with connect() as con:
        return [dict(r) for r in con.execute("SELECT * FROM clips ORDER BY id DESC")]


def clip(cid):
    with connect() as con:
        r = con.execute("SELECT * FROM clips WHERE id=?", (cid,)).fetchone()
    return dict(r) if r else None


def remove_clip(cid):
    with _lock, connect() as con:
        con.execute("DELETE FROM clips WHERE id=?", (cid,))


def set_clip_review(cid, review):
    with _lock, connect() as con:
        con.execute("UPDATE clips SET review=? WHERE id=?", (review, cid))


def set_clip_approved(cid, on):
    """'Approved to post' tick box (approved.py). Never posts anything."""
    with _lock, connect() as con:
        con.execute("UPDATE clips SET approved_post=?, approved_at=? WHERE id=?",
                    (1 if on else 0, time.time() if on else None, cid))


def approved_clips():
    with connect() as con:
        return [dict(r) for r in con.execute("SELECT * FROM clips WHERE approved_post=1 ORDER BY approved_at, id")]


def clip_by_path(path):
    with connect() as con:
        r = con.execute("SELECT * FROM clips WHERE path=?", (str(path),)).fetchone()
    return dict(r) if r else None


# ---------- Live mode ----------
# Recordings go to a local folder outside OneDrive by default (OneDrive would try to upload many GB of recordings).
LIVE_DEFAULTS = {
    "live_max": 2, "live_quality": "1080p60,1080p,720p60,720p", "live_part_min": 30, "live_min_free_gb": 15,
    "live_threshold": 4.0, "live_min_msgs": 6, "live_gap": 90, "live_before": 20, "live_after": 10,  # 4.0x (was 2.0x): busy chat alone is not post-worthy
    "live_delay": 10, "live_retention_days": 0,
    "rec_dir": str(_local_folder("recordings")),
}
LIVE_LIMITS = {"live_max": (0, 1000, int),      # 0 = Unlimited (Stage 6) "live_part_min": (5, 120, int), "live_min_free_gb": (2, 2000, int),
               "live_threshold": (1.5, 20, float), "live_min_msgs": (3, 5000, int), "live_gap": (20, 3600, int),
               "live_before": (0, 120, int), "live_after": (1, 120, int), "live_delay": (5, 120, int),
               "live_retention_days": (0, 365, int)}
QUALITY_RE = re.compile(r"^[a-z0-9_]+(,[a-z0-9_]+){0,9}$")


def live_settings():
    return {k: get_setting(k, v) for k, v in LIVE_DEFAULTS.items()}


def rec_dir():
    return Path(get_setting("rec_dir", LIVE_DEFAULTS["rec_dir"]))


def parse_live_settings(src):
    out = {}
    for k, (lo, hi, typ) in LIVE_LIMITS.items():
        try:
            v = typ(src.get(k))
        except (TypeError, ValueError):
            raise Bad(f"'{k.replace('live_', '')}' must be a number.")
        if not lo <= v <= hi:
            raise Bad(f"'{k.replace('live_', '')}' must be between {lo} and {hi}.")
        out[k] = round(v, 2) if typ is float else v
    if out["live_before"] + out["live_after"] > 180:
        raise Bad("Seconds before + seconds after must be 180 or less.")
    q = str(src.get("live_quality", "")).replace(" ", "").lower()
    if not QUALITY_RE.match(q):
        raise Bad("Quality must be a list like 1080p60,1080p,720p60,720p")
    out["live_quality"] = q
    folder = parse_clips_dir(src.get("rec_dir"))         # same safety rules as the clips folder
    if Path(folder) == clips_dir() or clips_dir() in Path(folder).parents:
        raise Bad("Please keep recordings in a different folder from the clips.")
    out["rec_dir"] = folder
    return out


def add_event(**e):
    for k in ("top", "hooks", "settings"):
        e[k] = json.dumps(e[k], ensure_ascii=False)
    with _lock, connect() as con:
        cur = con.execute(f"INSERT INTO live_events ({', '.join(e)}) VALUES ({', '.join('?' * len(e))})",
                          tuple(e.values()))
        return cur.lastrowid


def update_event(eid, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    with _lock, connect() as con:
        con.execute(f"UPDATE live_events SET {cols} WHERE id=?", (*fields.values(), eid))


def _event_dict(r):
    d = dict(r)
    for k in ("top", "hooks", "settings"):
        d[k] = json.loads(d[k] or "null")
    return d


def event(eid):
    with connect() as con:
        r = con.execute("SELECT * FROM live_events WHERE id=?", (eid,)).fetchone()
    return _event_dict(r) if r else None


def recent_events(limit=20):
    with connect() as con:
        rows = con.execute("SELECT * FROM live_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [_event_dict(r) for r in rows]


def last_event_time(streamer):
    with connect() as con:
        r = con.execute("SELECT MAX(t) FROM live_events WHERE streamer=?", (streamer,)).fetchone()
    return r[0]


def events_with_status(*statuses):
    with connect() as con:
        rows = con.execute(f"SELECT * FROM live_events WHERE status IN ({','.join('?' * len(statuses))})",
                           statuses).fetchall()
    return [_event_dict(r) for r in rows]


# ---------- crash recovery state ----------
def set_live_state(streamer, **fields):
    fields["updated"] = time.time()
    with _lock, connect() as con:
        con.execute("INSERT OR IGNORE INTO live_state (streamer) VALUES (?)", (streamer,))
        con.execute(f"UPDATE live_state SET {', '.join(f'{k}=?' for k in fields)} WHERE streamer=?",
                    (*fields.values(), streamer))


def live_states():
    with connect() as con:
        return {r["streamer"]: dict(r) for r in con.execute("SELECT * FROM live_state")}


def add_part(streamer, path, fmt, started):
    with _lock, connect() as con:
        con.execute("INSERT OR REPLACE INTO rec_parts (streamer, path, format, started, last_write, bytes, status) "
                    "VALUES (?, ?, ?, ?, ?, 0, 'recording')", (streamer, str(path), fmt, started, started))


def update_part(path, **fields):
    with _lock, connect() as con:
        con.execute(f"UPDATE rec_parts SET {', '.join(f'{k}=?' for k in fields)} WHERE path=?",
                    (*fields.values(), str(path)))


def parts(status=None):
    with connect() as con:
        if status:
            rows = con.execute("SELECT * FROM rec_parts WHERE status=?", (status,)).fetchall()
        else:
            rows = con.execute("SELECT * FROM rec_parts").fetchall()
    return [dict(r) for r in rows]


def open_gap(streamer, start, reason):
    """Start a gap (time with no recording) unless one is already open for this streamer."""
    with _lock, connect() as con:
        r = con.execute("SELECT id, reason FROM gaps WHERE streamer=? AND open=1", (streamer,)).fetchone()
        if r:
            if reason not in r["reason"]:
                con.execute("UPDATE gaps SET reason=? WHERE id=?", (f"{r['reason']}, then {reason}", r["id"]))
            return
        con.execute("INSERT INTO gaps (streamer, start, reason, open) VALUES (?, ?, ?, 1)", (streamer, start, reason))


def close_gap(streamer, end):
    """Close the open gap. Returns (start, reason) or None."""
    with _lock, connect() as con:
        r = con.execute("SELECT id, start, reason FROM gaps WHERE streamer=? AND open=1", (streamer,)).fetchone()
        if not r:
            return None
        con.execute("UPDATE gaps SET end=?, open=0 WHERE id=?", (end, r["id"]))
    return r["start"], r["reason"]


def recent_gaps(limit=15):
    with connect() as con:
        return [dict(r) for r in con.execute("SELECT * FROM gaps ORDER BY id DESC LIMIT ?", (limit,))]


def log_recovery(kind, msg, streamer=""):
    with _lock, connect() as con:
        con.execute("INSERT INTO recovery_log (t, streamer, kind, msg) VALUES (?, ?, ?, ?)",
                    (time.time(), streamer, kind, msg))


def recent_recovery(limit=25):
    with connect() as con:
        return [dict(r) for r in con.execute("SELECT * FROM recovery_log ORDER BY id DESC LIMIT ?", (limit,))]


# ---------- clip layout + facecam boxes ----------
LAYOUT_DEFAULTS = {"layout": "split", "split_top": 0.3333, "gameplay": "crop", "hook_pos": "divider"}
LAYOUT_CHOICES = {"layout": ("split", "blur", "centre"), "gameplay": ("crop", "blur"),
                  "hook_pos": ("divider", "facecam_top")}


def layout_settings():
    return {k: get_setting(k, v) for k, v in LAYOUT_DEFAULTS.items()}


def parse_layout_settings(src):
    out = {}
    for k, choices in LAYOUT_CHOICES.items():
        v = str(src.get(k, ""))
        if v not in choices:
            raise Bad(f"Unknown {k.replace('_', ' ')} choice.")
        out[k] = v
    try:
        pct = float(src.get("split_top_pct"))
    except (TypeError, ValueError):
        raise Bad("Facecam share must be a number.")
    if not 20 <= pct <= 50:
        raise Bad("Facecam share must be between 20 and 50 percent.")
    out["split_top"] = round(pct / 100, 4)
    return out


def _facecam_table(con):
    con.execute("""CREATE TABLE IF NOT EXISTS facecams (streamer TEXT PRIMARY KEY, x REAL, y REAL, w REAL, h REAL,
        keep_shape INTEGER, src_w INTEGER, src_h INTEGER, source TEXT, updated REAL)""")
    cols = {r[1] for r in con.execute("PRAGMA table_info(facecams)")}
    if "flag" not in cols:                       # added with auto facecam: a box that may be wrong is flagged
        con.execute("ALTER TABLE facecams ADD COLUMN flag TEXT")
        con.execute("ALTER TABLE facecams ADD COLUMN checked REAL")
    con.execute("""CREATE TABLE IF NOT EXISTS facecams_backup (id INTEGER PRIMARY KEY AUTOINCREMENT, streamer TEXT,
        x REAL, y REAL, w REAL, h REAL, keep_shape INTEGER, src_w INTEGER, src_h INTEGER, source TEXT, updated REAL,
        backed_up REAL, why TEXT)""")
    con.execute("CREATE TABLE IF NOT EXISTS facecam_auto (streamer TEXT PRIMARY KEY, report TEXT, updated REAL)")


def facecam(name):
    with _lock, connect() as con:
        _facecam_table(con)
        r = con.execute("SELECT * FROM facecams WHERE streamer=?", (name,)).fetchone()
    return dict(r) if r else None


def save_facecam(name, box):
    """Save (or confirm) a box. Saving clears a 'flagged' note: you have looked at it."""
    with _lock, connect() as con:
        _facecam_table(con)
        con.execute("INSERT OR REPLACE INTO facecams (streamer, x, y, w, h, keep_shape, src_w, src_h, source, updated, "
                    "flag, checked) VALUES (?,?,?,?,?,?,?,?,?,?,NULL,?)",
                    (name, box["x"], box["y"], box["w"], box["h"], 1 if box["keep_shape"] else 0,
                     box["src_w"], box["src_h"], box["source"][:200], time.time(), time.time()))


def set_facecam_flag(name, flag, checked=None):
    with _lock, connect() as con:
        _facecam_table(con)
        con.execute("UPDATE facecams SET flag=?, checked=COALESCE(?, checked) WHERE streamer=?", (flag, checked, name))


def set_facecam_auto(name, report):
    with _lock, connect() as con:
        _facecam_table(con)
        con.execute("INSERT OR REPLACE INTO facecam_auto VALUES (?,?,?)",
                    (name, json.dumps(report, ensure_ascii=False), time.time()))


def facecam_auto(name):
    with _lock, connect() as con:
        _facecam_table(con)
        r = con.execute("SELECT report FROM facecam_auto WHERE streamer=?", (name,)).fetchone()
    return json.loads(r["report"]) if r else None


def reset_facecams(why):
    """Copy every saved box to facecams_backup (never lost), then clear them. Returns the streamers that had one."""
    with _lock, connect() as con:
        _facecam_table(con)
        rows = con.execute("SELECT streamer, x, y, w, h, keep_shape, src_w, src_h, source, updated FROM facecams").fetchall()
        for r in rows:
            con.execute("INSERT INTO facecams_backup (streamer, x, y, w, h, keep_shape, src_w, src_h, source, updated, "
                        "backed_up, why) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (*tuple(r), time.time(), why))
        con.execute("DELETE FROM facecams")
    return [r["streamer"] for r in rows]


def delete_facecam(name):
    with _lock, connect() as con:
        _facecam_table(con)
        con.execute("DELETE FROM facecams WHERE streamer=?", (name,))


def parse_facecam(src):
    try:
        b = {k: float(src.get(k)) for k in ("x", "y", "w", "h")}
        sw, sh = int(src.get("src_w")), int(src.get("src_h"))
    except (TypeError, ValueError):
        raise Bad("Bad facecam box.")
    if not (0 <= b["x"] < 1 and 0 <= b["y"] < 1 and 0.03 <= b["w"] <= 1 and 0.03 <= b["h"] <= 1
            and b["x"] + b["w"] <= 1.001 and b["y"] + b["h"] <= 1.001):
        raise Bad("The box must be inside the picture and not tiny. Draw it again.")
    if not (100 <= sw <= 8000 and 100 <= sh <= 8000):
        raise Bad("Bad frame size.")
    b.update(keep_shape=bool(src.get("keep_shape")), src_w=sw, src_h=sh, source=str(src.get("source", ""))[:200])
    return b
