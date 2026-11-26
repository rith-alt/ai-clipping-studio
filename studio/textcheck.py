"""Post text checker (2026-11-26): every title, description, caption and hashtag set is cleaned, scored and checked
before it is used; a text that fails is rewritten or simplified, then checked again.

Our own code. Ideas, check logic and the word list are adapted from instagram-agent-skill by Jake Schincariol
(MIT licence, (c) 2026; https://github.com/Jakeschincariol/instagram-agent-skill): its humanizer passes (invisible
characters, typography, slop words), its slop/cringe lexicon (studio/data/instagram_agent_skill/slop.json, unchanged,
with its LICENSE next to it), its caption lint (feed window, hashtag cap, generic tags, one ask, emoji, links) and its
hook score (length, specificity, stakes, front-loading, address, deal-breakers). Credit: THIRD_PARTY_NOTICES.md.

Changes for clips of OTHER people's streams (our rules win): a hook that names the streamer counts as aimed at a
person (owner's style: "kai lost $40k on one spin"); the "sounds like AI" panel only uses the checks that can judge
short text; the owner's banned corny phrases (RKC_RULES "HOOK QUALITY") are hard failures; no "!!!", at most one emoji
in a title. Scores are text heuristics (the skill's own test: good at catching weak hooks, not a view predictor)."""
import json
import re
import statistics
import unicodedata
from pathlib import Path

import textsafe

LEX_FILE = Path(__file__).resolve().parent / "data" / "instagram_agent_skill" / "slop.json"
_LEX = None


def lex():
    global _LEX
    if _LEX is None:
        try:
            _LEX = json.loads(LEX_FILE.read_text("utf-8"))
        except (OSError, ValueError):
            _LEX = {"words": [], "phrases": [], "structures": [], "typographic": []}
        for e in _LEX.get("words", []) + _LEX.get("phrases", []):
            e["_re"] = re.compile(r"(?<![\w'])" + re.escape(e["find"]).replace(r"\ ", r"\s+") + r"(?![\w'])", re.I)
        for s in _LEX.get("structures", []):
            try:
                s["_re"] = re.compile(s["regex"], re.M)
            except re.error:
                s["_re"] = None
    return _LEX


# ---------------------------------------------------------------- our own rules (owner, RKC_RULES)
BANNED = ["he did not see that coming", "he didn't see that coming", "she didn't see that coming", "didn't see that coming",
          "chat went crazy", "chat exploded", "chat lost it", "watch what happens next", "you won't believe", "you wont believe",
          "wait for it", "this is insane", "that was insane", "watch till the end",
          "watch until the end", "wait till the end", "crazy moment", "insane moment", "pure chaos",
          "hype level maximum", "goes crazy", "lost his mind", "you have to see this", "must watch"]
BANNED_WORDS = ["react", "reacts"]            # whole words only ("reaction" is fine)
# short ones are normal words inside real titles ("Unreal Engine 5 heist", "No way out of the bank", "the ending
# credits"): they count only as the whole hook, or at its start/end with nothing but punctuation after them
BANNED_EDGE = ["no way", "unreal", "bro what", "the ending", "gone wrong"]
_BANNED_RE = [re.compile(r"(?<![\w'])" + re.escape(p).replace(r"\ ", r"\s+") + r"(?![\w'])", re.I) for p in BANNED + BANNED_WORDS]
_BANNED_RE += [re.compile(r"(?:^|[|:\"(]\s*)" + re.escape(p).replace(r"\ ", r"\s+") + r"(?=\s*(?:[!?.,|:\")]|$))", re.I) for p in BANNED_EDGE]
_BANNED_RE += [re.compile(r"(?<![\w'])" + re.escape(p).replace(r"\ ", r"\s+") + r"\s*(?:[!?.]+\s*)?(?=\s*(?:[|\"]|$))", re.I) for p in BANNED_EDGE]
_BANNED_RE += [re.compile(x, re.I) for x in (      # the same lines with a word squeezed in ("chat went instantly crazy")
    r"\bchat\s+(?:\w+\s+){0,2}(?:went|goes|going|is going|lost|exploded|explodes)\s+(?:\w+\s+){0,2}(?:crazy|wild|insane|nuts|it|off)\b",
    r"\b(?:did\s*n[o']?t|never)\s+(?:\w+\s+)?see\s+(?:that|this|it)\s+coming\b",
    r"\bwatch\s+(?:\w+\s+)?(?:till|until|to)\s+the\s+end\b")]
