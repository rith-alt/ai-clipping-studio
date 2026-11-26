"""Editor: non-destructive edits (2026-11-20).

Every change in the editor (start/end, layout, hook, caption style, effects) is kept as an EDIT LIST in the
original clip's info file (key "edit_list": the unsaved draft + the list of changes). The browser shows the
change at once as a live preview; nothing is rendered or queued while you edit.

"Save" renders ONCE: one job (kind "edit_save") makes the new version with all changes together, then its
captions. A second Save while the first is still waiting REPLACES the waiting job (never a pile of jobs).
The new file REPLACES the shown version on the same card (title, posting-line status and planned posts are
carried over). The old file(s) move to clips\\Removed clips\\ (recoverable; listed under Other versions as
"previous version"). The original clip of a moment is never moved: every new version is made from it.
"""
import json
import shutil
import time
from pathlib import Path

import jobs
import store

REMOVED = "Removed clips"
FX_KEYS = ("fx_keywords", "fx_emoji", "fx_hook_anim", "fx_music", "fx_sfx", "fx_punch", "fx_shake", "fx_voice",
           "fx_denoise")


def is_removed(c):
    """True for a version that was replaced by an editor Save (its file sits in clips\\Removed clips)."""
    path = c["path"] if isinstance(c, dict) else c
    return any(part.lower() == REMOVED.lower() for part in Path(str(path)).parts)


def _info(c):
    import publish
    return publish.read_info(c)


def shown(root):
    import postpack
    return postpack.best_file(root)


def clean_of(best):
    """The version without burned captions behind the shown copy (the preview plays this one)."""
    if best.get("variant") == "captions" and best.get("parent_id"):
        p = store.clip(best["parent_id"])
        if p and Path(p["path"]).exists():
            return p
    return best


def _words(best, clean):
    """Spoken words with times (from the captions' transcript file), for the live caption preview."""
    for c in (best, clean):
        f = Path(c["path"]).with_suffix(".transcript.json")
        tf = (_info(c).get("captions") or {}).get("transcript_file")
        for cand in ([Path(c["path"]).with_name(tf)] if tf else []) + [f]:
            try:
                d = json.loads(cand.read_text("utf-8"))
                ws = d.get("words") or []
                if ws:
                    return [{"w": w["w"], "a": w["a"], "b": w["b"]} for w in ws if "a" in w and "b" in w][:2000]
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return []


def saved_state(root):
    """The state of the version shown on the card now (what 'Discard changes' goes back to)."""
    import viralfx
    best = shown(root)
    clean = clean_of(best)
    ic, ib = _info(clean), _info(best)
    lay = ic.get("layout") or {}
    hook = (lay.get("hook_on_screen") or {}).get("text") or ic.get("hook_used") or ""
    layout = (lay.get("layout_pick") or ic.get("layout_pick") or {}).get("layout") or ""
    cap = ib.get("caption_style") or ic.get("caption_style") or \
        ((ib.get("captions") or {}).get("settings") or {}).get("caption_effect") or ""
    fx = viralfx.settings(_info(root).get("fx"))
    import textlayers
    import viral
    hook_pos = viral.clean_pos((lay.get("hook_on_screen") or {}).get("pos"))
    cap_pos = viral.clean_pos(ib.get("caption_pos") or ((ib.get("captions") or {}).get("settings") or {}).get("caption_pos")
                              or ic.get("caption_pos"))
    return {"start": round(float(clean["start"]), 2), "end": round(float(clean["end"]), 2), "layout": layout,
            "hook": hook, "hook_off": not hook, "cap_style": cap, "fx": {k: bool(fx[k]) for k in FX_KEYS},
            "texts": textlayers.clean(ib.get("text_layers") or []), "hook_pos": hook_pos, "cap_pos": cap_pos}


