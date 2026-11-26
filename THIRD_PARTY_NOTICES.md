# Third-party notices

AI Clipping Studio includes code and fonts from other projects. Their licences are below.

## OpenShorts (code)
- Source: https://github.com/mutonby/openshorts (commit 9c3768d4bc415717bb7dc17d21ccd9c8ee28f1e7, 18 Nov 2026)
- Used in: `studio/captions_v2.py` (adapted from `subtitles.py`: karaoke ASS generation, caption presets,
  one-line fitting by real font width, libass font-size measurement, dimmed-colour helper).
- Changes: rewritten for whisper.cpp word times, a 1080x1920 canvas, this studio's caption area and safe zone,
  per-channel styles, Windows/studio font lookup, cap-height size matching. No cloud or AI code was used.
- Not used: anything under `cloud/` (that folder has a separate commercial licence), Gemini/LLM code, accounts,
  billing, uploads, GPU code, Docker files.

```
MIT License

Copyright (c) 2024 OpenShorts

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Fonts (SIL Open Font License 1.1)
Stored in `studio/fonts/`, full licence texts in `studio/fonts/licenses/`. Copied unchanged from the OpenShorts
repository's `fonts/` folder. The licence was read from each font file's own name table.
- Anton Regular: Copyright 2020 The Anton Project Authors (https://github.com/googlefonts/AntonFont.git).
  The OpenShorts repo did not include Anton's licence file; `Anton-OFL.txt` was made from the standard
  OFL 1.1 text with Anton's own copyright line (the font itself states OFL 1.1).
- Montserrat ExtraBold: Copyright 2011/2024 The Montserrat Project Authors (https://github.com/JulietaUla/Montserrat)
- Archivo Black: Copyright 2017 The Archivo Black Project Authors (https://github.com/Omnibus-Type/ArchivoBlack)

## Pillow (Python library, installed into .venv, not copied)
- https://python-pillow.org, version 13.0.0, MIT-CMU licence. Used only to measure text width for captions.

## Windows fonts
Arial, Arial Black, Impact, Georgia, Segoe UI Black, Bahnschrift, Trebuchet MS, Verdana and Yu Gothic are read from
`C:\Windows\Fonts` on this PC. They are not copied or redistributed.

## OpenCV and numpy (Python libraries, installed into .venv, not copied)
- opencv-python-headless 5.1.0.95 (Apache License 2.0), numpy 2.5.5 (BSD-3-Clause). Used for automatic facecam detection.

## YuNet face detection model (downloaded on first setup, not bundled)
- face_detection_yunet_2023mar.onnx from the OpenCV model zoo (github.com/opencv/opencv_zoo,
  models/face_detection_yunet), MIT License, Copyright (c) 2020 Shiqi Yu. 232,589 bytes,
  SHA-256 8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4 (matches the checksum published in the repo).
  Stored in %USERPROFILE%\ClipStudio\models\ with its licence text (YUNET_LICENSE.txt).

## Noto Sans fonts for Indian scripts and Urdu (SIL Open Font License 1.1)
Stored in `studio/fonts/` (copied unchanged), licence text `studio/fonts/licenses/NotoSans-Indic-OFL.txt`.
Copyright 2022 The Noto Project Authors (https://github.com/notofonts). Downloaded 2026-11-18 from
github.com/notofonts/notofonts.github.io (`fonts/<family>/hinted/ttf/`), git checksum checked per file:
NotoSansDevanagari-Bold, NotoSansTelugu-Bold, NotoSansTamil-Bold, NotoSansKannada-Bold, NotoSansMalayalam-Bold,
NotoSansBengali-Bold, NotoSansGujarati-Bold, NotoSansGurmukhi-Bold, NotoNaskhArabic-Bold.

## whisper.cpp and speech models (downloaded on setup, not bundled)
- whisper.cpp (MIT License, github.com/ggml-org/whisper.cpp), stored in %USERPROFILE%\ClipStudio\whisper\.
- Models from huggingface.co/ggerganov/whisper.cpp (OpenAI Whisper weights, MIT License), SHA-256 checked:
  ggml-base.en.bin a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002, ggml-base.bin 60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe,
  ggml-small.bin 1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b.

## yt-dlp (downloaded on setup, not bundled)
- yt-dlp.exe 2026.10.26 from github.com/yt-dlp/yt-dlp/releases, The Unlicense (public domain), SHA-256
  f5389d3698ecde4ef06f4e6b1ce0294fe9ac1396228c8990b8d3416d6d177a7d. Stored in %USERPROFILE%\ClipStudio\tools\.
  Used only for YouTube videos the user has permission to clip.

## Interface fonts: Inter and Playfair Display (SIL Open Font License 1.1, bundled, no internet needed)
Stored in `studio/static/fonts/` with their licence texts (`Inter-OFL.txt`, `PlayfairDisplay-OFL.txt`). Copied unchanged
on 2026-11-19 from the official Google Fonts repository (github.com/google/fonts, commit 0b58fb37), files
`ofl/inter/Inter[opsz,wght].ttf` and `ofl/playfairdisplay/PlayfairDisplay[wght].ttf`.
- Inter (variable): Copyright 2020 The Inter Project Authors (https://github.com/rsms/inter).
  SHA-256 29160a80ff49ddcab2c97711247e08b1fab27a484a329ce8b813d820dc559031
- Playfair Display (variable): Copyright 2017 The Playfair Display Project Authors
  (https://github.com/clauseggers/Playfair-Display), Reserved Font Name "Playfair Display" (used unmodified).
  SHA-256 c40f2293766a503bc70cce9e512ef844a4ccb7cbcde792fe2ea31d191917d8d6

## QR code script (MIT, bundled)
`studio/static/vendor/qrcode.js` = qrcode-generator 1.4.4 by Kazuhiko Arase (MIT License, copyright notice kept in the
file), downloaded unchanged from https://cdn.jsdelivr.net/npm/qrcode-generator@1.4.4/qrcode.js,
SHA-256 18ae399f81182bc9de916e9c77b195df20cc58d6f2d55a62b085a299f1bf1780. Draws the phone-address QR code.

## Sound effects
No third-party sounds are shipped. The built-in whoosh / hit / pop are generated by the studio itself with ffmpeg
(noise and sine tones, `studio/viralfx.py`) into the data folder on first use. Music beds and other sound effects
come only from the user's OWN folder (Settings > Clip style); nothing is downloaded.

## Tools downloaded by ClipStudio-Setup.bat (not bundled, not in the Git repository)
The setup downloads each file from its official source, checks the SHA-256 below (the publisher's own checksum where
one is published) and unpacks it into `<setup folder>\tools\`. Nothing is installed into Windows. Each tool keeps its
own licence files inside its folder.

| Tool (version) | Licence | Official source | SHA-256 of the download |
|---|---|---|---|
| MinGit 2.56.1 64-bit (Git for Windows, incl. Git Credential Manager) | GPL-2.0 (Git); MIT (Git Credential Manager) | https://github.com/git-for-windows/git/releases/tag/v2.56.1.windows.1 | `4a92850b6e917da4fd010669b614b55dccf5b0ec333a534cc4be4700dfefdafd` (GitHub release digest) |
| Python 3.13.17 (official "python" package on nuget.org, published by the Python core team) | PSF License 2.0 | https://www.nuget.org/packages/python/3.13.17 | `dce409744b088f94c6e37ba41f8100c384c27e029e843237364c602d30d475e5` (NuGet publishes SHA-512; checked equal) |
| FFmpeg 9.0.2 full build (gyan.dev, linked from ffmpeg.org) | GPL-3.0 (this build includes GPL libraries such as x264) | https://github.com/GyanD/codexffmpeg/releases/tag/9.0.2 | `759d0a9831c436a0eb331ad36f236c06cb04aaa0005da46571f0e9d3d9206f6b` (GitHub release digest) |
| Streamlink 8.6.3-1 portable (py315-x86_64) | BSD-2-Clause (Streamlink); bundled Python and packages keep their own licences | https://github.com/streamlink/windows-builds/releases/tag/8.6.3-1 | `3b1f1470d4b135080a8107ca2917379ca3ff5acadbcdc215568b79eea1450497` (GitHub release digest) |
| Node.js 26.13.1 LTS (win-x64 zip) | MIT (plus bundled licences, see LICENSE in the folder) | https://nodejs.org/dist/v26.13.1/ | `e2edda75bfb089654705cf65a13b58933bfd5f57148e8ebda916f58a2474f1f7` (nodejs.org SHASUMS256.txt) |
| TwitchDownloaderCLI 1.56.5 (Windows x64) | MIT | https://github.com/lay295/TwitchDownloader/releases/tag/1.56.5 | `8b1b0695f2b1b6bf0d2535fab4b84032951cded8cf4078dfdf4d58e391c813a0` (GitHub release digest) |
| whisper.cpp 1.9.5 (build b5454, whisper-bin-x64.zip) | MIT | https://github.com/ggml-org/whisper.cpp/releases/tag/b5454 | `6ba69e3482d7826214f90a6a9c84ca07782aec1e1d0c6a7c30c994fd5d816ccb` (GitHub release digest) |
| ggml-base.en.bin speech model (OpenAI Whisper weights converted by whisper.cpp) | MIT | https://huggingface.co/ggerganov/whisper.cpp | `a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002` (Hugging Face LFS checksum) |
| YuNet face_detection_yunet_2023mar.onnx (OpenCV model zoo) | MIT, Copyright (c) 2020 Shiqi Yu | https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` (Git LFS checksum in the repo) |

