"""Post pack (Stage 5C): thumbnails, platform texts, <clip>_postpack.txt, and the "Ready to post" folder.

Local only. Texts come from the clip's own title/description/hashtags (made from the transcript and chat, see
publish.py) and are never posted anywhere: you copy them by hand.
"""
import json
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

import jobs
import store

THUMB_W, THUMB_H = 1080, 1920
SAMPLES = 14
IG_MAX = 2200
YT_TITLE_MAX = 100


def settings():
    return {"thumb_title": store.get_setting("thumb_title", True),
            "postpack_auto": store.get_setting("postpack_auto", True)}


# ---------------- which file of a family ----------------
def best_file(c):
    """The copy to post: the captioned copy of the newest version if there is one, else the newest version."""
    root = store.family_root(c) or c
    import editsave
    fam = [x for x in store.family(root) if Path(x["path"]).exists() and not editsave.is_removed(x)]
    caps = [x for x in fam if x["variant"] == "captions"]
    if caps:
        return max(caps, key=lambda x: x["id"])
    return max(fam, key=lambda x: x["id"]) if fam else root


def clean_source(c):
    """A copy WITHOUT burned captions (thumbnails must not be covered by caption text)."""
    root = store.family_root(c) or c
    import editsave
    fam = [x for x in store.family(root) if Path(x["path"]).exists() and x["variant"] != "captions"
           and not editsave.is_removed(x)]
    return max(fam, key=lambda x: x["id"]) if fam else root


# ---------------- thumbnails ----------------
def _font_path(style):
    import channels
    name = None
    if style:
        ch = channels.channel(style.get("channel")) if style.get("channel") else None
        name = (ch or {}).get("hook_font")
    f = channels.FONTS.get(name or "", (None,))[0] if name else None
    cands = []
    if f:
        cands.append(Path(f) if (":" in f or f.startswith("/")) else Path("C:/Windows/Fonts") / f)
    cands += [store.BASE / "studio" / "fonts" / "Anton-Regular.ttf", Path("C:/Windows/Fonts/impact.ttf"),
              Path("C:/Windows/Fonts/arialbd.ttf")]
    return next((p for p in cands if p.exists()), None)


def score_frames(paths, hook_until=3.0, times=None):
    """Score small frames: not black/blank, sharp, good brightness, face or clear action. Returns sorted list."""
    import cv2
    import numpy as np
    out = []
    det = None
    try:
        import facecam_auto
        if facecam_auto.available()[0]:
            det = facecam_auto._detector(270, 480)
    except Exception:
        det = None
    prev = None
    for i, p in enumerate(paths):
        img = cv2.imread(str(p))
        if img is None:
            continue
        img = cv2.resize(img, (270, 480))
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        mean, std = float(g.mean()), float(g.std())
        sharp = float(cv2.Laplacian(g, cv2.CV_64F).var())
        face = 0
        if det is not None:
            _, faces = det.detect(img)
            face = 0 if faces is None else len(faces)
        motion = float(np.abs(g.astype(np.int16) - prev.astype(np.int16)).mean()) if prev is not None else 0.0
        prev = g
        t = times[i] if times else i
        why = []
        if mean < 35 or mean > 225 or std < 18:
            s = -1.0
            why.append("too dark/bright or blank")
        else:
            s = min(1.0, sharp / 400) * 0.4 + (1 - abs(mean - 120) / 120) * 0.2 + min(1.0, std / 60) * 0.15 \
                + (0.15 if face else 0) + min(1.0, motion / 25) * 0.1
            why.append(f"sharp {sharp:.0f}, brightness {mean:.0f}, contrast {std:.0f}" + (", face" if face else "")
                       + (f", action {motion:.0f}" if motion > 8 else ""))
        out.append({"i": i, "t": t, "score": round(s, 3), "why": "; ".join(why)})
    return sorted(out, key=lambda x: -x["score"])


