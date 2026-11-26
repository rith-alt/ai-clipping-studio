"""Your own text layers in the editor (2026-11-20).

One drawing function (draw) makes the picture of a text layer. The editor preview shows that picture (at half size)
and Save puts the SAME picture (full size) over the video with ffmpeg, at the same place and times, so the final
video looks like the preview. Fonts are the files bundled with the studio (nothing needs to be installed).

A layer: {id, text, font, size (px in the 1080x1920 frame), color, outline (px), outline_color, shadow (bool, default
on), box (bool, default OFF), box_color, box_opacity (0-1), x, y (centre of the text, 0-1 of the frame), a, b (seconds on the source timeline,
the same clock as the clip's start/end)}.
"""
import hashlib
import io
import json
import os
import re
import tempfile
from pathlib import Path

import store

HERE = Path(__file__).resolve().parent
FONTS = {                                   # name shown in the editor -> bundled font file
    "Anton": HERE / "fonts" / "Anton-Regular.ttf",
    "Archivo Black": HERE / "fonts" / "ArchivoBlack-Regular.ttf",
    "Montserrat ExtraBold": HERE / "fonts" / "Montserrat-ExtraBold.ttf",
    "Inter": HERE / "static" / "fonts" / "Inter-Variable.ttf",
    "Playfair Display": HERE / "static" / "fonts" / "PlayfairDisplay-Variable.ttf",
}
MAX_LAYERS = 12
PREVIEW_SCALE = 0.5
_HEX = re.compile(r"^#?[0-9A-Fa-f]{6}$")
_PNG = {}                                    # style key -> (png bytes, full-size w, h)
DEFAULT = {"text": "Your text", "font": "Anton", "size": 110, "color": "#FFFFFF", "outline": 8,
           "outline_color": "#000000", "shadow": True, "box": False, "box_color": "#000000", "box_opacity": 0.6,
           "x": 0.5, "y": 0.5}
# 2026-11-21: NO box behind the text by default (white letters + clean outline + soft shadow, emoji with nothing
# behind them). The box is an option you turn on per layer (colour + strength); only box == true draws one.


def fonts():
    return [k for k, f in FONTS.items() if f.exists()]


def _hex(v, default):
    v = str(v or "")
    return ("#" + v.lstrip("#").upper()) if _HEX.match(v) else default


def _num(v, lo, hi, default):
    try:
        return min(hi, max(lo, float(v)))
    except (TypeError, ValueError):
        return default


def clean(layers):
    """Check the layers from the browser (plain words on problems; never trusts the input)."""
    if layers in (None, ""):
        return []
    if not isinstance(layers, list):
        raise store.Bad("The text layers are not readable. Reload the editor.")
    out = []
    for i, d in enumerate(layers[:MAX_LAYERS]):
        if not isinstance(d, dict):
            continue
        import textsafe                                          # bug 2: invisible characters never burned in
        text = textsafe.clean(str(d.get("text") or ""), multiline=True)
        text = "\n".join(line.rstrip() for line in text.split("\n")[:6]).strip()[:200]
        if not text:
            continue
        a = round(_num(d.get("a"), 0, 1e11, 0), 2)              # live clips use clock time (big numbers)
        b = round(_num(d.get("b"), 0, 1e11, a + 3), 2)
        if b < a + 0.1:
            b = round(a + 0.1, 2)
        font = d.get("font") if d.get("font") in FONTS else "Anton"
        out.append({"id": re.sub(r"[^A-Za-z0-9_-]", "", str(d.get("id") or f"t{i + 1}"))[:16] or f"t{i + 1}",
                    "text": text, "font": font, "size": int(_num(d.get("size"), 20, 420, 110)),
                    "color": _hex(d.get("color"), "#FFFFFF"), "outline": int(_num(d.get("outline"), 0, 24, 8)),
                    "outline_color": _hex(d.get("outline_color"), "#000000"), "box": d.get("box") is True,
                    "shadow": d.get("shadow") is not False,
                    "box_color": _hex(d.get("box_color"), "#000000"),
                    "box_opacity": round(_num(d.get("box_opacity"), 0, 1, 0.6), 2),
                    "x": round(_num(d.get("x"), 0, 1, 0.5), 5), "y": round(_num(d.get("y"), 0, 1, 0.5), 5),
                    "a": a, "b": b})
    return out


STYLE_KEYS = ("text", "font", "size", "color", "outline", "outline_color", "shadow", "box", "box_color",
              "box_opacity")
SHADOW_DY, SHADOW_BLUR, SHADOW_ALPHA = 0.035, 0.035, 150      # soft drop shadow under the letters (x font size)


def style_key(layer):
    import emoji
    return hashlib.sha1(json.dumps([layer.get(k) for k in STYLE_KEYS] + [emoji.style()]).encode()).hexdigest()[:16]


def _rgba(hx, a=255):
    hx = hx.lstrip("#")
    return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), a)


