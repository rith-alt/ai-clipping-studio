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
import re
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
            "social_autopilot_min": 75, "social_evergreen": False, "social_evergreen_days": 30, "social_boost": False,
            "social_https_redirect": "https://rith-alt.github.io/clipstudio-callback/"}
MAX_TRIES = 5
# Instagram and TikTok only accept HTTPS return addresses. The public page at social_https_redirect (repo
# "clipstudio-callback", no secrets, stores nothing) passes the sign-in on to http://127.0.0.1:<port>/... on this PC.
# The studio puts its port in the state ("cs<port>-<random>") and accepts each state once, for 15 minutes.
HTTPS_PLATFORMS = {"instagram", "tiktok"}
IG_VER = "v27.0"                   # Instagram Graph API version used in Meta's current docs (2026-11)


def redirect_for(platform, port):
    """The return address registered at the platform: HTTPS page for Instagram/TikTok, this PC for YouTube (Google
    allows http://127.0.0.1 for 'Desktop app' clients)."""
    if platform in HTTPS_PLATFORMS:
        return str(store.get_setting("social_https_redirect", DEFAULTS["social_https_redirect"]))
    return f"http://127.0.0.1:{port}/api/social/oauth/callback"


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
        CREATE TRIGGER IF NOT EXISTS social_rev_i AFTER INSERT ON social_posts BEGIN UPDATE change_rev SET rev = rev + 1 WHERE id = 1; END;
        CREATE TRIGGER IF NOT EXISTS social_rev_u AFTER UPDATE OF status, clip_id, root_id, scheduled_at ON social_posts
          BEGIN UPDATE change_rev SET rev = rev + 1 WHERE id = 1; END;
        CREATE TRIGGER IF NOT EXISTS social_rev_d AFTER DELETE ON social_posts BEGIN UPDATE change_rev SET rev = rev + 1 WHERE id = 1; END;
        """)


def _post_cols():
    """texts_custom (2026-11-20): 1 = you changed this post's title/caption in the Social hub (then it keeps yours)."""
    with store.connect() as con:
        cols = {r[1] for r in con.execute("PRAGMA table_info(social_posts)")}
        if "texts_custom" not in cols:
            con.execute("ALTER TABLE social_posts ADD COLUMN texts_custom INTEGER NOT NULL DEFAULT 0")


def refresh_planned(root_id):
    """A moment's title / caption / hashtags changed: planned and failed posts of it get the new text (posts you
    changed by hand in the Social hub keep yours). The video itself is always the newest version at posting time."""
    c = store.clip(root_id)
    if not c:
        return 0
    root = store.family_root(c) or c
    n = 0
    for p in _rows("SELECT * FROM social_posts WHERE root_id=? AND status IN ('scheduled','failed') AND "
                   "COALESCE(texts_custom,0)=0", (root["id"],)):
        m = variant(meta_for(root, p["platform"]), p["platform"])
        if (m["title"], m["caption"], m["hashtags"]) != (p["title"] or "", p["caption"] or "", p["hashtags"] or ""):
            update_post(p["id"], title=m["title"], caption=m["caption"], hashtags=m["hashtags"])
            n += 1
    return n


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
            j = {"error": txt[:2000].decode("utf-8", "replace")}
        return e.code, dict(e.headers or {}), j


class Fail(Exception):
    """A plain-words reason (shown to the owner)."""


