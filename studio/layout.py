"""Clip layouts for every clip the studio cuts (live and VOD). chat-clips-safe.mjs is not changed.

  split   40/60 (2026-11-19): top 40% (1080x768) = the streamer's facecam, cropped from the saved/detected box to
          that shape; bottom 60% (1080x1152) = gameplay, scaled to fill and cropped at the focus point. Never
          stretched. Hook just under the face, captions on the calmer part of the gameplay (off the face and the
          centre action). Made by build_v2("split"); clips made before keep their old 1/3 look (nothing re-rendered).
  blur    The whole gameplay frame, full width, over a blurred background. Also used automatically when
          "split" is chosen but the streamer has no facecam box yet.
  centre  The original look: centre crop of the 16:9 frame to 9:16 (same filter as the script).
Nothing is ever stretched. The lower-middle area (about y 1300-1600) is kept free for captions (later stage).
"""
import store

W, H = 1080, 1920
FONT = "C\\:/Windows/Fonts/arialbd.ttf"          # same font as the script
CAPTION_AREA = {"y": 1300, "h": 300, "note": "kept empty for captions (later stage)"}
NAMES = {"split": "Split", "blur": "Blurred", "centre": "Centre crop", "viral": "Viral",
         "viral_full": "Viral (no facecam box: gameplay fills the frame)", "face": "Face-follow"}


def even(v):
    return max(2, int(round(v / 2)) * 2)


SPLIT_TOP = 768                   # Split 40/60: facecam 1080x768 over gameplay 1080x1152 (only Split uses this)


def top_px(cfg):
    return SPLIT_TOP                  # Split is always 40/60 now (the old % setting is no longer used)


def fit_shape(face, aspect_px):
    """Make the box exactly the panel shape (in pixels) around its centre, staying inside the frame.
    Used when 'keep panel shape' was ticked, so there are never blurred side strips."""
    sw, sh = face.get("src_w") or 1920, face.get("src_h") or 1080
    x, y, w, h = face["x"] * sw, face["y"] * sh, face["w"] * sw, face["h"] * sh
    cx, cy = x + w / 2, y + h / 2
    area = w * h
    w = (area * aspect_px) ** 0.5            # same area, panel shape
    h = w / aspect_px
    if w > sw:
        w, h = sw, sw / aspect_px
    if h > sh:
        h, w = sh, sh * aspect_px
    x = min(max(0, cx - w / 2), sw - w)
    y = min(max(0, cy - h / 2), sh - h)
    return {"x": x / sw, "y": y / sh, "w": w / sw, "h": h / sh}


def _panel(src, w, h, mode, out):
    """Fill a w x h panel from stream [src] without stretching.
    cover: centre crop to the panel shape.  fit: whole picture, blurred copy of itself behind it."""
    if mode == "cover":
        return (f"[{src}]crop='min(iw,ih*{w}/{h})':'min(ih,iw*{h}/{w})',"
                f"scale={w}:{h},setsar=1[{out}]")
    sw, sh = even(w / 8), even(h / 8)        # blur a tiny copy: much cheaper on a weak CPU
    return (f"[{src}]split=2[{out}_a][{out}_b];"
            f"[{out}_a]crop='min(iw,ih*{w}/{h})':'min(ih,iw*{h}/{w})',scale={sw}:{sh},boxblur=6:2,"
            f"scale={w}:{h},eq=brightness=-0.08,setsar=1[{out}_bg];"
            f"[{out}_b]scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1[{out}_fg];"
            f"[{out}_bg][{out}_fg]overlay=(W-w)/2:(H-h)/2[{out}]")


def hook_text(hook):
    return (hook or "").replace("'", "").replace(":", "").replace("\\", "").replace("%", "").upper()


def _area_crop(ga):
    """crop filter for the real game area (borders/overlay frames removed), even sizes."""
    return (f"crop=w=trunc(iw*{ga['w']:.4f}/2)*2:h=trunc(ih*{ga['h']:.4f}/2)*2:"
            f"x=trunc(iw*{ga['x']:.4f}/2)*2:y=trunc(ih*{ga['y']:.4f}/2)*2")


