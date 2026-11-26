"""AI Clipping Studio: local GUI around chat-clips-safe.mjs.

Start:  .venv\\Scripts\\python.exe studio\\app.py            (desktop window, falls back to browser)
        .venv\\Scripts\\python.exe studio\\app.py --browser  (always use the browser)
"""
import atexit
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

# Low memory (8 GB laptops): numpy's math library reserves memory for one helper thread per CPU core as soon as it
# loads (measured: +380 MB committed on a 12-thread PC, +10 MB with 1 thread). The studio only does small element-wise
# numpy work, so 1 thread gives exactly the same results. Must be set before anything imports numpy.
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

sys.path.insert(0, str(Path(__file__).resolve().parent))
# Automatic update (2026-11-19): BEFORE anything else loads, install a new version if GitHub has one, then run the
# NEW code in a child process (this small parent only waits). Off with Settings > Updates or CLIPSTUDIO_NO_AUTO_UPDATE.
if __name__ == "__main__" and not os.environ.get("CLIPSTUDIO_UPDATED"):
    import updater  # noqa: E402
    if updater.auto_update(int(os.environ.get("CLIPSTUDIO_PORT", "8765"))):
        os.environ["CLIPSTUDIO_UPDATED"] = "1"
        sys.exit(subprocess.call([sys.executable, *sys.argv]))
import psutil  # noqa: E402  (loaded after the update check, so the small waiting parent stays small)
from flask import Flask, abort, jsonify, request, send_file, session  # noqa: E402
from werkzeug.security import check_password_hash, generate_password_hash  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

import autovod  # noqa: E402
import oldcontent  # noqa: E402
import backfill  # noqa: E402
import captions  # noqa: E402
import cardthumbs  # noqa: E402
import channels  # noqa: E402
import hooks_v2  # noqa: E402
import facecam  # noqa: E402
import facecam_auto  # noqa: E402
import jobs   # noqa: E402
import layout  # noqa: E402
import live as livemode  # noqa: E402
import publish  # noqa: E402
import recovery  # noqa: E402
import smartlen  # noqa: E402
import postpack  # noqa: E402
import postworthy  # noqa: E402
import hooklib  # noqa: E402
import approved  # noqa: E402
import layoutprof  # noqa: E402
import loadgate  # noqa: E402
import sources  # noqa: E402
import hwprofile  # noqa: E402
import store  # noqa: E402

HOST = "127.0.0.1"
PORT = int(os.environ.get("CLIPSTUDIO_PORT", "8765"))
APP_ID = "ai-clipping-studio"

store.init()
store.roman_default_v1()       # Hindi / Telugu captions in English letters by default (once)
channels.init_db()
try:
    import hooks_v4
    hooks_v4.ready()                               # adds your hook list 2026 once; old hooks switched off, not deleted
except Exception as _e:
    print(f"[hooks] hook list 2026 not added: {_e}")
app = Flask(__name__, static_folder="static", static_url_path="/static")
key_file = store.DATA / "secret.key"
if not key_file.exists():
    key_file.write_bytes(secrets.token_bytes(32))
app.secret_key = key_file.read_bytes()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                  MAX_CONTENT_LENGTH=64 * 1024)

worker = jobs.Worker()
live = jobs.LiveChecker()


@atexit.register
def stop_running_tool():
    """If the app closes mid-job, stop the downloader/ffmpeg too instead of leaving them running."""
    for pr in worker.all_procs():
        jobs.kill_tree(pr.pid)
    avod.stop_tool()
    livemgr.stop_all()

failed_logins = {"count": 0, "until": 0.0}
cpu_now = {"value": None}


def cpu_sampler():
    """psutil keeps CPU state per thread, and every web request is a new thread, so sample in one place."""
    while True:
        cpu_now["value"] = psutil.cpu_percent(interval=2)
        try:
            hwprofile.note_cpu(cpu_now["value"])
        except Exception:
            pass


threading.Thread(target=cpu_sampler, daemon=True, name="cpu").start()
livemgr = livemode.LiveManager(worker, cpu_now)
worker.extra["facecam_frame"] = facecam.frame_job
worker.extra["facecam_auto"] = facecam_auto.auto_job
worker.extra["facecam_check"] = facecam_auto.check_job
worker.extra["caption"] = captions.caption_job
import exporter  # noqa: E402
worker.extra["export"] = exporter.export_job
import social  # noqa: E402
social.init_db()
social._post_cols()
worker.extra["social_post"] = social.post_job
social_sched = social.Scheduler(worker)
worker.extra["channel_remake"] = channels.remake_job
import viral  # noqa: E402
worker.extra["upload_copy"] = viral.upload_copy_job
worker.extra["channel_sort"] = channels.sort_all_job
worker.extra["recut"] = smartlen.recut_job
import editsave  # noqa: E402
worker.extra["edit_save"] = editsave.save_job
import editpreview  # noqa: E402
worker.extra["edit_nohook"] = editpreview.nohook_job   # editor: first seconds without the old hook (small job)
worker.extra["postpack"] = postpack.postpack_job
worker.extra["layout_detect"] = layoutprof.detect_job
worker.extra["layout_check"] = layoutprof.check_job
worker.extra["clip_video"] = sources.video_job
worker.after_clip.append(channels.on_new_clip)        # 0) channel suggestion (clear cases only)
worker.after_clip.append(publish.on_new_clip)         # 1) title + clean file name (in the channel's style)
worker.after_clip.append(hooks_v2.after_clip)         # 1b) 3 grounded hook options + first-frame check
worker.after_clip.append(captions.auto_after_clip)    # 2) automatic captions for every new clip
worker.after_clip.append(postpack.after_clip)         # 3) post pack: 3 thumbnails + texts (low priority)
worker.extra["pw_score"] = postworthy.rescore_job
worker.after_clip.append(postworthy.after_clip)       # 4) post-worthy score (again after captions)
if not store.get_setting("pw_scored_v1", False) and not store.open_jobs("pw_score"):
    worker.submit("pw_score", "Post-worthy score for all existing clips (one time)", {"all": True}, prio=jobs.LOW)
avod = autovod.AutoVod(worker, livemgr, cpu_now)
worker.extra["old_prep"] = oldcontent.prep_job       # Clip old content: read a VOD's chat / a video's sound
worker.extra["old_cut"] = oldcontent.cut_job         # Clip old content: score one moment, clip it if >= 70
oldc = oldcontent.OldContent(worker)
bfill = backfill.Backfill(worker, cpu_now)


def ok(**data):
    return jsonify({"ok": True, **data})


def bad(msg, code=400):
    return jsonify({"ok": False, "error": msg}), code


@app.errorhandler(store.Bad)
def on_bad(e):
    return bad(str(e))


# ---------------- security ----------------
OPEN_PATHS = {"/", "/api/state", "/api/setup", "/api/login", "/api/ping", "/favicon.ico", "/sw.js", "/manifest.webmanifest",
              "/api/social/oauth/callback"}   # the callback is protected by its one-time random state code


@app.before_request
def guard():
    import remote
    if not remote.allowed_host(request.host, PORT):
        abort(403)                                  # blocks DNS-rebinding tricks (IP / localhost / *.ts.net only)
    if not remote.allowed_client(request.remote_addr):
        abort(403)                                  # phone access only from the home network / Tailscale, when ON
    if request.path.startswith("/static/") or request.path in OPEN_PATHS:
        if request.method == "POST" and request.path != "/api/setup" and request.path != "/api/login":
            abort(405)
        if request.method == "POST":
            check_same_origin()
        return None
    if not session.get("user"):
        return bad("Please log in.", 401)
    if request.method not in ("GET", "HEAD"):
        check_same_origin()
        if request.headers.get("X-CSRF") != session.get("csrf"):
            return bad("Security check failed. Reload the page.", 403)
    return None


def check_same_origin():
    origin = request.headers.get("Origin")
    if origin and origin != f"http://{request.host}" and origin not in (f"http://{HOST}:{PORT}", f"http://localhost:{PORT}"):
        abort(403)


CHANGE_PREFIXES = ("/api/clips", "/api/review", "/api/social", "/api/channels", "/api/jobs", "/api/favs", "/api/posting")
CHANGE_SKIP = ("/edits/preview", "/edits/texts", "/api/social/instagram/check", "/api/social/oauth", "/api/social/connect")


@app.after_request
def headers(resp):
    if (request.method in ("POST", "PUT", "DELETE") and resp.status_code < 400 and request.path.startswith(CHANGE_PREFIXES)
            and not any(x in request.path for x in CHANGE_SKIP)):
        store.bump_rev()                       # the Library refreshes the changed cards (no reload needed)
        m = re.match(r"^/api/clips/(\d+)/", request.path)
        if m:                                  # planned posts of that moment get its new title / caption
            try:
                c = store.clip(int(m.group(1)))
                if c:
                    social.refresh_planned((store.family_root(c) or c)["id"])
            except Exception as e:
                print(f"[sync] planned posts not refreshed: {e}")
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Content-Security-Policy"] = ("default-src 'self'; media-src 'self'; img-src 'self' data:; "
                                               "style-src 'self'; script-src 'self'; frame-ancestors 'none'")
    resp.headers["Cache-Control"] = "no-store" if request.path.startswith("/api/") else resp.headers.get(
        "Cache-Control", "no-cache")
    return resp


def body():
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        raise store.Bad("Bad request.")
    return d


# ---------------- pages + login ----------------
@app.get("/")
def index():
    return send_file(Path(app.static_folder) / "index.html")


@app.get("/favicon.ico")
def favicon():
    return "", 204


@app.get("/api/ping")
def ping():
    return ok(app=APP_ID)


@app.get("/api/state")
def state():
    return ok(setup=store.get_setting("pw_hash") is None, logged_in=bool(session.get("user")),
              csrf=session.get("csrf") if session.get("user") else None)


def check_new_password(pw, pw2):
    if not isinstance(pw, str) or len(pw) < 8:
        raise store.Bad("Password must be at least 8 characters.")
    if len(pw) > 200:
        raise store.Bad("Password is too long.")
    if pw != pw2:
        raise store.Bad("The two passwords do not match.")


def start_session():
    session.clear()
    session["user"] = "owner"
    session["csrf"] = secrets.token_urlsafe(24)


@app.post("/api/setup")
def setup():
    if store.get_setting("pw_hash") is not None:
        return bad("A password is already set.", 403)
    d = body()
    check_new_password(d.get("password"), d.get("confirm"))
    store.set_setting("pw_hash", generate_password_hash(d["password"]))
    start_session()
    return ok(csrf=session["csrf"])


@app.post("/api/login")
def login():
    import remote
    ip = request.remote_addr or "?"
    wait = remote.login_blocked(ip)
    if wait:
        return bad(f"Too many wrong tries from this device. Wait {wait + 1} seconds.", 429)
    d = body()
    h = store.get_setting("pw_hash")
    if not h or not isinstance(d.get("password"), str) or not check_password_hash(h, d["password"]):
        remote.login_failed(ip)
        time.sleep(0.5)
        return bad("Wrong password.", 401)
    remote.login_ok(ip)
    start_session()
    return ok(csrf=session["csrf"])


@app.post("/api/logout")
def logout():
    session.clear()
    return ok()


@app.post("/api/password")
def change_password():
    d = body()
    if not check_password_hash(store.get_setting("pw_hash"), str(d.get("old", ""))):
        return bad("Your current password is wrong.")
    check_new_password(d.get("password"), d.get("confirm"))
    store.set_setting("pw_hash", generate_password_hash(d["password"]))
    return ok()


# ---------------- streamers ----------------
@app.get("/api/streamers")
def get_streamers():
    out = []
    for s in store.all_streamers():
        n, tw = s["username"], s.get("platform", "twitch") == "twitch"
        st = live.get(n) if n and tw else None
        fc = store.facecam(n) if n else None
        out.append({**s, "live": st, "facecam": bool(fc), "facecam_flag": (fc or {}).get("flag"),
                    "facecam_source": (fc or {}).get("source"),
                    "facecam_auto": store.facecam_auto(n) if n else None,
                    "recording_now": bool(n and n in livemgr.active()),
                    "has_recording": bool(n and tw and facecam_auto.recordings_of(n, 1))})
    return ok(streamers=out, checking=live.running, min_age=live.MIN_AGE, languages=store.CAPTION_LANGS,
              caption_models=captions.available_languages(), platforms=store.PLATFORMS,
              content_types=store.CONTENT_TYPES, caption_outputs=store.CAPTION_OUTPUTS,
              quality_caps=store.QUALITY_CAPS,
              layout_choices={"": "Auto (from each clip's signals)", **postworthy.LAYOUTS},
              caption_model_choices={k: v + ("" if not k or captions.model_path(k).exists() else " (not downloaded)")
                                     for k, v in store.CAPTION_MODEL_CHOICES.items()},
              channels=[{"id": c["id"], "name": c["name"]} for c in channels.all_channels()],
              removed=[{"username": r["username"], "removed": r["removed"]} for r in store.removed_streamers(10)])


