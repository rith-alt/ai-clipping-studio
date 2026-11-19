"""Where the helper programs are. ClipStudio-Setup.bat puts portable copies in a "tools" folder next to the code
(<setup folder>\\tools, the code is <setup folder>\\app). Those are used FIRST; an older install keeps working with the
tools in %USERPROFILE%\\ClipStudio and on the Windows PATH.

Only the studio's own process (and the programs it starts) sees the extra folders: Windows PATH is never changed."""
import os
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent           # the code folder
HOME_TOOLS = Path(os.path.expandvars(r"%USERPROFILE%\ClipStudio"))


def tools_dir():
    """The setup's tools folder, or None for an older install."""
    for d in (BASE / "tools", BASE.parent / "tools"):
        if (d / "clipstudio-tools.txt").exists():
            return d
    return None


TOOLS = tools_dir()

# folders with programs, searched before the Windows PATH (only those that exist)
_BINS = ["ffmpeg/bin", "node", "streamlink/bin", "git/cmd", "python", "whisper/bin/Release", "."]


def setup_path():
    if not TOOLS:
        return []
    add = [str(TOOLS / b) for b in _BINS if (TOOLS / b).is_dir()]
    have = os.environ.get("PATH", "").split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(add + [p for p in have if p not in add])
    return add


def pick(*candidates):
    """First path that exists (setup tools first), else the last candidate (shown in messages)."""
    for c in candidates:
        if c and Path(c).exists():
            return Path(c)
    return Path(candidates[-1])


def whisper_dir():
    return pick(TOOLS / "whisper" if TOOLS else None, HOME_TOOLS / "whisper")


def yunet_model():
    name = "face_detection_yunet_2023mar.onnx"
    return pick(TOOLS / "models" / name if TOOLS else None, HOME_TOOLS / "models" / name)


def twitch_downloader():
    return pick(TOOLS / "TwitchDownloaderCLI.exe" if TOOLS else None, BASE / "TwitchDownloaderCLI.exe")


def ytdlp():
    return pick(TOOLS / "yt-dlp.exe" if TOOLS else None, HOME_TOOLS / "tools" / "yt-dlp.exe")


setup_path()