def build(cfg, face, hook, style=None, prof=None):
    """cfg: store.layout_settings(). face: saved facecam row (x,y,w,h 0..1 of the frame) or None.
    prof: the streamer's layout profile (layoutprof.usable) or None.
    Returns (filter_complex, info dict). The video output label is [vout].
    Layout order: the channel's preference > the streamer's profile > the global setting."""
    style = style or {}
    prof = prof or {}
    if style.get("look") == "viral":
        return build_viral(face, hook, style, prof)
    if prof.get("layout") in ("split", "blur", "centre") and not style.get("layout"):
        cfg = {**cfg, "layout": prof["layout"]}
    if style.get("layout"):
        cfg = {**cfg, "layout": style["layout"]}       # the channel's layout preference
    ga = prof.get("game_area")
    focus = float(prof.get("focus_x", 0.5) or 0.5)
    want = cfg["layout"]
    used = want
    note = ""
    if want == "split" and face and face.get("flag"):
        flag = face["flag"]
        face = None
        used = "blur"
        note = (f"Facecam box FLAGGED, so it is not used ({flag}). Confirm or redraw it on the Streamers page "
                "(Facecam box button). This clip uses the Blurred layout.")
    if want == "split" and not face and not note:
        used = "blur"
        note = ("No facecam box saved for this streamer, so this clip uses the Blurred layout. "
                "Draw the box on the Streamers page (Facecam box button) to get the Split layout.")
    if used == "split":                                 # Split 40/60 (same builder as the per-clip layouts)
        graph, info = build_v2("split", face, hook, style, prof)
        info["requested"] = want
        return graph, info
    top_h = top_px(cfg)
    parts = []
    box = None
    if used == "centre":
        if ga or prof:
            pre = f"{_area_crop(ga)}," if ga else ""
            parts.append(f"[0:v]{pre}crop='min(iw,ih*9/16)':ih:x='(iw-min(iw,ih*9/16))*{focus:.2f}',"
                         f"scale=1080:1920,setsar=1[base]")
        else:
            parts.append("[0:v]crop=ih*9/16:ih,scale=1080:1920[base]")     # exactly the original look
    elif used == "blur":
        if ga:
            parts.append(f"[0:v]{_area_crop(ga)}[gsrc]")
            parts.append(_panel("gsrc", W, H, "fit", "base"))
        else:
            parts.append(_panel("0:v", W, H, "fit", "base"))
    else:
        bot_h = H - top_h
        box = {k: float(face[k]) for k in ("x", "y", "w", "h")}
        if face.get("keep_shape"):
            box = fit_shape({**box, "src_w": face.get("src_w"), "src_h": face.get("src_h")}, W / top_h)
        x, y, w, h = box["x"], box["y"], box["w"], box["h"]
        if ga:
            parts.append(f"[0:v]split=2[cam_src][game_full];[game_full]{_area_crop(ga)}[game_src]")
        else:
            parts.append("[0:v]split=2[cam_src][game_src]")
        parts.append(f"[cam_src]crop=w=iw*{w:.5f}:h=ih*{h:.5f}:x=iw*{x:.5f}:y=ih*{y:.5f}[cam_raw]")
        # keep_shape: box already has the panel shape, so 'fit' fills it fully (no strips)
        parts.append(_panel("cam_raw", W, top_h, "fit", "cam"))
        if cfg["gameplay"] == "crop" and prof:
            parts.append(f"[game_src]crop='min(iw,ih*{W}/{bot_h})':'min(ih,iw*{bot_h}/{W})':"
                         f"x='(iw-min(iw,ih*{W}/{bot_h}))*{focus:.2f}',scale={W}:{bot_h},setsar=1[game]")
        else:
            parts.append(_panel("game_src", W, bot_h, "cover" if cfg["gameplay"] == "crop" else "fit", "game"))
        parts.append("[cam][game]vstack=inputs=2[base]")

    safe = hook_text(hook)
    hook_reason = ""
    if safe:
        hf, hook_reason = hook_filter(safe, used, cfg, style, top_h)
        parts.append(f"[base]{hf}[vout]")
    else:
        parts.append("[base]null[vout]")

    info = {"requested": want, "used": used, "size": f"{W}x{H}", "note": note, "caption_area": CAPTION_AREA}
    if used == "split":
        info.update(top_px=top_h, bottom_px=H - top_h, gameplay=cfg["gameplay"], hook_position=cfg["hook_pos"],
                    facecam_box={k: round(v, 4) for k, v in box.items()},
                    keep_panel_shape=bool(face.get("keep_shape")))
    if safe:
        info["hook_on_screen"] = {"text": safe, "seconds": 3, "placement": hook_reason,
                                  **({"pos": hook_pos_of(style)} if hook_pos_of(style) else {})}
    if prof:
        info["layout_profile"] = {"status": prof.get("status"), "layout": prof.get("layout"), "game_area": ga,
                                  "focus_x": focus, "note": prof.get("note", "")}
    if style.get("channel"):
        info["channel_style"] = {"channel": style["channel"], "name": style.get("name"),
                                 "hook_font": style.get("hook_fontfile"), "hook_color": style.get("hook_color"),
                                 "layout_preference": style.get("layout") or "default"}
    return ";".join(parts), info


