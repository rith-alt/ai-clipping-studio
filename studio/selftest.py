"""Self-test used by the updater before an update is kept: every module compiles, and the database migrations run
on a COPY of the data (your real data is not touched). Exit code 0 = OK.

usage: python studio/selftest.py <copy of the data folder>
"""
import os
import py_compile
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    for f in sorted(HERE.glob("*.py")):
        py_compile.compile(str(f), doraise=True)
    if len(sys.argv) > 1:
        os.environ["CLIPSTUDIO_DATA"] = sys.argv[1]
    os.environ["CLIPSTUDIO_PORT"] = os.environ.get("CLIPSTUDIO_PORT", "8799")
    sys.path.insert(0, str(HERE))
    import app  # noqa: F401  (runs the database creation/migrations on the copy)
    import store
    store.get_setting("pw_hash")
    import emoji                         # the bundled emoji pictures are there and readable (both styles)
    if [k for k, s in emoji.split("GG 🔥🇮🇳") if k == "e"] != ["e", "e"]:
        raise RuntimeError("emoji list (studio/emoji/emoji.json) missing or broken")
    for st in emoji.STYLES:
        if emoji.image("🔥", 32, st) is None or not (emoji.DIR / st / "1f525.png").exists():
            raise RuntimeError(f"emoji pictures for {st} are missing (studio/emoji/{st})")
    print("SELFTEST OK", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"SELFTEST FAILED: {type(e).__name__}: {e}")
        sys.exit(1)
    os._exit(0)