# transcript sound tags only (whisper writes these); used on transcript-based text, never on titles you typed
_SOUND = r"(?:crowd[\w ]{0,20}|music|applause|laugh(?:s|ing|ter)?|inaudible|sighs?|cheering|screams?|gasps?|noises?|silence|blank_audio|static)"
SOUND_TAG_RE = re.compile(r"\*\s*" + _SOUND + r"\s*\*|\[\s*" + _SOUND + r"\s*\]|\(\s*" + _SOUND + r"\s*\)", re.I)
FILLER_TAGS = {"#viral", "#fyp", "#explore", "#explorepage", "#foryou", "#foryoupage", "#trending", "#instagood", "#love",
               "#follow", "#like4like", "#reels", "#reelsinstagram", "#viralreels", "#instadaily", "#viralvideo", "#xyzbca",
               "#funnymoments", "#clips", "#gaming"}
YT_OK_TAGS = {"#shorts"}
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF☀-➿←-⇿⬀-⯿]")
HASHTAG_RE = re.compile(r"(?:^|\s)(#[A-Za-z_][^\s#]*)")     # "#1 moment" is not a hashtag


def emoji_count(s):
    """Whole emoji (families, skin tones, flags count as one)."""
    try:
        import emoji
        return emoji.count(s)
    except Exception:
        return len(EMOJI_RE.findall(s or ""))


def emoji_strip(s, keep=0):
    """Remove whole emoji (keep the first `keep`), leaving no stray joiners."""
    try:
        import emoji
        parts, n, out = emoji.split(s or ""), 0, []
        for k, x in parts:
            if k == "e":
                n += 1
                if n > keep:
                    continue
            out.append(x)
        t = "".join(out)
    except Exception:
        seen = [0]
        t = EMOJI_RE.sub(lambda m: (seen.__setitem__(0, seen[0] + 1) or m.group(0)) if seen[0] < keep else "", s or "")
    return re.sub(r"\s{2,}", " ", textsafe.clean(t)).strip()
LINK_RE = re.compile(r"https?://\S+|\bwww\.\S+", re.I)
ASKS = [(re.compile(r"(?i)\bcomment (?:the word |\")?[A-Z0-9]{2,}\b"), "comment a keyword"), (re.compile(r"(?i)\b(?:dm|message) me\b"), "DM me"),
        (re.compile(r"(?i)\bsave (?:this|it)\b"), "save this"), (re.compile(r"(?i)\bshare (?:this|it)\b"), "share this"),
        (re.compile(r"(?i)\bfollow (?:me|for)\b"), "follow"), (re.compile(r"(?i)\blink in (?:my )?bio\b"), "link in bio"),
        (re.compile(r"(?i)\btell me\b|\bwhat would you\b|\bwhich one\b|\bwould you\b|\byes or no\b|\b1 to 10\b|\brate (?:this|it)\b|\?\s*(?:\U0001F447)?\s*$"), "answer a question")]


def banned_hits(text):
    return sorted({m.group(0).lower() for r in _BANNED_RE for m in r.finditer(text or "")})


def strip_banned(text):
    out = text or ""
    for r in _BANNED_RE:
        out = r.sub("", out)
    out = re.sub(r"\s*\|\s*\|", " |", out)
    out = re.sub(r"^[\s|:,.!-]+|[\s|:,-]+$", "", re.sub(r"\s{2,}", " ", out))
    return out.strip()


