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

**Measured on the natural corpus (1.2.0 baseline).** The 67 `not_applicable` rows split
into two causes: 63 are `NO_AUDIO_STREAM` (9 audio-less assets × 7 audio/av rules) and 4 are
`MEASUREMENT_UNAVAILABLE` (`sample_peak` / `true_peak` on the two digitally silent assets,
where FFmpeg has no peak level to report). Both codes survive only in the run-level
`warnings` strings — `runner.py` appends `PlanExecution.note` — so any consumer that reads
per-asset or per-rule results sees a bare status. The second cause also shows why the
distinction matters: `MEASUREMENT_UNAVAILABLE` does not mean "this rule does not apply to
this asset", it means "this asset has no signal to measure", and it is the only trace the
silent assets leave in the audio readings (see G18).

**Status: the engineering half is closed; the wording half is a business decision and is
still open.** `CheckResult` now carries `skip_reason` (`code`, `message`), filled from the
`CheckSkipped` / `PrerequisiteUnavailable` exception that produced the skip, so the reason
travels with the per-rule result instead of only in the run-level note. Three properties
keep this additive:

- only `not_applicable` / `blocked` / `unsupported` may carry a reason; the model rejects one
  on a check that ran, so a reason can never contradict a measurement;
- a missing reason stays legal — reports written before the field existed still parse, and
  absence reads as "reason not recorded", not as an error;
- `check_result.v1.schema.json` gained the optional property (it is
  `additionalProperties: false`, so an unregistered field would have failed validation) while
  `schema_version` stays `1.0`: required keys are unchanged, so the change is readable in
  both directions.

Verified by running the default 1.2.0 profile over two synthetic assets (one without an
audio stream, one with a silent AAC stereo track): 11 skips, all 11 carrying a structured
code (`NO_SAMPLED_FRAMES`, `NO_AUDIO_STREAM`, `MEASUREMENT_UNAVAILABLE`), and no
non-skipped check carrying a reason. What this does **not** settle is the vocabulary: the
codes are the existing exception codes, not an agreed taxonomy, and whether
`MEASUREMENT_UNAVAILABLE` should keep sharing a status with "rule does not apply" is the
business question left open. Until that is answered, this remains a better-recorded gap, not
a closed one.

## G16 — `clipping_ratio` and `flat_factor` are blind on lossy containers

Both metrics come from `astats`' `Peak count`: the number of samples sitting exactly at
the maximum value. That population exists in PCM but not after lossy reconstruction. The
same clipped signal measured two ways (3.0 s, 1.5× full scale, pre-clamped to s16):

```
WAV  (PCM s16)  peak 0.000265 dB  peak_count 38553/144000  ratio 0.2677  flat 22.21
M4A  (AAC 192k) peak 0.688 dB     peak_count 1/144384     ratio 7e-06   flat 0.00
```

On AAC the ratio degenerates to `1 / sample_count` and is identical for a really clipped
signal and a merely overloading one (both 7e-06 with 144000 samples). Since short-video
delivery is lossy by definition, this is not "threshold pending" but "metric unusable in
the delivery chain". The working overload signal is `true_peak`: -5.7 dBTP for a 0.5×
reference, +0.7 dBTP hard-clipped, +3.6 dBTP overloaded.

Fix direction: either state `clipping_ratio` as PCM-only in the rule registry, or replace
the clipping rule with a true-peak rule. Not done in S1-5/S1-6 because it changes what the
profile measures, not just a threshold. Evidence and reproduction:
`docs/calibration/event_boundary_measurements.md` §6.

**Status: the first direction is taken, the second is not.** The registry now has a
`measurement_caveats` field and `audio.clipping` declares `pcm_source`
(`rules/registry.py`, explained in `docs/rules-registry.md` §2.4); `profile validate`
prints it as `assumes: pcm_source`. What that fixes is the reading, not the blindness: a
reviewer can no longer take `clipping_ratio` as a universal number, and the contract says
so in machine-readable form. What it does not fix is the delivery chain itself — lossy
assets still get a ratio pinned at `1 / sample_count`, so **clipping on the delivery
container remains undetected**. Replacing the rule with `true_peak` was not done: it
changes what the profile measures and needs a metric decision (which of `true_peak`,
`sample_peak`, or a new overload rule represents clipping), which belongs to the business
side, not to the engineering closeout. `true_peak` is measurable on AAC (see above), so
the option stays open. Until then, `clipping_ratio` must not be used to conclude "not
clipped" for lossy assets.

