"""Viral edit effects, applied in the final caption render (every clip gets it). Each effect has an on/off in
Settings > Clip style, and per clip in the editor inspector (saved as "fx" in the clip's info file).

  keywords   key words bigger + coloured in the captions                    (on)
  emoji      a small emoji after strong words                               (off)
  hook_anim  hook text fades in and rises, thicker outline                   (on)
  music      quiet music bed from YOUR OWN royalty-free folder, ducked under speech  (on, only if a folder is set)
  sfx        whoosh on cuts, hit on big reactions, pop on emoji (your folder, else the studio's own generated sounds) (on)
  punch      short punch-in zoom on big reactions                            (on)
  shake      gentle shake on impacts (crash / hit)                           (on)
  voice      voice effect on a short funny line (pitch / deep / robot / echo) (OFF; clips are labelled)
  denoise    hiss / hum removed from the AUDIO USED FOR CAPTIONS only (better accuracy; your clip's sound untouched) (on)
Loudness stays at -14 LUFS (re-measured when the sound is changed). Video stays 1080x1920, same x264 settings."""
import json
import random
import re
import subprocess
from pathlib import Path

import store

DEFAULTS = {"fx_keywords": True, "fx_emoji": False, "fx_hook_anim": True, "fx_music": True, "fx_sfx": True,
            "fx_punch": True, "fx_shake": True, "fx_voice": False, "fx_denoise": True,
            "fx_music_dir": "", "fx_sfx_dir": "", "fx_music_db": -24, "fx_voice_kind": "pitch_up"}
NAMES = {"fx_keywords": "Key words bigger and coloured", "fx_emoji": "Emoji after strong words",
         "fx_hook_anim": "Animated, bolder hook", "fx_music": "Music bed (your own songs folder)",
         "fx_sfx": "Sound effects on key moments", "fx_punch": "Punch-in zoom on big reactions",
         "fx_shake": "Gentle shake on impacts", "fx_voice": "Voice effect on a short funny line",
         "fx_denoise": "Clean up hiss/hum for better captions"}
VOICES = {"pitch_up": "Higher voice", "pitch_down": "Lower voice", "deep": "Deep voice", "robot": "Robot", "echo": "Echo"}
AUDIO_EXT = {".wav", ".mp3", ".ogg", ".m4a", ".flac"}
KEY_WORDS = set("""no way what wow insane crazy unreal huge never always best worst first last dead win won lost lose
omg bro yo stop wait run go money broke million crash fail help why how""".split())
EMOJI = {"crazy": "🤯", "insane": "🤯", "unreal": "🤯", "wow": "😮", "omg": "😱", "dead": "💀", "laugh": "😂",
         "haha": "😂", "lol": "😂", "fire": "🔥", "money": "💰", "win": "🏆", "won": "🏆", "crash": "💥", "no": "😳"}


def settings(fx_override=None):
    s = {k: store.get_setting(k, v) for k, v in DEFAULTS.items()}
    for k, v in (fx_override or {}).items():
        if k in DEFAULTS and isinstance(v, type(DEFAULTS[k])):
            s[k] = v
    return s


def save(d):
    out = {}
    for k, v in DEFAULTS.items():
        if k not in d:
            continue
        if isinstance(v, bool):
            out[k] = bool(d[k])
        elif k.endswith("_dir"):
            p = str(d[k] or "").strip().strip('"')
            if p and not Path(p).is_dir():
                raise store.Bad(f"That folder was not found: {p}")
            out[k] = p
        elif k == "fx_music_db":
            out[k] = max(-40, min(-12, int(d[k])))
        elif k == "fx_voice_kind":
            if d[k] not in VOICES:
                raise store.Bad("Unknown voice effect.")
            out[k] = d[k]
    for k, v in out.items():
        store.set_setting(k, v)
    return settings()


# ---------------------------------------------------------------- captions: key words + emoji
def key_word(w, extra=()):
    t = re.sub(r"[^\w']", "", (w or "").lower())
    return bool(t) and (t in KEY_WORDS or t in extra or (len(t) > 2 and (w or "").isupper()))


def emoji_for(w):
    return EMOJI.get(re.sub(r"[^\w]", "", (w or "").lower()), "")


def learned_key_words():
    try:
        import wordlists
        return {w.lower() for k in ("excite", "laugh") for w in wordlists.words(k) if " " not in w}
    except Exception:
        return set()


