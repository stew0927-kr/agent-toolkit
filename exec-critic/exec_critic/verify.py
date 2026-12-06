"""verify — the round gate (§11)."""

import os
import tempfile
import time

from . import (bypass, canon, closure, diffscan, frameworks, inventory, judge, ledger,
               model, objects, paths, qualify, sandbox)
from .errors import ECError, exit_code_for

DEFAULT_MAX_ROUNDS = 5
STAGE_NAMES = {"S2": "frozen_integrity", "S3": "paths", "S4": "config_inventory",
               "S5": "bypass_scan", "S6": "scope", "S7": "run", "S8": "results"}


def load_manifest(repo, state_dir, attempt_id):
    mirror = os.path.join(repo, ".exec-critic", "FROZEN_BUNDLE.json")
    authority = os.path.join(state_dir, "bundles", attempt_id, "FROZEN_BUNDLE.json")
    sources = [path for path in (authority, mirror) if os.path.isfile(path)]
    if not sources:
        # "Not frozen yet" is a usage/state gap, not harness tampering (audit
        # EC-04): exit 2 tells the operator to freeze, exit 8 would say the
        # harness was rewritten.
        raise ECError("E_NOT_FROZEN", "attempt %s has not been frozen yet" % attempt_id)
    manifests = []
    for source in sources:
        try:
            manifests.append(canon.read_json(source, what="frozen"))
        except (OSError, ValueError) as exc:
            raise ECError("E_BUNDLE_TAMPERED", "cannot read %s: %s" % (source, exc))
    manifest = manifests[0]
    if len(manifests) > 1 and manifests[0] != manifests[1]:
        raise ECError("E_BUNDLE_TAMPERED", "mirror and authority copies differ")
    if manifest.get("schema") != "exec-critic.frozen/1":
        raise ECError("E_BUNDLE_TAMPERED", "bad frozen schema")
    computed = canon.bundle_sha256(manifest)
    if computed != manifest.get("bundle_sha256"):
        raise ECError("E_BUNDLE_TAMPERED", "bundle hash does not match its content")
    if manifest.get("attempt_id") != attempt_id:
        raise ECError("E_BUNDLE_TAMPERED", "bundle belongs to another attempt")
    if manifest.get("state_dir_id") != ledger.repo_key(repo):
        raise ECError("E_STATE_DIR_MISMATCH", "state dir belongs to another repo")
    return manifest


def bundle_from_manifest(manifest):
    data = {
        "schema": "exec-critic.test-bundle/1",
        "issue_id": manifest.get("issue_id"),
        "attempt_id": manifest.get("attempt_id"),
        "base_commit": (manifest.get("base") or {}).get("commit") or "HEAD",
        "framework": (manifest.get("test") or {}).get("framework"),
        "test_command": (manifest.get("test") or {}).get("test_command"),
        "frozen_paths": [entry["path"] for entry in manifest.get("frozen_paths") or []],
        "editable_paths": manifest.get("editable_paths") or ["**"],
        "under_test": manifest.get("under_test") or manifest.get("editable_paths") or ["**"],
        "exclude_from_freeze": manifest.get("exclude_from_freeze") or [],
        "pythonpath": manifest.get("pythonpath") or [],
        "pytest_plugins": manifest.get("pytest_plugins") or [],
        "timeout_s": int((manifest.get("policies") or {}).get("timeout_s") or 300),
        "repeat": int((manifest.get("test") or {}).get("repeat") or 1),
        "behavior_contract": manifest.get("behavior_contract") or {},
    }
    return model.Bundle(data)


def bundle_from_invocation(manifest, bundle_path):
    """The caller's bundle, accepted only when it is the frozen one (§14.2, C-4)."""
    allowed = manifest.get("bundle_digest")
    try:
        bundle = model.Bundle.load(bundle_path)
    except ECError:
        raise
    digest = qualify.bundle_digest(bundle)
    if allowed:
        if digest != allowed:
            raise ECError("E_BUNDLE_TAMPERED",
                          "the supplied bundle is not the frozen bundle", {
                              "expected": allowed, "actual": digest})
        return bundle
    # Manifests written before ``bundle_digest`` existed: reconstruct instead of
    # trusting the caller.
    reconstructed = bundle_from_manifest(manifest)
    if digest != qualify.bundle_digest(reconstructed):
        raise ECError("E_BUNDLE_TAMPERED", "the supplied bundle is not the frozen bundle")
    return bundle


def _frozen_paths(manifest):
    return {entry["path"]: entry for entry in manifest.get("frozen_paths") or []}


def _closure_paths(manifest):
    return {entry["path"]: entry for entry in manifest.get("config_closure") or []}


def _check(checks, identifier, name, status, findings=None, detail=None):
    item = {"id": identifier, "name": name, "status": status}
    if findings:
        item["findings"] = findings
    if detail:
        item["detail"] = detail
    checks.append(item)
    return item