def build_viral(face, hook, style, prof):
    """Viral layout: facecam box -> 1080x640 on top (cropped to that shape, never stretched), gameplay -> 1080x1280
    (fills the height, cropped sideways at the focus slider). No facecam box: gameplay fills 1080x1920. No blur."""
    import viral
    ga = prof.get("game_area")
    focus = float(prof.get("focus_x", 0.5) or 0.5)
    note = ""
    if face and face.get("flag"):
        note = (f"Facecam box FLAGGED, so it is not used ({face['flag']}). Confirm or redraw it on the Streamers page. "
                "This clip shows the gameplay full screen.")
        face = None
    elif not face:
        note = ("No facecam box saved for this streamer, so the gameplay fills the whole frame. Draw the box on the "
                "Streamers page (Facecam box button) to get the facecam on top.")
    pre = f"{_area_crop(ga)}," if ga else ""

    def cover(src, w, h, out):
        cw, ch = f"min(iw,ih*{w}/{h})", f"min(ih,iw*{h}/{w})"
        return (f"[{src}]{pre if src != 'cam_raw' else ''}crop=w='{cw}':h='{ch}':x='(iw-{cw})*{focus:.2f}':"
                f"y='(ih-{ch})/2',scale={w}:{h}:flags=lanczos,setsar=1[{out}]")
    parts, box = [], None
    if face:
        box = fit_shape({**{k: float(face[k]) for k in ("x", "y", "w", "h")},
                         "src_w": face.get("src_w"), "src_h": face.get("src_h")}, W / viral.TOP_H)
        parts.append("[0:v]split=2[cam_src][game_src]")
        parts.append(f"[cam_src]crop=w=iw*{box['w']:.5f}:h=ih*{box['h']:.5f}:x=iw*{box['x']:.5f}:y=ih*{box['y']:.5f},"
                     f"crop=w='min(iw,ih*{W}/{viral.TOP_H})':h='min(ih,iw*{viral.TOP_H}/{W})',"
                     f"scale={W}:{viral.TOP_H}:flags=lanczos,setsar=1[cam]")
        parts.append(cover("game_src", W, viral.BOT_H, "game"))
        parts.append("[cam][game]vstack=inputs=2[base]")
        used = "viral"
    else:
        parts.append(cover("0:v", W, H, "base"))
        used = "viral_full"
    safe = hook_text(hook)
    info = {"requested": "viral", "used": used, "look": "viral", "size": f"{W}x{H}", "note": note,
            "caption_area": {"y": viral.CAPTION_Y, "note": "Viral captions: lower part of the gameplay"},
            "gameplay": "fill height, cropped sideways at focus", "focus_x": focus}
    if box:
        info.update(top_px=viral.TOP_H, bottom_px=viral.BOT_H, facecam_box={k: round(v, 4) for k, v in box.items()})
    if safe:
        hp = viral.clean_pos((style or {}).get("hook_pos"))
        hf, why = viral.headline_filter(safe, "facecam_below" if used == "viral" else "top", hp)
        parts.append(f"[base]{hf}[vout]")
        info["hook_on_screen"] = {"text": safe, "seconds": 3, "placement": why,
                                  "neutral": viral.is_neutral(safe), **({"pos": hp} if hp else {})}
    else:
        parts.append("[base]null[vout]")
    if prof:
        info["layout_profile"] = {"status": prof.get("status"), "layout": prof.get("layout"), "game_area": ga,
                                  "focus_x": focus, "note": prof.get("note", "")}
    info["channel_style"] = {"channel": style.get("channel"), "name": style.get("name"), "look": "viral",
                             "hook_font": style.get("hook_fontfile"), "hook_color": "white + yellow key word"}
    return ";".join(parts), info