# ---------------------------------------------------------------- moments
def moments(words, info, dur):
    """Where things happen (clip seconds): cuts (big gaps between words = jump cuts), big reactions (loud peak,
    chat spike position), impacts (payoff crash/fail)."""
    out = {"cuts": [], "reactions": [], "impacts": []}
    for a, b in zip(words, words[1:]):
        if b["a"] - a["b"] > 0.9:
            out["cuts"].append(round(b["a"] - 0.05, 2))
    peak = info.get("hook_peak_pos") or (info.get("smart_length") or {}).get("spike")
    pw = info.get("post_worthy") or {}
    sig = pw.get("signals") or {}
    for t in (peak, (sig.get("loud") or {}).get("at"), (sig.get("laugh") or {}).get("at")):
        if isinstance(t, (int, float)) and 0.5 < t < dur - 0.5:
            out["reactions"].append(round(float(t), 2))
    pay = sig.get("payoff") or {}
    if pay.get("value") in ("crash", "fail") and isinstance(pay.get("at"), (int, float)):
        out["impacts"].append(round(float(pay["at"]), 2))
    for k in out:
        out[k] = sorted({x for x in out[k] if 0 <= x <= dur})[:6]
    return out


# ---------------------------------------------------------------- video: punch-in + shake
def video_filter(m, s):
    """Extra video filter BEFORE the captions (so captions never zoom or shake). '' when nothing applies."""
    zs = [f"between(t,{t - 0.05:.2f},{t + 0.55:.2f})*sin(PI*min(1,(t-{t - 0.05:.2f})/0.6))" for t in m["reactions"][:3]] if s["fx_punch"] else []
    sh = [f"between(t,{t:.2f},{t + 0.35:.2f})" for t in m["impacts"][:3]] if s["fx_shake"] else []
    if not zs and not sh:
        return ""
    z = "+".join(zs) or "0"
    zoom = f"(1+0.07*({z}))"
    parts = [f"scale=w='trunc(1080*{zoom}/2)*2':h='trunc(1920*{zoom}/2)*2':eval=frame:flags=bicubic"]
    k = "+".join(sh) or "0"
    x = f"(iw-1080)/2+({k})*10*sin(t*55)"
    y = f"(ih-1920)/2+({k})*8*cos(t*47)"
    if sh:                                       # room to shake: always 2% larger while shaking
        parts[0] = parts[0].replace(f"(1+0.07*({z}))", f"(1+0.07*({z})+0.02*({k}))")
    parts.append(f"crop=1080:1920:x='max(0,min(iw-1080,{x}))':y='max(0,min(ih-1920,{y}))'")
    return ",".join(parts)


# ---------------------------------------------------------------- sounds
def builtin_sfx():
    """The studio's OWN sound effects, generated with ffmpeg on first use (no third-party audio, no licence)."""
    d = store.DATA / "sfx_builtin"
    d.mkdir(parents=True, exist_ok=True)
    spec = {"whoosh": "anoisesrc=d=0.45:c=pink:a=0.6,highpass=f=300,lowpass=f=5000,afade=t=in:d=0.25,afade=t=out:st=0.25:d=0.2",
            "hit": "sine=f=70:d=0.35,volume=2.2,afade=t=out:st=0.05:d=0.3",
            "pop": "sine=f=900:d=0.09,afade=t=out:st=0.02:d=0.07"}
    out = {}
    for name, src in spec.items():
        f = d / f"{name}.wav"
        if not f.exists():
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", src, "-ar", "48000", "-ac", "2", str(f)],
                           capture_output=True, timeout=30, creationflags=0x08000000)
        if f.exists():
            out[name] = f
    return out


def pick(folder, kind, rnd):
    """A sound from YOUR folder whose name says what it is (whoosh*/hit*/pop*), else the studio's own."""
    if folder and Path(folder).is_dir():
        files = [f for f in Path(folder).iterdir() if f.suffix.lower() in AUDIO_EXT and kind in f.stem.lower()]
        if files:
            return rnd.choice(files)
    return builtin_sfx().get(kind)


def music_file(folder, rnd):
    if not folder or not Path(folder).is_dir():
        return None
    files = [f for f in Path(folder).iterdir() if f.suffix.lower() in AUDIO_EXT]
    return rnd.choice(files) if files else None


