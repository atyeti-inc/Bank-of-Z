"""Evaluate initial review verdict and validation outcome to decide delivery correction lane."""

import json
import os
import sys


def main() -> int:
    review_ready = os.environ.get("INPUTS_REVIEW_READY", "")
    review_action = os.environ.get("INPUTS_REVIEW_ACTION", "")
    validation_green = os.environ.get("INPUTS_VALIDATION_GREEN", "")
    validation_red_cause = os.environ.get("INPUTS_VALIDATION_RED_CAUSE", "")

    if review_action == "replan":
        print(json.dumps({"ready": False, "action": "replan"}, separators=(",", ":")))
        return 0
    elif review_action == "correct" or (
        validation_green == "false" and validation_red_cause == "introduced"
    ):
        print(json.dumps({"ready": False, "action": "correct"}, separators=(",", ":")))
        return 0
    elif (
        review_ready == "true"
        and review_action == "none"
        and (validation_green == "true" or validation_red_cause in ("inherited", "environment"))
    ):
        print(json.dumps({"ready": True, "action": "none"}, separators=(",", ":")))
        return 0
    else:
        print(
            f"invalid evaluation state: review_ready={review_ready!r}, review_action={review_action!r}, "
            f"validation_green={validation_green!r}, validation_red_cause={validation_red_cause!r}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
