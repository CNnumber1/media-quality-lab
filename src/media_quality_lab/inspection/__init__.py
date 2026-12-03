"""Run a profile over a directory of videos and produce a :class:`RunReport`.

The profile decides *what* to check; this package decides *how* a resolved
profile becomes an execution: which FFmpeg settings the shared analysis pass
uses, what an asset's verdict is once its checks disagree, and what exit code
the run deserves.

There is deliberately no fallback to ``config/quality_rules.json`` anywhere in
this package. A profile is required, an unreadable profile is an error, and a
rule this build cannot execute is refused before any media is touched.
"""

from media_quality_lab.inspection.plan import (
    AnalysisSettings,
    build_plans,
    detect_capabilities,
    media_summary,
)
from media_quality_lab.inspection.runner import (
    EXIT_CONFIG_ERROR,
    EXIT_INCOMPLETE,
    EXIT_OK,
    EXIT_QUALITY_FAIL,
    InspectionError,
    InspectionOutcome,
    inspect_directory,
)
from media_quality_lab.inspection.verdict import (
    asset_judgement,
    asset_verdict,
    run_judgement,
    run_verdict,
)

__all__ = [
    "EXIT_CONFIG_ERROR",
    "EXIT_INCOMPLETE",
    "EXIT_OK",
    "EXIT_QUALITY_FAIL",
    "AnalysisSettings",
    "InspectionError",
    "InspectionOutcome",
    "asset_judgement",
    "asset_verdict",
    "build_plans",
    "detect_capabilities",
    "inspect_directory",
    "media_summary",
    "run_judgement",
    "run_verdict",
]
