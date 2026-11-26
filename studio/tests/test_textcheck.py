"""Post text checker (2026-11-26): our rules + instagram-agent-skill (MIT) ideas. Every text must pass before use."""


def _t():
    import textcheck
    return textcheck


def test_banned_phrases_caught_even_with_extra_words():
    t = _t()
    for s in ("Chat Went Crazy | KaiCenat", "chat went instantly crazy", "He didn't see that coming", "WAIT FOR IT",
              "watch till the end", "you won't believe this", "streamer reacts to gta"):
        if not t.banned_hits(s):
            raise AssertionError(f"not caught: {s}")
    for s in ("NO WAY", "No way! | Kai (GTA 6)", "this is unreal", "bank heist gone wrong"):
        if not t.banned_hits(s):
            raise AssertionError(f"short corny hook not caught: {s}")
    for s in ("his reaction to the cop", "no wayfinding needed", "the ending credits roll", "kai lost $40k on one spin",
              "Unreal Engine 5 heist", "No way out of the bank", "the ending of the heist"):
        if t.banned_hits(s):
            raise AssertionError(f"harmless text refused: {s} -> {t.banned_hits(s)}")


def test_review_fixes_meaning_quotes_emoji_hashtags():
    t = _t()
    if "not" not in t.humanize("He did *not* crash", multiline=False)[0]:
        raise AssertionError("asterisk text removed outside transcripts")
    if "[GTA RP]" not in t.humanize("Kai [GTA RP] heist", multiline=False)[0]:
        raise AssertionError("bracket text removed")
    if "*crowd noises*" in t.humanize('Lacy: "*crowd noises* Ow"', multiline=False, transcript=True)[0].lower():
        raise AssertionError("transcript sound tag kept")
    q = t.humanize('Kai: "it is crucial" - a crucial win', multiline=False)[0]
    if '"it is crucial"' not in q or q.endswith("crucial win"):
        raise AssertionError(f"quote changed or slop outside kept: {q}")
    if t.humanize("Kai's vital mistake", multiline=False, lexical=False)[0] != "Kai's vital mistake":
        raise AssertionError("own text swapped")
    s = t.emoji_strip("KAI LOL \U0001F468‍\U0001F469‍\U0001F467")
    if s != "KAI LOL":
        raise AssertionError(repr(s))
    if t.emoji_count("Kai lost 40k \U0001F44D\U0001F3FD") != 1:
        raise AssertionError("skin tone counted as two emoji")
    if "hashtag in the title" in " ".join(t.check_title("#1 moment for Kai")["problems"]):
        raise AssertionError("#1 treated as a hashtag")
    own = {"id": 2, "streamer": "kai", "title": "No way Kai escaped the cops at 5 stars", "title_src": "manual", "game": ""}
    o = t.build(own, {}, {"title": own["title"], "first": "", "sit": "", "prompt": "", "save": "", "disp": "Kai", "link": "",
                          "has_caps": False, "yt_tags": ["#kai", "#gta6"], "ig_tags": ["#kai", "#gta6"]})
    if o["title"] != own["title"]:
        raise AssertionError(f"own title cut: {o['title']!r}")


def test_humanizer_cleans_without_breaking_text():
    t = _t()
    s, ch = t.humanize("Lacy: “*Crowd noises* Ow” — a game-changer!!!​", transcript=True)
    if any(c in s for c in "“”—​*") or "!!" in s or "game-changer" in s.lower():
        raise AssertionError(f"not cleaned: {s!r}")
    keep = "भाई क्या हुआ \U0001F468‍\U0001F469‍\U0001F467"
    if t.humanize(keep)[0] != keep:
        raise AssertionError("Hindi text or an emoji family was damaged")


def test_hook_score_ranks_concrete_above_generic():
    t = _t()
    good = t.hook_score("kai lost $40k on one spin", ["kai"])
    bad = t.hook_score("so this happened today")
    if not good["score"] > bad["score"] + 20 or bad["verdict"] == "strong":
        raise AssertionError(f"{good['score']} vs {bad['score']}")
    if not t.hook_score("hey guys #gta6 \U0001F480")["flags"]:
        raise AssertionError("greeting/hashtag/emoji in a hook not flagged")


def test_caption_lint_rules():
    t = _t()
    rows, v = t.lint_caption("#gta6 first line\nsave this! share this!\nhttps://x.com/a\n#a #b #c #d #e #f", "instagram")
    st = {k: s for k, s, _ in rows}
    if v != "fail" or st["first line"] != "FAIL" or st["hashtags"] != "FAIL" or st["links"] != "WARN" or st["one ask"] != "WARN":
        raise AssertionError(st)
    rows, v = t.lint_caption("Kai lost $40k on one spin\nWould you spin again?\n\nClip from Kai's stream (twitch.tv/kai)\n\n#kaicenat #gta6", "instagram")
    if v != "pass":
        raise AssertionError(rows)


def test_tags_fixed_to_topic_tags():
    t = _t()
    out = t.fix_tags(["#reels", "#fyp", "#kaicenat", "#KaiCenat", "#gta6", "#bad tag"], "instagram", ["gtavi"])
    if out != ["#kaicenat", "#gta6", "#badtag", "#gtavi"]:
        raise AssertionError(out)
    yt = t.fix_tags(["#kaicenat", "#gta6"], "youtube")
    if yt[-1] != "#Shorts" or t.check_tags(yt, "youtube")["verdict"] != "pass":
        raise AssertionError(yt)


def test_build_always_returns_passing_texts():
    t = _t()
    root = {"id": 1, "streamer": "kaicenat", "title": "Chat Went Crazy | KaiCenat (GTA 6)", "title_src": "auto",
            "game": "Grand Theft Auto VI", "hook_now": "CHAT WENT CRAZY"}
    info = {"post_worthy": {"best_line": {"text": "I said do y'all believe"}}}
    out = t.build(root, info, {"title": root["title"], "first": "KaiCenat in Grand Theft Auto VI.", "sit": "",
                               "prompt": "What would you have done here? \U0001F447", "save": "Save this for when you play \U0001F4CC",
                               "disp": "KaiCenat", "link": "https://www.twitch.tv/kaicenat", "has_caps": True,
                               "yt_tags": ["#kaicenat", "#gta6", "#clips", "#Shorts"], "ig_tags": ["#kaicenat", "#gta6", "#reels"]})
    tc = out["text_check"]
    if not tc["ok"] or t.banned_hits(out["title"]) or "#reels" in out["ig_caption"] or "https://" in out["ig_caption"]:
        raise AssertionError(tc)
    if out["save_line"]:
        raise AssertionError("two asks kept")
    own = dict(root, title="KAI WAS NOT READY FOR THIS \U0001F480", title_src="manual")
    o2 = t.build(own, info, {**{"first": "", "sit": "", "prompt": "", "save": "", "disp": "KaiCenat", "link": "", "has_caps": False,
                                "yt_tags": ["#kaicenat", "#gta6"], "ig_tags": ["#kaicenat", "#gta6"]}, "title": own["title"]})
    if o2["title"] != "KAI WAS NOT READY FOR THIS":
        raise AssertionError(f"own title should only be simplified: {o2['title']!r}")