def draw_title(jpg, text, style):
    """Big short title in the channel's hook font/colour, in the upper third (above the TikTok/Shorts UI zone)."""
    from PIL import Image, ImageDraw, ImageFont
    fp = _font_path(style)
    img = Image.open(jpg).convert("RGB")
    d = ImageDraw.Draw(img)
    words = text.upper().split()
    size = 120
    while size >= 60:
        font = ImageFont.truetype(str(fp), size) if fp else ImageFont.load_default()
        lines, cur = [], ""
        for w in words:
            t = (cur + " " + w).strip()
            if d.textlength(t, font=font) <= THUMB_W - 120:
                cur = t
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        if len(lines) <= 3:
            break
        size -= 10
    lines = lines[:3]
    colour = (style or {}).get("hook_color") or "#FFFFFF"
    y = int(THUMB_H * 0.12)
    for ln in lines:
        w = d.textlength(ln, font=font)
        d.text(((THUMB_W - w) / 2, y), ln, font=font, fill=colour, stroke_width=max(6, size // 12), stroke_fill="black")
        y += int(size * 1.15)
    img.save(jpg, quality=92)


def short_title(c):
    t = (c.get("title") or "").strip() or f"{c['streamer']} clip"
    t = re.sub(r'^[^:]{1,30}:\s*', "", t) if len(t) > 40 else t   # 'Streamer: "quote"' -> the quote
    t = t.strip('"“” ')
    words = t.split()
    out = ""
    for w in words:
        if len(out) + len(w) + 1 > 28:
            break
        out = (out + " " + w).strip()
    return out or t[:28]


def make_thumbs(worker, jid, c):
    """3 thumbnail candidates (1080x1920 JPG) next to the clip. Returns the list with reasons."""
    import channels
    src_c = clean_source(c)
    src = Path(src_c["path"])
    dur = src_c.get("duration") or jobs.ffprobe(src).get("duration") or 0
    if dur < 2:
        raise jobs.Fail("The clip is too short for thumbnails.")
    root = store.family_root(c) or c
    style = channels.style(root.get("channel"))
    tmp = src.with_name(f"piece_th_{jid}")
    tmp.mkdir(exist_ok=True)
    try:
        lo = 3.2 if dur > 8 else 0.5                 # the hook text is on screen for the first 3 s
        times = [round(lo + (dur - lo - 0.5) * k / (SAMPLES - 1), 2) for k in range(SAMPLES)]
        smalls = []
        for k, t in enumerate(times):
            f = tmp / f"s{k:02d}.jpg"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1",
                            "-vf", "scale=270:480", str(f)], capture_output=True, creationflags=jobs.NO_WINDOW)
            if f.exists():
                smalls.append((f, t))
        ranked = score_frames([f for f, _ in smalls], times=[t for _, t in smalls])
        picks = []
        for r in ranked:
            if r["score"] < 0:
                continue
            if all(abs(r["t"] - p["t"]) >= 2.5 for p in picks):
                picks.append(r)
            if len(picks) == 3:
                break
        if not picks:
            picks = ranked[:1]
        stem = Path(c["path"]).stem.replace("_cap", "")
        out = []
        title = short_title(root)
        for n, pk in enumerate(picks, 1):
            jpg = src.with_name(f"{stem}_thumb{n}.jpg")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{pk['t']:.2f}", "-i", str(src),
                            "-frames:v", "1", "-vf", f"scale={THUMB_W}:{THUMB_H}", "-q:v", "2", str(jpg)],
                           capture_output=True, creationflags=jobs.NO_WINDOW)
            if not jpg.exists():
                continue
            if settings()["thumb_title"] and title:
                draw_title(jpg, title, style)
            out.append({"file": jpg.name, "t": pk["t"], "score": pk["score"], "why": pk["why"],
                        "title": title if settings()["thumb_title"] else ""})
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- texts ----------------
def hashtags_for(c, platform):
    tags = [t for t in re.findall(r"#\w+", c.get("hashtags") or "")]
    seen, out = set(), []
    for t in tags:
        if t.lower() not in seen and t.lower() not in ("#shorts", "#reels", "#twitch", "#twitchclips"):
            seen.add(t.lower())
            out.append(t)
    lang = store.streamer_language(c.get("streamer")) if c.get("streamer") else "en"
    ltag = {"hi": "#hindi", "hinglish": "#hinglish", "te": "#telugu", "ta": "#tamil", "kn": "#kannada",
            "ml": "#malayalam", "bn": "#bengali", "mr": "#marathi", "gu": "#gujarati", "pa": "#punjabi"}.get(lang)
    for fill in ("#gaming", "#clips"):            # always 3-5 hashtags in total
        if len(out) < 2 and fill not in seen:
            seen.add(fill)
            out.append(fill)
    out = out[:3 if ltag else 4]
    if ltag and ltag.lower() not in seen:
        out.append(ltag)
    out.append("#Shorts" if platform == "yt" else "#reels")
    return out[:5]