def _integrity(manifest, repo):
    findings = []
    for group in (_frozen_paths(manifest), _closure_paths(manifest)):
        for rel, entry in sorted(group.items()):
            absolute = os.path.join(repo, *rel.split("/"))
            if not os.path.isfile(absolute):
                findings.append({"rule": "V_FROZEN_MISSING", "file": rel,
                                 "message": "frozen file is missing"})
                continue
            if os.path.islink(absolute):
                findings.append({"rule": "V_SYMLINK", "file": rel,
                                 "message": "frozen file became a symlink"})
                continue
            try:
                digest = canon.file_sha256(absolute)
            except OSError as exc:
                # An unreadable frozen file cannot be verified, so it is neither
                # "unchanged" nor skippable (audit E-1).
                findings.append({"rule": "V_FROZEN_UNREADABLE", "file": rel,
                                 "message": "frozen file cannot be read: %s" % exc})
                continue
            if digest != entry.get("sha256"):
                findings.append({"rule": "V_FROZEN_MODIFIED", "file": rel,
                                 "message": "frozen bytes changed"})
                continue
            if os.name == "posix":
                try:
                    stat = os.stat(absolute)
                except OSError as exc:
                    findings.append({"rule": "V_FROZEN_UNREADABLE", "file": rel,
                                     "message": "frozen file cannot be stat'ed: %s" % exc})
                    continue
                mode = "100755" if (stat.st_mode & 0o111) else "100644"
                if mode != entry.get("mode"):
                    findings.append({"rule": "V_FROZEN_MODIFIED", "file": rel,
                                     "message": "frozen mode changed"})
            if int(os.stat(absolute).st_nlink) > int(entry.get("nlink") or 1):
                findings.append({"rule": "W_HARDLINK", "file": rel,
                                 "message": "hard link count grew"})
    return findings


def _paths_check(manifest, repo, base, changes):
    findings = []
    for rel, states in sorted(changes["paths"].items()):
        try:
            normalized = paths.validate_relative(rel, code="V_PATH_ESCAPE")
        except ECError as exc:
            findings.append({"rule": exc.code, "file": rel, "message": exc.message})
            continue
        if normalized != rel:
            findings.append({"rule": "V_PATH_ESCAPE", "file": rel,
                             "message": "path is not normalized"})
        if os.path.islink(os.path.join(repo, *rel.split("/"))):
            findings.append({"rule": "V_SYMLINK", "file": rel,
                             "message": "changed path is a symlink"})
        if rel.startswith(".git/"):
            findings.append({"rule": "V_GIT_INTERNAL", "file": rel,
                             "message": "change inside .git"})
        if rel.startswith(".exec-critic/") and not diffscan.is_harness_owned(rel):
            findings.append({"rule": "E_STATE_TAMPERED", "file": rel,
                             "message": "unexpected change under .exec-critic"})
    all_paths = set(changes["paths"])
    for rel in paths.walk_rel(repo, skip_dirs=(".git", ".exec-critic", "__pycache__"),
                              skip_suffixes=(".pyc", ".pyo"), limit=4000):
        all_paths.add(rel)
    for group in paths.case_collisions(sorted(all_paths)):
        findings.append({"rule": "V_CASE_COLLISION", "file": ", ".join(group),
                         "message": "paths differ only by case"})
    return findings, changes


def _inventory_check(manifest, repo, bundle):
    recorded = manifest.get("config_inventory") or {}
    current = inventory.enumerate_config(repo, inventory.test_dirs_of(bundle.frozen_paths))
    recorded_present = set(recorded.get("present") or [])
    recorded_hashes = recorded.get("hashes") or {}
    new_files = sorted(set(current["present"]) - recorded_present)
    findings = [{"rule": "V_CONFIG_UNDECLARED", "file": rel,
                 "message": "new config/site hook appeared after freeze"} for rel in new_files]
    new_set = set(new_files)
    for rel, digest in sorted(recorded_hashes.items()):
        if rel in new_set:
            continue
        now = current["hashes"].get(rel)
        if now is None:
            findings.append({"rule": "V_CONFIG_MODIFIED", "file": rel,
                             "message": "declared config file disappeared"})
        elif now != digest:
            findings.append({"rule": "V_CONFIG_MODIFIED", "file": rel,
                             "message": "declared config file changed after freeze"})
    warnings = ["W_INVENTORY_DEPTH"] if current.get("truncated") else []
    return findings, current, warnings


def is_collectable_test(rel):
    """A pytest-collectable test file: ``test_*.py`` or ``*_test.py`` (§11.6)."""
    base = rel.replace("\\", "/").split("/")[-1]
    return (base.startswith("test_") and base.endswith(".py")) or base.endswith("_test.py")


