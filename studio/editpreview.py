"""Editor live preview, drawn with the render's own layout code (2026-11-20).

The editor shows the hook and the captions as small transparent pictures made here with the SAME code that places
them in the final video (viral.headline_layout for the hook, captions_v2.make_ass for the caption lines) and the
same font files, so the preview looks like the render. No video is rendered: one caption line is one small PNG
(a few ms each, made the first time it is shown, kept in memory).
"""
import io
import json
import re

import store
from editsave import _info, _words, clean_of, clean_state, shown

PREVIEW_SCALE = 0.5                  # pictures at half size (the preview is much smaller than 1080 px anyway)
# Measured against real rendered frames (2026-11-20, Anton viral captions, 3 moments): libass draws the letters 2%
# smaller, 13 px lower (at size 202) and 4 px further right than a plain FreeType drawing of the same line.
from captions_v2 import LIBASS_DX, LIBASS_DY, LIBASS_SIZE  # noqa: E402,F401  (moved there: shared with the burn)
_PREV = {}                           # key -> preview data (the last few)
_PNG = {}                            # (key, part) -> PNG bytes


def _anchor(info):
    """Where the viral headline sits for this clip (from its info file, as the layout placed it)."""
    pl = str(((info.get("layout") or {}).get("hook_on_screen") or {}).get("placement", ""))
    m = re.search(r"top at y (\d+)", pl)
    if m:
        return f"y:{m.group(1)}"
    if "under the facecam" in pl.lower():
        return "facecam_below"
    return "facecam_edge" if "facecam" in pl.lower() else "top"


def _new_anchor(anchor):
    """Where a NEW hook goes after Save: the render places it with today's rule (bug 1, 2026-11-26: under the
    facecam panel, never over the face), even when the clip's old hook was burned at the older place."""
    return "facecam_below" if anchor == "facecam_edge" else anchor


def caption_cfg(root, clean, s):
    """The caption settings the caption job will use for this clip after Save (same steps as captions.caption_job)."""
    import captions_v2
    import channels
    import viral
    import viralfx
    look = "viral" if s.get("layout") else viral.look_of_clip(clean)
    ch = channels.style(root.get("channel"), look=look)
    cfg = {**store.caption_settings(), **(ch["captions"] if ch else {})}
    if ch and ch.get("look") == "viral":
        cfg["caption_engine"] = "v2"
    lay = _info(clean).get("layout") or {}
    if lay.get("caption_y"):
        cfg["caption_engine"] = "v2"
        cfg["caption_y"] = int(lay["caption_y"])
        if lay.get("caption_scale") and cfg.get("caption_size"):
            cfg["caption_size"] = round(cfg["caption_size"] * float(lay["caption_scale"]))
    import captions
    captions.apply_caption_pos(cfg, s.get("cap_pos") or (ch or {}).get("cap_pos"))   # same step as the caption job
    if s.get("cap_style") in captions_v2.EFFECTS:
        cfg["caption_engine"], cfg["caption_effect"] = "v2", s["cap_style"]
    fx = viralfx.settings(s.get("fx"))
    cfg.update(fx_keywords=fx["fx_keywords"], fx_emoji=fx["fx_emoji"], fx_key_extra=sorted(viralfx.learned_key_words()))
    return cfg, look


def _hook_geo(text, look, anchor, pos=None):
    import layout
    import viral
    t = layout.hook_text(text or "").strip()
    if not t:
        return None
    return viral.headline_layout(t, anchor if look == "viral" else "top", pos if look == "viral" else None)


def _box(g):
    """Rectangle [x, y, w, h] (1080x1920 px) around a drawn headline, outline included."""
    if not g:
        return None
    pad = g["bw"] + 4
    x0 = min(w["x"] for w in g["words"]) - pad
    x1 = max(w["x"] + w["w"] for w in g["words"]) + pad
    y0 = g["top"] - pad
    y1 = g["top"] + g["block_h"] + pad + round(g["size"] * 0.12)
    return [round(x0), round(y0), round(x1 - x0), round(y1 - y0)]


