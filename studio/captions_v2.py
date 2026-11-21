"""Captions v2: karaoke-style captions (the spoken word is highlighted as it is said).

Adapted from OpenShorts `subtitles.py` (generate_ass, line_fitter, _font_metric, _dim_hex_color, the caption
presets), MIT License, Copyright (c) 2024 OpenShorts. See THIRD_PARTY_NOTICES.md. Changed for this studio:
whisper.cpp word times ({"w","a","b","p"}), a 1080x1920 canvas, our caption area (centre y 1450, inside the
platform safe zone), per-channel font/colours/size/effect, fonts from studio\\fonts or Windows. Local only.

Looks ("effects"):
  pop      the spoken word grows a little and turns the highlight colour (default)
  reveal   like pop, and words appear only when they are said
  box      the spoken word sits on a solid box in the highlight colour
  glow     the spoken word gets a coloured glow
  oneword  one big word at a time
  clean    no outline, soft shadow, sentence case, the other words slightly dimmed
Every caption block is ONE line: words are measured with the real font (Pillow) so a line never wraps.
"""
import json
import os
import re
import struct
from pathlib import Path

FONT_DIR = Path(__file__).resolve().parent / "fonts"
WIN_FONTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
# family name -> font file used by libass (bold where the style asks for bold)
FONT_FILES = {
    "Anton": FONT_DIR / "Anton-Regular.ttf",
    "Montserrat ExtraBold": FONT_DIR / "Montserrat-ExtraBold.ttf",
    "Archivo Black": FONT_DIR / "ArchivoBlack-Regular.ttf",
    "Arial": WIN_FONTS / "arialbd.ttf",
    "Arial Black": WIN_FONTS / "ariblk.ttf",
    "Impact": WIN_FONTS / "impact.ttf",
    "Georgia": WIN_FONTS / "georgiab.ttf",
    "Segoe UI Black": WIN_FONTS / "seguibl.ttf",
    "Bahnschrift": WIN_FONTS / "bahnschrift.ttf",
    "Trebuchet MS": WIN_FONTS / "trebucbd.ttf",
    "Verdana": WIN_FONTS / "verdanab.ttf",
    "Noto Sans Devanagari": FONT_DIR / "NotoSansDevanagari-Bold.ttf",
    "Noto Sans Telugu": FONT_DIR / "NotoSansTelugu-Bold.ttf",
    "Noto Sans Tamil": FONT_DIR / "NotoSansTamil-Bold.ttf",
    "Noto Sans Kannada": FONT_DIR / "NotoSansKannada-Bold.ttf",
    "Noto Sans Malayalam": FONT_DIR / "NotoSansMalayalam-Bold.ttf",
    "Noto Sans Bengali": FONT_DIR / "NotoSansBengali-Bold.ttf",
    "Noto Sans Gujarati": FONT_DIR / "NotoSansGujarati-Bold.ttf",
    "Noto Sans Gurmukhi": FONT_DIR / "NotoSansGurmukhi-Bold.ttf",
    "Noto Naskh Arabic": FONT_DIR / "NotoNaskhArabic-Bold.ttf",
}
EFFECTS = {"pop": "Pop: spoken word grows + highlight colour", "reveal": "Reveal: words appear as they are said",
           "box": "Box: spoken word on a coloured box", "glow": "Glow: spoken word in colour with a soft dark glow",
           "oneword": "One big word at a time", "clean": "Clean: no outline, soft shadow, sentence case",
           "viral": "Viral: 2-3 bold words, each pops in as it is said, current word yellow"}
W, H = 1080, 1920
CAPTION_Y = 1450                 # same caption area as the classic captions
SAFE_BOTTOM = 0.80               # TikTok / Shorts / Reels cover the bottom ~20% with their own buttons and text
SIDE_MARGIN = 70
_metrics = {}