def streamer_fields(d, slot=None):
    """Check every field of the Add / Edit form. Returns (username, fields)."""
    platform = str(d.get("platform") or "twitch")
    if platform not in store.PLATFORMS:
        raise store.Bad("Choose Twitch or YouTube.")
    display = " ".join(str(d.get("display_name", "")).split())
    if len(display) > 60:
        raise store.Bad("The display name is too long (60 characters max).")
    raw = str(d.get("input", "")).strip()
    if not raw:
        raise store.Bad("Please type a username or link.")
    if platform == "twitch":
        if "youtube.com" in raw.lower() or "youtu.be" in raw.lower():
            raise store.Bad("That is a YouTube link. Choose platform YouTube.")
        name, source = store.parse_username(raw), ""
        source = f"https://www.twitch.tv/{name}"
    else:
        name, source, _kind = store.parse_youtube(raw, display)
    note = str(d.get("note", ""))
    if len(note) > 500:
        raise store.Bad("The note is too long (500 characters max).")
    lang = str(d.get("language") or "en")
    if lang not in store.CAPTION_LANGS:
        raise store.Bad("Unknown speech language.")
    ctype = str(d.get("content_type") or "gaming")
    if ctype not in store.CONTENT_TYPES:
        raise store.Bad("Unknown content type.")
    ch = d.get("default_channel")
    if ch in ("", None, "none"):
        ch = None
    else:
        try:
            ch = int(ch)
        except (TypeError, ValueError):
            raise store.Bad("Unknown default channel.")
        if not channels.channel(ch):
            raise store.Bad("Unknown default channel.")
    cout = str(d.get("caption_output") or "roman")
    if cout not in store.CAPTION_OUTPUTS:
        raise store.Bad("Unknown caption output.")
    cmodel = str(d.get("caption_model") or "")
    if cmodel not in store.CAPTION_MODEL_CHOICES:
        raise store.Bad("Unknown speech model.")
    clash = store.streamer_by_name(name)
    if clash and clash["slot"] != slot:
        raise store.Bad(f"{clash.get('display_name') or name} is already on the list"
                        f"{' (archived)' if clash.get('archived') else ''}.")
    return name, {"permission": bool(d.get("permission")), "note": note, "language": lang, "platform": platform,
                  "display_name": display, "content_type": ctype, "default_channel": ch, "source": source,
                  "caption_output": cout, "caption_model": cmodel,
                  "quality_cap": str(d.get("quality_cap") or "") if str(d.get("quality_cap") or "") in store.QUALITY_CAPS else "",
                  "layout_default": str(d.get("layout_default") or "") if str(d.get("layout_default") or "") in postworthy.LAYOUTS else ""}


@app.post("/api/streamers")
def add_streamer():
    name, f = streamer_fields(body())
    slot = store.add_streamer(name, f.pop("permission"), f.pop("note"), f.pop("language"), **f)
    store.log_recovery("job", f"Streamer added: {name} ({store.PLATFORMS[f['platform']]}).", name)
    return ok(streamer=store.streamer(slot))


@app.put("/api/streamers/<int:slot>")
def put_streamer(slot):
    old = store.streamer(slot)
    if not old:
        return bad("This streamer is not on the list any more. Reload the page.", 404)
    name, f = streamer_fields(body(), slot)
    if old["username"] != name and old["username"] in livemgr.active():
        raise store.Bad(f"Stop the recording of {old['username']} (Live page) before changing the name.")
    store.save_streamer(slot, name, f.pop("permission") and bool(name), f.pop("note"), f.pop("language"), **f)
    return ok(streamer=store.streamer(slot))


def _stop_if_running(name):
    """Stop this streamer's live recording first (the recording so far is kept). Returns a note or ''."""
    try:
        livemgr.manual_stop.add(name)                 # Auto mode must not start it again
        if name in livemgr.active():
            livemgr.stop(name)
            return f"Recording of {name} stopped (the recording so far is kept)."
    except store.Bad:
        pass
    return ""


@app.post("/api/streamers/<int:slot>/archive")
def archive_streamer(slot):
    s = store.streamer(slot)
    if not s:
        return bad("This streamer is not on the list any more. Reload the page.", 404)
    on = bool(body().get("on", True))
    note = _stop_if_running(s["username"]) if on and s["username"] else ""
    if not on:
        livemgr.manual_stop.discard(s["username"])
    store.set_archived(slot, on)
    store.log_recovery("job", f"Streamer {'archived' if on else 'brought back'}: {s['username']}. {note}".strip(),
                       s["username"])
    return ok(note=note)


@app.delete("/api/streamers/<int:slot>")
def remove_streamer(slot):
    s = store.streamer(slot)
    if not s:
        return bad("This streamer is not on the list any more. Reload the page.", 404)
    note = _stop_if_running(s["username"]) if s["username"] else ""
    store.remove_streamer(slot)
    livemgr.manual_stop.discard(s["username"])
    n = sum(1 for c in store.clips() if c.get("streamer") == s["username"])
    store.log_recovery("job", f"Streamer removed: {s['username']}. {note} Their {n} clip(s) and recordings are kept; "
                       "the row (with the permission note) is saved in streamers_removed.", s["username"])
    return ok(note=note, clips_kept=n)


@app.post("/api/streamers/check")
def check_live():
    started = live.request()
    return ok(started=started)


# ---------------- clip a VOD ----------------
def streamer_for(slot):
    try:
        s = store.streamer(int(slot))
    except (TypeError, ValueError):
        s = None
    if not s or not s["username"]:
        raise store.Bad("Please choose a streamer.")
    if s.get("archived"):
        raise store.Bad(f"{s['username']} is archived. Bring them back on the Streamers page first.")
    if not s["permission"]:
        raise store.Bad(f"Permission for {s['username']} is not confirmed. Tick the box on the Streamers page.")
    return s["username"]


@app.get("/api/defaults")
def defaults():
    return ok(settings=store.clip_defaults())


@app.post("/api/find")
def find():
    d = body()
    name = streamer_for(d.get("slot"))
    vod = store.parse_vod(d.get("vod"))
    s = store.parse_clip_settings(d.get("settings") or {})
    jid = worker.submit("find", f"Find moments: {name} VOD {vod}",
                        {"streamer": name, "vod": vod, "settings": s, "confirm": bool(d.get("confirm"))})
    return ok(job_id=jid)


def session_or_bad(sid):
    try:
        ses = store.session(int(sid))
    except (TypeError, ValueError):
        ses = None
    if not ses:
        raise store.Bad("That search result was not found.")
    if not store.has_permission(ses["streamer"]):
        raise store.Bad(f"Permission for {ses['streamer']} is not confirmed. Tick the box on the Streamers page.")
    return ses


@app.post("/api/cut_top")
def cut_top():
    d = body()
    ses = session_or_bad(d.get("session_id"))
    s = store.parse_clip_settings(d.get("settings") or {}, need_hook=True)
    jid = worker.submit("cut_top", f"Cut top {s['top']}: {ses['streamer']} VOD {ses['vod']}",
                        {"session_id": ses["id"], "settings": s})
    return ok(job_id=jid)


@app.post("/api/cut_one")
def cut_one():
    d = body()
    ses = session_or_bad(d.get("session_id"))
    s = store.parse_clip_settings(d.get("settings") or {}, need_hook=True)
    try:
        t = float(d.get("t"))
    except (TypeError, ValueError):
        raise store.Bad("Unknown moment.")
    if not any(m["t"] == t for m in ses["moments"] or []):
        raise store.Bad("That moment is not in this search result.")
    jid = worker.submit("cut_one", f"Cut clip at {jobs.hms(t)}: {ses['streamer']} VOD {ses['vod']}",
                        {"session_id": ses["id"], "t": t, "settings": s})
    return ok(job_id=jid)


@app.get("/api/sessions")
def sessions():
    out = [{k: v for k, v in s.items() if k not in ("chat",)} for s in store.recent_sessions()]
    return ok(sessions=out)


@app.get("/api/jobs")
def get_jobs():
    js = store.recent_jobs(15)
    for j in js:
        j.pop("params", None)
    return ok(jobs=js, current=worker.current, waiting=worker.queued_count(), lanes=worker.lane_counts(),
              rev=store.change_rev())


@app.post("/api/jobs/<int:jid>/cancel")
def cancel_job(jid):
    if not worker.cancel(jid):
        return bad("This job is not running or waiting.")
    return ok()


# ---------------- library ----------------
def clip_or_404(cid):
    c = store.clip(cid)
    if not c:
        abort(404)
    p = Path(c["path"])
    if p.suffix.lower() != ".mp4" or not store.inside(p, c["root"]):
        abort(403)
    return c, p


@app.get("/api/clips")
def get_clips():
    out = []
    pending = {j["params"].get("clip_id"): j["status"] for j in store.open_jobs("caption")}
    edit_jobs = {}                                       # editor Save in progress: a ring on the card
    for j in sorted(store.open_jobs("edit_save"), key=lambda j: j["status"] != "running"):
        edit_jobs.setdefault(j["params"].get("clip_id"), {"id": j["id"], "status": j["status"],
                                                          "progress": j.get("progress") or ""})
    allc = store.clips()
    have_cap = {c["parent_id"] for c in allc if c.get("variant") == "captions" and Path(c["path"]).exists()}
    chmap = {x["id"]: x for x in channels.all_channels()}
    for c in allc:
        p = Path(c["path"])
        info = p.with_suffix(".info.json")
        meta = {}
        if info.exists():
            try:
                meta = json.loads(info.read_text("utf-8"))
            except ValueError:
                meta = {}
        item = {**c, "name": p.name, "folder": p.parent.name, "exists": p.exists(),
                "vod_title": meta.get("vod_title"), "vod_link": meta.get("vod_link"),
                "hook": (meta.get("settings") or {}).get("hook", ""), "made_by": meta.get("made_by"),
                "layout": (meta.get("layout") or {}).get("used") or "centre",
                "captions": meta.get("captions") if c.get("variant") == "captions" else None,
                "layout_note": (meta.get("layout") or {}).get("note", ""),
                "caption_job": pending.get(c["id"]), "has_captioned_copy": c["id"] in have_cap,
                "original_file_name": meta.get("original_file_name"),
                "channel_name": (chmap.get(c.get("channel")) or {}).get("name") if c.get("channel") else None,
                "channel_hint": channels.hint_of(c),
                "hook_options_v2": meta.get("hook_options_v2") or [], "hook_check": meta.get("hook_check"),
                "hook_now": ((meta.get("layout") or {}).get("hook_on_screen") or {}).get("text") or
                            meta.get("hook_used") or (meta.get("settings") or {}).get("hook", ""),
                "look": (meta.get("layout") or {}).get("look") or ("classic" if meta.get("layout") else None),
                "upload_copy": meta.get("upload_copy"),
                "hook_extras": (meta.get("layout") or {}).get("hook_extras"),
                "hook_placement": ((meta.get("layout") or {}).get("hook_on_screen") or {}).get("placement"),
                "hook_source": meta.get("hook_source"),
                "pw": {k: (meta.get("post_worthy") or {}).get(k) for k in
                       ("score", "label", "weak", "rejected", "signals_on", "signals", "reasons", "best_line",
                        "comment_prompt", "layout_pick", "length", "at")} if meta.get("post_worthy") else None,
                "layout_pick": (meta.get("layout") or {}).get("layout_pick"),
                "layout_keeps": (meta.get("layout") or {}).get("keeps_clear"),
                "display": meta.get("streamer_display_name") or c["streamer"],
                "smart_length": {k: (meta.get("smart_length") or {}).get(k) for k in
                                 ("mode", "reason", "length", "notes", "trimmed_to_max", "speech")}
                                if meta.get("smart_length") else None}
        if c.get("kind") == "live":
            item.update(vod_title=meta.get("stream_title"), vod_link=meta.get("source_stream_link"),
                        hook=meta.get("hook_used", ""), hook_options=meta.get("hook_options") or [],
                        event=meta.get("event"), game=meta.get("game"), note=meta.get("note"),
                        event_time=meta.get("event_time_local"))
        item["source_link"] = item.get("vod_link") or (f"https://www.twitch.tv/{c['streamer']}" if c["streamer"] else "")
        out.append(item)
    # ONE card per moment (2026-11-19): all versions of a moment (raw, captioned, viral, hook/layout versions,
    # re-renders) are grouped; the card shows the best one, the same pick as postpack.best_file / queue.csv:
    # newest captioned copy (the final one) > newest version without captions > the original.
    # The others are listed on the card under "Other versions". Nothing is deleted or moved; display only.
    by_id = {x["id"]: x for x in out}

    def fam_root(i):
        seen = set()
        while by_id[i].get("parent_id") in by_id and i not in seen:
            seen.add(i)
            i = by_id[i]["parent_id"]
        return i
    fams = {}
    for x in out:
        fams.setdefault(fam_root(x["id"]), []).append(x)
    for rid, members in fams.items():
        alive = [m for m in members if m["exists"] and not editsave.is_removed(m)]   # replaced by an editor Save
        caps = [m for m in alive if m.get("variant") == "captions"]
        best = max(caps, key=lambda m: m["id"]) if caps else (max(alive, key=lambda m: m["id"]) if alive else by_id[rid])
        rep = by_id[best["parent_id"]] if best.get("variant") == "captions" and best.get("parent_id") in by_id else best
        if best is not rep:                             # captioned copy shown ON its version's card
            rep["cap"] = {"id": best["id"], "name": best["name"], "captions": best["captions"], "size": best["size"],
                          "review": best.get("review"), "duration": best.get("duration")}
        others = []
        for m in sorted(members, key=lambda m: -m["id"]):
            if m is not rep and m is not best:
                m["merged_into"] = rep["id"]
                others.append({"id": m["id"], "name": m["name"], "variant": m.get("variant") or "",
                               "previous": editsave.is_removed(m),
                               "look": m.get("look"), "exists": m["exists"], "size": m.get("size"),
                               "duration": m.get("duration")})
            uc = m.get("upload_copy") or {}
            if uc.get("file"):                          # upload copies are files, never their own card
                others.append({"id": None, "name": uc["file"], "variant": "upload", "of": m["id"],
                               "exists": (Path(m["path"]).parent / (uc.get("folder") or "Upload copies") / uc["file"]).exists()})
        if best is not rep:
            best["merged_into"] = rep["id"]
        rep["other_versions"] = others
        ej = edit_jobs.get(rid)
        if ej:
            rep["edit_job"] = ej
        rep["family_ids"] = [m["id"] for m in members]
        rep["approved_post"] = 1 if any(m.get("approved_post") for m in members) else 0
    # "Posted to ..." from Approved to post\posted_log.csv (your file): shown on every card of the same moment
    pmap = approved.posted_map()
    if pmap:
        parent = {x["id"]: x.get("parent_id") for x in out}

        def root_of(i):
            seen = set()
            while parent.get(i) and i not in seen and parent[i] in parent:
                seen.add(i)
                i = parent[i]
            return i
        fam_posts = {}
        for cid_, posts in pmap.items():
            if cid_ in parent:
                fam_posts.setdefault(root_of(cid_), []).extend(posts)
        for x in out:
            posts = fam_posts.get(root_of(x["id"]))
            if posts:
                x["posted_to"] = posts
                x["posted_text"] = approved.posted_text(posts)
    for x in out:
        if x.get("merged_into"):
            continue
        cap = by_id.get((x.get("cap") or {}).get("id"))
        if cap:          # the captioned copy's card picture (cardthumbs takes it from the same version's frames)
            x["thumb_id"], x["thumb"] = cap["id"], cardthumbs.ready(cap)
            if x["thumb"] is None and x["exists"] and cardthumbs.ready(x):
                x["thumb_id"], x["thumb"] = x["id"], cardthumbs.ready(x)     # same picture, already made
            elif x["thumb"] is None:
                cardthumbs.want(cap["id"])
            continue
        x["thumb_id"], x["thumb"] = x["id"], cardthumbs.ready(x)
        if x["thumb"] is None and x["exists"]:
            cardthumbs.want(x["id"])
    return ok(clips=out, channels=[{"id": x["id"], "name": x["name"]} for x in chmap.values()])


