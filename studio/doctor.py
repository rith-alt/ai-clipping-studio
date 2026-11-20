"""Tools check: finds missing programs, packages and models and says exactly what to install.

Shown on Settings -> "Tools check" and printed in the console window at start. Read-only: it never installs anything.
"""
import importlib.util
import os
import shutil
import sys
from pathlib import Path

import store

HOME_TOOLS = Path(os.path.expandvars(r"%USERPROFILE%\ClipStudio"))


def _pkg(mod):
    try:
        return importlib.util.find_spec(mod) is not None
    except Exception:
        return False


def toolpaths_on():
    import toolpaths
    return toolpaths.TOOLS is not None


def check():
    """List of {name, ok, required, what_for, how}. 'required' False = only some features need it."""
    import captions
    import facecam_auto
    out = []

    def add(name, ok, required, what_for, how):
        if toolpaths_on() and name != "Studio tools folder":
            how = "Run ClipStudio-Setup.bat again: it adds what is missing. (By hand: " + how + ")"
        out.append({"name": name, "ok": bool(ok), "required": required, "what_for": what_for, "how": how})

    import toolpaths
    add("Studio tools folder", toolpaths.TOOLS, False, "portable tools made by ClipStudio-Setup.bat",
        "Not used on this PC (older install: tools are found on the Windows PATH and in %USERPROFILE%\\ClipStudio).")
    v = sys.version_info
    add(f"Python {v.major}.{v.minor}", v >= (3, 11), True, "runs the studio",
        "Install Python 3.13 from https://www.python.org/downloads/ (tick 'Add python.exe to PATH').")
    pip = r"Open the studio folder and run: .venv\Scripts\python.exe -m pip install -r requirements.txt"
    for mod, label, req, why in (("flask", "Flask", True, "the app's web pages"),
                                 ("psutil", "psutil", True, "RAM/CPU checks"),
                                 ("webview", "pywebview", False, "the desktop window (else the browser opens)"),
                                 ("PIL", "Pillow", True, "captions v2, thumbnails"),
                                 ("cv2", "opencv-python-headless", False, "auto facecam, layout detection"),
                                 ("numpy", "numpy", False, "auto facecam, layout detection")):
        add(label, _pkg(mod), req, why, pip)
    add("FFmpeg (ffmpeg + ffprobe)", shutil.which("ffmpeg") and shutil.which("ffprobe"), True,
        "cutting, layouts, captions, loudness",
        "Install the 'full' build: winget install Gyan.FFmpeg  (or https://www.gyan.dev/ffmpeg/builds/), then restart.")
    add("Streamlink", shutil.which("streamlink"), False, "live recording (Twitch, YouTube lives)",
        "Install from https://streamlink.github.io/install.html (Windows installer), then restart.")
    add("Node.js", shutil.which("node"), True, "finding moments from chat (chat-clips-safe.mjs)",
        "Install the LTS version from https://nodejs.org/")
    add("TwitchDownloaderCLI.exe", store.TDL.exists(), False, "Twitch VOD chat + VOD clips",
        f"Download TwitchDownloaderCLI (Windows x64) from https://github.com/lay295/TwitchDownloader/releases "
        f"and put TwitchDownloaderCLI.exe here: {store.TDL.parent}")
    add("whisper.cpp (whisper-cli.exe)", captions.CLI.exists(), False, "automatic captions",
        f"Download whisper-bin-x64.zip from https://github.com/ggml-org/whisper.cpp/releases and unzip it so this "
        f"file exists: {captions.CLI}")
    for key in captions.MODEL_FILES:
        path = captions.model_path(key)
        if key in ("medium", "large-v3-turbo") and not path.exists():
            continue                                   # optional, strong PCs only: not listed as missing
        add(f"Speech model {path.name}", path.exists(), False,
            "English captions" if key == "base.en" else f"Hindi/Telugu/other languages + English translation ({key})",
            f"Download {path.name} from https://huggingface.co/ggerganov/whisper.cpp/tree/main into {path.parent} "
            f"(check the SHA-256 shown on that page).")
    add("YuNet face model", facecam_auto.MODEL.exists(), False, "auto facecam",
        "Download face_detection_yunet_2023mar.onnx from https://github.com/opencv/opencv_zoo/tree/main/models/"
        f"face_detection_yunet into {facecam_auto.MODEL.parent}")
    fonts = store.BASE / "studio" / "fonts"
    add("Caption fonts", any(fonts.glob("*.ttf")), False, "captions v2 look", f"The fonts come with the app in {fonts}.")
    try:
        import sources
        add("yt-dlp.exe", sources.YTDLP.exists(), False, "past YouTube videos (only with permission)",
            f"Download yt-dlp.exe from https://github.com/yt-dlp/yt-dlp/releases into {sources.YTDLP.parent}")
    except ImportError:
        pass
    return out


def summary():
    items = check()
    missing = [i for i in items if not i["ok"]]
    import loadgate
    return {"items": items, "missing_required": [i["name"] for i in missing if i["required"]],
            "missing_optional": [i["name"] for i in missing if not i["required"]], "pc": loadgate.pc_check()}


def print_report():
    try:
        s = summary()
    except Exception as e:
        print(f"Tools check failed: {e}")
        return
    print(f"  PC check: {s['pc']['text']}")
    for i in s["items"]:
        if not i["ok"]:
            tag = "MISSING (needed)" if i["required"] else "missing (optional)"
            print(f"  {tag}: {i['name']} - for {i['what_for']}.\n      {i['how']}")
