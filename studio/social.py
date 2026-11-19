"""Social hub: our own social media manager (own code). Accounts, posting, calendar, auto-pilot, analytics.

Connectors share one shape (connect / upload / stats). Real uploads are OFF until the owner switches them on
(setting social_real_uploads). Tokens are encrypted with Windows DPAPI (only this Windows user can read them) and
stored in the data folder's database, never in the code folder or Git. Posting runs in the light job lane.
A moment is never posted twice to the same account (database + posted_log.csv)."""
import base64
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import secrets
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import store

PLATFORMS = {"youtube": "YouTube Shorts", "tiktok": "TikTok", "instagram": "Instagram Reels", "test": "Test account (fake)"}
COLORS = {"youtube": "#D47D78", "tiktok": "#83A68C", "instagram": "#C6A875", "test": "#A49B8E"}
DEFAULTS = {"social_real_uploads": False, "social_pause_all": False, "social_late_hours": 6, "social_autopilot": False,
            "social_autopilot_min": 75, "social_evergreen": False, "social_evergreen_days": 30, "social_boost": False}
MAX_TRIES = 5


def settings():
    return {k: store.get_setting(k, v) for k, v in DEFAULTS.items()}


def now():
    return time.time()


# ---------------------------------------------------------------- database
def init_db():
    with store.connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS social_accounts (id INTEGER PRIMARY KEY, platform TEXT, name TEXT, handle TEXT,
            status TEXT DEFAULT 'connected', note TEXT DEFAULT '', token TEXT, app TEXT, created REAL, updated REAL,
            slots TEXT DEFAULT '["12:00","18:00","21:00"]', daily_limit INTEGER DEFAULT 3, followers INTEGER);
        CREATE TABLE IF NOT EXISTS social_posts (id INTEGER PRIMARY KEY, clip_id INTEGER, root_id INTEGER, account_id INTEGER,
            platform TEXT, status TEXT, scheduled_at REAL, posted_at REAL, remote_id TEXT, url TEXT, title TEXT, caption TEXT,
            hashtags TEXT, first_comment TEXT, error TEXT DEFAULT '', tries INTEGER DEFAULT 0, next_try REAL, source TEXT,
            created REAL, updated REAL);
        CREATE TABLE IF NOT EXISTS social_stats (post_id INTEGER, at REAL, views INTEGER, likes INTEGER, comments INTEGER,
            shares INTEGER, followers INTEGER);
        CREATE TABLE IF NOT EXISTS social_oauth (state TEXT PRIMARY KEY, platform TEXT, verifier TEXT, app TEXT, created REAL);
        """)


def _rows(q, args=()):
    with store.connect() as con:
        return [dict(r) for r in con.execute(q, args)]


def account(aid):
    r = _rows("SELECT * FROM social_accounts WHERE id=?", (aid,))
    return r[0] if r else None


def accounts():
    out = []
    for a in _rows("SELECT * FROM social_accounts ORDER BY platform, id"):
        a.pop("token", None)
        a["app_set"] = bool(a.pop("app", None))
        a["slots"] = json.loads(a.get("slots") or "[]")
        a["platform_name"] = PLATFORMS.get(a["platform"], a["platform"])
        a["color"] = COLORS.get(a["platform"])
        out.append(a)
    return out


# ---------------------------------------------------------------- secrets: Windows DPAPI
class _BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def protect(text):
    if text is None:
        return None
    data = text.encode("utf-8")
    src = _BLOB(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    out = _BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(src), "ClipStudio", None, None, None, 0, ctypes.byref(out)):
        raise store.Bad("Windows could not protect the sign-in key.")
    try:
        return "dpapi:" + base64.b64encode(ctypes.string_at(out.pbData, out.cbData)).decode()
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def unprotect(blob):
    if not blob:
        return None
    raw = base64.b64decode(blob.split(":", 1)[1])
    src = _BLOB(len(raw), ctypes.cast(ctypes.create_string_buffer(raw, len(raw)), ctypes.POINTER(ctypes.c_char)))
    out = _BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise store.Bad("This sign-in key belongs to another Windows user. Connect the account again.")
    try:
        return ctypes.string_at(out.pbData, out.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def save_account(platform, name, handle, token, app=None, aid=None, status="connected", note=""):
    t, a = protect(json.dumps(token)) if token is not None else None, protect(json.dumps(app)) if app else None
    with store.connect() as con:
        if aid:
            con.execute("UPDATE social_accounts SET name=?, handle=?, token=COALESCE(?, token), app=COALESCE(?, app), status=?, "
                        "note=?, updated=? WHERE id=?", (name, handle, t, a, status, note, now(), aid))
            return aid
        cur = con.execute("INSERT INTO social_accounts (platform, name, handle, token, app, status, note, created, updated) "
                          "VALUES (?,?,?,?,?,?,?,?,?)", (platform, name, handle, t, a, status, note, now(), now()))
        return cur.lastrowid


def secret_of(a, field):
    raw = a.get(field)
    return json.loads(unprotect(raw)) if raw else None


# ---------------------------------------------------------------- http helper (standard library only)
def http(method, url, data=None, headers=None, raw=None, timeout=60):
    h = dict(headers or {})
    body = raw
    if data is not None and raw is None:
        if h.get("Content-Type") == "application/json":
            body = json.dumps(data).encode()
        else:
            body = urllib.parse.urlencode(data).encode()
            h.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
            txt = r.read()
            return r.status, dict(r.headers), (json.loads(txt) if txt[:1] in (b"{", b"[") else txt)
    except urllib.error.HTTPError as e:
        txt = e.read()
        try:
            j = json.loads(txt)
        except ValueError:
            j = {"error": txt[:300].decode("utf-8", "replace")}
        return e.code, dict(e.headers or {}), j


class Fail(Exception):
    """A plain-words reason (shown to the owner)."""


# ---------------------------------------------------------------- connectors
class Connector:
    platform = ""
    steps = []                     # numbered developer-setup steps (plain words)
    needs_app = True               # needs the owner's own developer key (client JSON / app id)

    def auth_url(self, app, state, verifier, redirect):
        raise Fail("This platform is not ready yet.")

    def exchange(self, app, code, verifier, redirect):
        raise Fail("This platform is not ready yet.")

    def upload(self, acc, file, meta):
        raise Fail("This platform is not ready yet.")

    def stats(self, acc, remote_id):
        return None


class TestConnector(Connector):
    """Fake platform for trying everything without a real account. Nothing leaves the PC."""
    platform, needs_app = "test", False
    steps = ["Nothing to set up: this is a pretend account that never posts anything real."]

    def upload(self, acc, file, meta):
        if not Path(file).exists():
            raise Fail("The clip's video file is missing.")
        rid = "fake-" + hashlib.sha1(f"{file}{time.time()}".encode()).hexdigest()[:10]
        return {"remote_id": rid, "url": f"https://example.invalid/{rid}"}

    def stats(self, acc, remote_id):
        age_h = max(1.0, (now() - (acc.get("_posted_at") or now() - 3600)) / 3600)
        seed = int(hashlib.sha1(remote_id.encode()).hexdigest()[:6], 16)
        v = int((seed % 900 + 100) * min(age_h, 72) ** 0.6)
        return {"views": v, "likes": v // 12, "comments": v // 90, "shares": v // 150, "followers": 1000 + seed % 500}


class YouTubeConnector(Connector):
    platform = "youtube"
    SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
    steps = ["Open console.cloud.google.com and sign in with the Google account that owns the YouTube channel.",
             "Top bar: Select a project > NEW PROJECT > name it 'Clipping Studio' > CREATE.",
             "Menu > APIs & Services > Library > search 'YouTube Data API v3' > ENABLE.",
             "APIs & Services > OAuth consent screen > External > fill app name + your e-mail > SAVE; Test users > ADD USERS > your own Google account.",
             "APIs & Services > Credentials > CREATE CREDENTIALS > OAuth client ID > Application type: Desktop app > CREATE > DOWNLOAD JSON.",
             "Here: press 'Choose file' and pick that JSON file (or paste its text), then 'Connect' and sign in in your browser.",
             "Uploads stay PRIVATE until Google verifies your app (Google's rule for new apps)."]

    def auth_url(self, app, state, verifier, redirect):
        c = app.get("installed") or app.get("web") or app
        ch = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = {"client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": self.SCOPES,
             "access_type": "offline", "prompt": "consent", "state": state, "code_challenge": ch, "code_challenge_method": "S256"}
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(q)

    def _token(self, app, data):
        c = app.get("installed") or app.get("web") or app
        st, _, j = http("POST", c.get("token_uri", "https://oauth2.googleapis.com/token"),
                        {**data, "client_id": c["client_id"], "client_secret": c.get("client_secret", "")})
        if st != 200 or "access_token" not in j:
            raise Fail(f"Google did not give a sign-in key ({j.get('error_description') or j.get('error') or st}).")
        j["expires_at"] = now() + int(j.get("expires_in", 3600)) - 60
        return j

    def exchange(self, app, code, verifier, redirect):
        tok = self._token(app, {"code": code, "code_verifier": verifier, "redirect_uri": redirect, "grant_type": "authorization_code"})
        st, _, j = http("GET", "https://www.googleapis.com/youtube/v3/channels?part=snippet,statistics&mine=true",
                        headers={"Authorization": f"Bearer {tok['access_token']}"})
        it = (j.get("items") or [{}])[0] if isinstance(j, dict) else {}
        return tok, (it.get("snippet") or {}).get("title") or "YouTube channel", it.get("id") or ""

    def access(self, acc):
        tok, app = secret_of(acc, "token"), secret_of(acc, "app")
        if tok.get("expires_at", 0) < now():
            new = self._token(app, {"refresh_token": tok.get("refresh_token"), "grant_type": "refresh_token"})
            tok.update(new)
            save_account(acc["platform"], acc["name"], acc["handle"], tok, aid=acc["id"])
        return tok["access_token"]

    def upload(self, acc, file, meta):
        h = {"Authorization": f"Bearer {self.access(acc)}", "Content-Type": "application/json",
             "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(Path(file).stat().st_size)}
        body = {"snippet": {"title": meta["title"][:100], "description": meta["caption"][:4900], "categoryId": "20"},
                "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False}}
        st, hd, j = http("POST", "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                         body, headers=h)
        loc = hd.get("Location") or hd.get("location")
        if st != 200 or not loc:
            raise Fail(f"YouTube refused the upload ({_err(j) or st}).")
        st, _, j = http("PUT", loc, raw=Path(file).read_bytes(), headers={"Content-Type": "video/mp4"}, timeout=900)
        if st not in (200, 201) or "id" not in j:
            raise Fail(f"The upload did not finish ({_err(j) or st}). It will be tried again.")
        return {"remote_id": j["id"], "url": f"https://youtube.com/shorts/{j['id']}"}

    def stats(self, acc, remote_id):
        st, _, j = http("GET", f"https://www.googleapis.com/youtube/v3/videos?part=statistics&id={remote_id}",
                        headers={"Authorization": f"Bearer {self.access(acc)}"})
        s = ((j.get("items") or [{}])[0].get("statistics") or {}) if st == 200 else {}
        return {"views": int(s.get("viewCount", 0)), "likes": int(s.get("likeCount", 0)),
                "comments": int(s.get("commentCount", 0)), "shares": None} if s else None


class TikTokConnector(Connector):
    platform = "tiktok"
    steps = ["Open developers.tiktok.com and log in > Manage apps > Connect an app.",
             "Add the products 'Login Kit' and 'Content Posting API'; scopes user.info.basic, video.upload, video.publish.",
             "Redirect URI: copy the address shown below this list.",
             "Copy the Client key and Client secret, paste them here as JSON: {\"client_key\": \"...\", \"client_secret\": \"...\"}.",
             "Until TikTok approves your app, posts can only be private (TikTok's rule)."]

    def auth_url(self, app, state, verifier, redirect):
        q = {"client_key": app["client_key"], "response_type": "code", "scope": "user.info.basic,video.upload,video.publish",
             "redirect_uri": redirect, "state": state}
        return "https://www.tiktok.com/v2/auth/authorize/?" + urllib.parse.urlencode(q)

    def exchange(self, app, code, verifier, redirect):
        st, _, j = http("POST", "https://open.tiktokapis.com/v2/oauth/token/", {"client_key": app["client_key"],
                        "client_secret": app["client_secret"], "code": code, "grant_type": "authorization_code", "redirect_uri": redirect})
        if st != 200 or "access_token" not in j:
            raise Fail(f"TikTok did not give a sign-in key ({_err(j) or st}).")
        j["expires_at"] = now() + int(j.get("expires_in", 86400)) - 60
        return j, "TikTok account", j.get("open_id", "")

    def upload(self, acc, file, meta):
        tok = secret_of(acc, "token")
        size = Path(file).stat().st_size
        st, _, j = http("POST", "https://open.tiktokapis.com/v2/post/publish/video/init/", {
            "post_info": {"title": meta["caption"][:2200], "privacy_level": "SELF_ONLY"},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": size, "total_chunk_count": 1}},
            headers={"Authorization": f"Bearer {tok['access_token']}", "Content-Type": "application/json"})
        d = (j or {}).get("data") or {}
        if st != 200 or not d.get("upload_url"):
            raise Fail(f"TikTok refused the upload ({_err(j) or st}).")
        st2, _, j2 = http("PUT", d["upload_url"], raw=Path(file).read_bytes(), timeout=900,
                          headers={"Content-Type": "video/mp4", "Content-Range": f"bytes 0-{size - 1}/{size}"})
        if st2 not in (200, 201):
            raise Fail(f"The TikTok upload did not finish ({st2}). It will be tried again.")
        return {"remote_id": d.get("publish_id", ""), "url": ""}


class InstagramConnector(Connector):
    platform = "instagram"
    steps = ["Your Instagram must be a Business or Creator account, linked to a Facebook Page.",
             "Open developers.facebook.com > My Apps > Create app > type Business.",
             "Add the product 'Instagram' (Instagram API with Instagram Login); permissions instagram_business_basic and instagram_business_content_publish.",
             "Redirect URI: copy the address shown below this list.",
             "Paste the app's id and secret here as JSON: {\"app_id\": \"...\", \"app_secret\": \"...\"}."]

    def auth_url(self, app, state, verifier, redirect):
        q = {"client_id": app["app_id"], "redirect_uri": redirect, "response_type": "code", "state": state,
             "scope": "instagram_business_basic,instagram_business_content_publish"}
        return "https://www.instagram.com/oauth/authorize?" + urllib.parse.urlencode(q)

    def exchange(self, app, code, verifier, redirect):
        st, _, j = http("POST", "https://api.instagram.com/oauth/access_token", {"client_id": app["app_id"],
                        "client_secret": app["app_secret"], "grant_type": "authorization_code", "redirect_uri": redirect, "code": code})
        if st != 200 or "access_token" not in j:
            raise Fail(f"Instagram did not give a sign-in key ({_err(j) or st}).")
        return j, "Instagram account", str(j.get("user_id", ""))

    def upload(self, acc, file, meta):
        tok = secret_of(acc, "token")
        uid, at = tok.get("user_id"), tok["access_token"]
        st, _, j = http("POST", f"https://graph.instagram.com/v21.0/{uid}/media",
                        {"media_type": "REELS", "upload_type": "resumable", "caption": meta["caption"][:2200], "access_token": at})
        cid, uri = (j or {}).get("id"), (j or {}).get("uri")
        if st != 200 or not cid or not uri:
            raise Fail(f"Instagram refused the upload ({_err(j) or st}).")
        data = Path(file).read_bytes()
        st, _, _ = http("POST", uri, raw=data, timeout=900, headers={"Authorization": f"OAuth {at}", "offset": "0",
                                                                      "file_size": str(len(data))})
        if st != 200:
            raise Fail(f"The Instagram upload did not finish ({st}). It will be tried again.")
        for _ in range(30):                                   # Instagram processes the video, then it can be published
            s2, _, j2 = http("GET", f"https://graph.instagram.com/v21.0/{cid}?fields=status_code&access_token={at}")
            if (j2 or {}).get("status_code") == "FINISHED":
                break
            time.sleep(10)
        st, _, j = http("POST", f"https://graph.instagram.com/v21.0/{uid}/media_publish", {"creation_id": cid, "access_token": at})
        if st != 200 or "id" not in j:
            raise Fail(f"Instagram did not publish the Reel ({_err(j) or st}). It will be tried again.")
        return {"remote_id": j["id"], "url": ""}


def _err(j):
    if not isinstance(j, dict):
        return ""
    e = j.get("error")
    return (e.get("message") if isinstance(e, dict) else e) or j.get("message") or ""


CONNECTORS = {c.platform: c() for c in (YouTubeConnector, TikTokConnector, InstagramConnector, TestConnector)}


# ---------------------------------------------------------------- connecting accounts
def start_connect(platform, app_text, redirect):
    con = CONNECTORS.get(platform)
    if not con:
        raise store.Bad("Unknown platform.")
    if platform == "test":
        aid = save_account("test", f"Test account {len([a for a in accounts() if a['platform'] == 'test']) + 1}", "test", {"fake": True})
        return {"done": True, "account_id": aid}
    try:
        app = json.loads(app_text or "")
    except ValueError:
        raise store.Bad("That does not look like the developer key file (JSON). Choose the downloaded file or paste its text.")
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    try:
        url = con.auth_url(app, state, verifier, redirect)
    except (KeyError, TypeError):
        raise store.Bad("The developer key is missing a field. Follow the steps again and download/paste the key.")
    with store.connect() as c:
        c.execute("INSERT INTO social_oauth VALUES (?,?,?,?,?)", (state, platform, verifier, protect(json.dumps(app)), now()))
    return {"done": False, "url": url}


def finish_connect(state, code, redirect):
    r = _rows("SELECT * FROM social_oauth WHERE state=? AND created>?", (state, now() - 900))
    if not r:
        raise store.Bad("This sign-in link is old or unknown. Start 'Connect' again.")
    r = r[0]
    with store.connect() as c:
        c.execute("DELETE FROM social_oauth WHERE state=?", (state,))
    app = json.loads(unprotect(r["app"]))
    try:
        tok, name, handle = CONNECTORS[r["platform"]].exchange(app, code, r["verifier"], redirect)
    except Fail as e:
        raise store.Bad(str(e))
    old = [a for a in _rows("SELECT * FROM social_accounts WHERE platform=? AND handle=?", (r["platform"], handle))]
    return save_account(r["platform"], name, handle, tok, app, aid=old[0]["id"] if old else None)


def disconnect(aid):
    with store.connect() as c:
        c.execute("DELETE FROM social_accounts WHERE id=?", (aid,))
        c.execute("UPDATE social_posts SET status='cancelled', error='account disconnected' WHERE account_id=? AND status IN ('scheduled','failed')", (aid,))


def test_connection(aid):
    a = account(aid)
    if not a:
        raise store.Bad("That account is gone.")
    if a["platform"] == "test":
        return "The test account works (nothing real is contacted)."
    try:
        if a["platform"] == "youtube":
            CONNECTORS["youtube"].access(a)
        else:
            secret_of(a, "token")
    except (Fail, store.Bad) as e:
        _set_acc(aid, "attention", str(e))
        raise store.Bad(f"Needs attention: {e}")
    _set_acc(aid, "connected", "")
    return f"Connected as {a['name']}."


def _set_acc(aid, status, note):
    with store.connect() as c:
        c.execute("UPDATE social_accounts SET status=?, note=?, updated=? WHERE id=?", (status, note, now(), aid))


# ---------------------------------------------------------------- posting line + posts
def line():
    """Clips in the posting line (Post it), one per moment, best score first. One database read, then in memory."""
    cs = store.clips()
    by = {c["id"]: c for c in cs}

    def root(c):
        seen = set()
        while c.get("parent_id") in by and c["id"] not in seen:
            seen.add(c["id"])
            c = by[c["parent_id"]]
        return c
    fam = {}
    for c in cs:
        fam.setdefault(root(c)["id"], []).append(c)
    out = [by[r] for r, xs in fam.items() if any(x.get("approved_post") or x.get("review") == "reviewed" for x in xs)]
    return sorted(out, key=lambda r: -(r.get("pw_score") or 0))


def meta_for(c, platform):
    import postpack
    t = postpack.texts(c)
    tags = (t.get("ig_hashtags") if platform == "instagram" else t.get("yt_hashtags")) or t.get("hashtags") or ""
    if isinstance(tags, list):
        tags = " ".join(tags)
    title = t.get("yt_title") or t.get("title") or (c.get("title") or "")
    body = t.get("yt_description") if platform == "youtube" else t.get("ig_caption") or t.get("title")
    return {"title": title, "caption": f"{body or title}\n\n{tags}".strip(), "hashtags": tags}


def already_posted(root_id, aid):
    if _rows("SELECT 1 FROM social_posts WHERE root_id=? AND account_id=? AND status IN ('posted','posting')", (root_id, aid)):
        return True
    a = account(aid) or {}
    try:
        import approved
        pm = approved.posted_map()
        fam = [x["id"] for x in store.family(store.clip(root_id) or {"id": root_id})] if store.clip(root_id) else [root_id]
        return any(p["account"].lower() in ((a.get("name") or "").lower(), (a.get("handle") or "").lower())
                   for cid in fam for p in pm.get(cid, []) if p.get("account"))
    except Exception:
        return False


def schedule(root_id, aid, when, source="manual", meta=None):
    c, a = store.clip(root_id), account(aid)
    if not c or not a:
        raise store.Bad("That clip or account is gone.")
    root = store.family_root(c) or c
    if already_posted(root["id"], aid):
        raise store.Bad(f"This moment is already posted to {a['name']}. A moment is never posted twice to the same account.")
    if _rows("SELECT 1 FROM social_posts WHERE root_id=? AND account_id=? AND status='scheduled'", (root["id"], aid)):
        raise store.Bad(f"This moment is already planned for {a['name']}.")
    m = variant(meta or meta_for(root, a["platform"]), a["platform"], (meta or {}).get("tagset", ""))
    with store.connect() as con:
        cur = con.execute("INSERT INTO social_posts (clip_id, root_id, account_id, platform, status, scheduled_at, title, caption, "
                          "hashtags, first_comment, source, created, updated) VALUES (?,?,?,?,'scheduled',?,?,?,?,?,?,?,?)",
                          (root["id"], root["id"], aid, a["platform"], float(when), m["title"], m["caption"], m.get("hashtags", ""),
                           m.get("first_comment", ""), source, now(), now()))
        return cur.lastrowid


def posts(since=None, until=None):
    q, args = "SELECT * FROM social_posts WHERE status!='cancelled'", []
    if since is not None:
        q += " AND COALESCE(posted_at, scheduled_at) >= ?"; args.append(since)
    if until is not None:
        q += " AND COALESCE(posted_at, scheduled_at) < ?"; args.append(until)
    out = _rows(q + " ORDER BY COALESCE(posted_at, scheduled_at)", args)
    accs = {a["id"]: a for a in accounts()}
    for p in out:
        a = accs.get(p["account_id"]) or {}
        c = store.clip(p["root_id"]) or {}
        p.update(account=a.get("name"), color=COLORS.get(p["platform"]), platform_name=PLATFORMS.get(p["platform"]),
                 clip_title=c.get("title") or Path(c.get("path", "?")).stem, streamer=c.get("streamer"))
        p["last_stats"] = (_rows("SELECT views, likes, comments, shares FROM social_stats WHERE post_id=? ORDER BY at DESC LIMIT 1", (p["id"],)) or [None])[0]
    return out


def update_post(pid, **f):
    f["updated"] = now()
    with store.connect() as con:
        con.execute(f"UPDATE social_posts SET {', '.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), pid))


def post_job(worker, jid, p):
    """Light lane: post one planned post. Never twice to the same account; plain reason + retry on failure."""
    import jobs
    import approved
    r = _rows("SELECT * FROM social_posts WHERE id=?", (p["post_id"],))
    if not r:
        return "done", "That post was removed.", {}
    post = r[0]
    if post["status"] not in ("scheduled", "failed"):
        return "done", f"Nothing to do (the post is {post['status']}).", {}
    if settings()["social_pause_all"]:
        return "done", "Posting is paused (Social hub). It waits.", {}
    a = account(post["account_id"])
    if not a:
        update_post(post["id"], status="cancelled", error="the account was disconnected")
        return "done", "The account was disconnected.", {}
    if already_posted(post["root_id"], a["id"]):
        update_post(post["id"], status="cancelled", error="already posted to this account (never twice)")
        return "done", "Already posted to this account: skipped.", {}
    if a["platform"] != "test" and not settings()["social_real_uploads"]:
        update_post(post["id"], status="failed", error="Real uploads are switched off (Social hub > Settings). Nothing was sent.",
                    next_try=None)
        return "done", "Real uploads are switched off.", {}
    c = store.clip(post["root_id"])
    file, _ = approved.upload_file(c)
    update_post(post["id"], status="posting", error="")
    worker.step(jid, f"Posting to {a['name']} ({PLATFORMS.get(a['platform'])})...")
    try:
        res = CONNECTORS[a["platform"]].upload(a, file, {"title": post["title"] or "", "caption": post["caption"] or ""})
    except (Fail, store.Bad, OSError) as e:
        tries = (post["tries"] or 0) + 1
        nxt = now() + min(6 * 3600, 600 * 2 ** (tries - 1)) if tries < MAX_TRIES else None
        update_post(post["id"], status="failed", error=str(e), tries=tries, next_try=nxt)
        raise jobs.Fail(f"{e}" + (" It will be tried again later." if nxt else " Press 'Try again' in the Social hub."))
    update_post(post["id"], status="posted", posted_at=now(), remote_id=res.get("remote_id"), url=res.get("url"), error="")
    if a["platform"] != "test":
        try:
            import csv
            approved.ensure_log()
            with open(approved.log_file(), "a", newline="", encoding="utf-8-sig") as fh:
                csv.writer(fh).writerow([post["root_id"], a["name"], time.strftime("%Y-%m-%d")])
        except OSError:
            pass
    return "done", f"Posted to {a['name']}.", {"url": res.get("url")}


# ---------------------------------------------------------------- scheduler (every 30 s)
class Scheduler:
    def __init__(self, worker):
        self.worker, self.note = worker, ""

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="social").start()

    def _loop(self):
        time.sleep(20)
        while True:
            try:
                self.tick()
            except Exception as e:
                print(f"[social] {e}")
            time.sleep(30)

    def tick(self):
        s = settings()
        if s["social_pause_all"]:
            self.note = "Posting is paused."
            return
        open_ids = {j["params"].get("post_id") for j in store.open_jobs("social_post")}
        for p in _rows("SELECT * FROM social_posts WHERE (status='scheduled' AND scheduled_at<=?) OR "
                       "(status='failed' AND next_try IS NOT NULL AND next_try<=? AND tries<?)", (now(), now(), MAX_TRIES)):
            if p["id"] in open_ids:
                continue
            late_h = (now() - p["scheduled_at"]) / 3600
            if p["status"] == "scheduled" and late_h > float(s["social_late_hours"]):
                update_post(p["id"], status="failed", error=f"Skipped: the PC was off at the planned time ({late_h:.0f} h late). "
                            "Press 'Try again' to post it now.", next_try=None)
                continue
            if p["status"] == "scheduled" and late_h > 0.1:
                store.log_recovery("job", f"Social hub: posting a planned post {late_h * 60:.0f} min late (the PC was off or busy).")
            self.worker.submit("social_post", f"Post to {PLATFORMS.get(p['platform'])}", {"post_id": p["id"]})
        self.extra_tick()

    def extra_tick(self):
        """Auto-pilot / evergreen every 10 min, stats a few times a day (every 6 h)."""
        t = now()
        if t - getattr(self, "_auto_at", 0) > 600:
            self._auto_at = t
            n = autopilot_tick()
            if n:
                self.note = f"Auto-pilot planned {n} post(s)."
        if t - getattr(self, "_stats_at", 0) > 6 * 3600:
            self._stats_at = t
            try:
                pull_stats()
            except Exception as e:
                print(f"[social] stats: {e}")


# ================================================================ Phase 2: calendar, slots, caption variants
RULES = {"youtube": {"title": 100, "caption": 4900, "tags": 5}, "tiktok": {"title": 0, "caption": 2200, "tags": 5},
         "instagram": {"title": 0, "caption": 2200, "tags": 5}, "test": {"title": 100, "caption": 2200, "tags": 5}}


def variant(meta, platform, tagset=""):
    """Per-platform text: length limits + at most N hashtags (saved hashtag set added when chosen)."""
    r = RULES.get(platform, RULES["test"])
    tags = []
    for t in (meta.get("hashtags", "") + " " + (tagset or "")).split():
        if t.startswith("#") and t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    tags = tags[:r["tags"]]
    body = meta.get("caption", "").split("\n\n#")[0].strip()
    cap = (body + ("\n\n" + " ".join(tags) if tags else "")).strip()[:r["caption"]]
    return {"title": (meta.get("title") or "")[:r["title"]] if r["title"] else "", "caption": cap, "hashtags": " ".join(tags),
            "first_comment": meta.get("first_comment", "")}


def tagsets():
    return store.get_setting("social_tagsets", {}) or {}


def save_tagsets(d):
    clean = {}
    for name, tags in (d or {}).items():
        name = str(name).strip()[:40]
        t = " ".join(x for x in str(tags).split() if x.startswith("#"))[:300]
        if name and t:
            clean[name] = t
    store.set_setting("social_tagsets", clean)
    return clean


def set_slots(aid, times, limit):
    import re
    ok_times = sorted({t for t in times if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t)})
    with store.connect() as con:
        con.execute("UPDATE social_accounts SET slots=?, daily_limit=? WHERE id=?",
                    (json.dumps(ok_times), max(1, min(20, int(limit))), aid))
    return ok_times


def _day_start(t):
    lt = time.localtime(t)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def fill_slots(days=7, source="slots", root_ids=None):
    """Fill each account's free slots for the next N days: highest score first, never a moment twice per account,
    never the same moment back to back, at most daily_limit posts per account per day. Returns how many were planned."""
    made = 0
    cand = [r for r in line() if root_ids is None or r["id"] in root_ids]
    last_any = {r["root_id"]: r["t"] for r in _rows("SELECT root_id, MAX(posted_at) t FROM social_posts WHERE status='posted' GROUP BY root_id")}
    st = settings()
    old_ok = now() - float(st["social_evergreen_days"]) * 86400
    # never-posted moments first; already-posted ones only with Evergreen, after N days (best first)
    cand = [r for r in cand if r["id"] not in last_any] + ([r for r in cand if r["id"] in last_any and last_any[r["id"]] <= old_ok]
                                                       if st["social_evergreen"] else [])
    if st["social_boost"]:
        cand.sort(key=lambda r: -((r.get("pw_score") or 0) + boost_for(r)))
    for a in accounts():
        if a["status"] != "connected":
            continue
        planned = _rows("SELECT root_id, scheduled_at FROM social_posts WHERE account_id=? AND status IN ('scheduled','posting','posted')", (a["id"],))
        taken = {p["root_id"] for p in planned}
        times = {round(p["scheduled_at"]) for p in planned if p["scheduled_at"]}
        last_root = None
        for d in range(days):
            day = _day_start(now()) + d * 86400
            n_day = sum(1 for p in planned if p["scheduled_at"] and day <= p["scheduled_at"] < day + 86400)
            for slot in a["slots"]:
                hh, mm = map(int, slot.split(":"))
                lt = time.localtime(day)
                when = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
                if when <= now() + 60 or round(when) in times or n_day >= a["daily_limit"]:
                    continue
                pick = next((r for r in cand if r["id"] not in taken and r["id"] != last_root and not already_posted(r["id"], a["id"])), None)
                if not pick:
                    break
                try:
                    schedule(pick["id"], a["id"], when, source=source)
                except store.Bad:
                    taken.add(pick["id"])
                    continue
                taken.add(pick["id"]); times.add(round(when)); last_root = pick["id"]; n_day += 1; made += 1
    return made


# ================================================================ Phase 3: auto-pilot + evergreen
def autopilot_sentence():
    st = settings()
    if not st["social_autopilot"]:
        return "Auto-pilot is OFF: nothing is posted unless you plan it."
    acc = [a for a in accounts() if a["status"] == "connected"]
    s = (f"Auto-pilot is ON: every clip with a score of {int(st['social_autopilot_min'])} or more, from a streamer with "
         f"'Permission confirmed', joins the posting line and is planned into the free slots of {len(acc)} account(s)")
    if not st["social_real_uploads"]:
        s += " (real accounts only post after you switch real uploads on)"
    s += "."
    if st["social_evergreen"]:
        s += f" Evergreen: the best older clips are re-posted to accounts that never had them, after {int(st['social_evergreen_days'])} days."
    return s


def autopilot_tick():
    st = settings()
    if st["social_pause_all"] or not (st["social_autopilot"] or st["social_evergreen"]):
        return 0
    if st["social_autopilot"]:
        import approved
        for c in store.clips():
            if c.get("parent_id") or (c.get("pw_score") or 0) < float(st["social_autopilot_min"]):
                continue
            if c.get("review") == "rejected" or not store.has_permission(c["streamer"]):
                continue
            if not any(x.get("approved_post") for x in store.family(c)):
                approved.set_approved(c["id"], True)      # joins the posting line, same as pressing "Post it"
    return fill_slots(2, source="autopilot")


# ================================================================ Phase 4: analytics + learning
def pull_stats():
    """Views / likes / comments / shares per posted post (last 30 days), where the platform's API allows it."""
    n = 0
    for p in _rows("SELECT * FROM social_posts WHERE status='posted' AND posted_at>?", (now() - 30 * 86400,)):
        a = account(p["account_id"])
        if not a or (a["platform"] != "test" and not settings()["social_real_uploads"]):
            continue
        try:
            s = CONNECTORS[a["platform"]].stats({**a, "_posted_at": p["posted_at"]}, p["remote_id"] or "")
        except Exception:
            s = None
        if s:
            with store.connect() as con:
                con.execute("INSERT INTO social_stats VALUES (?,?,?,?,?,?,?)", (p["id"], now(), s.get("views"), s.get("likes"),
                            s.get("comments"), s.get("shares"), s.get("followers")))
            n += 1
    return n