def _font_metric(family):
    """(Pillow font at 1000 px, em as a fraction of the ASS font size, faux-bold widening per glyph) or None.
    libass sizes a face so that usWinAscent + usWinDescent spans the ASS font size (OpenShorts' measurement)."""
    if family in _metrics:
        return _metrics[family]
    metric = None
    path = FONT_FILES.get(family)
    try:
        if path and path.exists() and path.suffix.lower() == ".ttf":
            from PIL import ImageFont
            data = path.read_bytes()
            tables = {}
            for i in range(struct.unpack(">H", data[4:6])[0]):
                tag, _, offset, _ = struct.unpack(">4sIII", data[12 + 16 * i:28 + 16 * i])
                tables[tag] = offset
            upem = struct.unpack(">H", data[tables[b"head"] + 18:tables[b"head"] + 20])[0]
            os2 = tables[b"OS/2"]
            weight = struct.unpack(">H", data[os2 + 4:os2 + 6])[0]
            asc, desc = struct.unpack(">HH", data[os2 + 74:os2 + 78])
            em = upem / float(asc + desc)
            metric = (ImageFont.truetype(str(path), 1000), em, em / 64.0 if weight < 550 else 0.0)
    except Exception:
        metric = None
    _metrics[family] = metric
    return metric


REF_CAP = 1466 / 2288           # Arial Bold: capital-letter height as a share of the ASS font size
_caps = {}


def visual_scale(family):
    """Size factor so capital letters are as tall as Arial Bold's at the same setting. Fonts with tall line metrics
    (Anton, Montserrat) otherwise come out much smaller than the number suggests (measured: 77% and 70%)."""
    if family in _caps:
        return _caps[family]
    k = 1.0
    path = FONT_FILES.get(family)
    try:
        if path and path.exists() and path.suffix.lower() == ".ttf":
            data = path.read_bytes()
            tables = {}
            for i in range(struct.unpack(">H", data[4:6])[0]):
                tag, _, offset, _ = struct.unpack(">4sIII", data[12 + 16 * i:28 + 16 * i])
                tables[tag] = offset
            o = tables[b"OS/2"]
            if struct.unpack(">H", data[o:o + 2])[0] >= 2:
                cap = struct.unpack(">h", data[o + 88:o + 90])[0]
                asc, desc = struct.unpack(">HH", data[o + 74:o + 78])
                if cap > 0:
                    k = max(0.8, min(1.6, REF_CAP / (cap / (asc + desc))))
    except Exception:
        k = 1.0
    _caps[family] = k
    return k


def line_width(family, size, text):
    m = _font_metric(family)
    if not m:
        return None
    font, em, bold = m
    return (font.getlength(text) / 1000.0 * em + len(text) * bold) * size


def fitter(family, size, upper, grow, pad, cx=None):
    """fits(list of words) -> True if they stay on ONE line of the 1080 px frame. None if the font cannot be measured.
    cx: centre of the line when you moved the captions sideways (the line must still fit on both sides of it)."""
    if _font_metric(family) is None:
        return None
    room = W - 2 * SIDE_MARGIN if cx is None else 2 * max(120, min(cx, W - cx) - SIDE_MARGIN + 30)
    budget = min(W - 2 * SIDE_MARGIN, room) * 0.97 - 2 * pad

    def fits(words):
        if len(words) < 2:
            return True
        shown = [w.upper() if upper else w for w in words]
        widest = max(line_width(family, size, w) for w in shown)
        return line_width(family, size, " ".join(shown)) + grow * widest <= budget

    fits.budget = budget
    return fits


def _hex(c, fallback="FFFFFF"):
    c = str(c or "").lstrip("#")
    return c.upper() if re.fullmatch(r"[0-9A-Fa-f]{6}", c) else fallback


def ass_colour(c, opacity=1.0):
    c = _hex(c)
    alpha = round((1 - max(0.0, min(1.0, opacity))) * 255)
    return f"&H{alpha:02X}{c[4:6]}{c[2:4]}{c[0:2]}"