# ---------------------------------------------------------------- connectors
class Connector:
    platform = ""
    steps = []                     # numbered developer-setup steps (plain words)
    needs_app = True               # needs the owner's own developer key (client JSON / app id)
    fields = []                    # [(json key, label)]: simple boxes in the wizard instead of a JSON key file
    optional = set()               # field keys that may stay empty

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
             "Login Kit > Redirect URI (Web): paste the HTTPS address shown below this list (TikTok only accepts https).",
             "Copy the Client key and Client secret into the two boxes below.",
             "Until TikTok approves your app, posts can only be private (TikTok's rule)."]
    fields = [("client_key", "Client key"), ("client_secret", "Client secret")]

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
    """Instagram Reels. Two Meta setups (the saved key remembers which: tok["api"]):
    "fb" = Unified login (Instagram API with Facebook Login / Facebook Login for Business), graph.facebook.com.
           Newer Meta apps only get this. Token: pasted from "Generate access tokens" (keys start with EAA), or a
           sign-in through a Facebook Login for Business configuration (system-user key: never expires).
           Direct file upload (upload_type=resumable + rupload.facebook.com) is documented for this setup.
    "ig" = older apps with "API setup with Instagram login" (graph.instagram.com, keys start with IG): 60-day key,
           refreshed by itself."""
    platform = "instagram"
    steps = ["Your Instagram must be a professional account (Business or Creator): Instagram app > Settings > "
             "Account type and tools > Switch to professional account. Connect it to your Facebook Page / business "
             "portfolio if Meta asks.",
             "developers.facebook.com > My Apps > your app > Use cases > the Instagram use case > Customize > "
             "'API setup with Unified login'.",
             "Permissions: make sure instagram_basic and instagram_content_publish are added (press Add if not).",
             "Your Instagram must have the Instagram Tester role (App roles > Roles) and accept it in Instagram: "
             "Settings > Website permissions > Apps and websites > Tester invites.",
             "EASIEST (your own account): in '2. Generate access tokens' press Generate token next to your Instagram, "
             "copy the long key into the 'Access token' box below. Also put your Instagram account ID (the long number shown "
             "next to your account on that page, starts with 1784) in its box. Press 'Check my key', then Connect. "
             "Done: skip the rest.",
             "Sign-in instead (for other accounts): left menu Facebook Login for Business > Configurations > Create "
             "configuration. Login variation: General. Token: System-user access token, expires: Never. Assets: "
             "Instagram account. Permissions: instagram_basic, instagram_content_publish. Create, then copy the "
             "Configuration ID into its box below.",
             "Facebook Login for Business > Settings > Valid OAuth Redirect URIs: paste the HTTPS address shown below "
             "this list > Save changes.",
             "App settings > Basic: copy App ID and App secret (press Show) into their boxes below, then press Connect.",
             "Older apps that still show 'API setup with Instagram login': put the Instagram app ID + Instagram app "
             "secret in the App ID / App secret boxes and leave Configuration ID empty.",
             "Your own account works without App Review. Up to 100 posts a day (Instagram's limit)."]
    fields = [("access_token", "Access token (from '2. Generate access tokens')"),
              ("ig_user_id", "Instagram account ID (the number starting with 1784)"),
              ("app_id", "App ID (only for sign-in)"), ("app_secret", "App secret (only for sign-in)"),
              ("config_id", "Configuration ID (only for sign-in)")]
    optional = {"ig_user_id", "config_id"}
    G = "https://graph.instagram.com"
    F = "https://graph.facebook.com"

    # ---------------------------------------------------------------- which setup
    @staticmethod
    def kind(tok_or_key):
        k = tok_or_key.get("api") if isinstance(tok_or_key, dict) else None
        if k:
            return k
        at = tok_or_key.get("access_token", "") if isinstance(tok_or_key, dict) else str(tok_or_key or "")
        return "ig" if at.startswith("IG") else "fb"

    def auth_url(self, app, state, verifier, redirect):
        if app.get("config_id"):            # Unified login: Facebook Login for Business with a configuration
            q = {"client_id": app["app_id"], "redirect_uri": redirect, "state": state, "config_id": app["config_id"],
                 "response_type": "code", "override_default_response_type": "true"}
            return f"https://www.facebook.com/{IG_VER}/dialog/oauth?" + urllib.parse.urlencode(q)
        q = {"client_id": app["app_id"], "redirect_uri": redirect, "response_type": "code", "state": state,
             "scope": "instagram_business_basic,instagram_business_content_publish"}
        return "https://www.instagram.com/oauth/authorize?" + urllib.parse.urlencode(q)

    # ---------------------------------------------------------------- Unified login (graph.facebook.com)
    def _fb(self, path, at, **q):
        q["access_token"] = at
        return http("GET", f"{self.F}/{IG_VER}/{path}?" + urllib.parse.urlencode(q))

    def _debug(self, at, app):
        """Meta's own description of the key (kind, valid, expiry, permissions). Information only: a key that is not
        allowed to inspect itself (system-user keys) can be called 'not valid' here and still work."""
        owner = f"{app['app_id']}|{app['app_secret']}" if app.get("app_id") and app.get("app_secret") else at
        st, _, j = http("GET", f"{self.F}/{IG_VER}/debug_token?" + urllib.parse.urlencode(
            {"input_token": at, "access_token": owner}))
        d = (j or {}).get("data") if isinstance(j, dict) else None
        if st != 200 or not isinstance(d, dict):
            return {"asked": False, "error": _meta_err(j, at)}
        return {"asked": True, "type": str(d.get("type") or ""), "is_valid": d.get("is_valid"),
                "expires_at": int(d.get("expires_at") or 0), "app_id": str(d.get("app_id") or ""),
                "scopes": list(d.get("scopes") or []), "error": _meta_err(d, at) if d.get("error") else None}

    def probe(self, token, ig_id="", app=None):
        """Try a pasted key on graph.facebook.com AND graph.instagram.com. The key itself is never returned."""
        app = app or {}
        raw = str(token or "")
        at = clean_token(raw)
        ig_id = re.sub(r"\D", "", str(ig_id or ""))
        probes = []
        out = {"probes": probes, "cleaned": len(raw) - len(at), "length": len(at), "usable": None,
                           "user_id": "", "username": "", "kind": "", "expires_at": None}
        if not at:
            out["summary"] = ["The Access token box is empty."]
            return out

        def run(label, host, path, **q):
            q["access_token"] = at
            st, _, j = http("GET", f"{host}/{IG_VER}/{path}?" + urllib.parse.urlencode(q))
            good = st == 200 and isinstance(j, dict) and "error" not in j
            probes.append({"label": label, "ok": good, "status": st, "error": None if good else _meta_err(j, at)})
            return good, (j if isinstance(j, dict) else {})

        ok_me, me = run("graph.facebook.com /me", self.F, "me", fields="id,name")
        ok_acc, acc = run("graph.facebook.com /me/accounts", self.F, "me/accounts",
                          fields="name,instagram_business_account{id,username}", limit="100")
        found = ""
        for p in (acc.get("data") or []) if ok_acc else []:
            ib = p.get("instagram_business_account") or {}
            if ib.get("id"):
                found = str(ib["id"]); break
        fb_ig = None
        for cand in [c for c in (ig_id, found) if c][:2]:
            good, j = run(f"graph.facebook.com /<Instagram account {cand}>", self.F, cand, fields="id,username")
            if good and j.get("id"):
                fb_ig = (str(j["id"]), j.get("username", "")); break
        ok_ig, igme = run("graph.instagram.com /me", self.G, "me", fields="user_id,username,account_type")
        dbg = self._debug(at, app)
        out["debug"] = dbg
        t = (dbg.get("type") or "").upper()
        if fb_ig:
            out.update(usable="fb", user_id=fb_ig[0], username=fb_ig[1])
        elif ok_ig and (igme.get("user_id") or igme.get("id")):
            out.update(usable="ig", user_id=str(igme.get("user_id") or igme.get("id")), username=igme.get("username", ""))
            if str(igme.get("account_type", "")).upper() not in ("", "BUSINESS", "MEDIA_CREATOR"):
                out["usable"] = None
                out["personal"] = True
        kind = {"USER": "Facebook user key", "SYSTEM_USER": "system-user key", "PAGE": "Facebook Page key",
                "APP": "app key"}.get(t, "")
        if not kind:
            kind = "Instagram key" if ok_ig else ("Facebook key" if ok_me else "unknown (Meta did not say)")
        out["kind"] = kind
        if dbg.get("asked") and dbg.get("is_valid") is not False:
            out["expires_at"] = dbg["expires_at"]
        out["summary"] = self._explain(out, ig_id, found, ok_me, me)
        return out

    def _explain(self, out, ig_id, found, ok_me, me):
        L = []
        if out["cleaned"]:
            L.append(f"Cleaned the paste: removed {out['cleaned']} extra characters (spaces, line breaks or quotes).")
        L.append(f"Key length: {out['length']} characters. Kind Meta reports: {out['kind']}.")
        for p in out["probes"]:
            if p["ok"]:
                L.append(f"{p['label']}: accepted.")
            else:
                e = p["error"] or {}
                L.append(f"{p['label']}: refused (code {e.get('code', '?')}"
                         + (f", subcode {e['subcode']}" if e.get("subcode") else "") + f"): {e.get('message') or p['status']}")
        d = out.get("debug") or {}
        if d.get("asked"):
            exp = d.get("expires_at")
            L.append("Meta's key check: valid " + ("yes" if d.get("is_valid") else "no")
                     + (", expires never" if exp == 0 else f", expires {time.strftime('%Y-%m-%d %H:%M', time.localtime(exp))}")
                     + (f", app {d['app_id']}" if d.get("app_id") else "")
                     + (f", permissions: {', '.join(d['scopes'])}" if d.get("scopes") else "")
                     + (f" (Meta says: code {d['error'].get('code', '?')}: {d['error'].get('message', '')})" if d.get("error") else "")
                     + ". (Only information: a key may be unable to inspect itself and still work.)")
        if out["usable"] == "fb":
            L.append(f"RESULT: works on graph.facebook.com (Unified login) for "
                     f"{'@' + out['username'] if out['username'] else 'Instagram account ' + out['user_id']}. Press Connect.")
        elif out["usable"] == "ig":
            L.append(f"RESULT: works on graph.instagram.com (Instagram key) for "
                     f"{'@' + out['username'] if out['username'] else 'account ' + out['user_id']}. Press Connect.")
        elif out.get("personal"):
            L.append("RESULT: the key works, but the Instagram account is a personal account. Switch it to "
                     "Business or Creator in the Instagram app.")
        else:
            codes = {(p["error"] or {}).get("code") for p in out["probes"] if not p["ok"]}
            if ok_me and not ig_id and not found:
                L.append("RESULT: graph.facebook.com knows this key"
                         + (f" ({me.get('name')})" if me.get("name") else "") + " but no Instagram account was found by "
                         "itself. Paste your Instagram account ID in its box and check again.")
            elif 190 in codes:
                L.append("RESULT: Meta refuses this key everywhere (code 190 = expired, cancelled or cut off). Copy it "
                         "again with the copy button on Meta's page, or press Generate token again.")
            elif codes & {10, 200, 3}:
                L.append("RESULT: the key is missing a permission. Add instagram_basic and instagram_content_publish "
                         "(and pages_show_list if offered), generate a new token, check again.")
            elif 100 in codes:
                L.append("RESULT: Meta could not reach that Instagram account with this key. Check the Instagram account "
                         "ID, and that the account is in the configuration's assets / has the Instagram Tester role.")
            else:
                L.append("RESULT: no host accepted this key. See the Meta messages above.")
        return L

    def _connect(self, at, app, need_fb=False):
        app = app or {}
        at = clean_token(at)
        d = self._debug(at, app)
        exp = d.get("expires_at") if d.get("asked") and d.get("is_valid") else None
        if exp and exp - now() < 3 * 86400 and app.get("app_id") and app.get("app_secret"):
            st, _, j = http("GET", f"{self.F}/{IG_VER}/oauth/access_token?" + urllib.parse.urlencode(
                {"grant_type": "fb_exchange_token", "client_id": app["app_id"], "client_secret": app["app_secret"],
                 "fb_exchange_token": at}))                      # short key -> 60-day key
            if st == 200 and (j or {}).get("access_token"):
                at = j["access_token"]
                exp = now() + int(j["expires_in"]) if j.get("expires_in") else None
        r = self.probe(at, app.get("ig_user_id", ""), app)
        if r["usable"] == "fb" or (r["usable"] == "ig" and not need_fb):
            if exp is None and r["expires_at"] is not None:
                exp = r["expires_at"]
            if r["usable"] == "ig" and not exp:
                exp = now() + 59 * 86400
            tok = {"api": r["usable"], "access_token": at, "user_id": r["user_id"], "got_at": now(), "expires_at": exp}
            return tok, (f"@{r['username']}" if r["username"] else "Instagram account"), r["user_id"]
        raise Fail("The key did not work. " + " ".join(r["summary"][-1:]) + " (Press 'Check my key' for details.)")

    def _fb_account(self, at, ig_id=""):
        """Still reaches the Instagram account? (ig user id, username)."""
        r = self.probe(at, ig_id)
        if r["usable"] == "fb":
            return r["user_id"], r["username"]
        raise Fail("Meta no longer accepts this key for the Instagram account. " + r["summary"][-1])

    # ---------------------------------------------------------------- older apps: Instagram login (graph.instagram.com)
    def _me(self, at):
        st, _, j = http("GET", f"{self.G}/{IG_VER}/me?" + urllib.parse.urlencode(
            {"fields": "user_id,username,account_type", "access_token": at}))
        if st != 200 or not isinstance(j, dict) or not (j.get("user_id") or j.get("id")):
            raise Fail(f"Instagram did not accept the key ({_err(j) or st}).")
        if str(j.get("account_type", "")).upper() not in ("", "BUSINESS", "MEDIA_CREATOR"):
            raise Fail("This Instagram account is a personal account. Switch it to a professional account (Business "
                       "or Creator) in the Instagram app first.")
        return j

    def _finish(self, tok):
        tok["api"] = "ig"
        me = self._me(tok["access_token"])
        tok["user_id"] = str(me.get("user_id") or me.get("id"))
        name = f"@{me['username']}" if me.get("username") else "Instagram account"
        return tok, name, tok["user_id"]

    # ---------------------------------------------------------------- connecting
    def exchange(self, app, code, verifier, redirect):
        if app.get("config_id"):
            st, _, j = http("GET", f"{self.F}/{IG_VER}/oauth/access_token?" + urllib.parse.urlencode(
                {"client_id": app["app_id"], "client_secret": app["app_secret"], "redirect_uri": redirect, "code": code}))
            if st != 200 or not isinstance(j, dict) or "access_token" not in j:
                raise Fail(f"Meta did not give a sign-in key ({_err(j) or st}).")
            return self._connect(j["access_token"], app, need_fb=True)
        st, _, j = http("POST", "https://api.instagram.com/oauth/access_token", {"client_id": app["app_id"],
                        "client_secret": app["app_secret"], "grant_type": "authorization_code", "redirect_uri": redirect,
                        "code": code})
        if isinstance(j, dict) and isinstance(j.get("data"), list) and j["data"]:
            j = j["data"][0]                                  # newer answer shape: {"data": [{...}]}
        if st != 200 or not isinstance(j, dict) or "access_token" not in j:
            raise Fail(f"Instagram did not give a sign-in key ({_err(j) or st}).")
        st, _, lj = http("GET", f"{self.G}/access_token?" + urllib.parse.urlencode(
            {"grant_type": "ig_exchange_token", "client_secret": app["app_secret"], "access_token": j["access_token"]}))
        if st != 200 or "access_token" not in (lj or {}):
            raise Fail(f"Instagram did not give a 60-day key ({_err(lj) or st}).")
        return self._finish({"access_token": lj["access_token"], "got_at": now(),
                             "expires_at": now() + int(lj.get("expires_in", 5184000))})

    def from_token(self, token, app=None):
        """A pasted key from the App Dashboard ('Generate access tokens'). EAA... = Unified login, IG... = older setup."""
        return self._connect(token, app)

    def access(self, acc):
        tok = secret_of(acc, "token") or {}
        if not tok.get("access_token"):
            raise Fail("No Instagram key saved. Connect the account again.")
        exp = tok.get("expires_at")
        if exp and exp < now():
            raise Fail("The Instagram key ran out. Generate a new token (or sign in again) and connect the account again.")
        if self.kind(tok) == "ig" and exp and exp - now() < 7 * 86400 and now() - tok.get("got_at", 0) > 86400:
            st, _, j = http("GET", f"{self.G}/refresh_access_token?" + urllib.parse.urlencode(
                {"grant_type": "ig_refresh_token", "access_token": tok["access_token"]}))
            if st == 200 and (j or {}).get("access_token"):
                tok.update(access_token=j["access_token"], got_at=now(),
                           expires_at=now() + int(j.get("expires_in", 5184000)))
                save_account(acc["platform"], acc["name"], acc["handle"], tok, aid=acc["id"])
        return tok

    def check(self, acc):
        """Test connection: the key still works and still reaches the Instagram account."""
        tok = self.access(acc)
        if self.kind(tok) == "ig":
            self._me(tok["access_token"])
        else:
            self._fb_account(tok["access_token"], tok.get("user_id", ""))

    # ---------------------------------------------------------------- posting a Reel (direct upload from this PC)
    POLL_EVERY, POLL_TIMES = 20, 15                           # Meta: check status about once a minute, <= 5 minutes

    def _fail(self, step, st, j, at, plain, retry=True):
        """Raise a Fail that carries Meta's FULL answer for this step (key blanked), and log it."""
        body = meta_body(st, j, at)
        log_meta_error(f"instagram {step}", body)
        ans = j.get("answer", j) if isinstance(j, dict) else j
        if isinstance(ans, dict) and (ans.get("debug_info") or {}).get("retriable") is False:
            retry = False
            plain += (" Meta marked this as not retriable, so the studio will not keep sending it. Other developers "
                      "report the same Meta answer since November 2026 (some see it only for clips over ~40 s).")
        e = Fail(f"{plain} Step: {step}. Meta's answer: {body}" + (" It will be tried again." if retry else ""))
        e.retry = retry
        raise e

    def upload(self, acc, file, meta, dry_run=False):
        """Reel upload (resumable protocol, Meta docs v27.0): 1 create container (media_type=REELS,
        upload_type=resumable) -> id + uri; 2 POST the bytes to the uri with headers Authorization: OAuth <key>,
        offset: 0, file_size: <bytes>; 3 wait for status_code FINISHED; 4 media_publish.
        dry_run=True stops after step 3 (nothing is published; the container expires by itself after 24 h)."""
        import igspec
        tok = self.access(acc)
        uid, at = tok.get("user_id"), tok["access_token"]
        kind = self.kind(tok)
        host = self.F if kind == "fb" else self.G
        tmp = store.DATA / "ig_upload_tmp"
        try:
            send, rep = igspec.prepare(file, tmp)            # same picture, moov at front, no edit list, AAC 48 kHz
        except igspec.SpecError as e:
            raise Fail(str(e))
        try:
            return self._upload_copy(send, rep, uid, at, kind, host, meta, dry_run)
        finally:
            try:
                Path(send).unlink()                           # our own temporary copy, never a clip file
            except OSError:
                pass

    def _upload_copy(self, send, rep, uid, at, kind, host, meta, dry_run):
        st, _, j = http("POST", f"{host}/{IG_VER}/{uid}/media",
                        {"media_type": "REELS", "upload_type": "resumable", "caption": meta["caption"][:2200], "access_token": at})
        cid, uri = (j or {}).get("id") if isinstance(j, dict) else None, (j or {}).get("uri") if isinstance(j, dict) else None
        if st != 200 or not cid:
            self._fail("1 create container", st, j, at, f"Instagram refused the upload ({_err(j) or st}).")
        if not uri:
            self._fail("1 create container", st, j, at, "Instagram did not give a direct-upload address for this login "
                       "type, so the video could not be sent from this PC. Nothing was posted.", retry=False)
        data = Path(send).read_bytes()
        st, hd, j = http("POST", uri, raw=data, timeout=900,
                         headers={"Authorization": f"OAuth {at}", "offset": "0", "file_size": str(len(data))})
        ok_body = isinstance(j, dict) and j.get("success") is not False and not j.get("debug_info") and not j.get("error")
        if st != 200 or not ok_body:
            plain = "The Instagram file upload did not finish."
            if kind == "ig":
                plain += (" Note: this account uses the older 'Instagram login' key (graph.instagram.com); Meta documents "
                          "direct file upload only for the Facebook Login setup (keys that start with EAA).")
            hint = {k: v for k, v in (hd or {}).items() if k.lower() in ("www-authenticate", "x-fb-trace-id",
                                                                        "x-fb-debug", "x-fb-request-id")}
            self._fail("2 upload file", st, {"answer": j, "headers": hint, "sent_bytes": len(data),
                                             "file": rep["after"]["info"]}, at, plain)
        status, j2 = "", None
        for _ in range(self.POLL_TIMES):                      # Instagram processes the video, then it can be published
            s2, _, j2 = http("GET", f"{host}/{IG_VER}/{cid}?" + urllib.parse.urlencode(
                {"fields": "status_code,status", "access_token": at}))
            status = (j2 or {}).get("status_code", "") if isinstance(j2, dict) else ""
            if status in ("FINISHED", "ERROR", "EXPIRED", "PUBLISHED") or s2 != 200:
                break
            time.sleep(self.POLL_EVERY)
        if status in ("ERROR", "EXPIRED") or not status:
            self._fail("3 processing", 200 if status else s2, j2, at, f"Instagram could not process the video ({status or 'no status'}).")
        if status not in ("FINISHED", "PUBLISHED"):
            self._fail("3 processing", 200, j2, at, "Instagram took too long to process the video.")
        if dry_run:
            return {"remote_id": "", "url": "", "container": cid, "status": status, "dry_run": True}
        st, _, j = http("POST", f"{host}/{IG_VER}/{uid}/media_publish", {"creation_id": cid, "access_token": at})
        if st != 200 or not isinstance(j, dict) or "id" not in j:
            self._fail("4 publish", st, j, at, f"Instagram did not publish the Reel ({_err(j) or st}).")
        return {"remote_id": j["id"], "url": ""}


