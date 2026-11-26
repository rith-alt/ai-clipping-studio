"""Prompt 1 known bugs + owner-override issues (RKC). Each test names the bug it guards."""


def _eq(a, b, what=""):
    if a != b:
        raise AssertionError(f"{what}: expected {b!r}, got {a!r}")


# ---------------------------------------------------------------- bug 1: hook over the face (facecam on top)
def test_bug1_hook_never_over_facecam_panel():
    import store
    import viral
    hooks = ["WATCH ISHOWSPEED IN GTA 6", "SPEED SINKS THE EIGHT BALL FIRST", "KAI LOST 40K ON ONE SPIN",
             "A", "LACY'S FIRST JET IN GTA 6", "SUPERCALIFRAGILISTIC EXPIALIDOCIOUS WORDS"]
    old_font = store.get_setting("viral_font", "Anton")
    try:
        for font in viral.FONTS:
            store.set_setting("viral_font", font)
            for h in hooks:
                g = viral.headline_layout(h, "facecam_below")
                if g["top"] - g["bw"] < viral.TOP_H:
                    raise AssertionError(f"{font} '{h}': hook top {g['top']} (outline {g['bw']}) inside the facecam panel")
                if g["top"] + g["block_h"] > 1536:
                    raise AssertionError(f"'{h}': hook runs into the caption/platform area")
    finally:
        store.set_setting("viral_font", old_font)
    return f"{len(hooks)} hooks x {len(viral.FONTS)} fonts start under y={viral.TOP_H}"


def test_bug1_render_uses_new_place_and_editor_finds_old_hooks():
    import inspect
    import editpreview
    import layout
    import viral
    src = inspect.getsource(layout)
    if '"facecam_edge" if used == "viral"' in src or src.count('"facecam_below" if used == "viral"') != 2:
        raise AssertionError("layout.py does not use facecam_below for the viral facecam layout everywhere")
    _eq(inspect.signature(viral.headline_layout).parameters["anchor"].default, "facecam_below", "default anchor")
    old = {"layout": {"hook_on_screen": {"placement": "centred on the facecam's lower edge (first 3 s); Anton 124 px"}}}
    new = {"layout": {"hook_on_screen": {"placement": "just under the facecam panel, never over the face (first 3 s)"}}}
    _eq(editpreview._anchor(old), "facecam_edge", "old clip keeps its old hook place (to find the burned hook)")
    _eq(editpreview._anchor(new), "facecam_below", "new clip")
    _eq(editpreview._new_anchor("facecam_edge"), "facecam_below", "a new hook typed on an old clip")
    _eq(editpreview._new_anchor("y:798"), "y:798", "split 40/60 unchanged")


# ---------------------------------------------------------------- bug 2: invisible / control characters
CASES_DROP = {
    "zero-width space": ("GG​ wins", "GG wins"),
    "bidi override": ("GG ‮wins‬", "GG wins"),
    "isolates": ("⁦GG wins⁩", "GG wins"),
    "soft hyphen": ("GG­ wins", "GG wins"),
    "BOM": ("﻿GG wins", "GG wins"),
    "word joiner": ("GG⁠ wins", "GG wins"),
    "bell + escape": ("GG\x07\x1b wins", "GG wins"),
    "lone tag char": ("GG\U000e0041 wins", "GG wins"),
    "lone variation selector": ("GG️ wins", "GG wins"),
    "ZWJ between latin letters": ("G‍G wins", "GG wins"),
    "NBSP + thin space": ("GG wins now", "GG wins now"),
    "ideographic space": ("GG　wins", "GG wins"),
    "line separator": ("GG wins", "GG wins"),
}
CASES_KEEP = {
    "family emoji (ZWJ)": "GG \U0001f468‍\U0001f469‍\U0001f467 ok",
    "skin tone": "nice \U0001f44d\U0001f3fd",
    "keycap": "number 1️⃣",
    "flag": "India \U0001f1ee\U0001f1f3",
    "subdivision flag (tag chars)": "go \U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f",
    "heart with VS16": "love ❤️",
    "Devanagari ZWJ": "क्‍ष",
    "Persian ZWNJ": "می‌خواهم",
    "Telugu": "తెలుగు",
    "Hindi words": "यह क्या है",
}