Python packages installed into `.venv` from pypi.org by the setup: Flask (BSD-3-Clause), psutil (BSD-3-Clause),
pywebview (BSD-3-Clause), Pillow (MIT-CMU), numpy (BSD-3-Clause), opencv-python-headless (Apache-2.0) and their
dependencies (Werkzeug, Jinja2, MarkupSafe, itsdangerous, click, blinker: BSD-3-Clause; bottle: MIT; pythonnet,
clr-loader: MIT; cffi: MIT; pycparser: BSD-3-Clause; proxy_tools: MIT; typing_extensions: PSF-2.0).

Older installs that set up the tools by hand use the same programs from %USERPROFILE%\ClipStudio\ and the Windows PATH.

## Emoji pictures (bundled in `studio/emoji/`, added 2026-11-21)
Emoji in the hook, the captions and your own text are drawn as pictures (ffmpeg/libass cannot draw colour emoji).
Full licence texts are in `studio/emoji/licenses/`. Apple's emoji images are NOT used.
- **Twemoji** (default style): graphics Copyright 2014-2021 Twitter, Inc. and other contributors; 2022-present
  Jason Sofonia & Justine De Caires and contributors (https://github.com/jdecked/twemoji, tag v17.0.3).
  Graphics licensed under **CC-BY 4.0** (https://creativecommons.org/licenses/by/4.0/); code under MIT.
  Changes: the official SVG files were drawn as 160 x 160 PNG pictures (`studio/emoji/twemoji/<code points>.png`,
  file names without U+FE0F). Nothing else was changed. The emoji picker shows this credit too.
- **Noto Color Emoji**: Copyright 2013 Google LLC (https://github.com/googlefonts/noto-emoji, `2D/png/128`), licensed
  under the **SIL Open Font License 1.1** (the repository's LICENSE). Changes: 136 x 128 pictures centred on a
  128 x 128 square, file names without U+FE0F. Flags come from the same repository's `third_party/region-flags`
  (public domain or exempt from copyright, see `region-flags-LICENSE.txt`), shrunk to fit 128 x 128.
- **Unicode emoji list**: `emoji-test.txt` version 18.0, © 2026 Unicode, Inc., Unicode License v3
  (https://www.unicode.org/license.txt). Used only to make `studio/emoji/emoji.json` (names, groups, sequences).

## Design prototype fonts (Rith Ka Clipper, Prompt 2; SIL Open Font License 1.1; NOT shipped in the app yet)
Downloaded 2026-11-26 with the owner's OK from the official Google Fonts repository (raw.githubusercontent.com/google/fonts,
branch main, `ofl/<family>/`), unchanged variable TTFs, stored in `docs/remodel/fonts/` with each licence text
(`<Family>-OFL.txt`) and `SHA256SUMS.txt`. Used only by the local design prototypes in `docs/remodel/prototypes/`.
If a direction is chosen, its fonts will be subset/converted to WOFF2 (allowed by OFL 1.1; Reserved Font Names checked
then) and recorded again where they ship.
- Fraunces: Copyright 2018 The Fraunces Project Authors (https://github.com/undercasetype/Fraunces).
- Geist and Geist Mono: Copyright 2024 The Geist Project Authors (https://github.com/vercel/geist-font.git).
- Bricolage Grotesque: Copyright 2022 The Bricolage Grotesque Project Authors (https://github.com/ateliertriay/bricolage).
- Space Grotesk: Copyright 2020 The Space Grotesk Project Authors (https://github.com/floriankarsten/space-grotesk).
- JetBrains Mono: Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono).
- Unbounded: Copyright 2022 The Unbounded Project Authors (https://github.com/googlefonts/unbounded).
- Manrope: Copyright 2018 The Manrope Project Authors (https://github.com/googlefonts/manrope).
Prototype icons are simple line drawings made for this project (no icon library copied).

## instagram-agent-skill (MIT, data bundled + ideas adapted; added 2026-11-26)
Source: https://github.com/Jakeschincariol/instagram-agent-skill (zip supplied by the owner, audited: local text tools,
no network). Copyright (c) 2026 Jake Schincariol. MIT License (full text: `studio/data/instagram_agent_skill/LICENSE`).
- Bundled unchanged: `studio/data/instagram_agent_skill/slop.json` (slop/cringe word list, invisible + typographic tables,
  AI sentence-shape patterns).
- Our own code adapted from its ideas and check logic: `studio/textcheck.py` (humanizer passes, "sounds human" panel,
  caption lint, hook score). Changes for clip posts are listed at the top of that file.