def _latest():
    return _rows("SELECT p.*, s.views, s.likes, s.comments, s.shares, s.followers FROM social_posts p JOIN social_stats s ON s.post_id=p.id "
                 "WHERE s.at=(SELECT MAX(at) FROM social_stats WHERE post_id=p.id) AND p.status='posted'")


def _facts(root_id):
    import publish
    import contentkind
    c = store.clip(root_id) or {}
    info = publish.read_info(c) if c else {}
    lay = info.get("layout") or {}
    dur = c.get("duration") or 0
    hook = (info.get("hook_options_v2") or [{}])[0].get("theme") if info.get("hook_options_v2") else None
    return {"streamer": c.get("streamer") or "?", "layout": lay.get("used") or "?",
            "hook": hook or ("neutral" if (lay.get("hook_on_screen") or {}).get("neutral") else "grounded"),
            "length": "under 20 s" if dur < 20 else "20-35 s" if dur < 35 else "35 s and longer",
            "kind": contentkind.KINDS.get(contentkind.detect(c.get("game"), store.streamer_content_type(c.get("streamer") or ""),
                                                             c.get("transcript")), "Other")}


def dashboard():
    rows = _latest()
    week = now() - 7 * 86400
    accs = {a["id"]: a for a in accounts()}
    by_acc, by_plat, by_day, by_hour, groups = {}, {}, {}, {}, {}
    for r in rows:
        v = r["views"] or 0
        name = accs.get(r["account_id"], {}).get("name", "?")
        by_acc[name] = by_acc.get(name, 0) + v
        pn = PLATFORMS.get(r["platform"], r["platform"])
        by_plat[pn] = by_plat.get(pn, 0) + v
        lt = time.localtime(r["posted_at"])
        by_day.setdefault(time.strftime("%A", lt), []).append(v)
        by_hour.setdefault(lt.tm_hour, []).append(v)
        for k, val in _facts(r["root_id"]).items():
            groups.setdefault(k, {}).setdefault(val, []).append(v)

    def avg(xs):
        return round(sum(xs) / len(xs)) if xs else 0
    best = sorted(rows, key=lambda r: -(r["views"] or 0))[:5]
    learn = {k: sorted(({"value": val, "avg_views": avg(xs), "posts": len(xs)} for val, xs in g.items()), key=lambda x: -x["avg_views"])
             for k, g in groups.items()}
    hours = sorted(by_hour, key=lambda h: -avg(by_hour[h]))[:3]
    return {"views_week": sum((r["views"] or 0) for r in rows if r["posted_at"] >= week),
            "posts_week": sum(1 for r in rows if r["posted_at"] >= week), "total_views": sum((r["views"] or 0) for r in rows),
            "best": [{"title": (store.clip(b["root_id"]) or {}).get("title") or "?", "views": b["views"], "likes": b["likes"],
                      "platform": PLATFORMS.get(b["platform"]), "url": b["url"]} for b in best],
            "by_account": by_acc, "by_platform": by_plat, "by_day": {d: avg(x) for d, x in by_day.items()},
            "best_hours": [f"{h:02d}:00" for h in sorted(hours)], "learning": learn, "posts_measured": len(rows)}


def boost_for(c):
    """Small score boost (max +5) for clips like the ones that got the most views (streamer, layout, hook, length, kind)."""
    d = getattr(boost_for, "_cache", None)
    if not d or now() - d[0] > 3600:
        d = (now(), dashboard()["learning"])
        boost_for._cache = d
    learn, f, pts = d[1], _facts(c["id"]), 0.0
    for k, val in f.items():
        g = learn.get(k) or []
        if len(g) < 2:
            continue
        mean = sum(x["avg_views"] for x in g) / len(g)
        mine = next((x for x in g if x["value"] == val and x["posts"] >= 2), None)
        if mine and mean and mine["avg_views"] > mean:
            pts += min(1.25, (mine["avg_views"] / mean - 1) * 2)
    return round(min(5.0, pts), 1)
