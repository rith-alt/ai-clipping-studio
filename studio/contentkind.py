"""What kind of content a clip is, so hooks, titles, hashtags, layout and moment-finding fit it. Works for any
streamer or creator, not only games.

Order: the stream's own category (Twitch "game" field, e.g. "Just Chatting", "Valorant", "Music") -> the streamer's
content type (Streamers page) -> words in the transcript -> "other"."""
import re

KINDS = {"gaming": "Gaming", "irl": "Just chatting / IRL", "talk": "Podcast / talk", "sports": "Sports",
         "music": "Music", "education": "Education", "vlog": "Vlog", "other": "Other"}

# Twitch / YouTube categories that are NOT games (lower case). Anything else that is set is a game title.
CATEGORY_KIND = {
    "just chatting": "irl", "irl": "irl", "travel & outdoors": "irl", "food & drink": "irl", "pools, hot tubs, and beaches": "irl",
    "asmr": "irl", "special events": "irl", "animals, aquariums, and zoos": "irl", "fitness & health": "sports",
    "talk shows & podcasts": "talk", "podcasts": "talk", "podcast": "talk", "politics": "talk", "news": "talk",
    "sports": "sports", "football": "sports", "basketball": "sports", "soccer": "sports", "cricket": "sports",
    "music": "music", "djs": "music", "singing": "music", "musicians": "music",
    "science & technology": "education", "software and game development": "education", "makers & crafting": "education",
    "education": "education", "art": "education", "co-working & studying": "education", "chess": "gaming",
    "vlog": "vlog", "people & blogs": "vlog", "travel & events": "vlog", "howto & style": "education",
    "entertainment": "other", "film & animation": "other", "comedy": "irl",
}
WORDS = {
    "talk": r"\b(podcast|episode|guest|our show|listeners)\b",
    "sports": r"\b(goal|match|referee|penalty|touchdown|wicket|innings|halftime|striker)\b",
    "music": r"\b(song|track|album|beat|verse|chorus|sing)\b",
    "education": r"\b(lesson|explain|tutorial|step one|how to|learn)\b",
}
LEGACY = {"irl": "irl", "talk": "talk", "gaming": "gaming", "other": "other"}


def detect(category="", streamer_type="", transcript=""):
    """One of KINDS."""
    c = (category or "").strip().lower()
    if c:
        if c in CATEGORY_KIND:
            return CATEGORY_KIND[c]
        if c not in ("unknown", "none", "n/a"):
            return "gaming"                           # Twitch category = a game title
    t = (streamer_type or "").strip().lower()
    if t in KINDS:
        return t
    text = (transcript or "").lower()
    for k, rx in WORDS.items():
        if len(re.findall(rx, text)) >= 2:
            return k
    return "other"


def game_of(category, kind):
    """The game title for hooks/hashtags, only when the clip really is gaming ('' otherwise)."""
    return (category or "").strip() if kind == "gaming" else ""


def tag(text):
    t = re.sub(r"[^0-9a-z]", "", (text or "").lower())
    return f"#{t}" if 2 <= len(t) <= 24 else ""


KIND_TAGS = {"gaming": ["#gaming"], "irl": ["#justchatting", "#irl"], "talk": ["#podcast", "#podcastclips"],
             "sports": ["#sports"], "music": ["#music", "#live"], "education": ["#learn", "#education"],
             "vlog": ["#vlog"], "other": ["#clips"]}
GAME_TAGS = {"grand theft auto vi": ["#gta6", "#gtavi"], "grand theft auto v": ["#gta5", "#gtav"],
             "counter-strike": ["#cs2"], "league of legends": ["#leagueoflegends"], "fortnite": ["#fortnite"],
             "minecraft": ["#minecraft"], "valorant": ["#valorant"]}


def hashtags(kind, category=""):
    """Tags for this kind of content (+ the game's own tags when it is a game). GTA 6 is just one example game."""
    out = list(KIND_TAGS.get(kind, ["#clips"]))
    g = game_of(category, kind)
    if g:
        out = GAME_TAGS.get(g.lower(), [tag(g)] if tag(g) else []) + out
    return [t for t in out if t]


def still_picture_ok(kind):
    """Talk, chatting, music, education and vlogs often have a still picture: that is normal, not 'nothing happens'."""
    return kind in ("irl", "talk", "music", "education", "vlog")
