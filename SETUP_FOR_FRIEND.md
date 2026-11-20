# AI Clipping Studio: setup (Windows 10/11)

1. Download **ClipStudio-Setup.bat** from GitHub.
2. Double-click it.
3. Use the **Clipping Studio** icon on your desktop.

That is all. You do not install or download anything else by hand.

## What your PC needs
- Windows 10 or 11, at least **8 GB memory (RAM)**. 8 GB works; clips are made a bit slower. 16 GB is smoother.
  The setup and Settings -> Advanced -> Tools check show a PC check in plain words.
- About 3 GB free disk for the tools, plus room for recordings (about 3.6 GB per hour of 1080p60).
- On 8 GB the studio never lowers quality (same 1080p, same caption model, same look). When memory is low, each clip
  task waits until there is room for it; small tasks run first. A task that waited 20 minutes is made slowly and
  safely in the background, and recordings always come first. The Home page says e.g.
  "Low memory: making clips slowly (3 left)".

## What the setup does
- Asks for a folder (press Enter for `C:\ClipStudio-app`). Choose a folder **outside OneDrive**.
- Downloads portable copies of the tools the studio needs, only from their official sources, and checks every
  file's SHA-256 fingerprint: Git, Python 3.13, FFmpeg, Streamlink, Node.js, TwitchDownloaderCLI, whisper.cpp with
  the English caption model, and the YuNet face model (about 650 MB in total). They all stay inside that one folder.
- Gets the studio from GitHub. The repository is private: accept the owner's GitHub invitation first (free GitHub
  account). When a GitHub sign-in window or browser page opens, sign in with that account.
- Installs the studio's Python packages from pypi.org and puts the **Clipping Studio** icon on your desktop.
- Nothing is installed into Windows, no admin rights are needed, and the Windows PATH and settings are not changed.
- Something went wrong (internet dropped, PC turned off)? Double-click `ClipStudio-Setup.bat` again: it skips what
  is already there and continues where it stopped. Every message says what to do.

## First start
1. Choose **your own password**.
2. The welcome guide helps you add your first streamer. Tick **Permission confirmed** only for streamers who really
   gave you permission, and write the proof in the note. Nothing is recorded or clipped without that tick.
3. Settings -> Advanced -> **Tools check** shows that every tool was found.

## Optional extras
- Hindi, Telugu and other languages: Settings -> Captions explains the bigger speech models
  (`ggml-base.bin` / `ggml-small.bin`, from https://huggingface.co/ggerganov/whisper.cpp/tree/main into
  `<setup folder>\tools\whisper\models\`). SHA-256: ggml-base.bin `60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe`,
  ggml-small.bin `1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b`.
- Past YouTube videos (only with permission): `yt-dlp.exe` from https://github.com/yt-dlp/yt-dlp/releases into
  `<setup folder>\tools\`.

## Use it from your phone (optional)
Settings > General > "Use from your phone". Both switches are OFF until you turn them on; the PC still does the work.
- Same Wi-Fi: tick "Use from my phone (same Wi-Fi)", scan the QR code with the phone, log in with your password,
  then browser menu > "Add to Home Screen" for a Clipping Studio icon. If the phone cannot open it, on the PC allow
  python on PRIVATE networks when Windows asks (Settings shows exactly where).
- From anywhere (free Tailscale): install Tailscale on the PC (tailscale.com/download) and the Tailscale app on the
  phone, sign in with the same account on both, tick "Use from anywhere with Tailscale", open the 100.x address.

## Updates
Updates install automatically every time you start the studio (before it opens, so never while it records). Turn
this off in Settings -> Updates. Every update backs up your database, tests the new version on a copy of your data,
and rolls back if anything fails. Your data folder (`%USERPROFILE%\ClipStudio\data`, clips in
`%USERPROFILE%\ClipStudio\clips`, recordings in `%USERPROFILE%\ClipStudio\recordings`, all outside OneDrive) is
never touched.

## Limits on a strong PC
The studio picks safe limits from your CPU, RAM and disk at first start. You can raise them in Settings.

## Rules
- Only clip streamers/creators who gave you permission. YouTube's terms limit downloading without permission.
- Nothing is posted automatically. Every clip stays "Needs review" until you approve it and post it.
- Your data (database, password, clips, recordings, chat files) stays on your PC.

## Older manual setup (only if you cannot use the setup file)
Install Python 3.13, FFmpeg (full build), Streamlink and Node.js LTS yourself, put the other files from the table in
`THIRD_PARTY_NOTICES.md` in `%USERPROFILE%\ClipStudio\...`, then run `setup_studio.bat` and `start_studio.bat`.