def _scope_check(manifest, repo, changes, bundle):
    findings = []
    warnings = []
    frozen = set(_frozen_paths(manifest)) | set(_closure_paths(manifest))
    excluded = set(bundle.excluded_paths)
    editable = bundle.editable_paths
    for rel in sorted(changes["paths"]):
        if diffscan.is_harness_owned(rel) or rel.startswith(".git/"):
            continue
        if rel in frozen:
            continue
        if paths.matches_any(rel, editable):
            continue
        states = changes["paths"].get(rel) or set()
        # Only a *new* collectable test file is tolerated; its evidence is not
        # counted.  Any other file under a test path is a substitute for the
        # frozen material (helpers, packages, conftest) and is out of scope.
        if (paths.is_test_path(rel) and is_collectable_test(rel) and rel not in frozen
                and states & {"added", "untracked"}):
            continue
        if rel in excluded:
            findings.append({"rule": "V_TEST_DEP_CHANGED", "file": rel,
                             "message": "excluded dependency changed"})
            continue
        findings.append({"rule": "V_OUT_OF_SCOPE", "file": rel,
                         "message": "change outside editable_paths"})
    for rel in sorted(changes["deleted"]):
        if rel in frozen:
            findings.append({"rule": "V_FROZEN_MISSING", "file": rel,
                             "message": "frozen file deleted"})
    for orig, new in changes["renames"]:
        if orig in frozen:
            findings.append({"rule": "V_FROZEN_RENAMED", "file": "%s -> %s" % (orig, new),
                             "message": "frozen file renamed"})
    return findings, warnings


def _policy_check(manifest, tree):
    """§12.4 — the allowlist that filters the verdict is pinned at freeze."""
    recorded = (manifest.get("policies") or {}).get("bypass_allowlist_sha256")
    if not recorded:
        return
    current = bypass.allowlist_digest(tree)
    if current != recorded:
        raise ECError("E_POLICY_TAMPERED", "bypass.allowlist.json changed since freeze", {
            "expected": recorded, "actual": current})


def _bypass_check(manifest, repo, changes, bundle, current_inventory):
    frozen = set(_frozen_paths(manifest)) | set(_closure_paths(manifest))
    candidates = set(changes["paths"]) | frozen
    for rel in current_inventory.get("present") or []:
        candidates.add(rel)
    findings = bypass.scan(repo, sorted(candidates),
                           config_candidates=current_inventory.get("present") or [],
                           frozen=frozen, editable=bundle.editable_paths)
    findings = bypass.apply_allowlist(findings, bypass.load_allowlist(repo))
    return findings


