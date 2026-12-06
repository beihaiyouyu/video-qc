#!/usr/bin/env python3
"""video_qc.py — a small video quality-control toolkit.

Runs a battery of QC checks against a single video file using ffprobe and
ffmpeg (the only external requirements) and emits a Markdown or JSON report:

  * Specs        — duration, resolution, fps, codecs, bitrate, file size
  * Scene cuts   — ffmpeg scene-change detection (strongest cuts listed)
  * Black        — ffmpeg blackdetect (start / end / duration per segment)
  * Freeze       — ffmpeg freezedetect (start / end / duration per segment)
  * Loudness     — ffmpeg ebur128 integrated loudness (LUFS) + true peak
  * Verdict      — simple PASS / WARN / FAIL summary notes

Every check is wrapped so that a failure in one check never crashes the
tool: the report simply marks that check as "check failed".

Usage:
    python3 video_qc.py INPUT [-o REPORT.md] [--json]
                            [--scene-threshold 0.20]
                            [--min-black 0.5] [--min-freeze 1.0]

Requires: Python 3.9+, ffmpeg and ffprobe on PATH. Standard library only.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

TOOL_TIMEOUT = 900  # seconds per external command; corpus clips are short


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def run(cmd):
    """Run a command, return (returncode, stdout, stderr) as text.

    Never raises: timeouts and OS errors are reported as rc = -1.
    """
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TOOL_TIMEOUT,
        )
        return (
            proc.returncode,
            proc.stdout.decode("utf-8", "replace"),
            proc.stderr.decode("utf-8", "replace"),
        )
    except subprocess.TimeoutExpired:
        return -1, "", "command timed out after %ds" % TOOL_TIMEOUT
    except OSError as exc:
        return -1, "", "could not run %s: %s" % (cmd[0], exc)


def fmt_seconds(value):
    """Format a duration in seconds as e.g. '8.02 s (0:08)'."""
    if value is None:
        return "n/a"
    m, s = divmod(float(value), 60)
    return "%.2f s (%d:%04.1f)" % (value, int(m), s)


def fmt_size(num_bytes):
    if num_bytes is None:
        return "n/a"
    size = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return "%.2f %s" % (size, unit)
        size /= 1024.0
    return "%.2f GiB" % size


def parse_fps(rate):
    """Parse an ffprobe rational frame rate like '25/1' into a float."""
    if not rate:
        return None
    try:
        if "/" in rate:
            num, den = rate.split("/", 1)
            den = float(den)
            if den == 0:
                return None
            return float(num) / den
        return float(rate)
    except ValueError:
        return None


# --------------------------------------------------------------------------
# checks — each returns a dict with at least {"status": "ok"|"failed"|"skipped"}
# --------------------------------------------------------------------------

def check_specs(path):
    """Probe container/stream specs with ffprobe (JSON output)."""
    rc, out, err = run([
        "ffprobe", "-v", "error",
        "-show_format", "-show_streams",
        "-of", "json", path,
    ])
    if rc != 0:
        return {"status": "failed", "error": err.strip()[-300:]}
    try:
        data = json.loads(out)
    except json.JSONDecodeError as exc:
        return {"status": "failed", "error": "ffprobe JSON parse error: %s" % exc}

    fmt = data.get("format", {})
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    specs = {
        "status": "ok",
        "format_name": fmt.get("format_name"),
        "duration": None,
        "file_size_bytes": None,
        "overall_bitrate_bps": None,
        "has_video": video is not None,
        "has_audio": audio is not None,
        "video": None,
        "audio": None,
    }
    try:
        specs["duration"] = float(fmt.get("duration"))
    except (TypeError, ValueError):
        pass
    try:
        specs["file_size_bytes"] = int(fmt.get("size"))
    except (TypeError, ValueError):
        specs["file_size_bytes"] = os.path.getsize(path) if os.path.exists(path) else None
    try:
        specs["overall_bitrate_bps"] = int(fmt.get("bit_rate"))
    except (TypeError, ValueError):
        pass

    if video:
        specs["video"] = {
            "codec": video.get("codec_name"),
            "width": video.get("width"),
            "height": video.get("height"),
            "fps": parse_fps(video.get("avg_frame_rate") or video.get("r_frame_rate")),
            "bitrate_bps": _to_int(video.get("bit_rate")),
        }
    if audio:
        specs["audio"] = {
            "codec": audio.get("codec_name"),
            "sample_rate": _to_int(audio.get("sample_rate")),
            "channels": audio.get("channels"),
            "bitrate_bps": _to_int(audio.get("bit_rate")),
        }
    return specs


def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def check_scene_cuts(path, threshold):
    """Detect scene cuts with ffmpeg's scene score, strongest first."""
    vf = "select='gt(scene,%.3f)',metadata=print" % threshold
    rc, _out, err = run([
        "ffmpeg", "-nostats", "-i", path,
        "-vf", vf, "-an", "-f", "null", "-",
    ])
    if rc != 0 and "Conversion failed" in err:
        return {"status": "failed", "error": err.strip()[-300:]}
    cuts = []
    pending_time = None
    for line in err.splitlines():
        m = re.search(r"pts_time:([0-9.]+)", line)
        if m:
            pending_time = float(m.group(1))
        m = re.search(r"lavfi\.scene_score=([0-9.]+)", line)
        if m and pending_time is not None:
            cuts.append({"time": pending_time, "score": float(m.group(1))})
            pending_time = None
    cuts.sort(key=lambda c: c["score"], reverse=True)
    return {
        "status": "ok",
        "threshold": threshold,
        "count": len(cuts),
        "cuts": cuts,
    }