def clean_token(s):
    """A pasted key without spaces, line breaks, quotes or a 'Bearer ' / 'access_token=' in front."""
    s = re.sub(r"\s+", "", str(s or ""))
    q = "\"'`\u201c\u201d\u2018\u2019<>"
    s = s.strip(q)
    for pre in ("authorization:", "bearer", "oauth", "access_token=", "token:", "token="):
        if s.lower().startswith(pre):
            s = s[len(pre):].strip(q)
    return s


def _meta_err(j, secret=""):
    """Meta's error code / subcode / message, with the key blanked out if Meta ever repeats it."""
    e = j.get("error") if isinstance(j, dict) else None
    if not isinstance(e, dict):
        e = {"message": str(e or _err(j) or "")}
    msg = str(e.get("message") or "")
    if secret and len(secret) > 8:
        msg = msg.replace(secret, "[key]")
    msg = re.sub(r"(EAA|IGA)[A-Za-z0-9_-]{20,}", "[key]", msg)[:300]
    if _blocked(msg):
        msg = BLOCKED_MSG
    return {"code": e.get("code"), "subcode": e.get("error_subcode") or e.get("subcode"), "type": e.get("type", ""),
            "message": msg}


def redact(text, secret=""):
    """Blank out any key: the saved one, Meta-looking keys, access_token=..., OAuth/Bearer ... ."""
    s = str(text or "")
    if secret and len(secret) > 8:
        s = s.replace(secret, "[key]")
    s = re.sub(r"(EAA|IGA|IGQ)[A-Za-z0-9_\-]{20,}", "[key]", s)
    s = re.sub(r"(access_token[\"']?\s*[=:]\s*[\"']?)[^&\s\"',}]+", r"\1[key]", s, flags=re.I)
    s = re.sub(r"\b(OAuth|Bearer)\s+[A-Za-z0-9_\-.|]{16,}", r"\1 [key]", s)
    return s


