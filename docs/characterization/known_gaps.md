# Known gaps in the current implementation (S1-0 snapshot)

Every item below was observed in the captured run recorded in `manifest.json`.
None of it is a specification. Items marked **fix target** are expected to
disappear during S1; a later refactor that keeps them is a regression only if
`README.md` lists the behaviour as a contract.

Evidence base: `current/video_report.csv`, `current/quality_report.csv`,
`current/anomaly_report.csv`, `current/cli_console.log`, produced from the five
synthetic samples described in `manifest.json`.

## G1 — Freeze detection double counts black segments (**fix target**)

`defective_black_freeze.mp4` was built as 2.5 s pure black + 3.0 s frozen blue
frame + 1.5 s motion. Observed:

```
black_screen_events = [{0.0, 2.52}]
freeze_events       = [{0.0, 2.52}, {2.52, 5.52}]
freeze_total_duration_seconds = 5.52
```

The black segment is also reported as a freeze, so the freeze total is 5.52 s
although only 3.0 s of intent was "a frozen picture". A constant black frame is
both a black interval and a static picture; the current implementation has no
exclusion rule, so the same physical evidence is counted twice under two
categories.

## G2 — Event boundary error is not stated anywhere

Black event 0.00–2.52 s for a constructed 2.5 s segment; container duration
7.04 s for 7.0 s of source. The offsets are consistent with frame-boundary
quantisation at 25 fps (0.04 s per frame) plus container rounding, but no
tolerance is documented, so no downstream consumer knows how exact the time
positions are meant to be.

## G3 — FFmpeg exit codes are not normalised (**fix target**)

`anomaly_report.csv` carries raw process exit codes:

```
audio_only.mp4 : 退出码 4294967274   (= -22 as unsigned 32-bit)
corrupted.mp4  : 退出码 3199971767
```

An unsigned wrap-around value is not a usable diagnosis. It should be mapped to
a stable analysis-failure reason code, with the raw value kept only as
debug detail.

## G4 — Absolute local paths leak into reports (**fix target**)

* `video_report.csv` column `file_path` contains the absolute input path.
* `analysis_error` for `audio_only.mp4` and `corrupted.mp4` embeds the full
  input path and a raw FFmpeg argument dump.

Reports are meant to be shareable artifacts; local paths, usernames and raw
toolchain output should not be in them.

## G5 — Cascading rule failures hide the root cause (**fix target**)

`audio_only.mp4` (no video stream) produces five `FAIL`s:
`video_stream`, `resolution`, `frame_rate`, `video_codec`, `video_bitrate`.
Only the first is the actual defect; the other four are consequences of the
missing stream. Counting them separately inflates the failure count and buries
the real finding.

## G6 — Reports are not traceable (**fix target, delivered by S1-4**)

There is no `run_id`, no input SHA-256, no application/FFmpeg version, no
`profile`/configuration snapshot and no per-analyzer timing. The three CSVs are
written to fixed filenames, so a second run overwrites the first and no two runs
can be compared afterwards.

## G7 — The three reports disagree on which files were processed

Row counts in the captured run: `video_report.csv` 4, `quality_report.csv` 5,
`anomaly_report.csv` 5. `corrupted.mp4` failed probing, so it never reaches the
metadata report, while the other two reports do mention it. No artifact states
the authoritative input list, so a reader cannot tell whether a missing row
means "not processed" or "processed and fine".

## G8 — Blur sampling is too sparse to be evidence

For `defective_black_freeze.mp4` (7.04 s at 25 fps, ~176 frames) the blur
analyzer sampled 1 frame:

```
blur_sampled_frames = 1, blur_score_mean = min = max = 4.704023, metric = FFmpeg blurdetect
```

A single sample cannot represent the clip, and a single identical min/mean/max
gives no hint that the sample was degenerate. The value is still only reported,
never turned into a verdict.

