"""Shared adapter machinery: whitelists, plan execution, report reading."""

import os
import sys

from .. import canon, paths, proc, sandbox
from ..errors import ECError
from ..model import Execution

FORBIDDEN_FLAGS = {
    "-k", "--deselect", "--ignore", "--ignore-glob", "-p", "--override-ini", "-c",
    "--rootdir", "--junitxml", "--collect-only", "--maxfail", "--lf", "--ff", "--sw",
    "-W", "--durations", "-n", "--dist", "--import-mode", "--confcutdir",
    "--noconftest", "-o",
}
SHELL_META = set(";|&$><`\n\r\\")


def _python_tokens():
    tokens = {"python", "python3", os.path.basename(sys.executable)}
    return tokens


def check_common_tokens(argv):
    for token in argv:
        if any(char in SHELL_META for char in token):
            raise ECError("Q_BAD_COMMAND", "shell metacharacter in command: %r" % token)
        if token == ".." or token.startswith("../"):
            raise ECError("Q_BAD_COMMAND", "parent path in command: %r" % token)


def strip_python(argv):
    if not argv:
        raise ECError("Q_BAD_COMMAND", "empty command")
    if argv[0] not in _python_tokens():
        raise ECError("Q_BAD_COMMAND", "command must start with python")
    if len(argv) < 3 or argv[1] != "-m":
        raise ECError("Q_BAD_COMMAND", "command must be [python, -m, <module>, ...]")
    return argv[2], argv[3:]


def reject_flags(args, allowed):
    for token in args:
        if not token.startswith("-"):
            continue
        if token in FORBIDDEN_FLAGS:
            raise ECError("Q_BAD_COMMAND", "forbidden flag: %s" % token)
        if token not in allowed:
            raise ECError("Q_BAD_COMMAND", "flag not allowed: %s" % token)


def not_inside_repo_absolute(token):
    return token.startswith("/") or token.startswith("\\") or (
        len(token) > 1 and token[1] == ":")


def pythonpath_option(bundle):
    entries = list(bundle.pythonpath)
    if not entries:
        return []
    for entry in entries:
        paths.validate_relative(entry)
    return ["-o", "pythonpath=" + os.pathsep.join(entries)]


def prepare_work(sandbox_obj):
    return sandbox_obj.work


def _deliver(sandbox_obj, env, pythonpath_extra):
    return sandbox.build_env(sandbox_obj, pythonpath=pythonpath_extra,
                             run_id=os.path.basename(sandbox_obj.root))


def pythonpath_entries(sandbox_obj, bundle, toolchain, expose_usersite):
    """Directories the child needs on ``PYTHONPATH``.

    Repository paths declared in the bundle go on ``PYTHONPATH`` (not only into
    pytest's ``-o pythonpath``) because ``-p NAME`` is resolved before pytest
    reads ``pythonpath``: a repository-local plugin is otherwise unimportable
    (§8.1, m-3).
    """
    entries = []
    if expose_usersite and toolchain.get("pythonpath"):
        entries.extend(toolchain["pythonpath"])
    for rel in getattr(bundle, "pythonpath", []) or []:
        absolute = os.path.join(sandbox_obj.work, *rel.split("/"))
        if os.path.isdir(absolute) and absolute not in entries:
            entries.append(absolute)
    entries.append(sandbox_obj.runner)
    return entries


