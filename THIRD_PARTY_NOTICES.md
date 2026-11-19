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

## Other programs the studio calls (installed separately, not bundled)
FFmpeg (LGPL/GPL, ffmpeg.org), Streamlink (BSD-2-Clause), Node.js (MIT), TwitchDownloaderCLI (MIT,
github.com/lay295/TwitchDownloader), Flask (BSD-3-Clause), psutil (BSD-3-Clause), pywebview (BSD-3-Clause).
