#!/usr/bin/env python3
"""merge-gate 격리 안에서 실행되는 진입 파일(§6.5).

사용: python dev-gate/run_tests.py --unit shop-tool=tests.test_orders,tests.test_report
      python dev-gate/run_tests.py --unit run-journal=ALL

`Ran N tests in Xs` / `OK` / `FAILED (failures=a, errors=b)` 마지막 두 줄을
merge-gate의 `parse_test_output`이 읽는다(`evaluator.py` 115~118행).
"""

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from dev_gate.testrun import parse_unit_specs, run_plan  # noqa: E402


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    specs = parse_unit_specs(argv)
    if not specs:
        sys.stderr.write("run_tests.py: --unit <tool>=<tests|ALL> 가 필요하다\n")
        print("Ran 0 tests in 0.000s")
        print("FAILED (failures=0, errors=0)")
        return 2
    root = Path(os.environ.get("MERGE_GATE_SANDBOX") or Path.cwd())
    return run_plan(specs, root=Path.cwd(), python=sys.executable)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001 - 진입 파일이 조용히 죽으면 merge-gate가 0건으로 읽는다
        import traceback

        traceback.print_exc(file=sys.stdout)
        print("Ran 0 tests in 0.000s")
        print("FAILED (failures=0, errors=1)")
        sys.exit(1)
