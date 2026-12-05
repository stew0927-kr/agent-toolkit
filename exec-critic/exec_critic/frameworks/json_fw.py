"""json adapter — a script that writes the report itself (§8.4)."""

import posixpath

from .. import paths
from ..errors import ECError
from . import base


def normalize(bundle):
    command = bundle.test_command
    base.check_common_tokens(command)
    if len(command) < 2:
        raise ECError("Q_BAD_COMMAND", "json framework needs [python, script, ...]")
    script = command[1]
    if script.startswith("-"):
        raise ECError("Q_BAD_COMMAND", "json framework needs a script path")
    if command[:2] == ["python", "-m"] or command[1] == "-m":
        raise ECError("Q_BAD_COMMAND", "json framework needs a script, not -m")
    paths.validate_relative(script)
    if not script.endswith(".py"):
        raise ECError("Q_BAD_COMMAND", "json script must be a .py file")
    return [script] + list(command[2:])


def build_plan(bundle, timeout_s=None, nonce="none"):
    parts = normalize(bundle)
    script = parts[0]
    argv = ["${PYTHON}", "-B", "${WORK}/" + script] + parts[1:]
    return {
        "kind": "json",
        "argv": argv,
        "cwd": "${WORK}",
        "timeout_s": int(timeout_s or bundle.timeout_s),
        "pythonpath": list(bundle.pythonpath),
        "nonce": "none",
        "report_path": "${RUN}/report.json",
        "env": {"EXEC_CRITIC_REPORT_PATH": "${RUN}/report.json"},
    }


def collect_plan(bundle, timeout_s=None):
    return None


def collect_ids(stdout_text):
    return None


def report_ids(report):
    return sorted({test.get("id") for test in (report or {}).get("tests") or []
                   if test.get("id")})