def meta_body(st, j, secret="", limit=1500):
    """Meta's whole answer as text ('HTTP 400: {...}'), key blanked, at most `limit` characters."""
    if isinstance(j, (dict, list)):
        txt = json.dumps(j, ensure_ascii=False, default=str)
    elif isinstance(j, bytes):
        txt = j[:4000].decode("utf-8", "replace")
    else:
        txt = str(j if j is not None else "")
    return redact(f"HTTP {st}: {txt.strip() or '(empty answer)'}", secret)[:limit]


def log_meta_error(step, body):
    """Keep every failed step in the data folder (social_errors.log; never in Git, *.log is ignored)."""
    try:
        with open(store.DATA / "social_errors.log", "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {step}: {redact(body)}\n")
    except OSError:
        pass


META_DEV_URL = "https://developers.facebook.com/"
BLOCKED_MSG = ("Meta needs you to confirm your developer account. Open " + META_DEV_URL + " , sign in with the "
               "account that owns the app and finish the steps Meta shows there, then try again. "
               "(Meta's own words: \"API access blocked\".)")


def _blocked(msg):
    """Meta's 'API access blocked' answer: the developer account must be confirmed first (owner override, 2026-11-26)."""
    return bool(re.search(r"api\s+access\s+(is\s+)?blocked", str(msg or ""), re.I))