# ---------------------------------------------------------------- humanizer (skill passes 1-3)
TYPO = {"—": ", ", "–": "-", "‘": "'", "’": "'", "“": '"', "”": '"', "…": "...", "•": "-",
        "·": "-"}


def humanize(text, multiline=True, lexical=True, transcript=False):
    """Invisible characters out (textsafe keeps emoji ZWJ and Indic/Arabic joiners), typography to keyboard
    characters, slop words to plain words (URLs untouched). Returns (text, changes).
    Slop words are never swapped inside "quotes" (what someone said stays what they said); lexical=False skips the
    swap entirely (your own typed title). transcript=True also removes whisper sound tags ([Music], *crowd noises*)."""
    changes = []
    t0 = str(text or "")
    t = textsafe.clean(t0, multiline=multiline, keep_edges=True)
    if t != t0:
        changes.append("removed invisible or control characters")
    urls = []
    t = LINK_RE.sub(lambda m: urls.append(m.group(0)) or f"\x00{len(urls) - 1}\x00", t)
    for a, b in TYPO.items():
        if a in t:
            t = t.replace(a, b)
            changes.append(f"typography {a!r} -> {b!r}")
    t = re.sub(r" ,", ",", t)
    if lexical:
        pieces = re.split(r'("[^"\n]*")', t)       # odd pieces are quotes: left exactly as said
        for i in range(0, len(pieces), 2):
            seg = pieces[i]
            for e in lex().get("phrases", []) + lex().get("words", []):
                if e.get("find") and e["_re"].search(seg):
                    rep = e.get("replace", "")

                    def keep_case(m, rep=rep):
                        s = m.group(0)
                        return rep.capitalize() if rep and s[:1].isupper() else rep
                    seg = e["_re"].sub(keep_case, seg)
                    changes.append(f"slop '{e['find']}' -> '{rep or '(removed)'}'")
            pieces[i] = seg
        t = "".join(pieces)
    t = re.sub(r"!{2,}", "!", t)
    if transcript and SOUND_TAG_RE.search(t):       # transcript sound tags (*Crowd noises*, [Music]) are not words
        t = SOUND_TAG_RE.sub("", t)
        t = re.sub(r'"\s+', '"', t)
        changes.append("removed transcript sound tags")
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = "\n".join(x.strip() for x in t.split("\n")) if multiline else t.strip()
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    for i, u in enumerate(urls):
        t = t.replace(f"\x00{i}\x00", u)
    return t, changes


# ---------------------------------------------------------------- "sounds like AI" panel (skill detect.py, adapted)
def _clamp(n):
    return max(0.0, min(100.0, n))


def _scale(v, human, machine):
    return 50.0 if human == machine else _clamp((v - machine) / (human - machine) * 100)


