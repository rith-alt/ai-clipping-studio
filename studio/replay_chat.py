"""Replay a saved Twitch chat file through the Live mode detector (for testing without a live spike).

Usage:  .venv\\Scripts\\python.exe studio\\replay_chat.py <chat.json> [--threshold 2.0] [--min 6] [--gap 90] [--save]
Defaults are your current Live settings. Uses exactly the same Detector and make_hooks as Live mode,
with each message's real time in the stream instead of the clock.
--save  stores the events as a search result (needs a VOD chat saved by the studio, studio_data\\chats\\<VOD>.json,
        and a streamer with Permission confirmed). It then shows on "Clip a VOD", where each event can be cut
        from the real VOD with the normal "Cut clip" button.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jobs    # noqa: E402
import live    # noqa: E402
import store   # noqa: E402


def comments(path):
    text = Path(path).read_text("utf-8")
    head = text[:8192]
    game = ""
    try:
        i = head.index('"game":"')
        game = json.loads(head[i + 7:head.index('"', i + 8) + 1])
    except ValueError:
        pass
    start = text.index('"comments":[') + len('"comments":[')
    dec = json.JSONDecoder()
    pos = start
    yield {"game": game}
    while True:
        while text[pos] in " \r\n\t,":
            pos += 1
        if text[pos] == "]":
            return
        obj, pos = dec.raw_decode(text, pos)
        msg = obj.get("message") or {}
        emotes = [f.get("text", "") for f in msg.get("fragments") or [] if f.get("emoticon")]
        yield {"t": obj.get("content_offset_seconds", 0), "user": (obj.get("commenter") or {}).get("name", ""),
               "text": msg.get("body") or "", "emotes": emotes}


def main():
    ls = store.live_settings()
    ap = argparse.ArgumentParser()
    ap.add_argument("chat")
    ap.add_argument("--threshold", type=float, default=ls["live_threshold"])
    ap.add_argument("--min", type=int, default=ls["live_min_msgs"])
    ap.add_argument("--gap", type=int, default=ls["live_gap"])
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args()
    cfg = {"live_threshold": a.threshold, "live_min_msgs": a.min, "live_gap": a.gap}
    events = []
    it = comments(a.chat)
    game = next(it)["game"]
    det = live.Detector("replay", lambda: cfg, on_event=None, log=False)
    det.on_event = events.append
    det._log = lambda s: None                # don't write replay buckets into the live chat logs
    n = last_t = 0
    for c in it:
        det.add(c["t"], c["user"], c["text"], c["emotes"])
        n += 1
        last_t = c["t"]
    det.tick(last_t + 30)
    print(f"Replayed {n} real chat messages, {jobs.hms(last_t)} of stream, game '{game}'.")
    print(f"Settings: threshold {a.threshold}x, min {a.min} msgs, gap {a.gap}s. Events: {len(events)}")
    for e in events:
        hooks = live.make_hooks(e, game)
        e["hooks"] = hooks
        print(f"\n{jobs.hms(e['t'])}  {e['reason']}  chatters={e['users']}")
        print("  top words:", ", ".join(f"{w}({c})" for w, c in e["top"][:6]))
        for k, h in enumerate(hooks):
            print(f"  hook {k + 1}: {h['text']:<32}  because {h['why']}")
    if a.save:
        save(a, events, game, ls)


def save(a, events, game, ls):
    chat = Path(a.chat).resolve()
    vod = chat.stem
    head = jobs.read_chat_head(chat)
    name = head.get("login", "")
    if not vod.isdigit() or not name:
        sys.exit("--save needs a VOD chat saved by the studio (studio_data\\chats\\<VOD number>.json).")
    if not store.has_permission(name):
        sys.exit(f"--save: permission for {name} is not confirmed, so nothing was saved.")
    before, after = ls["live_before"], ls["live_after"]
    moments = [{"t": e["t"], "msgs": e["msgs"], "score": e["x"], "start": max(0, e["t"] - before),
                "end": e["t"] + after, "why": e["reason"],
                "hook": (e["hooks"][0]["text"] if e["hooks"] else "")} for e in events]
    root = store.clips_dir()
    folder = root / f"{name}_{vod}_{jobs.stamp()}_replay"
    folder.mkdir(parents=True)
    settings = {**store.clip_defaults(), "before": before, "after": after, "gap": a.gap}
    sid = store.add_session(streamer=name, vod=vod, folder=str(folder), root=str(root), chat=str(chat),
                            title=(head.get("title") or "") + " [chat replay test]",
                            info={**head, "messages": None, "length": None,
                                  "replay": {"threshold": a.threshold, "min": a.min, "gap": a.gap, "game": game}},
                            moments=moments, settings=settings)
    print(f"\nSaved {len(moments)} events as search result #{sid} for {name} VOD {vod}. "
          "Open 'Clip a VOD' to cut them.")


if __name__ == "__main__":
    main()
