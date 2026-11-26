"""Instagram upload check WITHOUT posting (2026-11-26). Only run when the owner says OK.

  .venv\\Scripts\\python.exe studio\\igcheck.py <clip id> [account id]

Makes the clean upload copy, creates an Instagram container, sends the file and waits for Meta to process it, then
STOPS: media_publish is never called, so nothing appears on Instagram (the unused container expires after 24 h).
Prints Meta's full answer for the step that failed (the key is blanked). Uses the studio's data folder
(CLIPSTUDIO_DATA if set). Light: one file copy (no re-encode) + one upload."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import approved  # noqa: E402
import social  # noqa: E402
import store  # noqa: E402


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    c = store.clip(int(sys.argv[1]))
    if not c:
        print("No clip with that id.")
        return 2
    accs = [a for a in social.accounts() if a["platform"] == "instagram"]
    if len(sys.argv) > 2:
        accs = [a for a in accs if a["id"] == int(sys.argv[2])]
    if not accs:
        print("No Instagram account connected.")
        return 2
    acc = social.account(accs[0]["id"])
    file, _ = approved.upload_file(store.family_root(c) or c)
    print(f"Account {acc['name']}, file {file}")
    try:
        r = social.CONNECTORS["instagram"].upload(acc, file, {"title": "", "caption": "upload check"}, dry_run=True)
    except social.Fail as e:
        print("FAILED:", e)
        return 1
    print(f"UPLOAD OK (not published): container {r['container']}, status {r['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