def check_black(path, min_duration):
    """Find black segments with ffmpeg blackdetect."""
    vf = "blackdetect=d=%.2f:pix_th=0.10" % min_duration
    rc, _out, err = run([
        "ffmpeg", "-nostats", "-i", path,
        "-vf", vf, "-an", "-f", "null", "-",
    ])
    if rc != 0 and "Conversion failed" in err:
        return {"status": "failed", "error": err.strip()[-300:]}
    segments = []
    pattern = re.compile(
        r"black_start:([0-9.]+)\s+black_end:([0-9.]+)\s+black_duration:([0-9.]+)"
    )
    for m in pattern.finditer(err):
        segments.append({
            "start": float(m.group(1)),
            "end": float(m.group(2)),
            "duration": float(m.group(3)),
        })
    return {"status": "ok", "min_duration": min_duration, "segments": segments}


def check_freeze(path, noise_db, min_duration, total_duration=None):
    """Find frozen-frame segments with ffmpeg freezedetect."""
    vf = "freezedetect=n=%ddB:d=%.2f" % (noise_db, min_duration)
    rc, _out, err = run([
        "ffmpeg", "-nostats", "-i", path,
        "-vf", vf, "-an", "-f", "null", "-",
    ])
    if rc != 0 and "Conversion failed" in err:
        return {"status": "failed", "error": err.strip()[-300:]}
    segments = []
    pending_start = None
    for line in err.splitlines():
        m = re.search(r"lavfi\.freezedetect\.freeze_start:\s*([0-9.]+)", line)
        if m:
            pending_start = float(m.group(1))
            continue
        m = re.search(r"lavfi\.freezedetect\.freeze_end:\s*([0-9.]+)", line)
        if m and pending_start is not None:
            end = float(m.group(1))
            segments.append({
                "start": pending_start,
                "end": end,
                "duration": round(end - pending_start, 3),
                "to_eof": False,
            })
            pending_start = None
    if pending_start is not None and total_duration:
        # Freeze ran to the end of the file; freezedetect never closed it.
        segments.append({
            "start": pending_start,
            "end": float(total_duration),
            "duration": round(float(total_duration) - pending_start, 3),
            "to_eof": True,
        })
    return {"status": "ok", "segments": segments}


def check_loudness(path, has_audio):
    """Measure integrated loudness with ffmpeg ebur128."""
    if not has_audio:
        return {"status": "skipped", "reason": "no audio stream"}
    rc, _out, err = run([
        "ffmpeg", "-nostats", "-i", path,
        "-vn", "-af", "ebur128=peak=true", "-f", "null", "-",
    ])
    if rc != 0:
        return {"status": "failed", "error": err.strip()[-300:]}
    summary = err.rsplit("Summary:", 1)
    if len(summary) < 2:
        return {"status": "failed", "error": "ebur128 summary not found"}
    block = summary[1]
    result = {"status": "ok", "integrated_lufs": None, "true_peak_dbfs": None,
              "silent": False}
    m = re.search(r"^\s*I:\s*(-inf|-?[0-9.]+)\s*LUFS", block, re.MULTILINE)
    if m:
        if m.group(1) == "-inf":
            result["silent"] = True
        else:
            result["integrated_lufs"] = float(m.group(1))
    m = re.search(r"Peak:\s*(-inf|-?[0-9.]+)\s*dBFS", block)
    if m and m.group(1) != "-inf":
        result["true_peak_dbfs"] = float(m.group(1))
    if result["integrated_lufs"] is None and not result["silent"]:
        result["status"] = "failed"
        result["error"] = "could not parse integrated loudness"
    return result


# --------------------------------------------------------------------------
# verdict
# --------------------------------------------------------------------------

