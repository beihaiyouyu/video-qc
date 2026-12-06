# Test corpus — manifest

Six synthetic clips (1280×720, 25 fps, H.264; AAC audio where present),
generated with ffmpeg lavfi sources. Each clip has one **planted property**
that `video_qc.py` is expected to find. The `reports/` folder contains the
tool's actual output for every clip; the "Verified finding" column below is
what the tool reported (checked 2026-12-06, ffmpeg 8.1.2).

| Clip | Duration | Planted property | Expected finding | Verified finding |
| --- | --- | --- | --- | --- |
| `clean.mp4` | 8 s | Smooth `testsrc2` motion + 440 Hz tone at moderate level (−30 dBFS peak) | No black, no freeze, verdict PASS | 0 cuts, no black, no freeze, −33.8 LUFS, **PASS** ✓ |
| `black_gap.mp4` | 10 s | 2 s of pure black at 4–6 s between motion segments | 1 black segment ≈ 2 s | Black segment 4.00–6.00 s (2.00 s) ✓ (freezedetect also fires on the identical black frames, and the two black boundaries register as scene cuts — both expected) |
| `freeze.mp4` | 10 s | A single frame held for 3 s at ≈3.5–6.5 s between motion segments | 1 freeze segment ≈ 3 s | Freeze segment 3.52–6.52 s (3.00 s) ✓ |
| `hard_cuts.mp4` | 8 s | 4 different sources (`testsrc2`, `testsrc`, `mandelbrot`, `gradients`) cut together every 2 s | ≥ 3 scene cuts | 3 cuts at 2.00 / 4.00 / 6.00 s (scores 0.80 / 0.69 / 0.25) ✓ |
| `silent.mp4` | 6 s | Motion video with **no audio stream** | "No audio stream" warning; loudness skipped | WARN "no audio stream", loudness skipped ✓ |
| `loud.mp4` | 8 s | Same picture as `clean.mp4`, but the 440 Hz tone is hot: −0.9 dBFS peak | Integrated loudness markedly higher than `clean.mp4` | **−7.8 LUFS** vs −33.8 LUFS for `clean.mp4` (+26 LU), flagged "loud" ✓ |

## Notes on generation

- The ffmpeg lavfi `sine` source peaks at ≈ −18 dBFS, so the tone levels
  above were reached with the `volume` filter (`0.25` for moderate,
  `5` for hot) and confirmed with `astats` after AAC encoding.
- The mandelbrot → gradients cut in `hard_cuts.mp4` scores only ≈ 0.25 on
  ffmpeg's scene metric, which is why the tool's default scene threshold
  is 0.20 (at 0.20, `clean.mp4` still produces zero false-positive cuts).
