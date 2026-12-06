"""Qualification: is this bundle a clean failure at base? (§9)"""

import os
import shutil
import tempfile
import time

from . import canon, closure, diffscan, frameworks, inventory, judge, ledger, model, paths, sandbox
from .errors import ECError, exit_code_for


def bundle_digest(bundle):
    return canon.sha256_tag(canon.canonical_json(bundle.normalized()))


def _run_id():
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + os.urandom(3).hex()


def validate_paths(bundle, repo):
    seen = {}
    for raw in bundle.frozen_paths:
        rel = paths.validate_relative(raw)
        if not paths.is_test_path(rel):
            raise ECError("Q_FROZEN_NOT_TEST", "frozen path is not a test: %s" % rel)
        absolute = os.path.join(repo, *rel.split("/"))
        if not os.path.isfile(absolute):
            raise ECError("Q_PATH_INVALID", "frozen path missing: %s" % rel)
        if os.path.islink(absolute) or paths.symlink_components(repo, rel):
            raise ECError("Q_SYMLINK", "frozen path is a symlink: %s" % rel)
        if os.path.getsize(absolute) > 4 * 1024 * 1024:
            raise ECError("Q_FROZEN_TOO_LARGE", "frozen file over 4MiB: %s" % rel)
        seen.setdefault(paths.nfc(rel).casefold(), set()).add(rel)
    for group in seen.values():
        if len(group) > 1:
            raise ECError("Q_PATH_INVALID", "case-colliding frozen paths: %s" % sorted(group))
    for raw in bundle.editable_paths:
        paths.validate_relative(raw, allow_globs=True)
    for raw in bundle.under_test:
        paths.validate_relative(raw, allow_globs=True)
    for raw in bundle.pythonpath:
        rel = paths.validate_relative(raw)
        absolute = os.path.join(repo, *rel.split("/"))
        if not os.path.isdir(absolute):
            raise ECError("Q_PATH_INVALID", "pythonpath dir missing: %s" % rel)
    for item in bundle.exclude_from_freeze:
        paths.validate_relative(item["path"], allow_globs=True)


def check_scope(bundle, repo):
    info = closure.compute(bundle, repo)
    if info["conflicts"]:
        raise ECError("Q_SCOPE_CONFLICT",
                      "test closure files inside editable_paths: %s" % info["conflicts"],
                      {"files": info["conflicts"]})
    editable_files = set()
    for pattern in bundle.editable_paths:
        editable_files.update(closure._files_matching(repo, pattern))
    under = set(info["under_test_files"])
    if not under:
        raise ECError("Q_CONTRACT_INVALID", "under_test matches no files")
    if not under <= editable_files:
        raise ECError("Q_CONTRACT_INVALID",
                      "under_test is not a subset of editable_paths: %s"
                      % sorted(under - editable_files))
    if any(pattern.rstrip("/") in ("**", "*") for pattern in bundle.editable_paths):
        info["warnings"].append("W_WIDE_EDITABLE")
    return info


PYC_IGNORE_SUFFIXES = (".pyc", ".pyo")
PYC_IGNORE_DIRS = ("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
                   ".tox", ".venv", "venv", ".ec-tmp")


def is_generated_path(rel):
    """A file git reports but the harness itself never tracks (audit EC-05).

    Running the tests once writes ``__pycache__`` files; without a matching
    ``.gitignore`` they used to make ``qualify`` fail with ``Q_BASE_DIRTY`` on a
    tree the developer never edited.
    """
    parts = rel.split("/")
    if any(part in PYC_IGNORE_DIRS for part in parts[:-1]):
        return True
    return rel.endswith(PYC_IGNORE_SUFFIXES)


def check_source_clean(repo, bundle, frozen_files):
    changed = diffscan.git_status(repo)
    allowed = set(bundle.frozen_paths) | set(frozen_files) | set(bundle.excluded_paths)
    offending = []
    for entry in changed:
        rel = entry["path"]
        if rel.startswith(".exec-critic/") or rel == ".exec-critic":
            continue
        if is_generated_path(rel):
            continue
        if rel in allowed:
            continue
        if entry.get("orig") and entry["orig"] in allowed and "R" in entry["status"]:
            continue
        offending.append(rel)
    if offending:
        raise ECError("Q_BASE_DIRTY", "working tree has source changes: %s"
                      % sorted(offending)[:10], {"files": sorted(offending)})