## G17 — `blackdetect`'s `d` does not filter short segments

`profiles/default.yaml` declares
`video.black_screen.params.min_candidate_duration_seconds: 2.0`, which reads as "black
segments shorter than 2 s are not candidates". On this toolchain the parameter is inert:

```
black segment 0.0333 s -> reported at d = 0.1 / 0.5 / 0.8 / 2.0 / 5.0, same start/end
black segment 0.5000 s -> reported at d = 0.1 / 0.5 / 0.8 / 2.0 / 5.0, same start/end
```

`freezedetect` behaves the opposite way and correctly: `d` is a closed lower bound
(0.5 s reported at d=0.5, dropped at d=0.51; 1.5 s reported at d=1.5, dropped at d=1.51).
So two parameters with the same name in the same profile have different semantics, and
`max_event_count` for black screen counts 0.03 s flashes as events. Either filter in the
checks layer and say so, or stop exposing the parameter.

**Status: the first direction is taken; `profile_version` is now 1.2.0.** The checks layer
drops intervals shorter than `min_candidate_duration_seconds` before measuring, counting,
or judging (`checks/event_checks.py`), so the parameter means the same thing whether
`blackdetect` or `freezedetect` produced the event. What that fixes is the profile's
honesty about its own parameter: the shipped `2.0` is now true rather than decorative, and
a `max_event_count` breach can no longer be triggered by a 0.03 s flash. What it does not
fix is FFmpeg: `blackdetect` still emits every short segment, so the drop happens after
detection rather than inside it — the detector's own `d` stays inert and the run now
records `detected_events` alongside `sub_threshold_events` so the difference is visible
instead of inferred.

Two consequences worth keeping in mind. First, black-screen numbers are not comparable
across the 1.1.0 → 1.2.0 boundary: the same asset can report fewer events at 1.2.0, and
old runs have to be re-run rather than compared. The KoNViD-1k baseline has been re-run
under 1.2.0 (`konvid1k_s1_baseline_v1_2_0`, 2026-12-04): the 200-asset subset goes from
38 black-screen intervals across 6 assets to zero counted events, with all 38 surviving as
`detected_events` / `sub_threshold_events`, while every other measurement stays bit-for-bit
identical — so the blast radius of the change is the event layer and nothing else
(`docs/acceptance/s1-6.md` §11). The same run also shows the floor is not harmless: 2.0 s
exceeds every natural black-screen interval in that subset (max 0.7674 s), so at 1.2.0 the
floor and any single-interval ceiling have to be decided together or the ceiling can never
fire. Second, the floor is a measurement boundary, not a threshold: "shorter than 2 s is not
an event" is still an unratified number inherited from the migrated analyzer defaults, and
`criteria` for both event rules remains `{}`. Evidence and reproduction:
`docs/calibration/event_boundary_measurements.md` §2, `docs/acceptance/s1-6.md` §11.

**The profile layer already refuses the self-defeating combination.** `rules/loader.py`
compares the resolved event floor against `max_single_interval_seconds` and rejects a
profile where the floor is the higher of the two, because short events are dropped before
counting: every event long enough to survive the floor is already short enough to satisfy
the cap, so the rule can only ever pass. The guard works off the descriptor schema rather
than the rule name, and it compares after defaults are merged — a profile that writes only
the cap still gets caught, which is the case that would otherwise load silently and ship a
dead rule:

```
conflict_explicit.yaml → checks[8]: detection threshold min_candidate_duration_seconds=2.0
                         is above max_single_interval_seconds=1.0; every detected event
                         would already pass, so the check can never fail
conflict_default.yaml  → same error, with the floor left to its registry default (2.0 s)
```

(verified 2026-12-04 with `main.py profile validate`; both exit 2, nothing inspected).
Both cases are now pinned by `test_event_floor_above_the_single_interval_cap_is_rejected`
and `test_registry_floor_is_compared_after_defaults_are_merged` in
`tests/contract/test_profile_loader.py`. The guard only prevents an incoherent profile; it
does not make the floor itself ratified, and the two numbers still have to be chosen
together by whoever owns the criteria.

