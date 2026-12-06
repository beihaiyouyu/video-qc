# video-qc

A small video quality-control toolkit. Point it at one video file and it
runs a battery of QC checks with ffprobe/ffmpeg and writes a Markdown (or
JSON) report: technical specs, scene cuts, black segments, freeze segments,
loudness, and a simple PASS / WARN / FAIL verdict.

Pure Python standard library — the only external requirements are `ffmpeg`
and `ffprobe` on your PATH.

## Usage

```bash
python3 video_qc.py INPUT.mp4                 # Markdown report to stdout
python3 video_qc.py INPUT.mp4 -o report.md    # Markdown report to a file
python3 video_qc.py INPUT.mp4 --json          # JSON report to stdout
```

Options:

| Option | Default | Meaning |
| --- | --- | --- |
| `--scene-threshold` | `0.20` | Scene-change score (0–1) above which a frame counts as a cut. Raise to 0.3–0.4 if you only want very hard cuts. |
| `--min-black` | `0.5` | Minimum black-segment duration, seconds. |
| `--min-freeze` | `1.0` | Minimum freeze duration, seconds. |

## The checks

- **Specs** (`ffprobe`) — container, duration, resolution, frame rate,
  video/audio codecs, bitrates, file size.
- **Scene cuts** (`ffmpeg` `select='gt(scene,…)'` + metadata) — every frame
  whose scene-change score passes the threshold, listed strongest first.
- **Black segments** (`ffmpeg` `blackdetect`) — start, end and duration of
  every run of (near-)black frames.
- **Freeze segments** (`ffmpeg` `freezedetect`, −60 dB noise floor) — start,
  end and duration of every run of identical frames. Note: a pure-black
  segment is also a freeze by this definition, so black gaps show up in
  both lists. That is how broadcast QC tools behave too.
- **Loudness** (`ffmpeg` `ebur128`) — integrated loudness in LUFS and true
  peak in dBFS. Skipped when the file has no audio stream; reported as
  "silent" when the audio is below the measurement floor.
- **Verdict** — FAIL if the file can't be probed or has no video; WARN for
  black/freeze segments, a missing audio stream, or loudness above
  −14 LUFS / below −45 LUFS; PASS otherwise. Scene cuts are informational.

Every check is isolated: if one fails (corrupt file, missing stream, …) the
report marks it "check failed" and the rest still run. The tool never
crashes on a weird file.

## Test corpus

`corpus/` holds six generated clips, each with a known planted defect (or
deliberately clean), and `reports/` holds the tool's reports for all six.
See [corpus/MANIFEST.md](corpus/MANIFEST.md) for the planted properties and
the verified findings — the tool detects every one of them, including the
2.00 s black gap, the 3.00 s freeze, all 3 hard cuts, the missing audio
stream, and a +26 LU loudness difference between the quiet and hot clips.

## Requirements

- Python 3.9+
- `ffmpeg` and `ffprobe` on PATH (developed against ffmpeg 8.1)

## License

MIT — see [LICENSE](LICENSE). Copyright 2026 beihaiyouyu.
