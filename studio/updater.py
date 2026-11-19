"""Publish and update AI Clipping Studio through a PRIVATE Git repository (GitHub). Code only: data is never tracked.

  publish  (you)     scan every tracked file for personal data -> commit -> push. Any finding = nothing is pushed.
  check    (friend)  git fetch -> how many new versions, their notes, and whether new packages are needed.
  apply    (friend)  backup of the database -> pull -> self-test (compile + migrations on a COPY of the data)
                     -> if anything fails: back to the old version (code) and the data is untouched.
                     The real database migrates at the next start (it was backed up first).
Command line: python studio/updater.py publish "what changed" | check | apply [--yes]
"""
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def git(*args, check=True, timeout=120):
    r = subprocess.run(["git", "-C", str(BASE), *args], capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    if check and r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-400:] or f"git {' '.join(args)} failed")
    return r.stdout.strip()


def status():
    if not shutil.which("git"):
        return {"ok": False, "why": "Git is not installed (https://git-scm.com/download/win)."}
    if not (BASE / ".git").exists():
        return {"ok": False, "why": "This folder is not a Git copy yet. See SETUP_FOR_FRIEND.md (Updates)."}
    try:
        remote = git("remote", "get-url", "origin", check=False)
        head = git("rev-parse", "--short", "HEAD", check=False)
        branch = git("rev-parse", "--abbrev-ref", "HEAD", check=False)
    except Exception as e:
        return {"ok": False, "why": str(e)}
    return {"ok": True, "remote": remote or None, "head": head or None, "branch": branch or "main"}


def data_dir():
    sys.path.insert(0, str(HERE))
    import store
    return store.DATA


# ---------------- publish (your PC) ----------------
def tracked_files():
    out = git("ls-files", "--cached", "--others", "--exclude-standard")
    return [BASE / f for f in out.splitlines() if f]


def scan():
    sys.path.insert(0, str(HERE))
    import make_share
    files = [f for f in tracked_files() if f.is_file()]
    bad_names = [f for f in files if make_share.NEVER.search(f.relative_to(BASE).as_posix())]
    found = [f"{f.relative_to(BASE).as_posix()}: data file, must not be published" for f in bad_names]
    found += make_share.scan(files)
    return files, found


def publish(message):
    st = status()
    if not st["ok"]:
        raise RuntimeError(st["why"])
    files, found = scan()
    if found:
        raise RuntimeError("NOT published: personal data found. Fix these first:\n" + "\n".join(found[:50]))
    if not git("config", "user.name", check=False):
        git("config", "user.name", "AI Clipping Studio")          # repo-only, no e-mail of yours in the history
        git("config", "user.email", "studio@example.com")
    git("add", "-A")
    if not git("status", "--porcelain"):
        print("Nothing changed since the last publish.")
    else:
        git("commit", "-m", message or f"Studio update {time.strftime('%Y-%m-%d %H:%M')}")
        print(f"Saved a new version ({len(files)} code files, personal-data scan clean).")
    if st.get("remote"):
        git("push", "-u", "origin", "HEAD", timeout=300)
        print("Pushed to", st["remote"])
    else:
        print("No GitHub link yet (see the GitHub steps). The version is saved locally.")


# ---------------- update (friend's PC) ----------------
def check():
    st = status()
    if not st["ok"]:
        return {**st, "behind": 0}
    if not st.get("remote"):
        return {**st, "behind": 0, "why": "No GitHub link set."}
    git("fetch", "--quiet", "origin", timeout=180)
    up = f"origin/{st['branch']}"
    behind = int(git("rev-list", "--count", f"HEAD..{up}", check=False) or 0)
    notes = git("log", "--format=%h %ad %s", "--date=short", f"HEAD..{up}", check=False).splitlines()[:20]
    changed = git("diff", "--name-only", f"HEAD..{up}", check=False).splitlines()
    local = git("status", "--porcelain", "--untracked-files=no", check=False)
    return {**st, "behind": behind, "notes": notes, "needs_packages": any("requirements.txt" in f for f in changed),
            "local_changes": bool(local), "files_changed": len(changed)}


def backup_db():
    d = data_dir()
    db = d / "studio.db"
    if not db.exists():
        return None
    dst = d / "update_backups" / time.strftime("before_update_%Y%m%d-%H%M%S")
    dst.mkdir(parents=True)
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    out = sqlite3.connect(dst / "studio.db")
    src.backup(out)
    out.close()
    src.close()
    if (d / "secret.key").exists():
        shutil.copy2(d / "secret.key", dst / "secret.key")
    return dst


def selftest():
    """Compile + migrations on a temporary COPY of the data. Returns (ok, output)."""
    d = data_dir()
    with tempfile.TemporaryDirectory(prefix="studio_selftest_") as tmp:
        if (d / "studio.db").exists():
            src = sqlite3.connect(f"file:{d / 'studio.db'}?mode=ro", uri=True)
            out = sqlite3.connect(Path(tmp) / "studio.db")
            src.backup(out)
            out.close()
            src.close()
        if (d / "secret.key").exists():
            shutil.copy2(d / "secret.key", Path(tmp) / "secret.key")
        r = subprocess.run([sys.executable, str(HERE / "selftest.py"), tmp], capture_output=True, text=True,
                           timeout=300, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
                           env={**os.environ, "CLIPSTUDIO_PORT": "8799"})
        out_txt = (r.stdout + r.stderr).strip()[-600:]
        return r.returncode == 0 and "SELFTEST OK" in out_txt, out_txt