## G9 — No CLI surface and no exit-code semantics (**fix target, delivered by S1-3)**

`main()` takes no arguments and every error branch ends with a bare `return`,
so the process exits 0 whether the batch succeeded, partially failed or failed
completely. Any automation around this CLI has to parse console text.

## G10 — "Could not check" and "checked and failed" share one status

When probing fails, all eight checks are written as `NOT_RUN` and the row is
`overall_status = FAIL`, while `quality_report.csv` also has a separate
`NOT_EVALUATED` status used only for rule-engine crashes. `allowed_extensions`
is in fact decidable without probing (the file is `.mp4`), yet it is reported as
`NOT_RUN`. Three different situations — not applicable, not executed, executed
and failed — are only partially distinguished.

## G11 — Analysis failure still emits zero-valued anomaly fields

Rows with `analysis_status = FAILED` carry
`black_screen_detected = False`, `black_screen_event_count = 0`,
`freeze_* = 0`. Only `analysis_status`/`analysis_error` distinguish "nothing
found" from "never looked". Any consumer that reads the boolean fields alone
will treat an unanalysed file as clean.

## G12 — CI never exercised the real media pipeline (closed in S1-7)

`ci.yml` deliberately did not install FFmpeg, so the integration tests
`pytest.skip`ped in all four matrix jobs. The suite was green while the only tests
that touch a real media file were never executed.

Closed by a dedicated `media-integration` job (Ubuntu, Python 3.12, FFmpeg from
apt) that writes `config/toolchain.local.json` at build time, runs
`pytest -m integration`, and then judges its own JUnit report with
`scripts/check_integration_skips.py`. The four light matrix jobs stay as they were,
so the fast path keeps not needing a media toolchain while the real-media path can
no longer decay into a no-op. `tests/contract/test_ci_media_job.py` pins the job's
properties — FFmpeg installed, configuration step before the suite, gate step
running under `always()` — because each of them is a one-line deletion away from
restoring the original blindness.

## G13 — The hashed input and the analysed bytes may diverge

Nothing records size, mtime or a before/after hash check around analysis. A file
replaced or rewritten mid-run would be reported under the hash of an earlier
version. Either treat inputs as immutable assets, or verify on completion that the
file is unchanged and flag the run when it is not.

## G14 — File name is used as an implicit identity

Two inputs named `video.mp4` living in different sub-directories are currently
told apart only by their absolute path — exactly what must not be published.
Identity should be a run-scoped `asset_id` backed by the content hash plus a
relative display name, not the file name.

## G15 — A `not_applicable` check does not say why it did not run

`ensure_prerequisites()` raises `CheckSkipped` with a code (`NO_AUDIO_STREAM`,
`NO_VIDEO_STREAM`, `FFMPEG_FILTER_MISSING`, …), but `CheckResult` has no field to
carry it: the report records `execution_status = not_applicable` and nothing else.
`error` is reserved for `failed` and rejected by the model for any other status, and
`check_result.v1.schema.json` is `additionalProperties: false`, so the reason is
dropped at the model boundary. A reader cannot tell "this asset has no audio track"
from "this build's FFmpeg lacks `ebur128`" — both surface as the same status and both
make the run `partial`.

Cost is rising with S1-5: seven of the eighteen default-profile checks now depend on an
audio stream, so an audio-less asset produces seven unexplained `not_applicable` rows.
Closing it means an optional `skip_reason` object (`code`, `message`) on `CheckResult`,
a schema revision, and reporting it next to the status in the CLI summary. Not done in
S1-5 because the report contract is frozen at 1.0 and widening it needs its own review.

## Observations that are not defects

* `defective_black_freeze.mp4` reports `duration = 7.04 s` for 7.0 s of source:
  muxing/rounding, expected.
* `small_360p.mp4` and `audio_only.mp4` correctly fail the configured rules;
  `normal_720p.mp4` passes. The rule engine behaves as configured for the
  straightforward cases.