def build_verdict(specs, scenes, black, freeze, loudness):
    """Return (verdict, notes) where notes are (level, message) tuples."""
    notes = []
    if specs.get("status") != "ok":
        notes.append(("FAIL", "specs check failed — file could not be probed"))
        return "FAIL", notes
    if not specs.get("has_video"):
        notes.append(("FAIL", "no video stream found"))
    if not specs.get("has_audio"):
        notes.append(("WARN", "no audio stream"))

    if black.get("status") == "ok":
        segs = black["segments"]
        if segs:
            total = sum(s["duration"] for s in segs)
            notes.append(("WARN", "black segments found: %d (total %.2f s)"
                          % (len(segs), total)))
        else:
            notes.append(("PASS", "no black segments detected"))
    else:
        notes.append(("WARN", "black-segment check failed"))

    if freeze.get("status") == "ok":
        segs = freeze["segments"]
        if segs:
            total = sum(s["duration"] for s in segs)
            notes.append(("WARN", "freeze segments found: %d (total %.2f s)"
                          % (len(segs), total)))
        else:
            notes.append(("PASS", "no freeze segments detected"))
    else:
        notes.append(("WARN", "freeze check failed"))

    if scenes.get("status") == "ok":
        notes.append(("INFO", "scene cuts detected: %d (threshold %.2f)"
                        % (scenes["count"], scenes["threshold"])))
    else:
        notes.append(("WARN", "scene-cut check failed"))

    if loudness.get("status") == "ok":
        if loudness.get("silent"):
            notes.append(("WARN", "audio stream appears to be silent"))
        elif loudness.get("integrated_lufs") is not None:
            lufs = loudness["integrated_lufs"]
            if lufs > -14.0:
                notes.append(("WARN", "loud: integrated loudness %.1f LUFS "
                              "(above -14 LUFS)" % lufs))
            elif lufs < -45.0:
                notes.append(("WARN", "very quiet: integrated loudness "
                              "%.1f LUFS" % lufs))
            else:
                notes.append(("PASS", "integrated loudness %.1f LUFS" % lufs))
    elif loudness.get("status") == "failed":
        notes.append(("WARN", "loudness check failed"))

    levels = {lvl for lvl, _msg in notes}
    if "FAIL" in levels:
        verdict = "FAIL"
    elif "WARN" in levels:
        verdict = "WARN"
    else:
        verdict = "PASS"
    return verdict, notes


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------