# ===================== layouts v2 (post-worthy, 2026-11-19): one layout per clip, picked from its signals ==========
V2 = ("reaction", "spectacle", "cinematic", "blur2", "centretop", "split")
NAMES.update({"reaction": "Reaction", "spectacle": "Spectacle", "cinematic": "Cinematic", "blur2": "Blurred",
              "centretop": "Centre-top"})
REACT_TOP = 960                   # Reaction: facecam 1080x960 (half the screen) over gameplay 1080x960
BUBBLE, BUBBLE_X, BUBBLE_Y = 300, 40, 190     # Spectacle: rounded facecam bubble, top-left (right side = app buttons)
FIT_H = 608                       # a 16:9 picture 1080 wide is 608 tall
CT_Y = 300                        # Centre-top: gameplay starts here


def _cover(src, w, h, out, pre="", focus=0.5):
    cw, ch = f"min(iw,ih*{w}/{h})", f"min(ih,iw*{h}/{w})"
    return (f"[{src}]{pre}crop=w='{cw}':h='{ch}':x='(iw-{cw})*{focus:.2f}':y='(ih-{ch})/2',"
            f"scale={w}:{h}:flags=lanczos,setsar=1[{out}]")


def _cam(face, aspect, out, w, h):
    box = fit_shape({**{k: float(face[k]) for k in ("x", "y", "w", "h")},
                     "src_w": face.get("src_w"), "src_h": face.get("src_h")}, aspect)
    return box, (f"[cam_src]crop=w=iw*{box['w']:.5f}:h=ih*{box['h']:.5f}:x=iw*{box['x']:.5f}:y=ih*{box['y']:.5f},"
                 f"crop=w='min(iw,ih*{w}/{h})':h='min(ih,iw*{h}/{w})',scale={w}:{h}:flags=lanczos,setsar=1[{out}]")


def _round_alpha(size, r):
    c = size / 2
    return (f"format=yuva444p,geq=lum='lum(X,Y)':cb='cb(X,Y)':cr='cr(X,Y)':"
            f"a='if(lte(hypot(max(0,abs(X-{c})-{c - r}),max(0,abs(Y-{c})-{c - r})),{r}),255,0)'")


def quiet_y(rows, y0, y1, cands):
    """Caption height: of the candidate heights, the one where the gameplay moves least (rows = motion per picture
    row of the source, measured for this clip). The panel y0..y1 shows the source's full height."""
    # cands[0] = preferred: ABOVE the player character. In third-person games the character sits in the lower middle
    # and barely moves on screen (the world moves around it), so motion alone cannot find it. The upper spot is
    # kept unless the gameplay there is far busier (3x + 4: e.g. an explosion up there; passing scenery is normal) than the lower spot.
    if not rows:
        return cands[0], f"y {cands[0]} (above the character; motion by row not measured)"
    n = len(rows)
    ms = []
    for y in cands:
        fr = (y - y0) / max(1, y1 - y0)
        a, b = max(0, int((fr - 0.07) * n)), min(n, int((fr + 0.07) * n) + 1)
        ms.append(sum(rows[a:b]) / max(1, b - a))
    k = 0 if ms[0] <= min(ms) * 3 + 4 else ms.index(min(ms))
    checked = ", ".join(f"y {y} motion {m:.1f}" for y, m in zip(cands, ms))
    return cands[k], (f"y {cands[k]}: " + ("above the character, calm enough" if k == 0 else
                                            "the upper area is busy (action there), so lower") + f" ({checked})")


def prompt_text(t):
    """Comment prompt for drawtext: letters, numbers and simple punctuation only (no emoji: the font has none)."""
    import re as _re
    t = _re.sub(r"[^A-Za-z0-9 ?!.\-]", "", (t or "").replace("'", "")).strip()
    return _re.sub(r"\s+", " ", t)[:44]