def human_panel(text):
    """Only checks that can judge this much text count. {score, checks{name: (score, detail)}, verdict}."""
    L = lex()
    words = re.findall(r"[A-Za-z']+", text)
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if len(s.split()) > 2]   # "4.7x" stays one word
    checks = {}
    hits, found = 0, []
    for e in L.get("words", []) + L.get("phrases", []):
        n = len(e["_re"].findall(text))
        if n:
            hits += n
            found.append(e["find"])
    dens = hits * 100 / max(1, len(words))
    checks["slop words"] = (_scale(dens, 0.0, 4.0), f"{hits} stock term(s)" + (f": {', '.join(found[:4])}" if found else ""))
    inv = sum(1 for c in text if unicodedata.category(c) == "Cf" and c not in "‍‌")
    em, curly, ell = text.count("—"), sum(text.count(c) for c in "‘’“”"), text.count("…")
    per1k = (inv * 4 + em * 2 + curly + ell) * 1000 / max(len(text), 1)
    checks["keyboard fingerprint"] = (_scale(per1k, 0.0, 12.0), f"{inv} invisible, {em} em dash, {curly} curly quote, {ell} ellipsis")
    tells = [s["id"] for s in L.get("structures", []) if s.get("_re") and s["_re"].search(text)]
    checks["AI sentence shapes"] = (_clamp(100 - len(tells) * 30), f"{len(tells)} found" + (f": {', '.join(tells[:3])}" if tells else ""))
    if len(sents) >= 4:
        lens = [len(s.split()) for s in sents]
        cv = statistics.pstdev(lens) / statistics.mean(lens)
        checks["sentence rhythm"] = (_scale(cv, 0.70, 0.22), f"variation {cv:.2f} across {len(sents)} sentences")
    if len(words) >= 25:
        conc = len(re.findall(r"\b\d[\d,.]*%?\b|\$\d", text)) + len(set(re.findall(r"(?<!^)\b[A-Z][a-z]{2,}\b", text, re.M)))
        checks["specific details"] = (_scale(conc * 100 / len(words), 6.0, 0.5), f"{conc} names or numbers")
    sc = [v[0] for v in checks.values()]
    overall = statistics.mean(sc) * 0.6 + min(sc) * 0.4
    return {"score": round(overall), "checks": {k: (round(v[0]), v[1]) for k, v in checks.items()},
            "verdict": "pass" if overall >= 70 and min(sc) >= 55 else "fail"}


# ---------------------------------------------------------------- hook score (skill hookscore.py, adapted)
STAKES = set("stop never wrong mistake lost lose losing cost broke broken failed fail nobody no not don't dont doesn't didn't "
             "can't won't quit fired deleted killed kill kills replaced cut beat free paid saved first banned illegal worst hate "
             "wasted scam lie lied truth secret hidden stole stolen before until instead but except unless problem risk warning "
             "regret only without vs actually crashed crash died dies dead caught arrested escaped robbed robbery chased chase "
             "jumped fell wrecked last almost nearly every whole entire perfect accidentally".split())
SPOKEN = set("zero two three four five six seven eight nine ten eleven twelve fifteen twenty thirty forty fifty hundred thousand "
             "million billion dozen half twice triple".split())
MONEY = set("dollars dollar bucks grand percent cents k".split())
WEAK_OPENERS = ["so", "ok", "okay", "hey", "hi", "hello", "guys", "yo", "alright", "welcome", "today", "basically", "honestly",
                "look", "listen", "um", "just", "let", "lets", "let's", "one of", "have you", "did you", "do you", "are you", "in this",
                "the thing", "a lot", "there is", "there are", "this is", "it is", "when it", "you know"]
_DEAL = [(re.compile(r"(?i)^\s*(?:stop scrolling|don'?t scroll)"), "opens with 'stop scrolling'"),
         (re.compile(r"(?i)\b(?:in (?:this|today'?s) (?:video|reel)|i'?m going to show you)\b"), "video preamble"),
         (re.compile(r"(?i)^\s*(?:hey |hi |what'?s up |welcome )"), "greeting"), (re.compile(r"(?:^|\s)#\w+"), "hashtag in the hook")]