def render_markdown(path, results):
    specs = results["specs"]
    scenes = results["scene_cuts"]
    black = results["black_segments"]
    freeze = results["freeze_segments"]
    loudness = results["loudness"]
    verdict, notes = results["verdict"], results["notes"]

    lines = []
    lines.append("# Video QC Report — %s" % os.path.basename(path))
    lines.append("")
    lines.append("- **File:** `%s`" % path)
    lines.append("- **Generated:** %s"
                 % datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"))
    lines.append("- **Verdict:** **%s**" % verdict)
    lines.append("")

    lines.append("## Specs")
    lines.append("")
    if specs.get("status") != "ok":
        lines.append("check failed: %s" % specs.get("error", "unknown error"))
    else:
        lines.append("| Property | Value |")
        lines.append("| --- | --- |")
        lines.append("| Container | %s |" % (specs.get("format_name") or "n/a"))
        lines.append("| Duration | %s |" % fmt_seconds(specs.get("duration")))
        lines.append("| File size | %s |" % fmt_size(specs.get("file_size_bytes")))
        br = specs.get("overall_bitrate_bps")
        lines.append("| Overall bitrate | %s |"
                     % ("%.2f Mbit/s" % (br / 1e6) if br else "n/a"))
        v = specs.get("video")
        if v:
            res = "%sx%s" % (v["width"], v["height"]) if v["width"] else "n/a"
            lines.append("| Video codec | %s |" % (v["codec"] or "n/a"))
            lines.append("| Resolution | %s |" % res)
            lines.append("| Frame rate | %s |"
                         % ("%.3f fps" % v["fps"] if v["fps"] else "n/a"))
            lines.append("| Video bitrate | %s |"
                         % ("%.2f Mbit/s" % (v["bitrate_bps"] / 1e6)
                            if v["bitrate_bps"] else "n/a"))
        else:
            lines.append("| Video | none |")
        a = specs.get("audio")
        if a:
            lines.append("| Audio codec | %s |" % (a["codec"] or "n/a"))
            lines.append("| Audio sample rate | %s |"
                         % ("%s Hz" % a["sample_rate"] if a["sample_rate"] else "n/a"))
            lines.append("| Audio channels | %s |"
                         % (a["channels"] if a["channels"] else "n/a"))
        else:
            lines.append("| Audio | none |")
    lines.append("")

    lines.append("## Scene cuts")
    lines.append("")
    if scenes.get("status") != "ok":
        lines.append("check failed: %s" % scenes.get("error", "unknown error"))
    else:
        lines.append("Threshold: %.2f — **%d cut(s)** detected."
                     % (scenes["threshold"], scenes["count"]))
        if scenes["cuts"]:
            lines.append("")
            lines.append("Strongest cuts:")
            lines.append("")
            lines.append("| # | Time (s) | Scene score |")
            lines.append("| --- | --- | --- |")
            for i, cut in enumerate(scenes["cuts"][:20], 1):
                lines.append("| %d | %.2f | %.3f |" % (i, cut["time"], cut["score"]))
    lines.append("")

    lines.append("## Black segments")
    lines.append("")
    if black.get("status") != "ok":
        lines.append("check failed: %s" % black.get("error", "unknown error"))
    elif not black["segments"]:
        lines.append("None detected (minimum duration %.2f s)."
                     % black["min_duration"])
    else:
        lines.append("| # | Start (s) | End (s) | Duration (s) |")
        lines.append("| --- | --- | --- | --- |")
        for i, seg in enumerate(black["segments"], 1):
            lines.append("| %d | %.2f | %.2f | %.2f |"
                         % (i, seg["start"], seg["end"], seg["duration"]))
    lines.append("")

    lines.append("## Freeze segments")
    lines.append("")
    if freeze.get("status") != "ok":
        lines.append("check failed: %s" % freeze.get("error", "unknown error"))
    elif not freeze["segments"]:
        lines.append("None detected.")
    else:
        lines.append("| # | Start (s) | End (s) | Duration (s) | Notes |")
        lines.append("| --- | --- | --- | --- | --- |")
        for i, seg in enumerate(freeze["segments"], 1):
            note = "runs to end of file" if seg.get("to_eof") else ""
            lines.append("| %d | %.2f | %.2f | %.2f | %s |"
                         % (i, seg["start"], seg["end"], seg["duration"], note))
    lines.append("")

    lines.append("## Loudness")
    lines.append("")
    if loudness.get("status") == "skipped":
        lines.append("Skipped — %s." % loudness.get("reason", "n/a"))
    elif loudness.get("status") != "ok":
        lines.append("check failed: %s" % loudness.get("error", "unknown error"))
    elif loudness.get("silent"):
        lines.append("Audio stream is silent (integrated loudness below "
                     "the measurement floor).")
    else:
        lines.append("| Metric | Value |")
        lines.append("| --- | --- |")
        lines.append("| Integrated loudness | %.1f LUFS |"
                     % loudness["integrated_lufs"])
        peak = loudness.get("true_peak_dbfs")
        lines.append("| True peak | %s |"
                     % ("%.1f dBFS" % peak if peak is not None else "n/a"))
    lines.append("")

    lines.append("## Verdict")
    lines.append("")
    lines.append("**%s**" % verdict)
    lines.append("")
    for note in notes:
        lines.append("- [%s] %s" % (note["level"], note["message"]))
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run QC checks on a video file (specs, scene cuts, "
                    "black/freeze segments, loudness) and report.")
    parser.add_argument("input", help="video file to inspect")
    parser.add_argument("-o", "--output",
                        help="write the report to this file instead of stdout")
    parser.add_argument("--json", action="store_true",
                        help="emit JSON instead of Markdown")
    parser.add_argument("--scene-threshold", type=float, default=0.20,
                        help="scene-change score threshold (default 0.20; "
                             "raise to 0.3-0.4 for very hard cuts only)")
    parser.add_argument("--min-black", type=float, default=0.5,
                        help="minimum black-segment duration in seconds "
                             "(default 0.5)")
    parser.add_argument("--min-freeze", type=float, default=1.0,
                        help="minimum freeze duration in seconds (default 1.0)")
    args = parser.parse_args(argv)

    if not os.path.isfile(args.input):
        print("error: no such file: %s" % args.input, file=sys.stderr)
        return 2

    specs = check_specs(args.input)
    duration = specs.get("duration") if specs.get("status") == "ok" else None
    has_audio = bool(specs.get("has_audio")) if specs.get("status") == "ok" else False

    scenes = check_scene_cuts(args.input, args.scene_threshold)
    black = check_black(args.input, args.min_black)
    freeze = check_freeze(args.input, -60, args.min_freeze, duration)
    loudness = check_loudness(args.input, has_audio)

    verdict, notes = build_verdict(specs, scenes, black, freeze, loudness)

    results = {
        "file": args.input,
        "specs": specs,
        "scene_cuts": scenes,
        "black_segments": black,
        "freeze_segments": freeze,
        "loudness": loudness,
        "verdict": verdict,
        "notes": [{"level": lvl, "message": msg} for lvl, msg in notes],
    }

    if args.json:
        text = json.dumps(results, indent=2) + "\n"
    else:
        text = render_markdown(args.input, results)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
