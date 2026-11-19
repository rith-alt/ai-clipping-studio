"""Approved to post (2026-11-19): a tick box per clip, saved in the database, plus two CSV files in
"<clipper folder>\\Approved to post":

  queue.csv       rewritten EVERY time a tick changes: one row per approved clip (clip id, upload-copy file path,
                  title, caption with comment prompt + hashtags, layout, score, posted_to).
  posted_log.csv  YOUR file: add a row (clip_id, account, date) after you post a clip by hand. The studio only reads
                  it, to show "Posted to ..." on the card so nothing gets posted twice.

Nothing is ever posted from the studio.
"""
import csv
import os
import time
from pathlib import Path

import store

QUEUE_COLS = ["clip_id", "upload_file", "title", "caption", "layout", "score", "posted_to"]
LOG_COLS = ["clip_id", "account", "date"]


def folder():
    test = os.environ.get("CLIPSTUDIO_APPROVED_DIR")       # test copies write here, never to the real folder
    return Path(test) if test else store.BASE / "Approved to post"


def queue_file():
    return folder() / "queue.csv"


def log_file():
    return folder() / "posted_log.csv"


def ensure_log():
    """Create the folder and an empty posted_log.csv (header only) so you can see the format. Never overwrites."""
    folder().mkdir(exist_ok=True)
    f = log_file()
    if not f.exists():
        with open(f, "w", newline="", encoding="utf-8-sig") as fh:
            csv.writer(fh).writerow(LOG_COLS)


def posted_map():
    """{clip_id: [{"account", "date"}]} from posted_log.csv. Missing/unreadable file -> {} (never an error)."""
    f = log_file()
    out = {}
    if not f.exists():
        return out
    try:
        with open(f, newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
    except (OSError, UnicodeDecodeError, csv.Error):
        return out
    if not rows:
        return out
    head = [h.strip().lower().replace(" ", "_") for h in rows[0]]
    if "clip_id" in head:
        ci, ai = head.index("clip_id"), head.index("account") if "account" in head else 1
        di = head.index("date") if "date" in head else 2
        body = rows[1:]
    else:                                   # no header row: clip_id, account, date
        ci, ai, di, body = 0, 1, 2, rows
    for r in body:
        if len(r) <= ci:
            continue
        raw = r[ci].strip().lstrip("#")
        if not raw.isdigit():
            continue
        out.setdefault(int(raw), []).append({"account": r[ai].strip() if len(r) > ai else "",
                                             "date": r[di].strip() if len(r) > di else ""})
    return out


def posted_for(c, pmap=None, fam_ids=None):
    """Posts logged for this clip OR any copy of it (captioned copy, upload copy's clip, hook version root)."""
    pmap = posted_map() if pmap is None else pmap
    if not pmap:
        return []
    ids = fam_ids if fam_ids is not None else {x["id"] for x in store.family(c)}
    out = []
    for i in sorted(ids):
        out += pmap.get(i, [])
    return out


def posted_text(posts):
    return "; ".join(f"{p['account'] or '?'}" + (f" ({p['date']})" if p["date"] else "") for p in posts)


def set_approved(cid, on):
    """One tick per moment (2026-11-19, one-card Library): unticking clears every copy of the moment, so a copy
    ticked before the one-card Library can never keep the moment in queue.csv."""
    c = store.clip(cid)
    if on or not c:
        store.set_clip_approved(cid, bool(on))
    else:
        for x in store.family(c):
            if x.get("approved_post"):
                store.set_clip_approved(x["id"], False)
    return write_queue()


def upload_file(c):
    """The upload copy (under 9 MB) of the copy shown on the card (postpack.best_file); else that copy itself.
    2026-11-19: never an OLDER version's upload copy, so queue.csv always matches the card."""
    import postpack
    import publish
    best = postpack.best_file(c)
    order = [best]
    if best.get("variant") == "captions" and best.get("parent_id"):
        par = store.clip(best["parent_id"])           # same version, upload copy noted on it
        if par:
            order.append(par)
    for x in order:
        uc = publish.read_info(x).get("upload_copy") or {}
        if uc.get("file"):
            p = Path(x["path"]).parent / (uc.get("folder") or "Upload copies") / uc["file"]
            if p.exists():
                return str(p), x["id"] == best["id"]
    return str(best["path"]), False


def row_for(c, pmap):
    import postpack
    import publish
    best = postpack.best_file(c)
    t = postpack.texts(c)
    up, _ = upload_file(c)
    lay = (publish.read_info(best).get("layout") or {}).get("used") or (publish.read_info(c).get("layout") or {}).get("used") or ""
    score = c.get("pw_score")
    if score is None:
        score = t.get("score")
    return {"clip_id": c["id"], "upload_file": up, "title": t["title"], "caption": t["ig_caption"], "layout": lay,
            "score": "" if score is None else int(round(float(score))),
            "posted_to": posted_text(posted_for(c, pmap))}


def write_queue():
    """Rewrite queue.csv from the database. Returns {"file", "rows", "warning"}. A file open in Excel is reported,
    never forced."""
    ensure_log()
    pmap = posted_map()
    rows, problems, seen = [], [], set()
    for c in store.approved_clips():
        root = (store.family_root(c) or c)["id"]
        if root in seen:                       # one row per moment (row_for uses the moment's best copy)
            continue
        seen.add(root)
        try:
            rows.append(row_for(c, pmap))
        except Exception as e:                 # one broken clip never blocks the whole queue
            problems.append(f"#{c['id']}: {e}")
    f = queue_file()
    tmp = f.with_name(f"queue.{os.getpid()}.tmp")
    with open(tmp, "w", newline="", encoding="utf-8-sig") as fh:      # utf-8-sig: Excel shows emojis correctly
        w = csv.DictWriter(fh, fieldnames=QUEUE_COLS)
        w.writeheader()
        w.writerows(rows)
    warn = None
    for _ in range(3):
        try:
            os.replace(tmp, f)
            break
        except PermissionError:
            time.sleep(0.4)
    else:
        tmp.unlink(missing_ok=True)
        warn = "queue.csv is open in another program (Excel?). Close it, then tick or untick any box to rewrite it."
    if problems:
        warn = ((warn + " ") if warn else "") + "Skipped: " + "; ".join(problems[:3])
    return {"file": str(f), "rows": len(rows), "warning": warn}