def apply():
    """Returns a dict report. Never touches the data folder except the backup copy."""
    c = check()
    if not c.get("ok"):
        raise RuntimeError(c.get("why"))
    if not c["behind"]:
        return {"applied": False, "message": "Already up to date."}
    if c["local_changes"]:
        raise RuntimeError("Code files were changed on this PC, so the update could overwrite them. Not updated.")
    old = git("rev-parse", "HEAD")
    bk = backup_db()
    try:
        git("merge", "--ff-only", f"origin/{c['branch']}")
        ok, out = selftest()
        if not ok:
            raise RuntimeError("the new version failed its self-test: " + out)
        pkgs = ""
        if c["needs_packages"]:
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(BASE / "requirements.txt")],
                               capture_output=True, text=True, timeout=900, creationflags=NO_WINDOW)
            if r.returncode != 0:
                raise RuntimeError("installing the new packages failed: " + (r.stderr or r.stdout)[-300:])
            pkgs = " New packages installed."
    except Exception as e:
        git("reset", "--hard", old, check=False)                  # back to the version that worked
        raise RuntimeError(f"Update NOT applied, the old version is back ({e}). Your data was not changed"
                           + (f"; database backup: {bk}" if bk else "") + ".")
    return {"applied": True, "from": old[:7], "to": git("rev-parse", "--short", "HEAD"), "backup": str(bk) if bk else None,
            "message": f"Updated {c['behind']} version(s).{pkgs} Restart the studio to use them. Database backup: {bk}."}


# ---------------- automatic update at start (2026-11-19) ----------------
def auto_enabled():
    """Settings > Updates "Install updates automatically" (default ON). Never fails."""
    try:
        sys.path.insert(0, str(HERE))
        import store
        return bool(store.get_setting("auto_update", True))
    except Exception:
        return True


def _studio_open(port):
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def last_file():
    return data_dir() / "last_auto_update.json"


def _remember(result):
    """A small file in the data folder (works even before the database exists); the studio shows it once."""
    import json
    try:
        last_file().write_text(json.dumps({**result, "t": time.time()}), "utf-8")
    except Exception:
        pass


def last_auto():
    import json
    try:
        return json.loads(last_file().read_text("utf-8"))
    except Exception:
        return None


def mark_seen():
    import json
    d = last_auto()
    if d:
        try:
            last_file().write_text(json.dumps({**d, "seen": True}), "utf-8")
        except Exception:
            pass


def auto_update(port=8765):
    """Runs BEFORE the studio starts (nothing is recording yet). Installs a new version if there is one, using the
    same safe steps as update.bat (database backup, self-test on a copy, roll back on failure). Never stops the
    studio from starting: offline, no GitHub link, switched off or any error -> it just starts the current version.
    Returns True when a new version was installed (the caller then starts the new code)."""
    if os.environ.get("CLIPSTUDIO_NO_AUTO_UPDATE") or not auto_enabled():
        return False
    if _studio_open(port):                     # studio already running: never change its code under it
        return False
    os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")      # never wait for a password prompt at start
    os.environ.setdefault("GCM_INTERACTIVE", "never")
    try:
        st = status()
        if not st["ok"] or not st.get("remote"):
            return False
        git("fetch", "--quiet", "origin", timeout=25)
        up = f"origin/{st['branch']}"
        if not int(git("rev-list", "--count", f"HEAD..{up}", check=False) or 0):
            return False
        new = git("rev-parse", up, check=False)
    except Exception:
        print("Could not look for updates (no internet?). Starting the current version.")
        return False                           # offline is normal: no warning in the studio
    la = last_auto() or {}
    if not la.get("ok", True) and new and la.get("failed") == new:
        # this exact version already failed here: don't retry (and back up the database) at every start
        print("The new version failed its test before; waiting for a fixed one. Starting the current version.")
        return False
    try:
        print("A new version of the studio is available. Installing it (your data is backed up first)...")
        r = apply()
        if r.get("applied"):
            msg = r["message"].replace(" Restart the studio to use them.", "")
            print(msg + " Starting the new version.")
            _remember({"ok": True, "message": msg, "to": r.get("to")})
            return True
    except Exception as e:
        msg = str(e)
        if len(msg) > 300:                     # keep the start ("Update NOT applied...") AND the end (backup)
            msg = msg[:150] + " ... " + msg[-140:]
        print(f"Automatic update skipped: {msg}")
        _remember({"ok": False, "message": msg, "failed": new})
    return False


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    try:
        if cmd == "publish":
            publish(" ".join(sys.argv[2:]).strip())
        elif cmd == "scan":
            files, found = scan()
            print(f"{len(files)} files would be published.")
            print("\n".join(found) if found else "Personal-data scan: clean.")
            sys.exit(1 if found else 0)
        elif cmd == "check":
            c = check()
            print(c.get("why") or f"{c['behind']} new version(s) available." + ("\n" + "\n".join(c.get("notes") or []) if c.get("behind") else ""))
        elif cmd == "apply":
            c = check()
            if not c.get("ok") or not c.get("behind"):
                print(c.get("why") or "Already up to date.")
                return
            print(f"{c['behind']} new version(s):\n" + "\n".join(c["notes"]))
            if c["needs_packages"]:
                print("This update also installs new Python packages from requirements.txt (pypi.org).")
            if "--yes" not in sys.argv and input("Apply the update now? (y/n) ").strip().lower() != "y":
                print("Not updated.")
                return
            print(apply()["message"])
        else:
            print(__doc__)
    except Exception as e:
        print(str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