def hook_score(text, names=()):
    """0-100 + verdict strong/ok/weak + the weakest part. names = streamer names (a named person counts as address)."""
    t = re.sub(r"\s*\|.*$", "", str(text or "")).strip() or str(text or "")      # 'Hook | Streamer (Game)': score the hook part
    w = re.findall(r"[A-Za-z0-9$%'-]+", re.sub(r"(?<=\d),(?=\d)", "", t))
    low = [x.lower().strip("'") for x in w]
    n, chars = len(w), len(t)
    r = {}
    s = 100.0 if 4 <= n <= 12 else _clamp(100 - (4 - n) * 22) if n < 4 else _clamp(100 - (n - 12) * 11)
    if chars > 60:
        s -= 12
    r["length"] = (_clamp(s), f"{n} words, about {n / 2.75:.1f} s to read")
    nums = re.findall(r"\$\s?\d[\d,]*|\b\d[\d,.]*\s?(?:%|k\b|x\b)?", t)
    namel = {x.lower() for x in names if x}
    propers = {x for x in re.findall(r"\b[A-Z][A-Za-z0-9]{2,}\b", t) if x.upper() != x or len(x) <= 5} | {x for x in w if x.lower() in namel}
    hits = len(nums) + len(propers) + sum(1 for x in low if x in SPOKEN or x in MONEY)
    r["specific"] = (15.0 if not hits else _clamp(45 + hits * 30), f"{hits} name(s) or number(s)")
    mk = sorted({x for x in low if x in STAKES} | ({"a price"} if re.search(r"\$\s?\d", t) else set()))
    r["stakes"] = ({0: 25.0, 1: 70.0}.get(len(mk), 100.0), f"{len(mk)} tension word(s)" + (f": {', '.join(mk[:3])}" if mk else ""))
    opener = " ".join(low[:2])
    pen = 30 if low and any(opener.startswith(x) or low[0] == x for x in WEAK_OPENERS) else 0
    pay = next((i for i, x in enumerate(low) if x in STAKES or x in SPOKEN or x in MONEY or re.match(r"\$?\d", x) or x in namel
                or (i and w[i][:1].isupper() and w[i] in propers)), None)
    base = 30.0 if pay is None else 100.0 if pay <= 3 else 70.0 if pay <= 6 else 40.0
    r["front-loaded"] = (_clamp(base - pen), "the interesting word comes " + ("never" if pay is None else f"at word {pay + 1}"))
    lowt = t.lower()
    if re.search(r"\b(you|your|you're|yourself)\b", lowt):
        a = (100.0, "speaks to the viewer")
    elif namel & set(low) or propers:
        a = (85.0, "names the person it is about")
    elif re.search(r"\b(i|my|me|we|our)\b", lowt):
        a = (70.0, "first person")
    else:
        a = (35.0, "nobody named")
    r["aimed"] = a
    flags = [m for p, m in _DEAL if p.search(t)]
    if emoji_count(t):
        flags.append("emoji in the hook")
    sc = [v[0] for v in r.values()]
    overall = _clamp(statistics.mean(sc) * 0.6 + min(sc) * 0.4 - len(flags) * 15)
    weakest = min(r, key=lambda k: r[k][0])
    verdict = "strong" if overall >= 70 and min(sc) >= 55 and not flags else "ok" if overall >= 50 else "weak"
    return {"score": round(overall), "verdict": verdict, "checks": {k: (round(v[0]), v[1]) for k, v in r.items()},
            "flags": flags, "weakest": weakest}


