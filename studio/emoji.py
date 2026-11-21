"""Colour emoji in the hook, the captions and your own text layers (2026-11-21).

ffmpeg's drawtext and libass cannot draw colour emoji fonts, so every emoji is drawn as a PICTURE: the studio
reads the text, finds each emoji (longest match against the Unicode list, so flags, skin tones, keycaps and
ZWJ families stay one emoji) and puts the emoji's image at the place the text layout keeps free for it.
The editor preview and the final video use the same images and the same places (viral.headline_layout,
textlayers.draw, captions_v2.line_layout), so they look the same.

Images are bundled in studio/emoji (made from the official sources, see THIRD_PARTY_NOTICES.md):
  twemoji/<key>.png  Twemoji 17.0.3 (jdecked/twemoji), CC-BY 4.0, 160 px (drawn from the official SVGs)
  noto/<key>.png     Noto Color Emoji (googlefonts/noto-emoji, 2D/png/128), OFL 1.1, 128 px; flags from
                     region-flags (public domain), as in the Noto font
  emoji.json         Unicode emoji-test.txt: the picker's list (groups, names) and every emoji sequence
<key> = the code points in lower-case hex joined by '-', without U+FE0F.
Size rule: an emoji is EMOJI_H x the capital-letter height of the text next to it, centred on the capitals.
"""
import hashlib
import json
import re
import time
from pathlib import Path

import store

DIR = Path(__file__).resolve().parent / "emoji"
STYLES = {"twemoji": "Twemoji", "noto": "Noto Color Emoji"}
DEFAULT_STYLE = "twemoji"
EMOJI_H = 1.15                       # emoji height = 1.15 x capital-letter height
GAP = 0.06                           # space between an emoji and letters right next to it (x font size)
_data = None
_trie = None
_img = {}                            # (style, key, px) -> PIL image (small LRU)


def style(v=None):
    v = v if v is not None else store.get_setting("emoji_style", DEFAULT_STYLE)
    return v if v in STYLES else DEFAULT_STYLE


def set_style(v):
    if v not in STYLES:
        raise store.Bad("Unknown emoji style.")
    store.set_setting("emoji_style", v)
    return v


def data():
    global _data
    if _data is None:
        try:
            _data = json.loads((DIR / "emoji.json").read_text("utf-8"))
        except (OSError, ValueError):
            _data = {"groups": [], "items": [], "seqs": []}
    return _data


def _get_trie():
    global _trie
    if _trie is None:
        t = {}
        for s in data()["seqs"]:
            node = t
            for cp in s.split("-"):
                node = node.setdefault(int(cp, 16), {})
            node[None] = True
        _trie = t
    return _trie


def key_of(seq):
    return "-".join(f"{ord(c):x}" for c in seq if c != "️")


def split(text):
    """[("t", text) | ("e", emoji)] in order. Emoji = the longest known Unicode emoji sequence at that place
    (a lone U+FE0F after it belongs to it). Plain ©/®/™ and digits stay text (only their emoji forms count)."""
    text = str(text or "")
    t = _get_trie()
    out, buf, i, n = [], [], 0, len(text)
    while i < n:
        node, j, best = t, i, -1
        while j < n and ord(text[j]) in node:
            node = node[ord(text[j])]
            j += 1
            if None in node:
                best = j
        if best > 0:
            while best < n and text[best] == "️":
                best += 1
            if buf:
                out.append(("t", "".join(buf)))
                buf = []
            out.append(("e", text[i:best]))
            i = best
        else:
            buf.append(text[i])
            i += 1
    if buf:
        out.append(("t", "".join(buf)))
    return out


def has(text):
    return any(k == "e" for k, _ in split(text))


def strip(text):
    """The text without emoji (for places that can only draw letters, e.g. the old Classic hook)."""
    return re.sub(r"\s+", " ", "".join(s for k, s in split(text) if k == "t")).strip()


def count(text):
    return sum(1 for k, _ in split(text) if k == "e")


def file(key, st=None):
    """The image file of this emoji in the chosen style (the other style if this one has no picture for it)."""
    if not re.fullmatch(r"[0-9a-f]{1,6}(-[0-9a-f]{1,6}){0,12}", key or ""):
        return None
    st = style(st)
    for s in (st, *[x for x in STYLES if x != st]):
        f = DIR / s / f"{key}.png"
        if f.exists():
            return f
    return None


def image(seq, px, st=None):
    """The emoji as a px x px RGBA picture (None if no picture exists for it)."""
    from PIL import Image
    st = style(st)
    px = max(4, int(round(px)))
    k = (st, key_of(seq), px)
    if k in _img:
        return _img[k]
    f = file(k[1], st)
    if not f:
        return None
    im = Image.open(f).convert("RGBA")
    if im.size != (px, px):
        im = im.resize((px, px), Image.LANCZOS)
    _img[k] = im
    while len(_img) > 300:
        _img.pop(next(iter(_img)))
    return im


def box(cap):
    """(emoji size, its top measured from the top of the capital letters) for letters 'cap' px tall."""
    px = max(4, round(cap * EMOJI_H))
    return px, (cap - px) / 2