def caption_note(best, clean):
    """Bug 3 (2026-11-26): the editor previews captions as the NEXT render makes them (today's key words), but the
    copy on the card may have been captioned earlier with other key-word settings. Measured on clip 338: the copy
    burned on 2026-11-19 has every word at the same size (yellow 101-103 px) while today's render and the preview
    both make key words bigger (116-125 px, within 1-2 px of each other). Say so instead of looking like a bug."""
    if best.get("variant") != "captions" or best["id"] == clean["id"]:
        return ""
    import viralfx
    st = (_info(best).get("captions") or {}).get("settings")
    if not isinstance(st, dict):
        return ""
    now = viralfx.settings(_info(clean).get("fx"))
    if "fx_keywords" not in st:                      # captioned before 2026-11-20: key words were never drawn bigger
        return ("This video was captioned before key words were drawn bigger. The preview shows the captions "
                "as Save will make them.") if now["fx_keywords"] else ""
    if bool(st.get("fx_keywords")) != bool(now["fx_keywords"]):
        return ("Key words were " + ("off" if not st.get("fx_keywords") else "on") + " when this video was captioned. "
                "The preview shows the captions as Save will make them.")
    if now["fx_keywords"] and sorted(st.get("fx_key_extra") or []) != sorted(viralfx.learned_key_words()):
        return ("The key word list changed since this video was captioned, so some words may be a different size "
                "after Save (the preview shows the new list).")
    return ""


def open_job(root_id):
    js = [j for j in store.open_jobs("edit_save") if j["params"].get("clip_id") == root_id]
    run = next((j for j in js if j["status"] == "running"), None)
    wait = next((j for j in js if j["status"] == "queued"), None)
    return run, wait


def payload(c):
    import captions_v2
    import postworthy
    import viralfx
    root = store.family_root(c) or c
    best = shown(root)
    clean = clean_of(best)
    el = _info(root).get("edit_list") or {}
    run, wait = open_job(root["id"])
    j = wait or run
    lay = _info(clean).get("layout") or {}
    return {"root_id": root["id"], "shown_id": best["id"], "clean_id": clean["id"], "has_captions": best is not clean,
            "start": clean["start"], "end": clean["end"], "saved": saved_state(root), "draft": el.get("draft"),
            "changes": el.get("changes") or [], "pending": el.get("pending"),
            "job": {"id": j["id"], "status": j["status"], "progress": j.get("progress") or "",
                    "waiting_behind_running": bool(run and wait)} if j else None,
            "words": _words(best, clean), "hook_seconds": float((lay.get("hook_on_screen") or {}).get("seconds") or 3),
            "caption_y": lay.get("caption_y") or (lay.get("caption_area") or {}).get("y"),
            "hook_y": lay.get("top_px") if "facecam" in str((lay.get("hook_on_screen") or {}).get("placement", "")).lower()
            and lay.get("top_px") else None, "layouts": postworthy.LAYOUTS, "cap_styles": captions_v2.EFFECTS,
            "fx_names": {k: viralfx.NAMES[k] for k in FX_KEYS}, "fonts": _fonts(), "text_default": _text_default(),
            # text burned into the copy the preview plays (only when captions could not be made): no live text then
            "texts_in_clean": best is clean and bool(_info(clean).get("text_layers")),
            "safe": list(_viral().SAFE), "channel": root.get("channel"), "hook_movable": _movable(clean),
            "nohook": nohook_status(clean), "caption_note": caption_note(best, clean)}


def _viral():
    import viral
    return viral


def _movable(clean):
    """The hook can be moved / resized in the Viral look (the old Classic look keeps its fixed place)."""
    import viral
    return (viral.look_of_clip(clean) or "viral") == "viral"


def nohook_status(clean):
    import editpreview
    return editpreview.nohook_status(clean)


def _fonts():
    import textlayers
    return textlayers.fonts()


def _text_default():
    import textlayers
    return textlayers.DEFAULT


def clean_state(c, d, check_range=True):
    """Check an editor state from the browser. Raises store.Bad with a plain message."""
    import captions_v2
    import postworthy
    import smartlen
    if not isinstance(d, dict):
        raise store.Bad("Nothing to save.")
    if check_range:
        _, a, b = smartlen.parse_recut(c, {"start": d.get("start"), "end": d.get("end")})
    else:
        a, b = round(float(d.get("start") or 0), 2), round(float(d.get("end") or 0), 2)
    layout = str(d.get("layout") or "")
    if layout and layout not in postworthy.LAYOUTS:
        raise store.Bad("Unknown layout.")
    hook_off = bool(d.get("hook_off"))
    hook = "" if hook_off else store.parse_hook(str(d.get("hook") or ""), emoji_ok=True)
    cap = str(d.get("cap_style") or "")
    if cap and cap not in captions_v2.EFFECTS:
        raise store.Bad("Unknown caption style.")
    fx = {k: bool(v) for k, v in (d.get("fx") or {}).items() if k in FX_KEYS}
    import textlayers
    import viral
    return {"start": a, "end": b, "layout": layout, "hook": hook, "hook_off": hook_off or not hook,
            "cap_style": cap, "fx": fx, "texts": textlayers.clean(d.get("texts")),
            "hook_pos": viral.clean_pos(d.get("hook_pos")), "cap_pos": viral.clean_pos(d.get("cap_pos"))}