# ---------------------------------------------------------------- caption lint (skill caption.py, adapted per platform)
def lint_caption(text, platform="instagram"):
    """[(check, PASS|WARN|FAIL, detail)] + verdict. YouTube descriptions may hold links (they are clickable there)."""
    limit, cut, cap = (2200, 125, 5) if platform == "instagram" else (5000, 100, 15)
    s = (text or "").strip()
    first = s.split("\n")[0].strip() if s else ""
    tags = HASHTAG_RE.findall(s)
    window = s[:cut]
    asks = [nm for p, nm in ASKS if p.search(s)]
    out = []
    out.append(("length", "FAIL" if len(s) > limit else "PASS", f"{len(s)} / {limit} characters"))
    if not first:
        out.append(("first line", "FAIL", "opens on a blank line"))
    elif HASHTAG_RE.match(first) or first[:1] == "@":
        out.append(("first line", "FAIL", "opens on a hashtag or a mention"))
    elif len(first) > cut:
        out.append(("first line", "WARN", f"{len(first)} characters: cut at {cut} in the feed"))
    else:
        out.append(("first line", "PASS", f"{len(first)} characters, shows whole"))
    filler = [x for x in tags if x.lower() in FILLER_TAGS]
    dup = len(tags) - len({x.lower() for x in tags})
    if len(tags) > cap:
        out.append(("hashtags", "FAIL", f"{len(tags)} tags, over the cap of {cap}"))
    elif filler or dup:
        out.append(("hashtags", "WARN", f"generic tags {' '.join(filler)}" if filler else f"{dup} repeated tag(s)"))
    else:
        out.append(("hashtags", "PASS", f"{len(tags)} topic tag(s)"))
    links = LINK_RE.findall(s)
    if platform == "instagram" and links:
        out.append(("links", "WARN", f"{len(links)} link(s): links are not clickable in an Instagram caption"))
    else:
        out.append(("links", "PASS", "no dead links"))
    if len(asks) > 1:
        out.append(("one ask", "WARN", f"{len(asks)} asks ({', '.join(asks)}): two asks are as good as none"))
    else:
        out.append(("one ask", "PASS", f"ask: {asks[0]}" if asks else "no ask (fine for a clip)"))
    emo = emoji_count(s)
    out.append(("emoji", "WARN" if emo > 2 or emo * 100 / max(1, len(s)) > 4 else "PASS", f"{emo} emoji"))
    hits = banned_hits(s)
    out.append(("corny phrases", "FAIL" if hits else "PASS", ", ".join(hits) if hits else "none"))
    out.append(("!!!", "FAIL" if re.search(r"!{2,}", s) else "PASS", "repeated exclamation marks" if re.search(r"!{2,}", s) else "none"))
    verdict = "fail" if any(x[1] == "FAIL" for x in out) or any(x[1] == "WARN" and x[0] in ("hashtags", "links", "one ask", "emoji")
                                                               for x in out) else "pass"
    return out, verdict


def _lint_points(rows):
    return round(statistics.mean({"PASS": 100, "WARN": 55, "FAIL": 0}[x[1]] for x in rows))


# ---------------------------------------------------------------- checks per kind
def check_title(title, names=()):
    p = []
    hs = hook_score(title, names)
    hits = banned_hits(title)
    if hits:
        p.append("corny phrase: " + ", ".join(hits))
    if emoji_count(title) > 1:
        p.append("more than one emoji")
    if re.search(r"!{2,}", title):
        p.append("'!!' or '!!!'")
    if HASHTAG_RE.search(title):
        p.append("hashtag in the title")
    hp = human_panel(title)
    if hp["checks"]["slop words"][0] < 100:
        p.append("stock words: " + hp["checks"]["slop words"][1])
    if hp["checks"]["keyboard fingerprint"][0] < 100:
        p.append("non-keyboard characters")
    if len(title) > 100:
        p.append("longer than 100 characters")
    if hs["verdict"] == "weak":
        p.append(f"weak hook (weakest part: {hs['weakest']}, {hs['checks'][hs['weakest']][1]})")
    if hs["flags"]:
        p.append("; ".join(hs["flags"]))
    return {"kind": "title", "text": title, "score": hs["score"], "verdict": "fail" if p else "pass", "problems": p, "hook": hs}


def check_body(text, platform):
    rows, v = lint_caption(text, platform)
    # the "sounds human" panel judges the written part; the fixed credit / permission / tag lines are not prose
    prose = re.split(r"\n\s*\n?Clip from |\nUsed with permission", text or "")[0]
    hp = human_panel(prose if prose.strip() else text)
    p = [f"{k}: {d}" for k, st, d in rows if st == "FAIL" or (st == "WARN" and k in ("hashtags", "links", "one ask", "emoji"))]
    if hp["verdict"] == "fail":
        weak = min(hp["checks"], key=lambda k: hp["checks"][k][0])
        p.append(f"sounds machine-made ({weak}: {hp['checks'][weak][1]})")
    score = round(_lint_points(rows) * 0.5 + hp["score"] * 0.5)
    return {"kind": "caption" if platform == "instagram" else "description", "text": text, "score": score,
            "verdict": "fail" if p else "pass", "problems": p, "lint": rows, "human": hp}