def texts(c, checked=True):
    """Title, YouTube Shorts title/description, Instagram caption, hashtags. Truthful: from the clip's own data.
    checked=False gives the old unchecked texts (before/after comparisons only)."""
    import publish
    root = store.family_root(c) or c
    info = publish.read_info(root)
    title = (root.get("title") or "").strip() or f"{root['streamer']} clip"
    if len(title) > 60 and root.get("title_src") not in ("manual", "pasted"):
        import viral                                # never cut with "...": a complete short title instead
        title = viral.short_title(root)
    disp = info.get("streamer_display_name") or root["streamer"]
    link = info.get("vod_link") or info.get("source_stream_link") or (
        f"https://www.twitch.tv/{root['streamer']}" if root.get("streamer") else "")
    credit = f"Clip from {disp}'s stream" + (f": {link}" if link else "")
    desc = (root.get("description") or "").strip()
    first = desc.split("\n")[0][:200] if desc else ""
    yt_tags, ig_tags = hashtags_for(root, "yt"), hashtags_for(root, "ig")
    yt_title = title if len(title) <= YT_TITLE_MAX else title[:YT_TITLE_MAX]
    has_caps = any(x["variant"] == "captions" for x in store.family(root))
    pw = info.get("post_worthy") or {}
    prompt = pw.get("comment_prompt") or "What would you have done here? 👇"
    try:                                            # a "Comments" hook comes with its matching comment prompt
        import hooks_v4
        bi = publish.read_info(best_file(root)) if best_file(root)["id"] != root["id"] else info
        paired = hooks_v4.paired_prompt(((bi.get("layout") or {}).get("hook_on_screen") or {}).get("text")
                                        or bi.get("hook_used") or info.get("hook_used"))
        if paired:
            prompt = paired
    except Exception as e:
        print(f"[postpack] paired comment prompt skipped: {e}")
    sit_line = ""
    try:
        import situation
        if situation.enabled():                         # the situation in one or two sentences (not the hook)
            s = situation.read(root)
            sit_line = situation.caption(s)
            if prompt == (pw.get("comment_prompt") or "What would you have done here? 👇"):   # no paired prompt
                prompt = situation.question(s)
    except Exception as e:
        print(f"[postpack] situation caption skipped: {e}")
    if sit_line and not first:
        first = sit_line
    save = "Save this for when you play 📌" if root.get("channel") == 3 else ""     # Secrets clips
    if not checked:                                 # the texts exactly as made before 2026-11-26
        yt_desc = "\n".join(x for x in (first, prompt, save or None, "", credit,
                                        "Used with permission." + (" Captions are automatic." if has_caps else ""), "",
                                        " ".join(yt_tags)) if x is not None)
        ig = "\n".join(x for x in (title, sit_line or None, prompt, save or None, "", credit, "Used with permission.", "",
                                    " ".join(ig_tags)) if x is not None)
        return {"title": title, "yt_title": yt_title, "yt_description": yt_desc, "ig_caption": ig[:IG_MAX],
                "hashtags": " ".join(yt_tags), "hashtags_ig": " ".join(ig_tags), "credit": credit, "link": link,
                "comment_prompt": prompt, "save_line": save, "score": pw.get("score"), "score_label": pw.get("label"),
                "situation_caption": sit_line}
    # 2026-11-26: every text is cleaned, scored and checked (textcheck: our rules + instagram-agent-skill ideas, MIT);
    # a text that fails is rewritten or simplified and checked again before it is used anywhere.
    try:
        import textcheck
        out = textcheck.build(root, info, {"title": title, "first": first, "sit": sit_line, "prompt": prompt, "save": save,
                                           "disp": disp, "link": link, "has_caps": has_caps, "yt_tags": yt_tags, "ig_tags": ig_tags})
    except Exception as e:                            # the checker must never stop posting packs: old texts, marked unchecked
        print(f"[postpack] text check failed, unchecked texts used: {e}")
        out = texts(c, checked=False)
        out["text_check"] = {"ok": False, "scores": {}, "problems": {"checker": [f"the text check could not run ({e})"]}}
        return out
    out.pop("_report", None)
    out.update(score=pw.get("score"), score_label=pw.get("label"), situation_caption=out.get("situation_caption", sit_line))
    return out