def _err(j):
    if not isinstance(j, dict):
        return ""
    e = j.get("error")
    msg = (e.get("message") if isinstance(e, dict) else e) or j.get("message") or ""
    return BLOCKED_MSG if _blocked(msg) else msg


CONNECTORS = {c.platform: c() for c in (YouTubeConnector, TikTokConnector, InstagramConnector, TestConnector)}


# ---------------------------------------------------------------- connecting accounts
def start_connect(platform, app_text, port):
    con = CONNECTORS.get(platform)
    redirect = redirect_for(platform, port)
    if not con:
        raise store.Bad("Unknown platform.")
    if platform == "test":
        aid = save_account("test", f"Test account {len([a for a in accounts() if a['platform'] == 'test']) + 1}", "test", {"fake": True})
        return {"done": True, "account_id": aid}
    try:
        app = json.loads(app_text or "")
    except ValueError:
        raise store.Bad("That does not look like the developer key file (JSON). Choose the downloaded file or paste its text.")
    if not isinstance(app, dict):
        raise store.Bad("The developer key is missing a field. Follow the steps again.")
    app = {k: (v.strip() if isinstance(v, str) else v) for k, v in app.items() if v not in ("", None)}
    if platform == "instagram" and app.get("access_token"):
        try:                                      # key from 'Generate access tokens': no sign-in page needed
            tok, name, handle = con.from_token(app["access_token"], app)
        except Fail as e:
            raise store.Bad(str(e))
        keep = {k: v for k, v in app.items() if k != "access_token"}
        old = _rows("SELECT * FROM social_accounts WHERE platform=? AND handle=?", (platform, handle))
        return {"done": True, "account_id": save_account(platform, name, handle, tok, keep or None,
                                                         aid=old[0]["id"] if old else None)}
    missing = [label for k, label in con.fields if k != "access_token" and k not in con.optional and not app.get(k)]
    if platform == "instagram" and missing:
        raise store.Bad("Paste the Access token (easiest), or fill in App ID and App secret to sign in.")
    if con.fields and missing:
        raise store.Bad("Please fill in: " + ", ".join(missing) + ".")
    state, verifier = f"cs{int(port)}-{secrets.token_urlsafe(24)}", secrets.token_urlsafe(48)
    try:
        url = con.auth_url(app, state, verifier, redirect)
    except (KeyError, TypeError):
        raise store.Bad("The developer key is missing a field. Follow the steps again and download/paste the key.")
    with store.connect() as c:
        c.execute("INSERT INTO social_oauth VALUES (?,?,?,?,?)", (state, platform, verifier, protect(json.dumps(app)), now()))
    return {"done": False, "url": url}