def check_tags(tags, platform):
    cap = 5                                           # Instagram cap; also our YouTube rule (4 + #Shorts)
    p = []
    low = [t.lower() for t in tags]
    filler = [t for t in tags if t.lower() in FILLER_TAGS]
    if filler:
        p.append("generic tags: " + " ".join(filler))
    if len(tags) > cap:
        p.append(f"{len(tags)} tags (keep {cap} or fewer)")
    if len(set(low)) < len(low):
        p.append("repeated tag")
    bad = [t for t in tags if not re.fullmatch(r"#[A-Za-z0-9_]{2,30}", t)]
    if bad:
        p.append("odd tag(s): " + " ".join(bad))
    topic = [t for t in tags if t.lower() not in FILLER_TAGS | YT_OK_TAGS]
    if len(topic) < 2:
        p.append("fewer than 2 topic tags")
    score = max(0, 100 - 25 * len(p))
    return {"kind": f"hashtags ({platform})", "text": " ".join(tags), "score": score, "verdict": "fail" if p else "pass", "problems": p}


# ---------------------------------------------------------------- fixing
def fix_tags(tags, platform, extra=()):
    """Drop generic/duplicate/odd tags, keep at most 5 (YouTube: 4 + #Shorts); top up from the clip's own facts."""
    out, seen = [], set()
    for t in list(tags) + list(extra):
        t = "#" + re.sub(r"[^A-Za-z0-9_]", "", str(t).lstrip("#"))
        k = t.lower()
        if len(t) < 3 or len(t) > 31 or k in seen or k in FILLER_TAGS or k in YT_OK_TAGS:
            continue
        seen.add(k)
        out.append(t)
    out = out[:4 if platform == "youtube" else 5]
    if platform == "youtube":
        out.append("#Shorts")
    return out


def title_candidates(root, info, disp, game):
    """Truthful options from the clip's own data, best first."""
    c = []
    t = (root.get("title") or "").strip()
    if t and not banned_hits(t):                    # a corny title is replaced, never cut into a fragment
        c.append(t)
    for k in ("hook_now", "hook"):
        h = (root.get(k) or "").strip()
        if h and not banned_hits(h):
            c.append(f"{h.capitalize() if h.isupper() else h} | {disp}" + (f" ({game})" if game else ""))
    bl = ((info.get("post_worthy") or {}).get("best_line") or {}).get("text")
    if bl and not banned_hits(bl):
        c.append(f'{disp}: "{bl.strip().rstrip(".")}"')
    c.append(f"{disp} in {game}" if game else f"{disp} stream moment")
    seen, out = set(), []
    for x in c:
        x = humanize(re.sub(r"\s+", " ", x).strip(" |:"), multiline=False, transcript=True)[0]
        if x and x.lower() not in seen and len(x) <= 100:
            seen.add(x.lower())
            out.append(x)
    return out


def game_short(g):
    g = (g or "").strip()
    return {"grand theft auto vi": "GTA 6", "grand theft auto v": "GTA 5"}.get(g.lower(), g)


def _bare_link(link):
    return re.sub(r"^https?://(www\.)?", "", link or "").rstrip("/")


