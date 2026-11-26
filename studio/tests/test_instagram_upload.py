"""Instagram Reels upload fix (2026-11-26): Meta's full answer is kept with the key blanked; the upload copy meets the
Reels specs (moov at the front, no edit list, AAC 48 kHz) without touching the picture. The whole flow against a fake
Meta server was tested separately (9/9, see PROJECT_STATUS.md)."""
import subprocess
import tempfile
from pathlib import Path


def test_meta_answer_kept_and_key_blanked():
    import social
    key = "EAAB" + "z" * 50
    body = social.meta_body(400, {"error": {"message": "bad " + key, "code": 100}, "u": "x?access_token=abc123def456",
                                  "h": "Authorization: OAuth IGQWRabcdefghijklmnopqrstu"}, key)
    for leak in (key, "abc123def456", "IGQWRabcdefghijklmnopqrstu"):
        if leak in body:
            raise AssertionError(f"key leaked: {body}")
    if not body.startswith("HTTP 400: ") or '"code": 100' not in body:
        raise AssertionError(f"answer not kept: {body}")
    if "(empty answer)" not in social.meta_body(400, b""):
        raise AssertionError("empty answer not said")


def test_upload_copy_meets_reels_specs_without_reencoding_picture():
    import igspec
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "in.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30", "-f", "lavfi",
                        "-i", "sine=sample_rate=96000", "-t", "4", "-c:v", "libx264", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "96000", str(src)], check=True, stdin=subprocess.DEVNULL)
        before = igspec.check(src)
        if before["faststart"] or not before["fixable_audio"]:
            raise AssertionError(f"test file not as planned: {before}")
        out, rep = igspec.prepare(src, Path(d) / "o")
        after = igspec.check(out)
        if not after["faststart"] or after["edit_list"] or after["info"]["audio"]["sample_rate"] != "48000" or after["problems"]:
            raise AssertionError(f"copy breaks specs: {after}")
        md5 = lambda f: subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-map", "0:v:0", "-c", "copy", "-f", "md5", "-"],
                                       capture_output=True, text=True).stdout
        if md5(src) != md5(out):
            raise AssertionError("picture was re-encoded")
        short = Path(d) / "s.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30", "-t", "2",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(short)], check=True,
                       stdin=subprocess.DEVNULL)
        try:
            igspec.prepare(short, Path(d) / "o")
        except igspec.SpecError as e:
            if "at least 3 s" not in str(e):
                raise AssertionError(str(e))
        else:
            raise AssertionError("2 s clip was accepted")