@app.get("/cardthumb/<int:cid>")
def card_thumb(cid):
    c, _ = clip_or_404(cid)
    f = cardthumbs.card_path(c)
    if not f.exists() or not store.inside(f, c["root"]):
        cardthumbs.want(cid)
        abort(404)
    return send_file(f, mimetype="image/jpeg", max_age=3600)


@app.get("/api/cardthumbs")
def card_thumbs_ready():
    """Which of the asked clip ids have a card thumbnail now (the Library swaps placeholders in)."""
    ids = [int(x) for x in (request.args.get("ids") or "").split(",") if x.strip().isdigit()][:500]
    got = {}
    for cid in ids:
        c = store.clip(cid)
        if c:
            t = cardthumbs.ready(c)
            if t:
                got[cid] = t
    return ok(ready=got, waiting_for_ram=cardthumbs.status["waiting_for_ram"])


@app.get("/api/clips/<int:cid>/recut")
def get_recut(cid):
    c, _ = clip_or_404(cid)
    root, lo, hi = smartlen.recut_bounds(c)
    return ok(start=root["start"], end=root["end"], moment=root["moment"], kind=root.get("kind") or "vod",
              min=lo, max=hi, max_len=smartlen.settings()["clip_max"])


def _editor_cache(c, kind):
    p = Path(c["path"])
    st = p.stat()
    d = store.DATA / "frames" / "editor"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{kind}_{c['id']}_{int(st.st_mtime)}_{st.st_size}"


@app.get("/api/clips/<int:cid>/strip.jpg")
def clip_strip(cid):
    """Filmstrip for the editor timeline: 24 small frames in one image (cached in the data folder)."""
    c, p = clip_or_404(cid)
    if not p.exists():
        abort(404)
    out = _editor_cache(c, "strip").with_suffix(".jpg")
    if not out.exists():
        dur = (jobs.ffprobe(p) or {}).get("duration") or c.get("duration") or 30
        n = 24
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(p), "-vf",
                            f"fps={n / max(1.0, float(dur)):.5f},scale=-2:120,tile={n}x1", "-frames:v", "1", "-q:v", "5",
                            str(out)], capture_output=True, timeout=120, creationflags=jobs.NO_WINDOW | jobs.BELOW_NORMAL)
        if r.returncode or not out.exists():
            abort(404)
    return send_file(out, mimetype="image/jpeg", max_age=3600)


