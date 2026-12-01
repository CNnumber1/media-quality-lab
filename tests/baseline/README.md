# S1-0 Characterization Baseline

This directory freezes *what the current implementation actually does*, so that
the S1 refactor can be compared against a known starting point instead of
against memory.

**The captured CSVs are not a correctness oracle.** They record behaviour,
including behaviour that is wrong. Anything in `known_gaps.md` is *not*
expected to survive into S1; producing it again is a regression only if the
contract below says so.

Everything here was produced from FFmpeg `lavfi` synthesis; no private footage
and no `data/` directory is involved.

```
tests/baseline/
  README.md          this file: design + target behaviour contract
  manifest.json      environment, git HEAD, sample hashes, output hashes
  known_gaps.md      defects of the current implementation, with evidence
  current/           captured CSVs + captured console log
```

Reproduce with:

```
python scripts/capture_baseline.py
```

The script redirects `media_quality_lab.cli` module attributes
(`INPUT_DIR`, `OUTPUT_DIR`, `*_REPORT_PATH`) into a temporary directory, because
the CLI accepts no arguments and hardcodes `data/input` / `data/output`.

## Three layers, and what each one is for

| Layer | Purpose | Where |
|---|---|---|
| Target behaviour contract | The acceptance standard for future refactors. Describes how the system *should* behave, independent of the current implementation. | Section below |
| Current behaviour characterization | Snapshot of today's real output plus the exact environment that produced it. Used to *diff* behaviour before/after a change. | `current/`, `manifest.json` |
| Reviewed golden cases | Small number of hand-verified cases that may be asserted in automated tests. | Candidates listed below, status `pending review` |

Why not byte-for-byte snapshot comparison: `run_id`, timestamps, absolute
paths, FFmpeg version strings, CSV row order and float formatting all change
without any behaviour change, and FFmpeg `lavfi` output is not guaranteed to be
bit-identical across versions/builds. Compare stable semantics instead.

## Target behaviour contract (v0, current feature scope)

Scope: the eight rule checks, black-frame / freeze / blur / signal analysis,
the three CSV reports and batch handling that exist today. S1 additions
(Profile, unified findings, JSON run report, audio analysis) get their own
contract in S1-1.

### CLI

| # | Contract |
|---|---|
| C1 | The CLI scans `data/input` non-recursively for supported extensions. |
| C2 | An empty input directory reports "no videos found" and must not create a report directory. |
| C3 | A missing input directory, or an input path that is a file, produces a clear error and no report. |
| C4 | The process exit code must distinguish success / partial failure / failure. *(Current implementation always exits 0 — target only.)* |
| C5 | Every report states the toolchain versions and the effective configuration actually used. |

### Media parsing

| # | Contract |
|---|---|
| P1 | Every parsed file yields: container/format, duration (seconds), size, overall bit rate, video codec, width, height, frame rate, video bit rate, audio codec, sample rate, channel count, stream presence flags. |
| P2 | Fields that cannot be measured are left empty; they are never filled with a fabricated default. |
| P3 | A file with no video stream parses successfully and is reported as having no video stream — this is not a parse error. |
| P4 | An unparseable file is reported as a parse failure with a reason; it must not abort the batch. |

### Quality rules

| # | Contract |
|---|---|
| R1 | Eight checks run per parsed file: allowed extensions, video stream, resolution, frame rate, duration, audio stream, video codec, video bit rate. |
| R2 | Each check reports its own status, the observed value, the expected value and a human-readable message. |
| R3 | Thresholds come from `config/quality_rules.json`; changing the threshold changes the verdict without touching Python code. |
| R4 | A missing prerequisite (e.g. no video stream) must be reported once at the root cause. Derived checks must report `NOT_APPLICABLE` rather than cascading into extra `FAIL`s. *(Current implementation cascades — target only.)* |
| R5 | A check that could not be executed must not be reported as a pass. |
| R6 | Per-file overall status is derived from the check statuses and must be one of `PASS` / `WARNING` / `FAIL` / `NOT_EVALUATED`. |

### Anomaly analysis

| # | Contract |
|---|---|
| A1 | Black-screen detection reports presence, event count, total duration and per-event start/end/duration in seconds. |
| A2 | Freeze detection reports the same shape. A black segment must be counted as black, not also as a frozen picture. *(Current implementation double counts — target only.)* |
| A3 | Event start/end times are relative to the start of the file, accurate to within one frame at the file's frame rate. |
| A4 | Blur and signal statistics are measurements, not verdicts: they are reported and are not by themselves converted into a quality verdict. |
| A5 | An FFmpeg analysis failure is reported as analysis failure with a normalised reason; it is never reported as "no anomaly found". |

### Reports

| # | Contract |
|---|---|
| O1 | Three reports exist: media metadata, rule-based quality, anomaly analysis. Column semantics, units and empty-value meaning are stable public behaviour. |
| O2 | Report content must not contain absolute local paths or raw toolchain dumps. *(Current implementation leaks them — target only.)* |
| O3 | A failed file appears in every report that covers it; the row set of one report must not silently imply that the file was not processed. |
| O4 | Reports are traceable: schema version, run identity, input hash, toolchain versions and effective configuration. *(Target only; S1-4 delivers it.)* |

### Batch behaviour

| # | Contract |
|---|---|
| B1 | One file's failure never aborts the batch or removes other files' results. |
| B2 | The final summary distinguishes "files that failed to be analysed" from "files that were analysed and found to have problems". |
| B3 | A batch's outcome is reproducible from its artifacts alone (inputs hashes + configuration + output). |

## Current characterization (what was actually captured)

Captured at the git HEAD recorded in `manifest.json`, with the FFmpeg build and
Python version recorded there. Five synthetic samples:

| Sample | Purpose |
|---|---|
| `normal_720p.mp4` | compliant 720p + 1 kHz sine audio |
| `small_360p.mp4` | parseable but violates resolution / fps / audio-presence rules |
| `defective_black_freeze.mp4` | 2.5 s black, 3 s frozen blue frame, 1.5 s motion |
| `audio_only.mp4` | audio stream only, no video stream |
| `corrupted.mp4` | corrupted payload with a `.mp4` extension |

Observed row counts: `video_report.csv` 4 rows, `quality_report.csv` 5 rows,
`anomaly_report.csv` 5 rows. The asymmetry is itself a recorded defect (see
`known_gaps.md` G7).

## Golden case candidates (status: pending review)

These are the only cases that will be asserted in automated tests, and only
after a human confirms the expected behaviour. Until then the column says
`pending`.

| Case | Expected behaviour | Status |
|---|---|---|
| `normal_720p.mp4` | quality verdict `PASS`, no black/freeze findings | pending |
| `defective_black_freeze.mp4` | one black event ≈ 2.5 s at t≈0; one freeze event ≈ 3.0 s following it | pending |
| `audio_only.mp4` | parse succeeds, single root-cause finding "no video stream", analysis failure is reported as failure | pending |
| `corrupted.mp4` | parse failure with reason, analysis failure reported as failure, batch continues | pending |
| empty input directory | "no videos found", no report directory created | pending |

## Comparison rules when refactoring

Compare: presence and meaning of fields, units, finding category/severity, time
positions within one frame, verdict derivation, core metric values within
agreed tolerance.

Do not compare: `run_id`, timestamps, absolute paths, toolchain version strings,
CSV row order, float digit count, sample file hashes across environments.