def draw(layer, scale=1.0):
    """The picture of one text layer (transparent around it). Returns (PIL image, full-size width, full-size height).
    Used for BOTH the editor preview (scale 0.5) and the final video (scale = video width / 1080)."""
    from PIL import Image, ImageDraw, ImageFont
    path = FONTS.get(layer["font"]) or FONTS["Anton"]
    size = max(4, round(layer["size"] * scale))
    try:
        f = ImageFont.truetype(str(path), size)
    except OSError:
        f = ImageFont.load_default()
    ol = round(layer["outline"] * scale)
    lines = layer["text"].split("\n")
    gap = round(size * 0.02)
    import emoji
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    asc = -f.getbbox("HÅÉ", anchor="ls")[1]                # tallest capitals above the baseline
    desc = f.getbbox("gjpqy", anchor="ls")[3]               # deepest letters below it
    cap = emoji.cap_height(f)
    epx, _ = emoji.box(cap)                                 # emoji: 1.15 x the capital letters, centred on them
    boxes = []
    for ln in lines:
        if emoji.has(ln):                                   # letters + emoji pictures side by side
            w = emoji.measure(ln, f)
            boxes.append((-ol, 0, w + ol, 0))
        else:
            boxes.append(probe.textbbox((0, 0), ln or " ", font=f, stroke_width=ol, anchor="ls"))
    line_h = max(asc + desc, asc + (epx - cap) / 2 if any(emoji.has(ln) for ln in lines) else 0) + 2 * ol
    line_h = round(line_h)
    widths = [round(b[2] - b[0]) for b in boxes]
    sh = bool(layer.get("shadow", True))
    pad = round(size * 0.28) if layer["box"] else round(size * 0.06) + ol + (round(size * 0.09) if sh else 0)
    W = max(widths) + 2 * pad
    H = line_h * len(lines) + gap * (len(lines) - 1) + 2 * pad
    im = Image.new("RGBA", (max(2, W), max(2, H)), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    if layer["box"]:
        dr.rounded_rectangle([0, 0, W - 1, H - 1], radius=round(size * 0.22),
                             fill=_rgba(layer["box_color"], round(255 * layer["box_opacity"])))
    places, y = [], pad
    for ln, bb, w in zip(lines, boxes, widths):
        x = (W - w) / 2 - bb[0]
        places.append((y + ol + asc, emoji.runs(ln, f, x) if emoji.has(ln) else [{"t": ln, "x": x}]))
        y += line_h + gap
    if sh:                                                  # soft shadow under the letters only (not the emoji)
        from PIL import ImageFilter
        shade = Image.new("RGBA", im.size, (0, 0, 0, 0))
        ds, dy = ImageDraw.Draw(shade), size * SHADOW_DY
        for base, runs in places:
            for r in runs:
                if "t" in r:
                    ds.text((r["x"], base + dy), r["t"], font=f, anchor="ls", fill=(0, 0, 0, SHADOW_ALPHA),
                            stroke_width=ol, stroke_fill=(0, 0, 0, SHADOW_ALPHA))
        im.alpha_composite(shade.filter(ImageFilter.GaussianBlur(max(1.0, size * SHADOW_BLUR))))
    for base, runs in places:
        for r in runs:
            if "e" in r:
                em = emoji.image(r["e"], r["px"])
                if em is not None:
                    im.alpha_composite(em, (round(r["x"]), round(base - cap + (cap - r["px"]) / 2)))
                continue
            dr.text((r["x"], base), r["t"], font=f, anchor="ls", fill=_rgba(layer["color"]),
                    stroke_width=ol, stroke_fill=_rgba(layer["outline_color"]))
    return im, im.width / scale, im.height / scale


def preview(layers):
    """For the editor: one small picture per layer (cached by its look, so moving a layer costs nothing)."""
    out = []
    for ly in clean(layers):
        k = style_key(ly)
        if k not in _PNG:
            im, w, h = draw(ly, PREVIEW_SCALE)
            b = io.BytesIO()
            im.save(b, "PNG", compress_level=3)
            _PNG[k] = (b.getvalue(), w, h)
            while len(_PNG) > 200:
                _PNG.pop(next(iter(_PNG)))
        out.append({"id": ly["id"], "key": k, "w": round(_PNG[k][1], 1), "h": round(_PNG[k][2], 1)})
    return out


def png(key):
    v = _PNG.get(key)
    return v[0] if v else None


def burn(worker, jid, path, layers, clip_start, width=1080, height=1920):
    """Put the text layers over the finished video (same pictures as the preview, full size, same place and times).
    The file is one this same Save job has just made, so it is replaced in place (through a temp file)."""
    import jobs
    layers = clean(layers)
    src = Path(path)
    if not layers or not src.exists():
        return ""
    scale = (width or 1080) / 1080
    tmpdir = Path(tempfile.mkdtemp(prefix="cs_text_"))
    try:
        inputs, chain, last = [], [], "0:v"
        for i, ly in enumerate(layers):
            im, w, h = draw(ly, scale)
            pf = tmpdir / f"t{i}.png"
            im.save(pf, "PNG")
            x = round(ly["x"] * (width or 1080) - im.width / 2)
            y = round(ly["y"] * (height or 1920) - im.height / 2)
            a, b = max(0.0, ly["a"] - clip_start), max(0.0, ly["b"] - clip_start)
            inputs += ["-i", str(pf)]
            out = f"v{i}"
            chain.append(f"[{last}][{i + 1}:v]overlay=x={x}:y={y}:enable='between(t,{a:.3f},{b:.3f})'[{out}]")
            last = out
        tmp = jobs.temp_name(src)
        cmd = ["ffmpeg", "-n", "-loglevel", "error", "-i", src.name, *inputs, "-filter_complex", ";".join(chain),
               "-map", f"[{last}]", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
               "-pix_fmt", "yuv420p", "-threads", "4", "-c:a", "copy", "-movflags", "+faststart", tmp.name]
        code, lines = worker.run(jid, cmd, cwd=src.parent, step="Adding your text: ")
        if code != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise jobs.Fail("Adding your text layers failed. " + jobs.last_error(lines))
        os.replace(tmp, src)
        return f"{len(layers)} text layer{'s' if len(layers) != 1 else ''} added"
    finally:
        for f in tmpdir.glob("*"):
            f.unlink(missing_ok=True)
        tmpdir.rmdir()