def finish_connect(state, code, port):
    code = (code or "").split("#")[0].strip()        # Instagram adds "#_" to the address: not part of the code
    if not code:
        raise store.Bad("The sign-in did not return a code. Start 'Connect' again.")
    r = _rows("SELECT * FROM social_oauth WHERE state=? AND created>?", (state, now() - 900))
    if not r:
        raise store.Bad("This sign-in link is old or unknown. Start 'Connect' again.")
    r = r[0]
    with store.connect() as c:
        c.execute("DELETE FROM social_oauth WHERE state=?", (state,))
    app = json.loads(unprotect(r["app"]))
    try:
        tok, name, handle = CONNECTORS[r["platform"]].exchange(app, code, r["verifier"], redirect_for(r["platform"], port))
    except Fail as e:
        raise store.Bad(str(e))
    old = [a for a in _rows("SELECT * FROM social_accounts WHERE platform=? AND handle=?", (r["platform"], handle))]
    return save_account(r["platform"], name, handle, tok, app, aid=old[0]["id"] if old else None)


def parse_pasted(url):
    """The address pasted from the HTTPS return page (if the browser did not jump back by itself): {state, code, error}."""
    q = urllib.parse.parse_qs(urllib.parse.urlsplit((url or "").strip()).query)
    g = {k: (v[0] if v else "") for k, v in q.items()}
    if not g.get("state"):
        raise store.Bad("That address has no sign-in in it. Copy the whole address from the sign-in page.")
    return g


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
        elif a["platform"] == "instagram":
            CONNECTORS["instagram"].check(a)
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
    # 2026-11-26: the key is "hashtags_ig" (it was looked up as "ig_hashtags", so Instagram got the YouTube tags + #Shorts)
    tags = (t.get("hashtags_ig") if platform == "instagram" else t.get("hashtags")) or t.get("hashtags") or ""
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


