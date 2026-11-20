# AI Clipping Studio

A local, free clipping studio for Twitch streamers and YouTube creators who gave you permission. It records streams,
finds moments (chat spikes, or sound and picture when there is no chat), cuts vertical 9:16 clips with smart length,
hooks, captions (also Hindi/Telugu and English translation), layouts per streamer, post packs and a review queue.
Nothing is ever posted automatically: every clip stays "Needs review" until you approve it and post it by hand.

- PC: Windows 10/11 with at least **8 GB memory** (8 GB works, clips a bit slower; 16 GB is smoother). Quality is
  never lowered on a smaller PC: clip tasks wait for room, small tasks first, and after 20 minutes a task runs slowly
  and safely (recordings always first).
- Setup: download `ClipStudio-Setup.bat`, double-click it, then use the desktop icon (details in `SETUP_FOR_FRIEND.md`).
  Settings -> Advanced -> Tools check lists anything missing.
- Updates: `update.bat` (or Settings -> Updates). Publishing a new version (owner only): `publish.bat`.
- Your data (database, password, streamer list, clips, recordings, chat files) stays in your data folder on your PC
  (`%USERPROFILE%\ClipStudio\data`, `...\clips` and `...\recordings` on a new install, outside OneDrive) and is
  never part of the code or an update.

## Permission and YouTube
Only clip streamers/creators who gave you permission, and keep the proof in their note (Streamers page).
YouTube's terms limit downloading videos without permission. The studio never gets around blocks, logins, age checks
or DRM. If a YouTube download is blocked, ask the creator for the video file and use "Video file" instead.
YouTube chat is not read (it would need the official YouTube Data API with your own key).

## Licences
See `THIRD_PARTY_NOTICES.md` (OpenShorts MIT code, OFL fonts incl. Noto Sans, and the tools the studio calls).