def write_txt(c, pack=None):
    b = best_file(c)
    t = texts(c)
    pack = pack or {}
    lines = ["POST PACK (nothing is posted automatically: copy these by hand)", "",
             f"Clip file: {Path(b['path']).name}", f"Thumbnail: {pack.get('chosen_file') or 'N/A'}", "",
             "== YouTube Shorts ==", f"Title: {t['yt_title']}", "Description:", t["yt_description"], "",
             "== Instagram Reels ==", "Caption:", t["ig_caption"], "",
             f"Hashtags: {t['hashtags']}", f"Credit: {t['credit']}", "",
             f"Comment prompt (pin it as the first comment): {t['comment_prompt']}"]
    if t.get("save_line"):
        lines.append(f"Save line: {t['save_line']}")
    if t.get("score") is not None:
        lines.append(f"Post-worthy score: {t['score']} ({t['score_label']})")
    f = Path(b["path"]).with_name(Path(b["path"]).stem + "_postpack.txt")
    f.write_text("\n".join(lines), "utf-8")
    return f


# ---------------- the job + after-clip hook ----------------
def postpack_job(worker, jid, p):
    import publish
    c = store.clip(p["clip_id"])
    if not c:
        raise jobs.Fail("That clip is gone.")
    root = store.family_root(c) or c
    t0 = time.time()
    worker.step(jid, "Picking 3 thumbnail frames...")
    thumbs = make_thumbs(worker, jid, root)
    info = publish.read_info(root)
    pack = {"thumbs": thumbs, "chosen": 0, "chosen_file": thumbs[0]["file"] if thumbs else None,
            "made_at": datetime.now().isoformat(timespec="seconds"), "seconds": round(time.time() - t0, 1)}
    info["post_pack"] = pack
    publish.write_info(root["path"], info)
    f = write_txt(root, pack)
    return "done", f"Post pack: {len(thumbs)} thumbnails + {f.name} ({time.time() - t0:.0f} s).", {}


def after_clip(worker, cid):
    """New ORIGINAL clips get a post pack (low priority). Copies share their original's pack."""
    c = store.clip(cid)
    if not c or c.get("parent_id") or not settings()["postpack_auto"]:
        return
    if any(j["params"].get("clip_id") == cid for j in store.open_jobs("postpack")):
        return
    worker.submit("postpack", f"Post pack: {Path(c['path']).name}", {"clip_id": cid}, prio=jobs.LOW)


def pack_of(c):
    import publish
    root = store.family_root(c) or c
    return publish.read_info(root).get("post_pack"), root


def thumb_path(c, n=None):
    pack, root = pack_of(c)
    if not pack or not pack.get("thumbs"):
        return None
    k = pack.get("chosen", 0) if n is None else n
    if not 0 <= k < len(pack["thumbs"]):
        return None
    f = Path(root["path"]).with_name(pack["thumbs"][k]["file"])
    if not f.exists():                           # the family moved folders after the pack was made
        hits = list(Path(root["path"]).parent.glob(pack["thumbs"][k]["file"]))
        f = hits[0] if hits else f
    return f if f.exists() else None


def choose_thumb(c, n):
    import publish
    pack, root = pack_of(c)
    if not pack or not 0 <= n < len(pack.get("thumbs") or []):
        raise store.Bad("No such thumbnail.")
    info = publish.read_info(root)
    info["post_pack"]["chosen"] = n
    info["post_pack"]["chosen_file"] = pack["thumbs"][n]["file"]
    publish.write_info(root["path"], info)
    write_txt(root, info["post_pack"])


# ---------------- review queue: Ready to post ----------------
def ready_folder(c):
    import channels
    root = store.family_root(c) or c
    ch = channels.channel(root.get("channel")) if root.get("channel") else None
    import publish
    name = publish.slug(ch["name"], 30) if ch else "unsorted"
    return store.clips_dir() / "Ready to post" / datetime.now().strftime("%Y-%m-%d") / name


def to_ready(c):
    """Copy the clip to post, its chosen thumbnail and the text file into Ready to post\\<date>\\<channel>\\.
    Copies only (the Library keeps its files). Never overwrites."""
    b = best_file(c)
    dest = ready_folder(c)
    dest.mkdir(parents=True, exist_ok=True)
    pack, _ = pack_of(c)
    txt = write_txt(c, pack)
    made = []
    for f in [Path(b["path"]), thumb_path(c), txt]:
        if not f or not f.exists():
            continue
        target = jobs.free_path(dest / f.name) if f.suffix == ".mp4" else dest / f.name
        k = 2
        while target.exists():
            target = dest / f"{f.stem}_{k}{f.suffix}"
            k += 1
        shutil.copy2(f, target)
        made.append(target.name)
    return dest, made