def preview(c, state):
    """Everything the editor needs to draw the hook and captions like the final video, for this state."""
    import captions_v2
    import hashlib
    root = store.family_root(c) or c
    best = shown(root)
    clean = clean_of(best)
    s = clean_state(c, state, check_range=False)
    ic = _info(clean)
    burned = best["id"] == clean["id"] and best.get("variant") == "captions"   # no copy without captions exists
    words = [] if burned else _words(best, clean)
    cfg, look = caption_cfg(root, clean, s)
    anchor = _anchor(ic)
    import emoji
    sig = json.dumps([root["id"], clean["id"], {k: v for k, v in s.items() if k not in ("start", "end")}, len(words),
                      words[-1]["b"] if words else 0, cfg, anchor, look, emoji.style()], sort_keys=True, default=str)
    key = hashlib.sha1(sig.encode()).hexdigest()[:16]
    if key not in _PREV:
        events, draw = [], None
        if words:
            effect = cfg.get("caption_effect", "pop") if cfg.get("caption_engine", "v2") == "v2" else "pop"
            _, inf = captions_v2.make_ass(words, cfg, effect, events=events)
            draw = inf.get("draw")
        hos = (ic.get("layout") or {}).get("hook_on_screen") or {}
        old = _hook_geo(hos.get("text") or ic.get("hook_used"), look, anchor, hos.get("pos"))
        import channels
        ch_pos = (channels.style(root.get("channel"), look=look) or {}).get("hook_pos")
        new = None if s["hook_off"] else _hook_geo(s["hook"], look, _new_anchor(anchor),
                                                   s.get("hook_pos") or ch_pos)
        _PREV[key] = {"events": events, "draw": draw, "hook": new, "old_hook": old,
                      "cap_s": (cfg.get("caption_pos") or {}).get("s", 1),
                      "approx": cfg.get("caption_engine", "v2") != "v2" or look != "viral"}
        while len(_PREV) > 12:
            gone = next(iter(_PREV))
            _PREV.pop(gone)
            for k in [k for k in _PNG if k[0] == gone]:
                _PNG.pop(k)
    p = _PREV[key]
    band = None
    if p["draw"]:
        h = round(p["draw"]["size"] * 2.8)
        band = {"top": (p["events"][0]["y"] if p["events"] else 1400) - h // 2, "h": h}
    hb = _box(p["hook"])
    return {"key": key, "events": [{"a": e["a"], "b": e["b"]} for e in p["events"]], "band": band,
            "hook": {"top": hb[1], "h": hb[3], "anim": bool(p["hook"]["anim"]), "box": hb,
                     "pos": _hook_eff(p["hook"], hb)} if hb else None,
            "cap": _cap_box(p), "old_hook_box": _box(p["old_hook"]), "burned": burned, "approx": p["approx"]}


def _hook_eff(g, hb):
    """Where the hook is now as {x, y, s}: the editor moves / resizes from here."""
    s = (g.get("pos") or {}).get("s", 1)
    return {"x": round((hb[0] + hb[2] / 2) / 1080, 5), "y": round((hb[1] + hb[3] / 2) / 1920, 5), "s": s}


def _cap_box(p):
    """The caption lines' box (widest line, 1080x1920 px) and where they are as {x, y, s}, for the editor's
    move / resize frame. None without caption lines."""
    import captions_v2
    d, evs = p.get("draw"), p.get("events") or []
    if not d or not evs:
        return None
    size, widest = d["size"], 0.0
    for ev in evs:
        w = 0.0
        for part in ev["parts"]:
            w += (captions_v2.line_width(d["family"], size * part["scale"], part["t"]) or len(part["t"]) * size * .55)
        w += (len(ev["parts"]) - 1) * size * 0.25
        widest = max(widest, w)
    x, y = evs[0].get("x", 540), evs[0]["y"]
    pad = d["outline"] + 6
    h = size * captions_v2.REF_CAP * 1.3 + 2 * pad      # capital letters (+ the pop-in growth) and the outline
    return {"box": [round(x - widest / 2 - pad), round(y - h / 2), round(widest + 2 * pad), round(h)],
            "pos": {"x": round(x / 1080, 4), "y": round(y / 1920, 4), "s": p.get("cap_s", 1)}}


def _png(im):
    b = io.BytesIO()
    im.save(b, "PNG", compress_level=3)
    return b.getvalue()


def _rgb(hx, a=255):
    hx = str(hx or "FFFFFF").lstrip("#")
    return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), a)


