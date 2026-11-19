# AI Clipping Studio: setup (Windows 10/11)

The studio runs only on your own PC. It never posts anything. It is free: no accounts, no API keys, no cloud AI.

## 1. Install these programs (free, official sources)
| Program | Where to get it | What for |
|---|---|---|
| Python 3.13 | https://www.python.org/downloads/ (tick **"Add python.exe to PATH"**) | runs the studio |
| FFmpeg (full build) | `winget install Gyan.FFmpeg` in a terminal, or https://www.gyan.dev/ffmpeg/builds/ | cutting, captions, loudness |
| Streamlink | https://streamlink.github.io/install.html (Windows installer) | live recording |
| Node.js LTS | https://nodejs.org/ | finding moments from chat |

Restart the PC (or at least log out and in) after installing, so Windows finds the new programs.

## 2. Downloads that go into folders (not installed)
Check each file's SHA-256 against the number shown on the official page (PowerShell: `Get-FileHash <file>`).

| File | Official source | Put it here |
|---|---|---|
| TwitchDownloaderCLI.exe (Windows x64 zip) | https://github.com/lay295/TwitchDownloader/releases | the studio folder (next to `start_studio.bat`) |
| whisper.cpp `whisper-bin-x64.zip` | https://github.com/ggml-org/whisper.cpp/releases | unzip to `%USERPROFILE%\ClipStudio\whisper\` so `bin\Release\whisper-cli.exe` exists |
| `ggml-base.en.bin` (148 MB, English) | https://huggingface.co/ggerganov/whisper.cpp/tree/main | `%USERPROFILE%\ClipStudio\whisper\models\` |
| optional `ggml-base.bin` / `ggml-small.bin` (148 / 488 MB, Hindi, Telugu and more + English translation) | same page | same folder |
| optional on a strong PC: `ggml-medium.bin` (1.5 GB) or `ggml-large-v3-turbo.bin` (1.6 GB) | same page | same folder |
| `face_detection_yunet_2023mar.onnx` (227 KB) | https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet | `%USERPROFILE%\ClipStudio\models\` |
| optional `yt-dlp.exe` (past YouTube videos, only with permission) | https://github.com/yt-dlp/yt-dlp/releases | `%USERPROFILE%\ClipStudio\tools\` |

Known checksums (SHA-256): ggml-base.en.bin `a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002`,
ggml-base.bin `60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe`,
ggml-small.bin `1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b`,
YuNet `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`.

## 3. First start
1. Unzip the studio somewhere **outside OneDrive** (for example `C:\ClipStudio-app`).
2. Double-click `setup_studio.bat` once (makes the `.venv` folder and installs the Python packages from pypi.org).
3. Double-click `start_studio.bat`. The black window lists anything still missing and exactly what to install.
   Settings -> **Tools check** shows the same list.
4. Choose **your own password**.
5. Streamers page -> **+ Add streamer**. Tick **Permission confirmed** only for streamers who really gave you
   permission, and write the proof in the note. Nothing is recorded or clipped without that tick.

## 4. Limits on a strong PC
The studio picks safe limits from your CPU, RAM and disk at first start. You can raise them in Settings
(live recordings at once, clip/caption jobs at once, speech model). "Unlimited" can overload a weak PC.

## 5. Updates (private GitHub copy)
Instead of the zip you can get the studio from the owner's PRIVATE GitHub repository, so updates are one click:
1. Install Git from https://git-scm.com/download/win (default options).
2. Accept the owner's GitHub invitation (you need a free GitHub account; the repo is private).
3. In a terminal: `git clone https://github.com/<owner>/<repo>.git C:\ClipStudio-app` (Git asks you to sign in to GitHub
   in the browser the first time), then do steps 3.2-3.5 above in that folder.
4. Later: updates install AUTOMATICALLY every time you start the studio (before it opens, so never while it records).
   While it runs it looks for a new version every 6 hours and says "New version ready" in Settings -> Updates; it
   installs at the next start. Turn this off with "Install updates automatically" in Settings -> Updates; then use
   `update.bat` or the "Check for updates" button, which ask before applying. Every update backs up your database,
   tests the new version on a COPY of your data, and rolls back if anything fails. No internet = it just starts.
   Your data folder (`%USERPROFILE%\ClipStudio\data`, clips in `%USERPROFILE%\ClipStudio\clips`) is never touched.
   Restart the studio after an update.

## Rules
- Only clip streamers/creators who gave you permission. YouTube's terms limit downloading without permission.
- Nothing is ever posted automatically. Every clip stays "Needs review" until you approve it and post it by hand.
- Your data (database, password, clips, recordings, chat files) stays in the studio's data folder on your PC.