def test_bug2_cleaner_drops_invisible_characters():
    import textsafe
    for name, (raw, want) in CASES_DROP.items():
        _eq(textsafe.clean(raw), want, name)
    return f"{len(CASES_DROP)} cases"


def test_bug2_cleaner_keeps_real_text():
    import textsafe
    for name, raw in CASES_KEEP.items():
        _eq(textsafe.clean(raw), raw, name)
    _eq(textsafe.clean("line 1\nline​ 2", multiline=True), "line 1\nline 2", "multiline keeps line breaks")
    _eq(textsafe.clean("line 1\nline 2"), "line 1 line 2", "single line turns breaks into spaces")
    return f"{len(CASES_KEEP)} cases"


def test_bug2_entry_points_clean():
    import publish
    import store
    import textlayers
    _eq(store.parse_hook("speed thought the cop​ was an npc"), "speed thought the cop was an npc", "pasted hook")
    _eq(store.parse_hook("GG​ \U0001f525​ wins", emoji_ok=True), "GG \U0001f525 wins", "hook with emoji")
    lay = textlayers.clean([{"text": "hi​ there‮\nline﻿ two", "a": 0, "b": 2}])
    _eq(lay[0]["text"], "hi there\nline two", "text layer")
    cid = None
    try:
        con = store.connect()
        row = con.execute("SELECT id FROM clips ORDER BY id LIMIT 1").fetchone()
        cid = row[0] if row else None
    except Exception:
        pass
    if not cid:
        return "sheet part skipped: no clip in this data copy"
    res = publish.parse_sheet(f"=== CLIP {cid} ===\nTITLE: kai lost​ 40k on one spin\nDESCRIPTION: ok‮\n"
                              "HASHTAGS: #gta6\n")
    if not res["items"]:
        raise AssertionError(f"sheet not read: {res['errors']}")
    it = res["items"][0]
    title = it["new"].get("title") if isinstance(it.get("new"), dict) else None
    if title is not None:
        _eq(title, "kai lost 40k on one spin", "sheet title")
    if any(ch in str(it) for ch in "​‮ "):
        raise AssertionError("invisible character survived the sheet parser")


# ---------------------------------------------------------------- bug 3: key word size preview vs render
def test_bug3_editor_says_when_the_copy_is_older():
    import editsave
    import viralfx
    real_info = editsave._info
    learned = sorted(viralfx.learned_key_words())
    infos = {}
    editsave._info = lambda c: infos.get(c["id"], {})
    try:
        best, clean = {"id": 2, "variant": "captions"}, {"id": 1}
        infos[1] = {"fx": {"fx_keywords": True}}
        infos[2] = {"captions": {"settings": {"caption_size": 156}}}                      # burned before 2026-11-20
        if "before key words" not in editsave.caption_note(best, clean):
            raise AssertionError("old captioned copy: no note")
        infos[2] = {"captions": {"settings": {"fx_keywords": True, "fx_key_extra": learned}}}
        _eq(editsave.caption_note(best, clean), "", "same settings: no note")
        infos[2] = {"captions": {"settings": {"fx_keywords": False, "fx_key_extra": learned}}}
        if "were off" not in editsave.caption_note(best, clean):
            raise AssertionError("key words were off: no note")
        _eq(editsave.caption_note(clean, clean), "", "no captioned copy: no note")
    finally:
        editsave._info = real_info