def execute_plan(sandbox_obj, plan, bundle, toolchain, timeout_s, expose_usersite):
    """Render and run an exec plan inside the sandbox; return an Execution."""
    nonce = sandbox.make_nonce()
    plan_mode = plan.get("nonce")
    delivery = sandbox.nonce_delivery(
        nonce, plan_mode if plan_mode in ("fd", "handle") else None)
    values = sandbox_obj.render_values()
    values["NONCE_FD"] = delivery.get("handle", "") if delivery["source"] == "fd" else ""
    values["NONCE_HANDLE"] = delivery.get("handle", "") if delivery["source"] == "handle" else ""
    rendered = sandbox.render_plan(plan, values)
    argv = list(rendered["argv"])
    if delivery["source"] == "path":
        argv.extend(delivery["argv"])
    # A token set that does not match the delivery mode leaves an argument with
    # no value (`--ec-nonce-fd` alone), which fails the child's own parser.
    argv = [token for token in argv if token != ""]
    pythonpath_extra = pythonpath_entries(sandbox_obj, bundle, toolchain, expose_usersite)
    env = sandbox.build_env(sandbox_obj, pythonpath=pythonpath_extra,
                            run_id=os.path.basename(sandbox_obj.root))
    for name, value in (plan.get("env") or {}).items():
        env[name] = sandbox._render_token(value, values)
    run_dir = os.path.dirname(plan.get("report_path", "")) if plan.get("report_path") else ""
    os.makedirs(sandbox_obj.run, exist_ok=True)
    # Buffer the nonce into the pipe before starting the child: 32 bytes never
    # block, and the child inherits only the read end.
    if delivery.get("write_fd") is not None:
        os.write(delivery["write_fd"], nonce.encode("ascii"))
        os.close(delivery["write_fd"])
        delivery["write_fd"] = None
    try:
        result = proc.run(argv, cwd=rendered.get("cwd"), env=env,
                          timeout_s=timeout_s, pass_fds=delivery["pass_fds"])
    finally:
        sandbox.close_nonce(delivery)
    execution = Execution(result)
    execution.nonce = nonce
    execution.nonce_source = delivery["source"]
    execution.exec_plan = rendered
    execution.exec_plan_sha256 = canon.sha256_tag(canon.canonical_json(rendered))
    plan_path = os.path.join(sandbox_obj.run, "exec_plan.json")
    canon.atomic_write_json(plan_path, rendered)
    report_path = os.path.join(sandbox_obj.run, "report.json")
    if os.path.exists(report_path):
        execution.report_path = report_path
        with open(report_path, "rb") as handle:
            execution.report_bytes = handle.read()
        execution.report_sha256 = canon.sha256_tag(execution.report_bytes)
        try:
            execution.report = canon.check_document(execution.report_bytes, what="report")
        except ValueError:
            execution.report = None
    if isinstance(execution.report, dict):
        modules = execution.report.get("modules")
        if isinstance(modules, dict):
            execution.modules = modules
    junit_path = os.path.join(sandbox_obj.run, "junit.xml")
    if os.path.exists(junit_path):
        execution.junit_path = junit_path
        with open(junit_path, "rb") as handle:
            execution.junit_bytes = handle.read()
        execution.junit_sha256 = canon.sha256_tag(execution.junit_bytes)
    return execution


def execute_collect(sandbox_obj, collect_plan, toolchain, timeout_s, expose_usersite,
                    bundle=None):
    nonce = sandbox.make_nonce()
    delivery = sandbox.nonce_delivery(nonce)
    values = sandbox_obj.render_values()
    values["NONCE_FD"] = ""
    values["NONCE_HANDLE"] = ""
    rendered = sandbox.render_plan(collect_plan, values)
    argv = [token for token in rendered["argv"] if token != ""]
    pythonpath_extra = pythonpath_entries(sandbox_obj, bundle, toolchain, expose_usersite)
    env = sandbox.build_env(sandbox_obj, pythonpath=pythonpath_extra,
                            run_id=os.path.basename(sandbox_obj.root))
    sandbox.close_nonce(delivery)
    return proc.run(argv, cwd=rendered.get("cwd"), env=env, timeout_s=timeout_s)


def parse_collect_ids(stdout_text):
    ids = []
    for line in stdout_text.splitlines():
        line = line.strip()
        if "::" in line and not line.startswith("=") and " " not in line:
            ids.append(line)
    return sorted(set(ids))
