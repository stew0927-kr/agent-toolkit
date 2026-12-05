"""pytest adapter — whitelist, exec plan with the harness guard (§8.1–8.2)."""

import os

from ..errors import ECError
from . import base

ALLOWED_FLAGS = {"-q", "-v", "-x"}


def normalize(bundle):
    command = bundle.test_command
    module, args = base.strip_python(command)
    if module != "pytest":
        raise ECError("Q_BAD_COMMAND", "pytest framework needs [python, -m, pytest, ...]")
    base.check_common_tokens(command)
    base.reject_flags(args, ALLOWED_FLAGS)
    targets = []
    for token in args:
        if token.startswith("-"):
            continue
        if base.not_inside_repo_absolute(token):
            raise ECError("Q_BAD_COMMAND", "absolute path in command: %s" % token)
        targets.append(token)
    if not targets:
        raise ECError("Q_BAD_COMMAND", "pytest command needs a test path or id")
    return targets


def _reject_absolute(token):
    raise ECError("Q_BAD_COMMAND", "absolute path in command: %s" % token)


def plugin_args(bundle):
    out = []
    for name in bundle.pytest_plugins:
        out.extend(["-p", name])
    return out


def build_plan(bundle, timeout_s=None, nonce="fd"):
    targets = normalize(bundle)
    argv = ["${PYTHON}", "-B", "-m", "pytest"] + targets + [
        "-q", "--color=no", "--tb=short", "-p", "no:cacheprovider",
        "--rootdir", "${WORK}", "--junitxml", "${RUN}/junit.xml",
        "-p", "exec_critic_guard", "--ec-report", "${RUN}/report.json",
        "--ec-work", "${WORK}",
    ]
    if nonce == "handle":
        argv.extend(["--ec-nonce-handle", "${NONCE_HANDLE}"])
    elif nonce == "path":
        argv.append("--ec-nonce-path")
    else:
        argv.extend(["--ec-nonce-fd", "${NONCE_FD}"])
    argv.extend(base.pythonpath_option(bundle))
    argv.extend(plugin_args(bundle))
    return {
        "kind": "pytest",
        "argv": argv,
        "cwd": "${WORK}",
        "timeout_s": int(timeout_s or bundle.timeout_s),
        "pythonpath": list(bundle.pythonpath),
        "nonce": nonce,
        "report_path": "${RUN}/report.json",
        "junit_path": "${RUN}/junit.xml",
    }


def collect_plan(bundle, timeout_s=None):
    targets = normalize(bundle)
    argv = ["${PYTHON}", "-B", "-m", "pytest"] + targets + [
        "-q", "--collect-only", "--color=no", "-p", "no:cacheprovider",
        "--rootdir", "${WORK}", "-p", "exec_critic_guard",
    ]
    argv.extend(base.pythonpath_option(bundle))
    argv.extend(plugin_args(bundle))
    return {
        "kind": "pytest-collect",
        "argv": argv,
        "cwd": "${WORK}",
        "timeout_s": int(timeout_s or bundle.timeout_s),
        "pythonpath": list(bundle.pythonpath),
        "nonce": "none",
    }


def collect_ids(stdout_text):
    return base.parse_collect_ids(stdout_text)


def report_ids(report):
    return sorted({test.get("id") for test in (report or {}).get("tests") or []
                   if test.get("id")})


def junit_available(bundle):
    return True