def caption_png(key, i):
    """One caption line as a transparent picture (the band around its line), drawn as libass draws it:
    same font file and size rule, faux bold, outline under all letters, current word / key words coloured."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    import captions_v2
    if (key, i) in _PNG:
        return _PNG[(key, i)]
    p = _PREV.get(key)
    if not p or not p["draw"] or not (0 <= i < len(p["events"])):
        return None
    d, ev, S = p["draw"], p["events"][i], PREVIEW_SCALE
    size = d["size"]
    bold = captions_v2._em(d["family"])[1]              # libass: ascent+descent = the font size; faux bold widening
    W, H = round(1080 * S), round(round(size * 2.8) * S)
    # same places as the burn (captions_v2.line_layout): words, and the colour emoji pictures
    items, x0, base, spots = captions_v2.line_layout(d, ev, S)
    effect = d["effect"]
    edge = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    de = ImageDraw.Draw(edge)
    for part, f, px, wd in items:                         # 1) outlines (and the box) under every word
        if part["kind"] == "hidden":
            continue
        fb = max(0, round(bold * size * part["scale"] * S / 2))
        ol = round(d["outline"] * part["scale"] * S)
        pos = (x0 + px, base)
        if effect == "box" and part["kind"] == "active":
            bb = de.textbbox(pos, part["t"], font=f, anchor="ls", stroke_width=fb)
            pad = round(d["box_pad"] * S)
            de.rectangle([bb[0] - pad, bb[1] - pad, bb[2] + pad, bb[3] + pad], fill=_rgb(d["hi"]))
            continue
        if effect == "glow" and part["kind"] == "active":
            ol = round((d["outline"] + 4) * S)
        if d["shadow"]:
            sh = max(1, round(d["shadow"] * S))
            de.text((pos[0] + sh, pos[1] + sh), part["t"], font=f, anchor="ls", fill=(0, 0, 0, 140),
                    stroke_width=fb + ol, stroke_fill=(0, 0, 0, 140))
        de.text(pos, part["t"], font=f, anchor="ls", fill=_rgb(d["edge"]), stroke_width=fb + ol,
                stroke_fill=_rgb(d["edge"]))
    if effect == "glow":
        edge = edge.filter(ImageFilter.GaussianBlur(2.5 * S))
    im = Image.alpha_composite(Image.new("RGBA", (W, H), (0, 0, 0, 0)), edge)
    dt = ImageDraw.Draw(im)
    for part, f, px, wd in items:                         # 2) the letters on top
        if part["kind"] == "hidden":
            continue
        fb = max(0, round(bold * size * part["scale"] * S / 2))
        col = d["text"] if part["kind"] == "plain" else \
            d["on_box"] if (effect == "box" and part["kind"] == "active") else d["hi"]
        dt.text((x0 + px, base), part["t"], font=f, anchor="ls", fill=_rgb(col), stroke_width=fb, stroke_fill=_rgb(col))
    import emoji
    for sp in spots:                                      # 3) colour emoji (the same pictures the burn overlays)
        em_im = emoji.image(sp["e"], sp["px"])
        if em_im is not None:
            im.alpha_composite(em_im, (round(sp["x"]), round(sp["y"])))
    _PNG[(key, i)] = _png(im)
    return _PNG[(key, i)]


def hook_png(key):
    """The new hook as a transparent picture, drawn like ffmpeg drawtext draws it in the render."""
    from PIL import Image, ImageDraw, ImageFont
    import viral
    if (key, "hook") in _PNG:
        return _PNG[(key, "hook")]
    p = _PREV.get(key)
    g = p and p["hook"]
    if not g:
        return None
    S = PREVIEW_SCALE
    bx = _box(g)
    im = Image.new("RGBA", (round(1080 * S), round(bx[3] * S)), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    f = ImageFont.truetype(g["font"], round(g["size"] * S))
    import emoji
    for w in g["words"]:
        for r in w.get("parts") or [{"t": w["t"], "x": w["x"]}]:
            if "e" in r:                                  # the same emoji picture the render overlays
                em = emoji.image(r["e"], r["px"] * S)
                if em is not None:
                    im.alpha_composite(em, (round(r["x"] * S), round((r["y"] - bx[1]) * S)))
                continue
            dr.text((r["x"] * S, (w["y"] - bx[1]) * S), r["t"], font=f, anchor="la",
                    fill=viral.YELLOW if w["key"] else "#FFFFFF", stroke_width=round(g["bw"] * S), stroke_fill="#000000")
    _PNG[(key, "hook")] = _png(im)
    return _PNG[(key, "hook")]


# ===================== a short preview copy WITHOUT the hook (2026-11-21) =====================
# The copy the editor plays has the old hook burned into its first seconds. Before, the editor hid it under a
# blurred box. Now, when you change or move the hook, the PC makes (once per version, one small job) the first
# seconds of the clip again from the recording with the SAME layout but no hook. The editor plays that piece
# under the new hook while the hook is on screen, so you see the new hook exactly as the final video will show it.
# Only for live clips (the recording is on this PC). The piece is checked against the real clip (a frame just after
# the hook must match); if it does not match, it is thrown away and the editor says so.
NOHOOK_EXTRA = 0.8                   # seconds after the hook (for the check frame)
NOHOOK_KEEP = 24                     # keep at most this many pieces


def _nohook_dir():
    d = store.DATA / "edpreview"
    d.mkdir(parents=True, exist_ok=True)
    return d


def nohook_file(clean):
    from pathlib import Path
    try:
        stamp = int(Path(clean["path"]).stat().st_mtime)
    except OSError:
        stamp = 0
    return _nohook_dir() / f"nohook_{int(clean['id'])}_{stamp}.mp4"


def _hook_seconds(clean):
    hos = (_info(clean).get("layout") or {}).get("hook_on_screen") or {}
    try:
        return float(hos.get("seconds") or 3)
    except (TypeError, ValueError):
        return 3.0


def nohook_status(clean):
    """For the editor: {"state": ready | making | failed | none | unsupported, "url", "dur", "why"}."""
    root = store.family_root(clean) or clean
    lay = _info(clean).get("layout") or {}
    if not (lay.get("hook_on_screen") or {}).get("text"):
        return {"state": "unsupported", "why": "this copy has no hook burned in"}
    if root.get("kind") != "live" or not (_info(clean).get("source") or {}).get("segments"):
        return {"state": "unsupported", "why": "only clips from a live recording on this PC"}
    f = nohook_file(clean)
    if f.exists():
        return {"state": "ready", "url": f"/edpreview/nohook/{int(clean['id'])}.mp4",
                "dur": round(_hook_seconds(clean) + NOHOOK_EXTRA, 2)}
    for j in store.open_jobs("edit_nohook"):
        if j["params"].get("clip_id") == clean["id"]:
            return {"state": "making"}
    bad = f.with_suffix(".failed.txt")
    if bad.exists():
        return {"state": "failed", "why": bad.read_text("utf-8", "replace")[:300]}
    return {"state": "none"}


def nohook_request(worker, c):
    """Queue the small job (once). Returns the new status."""
    root = store.family_root(c) or c
    clean = clean_of(shown(root))
    st = nohook_status(clean)
    if st["state"] == "none":
        worker.submit("edit_nohook", f"Editor preview without the old hook: {clean['id']}", {"clip_id": clean["id"]})
        st = {"state": "making"}
    return st


def _small_gray(path, t):
    import subprocess
    import jobs
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1", "-vf",
                        "scale=54:96,format=gray", "-f", "rawvideo", "-"], capture_output=True, timeout=60,
                       creationflags=jobs.NO_WINDOW)
    return r.stdout if len(r.stdout) == 54 * 96 else None


def nohook_job(worker, jid, p):
    """The editor's no-hook preview piece (see above). Light: a few seconds, fast settings, temp files only."""
    import os
    import channels
    import jobs
    import layout
    import live
    import viral
    from pathlib import Path
    clean = store.clip(p["clip_id"])
    if not clean:
        raise jobs.Fail("That clip is gone.")
    root = store.family_root(clean) or clean
    out = nohook_file(clean)
    if out.exists():
        return "done", "Already made.", {}
    info = _info(clean)
    src = info.get("source") or {}
    segs = src.get("segments") or []
    if root.get("kind") != "live" or not segs:
        raise jobs.Fail("Only clips from a live recording on this PC can get this preview.")
    for x in segs:
        f = Path(x["path"])
        if not f.exists() or f.stat().st_size < x["end"]:
            raise jobs.Fail("The recording this clip came from was deleted.")
    lay = info.get("layout") or {}
    hook_s = _hook_seconds(clean)
    dur = min(float(src.get("dur") or 99), hook_s + NOHOOK_EXTRA)
    look = viral.look_of_clip(clean)
    style = channels.style(root.get("channel"), look=look) or None
    pick = lay.get("layout_pick") or None
    if pick and pick.get("layout") in (None, "auto"):
        pick = None
    if not pick and look == "viral" and lay.get("used") in ("viral", "viral_full"):
        pick = {"layout": "viral", "why": "same as the clip", "by": "editor preview"}
    for old in sorted(_nohook_dir().glob(f"nohook_{int(clean['id'])}_*")):
        old.unlink(missing_ok=True)                       # an older piece of this clip (its file changed)
    piece = out.with_name(f"piece_{jid}.{'mp4' if segs[0].get('format') == 'fmp4' else 'ts'}")
    tmp = out.with_name(f"tmp_{jid}.mp4")
    try:
        worker.step(jid, "Editor preview: copying the first seconds out of the recording...")
        live.copy_segments(segs, piece)
        # the clip's OWN facecam box (bug 4, 2026-11-26): the streamer's box may have been moved since this clip
        # was made; the current box gave a different facecam crop (measured: face part 48.9, gameplay 0.6 / 255)
        args, _ = layout.for_streamer(root["streamer"], "", style, source=piece, start=float(src.get("pre") or 0),
                                      dur=dur, pick=pick, face_box=lay.get("facecam_box") or None)
        args = list(args)
        for flag, val in (("-preset", "ultrafast"), ("-crf", "26")):
            if flag in args:
                args[args.index(flag) + 1] = val
        inp, args = jobs.exact_cut(piece, float(src.get("pre") or 0), dur, args)
        worker.step(jid, "Editor preview: making the first seconds without the hook...")
        code, lines = worker.run(jid, ["ffmpeg", "-y", "-loglevel", "error", *inp, *args, str(tmp)],
                                 step="Preview: ")
        if code != 0 or not tmp.exists():
            raise jobs.Fail("Making the preview failed. " + jobs.last_error(lines))
        t_chk = min(dur - 0.15, hook_s + 0.3)                # a frame after the hook: must look like the real clip
        a, b = _small_gray(tmp, t_chk), _small_gray(clean["path"], t_chk)
        if not a or not b:
            raise jobs.Fail("The preview could not be checked against the clip.")
        diff = sum(abs(x - y) for x, y in zip(a, b)) / len(a)
        if diff > 14:
            n = len(a) * lay.get("top_px", 0) // 1920 if lay.get("top_px") else 0
            part = ""
            if n:                                         # which part differs: facecam panel or gameplay
                top = sum(abs(x - y) for x, y in zip(a[:n], b[:n])) / n
                bot = sum(abs(x - y) for x, y in zip(a[n:], b[n:])) / max(1, len(a) - n)
                part = f"; facecam part {top:.0f}, gameplay part {bot:.0f}"
            raise jobs.Fail(f"The preview did not match the clip (difference {diff:.0f}{part}), so it is not used.")
        os.replace(tmp, out)
    except jobs.Fail as e:
        out.with_suffix(".failed.txt").write_text(str(e), "utf-8")
        raise
    finally:
        piece.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)
    pieces = sorted(_nohook_dir().glob("nohook_*.mp4"), key=lambda f: f.stat().st_mtime)
    for f in pieces[:-NOHOOK_KEEP]:
        f.unlink(missing_ok=True)                         # our own small preview pieces only (never clips)
    return "done", f"Editor preview without the old hook is ready (checked: difference {diff:.0f}).", {}
