"""One cleaner for every piece of text a person types or pastes (hooks, your own text layers, titles, captions,
descriptions, hashtags, post texts). RKC known bug 2 (2026-11-26).

Removes characters nobody can see that break drawing (ffmpeg / PIL show boxes or nothing), posting or searching:
control characters, zero-width spaces, soft hyphens, byte-order marks, bidi overrides/isolates, invisible maths
operators, interlinear marks, stray variation selectors and tag characters. Turns odd spaces (non-breaking, thin,
ideographic...) into a normal space.

Keeps everything that is real text:
- colour emoji sequences stay whole (zero-width joiner families, skin tones, keycaps, flags, subdivision flags made
  of tag characters, VS16): emoji.split() finds them by longest match against the Unicode emoji list;
- zero-width joiner / non-joiner between letters of scripts that need them (Devanagari, Bengali, Gurmukhi, Gujarati,
  Odia, Tamil, Telugu, Kannada, Malayalam, Sinhala, Arabic, Persian, Syriac...);
- line breaks only where the field allows several lines.
"""
import re
import unicodedata

# scripts where ZWJ / ZWNJ change how letters join (they are real text there)
_JOINING = [(0x0600, 0x06FF), (0x0700, 0x074F), (0x0750, 0x077F), (0x08A0, 0x08FF), (0x0900, 0x0DFF),
            (0xFB50, 0xFDFF), (0xFE70, 0xFEFF), (0x10A0, 0x10FF), (0x1780, 0x17FF), (0x0F00, 0x0FFF), (0xA8E0, 0xA8FF)]
_SPACES = dict.fromkeys(map(ord, "             "
                                 "  　\t"), " ")
# invisible / format characters that are never wanted on their own
_DROP = re.compile("[­͏؜ᅟᅠ឴឵᠋-᠏​‎‏‪-‮"
                   "⁠-⁤⁦-⁯ㅤ︀-️﻿ﾠ￰-￻"
                   "\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e007f\U000e0100-\U000e01ef]")
_CTRL_ML = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f  ]")    # keeps \n
_CTRL_1L = re.compile("[\x00-\x1f\x7f-\x9f  ]")


def _joining(ch):
    if not ch:
        return False
    o = ord(ch)
    return any(a <= o <= b for a, b in _JOINING)


def _clean_plain(t):
    """Text with no emoji in it."""
    out = []
    for i, ch in enumerate(t):
        if ch in "‌‍":                     # ZWNJ / ZWJ: only between letters of a joining script
            prev = out[-1] if out else ""
            nxt = t[i + 1] if i + 1 < len(t) else ""
            if _joining(prev) and _joining(nxt):
                out.append(ch)
            continue
        out.append(ch)
    return _DROP.sub("", "".join(out))


def clean(text, multiline=False, keep_edges=False):
    """The cleaned text (str). Never raises; anything that is not text becomes ''."""
    if text is None:
        return ""
    t = unicodedata.normalize("NFC", str(text)).replace("\r\n", "\n").replace("\r", "\n")
    t = t.translate(_SPACES)
    t = (_CTRL_ML if multiline else _CTRL_1L).sub(" " if not multiline else "", t)
    try:
        import emoji
        parts = emoji.split(t)
    except Exception:                                # the emoji list is missing: be strict, emoji survive anyway
        parts = [("t", t)]
    t = "".join(s if k == "e" else _clean_plain(s) for k, s in parts)
    if multiline:
        t = "\n".join(re.sub(r" {2,}", " ", ln).rstrip() for ln in t.split("\n"))
    else:
        t = re.sub(r" {2,}", " ", t)
    return t if keep_edges else t.strip()


def removed(before, after):
    """How many characters cleaning removed (for messages / tests)."""
    return max(0, len(str(before or "")) - len(str(after or "")))