def build_v2(kind, face, hook, style, prof, extra=None):
    """Reaction / Spectacle / Cinematic / Blurred / Centre-top. Never stretched (crops keep the shape, fits keep the
    whole picture). Hook (first 3 s) and captions go where this layout has free space: never on the face or the
    gameplay's centre. Returns (graph, info); info['caption_y'] tells the caption step where to put the captions."""
    import viral
    extra = extra or {}
    ga = prof.get("game_area")
    focus = float(prof.get("focus_x", 0.5) or 0.5)
    pre = f"{_area_crop(ga)}," if ga else ""
    note = ""
    if face and face.get("flag"):
        note = f"Facecam box flagged ({face['flag']}), so no facecam in this clip."
        face = None
    if kind == "reaction" and not face:
        kind = "cinematic"
        note = (note + " " if note else "") + "Reaction layout needs a clear facecam: Cinematic used instead."
    if kind == "split" and not face:
        kind = "cinematic"
        note = (note + " " if note else "") + "Split 40/60 needs a usable facecam: Cinematic used instead."
    parts, box, game_box = [], None, None
    cap_y, cap_scale, hook_anchor, keep = 1450, 1.0, f"y:{int(H * 0.08)}", ""
    rows = extra.get("rows")
    cap_why = ""
    if kind == "split":
        bot = H - SPLIT_TOP
        parts.append("[0:v]split=2[cam_src][game_src]")
        box, cf = _cam(face, W / SPLIT_TOP, "cam", W, SPLIT_TOP)       # cropped from the box, never stretched
        parts.append(cf)
        parts.append(_cover("game_src", W, bot, "game", pre, focus))   # fills 1080x1152, cropped at the focus
        parts.append("[cam][game]vstack=inputs=2[base]")
        game_box = {"y": round(SPLIT_TOP / H, 4), "h": round(bot / H, 4)}
        cap_y, cap_why = quiet_y(rows, SPLIT_TOP, H, [1060, 1540])
        hook_anchor = f"y:{SPLIT_TOP + 30}"
        keep = (f"face: top 40% (y 0-{SPLIT_TOP}); hook just under it; gameplay y {SPLIT_TOP}-{H} cropped at focus "
                f"{focus:.2f}; captions at {cap_why}")
    elif kind == "reaction":
        parts.append("[0:v]split=2[cam_src][game_src]")
        box, cf = _cam(face, W / REACT_TOP, "cam", W, REACT_TOP)
        parts.append(cf)
        parts.append(_cover("game_src", W, H - REACT_TOP, "game", pre, focus))
        parts.append("[cam][game]vstack=inputs=2[base]")
        cap_y, cap_why = quiet_y(rows, REACT_TOP, H, [1360, 1600])
        hook_anchor = f"y:{REACT_TOP + 30}"
        keep = f"face: top half (y 0-960); hook just under it; captions on the gameplay at {cap_why}"
    elif kind == "spectacle":
        if face:
            parts.append("[0:v]split=2[cam_src][game_src]")
            box, cf = _cam(face, 1.0, "cam_sq", BUBBLE, BUBBLE)
            parts.append(cf)
            parts.append(f"[cam_sq]{_round_alpha(BUBBLE, 56)}[bub]")
            ring = BUBBLE + 12
            parts.append(f"color=c=white:s={ring}x{ring},{_round_alpha(ring, 62)}[ring]")
            parts.append("[ring][bub]overlay=6:6:shortest=1[bubr]")
            parts.append(_cover("game_src", W, H, "game", pre, focus))
            parts.append(f"[game][bubr]overlay={BUBBLE_X}:{BUBBLE_Y}:shortest=1[base]")
            cap_y, cap_why = quiet_y(rows, 0, H, [1020, 1450])
            keep = f"facecam bubble top-left (y {BUBBLE_Y}-{BUBBLE_Y + BUBBLE + 12}); hook below it; captions at {cap_why}"
            hook_anchor = f"y:{BUBBLE_Y + BUBBLE + 50}"
        else:
            parts.append(_cover("0:v", W, H, "base", pre, focus))
            note = (note + " " if note else "") + "No clear facecam: Spectacle without the bubble."
            cap_y, cap_why = quiet_y(rows, 0, H, [640, 1450])
            keep = f"gameplay full screen; hook at the top; captions at {cap_why}"
    elif kind == "cinematic":
        parts.append(_cover("0:v", W, H, "base", pre, focus))
        cap_y, cap_why = quiet_y(rows, 0, H, [640, 1450])
        keep = f"gameplay full screen, no facecam; hook at the top margin; captions at {cap_why}"
    elif kind == "blur2":
        game_box = {"y": round((H - FIT_H) / 2 / H, 4), "h": round(FIT_H / H, 4)}
        if ga:
            parts.append(f"[0:v]{_area_crop(ga)}[gsrc]")
            parts.append(_panel("gsrc", W, H, "fit", "base"))
        else:
            parts.append(_panel("0:v", W, H, "fit", "base"))
        cap_y = int((H + FIT_H) / 2 + 150)
        keep = f"whole 16:9 frame uncropped (y {(H - FIT_H) // 2}-{(H + FIT_H) // 2}); hook above it, captions below it"
    elif kind == "centretop":
        game_box = {"y": round(CT_Y / H, 4), "h": round(FIT_H / H, 4)}
        sw, sh = even(W / 8), even(H / 8)
        parts.append("[0:v]split=2[bg_src][fg_src]")
        parts.append(f"[bg_src]{pre}crop='min(iw,ih*{W}/{H})':'min(ih,iw*{H}/{W})',scale={sw}:{sh},boxblur=6:2,"
                     f"scale={W}:{H},eq=brightness=-0.22,setsar=1[bg]")
        parts.append(f"[fg_src]{pre}scale={W}:{FIT_H}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                     f"setsar=1[fg]")
        parts.append(f"[bg][fg]overlay=(W-w)/2:{CT_Y}[base0]")
        pt = prompt_text(extra.get("comment_prompt"))
        if pt:
            import channels
            ff = channels.hook_fontfile(viral.FONTS[viral.font_name()][0])
            parts.append(f"[base0]drawtext=fontfile='{ff}':text='{pt}':fontsize=58:fontcolor=0xFFD400:borderw=5:"
                         f"bordercolor=black:x=(w-text_w)/2:y=1540:enable='gte(t,3)'[base]")
        else:
            parts.append("[base0]null[base]")
        hook_anchor, cap_y, cap_scale = f"y:{CT_Y + FIT_H + 40}", 1250, 1.2
        keep = (f"gameplay y {CT_Y}-{CT_Y + FIT_H}; lower part free: hook, large captions (y 1250) and the comment "
                "prompt (y 1540, after the hook)")
    safe = hook_text(hook)
    info = {"requested": kind, "used": kind, "look": "viral", "size": f"{W}x{H}", "note": note,
            "caption_area": {"y": cap_y, "note": "captions placed by this layout"}, "caption_y": cap_y,
            "caption_scale": cap_scale, "focus_x": focus, "keeps_clear": keep}
    if game_box:
        info["game_box"] = game_box
    if box:
        info["facecam_box"] = {k: round(v, 4) for k, v in box.items()}
    if kind == "split":
        info.update(top_px=SPLIT_TOP, bottom_px=H - SPLIT_TOP, split="40/60")
    if safe:
        hp = viral.clean_pos((style or {}).get("hook_pos"))
        hf, why = viral.headline_filter(safe, hook_anchor, hp)
        parts.append(f"[base]{hf}[vout]")
        info["hook_on_screen"] = {"text": safe, "seconds": 3, "placement": why, "neutral": viral.is_neutral(safe),
                                  **({"pos": hp} if hp else {})}
    else:
        parts.append("[base]null[vout]")
    if prof:
        info["layout_profile"] = {"status": prof.get("status"), "layout": prof.get("layout"), "game_area": ga,
                                  "focus_x": focus, "note": prof.get("note", "")}
    info["channel_style"] = {"channel": (style or {}).get("channel"), "name": (style or {}).get("name"),
                             "look": "viral", "hook_font": (style or {}).get("hook_fontfile")}
    return ";".join(parts), info


def hook_pos_of(style):
    """Hook position/size set in the editor (or the channel's default), Viral look only. None = the layout's place."""
    if not style or style.get("look") != "viral":
        return None
    import viral
    return viral.clean_pos(style.get("hook_pos"))


def hook_filter(hook, used, cfg, style=None, top_h=None):
    """drawtext filter for the hook (first 3 s) and the reason for its position."""
    style = style or {}
    if style.get("look") == "viral":
        import viral
        return viral.headline_filter(hook_text(hook), "facecam_below" if used == "viral" else "top",
                                     viral.clean_pos(style.get("hook_pos")))
    import emoji
    safe = emoji.strip(hook_text(hook))      # the old Classic look draws letters only (no colour emoji there)
    top_h = top_h or top_px(cfg)
    # 72 like the VOD clips for short hooks, smaller for long ones so they fit 1080 px (Arial Bold ~0.62 x size)
    size = max(36, min(72, int(1000 / (0.62 * max(1, len(safe))))))
    if store.get_setting("hook_engine", "v2") == "v2":
        import hooks_v2
        ypos, reason = hooks_v2.placement(used, cfg, top_h)
    else:                                   # classic positions (kept so you can switch back)
        if used != "split":
            ypos, reason = "h*0.12", "classic: 12% from the top"
        elif cfg["hook_pos"] == "facecam_top":
            ypos, reason = "40", "classic: top of the facecam"
        else:
            ypos, reason = f"{top_h}-text_h-14", "classic: on the divider"
    font, colour = style.get("hook_fontfile") or FONT, (style.get("hook_color") or "#FFFFFF").replace("#", "0x")
    return (f"drawtext=fontfile='{font}':text='{safe}':fontsize={size}:fontcolor={colour}:borderw=6:"
            f"bordercolor=black:x=(w-text_w)/2:y={ypos}:enable='lt(t,3)'"), reason


def ffmpeg_args(cfg, face, hook, style=None, loud=None, prof=None, pick=None, extra=None):
    """The middle part of an ffmpeg command: filter + maps + the same encode settings as the script.
    pick: {"layout", "why", ...} = one layout chosen for this clip (layouts v2); None = the old rules."""
    kind = (pick or {}).get("layout")
    kind = "blur2" if kind == "blur" else kind
    if kind in V2:
        graph, info = build_v2(kind, face, hook, style or {}, prof or {}, extra)
    elif kind == "viral":
        graph, info = build(cfg, face, hook, {**(style or {}), "look": "viral"}, prof)
    else:
        graph, info = build(cfg, face, hook, style, prof)
    if pick:
        info["layout_pick"] = {k: pick.get(k) for k in ("layout", "why", "by")}
        made = "blur" if info.get("used") == "blur2" else info.get("used")
        if made and made != pick.get("layout") and info.get("note"):     # no usable facecam: show what was made
            info["layout_pick"] = {**info["layout_pick"], "layout": made, "picked": pick.get("layout"),
                                   "why": f"{pick.get('why')}; {info['note']}"}
    return ["-filter_complex", graph, "-map", "[vout]", "-map", "0:a:0?", "-map_chapters", "-1",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-threads", str(store.get_setting("ffmpeg_threads", 4)),
            *loudness_args(info, loud), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"], info


def measure_loudness(source, start=0.0, dur=None):
    """First loudnorm pass (audio only, ~1-2 s): the measured values make the second pass exact (linear)."""
    import json as _json
    import subprocess
    import jobs
    if not store.get_setting("loud_norm", True):
        return None
    target, tp = float(store.get_setting("loud_target", -14)), float(store.get_setting("loud_tp", -1.5))
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{start:.2f}", "-i", str(source)]
    if dur:
        cmd += ["-t", f"{dur:.2f}"]
    cmd += ["-vn", "-af", f"loudnorm=I={target:g}:TP={tp - 0.5:g}:LRA=11:print_format=json", "-f", "null", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=180,
                           creationflags=jobs.NO_WINDOW)
        txt = r.stderr[r.stderr.rindex("{"):r.stderr.rindex("}") + 1]
        m = _json.loads(txt)
        if float(m["input_i"]) < -70:          # silence: nothing to normalise
            return None
        return m
    except Exception:
        return None


def loudness_args(info=None, m=None):
    """Final loudness: about -14 LUFS with a -1.5 dB true-peak limit (Shorts/Reels level). Setting, on by default.
    With measured values (two-pass) the gain is exact. The peak target is set 0.5 dB lower and a limiter follows,
    because the AAC encoder adds a little peak."""
    if not store.get_setting("loud_norm", True):
        if info is not None:
            info["loudness"] = "not normalised (setting off)"
        return []
    target = float(store.get_setting("loud_target", -14))
    tp = float(store.get_setting("loud_tp", -1.5))
    if m:
        f = (f"loudnorm=I={target:g}:TP={tp - 0.5:g}:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
             f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
        if info is not None:
            info["loudness"] = (f"two-pass: measured {m['input_i']} LUFS / peak {m['input_tp']} dB -> about {target:g} "
                                f"LUFS, true-peak limit {tp:g} dB")
    else:
        f = f"loudnorm=I={target:g}:TP={tp - 0.5:g}:LRA=11"
        if info is not None:
            info["loudness"] = f"one-pass: about {target:g} LUFS, true-peak limit {tp:g} dB"
    lim = 10 ** ((tp - 0.5) / 20)
    return ["-af", f"{f},alimiter=limit={lim:.3f}:level=false,aresample=48000", "-ar", "48000"]


def auto_on():
    return bool(store.get_setting("layout_auto", True))


def for_streamer(name, hook, style=None, source=None, start=0.0, dur=30.0, pick=None, extra=None, face_box=None):
    """Current settings + this streamer's saved facecam box (+ a channel's look: hook font/colour, layout).
    With source: before a Split clip is made, 3 frames of that exact moment are checked for a face inside the box;
    an empty box (camera hidden/off/moved) gives the Blurred layout for this clip, with the reason.
    face_box: use THIS facecam box (the one saved in an existing clip's info) instead of the streamer's current
    one, and skip the face check: the editor's no-hook preview must look exactly like the clip it plays (bug 4)."""
    if style is None:
        import channels
        style = channels.style(None)          # Unsorted: the "Unsorted look" setting (Viral by default)
    if style and style.get("hook_mode") == "none" and not style.get("hook_forced"):
        hook = ""
    try:                                          # a "Comments" hook always gets its matching comment prompt
        import hooks_v4
        paired = hooks_v4.paired_prompt(hook)
        if paired:
            extra = {**(extra or {}), "comment_prompt": paired}
    except Exception as e:
        print(f"[layout] paired comment prompt skipped: {e}")
    viral_look = bool(style and style.get("look") == "viral")
    cfg = layout_settings_now()
    face = dict(face_box) if face_box else store.facecam(name)
    check = None
    try:
        import layoutprof
        prof = layoutprof.usable(name)
    except Exception:
        prof = None
    if pick is None and viral_look and source and auto_on() and not (prof and prof.get("layout") == "face"):
        try:                                      # one layout per clip, from what happens in it
            import postworthy
            pm = postworthy.plan_moment(source, start, dur, name, channel=(style or {}).get("channel"))
            pick = {"layout": pm["layout"], "why": pm["why"], "by": "auto (picture + sound of this moment)"}
            extra = {"comment_prompt": pm["comment_prompt"], "rows": pm.get("rows"), **(extra or {})}
        except Exception as e:
            print(f"[layout] auto pick failed, old rules used: {e}")
    if pick and pick.get("layout") == "face" and source:
        try:
            import facefollow                   # chosen for THIS clip: talking head / two people
            args, info = facefollow.for_streamer(name, hook, style, source, start, dur, prof)
            info["layout_pick"] = pick
            return args, info
        except Exception as e:
            print(f"[layout] face-follow failed, normal rules used: {e}")
            pick = None
    if prof and prof.get("layout") == "face" and not (style or {}).get("layout") and not pick:
        try:
            import facefollow                   # talking / vlog creators: crop follows the face
            return facefollow.for_streamer(name, hook, style, source, start, dur, prof)
        except ImportError:
            prof = {**prof, "layout": "blur"}
    want = (style or {}).get("layout") or (prof or {}).get("layout") or cfg["layout"]
    still = None
    if viral_look and source and hook and not style.get("hook_forced"):
        import viral
        import channels
        m = viral.source_motion(source, start, dur, face)
        if m is not None and m < channels.STILL:          # menu / lobby / scoreboard: no hype headline
            new = style.get("_neutral_hook") or viral.neutral_hook(name)
            still = {"motion": m, "from": hook_text(hook), "to": new,
                     "why": f"almost still picture (key-frame change {m} < {channels.STILL}): neutral headline"}
            hook = new
            style = {**style, "_neutral_hook": new}
        else:
            still = {"motion": m, "why": "picture moves: headline kept"}
    if source and face and not face_box and not face.get("flag") and (want == "split" or viral_look or pick):
        try:
            import facecam_auto
            ok, why = facecam_auto.box_has_face(source, face, start, dur)
        except Exception as e:
            ok, why = None, f"not checked ({e})"
        check = {"face_in_box": ok, "why": why}
        if ok is False:
            face = {**face, "flag": f"this clip only: {why}"}
    if pick and source and pick.get("layout") in ("reaction", "spectacle", "cinematic") and not (extra or {}).get("rows"):
        try:                                      # where the action is, so the captions stay off it
            import postworthy
            extra = {**(extra or {}), "rows": (postworthy.picture(postworthy.grey_frames(source, start, dur)) or {}).get("rows")}
        except Exception as e:
            print(f"[layout] motion by row not measured: {e}")
    loud = measure_loudness(source, start, dur) if source else None
    args, info = ffmpeg_args(cfg, face, hook, style, loud, prof, pick, extra)
    if check:
        info["facecam_check"] = check
    if still:
        info["still_check"] = still
    return args, info


def layout_settings_now():
    return store.layout_settings()