def _overlay(work, repo, files):
    for rel in files:
        source = os.path.join(repo, *rel.split("/"))
        if not os.path.isfile(source):
            raise ECError("Q_PATH_INVALID", "overlay file missing: %s" % rel)
        target = os.path.join(work, *rel.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(source, target)


def basic_toolchain():
    import sys

    return {
        "python": "%d.%d.%d" % sys.version_info[:3],
        "implementation": "CPython" if sys.implementation.name == "cpython"
        else sys.implementation.name,
        "platform": sys.platform,
        "pytest": None,
        "pytest_path": None,
        "usersite_exposed": False,
        "pythonpath": [],
        "warnings": [],
    }


def probe_toolchain(bundle, sandbox_obj, repo):
    if bundle.framework != "pytest":
        return basic_toolchain()
    # No environment is handed over: the probe builds its own whitelist env and
    # runs outside the repository (audit E-2).
    return sandbox.toolchain_probe(sandbox_obj, None, os.path.basename(sandbox_obj.root))


def _artifacts_to_state(state_dir, run_id, execution):
    run_dir = os.path.join(state_dir, "runs", run_id)
    os.makedirs(run_dir, exist_ok=True)
    if execution.report_bytes is not None:
        canon.atomic_write_bytes(os.path.join(run_dir, "report.json"), execution.report_bytes)
    if execution.junit_bytes is not None:
        canon.atomic_write_bytes(os.path.join(run_dir, "junit.xml"), execution.junit_bytes)
    with open(os.path.join(run_dir, "stdout.txt"), "wb") as handle:
        handle.write(execution.run_result.stdout)
    with open(os.path.join(run_dir, "stderr.txt"), "wb") as handle:
        handle.write(execution.run_result.stderr)
    canon.atomic_write_json(os.path.join(run_dir, "exec_plan.json"),
                            execution.exec_plan or {})
    return run_dir


def run_once(repo, bundle, base_commit, run_id, sandbox_root, timeout_s=None,
             keep=False, toolchain=None):
    """Materialize base + overlay and execute the bundle once."""
    adapter = frameworks.adapter_for(bundle.framework)
    scope = check_scope(bundle, repo)
    overlay = sorted(set(bundle.frozen_paths) | set(scope["closure"]))
    box = sandbox.Sandbox.create(sandbox_root, run_id)
    try:
        box.install_runner()
        archive_sha = sandbox.materialize_archive(repo, base_commit, box.work)
        _overlay(box.work, repo, overlay)
        links = sandbox.find_links(box.work)
        if links:
            raise ECError("Q_SYMLINK", "sandbox contains links: %s" % links[:5])
        if toolchain is None:
            toolchain = probe_toolchain(bundle, box, repo)
        plan = adapter.build_plan(bundle, timeout_s, nonce=sandbox.nonce_mode())
        execution = frameworks.base.execute_plan(
            box, plan, bundle, toolchain, int(timeout_s or bundle.timeout_s),
            toolchain.get("usersite_exposed", False))
        collect_plan = adapter.collect_plan(bundle)
        collect_ids = None
        if collect_plan:
            collected = frameworks.base.execute_collect(
                box, collect_plan, toolchain, int(timeout_s or bundle.timeout_s),
                toolchain.get("usersite_exposed", False), bundle=bundle)
            collect_ids = adapter.collect_ids(collected.stdout_text)
        execution.required_ids = (collect_ids if collect_ids
                                  else adapter.report_ids(execution.report))
        execution.contract = bundle.contract
        execution.archive_sha256 = archive_sha
        execution.toolchain = toolchain
        return execution
    finally:
        if not keep:
            box.cleanup()


def runtime_scope_conflicts(bundle, execution):
    """Loaded repository modules that the attempt declares editable (§9.7, M-3).

    The static import closure cannot see ``importlib``/``__import__``, so a test
    dependency reached that way would otherwise slip into ``editable_paths`` and
    be weakened by the repair.  The runtime module table closes that gap at
    qualification time.
    """
    under = list(bundle.under_test)
    found = []
    for name, entry in sorted((execution.modules or {}).items()):
        rel = entry.get("path") if isinstance(entry, dict) else None
        if not rel:
            continue
        if rel in bundle.frozen_paths:
            continue
        if paths.matches_any(rel, under):
            continue
        if paths.matches_any(rel, bundle.editable_paths):
            found.append({"module": name, "file": rel})
    return found


def evaluate_once(bundle, execution):
    return judge.evaluate("qualify", execution, bundle.framework,
                          p2p=bundle.p2p, frozen=bundle.frozen_paths,
                          editable=bundle.editable_paths)


def run(repo, bundle_path, base=None, repeat=None, plan_only=False, state_dir=None,
        sandbox_root=None, keep=False, allow_oserror=False):
    repo = os.path.abspath(repo)
    bundle = model.Bundle.load(bundle_path)
    validate_paths(bundle, repo)
    base_ref = base or bundle.base_commit
    base_commit = diffscan.resolve_commit(repo, base_ref)
    if not diffscan.is_ancestor(repo, base_commit):
        pass  # W_BASE_NOT_ANCESTOR is advisory only
    scope = check_scope(bundle, repo)
    check_source_clean(repo, bundle, scope["closure"])
    warnings = list(scope["warnings"])
    if not bundle.contract.get("excludes"):
        warnings.append("W_CONTRACT_NO_EXCLUDES")
    if diffscan.is_ancestor(repo, base_commit) is False:
        warnings.append("W_BASE_NOT_ANCESTOR")

    if plan_only:
        return {
            "command": "qualify",
            "verdict": "PLANNED",
            "code": None,
            "exit_code": 0,
            "attempt_id": bundle.attempt_id,
            "issue_id": bundle.issue_id,
            "base_commit": base_commit,
            "bundle_sha256": bundle_digest(bundle),
            "frozen": len(bundle.frozen_paths),
            "closure": len(scope["closure"]),
            "warnings": warnings,
        }

    root = sandbox_root or tempfile.mkdtemp(prefix="ec-qualify-")
    created_root = sandbox_root is None
    repeat = int(repeat or bundle.repeat)
    executions = []
    try:
        for index in range(repeat):
            run_id = _run_id()
            execution = run_once(repo, bundle, base_commit, run_id, root,
                                 keep=keep)
            execution.run_id = run_id
            executions.append(execution)
        assessments = [evaluate_once(bundle, execution) for execution in executions]
    finally:
        if created_root and not keep:
            paths.safe_rmtree(root)

    first = assessments[0]
    if first["status"] == "qualified":
        conflicts = runtime_scope_conflicts(bundle, executions[0])
        if conflicts:
            raise ECError("Q_SCOPE_CONFLICT",
                          "loaded test dependencies inside editable_paths: %s"
                          % [item["file"] for item in conflicts],
                          {"files": [item["file"] for item in conflicts]})
    if repeat > 1 and first["status"] == "qualified":
        shapes = {(tuple(sorted(item["evidence_ids"])), item["tier"]) for item in assessments}
        if len(shapes) > 1:
            first = dict(first)
            first.update({"status": "rejected", "code": "Q_FLAKY",
                          "reasons": ["Q_FLAKY"]})
    result = {
        "command": "qualify",
        "verdict": ("QUALIFIED" if first["status"] == "qualified" else
                    "INCONCLUSIVE" if first["status"] == "inconclusive" else "REJECTED"),
        "code": first["code"],
        "exit_code": exit_code_for(first["code"]) if first["code"] else 0,
        "attempt_id": bundle.attempt_id,
        "issue_id": bundle.issue_id,
        "base_commit": base_commit,
        "bundle_sha256": bundle_digest(bundle),
        "counts": first["counts"],
        "tier": first["tier"],
        "evidence_ids": first["evidence_ids"],
        "warnings": warnings + first["warnings"],
        "failures": first["failures"],
        "run_id": executions[0].run_id,
        "modules": getattr(executions[0], "modules", {}),
        "assessment": first,
    }
    if state_dir:
        state = ledger.ensure_state(state_dir)
        # m-8: a rejected/inconclusive run keeps its stdout/stderr/exec_plan too,
        # otherwise Q_NO_REPORT can never be explained afterwards (§5, I-05).
        _artifacts_to_state(state, executions[0].run_id, executions[0])
    if state_dir and first["status"] == "qualified":
        state = ledger.ensure_state(state_dir)
        run_dir = os.path.join(state, "runs", executions[0].run_id)
        qualification = {
            "verdict": "QUALIFIED",
            "run_id": executions[0].run_id,
            "report_path": "runs/%s/report.json" % executions[0].run_id,
            "report_sha256": canon.file_sha256_tag(os.path.join(run_dir, "report.json"))
            if os.path.exists(os.path.join(run_dir, "report.json")) else None,
            "junit_path": "runs/%s/junit.xml" % executions[0].run_id
            if os.path.exists(os.path.join(run_dir, "junit.xml")) else None,
            "junit_sha256": canon.file_sha256_tag(os.path.join(run_dir, "junit.xml"))
            if os.path.exists(os.path.join(run_dir, "junit.xml")) else None,
            "exit_code": executions[0].rc,
            "counts_source": "report",
            "counts": first["counts"],
            "failure_tier": first["tier"],
            "evidence_ids": first["evidence_ids"],
            "bundle_sha256": bundle_digest(bundle),
            "toolchain": executions[0].toolchain,
            "collect_ids": getattr(executions[0], "required_ids", []),
            "archive_sha256": getattr(executions[0], "archive_sha256", None),
            "modules": getattr(executions[0], "modules", {}),
        }
        verdict = {
            "schema": "exec-critic.qualification/1",
            "attempt_id": bundle.attempt_id,
            "issue_id": bundle.issue_id,
            "bundle_sha256": qualification["bundle_sha256"],
            "report_sha256": qualification["report_sha256"],
            "junit_sha256": qualification["junit_sha256"],
            "run_id": qualification["run_id"],
            "verdict": "QUALIFIED",
            "qualification": qualification,
        }
        verdict["qualification_hmac"] = ledger.Ledger(state).sign(
            {k: v for k, v in verdict.items() if k != "qualification_hmac"})
        canon.atomic_write_json(os.path.join(run_dir, "verdict.json"), verdict)
        result["qualification"] = qualification
        result["verdict_path"] = os.path.join(run_dir, "verdict.json")
    return result


def run_plan_only(repo, bundle_path):
    return run(repo, bundle_path, plan_only=True)