def test_bug3_preview_and_ass_use_same_key_word_sizes():
    import captions_v2
    import viral
    words = [{"w": "speed", "a": 0.0, "b": 0.5}, {"w": "lost", "a": 0.5, "b": 1.0}, {"w": "forty", "a": 1.0, "b": 2.0}]
    cfg = {**viral.caption_cfg(), "fx_keywords": True, "fx_emoji": False, "fx_key_extra": ["forty"]}
    ev = []
    ass, _ = captions_v2.make_ass(words, cfg, "viral", events=ev)
    last = [ln for ln in ass.splitlines() if ln.startswith("Dialogue")][-1]
    if "\\fscx122" not in last or ev[-1]["parts"][-1]["scale"] != 1.22:
        raise AssertionError("current key word: burn and preview scale differ")
    if "\\fscx114" not in ass or not any(p["kind"] == "key" and p["scale"] == 1.14 for e in ev for p in e["parts"]):
        raise AssertionError("other key word: burn and preview scale differ")
    return "measured separately on clip 338: fresh render vs preview within 1-2 px"


# ---------------------------------------------------------------- bug 4: editor preview from a clean source
def test_bug4_nohook_piece_uses_the_clips_own_facecam_box():
    import inspect
    import editpreview
    import layout
    import store
    if "face_box" not in inspect.signature(layout.for_streamer).parameters:
        raise AssertionError("layout.for_streamer has no face_box")
    if 'face_box=lay.get("facecam_box")' not in inspect.getsource(editpreview.nohook_job):
        raise AssertionError("nohook_job does not pass the clip's own facecam box")
    real = store.facecam
    store.facecam = lambda name: {"x": 0.0, "y": 0.4628, "w": 0.1772, "h": 0.1867}       # the box moved later
    try:
        own = {"x": 0.0411, "y": 0.4453, "w": 0.1741, "h": 0.1834}
        style = {"look": "viral"}
        args, info = layout.for_streamer("teststreamer", "", style, pick={"layout": "viral", "by": "test"}, face_box=own)
        got = info.get("facecam_box") or {}
        if abs(got.get("x", -1) - own["x"]) > 0.002 or abs(got.get("y", -1) - own["y"]) > 0.002:
            raise AssertionError(f"used box {got}, wanted the clip's own {own}")
    finally:
        store.facecam = real


# ---------------------------------------------------------------- bug 5: no text box by default
def test_bug5_text_layer_has_no_box_by_default():
    import textlayers
    for raw in ({"text": "hi"}, {"text": "hi", "box": "yes"}, {"text": "hi", "box": 1}, {"text": "hi", "box": None}):
        lay = textlayers.clean([raw])[0]
        _eq(lay["box"], False, f"box for {raw}")
    on = textlayers.clean([{"text": "hi", "box": True, "box_color": "#112233", "box_opacity": 0.4}])[0]
    _eq((on["box"], on["box_color"], on["box_opacity"]), (True, "#112233", 0.4), "box turned on keeps colour + opacity")


# ---------------------------------------------------------------- owner overrides
def test_fullscreen_rule_never_blocks_light_jobs():
    import loadgate
    for k in ("social_post", "postpack", "pw_score", "card_thumbs", "channel_sort"):
        if k in loadgate.HEAVY_FS:
            raise AssertionError(f"light job {k} waits for full screen")
    real = loadgate.fullscreen_app
    loadgate.fullscreen_app = lambda: "testgame"
    try:
        if loadgate._other_reason("social_post"):
            raise AssertionError("posting waited for a full-screen game")
        heavy = next(iter(sorted(loadgate.HEAVY_FS)))
        if loadgate.settings()["heavy_wait_fullscreen"] and "full screen" not in loadgate._other_reason(heavy):
            raise AssertionError(f"heavy job {heavy} did not wait for the game")
    finally:
        loadgate.fullscreen_app = real


def test_instagram_api_access_blocked_message():
    import social
    for raw in ({"error": {"message": "API access blocked.", "code": 200}}, {"error": "API access is blocked"}):
        m = social._err(raw)
        if "confirm your developer account" not in m or social.META_DEV_URL not in m:
            raise AssertionError(f"_err gave: {m}")
        if "confirm your developer account" not in social._meta_err(raw)["message"]:
            raise AssertionError("_meta_err message not mapped")
    _eq(social._err({"error": {"message": "Invalid OAuth access token"}}), "Invalid OAuth access token", "other errors unchanged")