def text_gate(m, platform):
    """Last check before a text is used (2026-11-26, owner rule: every title, caption and hashtag set must pass).
    Cleans invisible characters and typography (your words are not swapped), then checks; raises Bad with the
    reasons when it still fails, so nothing that fails is planned or posted."""
    if platform == "test":
        return m
    import textcheck
    m = dict(m)
    m["caption"] = textcheck.humanize(m.get("caption") or "", lexical=False)[0]
    m["title"] = textcheck.humanize(m.get("title") or "", multiline=False, lexical=False)[0]
    tags = [t for t in (m.get("hashtags") or "").split() if t.startswith("#")]
    probs = []
    body = textcheck.check_body(m["caption"], "instagram" if platform == "instagram" else "youtube")
    probs += body["problems"]
    tg = textcheck.check_tags(tags, "instagram" if platform == "instagram" else "youtube") if tags else {"problems": []}
    probs += tg["problems"]
    if platform == "youtube" and m["title"]:
        probs += textcheck.check_title(m["title"])["problems"]
    if probs:
        e = store.Bad("The post text did not pass the text check: " + "; ".join(probs[:4]) +
                      ". Change the text (Social hub > the post > Edit) and try again.")
        e.retry = False                               # the same text fails again: no automatic retries
        raise e
    return m


