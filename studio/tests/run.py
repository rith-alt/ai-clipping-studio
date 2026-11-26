"""Regression tests for Rith Ka Clipper (started 2026-11-26 with the Prompt 1 known bugs).

usage:  .venv\\Scripts\\python.exe studio\\tests\\run.py <SCRATCH copy of the data folder>   [name filter]

Never point this at the real studio_data folder: the runner refuses it. Tests run in this process against the copy
(CLIPSTUDIO_DATA) and never start the Worker, never render, never touch clip files. Exit code 0 = all passed.
"""
import importlib
import os
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
STUDIO = HERE.parent
REAL_DATA = (STUDIO.parent / "studio_data").resolve()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    data = Path(sys.argv[1]).resolve()
    if data == REAL_DATA or REAL_DATA in data.parents:
        print("REFUSED: that is the real data folder. Make a copy first (studio_data\\make_testdb.py).")
        return 2
    os.environ["CLIPSTUDIO_DATA"] = str(data)
    os.environ.setdefault("CLIPSTUDIO_PORT", "8799")
    sys.path.insert(0, str(STUDIO))
    sys.path.insert(0, str(HERE))
    import toolpaths
    toolpaths.setup_path()
    flt = sys.argv[2] if len(sys.argv) > 2 else ""
    passed = failed = 0
    for f in sorted(HERE.glob("test_*.py")):
        mod = importlib.import_module(f.stem)
        for name in sorted(n for n in dir(mod) if n.startswith("test_")):
            full = f"{f.stem}.{name}"
            if flt and flt not in full:
                continue
            try:
                note = getattr(mod, name)()
                passed += 1
                print(f"PASS {full}" + (f"  ({note})" if note else ""))
            except Exception as e:
                failed += 1
                print(f"FAIL {full}: {type(e).__name__}: {e}")
                traceback.print_exc(limit=3)
    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 and passed else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