## G18 — A fully silent asset is classified as `leading`

`silence_whole_3s` (3.0 s of silence, threshold -50 dB, min 0.5 s) yields one event with
`position = leading` and a total of 3.008 s — slightly more than the asset itself.
There is no `whole`/`all` position, so "the entire asset has no audio content" has no
direct signal; it can only be inferred from "one silence event covers ~100 % of duration".
This is exactly the question GPT flagged as a business prerequisite ("is a fully silent
asset a violation?") — the current implementation cannot answer it from a dedicated field.

Status: **open, not doc-only closable.** A silence interval that starts at 0 and ends at
the file boundary is semantically both a leading and a trailing silence; reporting only
`leading` means a profile that constrains `max_trailing_seconds` alone passes an asset with
no audio at all. That is the "wrong measurement read as a normal measurement → wrong PASS"
class, so recording it here is not enough by itself.

It also blocks the final closure of S1-5: N2 cannot be signed off while an asset with no
audio at all can pass a profile that only constrains trailing silence. The N2-1 review
accepted the current handling with three limits, all of which still stand: the `leading`
assertion is a **defect-characterisation lock, not correct behaviour**; this page must keep
the "a trailing-only limit passes a fully silent asset" risk and must not mark G18 as
resolved; and the fix has to separate *event position classification* from *criteria
matching semantics*. Double counting the global silence total is not an acceptable
shortcut. `whole` as its own position should be evaluated first, then how it participates
in leading/trailing criteria.

Two tests now pin the behaviour:

* `test_silence_whole_file_is_one_interval_covering_the_file` — the interval must cover
  0 → end and the total must equal the asset length.
* `test_silence_whole_file_position_is_leading_only_known_gap` — a characterization lock:
  it asserts the current `leading`, so any change to position semantics turns red instead
  of drifting silently.

**Natural-corpus evidence (1.2.0 baseline, 2026-12-04).** The blind spot is not
hypothetical: 2 of the 200 KoNViD-1k assets are digitally silent end to end
(`6722692103.mp4`, `7074513729.mp4`; both AAC 44.1 kHz stereo, 8.0 s). They read
`integrated_loudness = -70 LUFS`, `loudness_range = 0`, `clipping_ratio = 0`, and
`audio.silence` reports exactly one interval, 0 → 8.010884 s, with `position = leading`,
`position_known = true` and `unclosed_events = 0` — the same shape as the constructed
`silence_whole_3s` sample, now reproduced on the real corpus at a 1 % rate. Both assets do
end up `verdict = fail`, but only for `video.resolution` (960×540) and `video.bitrate`:
**no finding comes from the absence of audio.** A silent asset that satisfied the delivery
rules would pass a trailing-only silence profile, and nothing in the report would say so.

The same two assets expose a second edge at the G15 boundary: `audio.sample_peak` and
`audio.true_peak` cannot be read at all (the signal is digital silence, so `astats` prints
no peak level), and both checks come out `not_applicable` with
`MEASUREMENT_UNAVAILABLE` instead of as evidence about the asset. The one reading that
would naturally flag a fully silent file is filed as "rule does not apply".

The fix itself is not applied: adding `whole` (or reporting both `leading` and `trailing`)
changes the position enum and which rules fire, and whether a fully silent asset is a
violation is a business call. Scope of the decision to make: position enum + whether the
interval counts against one limit, both limits, or a dedicated one. Until then, any profile
that relies on trailing silence must be treated as blind to fully silent assets.

### The blind spot, reproduced through the verdict (2026-12-04)

The corpus evidence above shows the *reading* is wrong-shaped. This run shows the
*verdict* is wrong, using the ordinary execution path rather than a unit test.

Minimal profile — one rule, one limit, the shape a "no long silent tail" requirement takes:

```yaml
profile_schema_version: "1"
profile_id: trailing_only_probe
profile_version: "1.0.0"
checks:
  - rule_id: audio.silence
    params:
      min_candidate_duration_seconds: 0.5
    criteria:
      max_trailing_seconds: 0.5
```

Input: the 2.0 s digital-silence AAC stereo asset from the G15 smoke set
(`silent_stereo.mp4`). Result on that asset:

```
asset: silent_stereo.mp4 | verdict: pass
  audio.silence: completed pass
  criteria_applied: {"max_trailing_seconds": 0.5,
                     "not_configured": ["max_event_count", "max_internal_seconds",
                                        "max_leading_seconds", "max_total_seconds"]}
  measurement: silence_interval_duration_seconds 1.996916 s
               {"event_index": 1, "position": "leading"}
  measurement: event_count 1 {"measured_intervals": 1, "unclosed_events": 0,
                              "position_known": true}
  findings: []
```

(The same run today also prints `all_silence_intervals_measured: true` inside those
details — see the observation-layer note at the end of this section. The verdict, the
criteria and the position are unchanged.)

A file with no audio content whatsoever is `pass` against the only silence requirement
the profile states, and the report contains no field that says the asset has no audible
content. This is the "wrong measurement read as a normal measurement → wrong PASS" class
in its final form, not merely a naming problem: the interval is real, the duration is
real, the position is the only thing that makes the limit skip it. Note also that the
single interval measures 1.996916 s on a 2.0 s asset — the "one interval covers the whole
file" reading has to be inferred by comparing two numbers, and `event_count` gives no hint.

Any of the three candidate semantics below would change this verdict; which one is correct
is not an engineering question. Recorded for the decision, not chosen:

| Option | What changes | Cost / risk |
| --- | --- | --- |
| New `whole` position | Position enum gains a value; a file-length interval no longer reports as `leading`. | Enum is part of the report contract: old reports never contain it, consumers need a fallback, and whether `whole` is judged by a dedicated criterion or by the existing limits is still a business call. |
| Report one interval as both `leading` and `trailing` | No enum change; both limits see it. | Breaks "one event, one position", and a silence total would double-count the interval — the shortcut N2-1 explicitly rejected. |
| Keep `leading`, expose `covers_whole_asset` | Observation only, no enum change; judgement moves to a new criterion. | Adds a derived flag to the interval details; decides nothing about whether a fully silent file violates delivery rules. |

Until one of these is ratified, a profile that constrains only `max_trailing_seconds`
(and any consumer reading `verdict = pass` from it) is demonstrably blind to fully silent
assets. The characterization lock in
`test_silence_whole_file_position_is_leading_only_known_gap` must stay red-capable: it is
the tripwire that fires when this page is finally acted on.

### Observation layer: "measured" and "not measured" no longer look alike (2026-12-04)

Two observation-only changes were made. Neither touches the position enum, the criteria,
or the verdict; **G18 stays open**, and the three candidate semantics above are still
undecided.

*In the JSON report.* The `audio.silence` `event_count` measurement gains one derived
boolean, `all_silence_intervals_measured` (`unclosed_events == 0`). Details keys were
already free-form inside the 1.0 report schema, so this is additive: old reports still
validate and old readers ignore the key. No criterion reads it — `max_leading_seconds`,
`max_trailing_seconds`, `max_internal_seconds`, `max_total_seconds` and `max_event_count`
are matched exactly as before. It answers "was every silence interval measured?", **not**
"is a fully silent asset a violation?". The video event checks keep their existing details
for now: they already publish `measured_intervals`, `unclosed_events` and
`media_eof_events` side by side, so the same read is possible there without a derived key,
and G18 is an audio-silence question.

*In the human-readable summary.* When the profile runs `audio.silence`, `inspect` prints
one extra line after `findings`:

```
silence_coverage: checks 1 measured_intervals 1 unclosed_events 0
```

This is stdout only — the line is not in `run_report.json`, and it is printed only when at
least one `audio.silence` check actually produced coverage details. A profile without the
rule prints nothing rather than `0 / 0`, because zero counts would read as "measured and
complete".

Re-run of the verdict reproduction above, with the same trailing-only profile and a 2.0 s
digitally silent asset:

```
assets: 1  execution: completed  verdict: pass
verdict_reason: clean
findings: error 0 warning 0 info 0
silence_coverage: checks 1 measured_intervals 1 unclosed_events 0
  measurement: event_count 1 {"measured_intervals": 1, "unclosed_events": 0,
                              "position_known": true,
                              "all_silence_intervals_measured": true}
```

The verdict is still `pass` — the blind spot is now *stated* rather than *fixed*. What the
change buys is that a reader can no longer confuse "silence measured and within limits"
with "silence not measured": an open event at EOF (G19's case) now sets the boolean to
`false` and increments `unclosed_events` in the summary line, while still producing no
finding and no verdict change, because an unmeasured interval cannot be judged against a
limit.

Tests pinning the split: `test_silence_coverage_bool_and_summary_line_do_not_move_the_verdict`
(fully silent asset: `pass` preserved, boolean `true`, summary line present, report still
schema-valid), `test_unmeasured_silence_is_visible_without_becoming_a_finding` (open event:
boolean `false`, `unclosed_events 1`, no finding), and
`test_a_profile_without_the_silence_rule_prints_no_coverage_line` (no `0 / 0`).


## G19 — Events still open at EOF are excluded from total duration

`blackdetect`/`freezedetect` only print an end time when the event closes, so an anomaly
running to the end of the file stays unclosed and carries no duration. Measured:

```
black_eof_0p600 : event_count 1, closed 0, total_duration_seconds 0.0
freeze_eof_0p600: event_count 1, closed 0, total_duration_seconds 0.0
```

Consequence: an asset that is black (or frozen) for its entire length reports 0 s of
accumulated anomaly, so any `max_total_seconds` rule passes it. The count field is right
and the duration field is silently wrong.

**Fixed on the analysis layer, not on the criteria layer.** The analyzer now reads the
`Duration:` header that FFmpeg prints for the input and, for a detector interval without
an end, closes it at that media duration. Each event records how it was closed
(`end_source = detector | media_eof`), and the rule layer keeps the distinction visible:
`event_count` carries `media_eof_events`, and every interval measurement carries its
`end_source` in `details`. Closes with the same semantics for an interval that merely
*looks* zero-length and for a real zero-length one — they are now different things.

What stays unclosed, deliberately: when FFmpeg reports `Duration: N/A`, there is no
honest number to close with, so the interval stays unclosed, carries no duration and is
excluded from criteria — the fix must not invent a measurement. That path is pinned by
`test_open_interval_stays_open_when_media_duration_is_unknown`.

The closure is applied once per event and the accumulated total equals the single
interval's duration, so an EOF event is not counted twice.

Evidence:

* `tests/test_video_analyzer.py` — header parsing (`00:00:03.00`, hours, absent),
  closure at media EOF, freeze EOF not borrowing a length from the `freeze_duration`
  list, unknown-duration fallback.
* `tests/test_event_checks.py` — an EOF-closed interval reaches the interval measurement
  and the criteria instead of being skipped, with `unclosed_events` dropping to 0.
* `tests/integration/test_event_detection_fixtures.py` —
  `test_black_screen_at_eof_is_closed_at_media_end` and
  `test_freeze_at_eof_is_closed_at_media_end` on real FFmpeg output.
* `tests/integration/test_eof_event_criteria.py` — a black run to EOF of 1.5 s under a
  temporary `max_total_seconds: 1.0` produces a finding, `fail` asset, `fail` run and
  exit code 1, with a schema-valid, internally consistent report; two controls below the
  criteria (one closed at EOF, one closed mid-file) stay `pass`, so the new path cannot
  degenerate into "always fires". The 1.0 s value lives only in `tmp_path`: the shipped
  profile keeps empty criteria (its `profile_version` has since moved to `1.2.0` for the
  G17 measurement fix, not for a threshold), and the last test in that module fails if the
  criteria ever change without a decision.

Status: **closed (engineering).** It was a measurement defect, not a threshold question:
the interval now has the duration it always had. No profile, criteria or `profile_version`
changed — a business threshold on accumulated anomaly duration is still N4's to set.

## Observations that are not defects

* `defective_black_freeze.mp4` reports `duration = 7.04 s` for 7.0 s of source:
  muxing/rounding, expected.
* `small_360p.mp4` and `audio_only.mp4` correctly fail the configured rules;
  `normal_720p.mp4` passes. The rule engine behaves as configured for the
  straightforward cases.
