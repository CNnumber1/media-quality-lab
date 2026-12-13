# VMAF v1 vs v0 + CAMBI (W1)

- toolchain: `ffmpeg version N-129786-g3166f4523b-20261210 Copyright (c) 2000-2026 the FFmpeg developers`
- v0 model: `version=vmaf_v0.6.1`, v1 model: `version=vmaf_v1.0.16_3d0h`
- points: 24 (success 24)

## Per-rung means (6 sources x 1 rung)

| rung kbps | points | VMAF v0 | VMAF v1 (8-bit) | VMAF v1 (10-bit) | delta v1(10b)-v0 | CAMBI mean |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1500 | 6 | 66.019 | 64.400 | 63.171 | -2.848 | 2.697 |
| 1000 | 6 | 62.706 | 61.920 | 60.724 | -1.982 | 2.508 |
| 600 | 6 | 56.961 | 57.677 | 56.562 | -0.399 | 2.246 |
| 300 | 6 | 46.505 | 49.675 | 48.632 | +2.127 | 1.472 |

## Notes

- delta columns are the model effect, measured on one pinned FFmpeg build; the legacy published `konvid_ladder_v1` numbers stay untouched in their own directory.
- CAMBI is measured standalone (default configuration) in run A; VMAF v1 also reports its internal high-resolution CAMBI feature in the `cambi_v1_model_*` columns.
