"""unittest adapter — harness-owned runner with a nonce report (§8.3)."""

from ..errors import ECError
from . import base

ALLOWED_FLAGS = {"-s", "-p", "-t", "discover"}


def normalize(bundle):
    command = bundle.test_command
    module, args = base.strip_python(command)
    if module != "unittest":
        raise ECError("Q_BAD_COMMAND", "unittest framework needs [python, -m, unittest, ...]")
    base.check_common_tokens(command)
    if not args:
        raise ECError("Q_BAD_COMMAND", "unittest command needs a test name or discover")
    if args[0] == "discover":
        _check_discover(args[1:])
        return ["discover"] + list(args[1:])
    for token in args:
        if token.startswith("-"):
            raise ECError("Q_BAD_COMMAND", "flag not allowed: %s" % token)
    names = [token for token in args if not token.startswith("-")]
    for name in names:
        if "/" in name or "\\" in name:
            raise ECError("Q_BAD_COMMAND", "unittest name must be dotted: %s" % name)
    if not names:
        raise ECError("Q_BAD_COMMAND", "unittest command needs test names")
    return names


def _check_discover(args):
    allowed = {"-s", "-p", "-t"}
    index = 0
    while index < len(args):
        token = args[index]
        if token.startswith("-"):
            if token not in allowed:
                raise ECError("Q_BAD_COMMAND", "flag not allowed: %s" % token)
            if index + 1 >= len(args):
                raise ECError("Q_BAD_COMMAND", "flag needs a value: %s" % token)
            index += 2
            continue
        index += 1


def build_plan(bundle, timeout_s=None, nonce="fd"):
    targets = normalize(bundle)
    argv = ["${PYTHON}", "-B", "${RUNNER}",
            "--report", "${RUN}/report.json", "--work", "${WORK}"]
    if nonce == "handle":
        argv.extend(["--nonce-handle", "${NONCE_HANDLE}"])
    elif nonce == "path":
        argv.append("--nonce-path")
    else:
        argv.extend(["--nonce-fd", "${NONCE_FD}"])
    for entry in bundle.pythonpath:
        argv.extend(["--path", "${WORK}/" + entry])
    argv.append("--")
    argv.extend(targets)
    return {
        "kind": "unittest",
        "argv": argv,
        "cwd": "${WORK}",
        "timeout_s": int(timeout_s or bundle.timeout_s),
        "pythonpath": list(bundle.pythonpath),
        "nonce": nonce,
        "report_path": "${RUN}/report.json",
    }


def collect_plan(bundle, timeout_s=None):
    return None


def collect_ids(stdout_text):
    return None


def report_ids(report):
    return sorted({test.get("id") for test in (report or {}).get("tests") or []
                   if test.get("id")})