def inline_colour(c):
    c = _hex(c)
    return f"&H{c[4:6]}{c[2:4]}{c[0:2]}&"


def dim(c, opacity):
    """Dimmed colour by scaling RGB (alpha dimming looks muddy over the outline in libass)."""
    c = _hex(c)
    f = 0.5 + 0.5 * max(0.05, min(1.0, opacity))
    return "".join(f"{min(255, round(int(c[i:i + 2], 16) * f)):02X}" for i in (0, 2, 4))


def luminance(c):
    c = _hex(c)
    r, g, b = (int(c[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def esc(text):
    return str(text).replace("\\", "/").replace("{", "(").replace("}", ")").replace("\r", " ").replace("\n", " ")


def ts(sec):
    sec = max(0.0, sec)
    cs = int(round(sec * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def blocks_of(words, max_words, fits, max_duration=1.6):
    """Group words into one-line blocks: max words, a pause, the end of a sentence, too long, or too wide."""
    out, cur = [], []
    for w in words:
        if cur:
            gap = w["a"] - cur[-1]["b"]
            if (len(cur) >= max_words or gap > 0.6 or re.search(r"[.!?]$", cur[-1]["w"])
                    or w["b"] - cur[0]["a"] > max_duration
                    or (fits is not None and not fits([x["w"] for x in cur] + [w["w"]]))):
                out.append(cur)
                cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


SCRIPT_FONTS = {"deva": "Noto Sans Devanagari", "telu": "Noto Sans Telugu", "taml": "Noto Sans Tamil",
                "knda": "Noto Sans Kannada", "mlym": "Noto Sans Malayalam", "beng": "Noto Sans Bengali",
                "gujr": "Noto Sans Gujarati", "guru": "Noto Sans Gurmukhi", "arab": "Noto Naskh Arabic"}


def font_for_text(text, family):
    """The channel's font cannot draw Indian scripts: switch to the matching Noto font automatically."""
    import translit
    sc = translit.script_of(text or "")
    return (SCRIPT_FONTS[sc], sc) if sc in SCRIPT_FONTS and FONT_FILES[SCRIPT_FONTS[sc]].exists() else (family, sc)


def make_ass(words, cfg, effect="pop", events=None):
    """ASS subtitles for the 1080x1920 clip. cfg: caption_font/size/colour/highlight/outline/words.
    events: a list to receive the same lines as data (the editor's live preview draws them; editsave.py)."""
    effect = effect if effect in EFFECTS else "pop"
    family, script = font_for_text(" ".join(w["w"] for w in words), cfg.get("caption_font") or "Arial")
    size = round(int(cfg.get("caption_size") or 78) * visual_scale(family))
    upper = effect != "clean" and script == "latn"
    viral = effect == "viral"
    max_words = 1 if effect == "oneword" else int(cfg.get("caption_words") or 3)
    if effect == "oneword":
        size = round(size * 1.25)
    outline = max(2, round(size / 32)) if effect == "clean" else max(6, round(size / 9)) if viral else max(3, round(size / 12))   # thin edge keeps "clean" readable on bright scenes
    shadow = 3 if effect == "clean" else 0
    base_op = 0.75 if effect == "clean" else 1.0
    text_c, hi, edge_c = cfg.get("caption_color", "#FFFFFF"), cfg.get("caption_highlight", "#FFD400"), \
        cfg.get("caption_outline", "#000000")
    pad = {"glow": outline + 4, "box": max(6, round(size * 0.14))}.get(effect, outline) + shadow
    cap_x = int(cfg.get("caption_x") or W // 2)    # moved sideways by you in the editor (centre of the line)
    cap_x = min(W - SIDE_MARGIN - 60, max(SIDE_MARGIN + 60, cap_x))
    fits = None if max_words == 1 else fitter(family, size, upper, 0.08 if effect in ("pop", "reveal") else 0.0, pad,
                                              None if cap_x == W // 2 else cap_x)
    if viral:                                    # Viral: max 3 words, never wider than the frame
        max_words = min(max_words, 3)
    groups = blocks_of(words, max_words, fits, 2.4 if viral else 1.6)
    if viral:                                    # 2-3 words at a time: join a lone word to its neighbour if it fits
        merged = []
        for g in groups:
            prev = merged[-1] if merged else None
            if prev and (len(g) == 1 or len(prev) == 1) and len(prev) + len(g) <= max_words                     and g[0]["a"] - prev[-1]["b"] < 0.8 and (fits is None or fits([x["w"] for x in prev + g])):
                merged[-1] = prev + g
            else:
                merged.append(g)
        groups = merged
    # keep the whole caption above the platform's bottom buttons
    y = min(int(cfg.get("caption_y") or CAPTION_Y), int(H * SAFE_BOTTOM - size * 0.65))
    y = max(y, int(H * 0.05 + size * 0.65))       # and below the top edge (captions you moved up)
    hi_in = inline_colour(hi)
    if viral:                                    # small pop-in: 70% -> 100% in 0.1 s, current word yellow
        active = f"{{\\c{hi_in}\\fscx72\\fscy72\\t(0,100,\\fscx100\\fscy100)}}"
    elif effect in ("pop", "reveal", "oneword"):
        active = f"{{\\c{hi_in}\\fscx90\\fscy90\\t(0,110,\\fscx108\\fscy108)}}"
    elif effect == "glow":
        active = f"{{\\c{hi_in}\\3c&H000000&\\bord{outline + 4}\\blur5}}"   # coloured word, soft dark glow
    elif effect == "box":
        active = "{\\rActive}"
    else:
        active = f"{{\\c{hi_in}}}"
    on_box = "#000000" if luminance(hi) > 0.6 else text_c
    styles = (f"Style: Cap,{family},{size},{ass_colour(dim(text_c, base_op))},{ass_colour(dim(text_c, base_op))},"
              f"{ass_colour(edge_c)},{ass_colour('#000000', 0.55 if shadow else 0)},-1,0,0,0,100,100,0,0,1,"
              f"{outline},{shadow},5,{SIDE_MARGIN},{SIDE_MARGIN},0,1\n")
    if effect == "box":
        styles += (f"Style: Active,{family},{size},{ass_colour(on_box)},{ass_colour(on_box)},{ass_colour(hi)},"
                   f"{ass_colour(hi)},-1,0,0,0,100,100,0,0,3,{max(6, round(size * 0.14))},0,5,"
                   f"{SIDE_MARGIN},{SIDE_MARGIN},0,1\n")
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n"
            f"WrapStyle: {2 if fits else 0}\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
            "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
            "MarginL, MarginR, MarginV, Encoding\n" + styles +
            "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    import viralfx
    kw_on, emo_on = bool(cfg.get("fx_keywords")), bool(cfg.get("fx_emoji"))
    kx = set(cfg.get("fx_key_extra") or [])
    key_in = f"{{\\c{hi_in}\\fscx114\\fscy114}}"
    lines = []
    for gi, g in enumerate(groups):
        nxt = groups[gi + 1][0]["a"] if gi + 1 < len(groups) else None
        g_end = g[-1]["b"] + 0.25 if nxt is None else min(g[-1]["b"] + 0.25, nxt)
        squeeze = ""
        if fits and len(g) == 1:          # one word wider than the frame: narrow it instead of wrapping
            wd = line_width(family, size, g[0]["w"].upper() if upper else g[0]["w"])
            if wd and wd > fits.budget:
                pct = max(40, int(100 * fits.budget / wd))
                squeeze = f"{{\\c{hi_in}\\fscx{pct}\\fscy{pct}}}"
        for i, w in enumerate(g):
            a = g[0]["a"] if i == 0 else w["a"]
            b = g[i + 1]["a"] if i + 1 < len(g) else g_end
            if b - a < 0.04:
                continue
            parts, ep = [], []
            for j, x in enumerate(g):
                t = esc(x["w"].upper() if upper else x["w"])
                is_key = kw_on and viralfx.key_word(x["w"], kx)
                emo = viralfx.emoji_for(x["w"]) if emo_on and is_key else None
                word = t                       # the emoji itself is a picture (an invisible box keeps its place)
                if j == i:
                    big = "\\fscx122\\fscy122" if is_key and not squeeze else ""
                    sc = pct / 100 if squeeze else 1.22 if big else 1.0
                    parts.append(f"{(squeeze or active)[:-1] + big + '}' if big else (squeeze or active)}{t}"
                                 f"{_spacer(family, size, sc, emo)}{{\\r}}")
                    ep.append({"t": word, "emoji": emo, "kind": "active", "scale": sc})
                elif is_key:
                    parts.append(f"{key_in}{t}{_spacer(family, size, 1.14, emo)}{{\\r}}")
                    ep.append({"t": word, "emoji": emo, "kind": "key", "scale": 1.14})
                elif effect == "reveal" and j > i:
                    parts.append(f"{{\\alpha&HFF&}}{t}{_spacer(family, size, 1.0, emo)}{{\\r}}")
                    ep.append({"t": word, "emoji": emo, "kind": "hidden", "scale": 1.0})
                else:
                    parts.append(t + (_spacer(family, size, 1.0, emo) + "{\\r}" if emo else ""))
                    ep.append({"t": word, "emoji": emo, "kind": "plain", "scale": 1.0})
            lines.append(f"Dialogue: 0,{ts(a)},{ts(b)},Cap,,0,0,0,,{{\\pos({cap_x},{y})}}" + " ".join(parts))
            if events is not None:
                events.append({"a": round(a, 3), "b": round(b, 3), "y": y, "x": cap_x, "parts": ep})
    info = {"engine": "v2", "effect": effect, "font": family, "script": script, "size": size,
            "size_scale": round(visual_scale(family), 2), "measured": fits is not None,
            "blocks": len(groups), "position_y": y, "position_x": cap_x}
    if events is not None:                       # what the preview needs to draw the lines like libass does
        info["draw"] = {"family": family, "size": size, "outline": outline, "shadow": shadow, "text": dim(text_c, base_op),
                        "hi": hi, "edge": edge_c, "on_box": on_box, "effect": effect, "viral": viral,
                        "box_pad": max(6, round(size * 0.14))}
    return head + "\n".join(lines) + "\n", info


def fontsdir_arg(clip_folder=None):
    """ffmpeg 'fontsdir' option value so libass finds the fonts in studio/fonts without installing them in
    Windows. Absolute path with the drive colon escaped and quoted (a bare 'C:' breaks an ffmpeg filter string).
    (A relative path failed when the clip folder was reached through a short 8.3 name such as NAME~1.)"""
    path = str(FONT_DIR).replace("\\", "/")
    if "'" in path:
        return None
    return "'" + path.replace(":", "\\:", 1) + "'"


# ---------------------------------------------------------------- colour emoji in the caption lines (2026-11-21)
# libass cannot draw colour emoji. The line keeps an invisible box (an ASS drawing exactly as wide as the emoji) where
# the emoji goes; the emoji picture is put there with ffmpeg overlay (captions.py) and in the editor preview
# (editpreview.caption_png). Both get the places from line_layout below.
# Measured against real rendered frames (2026-11-20, Anton viral captions, 3 moments): libass draws the letters 2%
# smaller, 13 px lower (at size 202) and 4 px further right than a plain FreeType drawing of the same line.
LIBASS_SIZE, LIBASS_DY, LIBASS_DX = 0.98, 0.064, 4
_pil = {}


def pil_font(family, px):
    from PIL import ImageFont
    px = max(4, int(round(px)))
    k = (family, px)
    if k not in _pil:
        path = FONT_FILES.get(family)
        try:
            _pil[k] = ImageFont.truetype(str(path), px) if path and path.exists() else ImageFont.load_default()
        except OSError:
            _pil[k] = ImageFont.load_default()
        while len(_pil) > 64:
            _pil.pop(next(iter(_pil)))
    return _pil[k]


def _em(family):
    m = _font_metric(family)
    return (m[1], m[2]) if m else (0.8, 0.0)


def emoji_px(family, size, scale=1.0, S=1.0):
    """Emoji size next to a caption word (frame px x S): from the capital letters libass draws."""
    import emoji
    em, _ = _em(family)
    f = pil_font(family, size * em * scale * S * LIBASS_SIZE)
    return emoji.box(emoji.cap_height(f))[0]


def _spacer(family, size, scale, emo):
    """Invisible ASS drawing as wide as the emoji (after a space); '' without an emoji."""
    if not emo:
        return ""
    w = emoji_px(family, size, scale)
    return " {\\alpha&HFF&\\bord0\\shad0\\blur0\\fscx100\\fscy100\\p1}" + f"m 0 0 l {w} 0 {w} 1 0 1" + "{\\p0}"


def line_layout(d, ev, S=1.0):
    """Where libass puts each word of one caption line (x S), inside a band round(size*2.8) tall centred on the
    line: (items [(part, font, x, width)], x0, baseline, spots [{"e", "x", "y" (top-left), "px"}]).
    Used by the editor preview AND the burn (emoji places), so both put the emoji in the same place."""
    import emoji
    size, family = d["size"], d["family"]
    em, bold = _em(family)

    def font(scale):
        return pil_font(family, size * em * scale * S * LIBASS_SIZE)
    items, emos, x = [], [], 0.0
    space = font(1.0).getlength(" ")
    for part in ev["parts"]:
        f = font(part["scale"])
        wd = f.getlength(part["t"]) + len(part["t"]) * bold * size * part["scale"] * S * LIBASS_SIZE
        items.append((part, f, x, wd))
        x += wd + space
        if part.get("emoji"):
            px = emoji_px(family, size, part["scale"], S)
            emos.append((part, f, x, px))
            x += px + space
    x0 = ev.get("x", 540) * S - (x - space) / 2 + LIBASS_DX * S     # the line is centred where the captions are
    H = round(size * 2.8) * S
    asc = max(f.getmetrics()[0] for _, f, _, _ in items)
    tall = max(sum(f.getmetrics()) for _, f, _, _ in items)
    base = H / 2 - tall / 2 + asc + LIBASS_DY * size * S            # alignment 5: the line box is centred on y
    spots = []
    for part, f, ex, px in emos:
        if part["kind"] == "hidden":
            continue
        cap = emoji.cap_height(f)
        spots.append({"e": part["emoji"], "x": x0 + ex, "y": base - cap + (cap - px) / 2, "px": px})
    return items, x0, base, spots


def emoji_uses(events, d):
    """For the burn: [(picture file, x, y, enable expression)] with the emoji of every caption line, frame px.
    Lines that show the same emoji at the same places share one picture."""
    import emoji
    if not d:
        return []
    groups = {}
    for ev in events:
        if not any(p.get("emoji") for p in ev["parts"]):
            continue
        spots = line_layout(d, ev, 1.0)[3]
        if not spots:
            continue
        top = ev["y"] - round(d["size"] * 2.8) / 2                  # the band's top in the frame
        spots = [{**s, "x": round(s["x"]), "y": round(s["y"] + top)} for s in spots]
        k = json.dumps(spots, ensure_ascii=False)
        groups.setdefault(k, (spots, []))[1].append((ev["a"], ev["b"]))
    out = []
    for spots, times in groups.values():
        sh = emoji.sheet(spots, prefix="cap")
        if sh:
            f, x, y = sh
            en = "+".join(f"between(t,{a:.3f},{b - 0.001:.3f})" for a, b in times)
            out.append((f, x, y, en))
    return out
