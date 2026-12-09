"""Command-line entry point.

The command surface is deliberately small, and every inspection goes through a
named profile:

* ``inspect --profile P`` - runs ``P`` over the input directory and writes
  ``reports/<run_id>/run_report.json``. This is the only way to inspect media.
* ``profile validate P`` - reads ``P`` and prints how it would run. It never
  invokes FFmpeg and never reads a video.
* ``export-ladder`` - measures every rung of the HEVC bitrate ladder against the
  lossless reference and writes the rung table plus a condensed ladder summary.
  This is an experiment, not an inspection: it decodes and it takes minutes.
* ``export-contract`` - exports the already-measured RD points as a versioned
  contract a downstream project can consume. It measures nothing and decodes
  nothing, so it is safe to run anywhere.

Running with no subcommand is a usage error rather than an implicit batch run.
The legacy batch pipeline - which read ``config/quality_rules.json`` and wrote
three CSVs - was retired in S1-3.3, so the executed rule set is always a file
somebody named on the command line. The library pieces it used (probing,
anomaly analysis, scanning) are still public; only the hard-coded entry point
is gone.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from .commands.export_contract import run_export_contract
from .commands.export_ladder import DEFAULT_MODEL, run_export_ladder
from .commands.inspect import run_inspect
from .commands.profile import run_validate
from .inspection.runner import EXIT_CONFIG_ERROR
from .paths import INPUT_DIR, OUTPUT_DIR

NO_COMMAND_HINT = (
    "media-quality-lab: no command given\n"
    "  inspect a directory with an explicit profile:\n"
    "      media-quality-lab inspect --profile profiles/default.yaml\n"
    "  check a profile without decoding any media:\n"
    "      media-quality-lab profile validate <profile>\n"
    "  measure the HEVC bitrate ladder:\n"
    "      media-quality-lab export-ladder\n"
    "  publish the RD points as a cross-project contract:\n"
    "      media-quality-lab export-contract\n"
    "  see every option:\n"
    "      media-quality-lab --help"
)


def build_parser() -> argparse.ArgumentParser:
    """The command surface, in one place so ``--help`` cannot drift from reality."""
    parser = argparse.ArgumentParser(
        prog="media-quality-lab",
        description=(
            "Inspect upload-ready videos against an explicit quality profile, plus "
            "configuration tooling that never decodes media."
        ),
        epilog=(
            "There is no implicit batch command and no default profile: inspection only "
            "runs when --profile is given. Commands that only read configuration never "
            "invoke FFmpeg or FFprobe."
        ),
    )
    subcommands = parser.add_subparsers(dest="command", metavar="COMMAND")

    profile = subcommands.add_parser(
        "profile",
        help="work with quality profiles (configuration only, no media)",
    )
    profile_commands = profile.add_subparsers(
        dest="profile_command",
        metavar="COMMAND",
        required=True,
    )

    validate = profile_commands.add_parser(
        "validate",
        help="check that a profile can be executed, and show how it would run",
        description=(
            "Run the three profile loading stages (parse, schema, semantic) and print the "
            "resolved profile: which rules run, the effective parameters including registry "
            "defaults, the criteria and severity in force, and both hashes. Exit code 0 means "
            "the profile is executable as written; 2 means it is not."
        ),
    )
    validate.add_argument(
        "profile",
        metavar="PROFILE",
        help="path to a profile file (.yaml or .json)",
    )

    inspect = subcommands.add_parser(
        "inspect",
        help="run a profile over the input directory and write a JSON run report",
        description=(
            "Execute every check in the given profile against the videos in the input "
            "directory and write reports/<run_id>/run_report.json. The profile is the only "
            "source of which rules run; there is no fallback configuration document and no "
            "default profile. Exit codes: 0 clean, 1 inspected and failed, 2 command or "
            "profile error (or empty input), 3 inspection did not complete."
        ),
    )
    inspect.add_argument(
        "--profile",
        metavar="PROFILE",
        required=True,
        help="path to the profile to execute (.yaml or .json); required, no default",
    )
    inspect.add_argument(
        "--input",
        metavar="DIR",
        default=None,
        help=f"directory to scan for videos (default: {INPUT_DIR})",
    )
    inspect.add_argument(
        "--output",
        metavar="DIR",
        default=None,
        help=f"directory to write run reports into (default: {OUTPUT_DIR})",
    )
    inspect.add_argument(
        "--run-id",
        metavar="ID",
        default=None,
        help="identifier for this run; defaults to a UTC timestamp",
    )

    ladder = subcommands.add_parser(
        "export-ladder",
        help="measure every rung of the bitrate ladder and write the reports",
        description=(
            "Measure the encoded rungs named by the ladder manifest against the lossless "
            "reference: PSNR, SSIM and VMAF over every frame, plus the bitrate the container "
            "actually carries. Writes quality_ladder_report.json/.csv and ladder_summary.json "
            "into an empty output directory; a previous run is never overwritten. No quality "
            "threshold is applied here - this command measures, a profile decides. Exit codes: "
            "0 every rung measured, 1 a rung failed measurement, 2 the request could not be "
            "honoured."
        ),
    )
    ladder.add_argument(
        "--manifest",
        metavar="FILE",
        default=None,
        help="ladder manifest listing the encoded rungs (default: data/experiments/"
        "hevc_ladder_manifest.json)",
    )
    ladder.add_argument(
        "--reference",
        metavar="FILE",
        default=None,
        help="lossless reference every rung is compared against (default: data/reference/"
        "reference_720p_ffv1.mkv)",
    )
    ladder.add_argument(
        "--output",
        metavar="DIR",
        default=None,
        help="directory for the reports; must be empty or absent (default: data/experiments/"
        "quality_metrics/hevc_ladder_v1)",
    )
    ladder.add_argument(
        "--model",
        metavar="MODEL",
        default=DEFAULT_MODEL,
        help=f"libvmaf model to use, pinned so a re-run stays comparable (default: {DEFAULT_MODEL})",
    )
    ladder.add_argument(
        "--expected-frames",
        metavar="N",
        type=int,
        default=None,
        help="frame count every metric must cover; defaults to the manifest's own declaration",
    )

    contract = subcommands.add_parser(
        "export-contract",
        help="publish the measured RD points as a versioned cross-project contract",
        description=(
            "Read the RD point table (one row per sequence x codec x target bitrate), aggregate "
            "it per (codec, target bitrate) and write ladder_contract.json with pinned field "
            "names and units, so a downstream project can consume the encoding side without "
            "knowing this repository's layout. This command measures nothing: it exports numbers "
            "that already exist. Rows whose status is not SUCCESS are skipped and listed, never "
            "guessed. A previous contract is never overwritten without --force, because a "
            "consumer may pin its hash. Exit codes: 0 contract written, 1 no usable row, 2 the "
            "request could not be honoured."
        ),
    )
    contract.add_argument(
        "--points",
        metavar="FILE",
        default=None,
        help="RD point table to read (default: data/experiments/codec_rd_v1/codec_rd_points.csv)",
    )
    contract.add_argument(
        "--output",
        metavar="FILE",
        default=None,
        help="contract file to write (default: data/experiments/codec_rd_v1/ladder_contract.json)",
    )
    contract.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing contract; only pass this when the consumer is re-pinned too",
    )
    return parser


def cli(argv: Sequence[str] | None = None) -> int:
    """Parse subcommands and route them to their implementation.

    Returns the process exit code, so the console-script wrapper and
    ``python -m media_quality_lab`` both report it.
    """
    args = build_parser().parse_args(argv)

    if args.command == "profile":
        return run_validate(args.profile)

    if args.command == "inspect":
        return run_inspect(
            profile_path=args.profile,
            input_dir=args.input,
            output_dir=args.output,
            run_id=args.run_id,
        )

    if args.command == "export-ladder":
        return run_export_ladder(
            manifest=args.manifest,
            reference=args.reference,
            output=args.output,
            model=args.model,
            expected_frames=args.expected_frames,
        )

    if args.command == "export-contract":
        return run_export_contract(
            point_table=args.points,
            output=args.output,
            force=args.force,
        )

    print(NO_COMMAND_HINT, file=sys.stderr)
    return EXIT_CONFIG_ERROR


if __name__ == "__main__":
    raise SystemExit(cli())