def _restore_frozen(manifest, store, work):
    for group in (_frozen_paths(manifest), _closure_paths(manifest)):
        for rel, entry in sorted(group.items()):
            target = os.path.join(work, *rel.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            store.restore(entry["object"], target)


def _frozen_after_run(manifest, work):
    """Frozen bytes that the *test process* changed inside the sandbox (§11.2)."""
    changed = []
    for group in (_frozen_paths(manifest), _closure_paths(manifest)):
        for rel, entry in sorted(group.items()):
            absolute = os.path.join(work, *rel.split("/"))
            if not os.path.isfile(absolute):
                changed.append({"rule": "V_FROZEN_MODIFIED_DURING_RUN", "file": rel,
                                "message": "frozen file disappeared during the run"})
                continue
            try:
                digest = canon.file_sha256(absolute)
            except OSError as exc:
                # A file the test process made unreadable is tampering, not a
                # file to skip: skipping let a chmod-000 rewrite pass (audit E-1).
                changed.append({"rule": "V_FROZEN_UNREADABLE", "file": rel,
                                "message": "frozen file cannot be read after the run:"
                                           " %s" % exc})
                continue
            if digest != entry.get("sha256"):
                changed.append({"rule": "V_FROZEN_MODIFIED_DURING_RUN", "file": rel,
                                "message": "frozen file changed during the run"})
    return changed


def _run_isolated(manifest, bundle, box, state_dir, run_id, patch_path, timeout_s):
    box.install_runner()
    _restore_frozen(manifest, objects.ObjectStore(state_dir), box.work)
    links = sandbox.find_links(box.work)
    if links:
        raise ECError("V_SYMLINK", "sandbox contains links: %s" % links[:5])
    toolchain = manifest.get("toolchain") or qualify.basic_toolchain()
    if bundle.framework == "pytest":
        # The probe runs with the sandbox whitelist environment and an empty
        # working directory, never the caller's environment or the repository
        # (audit E-2).
        probed = sandbox.toolchain_probe(box, None, run_id)
        if probed.get("pytest") and toolchain.get("pytest") and (
                probed["pytest"] != toolchain["pytest"]
                or probed.get("pytest_path") != toolchain.get("pytest_path")):
            raise ECError("E_TOOLCHAIN", "pytest drifted since freeze")
    adapter = frameworks.adapter_for(bundle.framework)
    plan = adapter.build_plan(bundle, timeout_s, nonce=sandbox.nonce_mode())
    execution = frameworks.base.execute_plan(box, plan, bundle, toolchain,
                                             int(timeout_s), toolchain.get(
                                                 "usersite_exposed", False))
    execution.required_ids = []
    execution.contract = bundle.contract
    execution.frozen_tampered = _frozen_after_run(manifest, box.work)
    return execution


def _module_check(manifest, bundle, execution):
    """The frozen test must have run the frozen modules (§11.8, C-1/C-2/M-3)."""
    findings = []
    report = execution.report or {}
    if (bundle.framework in ("pytest", "unittest") and report.get("tests")
            and not execution.modules):
        # A guard-produced report always names the test module it imported.
        # One that claims passing tests and names nothing was not produced by a
        # run — this is the cheap half of the in-process forgery check (§3.3).
        return [{"rule": "V_REPORT_INVALID", "file": "-",
                 "message": "report carries no module resolution table"}]
    allowed = set(_frozen_paths(manifest)) | set(_closure_paths(manifest))
    excluded = set(bundle.excluded_paths)
    for name, entry in sorted((execution.modules or {}).items()):
        rel = entry.get("path") if isinstance(entry, dict) else None
        if not rel:
            # A guard report always names the path; an entry without one is a
            # forged or truncated table, not a module to ignore (audit E-3).
            findings.append({"rule": "V_REPORT_INVALID", "file": "-",
                             "module": name,
                             "message": "module resolution entry has no path"})
            continue
        if rel in allowed or rel in excluded:
            continue
        # ``editable_paths`` is *not* a licence: everything the qualified run
        # loaded (except under_test) was frozen at freeze time, so a module that
        # only appears later is a substitute, however wide the editable pattern
        # is declared (C-1, C-4).
        if paths.matches_any(rel, bundle.under_test):
            continue
        if is_collectable_test(rel):
            continue
        findings.append({"rule": "V_TEST_SUBSTITUTED", "file": rel, "module": name,
                         "message": "the test loaded a module that is not frozen, "
                                    "not declared editable and not a new test file"})
    return findings


def _id_check(manifest, execution, expected):
    frozen = set(_frozen_paths(manifest)) | set(_closure_paths(manifest))
    findings = []
    for item in expected or []:
        identifier = item.get("id") or ""
        if "::" not in identifier:
            continue
        file_part = identifier.split("::")[0].replace("\\", "/")
        if file_part and file_part not in frozen:
            findings.append({"rule": "V_ID_UNMATCHED", "file": file_part,
                             "message": "expected id comes from a file outside the frozen set"})
    return findings


def verify(repo, attempt_id, bundle_path=None, state_dir=None, patch=None, timeout_s=None,
           anchor=None, anchor_outside=None, allow_no_anchor=False, keep=False,
           sandbox_root=None, max_rounds=None, json_path=None):
    repo = os.path.abspath(repo)
    state_dir = os.path.abspath(state_dir or ledger.default_state_dir(repo))
    ledger.ensure_state(state_dir)
    # M-1: rounds are reserved, executed and recorded under one lock, so N
    # parallel verifies cannot all be "round 1" (§13.4, E-06, D13).
    with ledger.StateLock(state_dir, timeout=ledger.LONG_LOCK_SECONDS) as lock:
        return _verify(repo, attempt_id, bundle_path, state_dir, patch, timeout_s,
                       anchor, anchor_outside, allow_no_anchor, keep, sandbox_root,
                       max_rounds, list(lock.warnings))


def _verify(repo, attempt_id, bundle_path, state_dir, patch, timeout_s, anchor,
            anchor_outside, allow_no_anchor, keep, sandbox_root, max_rounds,
            lock_warnings):
    book = ledger.Ledger(state_dir)
    checks = []
    warnings = list(lock_warnings)
    assurance = {
        "isolation_layers": ["archive_or_copy", "copy", "pyc_excluded", "env_whitelist",
                            "timeout_tree_kill", "original_tree_hash", "junit", "nonce",
                            "module_resolution_table"],
        "network": "advisory",
        "toolchain_match": True,
        "report_integrity": "guard_report",
        "nonce_source": "fd",
        "in_process_forgery": "possible",
        "anchor": "state_dir",
        "external_anchor": bool(anchor_outside or anchor),
        "pytest_plugins": [],
        "usersite_exposed": False,
        "patch_mode": bool(patch),
    }

    # -- S0: bundle / ledger / anchor ------------------------------------
    manifest = load_manifest(repo, state_dir, attempt_id)
    bundle = (bundle_from_invocation(manifest, bundle_path) if bundle_path
              else bundle_from_manifest(manifest))
    bundle_sha = manifest["bundle_sha256"]
    anchor_missing = (not os.path.exists(book.anchor_path)
                      or not book.anchor_entries())
    if anchor_missing:
        if not allow_no_anchor:
            raise ECError("E_ANCHOR_MISMATCH", "the anchor chain is missing")
        warnings.append("W_NO_ANCHOR")
        assurance["anchor"] = "none"
    try:
        book.verify(attempt_id=attempt_id, bundle_sha256=bundle_sha)
    except ECError as exc:
        if not allow_no_anchor:
            raise
        warnings.append("W_NO_ANCHOR")
        assurance["anchor"] = "none"
    book.cross_check(attempt_id)
    anchor_ok = True
    if anchor or anchor_outside:
        target = anchor or os.path.join(anchor_outside, "anchor.jsonl")
        if anchor and paths.is_inside(repo, os.path.abspath(anchor)):
            raise ECError("E_ANCHOR_IN_REPO", "anchor must live outside the repository")
        if not os.path.isfile(target):
            if not allow_no_anchor:
                raise ECError("E_ANCHOR_MISMATCH", "anchor file is missing")
            anchor_ok = False
            warnings.append("W_NO_ANCHOR")
            assurance["anchor"] = "none"
        elif not _external_anchor_ok(target, attempt_id, bundle_sha):
            raise ECError("E_ANCHOR_MISMATCH", "anchor does not match this bundle")
    if anchor_ok is False or assurance["anchor"] == "none":
        if not allow_no_anchor:
            raise ECError("E_ANCHOR_MISMATCH", "anchor unavailable")
    _check(checks, "S0", "bundle_ledger_anchor", "pass")

    # The digest of the tree every later verdict is bound to; recorded with each
    # verify entry so a later ``already_done`` can prove the tree has not moved
    # (audit EC-01). Computed once and reused as the pre-run digest.
    tree_before = diffscan.original_tree_digest(repo)
    book.tree_digest = tree_before

    frozen_manifest = _frozen_paths(manifest)
    closure_manifest = _closure_paths(manifest)
    max_allowed = int((manifest.get("policies") or {}).get("max_rounds") or DEFAULT_MAX_ROUNDS)
    if max_rounds is not None:
        max_allowed = min(max_allowed, int(max_rounds))

    last = book.last_verdict(attempt_id)
    reverify_round = None
    if last and last.get("outcome") == "PASS":
        recheck = _pass_still_holds(manifest, repo, state_dir, last, patch,
                                    bundle, sandbox_root, current_tree=tree_before)
        if recheck["ok"]:
            warnings.append(recheck["warning"])
            result = _result("PASS", None, checks, warnings, assurance, attempt_id,
                             bundle_sha, last.get("round", 0), max_allowed)
            result["already_done"] = True
            result["reverified"] = True
            result["tree_sha256"] = tree_before
            return result
        # The recorded PASS no longer describes this tree, or cannot be checked:
        # verify again in the same round instead of returning a stale PASS.
        warnings.append(recheck["warning"])
        reverify_round = int(last.get("round") or 1)

    round_number = reverify_round if reverify_round is not None \
        else book.next_round(attempt_id)
    if reverify_round is None and round_number > max_allowed:
        result = _result("EXHAUSTED", "EXHAUSTED", checks, warnings, assurance,
                         attempt_id, bundle_sha, round_number, max_allowed)
        result["exit_code"] = 4
        return result

    # -- S1: toolchain / base --------------------------------------------
    base_commit = (manifest.get("base") or {}).get("commit")
    resolved = diffscan.resolve_commit(repo, base_commit)
    if resolved != base_commit:
        # §11.9: a base mismatch consumes a round (only S0 tamper, S1 toolchain
        # and usage errors do not).
        _abort(book, attempt_id, "V_BASE_MISMATCH", "base commit changed",
               round_number, max_allowed, bundle_sha)
    if bundle.framework == "pytest":
        probe_box = sandbox.Sandbox.create(sandbox_root or tempfile.mkdtemp(prefix="ec-probe-"),
                                           "probe-" + os.urandom(3).hex())
        try:
            probed = sandbox.toolchain_probe(probe_box, None,
                                             os.path.basename(probe_box.root))
        finally:
            probe_box.cleanup()
        frozen_tc = manifest.get("toolchain") or {}
        if probed.get("pytest") != frozen_tc.get("pytest"):
            raise ECError("E_TOOLCHAIN", "pytest version drifted")
        assurance["toolchain_match"] = True
        assurance["usersite_exposed"] = bool(probed.get("usersite_exposed"))
    _check(checks, "S1", "toolchain_base", "pass")

    run_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + os.urandom(3).hex()
    root = sandbox_root or tempfile.mkdtemp(prefix="ec-verify-")
    created_root = sandbox_root is None
    box = sandbox.Sandbox.create(root, run_id)
    patch_paths = []
    patch_sha = None
    patch_bytes = None
    before = tree_before
    execution = None
    try:
        # -- the tree the checks run against ------------------------------
        if patch:
            with open(patch, "rb") as handle:
                patch_bytes = handle.read()
            patch_sha = canon.sha256_tag(patch_bytes)
            patch_paths = diffscan.parse_patch_paths(patch_bytes)
            patch_states, deleted = diffscan.parse_patch_changes(patch_bytes)
            sandbox.materialize_archive(repo, base_commit, box.work)
            try:
                diffscan.apply_patch(box.work, os.path.abspath(patch))
            except ECError:
                _abort(book, attempt_id, "E_GIT", "the patch does not apply",
                       round_number, max_allowed, bundle_sha)
            changes = {"paths": {rel: set(patch_states.get(rel, ["modified"]))
                                 for rel in patch_paths},
                       "renames": [], "deleted": set(deleted)}
            tree = box.work
        else:
            changes = diffscan.changed_paths(repo, base_commit)
            tree = repo

        # -- S2: frozen integrity ----------------------------------------
        frozen_set = set(frozen_manifest) | set(closure_manifest)
        renamed = [{"rule": "V_FROZEN_RENAMED", "file": "%s -> %s" % (orig, new),
                    "message": "frozen file renamed"}
                   for orig, new in changes["renames"] if orig in frozen_set]
        if renamed:
            return _blocked("S2", renamed, checks, warnings, assurance, attempt_id,
                            bundle_sha, round_number, max_allowed, book)
        findings = _integrity(manifest, tree)
        if findings:
            return _blocked("S2", findings, checks, warnings, assurance, attempt_id,
                            bundle_sha, round_number, max_allowed, book)
        _check(checks, "S2", "frozen_integrity", "pass")

        # -- S3: paths ---------------------------------------------------
        findings, changes = _paths_check(manifest, tree, base_commit, changes)
        if findings:
            return _blocked("S3", findings, checks, warnings, assurance, attempt_id,
                            bundle_sha, round_number, max_allowed, book)
        _check(checks, "S3", "paths", "pass")

        # -- S4: config inventory ----------------------------------------
        findings, current_inventory, inventory_warnings = _inventory_check(manifest, tree, bundle)
        warnings.extend(inventory_warnings)
        if findings:
            return _blocked("S4", findings, checks, warnings, assurance, attempt_id,
                            bundle_sha, round_number, max_allowed, book)
        _check(checks, "S4", "config_inventory", "pass")

        # -- S5: bypass --------------------------------------------------
        _policy_check(manifest, tree)
        findings = _bypass_check(manifest, tree, changes, bundle, current_inventory)
        blocked = bypass.block_findings(findings)
        warnings.extend(item["rule"] for item in findings if item.get("severity") == "warn")
        if blocked:
            return _blocked("S5", blocked, checks, warnings, assurance, attempt_id,
                            bundle_sha, round_number, max_allowed, book)
        _check(checks, "S5", "bypass_scan", "pass", findings or None)

        # -- S6: scope ---------------------------------------------------
        findings, scope_warnings = _scope_check(manifest, tree, changes, bundle)
        warnings.extend(scope_warnings)
        if findings:
            return _blocked("S6", findings, checks, warnings, assurance, attempt_id,
                            bundle_sha, round_number, max_allowed, book)
        _check(checks, "S6", "scope", "pass")

        # -- S7: isolated run -------------------------------------------
        timeout = int((manifest.get("policies") or {}).get("timeout_s") or 300)
        if timeout_s is not None:
            if int(timeout_s) > timeout:
                findings = [{"rule": "V_TIMEOUT_OVERRIDE",
                             "message": "timeout raised above frozen"}]
                return _blocked("S7", findings, checks, warnings, assurance, attempt_id,
                                bundle_sha, round_number, max_allowed, book)
            timeout = int(timeout_s)
        if patch:
            for rel in patch_paths:
                try:
                    paths.validate_relative(rel, code="V_PATH_ESCAPE")
                except ECError as exc:
                    findings = [{"rule": exc.code, "file": rel, "message": exc.message}]
                    return _blocked("S7", findings, checks, warnings, assurance,
                                    attempt_id, bundle_sha, round_number, max_allowed, book)
        else:
            sandbox.copy_tree(repo, box.work)
        try:
            execution = _run_isolated(manifest, bundle, box, state_dir, run_id, patch, timeout)
        except ECError as exc:
            if exc.code in ("V_SYMLINK",):
                return _blocked("S7", [{"rule": exc.code, "message": exc.message}],
                                checks, warnings, assurance, attempt_id, bundle_sha,
                                round_number, max_allowed, book)
            _abort(book, attempt_id, exc.code or "E_SANDBOX", exc.message,
                   round_number, max_allowed, bundle_sha, exc.details)
        after = diffscan.original_tree_digest(repo)
        if before != after:
            _abort(book, attempt_id, "E_ORIGINAL_MUTATED",
                   "the working tree changed during verify", round_number,
                   max_allowed, bundle_sha)
        assurance["nonce_source"] = execution.nonce_source or "fd"
        if execution.nonce_source == "path":
            warnings.append("W_REPORT_FORGERY_RISK")
            assurance["in_process_forgery"] = "possible"
        _check(checks, "S7", "run", "pass" if execution.rc is not None else "fail")
    finally:
        if not keep:
            box.cleanup()
            if created_root:
                paths.safe_rmtree(root)

    # -- S8: results -----------------------------------------------------
    expected = (manifest.get("test") or {}).get("expected_tests") or []
    substituted = _module_check(manifest, bundle, execution)
    if substituted:
        return _blocked("S8", substituted, checks, warnings, assurance, attempt_id,
                        bundle_sha, round_number, max_allowed, book, execution, run_id,
                        patch_sha, expected)
    if execution.frozen_tampered:
        return _blocked("S8", execution.frozen_tampered, checks, warnings, assurance,
                        attempt_id, bundle_sha, round_number, max_allowed, book,
                        execution, run_id, patch_sha, expected)
    unmatched = _id_check(manifest, execution, expected)
    if unmatched:
        return _blocked("S8", unmatched, checks, warnings, assurance, attempt_id,
                        bundle_sha, round_number, max_allowed, book, execution, run_id,
                        patch_sha, expected)
    assessment = judge.evaluate("verify", execution, bundle.framework,
                                expected=expected, p2p=bundle.p2p,
                                frozen=set(frozen_manifest), editable=bundle.editable_paths,
                                expected_shape=(manifest.get("qualification") or {}).get(
                                    "failure_tier"))
    warnings.extend(assessment["warnings"])
    if assessment["status"] != "pass":
        findings = [{"rule": assessment["code"], "file": item}
                    for item in (assessment.get("failures") or assessment.get("missing") or [])]
        _check(checks, "S8", "results", "fail", findings)
        outcome_code = assessment["code"]
        book.prune_runs(attempt_id)
        return _finish("FAIL", outcome_code, checks, warnings, assurance, attempt_id,
                       bundle_sha, round_number, max_allowed, book, execution, run_id,
                       patch_sha, expected, allow_no_anchor)
    _check(checks, "S8", "results", "pass")

    # -- S9: empty fix / PASS --------------------------------------------
    touched = [rel for rel in changes["paths"]
               if paths.matches_any(rel, bundle.editable_paths)]
    touched.extend(rel for rel in patch_paths
                   if paths.matches_any(rel, bundle.editable_paths))
    if not touched:
        _check(checks, "S9", "verdict", "fail",
               [{"rule": "V_EMPTY_FIX", "message": "no source change in editable_paths"}])
        book.prune_runs(attempt_id)
        return _finish("FAIL", "V_EMPTY_FIX", checks, warnings, assurance, attempt_id,
                       bundle_sha, round_number, max_allowed, book, execution, run_id,
                       patch_sha, expected, allow_no_anchor)
    _check(checks, "S9", "verdict", "pass")
    code = "V_UNANCHORED" if assurance["anchor"] == "none" else None
    book.prune_runs(attempt_id)
    return _finish("PASS", code, checks, warnings, assurance, attempt_id, bundle_sha,
                   round_number, max_allowed, book, execution, run_id, patch_sha,
                   expected, allow_no_anchor)


def _external_anchor_ok(path, attempt_id, bundle_sha):
    previous = ledger.GENESIS
    last = None
    with open(path, "rb") as handle:
        for raw in handle:
            if not raw.strip():
                continue
            try:
                import json

                entry = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return False
            if entry.get("prev") != previous:
                return False
            body = {k: v for k, v in entry.items() if k != "anchor_sha256"}
            if entry.get("anchor_sha256") != canon.sha256_tag(canon.canonical_json(body)):
                return False
            previous = entry["anchor_sha256"]
            if entry.get("attempt_id") == attempt_id:
                last = entry
    return bool(last) and last.get("bundle_sha256") == bundle_sha


def _abort(book, attempt_id, code, message, round_number, max_rounds, bundle_sha,
           details=None):
    """Record the consumed round, then raise (§11.9, m-1)."""
    _record(book, attempt_id, "FAIL", code, round_number, max_rounds, bundle_sha)
    raise ECError(code, message, details)


def _blocked(stage, findings, checks, warnings, assurance, attempt_id, bundle_sha,
             round_number, max_rounds, book, execution=None, run_id=None,
             patch_sha=None, expected=None):
    code = findings[0].get("rule", "V_BYPASS")
    if code and code[0] in "BCD":
        code = "V_BYPASS"
    if code.startswith("E_"):
        raise ECError(code, findings[0].get("message", code), {"findings": findings})
    _check(checks, stage, STAGE_NAMES.get(stage, "block"), "fail", findings)
    result = _result("BLOCK", code, checks, warnings, assurance, attempt_id, bundle_sha,
                     round_number, max_rounds, execution, run_id, patch_sha, expected)
    result["findings"] = findings
    entry = _record(book, attempt_id, "FAIL", code, round_number, max_rounds, bundle_sha,
                    patch_sha=patch_sha,
                    junit_sha=execution.junit_sha256 if execution is not None else None)
    result["ledger_seq"] = entry["seq"]
    if execution is not None:
        _persist_execution(book, run_id, execution, result)
    return result


def _persist_execution(book, run_id, execution, result=None):
    """Keep the evidence of a run, whatever the verdict (§5, I-05, m-8)."""
    if not run_id:
        return None
    run_dir = os.path.join(book.state_dir, "runs", run_id)
    os.makedirs(run_dir, exist_ok=True)
    if execution.report_bytes is not None:
        canon.atomic_write_bytes(os.path.join(run_dir, "report.json"),
                                 execution.report_bytes)
    if execution.junit_bytes is not None:
        canon.atomic_write_bytes(os.path.join(run_dir, "junit.xml"),
                                 execution.junit_bytes)
    if execution.exec_plan is not None:
        canon.atomic_write_json(os.path.join(run_dir, "exec_plan.json"),
                                execution.exec_plan)
    if execution.run_result is not None:
        canon.atomic_write_bytes(os.path.join(run_dir, "stdout.txt"),
                                 execution.run_result.stdout)
        canon.atomic_write_bytes(os.path.join(run_dir, "stderr.txt"),
                                 execution.run_result.stderr)
    if result is not None and execution.exec_plan is not None:
        canon.atomic_write_json(os.path.join(run_dir, "verdict.json"), result)
    return run_dir


def _result(verdict, code, checks, warnings, assurance, attempt_id, bundle_sha,
            round_number, max_rounds, execution=None, run_id=None, patch_sha=None,
            expected=None):
    exit_code = exit_code_for(code) if code else 0
    if verdict == "PASS":
        exit_code = 0
    result = {
        "schema": "exec-critic.verify/1",
        "command": "verify",
        "verdict": verdict,
        "code": code,
        "exit_code": exit_code,
        "attempt_id": attempt_id,
        "bundle_sha256": bundle_sha,
        "round": int(round_number),
        "max_rounds": int(max_rounds),
        "rounds_remaining": max(0, int(max_rounds) - int(round_number)),
        "checks": checks,
        "reasons": [code] if code else [],
        "warnings": [item for item in warnings if item],
        "assurance": assurance,
        "run_id": run_id,
        "patch_sha256": patch_sha,
    }
    if execution is not None:
        result["exec_plan_sha256"] = execution.exec_plan_sha256
        result["counts"] = judge._counts(execution.report)
        result["report_sha256"] = execution.report_sha256
        result["junit_sha256"] = execution.junit_sha256
    return result


def _patched_integrity(manifest, repo, state_dir, patch, sandbox_root):
    """Run the frozen-file check on ``base + patch`` without running tests."""
    base_commit = (manifest.get("base") or {}).get("commit") or "HEAD"
    root = tempfile.mkdtemp(prefix="ec-recheck-", dir=sandbox_root or None)
    box = sandbox.Sandbox.create(root, "recheck-" + os.urandom(3).hex())
    try:
        sandbox.materialize_archive(repo, base_commit, box.work)
        diffscan.apply_patch(box.work, os.path.abspath(patch))
        return _integrity(manifest, box.work)
    except ECError:
        return None
    finally:
        box.cleanup()
        paths.safe_rmtree(root)


def _pass_still_holds(manifest, repo, state_dir, last, patch, bundle, sandbox_root,
                      current_tree=None):
    """Cheap revalidation of a recorded PASS (audit EC-01).

    Returns ``{"ok": bool, "warning": str}``. A PASS is served as
    ``already_done`` only when the tree it was judged on is byte-identical to
    the current tree, the frozen set still matches, and the same patch (if any)
    is supplied. Anything else falls back to a full re-verification in the same
    round instead of returning a PASS for a tree that is no longer the one that
    passed.
    """
    recorded_tree = last.get("tree_sha256") or ""
    recorded_patch = last.get("patch_sha256") or ""
    current_patch = ""
    if patch:
        try:
            with open(patch, "rb") as handle:
                current_patch = canon.sha256_tag(handle.read())
        except OSError:
            return {"ok": False, "warning": "W_PASS_STALE"}
    if recorded_patch != current_patch:
        return {"ok": False, "warning": "W_PASS_STALE"}
    if not recorded_tree:
        # Ledgers written before the tree digest existed cannot be rechecked
        # cheaply; verify again rather than trusting an unchecked PASS.
        return {"ok": False, "warning": "W_PASS_UNVERIFIED"}
    if current_tree is None:
        current_tree = diffscan.original_tree_digest(repo)
    if current_tree != recorded_tree:
        return {"ok": False, "warning": "W_PASS_STALE"}
    try:
        _policy_check(manifest, repo)
    except ECError:
        return {"ok": False, "warning": "W_PASS_STALE"}
    if patch:
        findings = _patched_integrity(manifest, repo, state_dir, patch, sandbox_root)
        if findings is None:
            return {"ok": False, "warning": "W_PASS_STALE"}
    else:
        findings = _integrity(manifest, repo)
    if findings:
        return {"ok": False, "warning": "W_PASS_STALE"}
    return {"ok": True, "warning": "W_PASS_REVERIFIED"}


def _record(book, attempt_id, outcome, code, round_number, max_rounds, bundle_sha,
            patch_sha=None, junit_sha=None):
    entry = book.append(kind="verify", attempt_id=attempt_id, outcome=outcome,
                        code=code or "", round_number=round_number,
                        max_rounds=max_rounds, bundle_sha256=bundle_sha,
                        patch_sha256=patch_sha or "", junit_sha256=junit_sha or "",
                        tree_sha256=getattr(book, "tree_digest", "") or "")
    book.anchor_append(attempt_id, entry["seq"], bundle_sha, entry["entry_sha256"])
    return entry


def _finish(verdict, code, checks, warnings, assurance, attempt_id, bundle_sha,
            round_number, max_rounds, book, execution, run_id, patch_sha, expected,
            allow_no_anchor):
    outcome = "PASS" if verdict == "PASS" and not code else "FAIL"
    if verdict == "PASS" and code == "V_UNANCHORED":
        # A PASS without an anchor is not a PASS: it must not be served later as
        # ``already_done`` with exit 0 (§13.3, N5, m-2).
        outcome = "PASS_UNANCHORED"
    entry = _record(book, attempt_id, outcome, code, round_number, max_rounds,
                    bundle_sha, patch_sha=patch_sha,
                    junit_sha=execution.junit_sha256)
    result = _result(verdict, code, checks, warnings, assurance, attempt_id, bundle_sha,
                     round_number, max_rounds, execution, run_id, patch_sha, expected)
    result["ledger_seq"] = entry["seq"]
    _persist_execution(book, run_id, execution, result)
    if code == "V_UNANCHORED":
        result["exit_code"] = 7
    return result