def voice_line(words):
    """A short funny line for a voice effect: 2-5 words right after laughter words, or None."""
    for i, w in enumerate(words):
        if re.search(r"\b(ha(ha)+|lol|lmao)\b", w["w"].lower()) and i + 1 < len(words):
            seg = []
            for x in words[i + 1:i + 6]:
                if seg and x["b"] - seg[0]["a"] > 2.0:
                    break
                seg.append(x)
            if len(seg) >= 2:
                return round(seg[0]["a"], 2), round(seg[-1]["b"], 2)
    return None


VOICE_AF = {"pitch_up": "asetrate=48000*1.25,aresample=48000,atempo=0.8", "pitch_down": "asetrate=48000*0.82,aresample=48000,atempo=1.22",
            "deep": "asetrate=48000*0.75,aresample=48000,atempo=1.333,lowpass=f=3500",
            "robot": "afftfilt=real='hypot(re,im)*sin(0)':imag='hypot(re,im)*cos(0)':win_size=512:overlap=0.75",
            "echo": "aecho=0.8:0.85:60|120:0.35|0.2"}


def plan(clip_path, words, info, dur, fx_override=None, seed=""):
    """Everything this clip gets. Returns dict: vf (before captions), inputs [extra audio files], afilter
    (filter_complex for audio or ''), labels (what was used), moments."""
    s = settings(fx_override)
    rnd = random.Random(f"{clip_path}{seed}")
    m = moments(words, info, dur)
    used, inputs, mix = [], [], []
    vf = video_filter(m, s)
    if vf:
        used += (["punch-in zoom"] if s["fx_punch"] and m["reactions"] else []) + (["shake"] if s["fx_shake"] and m["impacts"] else [])
    music = music_file(s["fx_music_dir"], rnd) if s["fx_music"] else None
    if music:
        inputs.append(("music", music)); used.append(f"music bed: {music.name}")
    if s["fx_sfx"]:
        for kind, times in (("whoosh", m["cuts"][:4]), ("hit", m["reactions"][:2] + m["impacts"][:2])):
            for t in times:
                f = pick(s["fx_sfx_dir"], kind, rnd)
                if f:
                    inputs.append((kind, f, t))
        if any(i[0] in ("whoosh", "hit") for i in inputs):
            used.append("sound effects (" + ", ".join(sorted({i[0] for i in inputs if i[0] != 'music'})) + ")")
    vline = voice_line(words) if s["fx_voice"] else None
    if vline:
        used.append(f"voice effect ({VOICES[s['fx_voice_kind']]}) {vline[0]}-{vline[1]} s")
    if not inputs and not vline:
        return {"vf": vf, "inputs": [], "afilter": "", "used": used, "moments": m, "settings": s}
    # audio graph: [0:a] (+ voice fx on one line) -> speech; music ducked under speech; sfx delayed; all mixed; -14 LUFS
    g = []
    if vline:
        a, b = vline
        g.append(f"[0:a]asplit=3[s0][s1][s2];[s0]atrim=0:{a},asetpts=PTS-STARTPTS[pa];"
                 f"[s1]atrim={a}:{b},asetpts=PTS-STARTPTS,{VOICE_AF[s['fx_voice_kind']]}[pb];"
                 f"[s2]atrim={b},asetpts=PTS-STARTPTS[pc];[pa][pb][pc]concat=n=3:v=0:a=1[speech]")
    else:
        g.append("[0:a]anull[speech]")
    names = ["speech"]
    k = 1
    for item in inputs:
        if item[0] == "music":
            g.append(f"[{k}:a]aloop=loop=-1:size=2e9,atrim=0:{dur:.2f},volume={s['fx_music_db']}dB[mraw]")
            g.append("[speech]asplit=2[speech][sc]")
            g.append("[mraw][sc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[music]")
            names.append("music")
        else:
            kind, f, t = item
            vol = {"whoosh": -10, "hit": -6, "pop": -12}[kind]
            g.append(f"[{k}:a]volume={vol}dB,adelay={int(t * 1000)}|{int(t * 1000)}[fx{k}]")
            names.append(f"fx{k}")
        k += 1
    g.append("".join(f"[{n}]" for n in names) + f"amix=inputs={len(names)}:duration=first:normalize=0,"
             "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")
    return {"vf": vf, "inputs": [i[1] for i in inputs], "afilter": ";".join(g), "used": used, "moments": m, "settings": s}


def denoise_af():
    """Only for the 16 kHz audio given to whisper: hum (high-pass), hiss (FFT denoise)."""
    return "highpass=f=80,lowpass=f=7600,afftdn=nr=12:nf=-30"