def build(root, info, p):
    """Final post texts for one moment. Title: the clip's title, else the best truthful candidate that passes.
    Bodies: full -> without the situation line -> without the ask -> minimal, until the check passes.
    The owner's own typed title is never rewritten (only cleaned); if it fails, the report says why."""
    disp = p["disp"]
    names = [disp, root.get("streamer") or ""]
    game = game_short(root.get("game") or info.get("game") or "")
    manual = root.get("title_src") in ("manual", "pasted")
    if manual:                                        # your own words: cleaned and simplified, never rewritten
        own = humanize(p["title"], multiline=False, lexical=False)[0]
        simple = emoji_strip(own).strip(" |:-")    # only the emoji go; your words stay
        cands = [own] + ([simple] if simple != own and len(simple.split()) >= 2 else [])
    else:
        cands = title_candidates(dict(root, title=p["title"]), info, disp, game)
    checked = [check_title(c, names) for c in cands] or [check_title(disp, names)]
    good = [c for c in checked if c["verdict"] == "pass"]
    # the clip's own title wins whenever it passes; the next truthful option only when it fails
    tc = good[0] if good else (checked[0] if manual else max(checked, key=lambda c: c["score"]))
    tc["regenerated"] = (not manual) and tc["text"] != humanize(p["title"], multiline=False)[0]
    tc["own_title"] = manual
    title = tc["text"]

    prompt = humanize(p.get("prompt") or "", multiline=False)[0]
    if banned_hits(prompt):
        prompt = ""
    prompt = emoji_strip(prompt, keep=1)
    save = humanize(p.get("save") or "", multiline=False)[0]
    if prompt and save:                               # one ask only
        save = ""
    sit = humanize(p.get("sit") or "", multiline=False, transcript=True)[0]
    if banned_hits(sit):
        sit = strip_banned(sit)
    first = humanize(p.get("first") or "", multiline=False, transcript=True)[0]
    if banned_hits(first):
        first = strip_banned(first)
    extra = [disp.replace(" ", ""), root.get("streamer") or "", "gta6" if "GTA 6" in game else re.sub(r"\W", "", game.lower())]
    yt_tags = fix_tags(p.get("yt_tags") or [], "youtube", extra)
    ig_tags = fix_tags(p.get("ig_tags") or [], "instagram", extra)
    link = p.get("link") or ""
    permission = "Used with permission." + (" Captions are automatic." if p.get("has_caps") else "")

    qs = [x for x in re.split(r"(?<=[.!?])\s+", prompt) if "?" in x]
    question = (qs[-1] if qs else "").strip()           # level 2 keeps only the question of the ask

    def ask(level):
        return prompt if level < 2 else question if level == 2 else ""

    def yt_body(level):
        parts = [first if level < 1 else "", ask(level), save if level < 2 else "", "",
                 f"Clip from {disp}'s stream" + (f": {link}" if link else ""), permission, "", " ".join(yt_tags)]
        return humanize("\n".join(parts), lexical=False)[0]          # the pieces were cleaned one by one above

    def ig_body(level):                               # level 4 = minimal: credit, permission, tags (no title line)
        parts = [title if level < 4 else "", sit if level < 1 else "", ask(level), save if level < 2 else "", "",
                 f"Clip from {disp}'s stream" + (f" ({_bare_link(link)})" if link else ""), "Used with permission.", "", " ".join(ig_tags)]
        return humanize("\n".join(parts), lexical=False)[0][:2200]

    def settle(make, platform):
        last = None
        for level in range(5):
            r = check_body(make(level), platform)
            r["simplified"] = level
            if r["verdict"] == "pass":
                return r
            last = r
        return last

    yd, ig = settle(yt_body, "youtube"), settle(ig_body, "instagram")
    ty, ti = check_tags(yt_tags, "youtube"), check_tags(ig_tags, "instagram")
    report = {"title": tc, "yt_description": yd, "ig_caption": ig, "hashtags_yt": ty, "hashtags_ig": ti}
    ok = all(r["verdict"] == "pass" for k, r in report.items() if not (k == "title" and manual))
    return {"title": title, "yt_title": title[:100], "yt_description": yd["text"], "ig_caption": ig["text"],
            "hashtags": " ".join(yt_tags), "hashtags_ig": " ".join(ig_tags),
            "credit": f"Clip from {disp}'s stream" + (f": {link}" if link else ""), "link": link,
            "comment_prompt": prompt, "save_line": save, "situation_caption": sit,
            "text_check": {"ok": ok, "scores": {k: r["score"] for k, r in report.items()},
                           "problems": {k: r["problems"] for k, r in report.items() if r["problems"]},
                           "title_regenerated": tc["regenerated"], "own_title": manual,
                           "simplified": {"yt_description": yd.get("simplified", 0), "ig_caption": ig.get("simplified", 0)}},
            "_report": report}