def schedule(root_id, aid, when, source="manual", meta=None):
    c, a = store.clip(root_id), account(aid)
    if not c or not a:
        raise store.Bad("That clip or account is gone.")
    root = store.family_root(c) or c
    if already_posted(root["id"], aid):
        raise store.Bad(f"This moment is already posted to {a['name']}. A moment is never posted twice to the same account.")
    if _rows("SELECT 1 FROM social_posts WHERE root_id=? AND account_id=? AND status='scheduled'", (root["id"], aid)):
        raise store.Bad(f"This moment is already planned for {a['name']}.")
    m = text_gate(variant(meta or meta_for(root, a["platform"]), a["platform"], (meta or {}).get("tagset", "")), a["platform"])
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
    if not post.get("texts_custom") and a["platform"] != "test":   # planned earlier: post the newest checked texts
        try:
            m = variant(meta_for(store.family_root(c) or c, a["platform"]), a["platform"])
            if (m["title"], m["caption"], m["hashtags"]) != (post["title"] or "", post["caption"] or "", post["hashtags"] or ""):
                update_post(post["id"], title=m["title"], caption=m["caption"], hashtags=m["hashtags"])
                post.update(title=m["title"], caption=m["caption"], hashtags=m["hashtags"])
        except Exception as e:
            print(f"[social] post texts not refreshed: {e}")
    update_post(post["id"], status="posting", error="")
    worker.step(jid, f"Posting to {a['name']} ({PLATFORMS.get(a['platform'])})...")
    try:
        g = text_gate({"title": post["title"] or "", "caption": post["caption"] or "", "hashtags": post["hashtags"] or ""}, a["platform"])
        res = CONNECTORS[a["platform"]].upload(a, file, {"title": g["title"], "caption": g["caption"]})
    except (Fail, store.Bad, OSError) as e:
        tries = (post["tries"] or 0) + 1
        nxt = now() + min(6 * 3600, 600 * 2 ** (tries - 1)) if tries < MAX_TRIES else None
        if getattr(e, "retry", True) is False:            # Meta said "retriable": false: the same upload fails again
            nxt = None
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