def put_draft(c, draft, changes):
    """Keep the unsaved edit list in the original's info file (nothing is rendered)."""
    import publish
    root = store.family_root(c) or c
    info = _info(root)
    el = info.get("edit_list") or {}
    el["draft"] = clean_state(c, draft, check_range=False) if draft else None
    el["changes"] = [{"what": str(x.get("what", ""))[:80], "at": str(x.get("at", ""))[:20]}
                     for x in (changes or []) if isinstance(x, dict)][-200:]
    el["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    info["edit_list"] = el
    publish.write_info(root["path"], info)
    return el


def save(worker, c, state):
    """Save: ONE job with all changes. A Save while one is still waiting replaces that waiting job."""
    import publish
    root = store.family_root(c) or c
    s = clean_state(c, state)
    if s == saved_state(root) and not any(open_job(root["id"])):
        raise store.Bad("Nothing changed since the last save.")
    title = f"Save edits ({s['end'] - s['start']:.1f} s): {Path(root['path']).name}"
    run, wait = open_job(root["id"])
    params = {"clip_id": root["id"], "state": s}
    if wait:
        store.update_job(wait["id"], params={**wait["params"], "state": s}, title=title,
                         message="Updated with your newest changes.")
        jid, replaced = wait["id"], True
    else:
        jid, replaced = worker.submit("edit_save", title, params), False
    info = _info(root)
    el = info.get("edit_list") or {}
    el.update(pending=s, draft=None)
    info["edit_list"] = el
    publish.write_info(root["path"], info)
    return jid, replaced


def discard(c):
    import publish
    root = store.family_root(c) or c
    info = _info(root)
    el = info.get("edit_list") or {}
    el.update(draft=None, changes=[])
    info["edit_list"] = el
    publish.write_info(root["path"], info)


def move_to_removed(c):
    """Move one replaced version (the video and its files with the same name) to clips\\Removed clips."""
    import captions
    src = Path(c["path"])
    if not src.exists() or is_removed(c):
        return None
    folder = store.clips_dir() / REMOVED
    folder.mkdir(parents=True, exist_ok=True)
    dst = captions.free_name(folder / src.name)
    side = [f for f in src.parent.iterdir() if f.is_file() and f != src and
            (f.name.startswith(src.stem + ".") or f.name in (src.stem + "_card.jpg", src.stem + "_postpack.txt"))]
    shutil.move(str(src), str(dst))
    for f in side:
        target = dst.with_name(dst.stem + f.name[len(src.stem):])
        if not target.exists():
            shutil.move(str(f), str(target))
    fields = {"path": str(dst.resolve())}
    if not store.inside(dst, c["root"]):
        fields["root"] = str(store.clips_dir().resolve())
    store.update_clip(c["id"], **fields)
    try:
        info_f = dst.with_suffix(".info.json")
        info = json.loads(info_f.read_text("utf-8")) if info_f.exists() else {}
        info["previous_version"] = {"moved_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "from": str(src),
                                    "why": "replaced by a Save in the editor"}
        info_f.write_text(json.dumps(info, indent=2, ensure_ascii=False), "utf-8")
    except (OSError, ValueError):
        pass
    return dst


def save_job(worker, jid, p):
    import captions
    import channels
    import publish
    import viral
    c = store.clip(p["clip_id"])
    if not c:
        raise jobs.Fail("That clip is gone.")
    root = store.family_root(c) or c
    j = store.job(jid) or {}
    s = (j.get("params") or p).get("state") or p["state"]       # newest changes (a later Save may have updated it)
    done = [x for x in store.clip_children(root["id"], "edit") if x["job_id"] == jid]
    prev_best = shown(root)
    prev_clean = clean_of(prev_best)
    if not done:
        info_r = _info(root)
        info_r["fx"] = s.get("fx") or {}
        publish.write_info(root["path"], info_r)
        rp = {"clip_id": root["id"], "variant": "edit", "hook_source": "your edit in the editor",
              "start": s["start"], "end": s["end"]}
        look = viral.look_of_clip(prev_clean)
        if look:
            rp["look"] = look
        if s.get("layout"):
            rp["layout"] = s["layout"]
        if s.get("hook_off"):
            rp["hook_off"] = True
        elif s.get("hook"):
            rp["hook"] = s["hook"]
        if s.get("hook_pos") and not s.get("hook_off"):
            rp["hook_pos"] = s["hook_pos"]                  # where you moved the hook, and its size
        worker.step(jid, "Step 1 of 2: making the new version with all your changes...")
        channels.remake_job(worker, jid, rp)
        done = [x for x in store.clip_children(root["id"], "edit") if x["job_id"] == jid]
    if not done:
        raise jobs.Fail("The new version was not made.")
    nv = done[0]
    info = _info(nv)
    info.update(fx=s.get("fx") or {}, caption_style=s.get("cap_style") or None, caption_pos=s.get("cap_pos"),
                edit_list={"saved": s, "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    publish.write_info(nv["path"], info)
    pj = captions.pending_job(nv["id"])
    if pj and pj != jid:
        worker.cancel(pj)                                   # captions are made right here, in this same job
    note = ""
    if not captions.captioned_copy(nv["id"]):
        worker.step(jid, "Step 2 of 2: captions...")
        try:
            _, note, _ = captions.caption_job(worker, jid, {"clip_id": nv["id"], "why": "editor save"})
        except jobs.Fail as e:
            note = f"Captions were not made: {e}"
    nv = store.clip(nv["id"]) or nv
    cap = captions.captioned_copy(nv["id"])
    new_ids = [nv["id"]] + ([cap["id"]] if cap else [])
    if s.get("texts"):                                      # your own text layers: on top of everything, last step
        import textlayers
        target = store.clip(new_ids[-1]) or nv
        worker.step(jid, "Last step: adding your text layers...")
        textlayers.burn(worker, jid, target["path"], s["texts"], s["start"], target.get("width") or 1080,
                        target.get("height") or 1920)
        ti = _info(target)
        ti["text_layers"] = s["texts"]
        publish.write_info(target["path"], ti)
    # the card stays the same: title, posting-line status
    keep = {k: prev_clean.get(k) for k in ("title", "title_src", "description", "hashtags")
            if prev_clean.get(k) is not None}
    keep["review"] = prev_clean.get("review") or prev_best.get("review") or "needs_review"
    keep["approved_post"] = 1 if (prev_clean.get("approved_post") or prev_best.get("approved_post")) else 0
    keep["approved_at"] = prev_clean.get("approved_at") or prev_best.get("approved_at")
    for i in new_ids:
        store.update_clip(i, **keep)
    # planned posts now use the new file
    old_ids = {prev_best["id"], prev_clean["id"]}
    try:
        with store.connect() as con:
            con.execute(f"UPDATE social_posts SET clip_id=? WHERE root_id=? AND clip_id IN "
                        f"({','.join('?' * len(old_ids))}) AND status IN ('scheduled', 'failed')",
                        (new_ids[-1], root["id"], *old_ids))
    except Exception as e:                                  # no Social hub table yet
        print(f"[editsave] planned posts not moved: {e}")
    moved = []
    for x in {prev_best["id"]: prev_best, prev_clean["id"]: prev_clean}.values():
        if x["id"] != root["id"] and x["id"] not in new_ids:
            x = store.clip(x["id"]) or x
            try:
                if move_to_removed(x):
                    moved.append(Path(x["path"]).name)
            except OSError as e:
                note += f" The old file {Path(x['path']).name} could not be moved ({e}); it is kept where it was."
    try:
        import social
        social.refresh_planned(root["id"])                  # planned posts: newest title / caption of this moment
    except Exception as e:
        print(f"[editsave] planned posts not refreshed: {e}")
    info_r = _info(root)
    el = info_r.get("edit_list") or {}
    el.update(saved=s, pending=None, saved_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
    if el.get("draft") == s:
        el["draft"] = None
    info_r["edit_list"] = el
    publish.write_info(root["path"], info_r)
    name = Path((store.clip(new_ids[-1]) or nv)["path"]).name
    return "done", (f"Saved your edits: {name}." + (f" The previous version is in clips\\{REMOVED}." if moved else "")
                    + (f" {note}" if note and "Captions" in note and "not" in note else "")), {"clips": [name]}
