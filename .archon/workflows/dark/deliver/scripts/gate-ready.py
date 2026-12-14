"""Deterministic readiness join: certifies review and validation verdicts before flip spend.

Bound inputs (no latch files -- values arrive through `with:` bindings):
- INPUTS_REVIEW_{READY,ACTION}: the eval-corrections verdict.
- INPUTS_VALIDATION_{GREEN,RED_CAUSE}: initial validation outcome.
- INPUTS_CORRECTION_{READY,ACTION}: final correction verdict from corrections loop_group,
  or false/null when skipped.
"""

import os
import sys

review_ready = os.environ.get("INPUTS_REVIEW_READY", "")
review_action = os.environ.get("INPUTS_REVIEW_ACTION", "null")
validation_green = os.environ.get("INPUTS_VALIDATION_GREEN", "false")
validation_red_cause = os.environ.get("INPUTS_VALIDATION_RED_CAUSE", "")
correction_ready = os.environ.get("INPUTS_CORRECTION_READY", "false")
correction_action = os.environ.get("INPUTS_CORRECTION_ACTION", "null")

if review_action == "replan" or correction_action == "replan":
    print(
        "replan required: the review proved that the requested outcome cannot be "
        "completed inside the accepted work order. The pull request remains draft; "
        "see the canonical review report and discovery artifacts.",
        file=sys.stderr,
    )
    sys.exit(1)

if correction_action not in (None, "null", ""):
    if correction_ready == "true" and correction_action == "none":
        print('{"ready":"true"}')
        sys.exit(0)
    else:
        print(
            "not ready: corrections did not achieve clean review and non-introduced validation",
            file=sys.stderr,
        )
        sys.exit(1)
else:
    if review_ready == "true" and review_action == "none" and (
        validation_green == "true" or validation_red_cause != "introduced"
    ):
        print('{"ready":"true"}')
        sys.exit(0)
    else:
        print(
            "not ready: uncorrected failure in initial verification",
            file=sys.stderr,
        )
        sys.exit(1)