@app.get("/api/clips/<int:cid>/wave")
def clip_wave(cid):
    """Audio waveform peaks for the editor timeline (800 values 0..1, cached in the data folder)."""
    c, p = clip_or_404(cid)
    if not p.exists():
        abort(404)
    out = _editor_cache(c, "wave").with_suffix(".json")
    if out.exists():
        return ok(**json.loads(out.read_text()))
    import array
    # streamed: only the loudest sample of every 10 ms is kept (never the whole sound track in memory)
    blocks, n_samples, rest = [], 0, b""
    p_ff = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(p), "-vn", "-ac", "1", "-ar", "4000", "-f", "s16le",
                             "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                            creationflags=jobs.NO_WINDOW | jobs.BELOW_NORMAL)
    t_end = time.time() + 120
    try:
        while time.time() < t_end:
            chunk = p_ff.stdout.read(80 * 1024)
            if not chunk:
                break
            chunk = rest + chunk
            cut = len(chunk) // 80 * 80                  # 40 samples (10 ms) = 80 bytes per block
            rest = chunk[cut:]
            a = array.array("h", chunk[:cut])
            n_samples += len(a)
            blocks += [max(abs(min(a[i:i + 40])), max(a[i:i + 40])) for i in range(0, len(a), 40)]
        if len(rest) >= 2:
            a = array.array("h", rest[: len(rest) // 2 * 2])
            n_samples += len(a)
            blocks.append(max(abs(min(a)), max(a)))
    finally:
        p_ff.kill() if p_ff.poll() is None else None
        p_ff.wait()
    n = 800
    step = max(1, len(blocks) // n)
    peaks = [max(blocks[i:i + step], default=0) / 32768 for i in range(0, step * n, step)][:n]
    top = max(peaks or [1]) or 1
    data = {"peaks": [round(v / top, 3) for v in peaks], "duration": n_samples / 4000}
    out.write_text(json.dumps(data))
    return ok(**data)


@app.post("/api/clips/<int:cid>/export")
def export_clip(cid):
    """Export panel: a NEW file in the Exports folder (shape, size, frame rate, format, quality). The clip is not changed."""
    c, p = clip_or_404(cid)
    root = store.family_root(c) or c
    opts = exporter.parse(body())
    jid = worker.submit("export", f"Export {opts['aspect']} {opts['res']}p: {p.name}", {"clip_id": root["id"], **opts})
    return ok(job_id=jid, size=exporter.size_for(opts["aspect"], opts["res"]))


@app.get("/api/jobs/<int:jid>")
def get_job(jid):
    j = store.job(jid)
    if not j:
        raise store.Bad("That task was not found.")
    j.pop("params", None)
    return ok(job=j)


@app.post("/api/exports/reveal")
def reveal_export():
    f = Path(str(body().get("file") or ""))
    folder = store.clips_dir() / "Exports"
    if not f.exists() or not store.inside(f, folder):
        raise store.Bad("That export was not found.")
    subprocess.Popen(["explorer", "/select,", str(f)], creationflags=jobs.NO_WINDOW)
    return ok()


@app.get("/api/clips/<int:cid>/edits")
def get_edits(cid):
    """Editor: the saved state of the shown version, the unsaved edit list, words for the live caption preview."""
    c, _ = clip_or_404(cid)
    return ok(**editsave.payload(c))


@app.put("/api/clips/<int:cid>/edits")
def put_edits(cid):
    """Editor: keep the unsaved changes (edit list) in the info file. Nothing is rendered."""
    c, _ = clip_or_404(cid)
    d = body()
    return ok(edit_list=editsave.put_draft(c, d.get("draft"), d.get("changes")))


@app.post("/api/clips/<int:cid>/edits/save")
def save_edits(cid):
    """Editor Save: ONE render with all changes. A Save while one is waiting replaces that waiting job."""
    c, _ = clip_or_404(cid)
    jid, replaced = editsave.save(worker, c, body().get("state"))
    return ok(job_id=jid, replaced=replaced)


@app.post("/api/clips/<int:cid>/edits/preview")
def preview_edits(cid):
    """Editor: the hook + caption lines for this state, placed by the render's own code (no video is made)."""
    import editpreview
    c, _ = clip_or_404(cid)
    return ok(**editpreview.preview(c, body().get("state")))


@app.get("/api/clips/<int:cid>/hook_ideas")
def hook_ideas(cid):
    """Editor: 3 situation-based hook options (unique, with a one-line why), the post caption and the question."""
    import situation
    c, _ = clip_or_404(cid)
    return ok(**situation.ideas(c))


@app.post("/api/clips/<int:cid>/hook_ideas/use")
def hook_ideas_use(cid):
    """You picked an idea: its template is not used again next for this streamer, its text never again."""
    import situation
    c, _ = clip_or_404(cid)
    d = body()
    root = store.family_root(c) or c
    situation.record(root["streamer"], str(d.get("template") or "")[:30], store.parse_hook(str(d.get("text") or "")))
    return ok()


@app.post("/api/clips/<int:cid>/edits/texts")
def preview_texts(cid):
    """Editor: one small picture per text layer, drawn by the same code the Save uses."""
    import textlayers
    clip_or_404(cid)
    return ok(texts=textlayers.preview(body().get("texts")))


@app.get("/api/emoji")
def emoji_list():
    """The emoji picker's list (groups, names) for the chosen emoji style."""
    import emoji
    return ok(**emoji.picker_list())


@app.put("/api/emoji/style")
def emoji_style_put():
    """Twemoji or Noto Color Emoji: used by the editor preview AND the final video (hook, captions, your text)."""
    import emoji
    return ok(style=emoji.set_style(str(body().get("style") or "")))


@app.get("/emoji/<st>/<key>.png")
def emoji_png(st, key):
    """One bundled emoji picture (picker). Falls back to the other style when this one has no picture."""
    import emoji
    if st not in emoji.STYLES:
        abort(404)
    f = emoji.file(key, st)
    if not f:
        abort(404)
    return send_file(f, mimetype="image/png", max_age=86400)


@app.get("/edtext/<key>.png")
def text_png(key):
    import textlayers
    from flask import Response
    if not key.isalnum() or len(key) > 32:
        abort(404)
    png = textlayers.png(key)
    if png is None:
        abort(404)
    return Response(png, mimetype="image/png", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/edpreview/<key>/<part>.png")
def preview_png(key, part):
    import editpreview
    from flask import Response
    if not key.isalnum() or len(key) > 32:
        abort(404)
    png = editpreview.hook_png(key) if part == "hook" else \
        editpreview.caption_png(key, int(part)) if part.isdigit() else None
    if png is None:
        abort(404)
    return Response(png, mimetype="image/png", headers={"Cache-Control": "private, max-age=3600"})


@app.post("/api/clips/<int:cid>/edits/nohook")
def nohook_edits(cid):
    """Editor: make (once) the first seconds of this clip without the old hook, so the new hook shows cleanly."""
    import editpreview
    c, _ = clip_or_404(cid)
    return ok(nohook=editpreview.nohook_request(worker, c))


@app.get("/api/clips/<int:cid>/edits/nohook")
def nohook_state(cid):
    import editpreview
    c, _ = clip_or_404(cid)
    root = store.family_root(c) or c
    return ok(nohook=editpreview.nohook_status(editsave.clean_of(editsave.shown(root))))


@app.get("/edpreview/nohook/<int:cid>.mp4")
def nohook_media(cid):
    import editpreview
    c, _ = clip_or_404(cid)
    f = editpreview.nohook_file(c)
    if not f.exists():
        abort(404)
    return send_file(f, mimetype="video/mp4", conditional=True, max_age=0)


@app.put("/api/clips/<int:cid>/edits/textpos_default")
def textpos_default(cid):
    """Editor: "Use as my default for new clips": this hook + caption position/size for new clips of this channel."""
    import channels
    c, _ = clip_or_404(cid)
    root = store.family_root(c) or c
    d = body()
    val = channels.set_text_pos_default(root.get("channel"), d.get("hook_pos"), d.get("cap_pos"))
    return ok(saved=val)


@app.post("/api/clips/<int:cid>/edits/discard")
def discard_edits(cid):
    c, _ = clip_or_404(cid)
    editsave.discard(c)
    return ok(**editsave.payload(c))


@app.post("/api/clips/<int:cid>/recut")
def post_recut(cid):
    c, p = clip_or_404(cid)
    root, a, b = smartlen.parse_recut(c, body())
    jid = worker.submit("recut", f"Re-cut ({b - a:.1f} s): {p.name}", {"clip_id": root["id"], "start": a, "end": b})
    return ok(job_id=jid)


# ---------------- post pack + review queue ----------------
def pack_payload(c):
    pack, root = postpack.pack_of(c)
    b = postpack.best_file(c)
    return {"clip_id": c["id"], "root_id": root["id"], "best_id": b["id"], "best_name": Path(b["path"]).name,
            "texts": postpack.texts(c), "pack": pack, "review": root.get("review"),
            "job": next((j["status"] for j in store.open_jobs("postpack") if j["params"].get("clip_id") == root["id"]), None)}


@app.get("/api/clips/<int:cid>/postpack")
def get_postpack(cid):
    c, _ = clip_or_404(cid)
    return ok(**pack_payload(c))


@app.post("/api/clips/<int:cid>/postpack")
def make_postpack(cid):
    c, p = clip_or_404(cid)
    root = store.family_root(c) or c
    jid = worker.submit("postpack", f"Post pack: {Path(root['path']).name}", {"clip_id": root["id"]})
    return ok(job_id=jid)


@app.post("/api/clips/<int:cid>/thumb")
def pick_thumb(cid):
    c, _ = clip_or_404(cid)
    try:
        n = int(body().get("n"))
    except (TypeError, ValueError):
        raise store.Bad("Pick a thumbnail.")
    postpack.choose_thumb(c, n)
    return ok()


@app.get("/thumb/<int:cid>/<int:n>")
def thumb_file(cid, n):
    c, _ = clip_or_404(cid)
    f = postpack.thumb_path(c, n)
    if not f or not store.inside(f, c["root"]):
        abort(404)
    return send_file(f, mimetype="image/jpeg", max_age=0,
                     as_attachment=request.args.get("dl") == "1", download_name=f.name)


@app.get("/api/review/queue")
def review_queue():
    """One entry per moment (family) that still needs review, newest first."""
    roots, seen = [], set()
    for c in store.clips():
        r = store.family_root(c) or c
        if r["id"] in seen or not Path(postpack.best_file(r)["path"]).exists():
            continue
        seen.add(r["id"])
        if r.get("review") not in ("reviewed", "rejected"):
            roots.append(r["id"])
    return ok(ids=sorted(roots, reverse=True))


@app.post("/api/review/<int:cid>")
def review_action(cid):
    c, _ = clip_or_404(cid)
    act = body().get("action")
    fam = store.family(store.family_root(c) or c)
    if act == "approve":
        dest, made = postpack.to_ready(c)
        for x in fam:
            store.set_clip_review(x["id"], "reviewed")
        return ok(folder=str(dest), files=made)
    if act == "reject":
        for x in fam:
            store.set_clip_review(x["id"], "rejected")
        return ok()
    if act == "undo":
        for x in fam:
            store.set_clip_review(x["id"], "needs_review")
        return ok()
    if act == "post":                       # "Post it": reviewed + in the posting line (queue.csv + Ready to post)
        root = store.family_root(c) or c
        dest, made = postpack.to_ready(c)
        for x in fam:
            store.set_clip_review(x["id"], "reviewed")
        res = approved.set_approved(root["id"], True)
        return ok(folder=str(dest), files=made, rows=res.get("rows"), warning=res.get("warning"))
    if act == "skip":                       # "Skip": rejected, files kept, hidden from Review
        root = store.family_root(c) or c
        for x in fam:
            store.set_clip_review(x["id"], "rejected")
        approved.set_approved(root["id"], False)
        return ok()
    if act == "unline":                     # "Remove from posting line": back to Review (files kept)
        root = store.family_root(c) or c
        approved.set_approved(root["id"], False)
        for x in fam:
            store.set_clip_review(x["id"], "needs_review")
        return ok()
    raise store.Bad("Unknown action.")


def posting_line_v1():
    """Once (Post it / Skip): moments that were already approved count as 'In posting line' (added to queue.csv)."""
    if store.get_setting("posting_line_v1"):
        return
    seen = set()
    for c in store.clips():
        r = store.family_root(c) or c
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        fam = store.family(r)
        if any(x.get("review") == "reviewed" for x in fam) and not any(x.get("approved_post") for x in fam):
            store.set_clip_approved(r["id"], True)
    try:
        approved.write_queue()
    except Exception as e:
        print(f"[posting line] queue.csv not rewritten: {e}")
    store.set_setting("posting_line_v1", True)


@app.get("/api/hooklib")
def get_hooklib():
    import hooks_v4
    hooks_v4.ready()                                   # hook list 2026 (old hooks switched off once, kept)
    hooks, themes = hooklib.all_hooks()
    return ok(hooks=hooks, themes=themes, signals=hooklib.SIGNAL_NAMES, on=hooklib.enabled(),
              list_on=hooks_v4.enabled(),
              repeat_days=store.get_setting("hook_repeat_days", hooklib.REPEAT_DAYS),
              loud_db=store.get_setting("hook_loud_db", 15))


@app.post("/api/hooklib")
def add_hooklib():
    hooklib.add_hook(body())
    return ok()


@app.put("/api/hooklib/<int:hid>")
def put_hooklib(hid):
    hooklib.edit_hook(hid, body())
    return ok()


@app.delete("/api/hooklib/<int:hid>")
def del_hooklib(hid):
    hooklib.delete_hook(hid)
    return ok()


@app.put("/api/hooklib/theme")
def put_hooktheme():
    d = body()
    hooklib.set_theme(d.get("grp"), d.get("theme"), d.get("enabled", True))
    return ok()


@app.put("/api/hooklib/settings")
def put_hooklib_settings():
    d = body()
    if "on" in d:
        store.set_setting("hook_library_on", bool(d["on"]))
    if "list_on" in d:
        store.set_setting("hook_list_on", bool(d["list_on"]))
    for k, lo, hi in (("hook_repeat_days", 0, 30), ("hook_loud_db", 3, 40)):
        if k in d:
            try:
                v = float(d[k])
            except (TypeError, ValueError):
                raise store.Bad(f"{k} must be a number.")
            if not lo <= v <= hi:
                raise store.Bad(f"{k} must be between {lo} and {hi}.")
            store.set_setting(k, v)
    return ok()


@app.get("/api/layoutprof")
def get_layoutprofs():
    out = []
    profs = layoutprof.all_profiles()
    for s_ in store.streamers():
        n = s_["username"]
        if not n or s_.get("archived"):
            continue
        p = profs.get(n)
        fr = store.DATA / "frames"
        out.append({"slot": s_["slot"], "streamer": n, "permission": bool(s_["permission"]),
                    "content_type": s_.get("content_type") or "gaming", "profile": p,
                    "has_recording": bool(facecam_auto.recordings_of(n, 1)),
                    "before": (fr / f"{n}_profile_before.jpg").exists(), "after": (fr / f"{n}_profile_after.jpg").exists(),
                    "job": next((j["status"] for j in store.open_jobs("layout_detect") if j["params"].get("streamer") == n), None)})
    return ok(streamers=out)


@app.post("/api/layoutprof/<int:slot>/detect")
def layoutprof_detect(slot):
    name = facecam_slot(slot)
    jid = worker.submit("layout_detect", f"Layout profile: {name}", {"streamer": name})
    return ok(job_id=jid)


@app.put("/api/layoutprof/<int:slot>")
def layoutprof_put(slot):
    name = facecam_slot(slot)
    return ok(profile=layoutprof.set_manual(name, body()))


@app.get("/api/layoutprof/<int:slot>/<which>.jpg")
def layoutprof_img(slot, which):
    if which not in ("before", "after"):
        abort(404)
    f = store.DATA / "frames" / f"{slot_name(slot)}_profile_{which}.jpg"
    if not f.exists():
        abort(404)
    return send_file(f, mimetype="image/jpeg", max_age=0)


@app.get("/api/wordlists")
def get_wordlists():
    import wordlists
    return ok(lists=wordlists.all_lists(), names=wordlists.NAMES, learned=wordlists.learned(),
              builtin=wordlists.BUILTIN)


@app.put("/api/wordlists")
def put_wordlists():
    import wordlists
    wordlists.save(body())
    return ok()


@app.get("/api/video/suggest")
def video_suggest():
    """Which creator a pasted link / file most likely belongs to (only if known; nothing is downloaded)."""
    return ok(**sources.suggest_creator(request.args.get("source", "")))


@app.post("/api/video")
def clip_video():
    p = sources.parse_request(body())
    title = {"file": "Clip from file", "youtube": "Clip from YouTube video", "ytlive": "Record + clip YouTube live"}[p["kind"]]
    jid = worker.submit("clip_video", f"{title}: {p['streamer']} ({p['source'][-40:]})", p)
    return ok(job_id=jid, terms=sources.TERMS)


@app.get("/api/hardware")
def get_hardware():
    recs = [livemgr.recs[n] for n in livemgr.active() if n in livemgr.recs]
    return ok(detected=hwprofile.detect(), defaults=hwprofile.defaults_for(hwprofile.detect()),
              settings=hwprofile.settings(), first=store.get_setting("hw_v1"), health=hwprofile.health(recs),
              threads_running=getattr(worker, "threads", 1),
              fullscreen={"wait": bool(loadgate.settings()["heavy_wait_fullscreen"]), "never": loadgate.never_list(),
                          "defaults": loadgate.NEVER_DEFAULT, "now": loadgate.front_info()})


@app.put("/api/hardware")
def put_hardware():
    d = body()
    vals = hwprofile.parse(d)
    for k, v in vals.items():
        store.set_setting(k, v)
    if "fullscreen_never" in d:
        store.set_setting("fullscreen_never", loadgate.parse_never(d["fullscreen_never"]))
    if "heavy_wait_fullscreen" in d:
        store.set_setting("heavy_wait_fullscreen", bool(d["heavy_wait_fullscreen"]))
    note = " 'Jobs at the same time' takes effect after a restart." if "jobs_parallel" in vals else ""
    return ok(note=note.strip())


@app.post("/api/hardware/simulate")
def simulate_hardware():
    """Show the defaults another PC would get (nothing is changed)."""
    d = body()
    try:
        hw = {"threads": int(d.get("threads", 8)), "ram_gb": float(d.get("ram_gb", 8)),
              "disk_free_gb": float(d.get("disk_free_gb", 300)), "cores": int(d.get("threads", 8)) // 2}
    except (TypeError, ValueError):
        raise store.Bad("Numbers only.")
    return ok(hardware=hw, defaults=hwprofile.defaults_for(hw))


@app.post("/api/live/start_all")
def live_start_all():
    started, skipped = livemgr.start_all()
    return ok(started=started, skipped=skipped)


@app.post("/api/live/stop_all")
def live_stop_all():
    return ok(stopped=livemgr.stop_all())


UPD_PENDING = {}            # filled by update_watch(): new versions waiting on GitHub (installed at the next start)


def update_watch():
    """Every 6 hours (first after 2 minutes): look on GitHub for a new version. Only looks (git fetch); the code is
    changed at the next start, never while the studio runs."""
    import updater
    os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")      # a background look never pops up a sign-in window
    os.environ.setdefault("GCM_INTERACTIVE", "never")
    time.sleep(120)
    while True:
        try:
            if updater.auto_enabled() and updater.status().get("remote"):
                c = updater.check()
                UPD_PENDING.clear()
                if c.get("behind"):
                    UPD_PENDING.update(behind=c["behind"], notes=c.get("notes") or [])
        except Exception:
            pass
        time.sleep(6 * 3600)


@app.get("/api/update")
def update_status():
    import updater
    return ok(**updater.status(), auto=updater.auto_enabled(), pending=UPD_PENDING or None,
              last_auto=updater.last_auto())


@app.put("/api/update/auto")
def update_auto():
    store.set_setting("auto_update", bool(body().get("on")))
    return ok()


@app.post("/api/update/seen")
def update_seen():
    """The 'updated automatically' note was shown once; don't show it again."""
    import updater
    updater.mark_seen()
    return ok()


@app.post("/api/update/check")
def update_check():
    import updater
    try:
        return ok(**updater.check())
    except Exception as e:
        raise store.Bad(f"Could not check for updates: {e}")


@app.post("/api/update/apply")
def update_apply():
    import updater
    if not body().get("confirm"):
        raise store.Bad("Please confirm the update first.")
    if worker.running:
        raise store.Bad("Wait until the running job is finished, then update.")
    try:
        r = updater.apply()
    except Exception as e:
        raise store.Bad(str(e))
    store.log_recovery("job", "Update: " + r["message"])
    return ok(**r)


@app.get("/api/smartlen")
def get_smartlen():
    return ok(settings=smartlen.settings(), limits={k: [v[0], v[1]] for k, v in smartlen.LIMITS.items()})


@app.put("/api/smartlen")
def put_smartlen():
    for k, v in smartlen.parse_settings(body()).items():
        store.set_setting(k, v)
    return ok(settings=smartlen.settings())


@app.post("/api/clips/<int:cid>/channel")
def set_clip_channel(cid):
    """You choose the channel (the last word is always yours). null = Unsorted."""
    c, _ = clip_or_404(cid)
    v = body().get("channel")
    ch = None if v in (None, "", "unsorted") else int(v)
    notes = channels.assign(c, ch, "manual", "chosen by you", worker)
    return ok(notes=notes, path=Path(store.clip(cid)["path"]).name)


@app.post("/api/clips/<int:cid>/suggest")
def clip_suggest(cid):
    c, _ = clip_or_404(cid)
    root = store.family_root(c) or c
    for x in store.family(root):
        store.update_clip(x["id"], channel_src="")
    channels.on_new_clip(worker, root["id"])
    r = store.clip(root["id"])
    return ok(channel=r.get("channel"), hint=channels.hint_of(r))


@app.post("/api/clips/<int:cid>/remake")
def clip_remake(cid):
    c, p = clip_or_404(cid)
    root = store.family_root(c) or c
    if not root.get("channel"):
        return bad("Choose a channel first.")
    jid = worker.submit("channel_remake", f"Remake in {channels.channel(root['channel'])['name']} look: {p.name}",
                        {"clip_id": root["id"]})
    return ok(job_id=jid)


@app.post("/api/clips/<int:cid>/viral")
def clip_viral(cid):
    """New copy of this clip in the Viral look (layout, headline, captions). Nothing old is changed or deleted."""
    c, p = clip_or_404(cid)
    root = store.family_root(c) or c
    if any(j["kind"] == "channel_remake" and j["params"].get("clip_id") == root["id"] and j["params"].get("look") == "viral"
           for j in store.open_jobs()):
        return bad("A Viral re-render of this clip is already in the queue.")
    jid = worker.submit("channel_remake", f"Re-render in Viral style: {p.name}",
                        {"clip_id": root["id"], "look": "viral", "variant": "remake",
                         "hook_source": "best grounded option (Viral rules)"})
    return ok(job_id=jid)


@app.post("/api/clips/<int:cid>/layout")
def clip_layout(cid):
    """'Change layout': a NEW copy in the chosen layout (or 'auto'); the old copies are never overwritten."""
    c, p = clip_or_404(cid)
    lay = str(body().get("layout") or "")
    if lay != "auto" and lay not in postworthy.LAYOUTS:
        return bad("Unknown layout.")
    root = store.family_root(c) or c
    if any(j["kind"] == "channel_remake" and j["params"].get("clip_id") == root["id"] and j["params"].get("layout") == lay
           for j in store.open_jobs()):
        return bad("This layout is already in the queue for this clip.")
    name = "Auto" if lay == "auto" else postworthy.LAYOUTS[lay]
    jid = worker.submit("channel_remake", f"Change layout to {name}: {p.name}",
                        {"clip_id": root["id"], "layout": lay, "variant": "layout"})
    return ok(job_id=jid)


@app.post("/api/clips/rescore")
def clips_rescore():
    if store.open_jobs("pw_score") and any(j["params"].get("all") for j in store.open_jobs("pw_score")):
        return bad("Scoring all clips is already in the queue.")
    jid = worker.submit("pw_score", "Post-worthy score for all clips", {"all": True})
    return ok(job_id=jid)


@app.post("/api/clips/<int:cid>/hook")
def clip_hook_version(cid):
    """New copy of this moment with another hook (one of the 3 options, or your own text). Old copies are kept."""
    c, p = clip_or_404(cid)
    d = body()
    text = store.parse_hook(str(d.get("text", "")), emoji_ok=True)
    if not text:
        return bad("Write a hook or pick an option.")
    root = store.family_root(c) or c
    src = "your own text (not checked against signals)" if d.get("edited") else f"option: {d.get('support', '')}"[:300]
    jid = worker.submit("channel_remake", f"New hook version '{text}': {p.name}",
                        {"clip_id": root["id"], "hook": text, "hook_source": src, "variant": "hook"})
    return ok(job_id=jid)


@app.get("/api/hooks/settings")
def get_hook_settings():
    return ok(settings={**hooks_v2.settings(), "hook_engine": store.get_setting("hook_engine", "v2")})


@app.put("/api/hooks/settings")
def put_hook_settings():
    d = body()
    s = hooks_v2.parse_settings(d)
    eng = str(d.get("hook_engine", "v2"))
    if eng not in ("v2", "classic"):
        raise store.Bad("Unknown hook engine.")
    for k, v in {**s, "hook_engine": eng}.items():
        store.set_setting(k, v)
    return ok()


@app.get("/api/channels")
def get_channels():
    import captions_v2
    return ok(channels=channels.all_channels(), fonts=list(channels.FONTS), hook_modes=channels.HOOK_MODES,
              auto_remake=bool(store.get_setting("channel_auto_remake", False)),
              effects=captions_v2.EFFECTS,
              title_styles=channels.TITLE_STYLES, layouts=channels.LAYOUTS, looks=channels.LOOKS,
              unsorted_look=viral.look_setting_unsorted(), viral_font=viral.font_name(),
              viral_fonts=list(viral.FONTS))


@app.put("/api/channels/viral")
def put_channel_viral():
    d = body()
    lk, fn = str(d.get("unsorted_look", "viral")), str(d.get("viral_font", "Anton"))
    if lk not in channels.LOOKS or fn not in viral.FONTS:
        raise store.Bad("Unknown choice.")
    store.set_setting("unsorted_look", lk)
    store.set_setting("viral_font", fn)
    return ok()


@app.post("/api/channels/rescore_all")
def channels_rescore_all():
    """Score every clip again (your own channel choices are never changed)."""
    jid = worker.submit("channel_sort", "Check all channel suggestions again", {"all": True}, prio=jobs.LOW)
    return ok(job_id=jid)


@app.put("/api/channels/auto_remake")
def put_channel_auto_remake():
    store.set_setting("channel_auto_remake", bool(body().get("on")))
    return ok()


@app.put("/api/channels/<int:chid>")
def put_channel(chid):
    channels.save_profile(chid, channels.parse_profile(body()))
    return ok()


@app.put("/api/clips/<int:cid>/meta")
def put_clip_meta(cid):
    c, _ = clip_or_404(cid)
    d = body()
    title = str(d.get("title", "")).strip()
    desc = str(d.get("description", "")).strip()
    tags = str(d.get("hashtags", "")).strip()
    text = f"=== CLIP {cid} ===\nTITLE: {title}\nDESCRIPTION: {desc}\nHASHTAGS: {tags}\n"
    res = publish.parse_sheet(text)               # same checks as a pasted sheet
    it = res["items"][0] if res["items"] else None
    if res["errors"] or not it or it["errors"]:
        raise store.Bad(" ".join(res["errors"] + (it["errors"] if it else [])))
    notes = publish.set_family_meta(c, it["new"], "manual", worker)
    return ok(notes=notes, warnings=it["warnings"], path=Path(store.clip(cid)["path"]).name)


@app.post("/api/clips/<int:cid>/auto_title")
def clip_auto_title(cid):
    c, _ = clip_or_404(cid)
    for x in store.family(c):
        store.update_clip(x["id"], title_src="auto")
    return ok(notes=publish.refresh_auto(store.clip(cid), worker))


@app.post("/api/sheet/export")
def sheet_export():
    d = body()
    mode = "date" if d.get("mode") == "date" else "review"
    r = publish.export_sheet(mode, d.get("day"))
    return ok(**r)


@app.get("/api/sheet/download/<name>")
def sheet_download(name):
    import re as _re
    if not _re.fullmatch(r"publishing_sheet_[0-9_\-]+\.txt", name):
        abort(404)
    f = store.clips_dir() / "publishing_sheets" / name
    if not f.exists():
        abort(404)
    return send_file(f, mimetype="text/plain; charset=utf-8", as_attachment=True, download_name=name)


@app.post("/api/sheet/check")
def sheet_check():
    return ok(**publish.parse_sheet(body().get("text")))


@app.post("/api/sheet/apply")
def sheet_apply():
    return ok(**publish.apply_sheet(body().get("text"), worker))


@app.get("/media/<int:cid>")
def media(cid):
    _, p = clip_or_404(cid)
    if not p.exists():
        abort(404)
    return send_file(p, mimetype="video/mp4", conditional=True)


@app.get("/download/<int:cid>")
def download(cid):
    _, p = clip_or_404(cid)
    if not p.exists():
        abort(404)
    return send_file(p, mimetype="video/mp4", as_attachment=True, download_name=p.name)


@app.post("/api/clips/<int:cid>/reveal")
def reveal(cid):
    _, p = clip_or_404(cid)
    if not p.exists():
        return bad("The file is missing.")
    subprocess.Popen(["explorer.exe", f"/select,{p}"], creationflags=recovery.BREAKAWAY)
    return ok()


@app.delete("/api/clips/<int:cid>")
def delete_clip(cid):
    c, p = clip_or_404(cid)
    if worker.current:
        j = store.job(worker.current)
        if j and c["session_id"] is not None and j["params"].get("session_id") == c["session_id"]:
            return bad("A job is working in this clip's folder right now. Try again when it finishes.")
    if p.exists():
        tmp = p.with_name(p.name + ".deleting")
        try:
            p.rename(tmp)            # fails on Windows if any program has the file open
        except PermissionError:
            return bad("This clip is open in another program (or still playing). Close it and try again.")
        try:
            tmp.unlink()
        except PermissionError:
            tmp.rename(p)
            return bad("This clip is in use. Close it and try again.")
    p.with_suffix(".info.json").unlink(missing_ok=True)
    cardthumbs.card_path(c).unlink(missing_ok=True)   # its small Library thumbnail
    store.remove_clip(cid)
    return ok()


@app.post("/api/clips/<int:cid>/review")
def review_clip(cid):
    """Approve (or un-approve) one clip. Approving never posts anything."""
    clip_or_404(cid)
    store.set_clip_review(cid, "reviewed" if body().get("reviewed") else "needs_review")
    return ok()


# ---------------- Social hub ----------------
def social_redirects():
    """Return address to register per platform (HTTPS page for Instagram/TikTok, this PC for YouTube)."""
    return {k: social.redirect_for(k, PORT) for k in social.PLATFORMS if k != "test"}


@app.get("/api/social")
def social_overview():
    import cardthumbs
    ln = []
    for r in social.line()[:200]:
        ln.append({"id": r["id"], "title": r.get("title") or Path(r["path"]).stem, "streamer": r["streamer"],
                   "score": r.get("pw_score"), "thumb": f"/cardthumb/{r['id']}"})
    plat = {k: {"name": v, "color": social.COLORS[k], "steps": social.CONNECTORS[k].steps,
                "needs_app": social.CONNECTORS[k].needs_app, "fields": social.CONNECTORS[k].fields,
                "https": k in social.HTTPS_PLATFORMS} for k, v in social.PLATFORMS.items()}
    return ok(accounts=social.accounts(), settings=social.settings(), platforms=plat, line=ln, tagsets=social.tagsets(),
              posts=social.posts(time.time() - 14 * 86400, time.time() + 60 * 86400), redirect=social_redirects(),
              autopilot=social.autopilot_sentence(),
              note=social_sched.note)


@app.post("/api/social/connect")
def social_connect():
    d = body()
    return ok(**social.start_connect(str(d.get("platform") or ""), str(d.get("app") or ""), PORT))


@app.post("/api/social/instagram/check")
def social_instagram_check():
    """'Check my key' in the Instagram wizard: tries the pasted key on both Meta hosts. Never returns or logs the key."""
    d = body()
    try:
        f = json.loads(str(d.get("app") or "{}"))
    except ValueError:
        f = {}
    f = f if isinstance(f, dict) else {}
    app_ = {k: str(f.get(k) or "").strip() for k in ("app_id", "app_secret") if f.get(k)}
    r = social.CONNECTORS["instagram"].probe(f.get("access_token", ""), f.get("ig_user_id", ""), app_)
    return ok(usable=r["usable"], summary=r["summary"], kind=r["kind"])


@app.post("/api/social/oauth/paste")
def social_oauth_paste():
    """The address copied from the HTTPS sign-in page, when the browser did not jump back to the studio by itself."""
    g = social.parse_pasted(str(body().get("url") or ""))
    if g.get("error"):
        raise store.Bad(f"The sign-in was cancelled ({g.get('error_description') or g['error']}).")
    aid = social.finish_connect(g["state"], g.get("code", ""), PORT)
    return ok(account_id=aid)


@app.get("/api/social/oauth/callback")
def social_callback():
    from flask import Response
    try:
        if request.args.get("error"):
            raise store.Bad(f"The sign-in was cancelled ({request.args.get('error')}).")
        social.finish_connect(request.args.get("state", ""), request.args.get("code", ""), PORT)
        msg, ok_ = "Connected! You can close this tab and go back to Clipping Studio.", True
    except store.Bad as e:
        msg, ok_ = str(e), False
    color = "#83A68C" if ok_ else "#DA8580"
    return Response(f"<!doctype html><meta charset=utf-8><title>Clipping Studio</title><body style=\"background:#171717;"
                    f"color:#F1EDE5;font:18px system-ui;display:grid;place-items:center;height:90vh\"><p style=\"color:{color}\">"
                    f"{msg}</p>", mimetype="text/html")


@app.post("/api/social/accounts/<int:aid>/test")
def social_test(aid):
    return ok(message=social.test_connection(aid))


@app.delete("/api/social/accounts/<int:aid>")
def social_disconnect(aid):
    social.disconnect(aid)
    return ok()


@app.post("/api/social/schedule")
def social_schedule():
    d = body()
    when = time.time() if d.get("when") in (None, "now") else float(d["when"])
    pid = social.schedule(int(d["root_id"]), int(d["account_id"]), when, source="manual")
    social_sched.tick()
    return ok(post_id=pid)


@app.post("/api/social/posts/<int:pid>/<action>")
def social_post_action(pid, action):
    d = request.get_json(silent=True) or {}
    if action == "cancel":
        social.update_post(pid, status="cancelled", error="cancelled by you")
    elif action in ("retry", "now"):
        social.update_post(pid, status="scheduled", scheduled_at=time.time(), tries=0, next_try=None, error="")
        social_sched.tick()
    elif action == "move":
        social.update_post(pid, scheduled_at=float(d["when"]), status="scheduled", error="")
    else:
        raise store.Bad("Unknown action.")
    return ok()


@app.put("/api/social/accounts/<int:aid>/slots")
def social_slots(aid):
    d = body()
    return ok(slots=social.set_slots(aid, list(d.get("slots") or []), d.get("daily_limit") or 3))


@app.post("/api/social/fill")
def social_fill():
    n = social.fill_slots(int(body().get("days") or 7))
    return ok(planned=n)


@app.put("/api/social/tagsets")
def social_tagsets():
    return ok(tagsets=social.save_tagsets(body().get("tagsets") or {}))


@app.put("/api/social/posts/<int:pid>")
def social_edit_post(pid):
    d = body()
    r = social._rows("SELECT * FROM social_posts WHERE id=?", (pid,))
    if not r or r[0]["status"] not in ("scheduled", "failed"):
        raise store.Bad("Only planned or failed posts can be changed.")
    import textsafe                                 # bug 2: invisible characters never posted
    v = social.variant({"title": textsafe.clean(d.get("title")), "caption": textsafe.clean(d.get("caption"), multiline=True),
                        "hashtags": textsafe.clean(d.get("hashtags")),
                        "first_comment": textsafe.clean(d.get("first_comment"), multiline=True)[:500]},
                       r[0]["platform"], social.tagsets().get(str(d.get("tagset") or ""), ""))
    social.update_post(pid, title=v["title"], caption=v["caption"], hashtags=v["hashtags"], first_comment=v["first_comment"],
                       texts_custom=1)                 # your own text: no longer follows the moment's title
    return ok(post=v)


@app.get("/api/social/dashboard")
def social_dashboard():
    return ok(**social.dashboard())


@app.post("/api/social/stats/refresh")
def social_stats_refresh():
    return ok(updated=social.pull_stats())


@app.put("/api/social/settings")
def social_settings():
    d = body()
    for k, v in social.DEFAULTS.items():
        if k in d:
            store.set_setting(k, type(v)(d[k]) if not isinstance(v, bool) else bool(d[k]))
    return ok(settings=social.settings())


@app.get("/api/remote")
def get_remote():
    import remote
    return ok(**remote.status(PORT))


@app.put("/api/remote")
def put_remote():
    """'Use from my phone (same Wi-Fi)' / 'Use from anywhere with Tailscale' switches (both OFF by default)."""
    import remote
    d = body()
    for k in ("remote_lan", "remote_tailscale"):
        if k in d:
            store.set_setting(k, bool(d[k]))
    res = remote.apply(app, PORT)
    store.log_recovery("job", f"Phone access: same Wi-Fi {'ON' if remote.settings()['remote_lan'] else 'OFF'}, "
                              f"Tailscale {'ON' if remote.settings()['remote_tailscale'] else 'OFF'}.")
    return ok(**remote.status(PORT), problems=res["problems"])


@app.get("/sw.js")
def service_worker():
    """App-shell service worker (only the page, script, styles, fonts, icons; never clips or data)."""
    r = send_file(Path(__file__).parent / "static" / "sw.js", mimetype="text/javascript", max_age=0)
    r.headers["Service-Worker-Allowed"] = "/"
    return r


@app.get("/manifest.webmanifest")
def manifest():
    return send_file(Path(__file__).parent / "static" / "manifest.webmanifest", mimetype="application/manifest+json", max_age=3600)


@app.get("/api/viralfx")
def get_viralfx():
    import viralfx
    return ok(settings=viralfx.settings(), names=viralfx.NAMES, voices=viralfx.VOICES)


@app.put("/api/viralfx")
def put_viralfx():
    import viralfx
    return ok(settings=viralfx.save(body()))


@app.get("/api/clips/<int:cid>/fx")
def get_clip_fx(cid):
    import publish
    c, _ = clip_or_404(cid)
    root = store.family_root(c) or c
    return ok(fx=publish.read_info(root).get("fx") or {}, used=(publish.read_info(c).get("captions") or {}).get("effects") or [])


@app.put("/api/clips/<int:cid>/fx")
def put_clip_fx(cid):
    """This clip's own effect choices (used the next time its captions are made). Saved in its info file."""
    import publish
    import viralfx
    c, _ = clip_or_404(cid)
    root = store.family_root(c) or c
    d = body()
    fx = {k: bool(v) for k, v in d.items() if k in viralfx.DEFAULTS and isinstance(viralfx.DEFAULTS[k], bool)}
    info = publish.read_info(root)
    info["fx"] = fx
    publish.write_info(root["path"], info)
    return ok(fx=fx)


@app.get("/api/favs")
def get_favs():
    return ok(ids=store.get_setting("fav_clips", []) or [])


@app.post("/api/clips/<int:cid>/fav")
def fav_clip(cid):
    """Star / un-star a clip in the gallery (a list in the settings; files are not touched)."""
    clip_or_404(cid)
    favs = [int(x) for x in (store.get_setting("fav_clips", []) or [])]
    on = bool(body().get("on"))
    favs = sorted(set(favs) | {cid}) if on else [x for x in favs if x != cid]
    store.set_setting("fav_clips", favs)
    return ok(ids=favs)


@app.post("/api/clips/<int:cid>/approved")
def approve_post_clip(cid):
    """'Approved to post' tick box. Rewrites Approved to post\\queue.csv. Never posts anything."""
    clip_or_404(cid)
    res = approved.set_approved(cid, bool(body().get("on")))
    return ok(**res)


@app.post("/api/approved/rewrite")
def approved_rewrite():
    return ok(**approved.write_queue())


@app.post("/api/clips/<int:cid>/caption")
def caption_clip(cid):
    c, p = clip_or_404(cid)
    if not store.has_permission(c["streamer"]):
        return bad(f"Permission for {c['streamer']} is not confirmed.")
    if c.get("variant") == "captions":
        return bad("This copy already has captions.")
    have = captions.captioned_copy(cid)
    if have:
        return bad(f"This clip already has a captioned copy: {Path(have['path']).name}")
    jid = captions.queue(worker, c, why="Library button")
    return ok(job_id=jid)


@app.get("/api/captions/settings")
def get_caption_settings():
    import captions_v2
    return ok(settings={**store.caption_settings(), **backfill.settings()}, backfill_status=bfill.status,
              tools=captions.tool_status(), engines=store.CAPTION_ENGINES,
              effects=captions_v2.EFFECTS, fonts=list(captions_v2.FONT_FILES))


@app.put("/api/captions/settings")
def put_caption_settings():
    d = body()
    for k, v in store.parse_caption_settings(d).items():
        store.set_setting(k, v)
    try:
        idle = int(d.get("caption_backfill_idle_min", 5))
    except (TypeError, ValueError):
        raise store.Bad("Idle minutes must be a whole number.")
    if not 1 <= idle <= 240:
        raise store.Bad("Idle minutes must be between 1 and 240.")
    if d.get("caption_model") is not None:
        if d["caption_model"] not in captions.MODEL_FILES or d["caption_model"] == "base.en":
            raise store.Bad("Unknown speech model.")
        store.set_setting("caption_model", d["caption_model"])
    store.set_setting("caption_backfill", bool(d.get("caption_backfill", True)))
    store.set_setting("caption_backfill_idle_min", idle)
    return ok()


@app.post("/api/clips/<int:cid>/rehook")
def rehook_clip(cid):
    c, p = clip_or_404(cid)
    if c.get("kind") != "live":
        return bad("Only live clips have hook options.")
    try:
        k = int(body().get("index"))
    except (TypeError, ValueError):
        return bad("Unknown hook option.")
    if not store.has_permission(c["streamer"]):
        return bad(f"Permission for {c['streamer']} is not confirmed.")
    jid = worker.submit("live_rehook", f"New hook version: {p.name}", {"clip_id": cid, "index": k})
    return ok(job_id=jid)


# ---------------- live mode ----------------
def slot_name(slot):
    s = store.streamer(slot)
    if not s or not s["username"]:
        raise store.Bad("This streamer is not on the list any more. Reload the page.")
    if s.get("archived"):
        raise store.Bad(f"{s['username']} is archived.")
    if s.get("platform", "twitch") != "twitch":
        raise store.Bad("Live recording works for Twitch streamers only for now (YouTube comes in the next stage).")
    return s["username"]


def system_numbers():
    vm = psutil.virtual_memory()
    out = {"cpu": cpu_now["value"], "ram_free": vm.available, "ram_total": vm.total, "ram_percent": vm.percent,
           "rec_free": livemode.disk_free(store.rec_dir()), "clips_free": livemode.disk_free(store.clips_dir())}
    return out


@app.get("/api/live")
def live_state():
    rows = []
    for s in store.streamers():
        if s["username"]:
            rows.append({"slot": s["slot"], "username": s["username"], "permission": bool(s["permission"]),
                         "facecam": bool(store.facecam(s["username"])),
                         **livemgr.status(s["username"])})
    feed = [c for c in store.clips() if c.get("kind") == "live"][:8]
    for c in feed:
        c["name"] = Path(c["path"]).name
        c["exists"] = Path(c["path"]).exists()
    events = store.recent_events(15)
    for e in events:
        e.pop("settings", None)
    ch = livemgr.chat
    return ok(streamers=rows, feed=feed, events=events, system=system_numbers(),
              chat={"state": ch.state, "detail": ch.detail, "joined": sorted(ch.joined), "next_try": ch.next_try,
                    "down_since": ch.down_since, "gave_up": livemgr.gave_up.get("_chat")},
              net=recovery.NET.status(), recovery=store.recent_recovery(25), gaps=store.recent_gaps(12),
              warnings=list(livemgr.warnings), limit=store.live_settings()["live_max"] or "Unlimited",
              health=hwprofile.health([livemgr.recs[n] for n in livemgr.active() if n in livemgr.recs]), auto=livemgr.auto_status(),
              active=len(livemgr.active()), rec_dir=str(store.rec_dir()))


@app.post("/api/live/auto")
def live_auto():
    livemgr.set_auto(bool(body().get("on")))
    return ok(auto=livemgr.auto_status())


@app.post("/api/live/<int:slot>/start")
def live_start(slot):
    livemgr.start(slot_name(slot))
    return ok()


@app.post("/api/live/<int:slot>/stop")
def live_stop(slot):
    livemgr.stop(slot_name(slot))
    return ok()


@app.post("/api/live/<int:slot>/clipnow")
def live_clipnow(slot):
    eid = livemgr.clip_now(slot_name(slot))
    return ok(event_id=eid)


# ---------------- clip old content ----------------
@app.get("/api/old")
def get_old():
    return ok(**oldc.status())


@app.post("/api/old/select")
def old_select():
    names = [str(x) for x in (body().get("selected") or []) if isinstance(x, str)]
    store.set_setting("old_selected", [n for n in names if store.streamer_by_name(n)])
    return ok()


@app.post("/api/old/start")
def old_start():
    d = body()
    names = [str(x) for x in (d.get("selected") or []) if isinstance(x, str)]
    links = str(d.get("links") or "")[:20000]
    if not names and not links.strip():
        raise store.Bad("Tick at least one streamer or paste a link.")
    run, notes = oldcontent.start_run(names, links, bool(d.get("recordings", True)), bool(d.get("vods", True)))
    oldc.wake.set()
    return ok(run=run, notes=notes)


@app.post("/api/old/pause")
def old_pause():
    store.set_setting("old_paused", bool(body().get("paused")))
    oldc.wake.set()
    return ok()


@app.get("/api/autovod")
def get_autovod():
    return ok(**avod.status())


@app.post("/api/autovod/on")
def autovod_on():
    on = bool(body().get("on"))
    store.set_setting("autovod_on", on)
    store.log_recovery("job", f"Auto VOD switched {'ON' if on else 'OFF'}.")
    avod.wake.set()
    return ok()


@app.put("/api/autovod/settings")
def autovod_settings():
    for k, v in autovod.parse_settings(body()).items():
        store.set_setting(k, v)
    avod.wake.set()
    return ok()


@app.post("/api/autovod/add")
def autovod_add():
    d = body()
    name = streamer_for(d.get("slot"))
    avod.add_manual(name, store.parse_vod(d.get("vod")))
    return ok()


@app.post("/api/autovod/<vod>/retry")
def autovod_retry(vod):
    row = autovod.vod_row(vod)
    if not row or row["status"] not in ("failed", "skipped"):
        return bad("Only failed or skipped VODs can be tried again.")
    autovod.update_vod(vod, status="new" if not row["session_id"] else "cutting", tries=0, message="Trying again.")
    avod.wake.set()
    return ok()


@app.post("/api/autovod/<vod>/skip")
def autovod_skip(vod):
    row = autovod.vod_row(vod)
    if not row or row["status"] in ("done", "skipped"):
        return bad("That VOD cannot be skipped.")
    autovod.update_vod(vod, status="skipped", message="Skipped by you.")
    return ok()


@app.get("/api/startup")
def get_startup():
    return ok(**recovery.startup_status())


@app.post("/api/startup")
def set_startup():
    on = bool(body().get("on"))
    return ok(**(recovery.create_startup() if on else recovery.remove_startup()))


@app.get("/api/recordings")
def get_recordings():
    recs = livemode.recordings()
    return ok(recordings=recs, total=sum(r["size"] for r in recs), rec_dir=str(store.rec_dir()),
              free=livemode.disk_free(store.rec_dir()))


@app.post("/api/recordings/delete")
def del_recording():
    livemode.delete_recording(body().get("path"))
    return ok()


@app.get("/api/live/settings")
def get_live_settings():
    return ok(settings=store.live_settings())


@app.put("/api/live/settings")
def put_live_settings():
    s = store.parse_live_settings(body())
    if s["rec_dir"] != str(store.rec_dir()) and livemgr.active():
        raise store.Bad("Stop all live streamers before changing the recordings folder.")
    for k, v in s.items():
        store.set_setting(k, v)
    return ok()


# ---------------- clip layout + facecam boxes ----------------
@app.get("/api/layout")
def get_layout():
    cfg = store.layout_settings()
    return ok(settings={**cfg, "split_top_pct": round(cfg["split_top"] * 100, 1),
                        "layout_auto": "auto" if layout.auto_on() else "manual"}, top_px=layout.top_px(cfg),
              width=layout.W, height=layout.H)


@app.put("/api/layout")
def put_layout():
    d = body()
    if "layout_auto" in d:
        store.set_setting("layout_auto", d.get("layout_auto") != "manual")
    for k, v in store.parse_layout_settings(d).items():
        store.set_setting(k, v)
    return ok()


def facecam_slot(slot):
    name = slot_name(slot)
    if not store.has_permission(name):
        raise store.Bad(f"Permission for {name} is not confirmed. Tick the box first.")
    return name


@app.get("/api/facecam/<int:slot>")
def get_facecam(slot):
    name = slot_name(slot)
    f = facecam.frame_path(name)
    cfg = store.layout_settings()
    return ok(streamer=name, box=store.facecam(name), frame=f.exists(),
              frame_time=f.stat().st_mtime if f.exists() else None,
              has_recording=facecam.newest_recording(name) is not None,
              layout={**cfg, "top_px": layout.top_px(cfg), "width": layout.W, "height": layout.H})


@app.post("/api/facecam/<int:slot>/frame")
def grab_frame(slot):
    name = facecam_slot(slot)
    d = body()
    src = d.get("source")
    params = {"streamer": name, "source": src}
    if src == "vod":
        params["vod"] = store.parse_vod(d.get("vod"))
        params["t"] = parse_time(d.get("t"))
    elif src not in ("recording", "live"):
        raise store.Bad("Unknown frame source.")
    jid = worker.submit("facecam_frame", f"Frame for facecam box: {name}", params)
    return ok(job_id=jid)


def parse_time(text):
    t = str(text or "").strip()
    try:
        parts = [int(x) for x in t.split(":")]
    except ValueError:
        raise store.Bad("Time must look like 1:23:45 or 83:45 or 300.")
    if not 1 <= len(parts) <= 3 or any(x < 0 for x in parts):
        raise store.Bad("Time must look like 1:23:45 or 83:45 or 300.")
    sec = 0
    for x in parts:
        sec = sec * 60 + x
    if sec > 48 * 3600:
        raise store.Bad("That time is too long.")
    return sec


@app.get("/api/facecam/<int:slot>/frame.jpg")
def frame_jpg(slot):
    f = facecam.frame_path(slot_name(slot))
    if not f.exists():
        abort(404)
    return send_file(f, mimetype="image/jpeg", max_age=0)


@app.put("/api/facecam/<int:slot>")
def put_facecam(slot):
    name = facecam_slot(slot)
    store.save_facecam(name, store.parse_facecam(body()))
    return ok()


@app.post("/api/facecam/<int:slot>/auto")
def facecam_auto_one(slot):
    name = facecam_slot(slot)
    ok_, why = facecam_auto.available()
    if not ok_:
        raise store.Bad(why)
    src = "live" if body().get("source") == "live" else "recording"
    jid = worker.submit("facecam_auto", f"Auto facecam: {name}", {"streamer": name, "source": src})
    return ok(job_id=jid)


@app.post("/api/facecam/auto_all")
def facecam_auto_all():
    """Queue auto-detection for every permitted streamer that has a recording on this PC."""
    ok_, why = facecam_auto.available()
    if not ok_:
        raise store.Bad(why)
    queued, skipped = [], []
    for s in store.streamers():
        n = s["username"]
        if not n or not s["permission"]:
            continue
        if facecam_auto.recordings_of(n, 1):
            worker.submit("facecam_auto", f"Auto facecam: {n}", {"streamer": n, "source": "recording"})
            queued.append(n)
        else:
            skipped.append(n)
    return ok(queued=queued, skipped=skipped)


@app.post("/api/facecam/reset_all")
def facecam_reset_all():
    gone = store.reset_facecams("reset by you on the Streamers page")
    store.log_recovery("job", f"All facecam boxes cleared (copied to facecams_backup first): {', '.join(gone) or 'none'}.")
    return ok(cleared=gone)


@app.get("/api/facecam/<int:slot>/auto.jpg")
def facecam_auto_jpg(slot):
    f = facecam.FRAMES / f"{slot_name(slot)}_auto.jpg"
    if not f.exists():
        abort(404)
    return send_file(f, mimetype="image/jpeg", max_age=0)


@app.post("/api/facecam/<int:slot>/check")
def facecam_check_now(slot):
    name = facecam_slot(slot)
    jid = worker.submit("facecam_check", f"Check facecam box: {name}", {"streamer": name})
    return ok(job_id=jid)


@app.delete("/api/facecam/<int:slot>")
def del_facecam(slot):
    store.delete_facecam(slot_name(slot))
    return ok()


# ---------------- system ----------------
def gpu_reading():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
                           creationflags=jobs.NO_WINDOW)
        name, util, used, total = [x.strip() for x in r.stdout.strip().splitlines()[0].split(",")]
        return {"name": name, "percent": float(util), "used_mb": float(used), "total_mb": float(total)}
    except Exception:
        return None


@app.get("/api/system")
def system():
    vm = psutil.virtual_memory()
    drives = {}
    for label, path in (("clips folder", store.clips_dir()), ("app folder", store.BASE)):
        drives.setdefault(Path(path).anchor or str(path), []).append(label)
    disks = []
    for anchor, labels in drives.items():
        name = f"{anchor} ({' + '.join(labels)})"
        try:
            du = psutil.disk_usage(anchor)
            disks.append({"label": name, "total": du.total, "used": du.used, "free": du.free, "percent": du.percent})
        except OSError:
            disks.append({"label": name, "total": None})
    me = psutil.Process()
    rss = me.memory_info().rss + sum(c.memory_info().rss for c in me.children(recursive=True)
                                     if c.is_running())
    chats = sum(f.stat().st_size for f in store.CHATS.glob("*.json"))
    return ok(cpu=cpu_now["value"], cores=psutil.cpu_count(), ram_total=vm.total, ram_used=vm.used,
              ram_free=vm.available, ram_percent=vm.percent, disks=disks, gpu=gpu_reading(),
              app_ram=rss, chat_cache=chats, current_job=worker.current, waiting=worker.queued_count())


# ---------------- Home page (read-only summary in plain words) ----------------
@app.get("/api/home")
def home_summary():
    att = []                                    # things that need you: level red/yellow, text, fix = page to open

    def add(level, text, page, label="Fix this"):
        att.append({"level": level, "text": text, "fix": {"page": page, "label": label}})

    rows = [s for s in store.all_streamers() if s.get("username") and not s.get("archived")]
    nice = {s["username"]: (s.get("display_name") or s["username"]) for s in rows}
    active = set(livemgr.active())
    recording = [nice.get(n, n) for n in sorted(active)
                 if (livemgr.status(n) or {}).get("state") == "recording"]
    live_not_rec = []
    for s in rows:
        st = live.get(s["username"]) if s.get("platform", "twitch") == "twitch" else None
        if st and st.get("state") == "LIVE" and s["username"] not in active and s.get("permission"):
            live_not_rec.append(nice[s["username"]])
    auto_live = bool(store.get_setting("live_auto", False))
    auto_past = bool(store.get_setting("autovod_on", False))
    allowed = [s for s in rows if s.get("permission")]
    if not rows:
        add("yellow", "No streamers yet. Add one so the studio knows who to clip.", "streamers", "Add a streamer")
    for s in rows:
        if not s.get("permission"):
            add("yellow", f"{nice[s['username']]}: the 'I have permission' box is not ticked, so nothing is clipped.",
                "streamers", "Open Streamers")
    for s in rows:
        fc = store.facecam(s["username"]) or {}
        if fc.get("flag"):
            add("yellow", f"{nice[s['username']]}: the camera box (where the streamer's face is) needs a check. "
                          f"Clips use the full picture until you look at it.", "streamers", "Check camera box")
    try:
        import layoutprof
        for n, p in layoutprof.all_profiles().items():
            if n in nice and (p or {}).get("status") == "flagged":
                add("yellow", f"{nice[n]}: the stream layout looks different from before. Please check it.",
                    "streamers", "Check layout")
    except Exception:
        pass
    if not recovery.NET.online:
        add("red", "No internet right now. Recording and live checks wait until it is back (nothing is lost).",
            "live", "See details")
    for n, why in list(livemgr.gave_up.items()):
        if n != "_chat" and why:
            add("red", f"Recording {nice.get(n, n)} stopped after several tries: {why}", "live", "See details")
    for w in list(livemgr.warnings)[:3]:
        add("yellow", str(w), "live", "See details")
    try:
        du = psutil.disk_usage(Path(store.clips_dir()).anchor)
        if du.free < 5e9:
            add("red", f"The disk is almost full ({du.free / 1e9:.1f} GB free). New clips and recordings may fail.",
                "system", "See disk space")
        elif du.free < 20e9:
            add("yellow", f"Disk space is getting low ({du.free / 1e9:.0f} GB free).", "system", "See disk space")
    except OSError:
        pass
    day = time.time() - 86400
    for g in failures_needing_you(day):
        att.append(g)
    if UPD_PENDING:
        add("yellow", "A new version of the studio is ready. It installs the next time you open the studio.",
            "settings", "See update")
    if rows and allowed and not auto_live and not auto_past:
        add("yellow", "Automatic clipping is off, so nothing new is clipped by itself.", "live", "Turn it on")
    queue = review_queue().get_json().get("ids", [])
    cur = store.job(worker.current) if worker.current else None
    today = time.time() - 86400
    new_today = len([c for c in store.clips() if (c.get("created") or 0) > today and not c.get("parent_id")])
    return ok(streamers=len(rows), allowed=len(allowed), recording=recording, live_not_recording=live_not_rec,
              auto_live=auto_live, auto_past=auto_past, needs_review=len(queue), new_today=new_today,
              working_on=(cur or {}).get("title"), working_progress=(cur or {}).get("progress"),
              waiting=worker.queued_count(), attention=att, online=recovery.NET.online,
              load=loadgate.status(worker),
              welcome_done=bool(store.get_setting("welcome_done", False)))


# ---------------- one box for every source (Part 2) ----------------
def _link_info(text):
    import linkkind
    info = linkkind.refine(linkkind.classify(text), sources.YTDLP)
    s = linkkind.match_streamer(info)
    info["streamer"] = ({"slot": s["slot"], "name": s.get("display_name") or s["username"], "username": s["username"],
                         "permission": bool(s["permission"]), "archived": bool(s.get("archived"))} if s else None)
    t = info["type"]
    info["action"] = {"twitch_channel": "add", "youtube_channel": "add", "twitch_vod": "find",
                      "youtube_video": "video", "youtube_live": "ytlive"}[t]
    if info["action"] == "add" and s:
        info["action"] = "already"
    want = "twitch" if t == "twitch_vod" else "youtube"
    info["choices"] = [{"slot": x["slot"], "name": x.get("display_name") or x["username"]}
                       for x in store.all_streamers() if x.get("username") and x["permission"] and not x.get("archived")
                       and (x.get("platform") or "twitch") == want] if info["action"] in ("find", "video", "ytlive") else []
    info["needs"] = []
    if info["action"] == "video" and not sources.YTDLP.exists():
        info["needs"].append("yt-dlp (the YouTube download helper) is not on this PC yet")
    if info["action"] == "ytlive" and not shutil.which("streamlink"):
        info["needs"].append("Streamlink (the live recorder) is not on this PC yet")
    return info


@app.post("/api/link/check")
def link_check():
    return ok(**_link_info(str(body().get("text") or "")))


@app.post("/api/link/go")
def link_go():
    d = body()
    info = _link_info(str(d.get("text") or ""))
    act = info["action"]
    if act == "already":
        return ok(done="already", message=f"{info['streamer']['name']} is already on your list.")
    if act == "add":
        if not d.get("permission"):
            raise store.Bad("Tick 'I have permission' first. Nothing is clipped from anyone without permission.")
        src = info.get("name") if info["type"] == "twitch_channel" else (info.get("source") or info.get("name"))
        name, f = streamer_fields({"platform": info["platform"], "input": src, "permission": True,
                                   "display_name": str(d.get("display_name") or "")})
        slot = store.add_streamer(name, f.pop("permission"), f.pop("note"), f.pop("language"), **f)
        store.log_recovery("job", f"Streamer added from the link box: {name} ({store.PLATFORMS[f['platform']]}).", name)
        return ok(done="added", slot=slot, message=f"{name} was added. The studio watches them from now on.")
    slot = (info["streamer"] or {}).get("slot") or d.get("slot")
    name = streamer_for(slot)                        # checks permission + archive
    if act == "find":
        jid = worker.submit("find", f"Find moments: {name} VOD {info['vod']}",
                            {"streamer": name, "vod": info["vod"], "settings": store.clip_defaults(), "confirm": False})
        return ok(done="queued", job_id=jid, message="Finding the best moments of this past stream...")
    p = sources.parse_request({"streamer": name, "kind": "youtube" if act == "video" else "ytlive",
                               "source": info["source"], "top": d.get("top") or 5, "minutes": d.get("minutes") or 60})
    title = "Clip from YouTube video" if act == "video" else "Record + clip YouTube live"
    jid = worker.submit("clip_video", f"{title}: {p['streamer']} ({p['source'][-40:]})", p)
    return ok(done="queued", job_id=jid, message="Added to the queue. New clips show up under Review.")


FAIL_WHAT = {"caption": "get captions", "upload_copy": "get an upload copy", "channel_remake": "be re-rendered",
             "layout": "get a new layout", "postpack": "get a post pack", "live_clip": "be cut from the live stream"}


def failures_needing_you(since):
    """Failed tasks that still need you, grouped in plain words. Skipped: the clip no longer exists, or a newer task of
    the same kind finished OK for the same moment (same clip family, or same streamer for clips not made yet)."""
    failed = store.jobs_with("failed", since)
    if not failed:
        return []
    done = store.jobs_with("done", since - 3 * 86400)
    roots = {}

    def root_of(cid):
        if cid not in roots:
            c = store.clip(cid) if cid else None
            ok_file = bool(c and Path(c["path"]).exists())
            r = store.family_root(c) if ok_file else None
            roots[cid] = (r or c)["id"] if ok_file else None
        return roots[cid]

    def key(j):
        p = j.get("params") or {}
        cid = p.get("clip_id")
        if cid:
            return ("clip", root_of(cid))
        return ("streamer", p.get("streamer") or p.get("name"))

    fixed = {}
    for j in done:
        k = (j["kind"], key(j))
        fixed[k] = max(fixed.get(k, 0), j.get("created") or 0)
    left = []
    for j in failed:
        k = key(j)
        if k[0] == "clip" and k[1] is None:
            continue                                # the clip is gone: nothing to do
        if fixed.get((j["kind"], k), 0) > (j.get("created") or 0):
            continue                                # a newer try of the same task worked
        left.append((j, k))
    groups = {}
    for j, k in left:
        msg = j.get("message") or ""
        why = "sync" if "Sync check failed" in msg else "other"
        groups.setdefault((why, j["kind"]), {})[k] = j      # one entry per moment
    out = []
    for (why, kind), items in groups.items():
        n, what = len(items), FAIL_WHAT.get(kind, "finish")
        ids = sorted({k[1] for k in items if k[0] == "clip"})
        thing = "clip" if ids else "task"
        lead = f"{n} {thing}{'s' if n != 1 else ''} could not {what}"
        if why == "sync":
            out.append({"level": "yellow", "text": f"{lead} because the sound and picture were out of time. "
                                                   f"Fix: re-render {'it' if n == 1 else 'them'} (makes a new copy, old files are kept).",
                        "fix": {"action": "rerender", "clip_ids": ids, "label": f"Re-render {'it' if n == 1 else f'all {n}'}"}})
        else:
            newest = max(items.values(), key=lambda j: j.get("created") or 0)
            reason = (newest.get("message") or "unknown reason").split("\n")[0][:140]
            out.append({"level": "yellow", "text": f"{lead}. Last reason: {reason}",
                        "fix": {"page": "library" if ids else "live", "label": "Open clips" if ids else "See details",
                                "clip_ids": ids}})
    return out


@app.post("/api/home/rerender")
def home_rerender():
    """Home 'Fix this' for clips whose sound was out of time: the same Viral re-render as the Library button."""
    ids = body().get("clip_ids") or []
    if not isinstance(ids, list) or not ids or len(ids) > 50:
        raise store.Bad("No clips to re-render.")
    queued, skipped = 0, 0
    for cid in ids:
        try:
            r = clip_viral(int(cid))
        except Exception:
            skipped += 1
            continue
        if isinstance(r, tuple):                    # bad(): already queued or gone
            skipped += 1
        else:
            queued += 1
    return ok(queued=queued, skipped=skipped)


@app.post("/api/home/welcome")
def home_welcome():
    """The first-run welcome guide: done (or skipped) = don't show it again by itself."""
    store.set_setting("welcome_done", bool(body().get("done", True)))
    return ok()


# ---------------- tools check ----------------
@app.get("/api/doctor")
def get_doctor():
    import doctor
    return ok(**doctor.summary())


# ---------------- settings ----------------
@app.get("/api/settings")
def get_settings():
    return ok(settings={**store.clip_defaults(), "clips_dir": str(store.clips_dir())},
              data_dir=str(store.DATA))


@app.put("/api/settings")
def put_settings():
    d = body()
    s = store.parse_clip_settings(d)
    folder = store.parse_clips_dir(d.get("clips_dir"))
    if worker.current and folder != str(store.clips_dir()):
        raise store.Bad("Wait for the current job to finish before changing the clips folder.")
    for k, v in s.items():
        store.set_setting(k, v)
    store.set_setting("clips_dir", folder)
    return ok()


# ---------------- start ----------------
def already_running():
    try:
        with urllib.request.urlopen(f"http://{HOST}:{PORT}/api/ping", timeout=2) as r:
            return json.loads(r.read()).get("app") == APP_ID
    except Exception:
        return False


def main():
    url = f"http://{HOST}:{PORT}/"
    use_browser = "--browser" in sys.argv
    if already_running():
        print("AI Clipping Studio is already running. Opening it.")
        webbrowser.open(url)
        return
    try:
        server = make_server(HOST, PORT, app, threaded=True)
        import remote
        remote.apply(app, PORT)                   # phone access listeners, only if the owner switched them ON
    except OSError:
        print(f"Port {PORT} is used by another program. Close it or set CLIPSTUDIO_PORT to another number.")
        sys.exit(1)
    if not store.get_setting("facecam_reset_v1"):
        # Stage 4: you asked to start clean. Old boxes are copied to facecams_backup (and the file backup) first.
        gone = store.reset_facecams("one-time clean start for auto facecam (Stage 4)")
        store.set_setting("facecam_reset_v1", True)
        store.log_recovery("job", f"Facecam boxes cleared for a clean start (kept in facecams_backup): "
                                  f"{', '.join(gone) or 'none'}.")
    tied = recovery.tie_children()            # helper programs end with the app, even after a crash
    gone = recovery.sweep_orphans()
    if gone:
        store.log_recovery("startup", f"Ended {len(gone)} helper program(s) left running by the last run: "
                                      + ", ".join(sorted(set(gone))))
    store.log_recovery("startup", "App started." + ("" if tied else " (Could not tie helper programs to the app.)"))
    recovery.NET.start()
    try:
        publish.migrate(None)                 # one time: titles, families, clean names for existing clips
    except Exception as e:
        store.log_recovery("job", f"Library upgrade failed (clips keep their old names): {e}")
    hw = hwprofile.apply_first_start()        # one time: limits picked from this PC's CPU / RAM / disk
    if hw:
        store.log_recovery("startup", f"Hardware detected: {hw[0]}. Limits set: {hw[1]} (change them in Settings).")
    oldcontent.init_db()
    worker.start()                            # re-queues jobs that did not finish
    oldc.start()                              # Clip old content: one item at a time (paused state is remembered)
    livemgr.recover()                         # interrupted recordings, unfinished events, streamers that were on
    avod.start()                              # Auto VOD: continues a VOD that was half-way
    cardthumbs.start()                        # small Library thumbnails, one at a time, when RAM is free
    bfill.start()                             # captions for older clips, only when the PC is idle
    import wordlists
    wordlists.start_learning()                # moment words learned from your own strong clips (every 6 h)
    social_sched.start()                      # Social hub: planned posts, retries (posting is in the light lane)
    try:
        posting_line_v1()                     # old "Approved" clips = In posting line (once)
    except Exception as e:
        print(f"[posting line] {e}")
    if not store.get_setting("channels_v1") and not store.open_jobs("channel_sort"):
        worker.submit("channel_sort", "Suggest channels for existing clips", {}, prio=jobs.LOW)
    threading.Thread(target=update_watch, daemon=True, name="update-watch").start()
    threading.Thread(target=server.serve_forever, daemon=True, name="web").start()
    print(f"AI Clipping Studio running at {url}  (only this PC can open it)")
    print(f"Data folder: {store.DATA}")
    import doctor
    doctor.print_report()                     # says exactly what to install when a tool is missing

    if "--no-window" in sys.argv:
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return
    if not use_browser:
        try:
            import webview
            webview.settings["ALLOW_DOWNLOADS"] = True
            webview.create_window("AI Clipping Studio", url, width=1280, height=820, min_size=(900, 600),
                                  background_color="#0b0b10", confirm_close=True,
                                  minimized="--minimized" in sys.argv)
            webview.start(private_mode=False)
            return                     # window closed = app closes
        except Exception as e:
            print(f"The desktop window could not open ({e}). Opening your browser instead.")
    webbrowser.open(url)
    print("Close this window (or press Ctrl+C) to stop the app.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
