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
tests/baseline/            (retired in S1-3.3 together with the legacy batch pipeline)
  README.md          this file: design + target behaviour contract
  manifest.json      environment, git HEAD, sample hashes, output hashes
  known_gaps.md      defects of the current implementation, with evidence
  current/           captured CSVs + captured console log
```

> **Retirement note (S1-3.3).** The old batch pipeline that produced these
> captures no longer exists: `scripts/capture_baseline.py`,
> `tests/baseline/current/`, `manifest.json` and their tests were deleted when
> `inspect --profile` replaced it. `README.md` and `known_gaps.md` were moved
> here, under `docs/`, because they are still the record of *why* the current
> report model looks the way it does (see `../architecture.md` §5 and the
> `ExecutionStatus` / `EvaluationStatus` split). The commands below are kept as
> history and can no longer be reproduced — the equivalent evidence today is a
> `run_report.json` from `inspect`.

Reproduce with (historical, no longer runnable):

```text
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

## Target behaviour contract (v0.1, current feature scope)

Scope: the eight rule checks, black-frame / freeze / blur / signal analysis,
the three CSV reports and batch handling that exist today. S1 additions
(Profile, unified findings, JSON run report, audio analysis) get their own
contract in S1-1.

27 clauses in two decision groups, after the review of 2026-12-01:

* **core** - must keep; it decides usability, measurement correctness, failure
  expression or result credibility.
* **adjusted** - the intent survives, but the clause had today's implementation
  baked into it (fixed CSV set, hard-coded rule list, fixed directory) and has
  been rewritten so the contract describes semantics rather than one particular
  build.

The contract deliberately says nothing about *how many CSVs* exist or *which*
directory is scanned: those are implementation choices, not behaviour.

### CLI

| # | Group | Contract |
|---|---|
| C1 | **adjusted** | The CLI scans a configured input directory (default `data/input`) for supported extensions. Whether the scan recurses is a configuration decision, not hard-coded behaviour. |
| C2 | **adjusted** | An empty input directory is reported explicitly as "no input found". An empty batch must never present itself as a pass. Whether an empty run record is written is an implementation detail of the run-record mechanism, not a contract. |
| C3 | **core** | A missing input directory, or an input path that is a file, produces a clear error and no report. |
| C4 | **core** | The process exit code must distinguish success / partial failure / failure. *(Current implementation always exits 0 — target only.)* |
| C5 | **core** | Every run states the toolchain versions and the effective configuration actually used. The values live once in the run context, not repeated per CSV. |

### Media parsing

| # | Group | Contract |
|---|---|
| P1 | **core** | Every parsed file yields: container/format, duration (seconds), size, overall bit rate, video codec, width, height, frame rate, video bit rate, audio codec, sample rate, channel count, stream presence flags. |
| P2 | **core** | Fields that cannot be measured are left empty; they are never filled with a fabricated default. |
| P3 | **core** | A file with no video stream parses successfully and is reported as having no video stream — this is not a parse error. |
| P4 | **core** | An unparseable file is reported as a parse failure with a reason; it must not abort the batch. |

### Quality rules

| # | Group | Contract |
|---|---|
| R1 | **adjusted** | For each parsed file the selected Profile generates the applicable check plan (today: allowed extensions, video stream, resolution, frame rate, duration, audio stream, video codec, video bit rate). Every planned check must end with an explicit execution status and an evaluation result. |
| R2 | **core** | Each check reports its own status, the observed value, the expected value and a human-readable message. |
| R3 | **core** | Thresholds come from `config/quality_rules.json`; changing the threshold changes the verdict without touching Python code. |
| R4 | **core** | A missing prerequisite (e.g. no video stream) must be reported once at the root cause. Derived checks must report `NOT_APPLICABLE` rather than cascading into extra `FAIL`s. *(Current implementation cascades — target only.)* |
| R5 | **core** | A check that could not be executed must not be reported as a pass. |
| R6 | **adjusted** | Execution state and quality verdict are separate: `execution_status` (`completed` / `partial` / `failed`) and `quality_verdict` (`pass` / `warning` / `fail` / `not_evaluated`). One `overall_status` field must not carry both meanings. |

### Anomaly analysis

| # | Group | Contract |
|---|---|
| A1 | **core** | Black-screen detection reports presence, event count, total duration and per-event start/end/duration in seconds. |
| A2 | **core** | Freeze detection reports the same shape. A black segment must be counted as black, not also as a frozen picture. *(Current implementation double counts — target only.)* |
| A3 | **adjusted** | Event intervals use the media timeline in seconds with a half-open `[start, end)` convention, and each result reports the measurement resolution. Full-rate detection has one frame interval of boundary error; sampled detection must declare its sampling step and error range; VFR input uses frame timestamps instead of an assumed constant frame rate. |
| A4 | **core** | Blur and signal statistics are measurements, not verdicts: they are reported and are not by themselves converted into a quality verdict. A Profile may opt in later, once a scenario-specific threshold with human validation exists. |
| A5 | **core** | An FFmpeg analysis failure is reported as analysis failure with a normalised reason; it is never reported as "no anomaly found". |

### Reports

| # | Group | Contract |
|---|---|
| O1 | **adjusted** | One authoritative run report (JSON) holds the machine-readable result set. CSV is an export view of it (media metadata, rule-based quality, anomaly findings). Column semantics, units and empty-value meaning of an export are stable public behaviour; the existence of exactly three CSVs is not. |
| O2 | **core** | Report content must not contain absolute local paths or raw toolchain dumps. *(Current implementation leaks them — target only.)* |
| O3 | **adjusted** | The run report carries the authoritative input manifest (`assets[]`): every discovered file, its processing state and its per-check outcomes. An export that omits a file must never be readable as "the file was not processed". |
| O4 | **core** | Reports are traceable: schema version, run identity, input hash, toolchain versions and effective configuration. *(Target only; S1-4 delivers it.)* |

### Batch behaviour

| # | Group | Contract |
|---|---|
| B1 | **core** | One file's failure never aborts the batch or removes other files' results. |
| B2 | **core** | The final summary distinguishes "files that failed to be analysed" from "files that were analysed and found to have problems". |
| B3 | **adjusted** | Given the input files and matching hashes, the recorded configuration, tool versions and run parameters are sufficient to re-execute the batch and compare results by field semantics and numeric tolerance. Bit-identical re-execution is explicitly not promised: a hash identifies input bytes, it cannot recreate them. |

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
| empty input directory | reported as "no input found"; the empty batch is never presented as a pass | pending |

## Comparison rules when refactoring

Compare: presence and meaning of fields, units, finding category/severity, time
positions within one frame, verdict derivation, core metric values within
agreed tolerance.

Do not compare: `run_id`, timestamps, absolute paths, toolchain version strings,
CSV row order, float digit count, sample file hashes across environments.
