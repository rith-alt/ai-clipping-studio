"""Make a clean copy of AI Clipping Studio to share (code only, none of your data).

usage:  .venv\\Scripts\\python.exe studio\\make_share.py [output folder]
Writes  AI-Clipping-Studio_<date>.zip  next to the studio folder (outside it) unless a folder is given.
Only files on the ALLOW list are copied; then every file is scanned for personal data. If the scan finds
anything, no zip is written and the findings are printed.
"""
import os
import re
import sys
import time
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

# what goes in (relative to BASE); everything else is left out
ALLOW_FILES = ["requirements.txt", "start_studio.bat", "setup_studio.bat", "THIRD_PARTY_NOTICES.md",
               "SETUP_FOR_FRIEND.md", "chat-clips-safe.mjs", "README.md", ".gitignore", "update.bat",
               "studio/requirements.txt"]
ALLOW_GLOBS = ["studio/*.py", "studio/static/*.html", "studio/static/*.js", "studio/static/*.css",
               "studio/fonts/*.ttf", "studio/fonts/licenses/*.txt", "studio/data/*.json",
               "studio/emoji/*.json", "studio/emoji/twemoji/*.png", "studio/emoji/noto/*.png", "studio/emoji/licenses/*.txt"]
NEVER = re.compile(r"(^|/)(studio_data|backup_[^/]*|clips|recordings|chats|live_chat|plans[^/]*|docs|\.venv|"
                   r"__pycache__)(/|$)|\.db$|secret\.key|\.log$|PROJECT_STATUS|captions_v1_backup|^chat\.json$", re.I)
TEXT = {".py", ".js", ".html", ".css", ".md", ".txt", ".bat", ".mjs", ".json", ".gitignore"}


def personal_patterns():
    pats = [(r"[A-Za-z0-9._%+-]+@(?!example\.)[A-Za-z0-9.-]+\.(com|net|org|in|io)\b", "an e-mail address"),
            (r"OneDrive[\\/]+Desktop", "a personal folder path"),
            (r"[A-Za-z]:\\\\?Users\\\\?(?!%|<|\{|you\b)[A-Za-z0-9_.-]{2,}", "a C:\\Users\\<name> path"),
            (r"scrypt:\d+:\d+:\d+\$", "a password hash"),
            (r"(client_secret|api_key|token)\s*[=:]\s*['\"][A-Za-z0-9]{16,}['\"]", "a secret key")]
    user = os.environ.get("USERNAME", "")
    if len(user) >= 3:
        pats.append((re.escape(user.split("_")[0]), "your Windows user name"))
    extra = BASE / "studio_data" / "share_blocklist.txt"     # optional: your own words to block (names, handles)
    if extra.exists():
        for w in extra.read_text(encoding="utf-8").split():
            pats.append((re.escape(w), "a word from share_blocklist.txt"))
    return [(re.compile(p, re.I), why) for p, why in pats]


def collect():
    files = set()
    for f in ALLOW_FILES:
        if (BASE / f).is_file():
            files.add(BASE / f)
    for g in ALLOW_GLOBS:
        files.update(p for p in BASE.glob(g) if p.is_file())
    return sorted(p for p in files if not NEVER.search(p.relative_to(BASE).as_posix()))


def scan(files):
    found = []
    pats = personal_patterns()
    for p in files:
        if p.suffix.lower() not in TEXT and p.name != ".gitignore":
            continue
        rel = p.relative_to(BASE).as_posix()
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            for rx, why in pats:
                if rx.search(line):
                    found.append(f"{rel}:{n}: {why}: {line.strip()[:100]}")
    return found


def main():
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else BASE.parent
    if out_dir.resolve() == BASE or BASE in out_dir.resolve().parents:
        sys.exit("Choose a folder outside the studio folder.")
    files = collect()
    problems = scan(files)
    if problems:
        print("NOT made: personal data found. Fix these first:")
        print("\n".join(problems))
        sys.exit(2)
    name = out_dir / f"AI-Clipping-Studio_{time.strftime('%Y%m%d-%H%M')}.zip"
    with zipfile.ZipFile(name, "x", zipfile.ZIP_DEFLATED) as z:
        for p in files:
            z.write(p, "AI-Clipping-Studio/" + p.relative_to(BASE).as_posix())
    print(f"Made {name} ({len(files)} files, {name.stat().st_size / 1e6:.1f} MB). Personal-data scan: clean.")


if __name__ == "__main__":
    main()
