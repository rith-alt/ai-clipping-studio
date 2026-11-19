"""One box for every source: paste a link or type a name, the studio says what it is and what it will do.

  Twitch name or channel link      -> streamer: live streams + past streams are clipped by themselves
  twitch.tv/videos/123              -> one Twitch past stream (VOD): find the moments where chat went wild
  YouTube @handle / channel link   -> creator (live streams recorded while live)
  youtube.com/@x/live, /live/ID     -> a YouTube live stream right now: record it, then clip
  watch?v=, youtu.be/, /shorts/     -> a YouTube video: an upload or a PAST live stream (asked from YouTube with
                                       yt-dlp when it is on this PC), clipped from sound + picture

The permission rule stays for everyone: nothing is downloaded or clipped until "Permission confirmed" is ticked."""
import json
import re
import subprocess

import store

TW_VOD = re.compile(r"^(?:https?://)?(?:www\.|m\.)?twitch\.tv/(?:[A-Za-z0-9_]+/)?videos?/(\d{6,12})/?(?:[?#].*)?$", re.I)
TW_CHAN = re.compile(r"^(?:https?://)?(?:www\.|m\.)?twitch\.tv/([A-Za-z0-9_]{3,25})/?(?:[?#].*)?$", re.I)
YT = r"(?:https?://)?(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)"
YT_CHANNEL_LIVE = re.compile(YT + r"/(@[A-Za-z0-9._-]{3,30}|channel/UC[A-Za-z0-9_-]{22})/live/?(?:[?#].*)?$", re.I)
YT_LIVE_ID = re.compile(YT + r"/live/([A-Za-z0-9_-]{11})(?:[?&#/].*)?$", re.I)
YT_VIDEO = re.compile(r"^(?:" + YT + r"/(?:watch\?(?:.*&)?v=|shorts/|embed/)|(?:https?://)?youtu\.be/)([A-Za-z0-9_-]{11})"
                      r"(?:[?&#/].*)?$", re.I)
NAME = re.compile(r"^@?[A-Za-z0-9_]{3,25}$")


def classify(text):
    """What the text is. Only the text is read; nothing is fetched."""
    t = (text or "").strip().strip('"').strip()
    if not t:
        raise store.Bad("Paste a link or type a streamer's name.")
    m = TW_VOD.match(t)
    if m:
        return {"type": "twitch_vod", "vod": m.group(1), "platform": "twitch",
                "what": "a Twitch past stream (VOD)", "does": "finds the moments where chat went wild and clips them"}
    m = TW_CHAN.match(t)
    if m and m.group(1).lower() not in store.RESERVED:
        return {"type": "twitch_channel", "name": m.group(1).lower(), "platform": "twitch",
                "what": f"the Twitch channel of {m.group(1)}",
                "does": "records their live streams and clips their past streams by itself"}
    m = YT_CHANNEL_LIVE.match(t)
    if m:
        key, src, _ = store.parse_youtube(re.sub(r"/live/?(?:[?#].*)?$", "", t))
        return {"type": "youtube_live", "name": key, "source": t, "platform": "youtube",
                "what": "a YouTube live stream", "does": "records it while it is live, then clips the best moments"}
    m = YT_LIVE_ID.match(t)
    if m:
        return {"type": "youtube_live", "video": m.group(1), "source": f"https://www.youtube.com/watch?v={m.group(1)}",
                "platform": "youtube", "what": "a YouTube live stream",
                "does": "records it while it is live, then clips the best moments"}
    m = YT_VIDEO.match(t)
    if m:
        return {"type": "youtube_video", "video": m.group(1), "source": f"https://www.youtube.com/watch?v={m.group(1)}",
                "platform": "youtube", "what": "a YouTube video", "does": "clips the best moments from sound and picture"}
    if re.search(r"youtube\.com|youtu\.be|^@", t, re.I):
        key, src, kind = store.parse_youtube(t)      # @handle, /@name, /channel/UC.., /c/.., /user/..
        return {"type": "youtube_channel", "name": key, "source": src, "platform": "youtube",
                "what": f"the YouTube channel {key}", "does": "records their live streams while they are live"}
    if re.search(r"twitch\.tv", t, re.I):
        raise store.Bad("That Twitch link is not a channel or a past stream (VOD). Copy the address of the channel "
                        "page (twitch.tv/name) or of a past broadcast (twitch.tv/videos/123...).")
    if NAME.match(t):
        n = t.lstrip("@").lower()
        if n in store.RESERVED:
            raise store.Bad("That is not a streamer name.")
        return {"type": "twitch_channel", "name": n, "platform": "twitch", "what": f"the Twitch streamer {n}",
                "does": "records their live streams and clips their past streams by itself"}
    raise store.Bad("I could not tell what that is. Paste a Twitch or YouTube link, or type a Twitch name.")


def youtube_status(url, ytdlp, timeout=25):
    """'live' / 'past_live' / 'upload' / 'upcoming' / '' (unknown). Asks YouTube with yt-dlp (no download)."""
    try:
        r = subprocess.run([str(ytdlp), "--skip-download", "--no-playlist", "--dump-json", "--no-warnings", url],
                           capture_output=True, text=True, timeout=timeout, creationflags=0x08000000)
        d = json.loads(r.stdout.splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else {}
    except Exception:
        return {}
    st = d.get("live_status") or ""
    return {"status": {"is_live": "live", "was_live": "past_live", "not_live": "upload", "post_live": "past_live",
                       "is_upcoming": "upcoming"}.get(st, ""),
            "channel": d.get("channel") or d.get("uploader") or "", "channel_url": d.get("channel_url") or "",
            "handle": d.get("uploader_id") or "", "title": d.get("title") or "", "duration": d.get("duration")}


def refine(info, ytdlp=None):
    """Optional look-up for YouTube video links (live / past live / upload + whose channel)."""
    if info["type"] == "youtube_video" and ytdlp and ytdlp.exists():
        y = youtube_status(info["source"], ytdlp)
        if y:
            info["yt"] = y
            if y["status"] == "live":
                info.update(type="youtube_live", what="a YouTube live stream",
                            does="records it while it is live, then clips the best moments")
            elif y["status"] == "past_live":
                info.update(what="a past YouTube live stream", does="clips the best moments from sound and picture")
            elif y["status"] == "upload":
                info.update(what="a YouTube upload", does="clips the best moments from sound and picture")
            h = y.get("handle") or ""
            if h.startswith("@"):
                info["name"] = h.lower()
            elif y.get("channel_url"):
                try:
                    info["name"] = store.parse_youtube(y["channel_url"])[0]
                except store.Bad:
                    pass
    return info


def match_streamer(info):
    """The streamer on your list this belongs to (or None)."""
    n = info.get("name")
    return store.streamer_by_name(n) if n else None
