"""Small local transliteration: Devanagari (Hindi/Marathi) and Telugu -> Roman letters, Hinglish style.

Not a scholarly scheme: it aims for how people type Hinglish in chat ("kya hua bhai", "zabardast").
Inherent 'a' after a final consonant is dropped (राम -> ram, not rama). Unknown characters pass through.
"""
import re

_DEV_CONS = {"क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
             "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
             "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
             "ष": "sh", "स": "s", "ह": "h", "ळ": "l", "क़": "q", "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "d", "ढ़": "rh",
             "फ़": "f", "य़": "y"}
_DEV_VOW = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o",
            "औ": "au", "ऑ": "o"}
_DEV_SIGN = {"ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
             "ॉ": "o", "ॅ": "e"}
_DEV_OTHER = {"ं": "n", "ँ": "n", "ः": "h", "़": "", "।": ".", "॥": ".", "ॐ": "om"}
_DEV_VIRAMA = "्"

_TE_CONS = {"క": "k", "ఖ": "kh", "గ": "g", "ఘ": "gh", "ఙ": "n", "చ": "ch", "ఛ": "chh", "జ": "j", "ఝ": "jh", "ఞ": "n",
            "ట": "t", "ఠ": "th", "డ": "d", "ఢ": "dh", "ణ": "n", "త": "t", "థ": "th", "ద": "d", "ధ": "dh", "న": "n",
            "ప": "p", "ఫ": "ph", "బ": "b", "భ": "bh", "మ": "m", "య": "y", "ర": "r", "ఱ": "r", "ల": "l", "ళ": "l",
            "వ": "v", "శ": "sh", "ష": "sh", "స": "s", "హ": "h"}
_TE_VOW = {"అ": "a", "ఆ": "aa", "ఇ": "i", "ఈ": "ee", "ఉ": "u", "ఊ": "oo", "ఋ": "ru", "ఎ": "e", "ఏ": "e", "ఐ": "ai",
           "ఒ": "o", "ఓ": "o", "ఔ": "au"}
_TE_SIGN = {"ా": "aa", "ి": "i", "ీ": "ee", "ు": "u", "ూ": "oo", "ృ": "ru", "ె": "e", "ే": "e", "ై": "ai", "ొ": "o",
            "ో": "o", "ౌ": "au"}
_TE_OTHER = {"ం": "N", "ఁ": "n", "ః": "h"}
_TE_VIRAMA = "్"

TABLES = {"deva": (_DEV_CONS, _DEV_VOW, _DEV_SIGN, _DEV_OTHER, _DEV_VIRAMA, True),
          "telu": (_TE_CONS, _TE_VOW, _TE_SIGN, _TE_OTHER, _TE_VIRAMA, False)}
DEV_RE = re.compile(r"[ऀ-ॿ]")
TE_RE = re.compile(r"[ఀ-౿]")
DIGITS = {chr(0x0966 + i): str(i) for i in range(10)} | {chr(0x0C66 + i): str(i) for i in range(10)}


def script_of(text):
    """'deva', 'telu', 'taml', 'knda', 'mlym', 'beng', 'gujr', 'guru', 'arab' or 'latn'."""
    for name, lo, hi in (("deva", 0x0900, 0x097F), ("beng", 0x0980, 0x09FF), ("guru", 0x0A00, 0x0A7F),
                         ("gujr", 0x0A80, 0x0AFF), ("taml", 0x0B80, 0x0BFF), ("telu", 0x0C00, 0x0C7F),
                         ("knda", 0x0C80, 0x0CFF), ("mlym", 0x0D00, 0x0D7F), ("arab", 0x0600, 0x06FF)):
        if any(lo <= ord(ch) <= hi for ch in text):
            return name
    return "latn"


def _word(w, table):
    cons, vow, sign, other, virama, drop_final_a = table
    out = []
    chars = list(w)
    i = 0
    while i < len(chars):
        ch = chars[i]
        if i + 1 < len(chars) and chars[i + 1] == "़" and ch + "़" in cons:   # nukta forms
            ch = ch + "़"
            i += 1
        if ch in cons:
            out.append(cons[ch])
            nxt = chars[i + 1] if i + 1 < len(chars) else ""
            if nxt == virama:
                i += 2
                continue
            if nxt in sign:
                out.append(sign[nxt])
                i += 2
                continue
            last = i + 1 >= len(chars) or not (chars[i + 1] in cons or chars[i + 1] in sign or chars[i + 1] in other)
            if not (drop_final_a and last):
                out.append("a")
            i += 1
            continue
        if ch in vow:
            out.append(vow[ch])
        elif ch in sign:
            out.append(sign[ch])
        elif ch in other:
            out.append(other[ch])
        elif ch in DIGITS:
            out.append(DIGITS[ch])
        elif ch != virama:
            out.append(ch)
        i += 1
    s = "".join(out)
    s = re.sub(r"N(?=[pbm])", "m", s)          # anusvara: m before p/b/m, n before other consonants, m at the end
    s = re.sub(r"N$", "m", s).replace("N", "n")
    s = s.replace("aaee", "ai").replace("aee", "ai")   # भाई -> bhai
    s = re.sub(r"ee$", "i", s)                  # आएगी -> aaegi
    s = re.sub(r"(?<=.)aa$", "a", s)            # मज़ा -> maza, हुआ -> hua (Hinglish typing)
    return s


def roman(text):
    """Transliterate any Devanagari / Telugu words in text. Other scripts and English stay as they are."""
    def conv(m):
        w = m.group(0)
        sc = script_of(w)
        return _word(w, TABLES[sc]) if sc in TABLES else w
    return re.sub(r"[ऀ-ॿఀ-౿]+", conv, text)


SUPPORTED = ("hi", "hinglish", "mr", "te")
