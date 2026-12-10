"""Child stub for integration tests.

Every execution creates one marker file (proof of how many times the child
actually ran). Modes: ok, fail, sleep N, wait-kill (write a PID file, then sleep).
"""

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--markers", required=True)
    parser.add_argument("--mode", default="ok")
    parser.add_argument("--usage", default=None)
    parser.add_argument("--result-effect", default=None,
                        choices=["applied", "none"])
    parser.add_argument("--pid-file", default=None)
    parser.add_argument("--exit", type=int, default=0)
    args = parser.parse_args()

    markers = Path(args.markers)
    markers.mkdir(parents=True, exist_ok=True)
    (markers / uuid.uuid4().hex).write_text("", encoding="utf-8")

    if args.mode.startswith("sleep"):
        time.sleep(float(args.mode.split()[-1]))
    if args.mode == "wait-kill":
        if args.pid_file:
            Path(args.pid_file).write_text(str(os.getpid()), encoding="utf-8")
        time.sleep(120)

    if args.usage:
        with open(os.environ["GS_USAGE_OUT"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"actual_usd": args.usage}) + "\n")
    if args.result_effect:
        with open(os.environ["GS_RESULT_OUT"], "w", encoding="utf-8") as handle:
            json.dump({"effect": args.result_effect, "ref": "ref-" + uuid.uuid4().hex[:8]},
                      handle)
    if args.mode == "fail":
        return 1
    return args.exit


if __name__ == "__main__":
    raise SystemExit(main())