def gap(size):
    return round(size * GAP)


def measure(text, font):
    """Width of a text run with emoji (PIL font; emoji sized from this font's capital letters)."""
    cap = cap_height(font)
    px, _ = box(cap)
    parts = split(text)
    w = 0.0
    for i, (k, s) in enumerate(parts):
        w += px if k == "e" else font.getlength(s)
        if i:
            w += gap(font.size)
    return w


def cap_height(font):
    b = font.getbbox("H")
    return b[3] - b[1]


def runs(text, font, x0=0.0):
    """Places of the parts of one text run: [{"t": text, "x"} | {"e": emoji, "x", "px"}] from x0."""
    cap = cap_height(font)
    px, _ = box(cap)
    out, x = [], x0
    for i, (k, s) in enumerate(split(text)):
        if i:
            x += gap(font.size)
        if k == "e":
            out.append({"e": s, "x": x, "px": px})
            x += px
        else:
            out.append({"t": s, "x": x, "w": font.getlength(s)})
            x += font.getlength(s)
    return out


# ---------------------------------------------------------------- pictures for ffmpeg (movie= overlays)
def cache_dir():
    d = store.DATA / "emoji_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clean_cache(d):
    now = time.time()
    for f in d.glob("*.png"):
        try:
            if now - f.stat().st_mtime > 3 * 86400:
                f.unlink()                       # our own small overlay pictures only
        except OSError:
            pass


def sheet(spots, st=None, prefix="em"):
    """One transparent picture with these emoji on it. spots: [{"e", "x", "y" (top-left, px), "px"}].
    Returns (file path, x, y) of the picture's top-left corner in the frame, or None."""
    from PIL import Image
    st = style(st)
    spots = [s for s in spots if s.get("px", 0) >= 4]
    if not spots:
        return None
    x0 = int(min(s["x"] for s in spots))
    y0 = int(min(s["y"] for s in spots))
    x1 = int(max(s["x"] + s["px"] for s in spots)) + 1
    y1 = int(max(s["y"] + s["px"] for s in spots)) + 1
    sig = json.dumps([st, [[s["e"], round(s["x"] - x0, 1), round(s["y"] - y0, 1), round(s["px"])] for s in spots]],
                     ensure_ascii=False)
    d = cache_dir()
    f = d / f"{prefix}_{hashlib.sha1(sig.encode()).hexdigest()[:20]}.png"
    if not f.exists():
        _clean_cache(d)
        can = Image.new("RGBA", (max(2, x1 - x0), max(2, y1 - y0)), (0, 0, 0, 0))
        for s in spots:
            im = image(s["e"], s["px"], st)
            if im is not None:
                can.alpha_composite(im, (int(round(s["x"] - x0)), int(round(s["y"] - y0))))
        tmp = f.with_suffix(".tmp")
        can.save(tmp, "PNG")
        tmp.replace(f)
    else:
        try:
            f.touch()
        except OSError:
            pass
    return f, x0, y0


def ff_path(f):
    """A file path written for an ffmpeg filter string ('C:' -> 'C\\:'), or None if it cannot be written safely."""
    p = str(f).replace("\\", "/")
    if "'" in p:
        return None
    return p.replace(":", "\\:", 1)


def overlay_chain(src_label, uses, prefix, anim=False):
    """Filter text that puts emoji pictures on the video [src_label]. uses: [(file, x, y, enable_expr)].
    Ends WITHOUT an output label (the caller adds it). anim: the hook's slide-in + fade-in (same as its letters)."""
    parts, last = [], src_label
    for i, (f, x, y, en) in enumerate(uses):
        p = ff_path(f)
        if not p:
            continue
        src = f"movie='{p}'"
        if anim:                                 # one picture repeated, so it can fade in like the letters
            src += ",loop=loop=-1:size=1:start=0,setpts=N/30/TB,format=rgba,fade=t=in:st=0:d=0.18:alpha=1,trim=end=3.05"
        ya = f"'{y}+18*max(0,1-t/0.22)'" if anim else f"{y}"
        parts.append(f"{src}[{prefix}m{i}]")
        nxt = f"{prefix}o{i}"
        # a still picture is one frame: 'repeat' keeps it (the enable times decide when it shows); the hook's looped
        # picture ends after 3 s, then 'pass' leaves the video untouched
        parts.append(f"[{last}][{prefix}m{i}]overlay=x={x}:y={ya}:eval={'frame' if anim else 'init'}:"
                     f"eof_action={'pass' if anim else 'repeat'}:enable='{en}'[{nxt}]")
        last = nxt
    if last == src_label:
        return None
    chain = ";".join(parts)
    return chain[: chain.rfind("[")]             # drop the last output label


# ---------------------------------------------------------------- the picker
def picker_list(st=None):
    st = style(st)
    d = data()
    bit = 1 if st == "twemoji" else 2
    items = [[k, ch, name, g, sk] for k, ch, name, g, have, sk in d["items"] if have]
    return {"style": st, "styles": STYLES, "groups": d["groups"], "items": items,
            "has": [k for k, _, _, _, have, _ in d["items"] if have & bit]}
