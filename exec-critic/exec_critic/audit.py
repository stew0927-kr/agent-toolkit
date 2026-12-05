"""Static audit — S2~S6 without executing anything (§16.2)."""

import os

from . import bypass, canon, diffscan, inventory, model, paths, verify as verify_mod
from .errors import ECError, exit_code_for


def audit(repo, bundle_path=None, patch=None, strict_warnings=False, state_dir=None):
    repo = os.path.abspath(repo)
    mirror = os.path.join(repo, ".exec-critic", "FROZEN_BUNDLE.json")
    if not os.path.isfile(mirror):
        raise ECError("E_BUNDLE_MISSING", "no .exec-critic/FROZEN_BUNDLE.json")
    manifest = canon.read_json(mirror, what="frozen")
    if canon.bundle_sha256(manifest) != manifest.get("bundle_sha256"):
        raise ECError("E_BUNDLE_TAMPERED", "frozen manifest hash mismatch")
    bundle = (verify_mod.bundle_from_invocation(manifest, bundle_path) if bundle_path
              else verify_mod.bundle_from_manifest(manifest))
    base_commit = (manifest.get("base") or {}).get("commit")
    resolved = diffscan.resolve_commit(repo, base_commit)
    if resolved != base_commit:
        raise ECError("V_BASE_MISMATCH", "base commit changed")

    checks = []
    findings_all = []

    integrity = verify_mod._integrity(manifest, repo)
    checks.append({"id": "S2", "name": "frozen_integrity",
                   "status": "fail" if integrity else "pass", "findings": integrity})
    findings_all.extend(integrity)

    path_findings, changes = verify_mod._paths_check(manifest, repo, base_commit,
                                                     diffscan.changed_paths(repo, base_commit))
    checks.append({"id": "S3", "name": "paths",
                   "status": "fail" if path_findings else "pass", "findings": path_findings})
    findings_all.extend(path_findings)

    inventory_findings, current, inventory_warnings = verify_mod._inventory_check(
        manifest, repo, bundle)
    checks.append({"id": "S4", "name": "config_inventory",
                   "status": "fail" if inventory_findings else "pass",
                   "findings": inventory_findings})
    findings_all.extend(inventory_findings)

    verify_mod._policy_check(manifest, repo)
    bypass_findings = verify_mod._bypass_check(manifest, repo, changes, bundle, current)
    blocked = bypass.block_findings(bypass_findings)
    checks.append({"id": "S5", "name": "bypass_scan",
                   "status": "fail" if blocked else "pass", "findings": bypass_findings})
    findings_all.extend(blocked)

    scope_findings, _ = verify_mod._scope_check(manifest, repo, changes, bundle)
    checks.append({"id": "S6", "name": "scope",
                   "status": "fail" if scope_findings else "pass",
                   "findings": scope_findings})
    findings_all.extend(scope_findings)

    patch_findings = []
    if patch:
        with open(patch, "rb") as handle:
            patch_bytes = handle.read()
        for rel in diffscan.parse_patch_paths(patch_bytes):
            try:
                paths.validate_relative(rel, code="V_PATH_ESCAPE")
            except ECError as exc:
                patch_findings.append({"rule": exc.code, "file": rel})
                continue
            if not (paths.matches_any(rel, bundle.editable_paths)
                    or (paths.is_test_path(rel) and verify_mod.is_collectable_test(rel))):
                patch_findings.append({"rule": "V_OUT_OF_SCOPE", "file": rel})
    checks.append({"id": "S7", "name": "patch_paths",
                   "status": "fail" if patch_findings else "pass",
                   "findings": patch_findings})
    findings_all.extend(patch_findings)

    warnings = [item["rule"] for item in bypass_findings if item.get("severity") == "warn"]
    warnings.extend(inventory_warnings)
    blocks = [item for item in findings_all if item.get("rule")]
    vblocks = [item for item in blocks if not item["rule"].startswith(("B", "C", "D"))
               and not item["rule"].startswith("W_")]
    code = (vblocks[0]["rule"] if vblocks else
            ("V_BYPASS" if blocks else None))
    if code is None and strict_warnings and warnings:
        code = "V_BYPASS"
    verdict = "BLOCK" if code else "OK"
    if code and code.startswith("E_"):
        exit_code = exit_code_for(code)
    elif code:
        exit_code = 1
    else:
        exit_code = 0
    return {
        "command": "audit",
        "verdict": verdict,
        "code": code,
        "exit_code": exit_code,
        "checks": checks,
        "findings": blocks,
        "warnings": warnings,
        "strict_warnings": bool(strict_warnings),
    }


def status(repo, attempt_id=None, state_dir=None):
    from . import ledger

    repo = os.path.abspath(repo)
    state_dir = os.path.abspath(state_dir or ledger.default_state_dir(repo))
    mirror = os.path.join(repo, ".exec-critic", "FROZEN_BUNDLE.json")
    if not os.path.isfile(mirror):
        raise ECError("E_BUNDLE_MISSING", "no frozen bundle in this repository")
    manifest = canon.read_json(mirror, what="frozen")
    attempt = attempt_id or manifest.get("attempt_id")
    book = ledger.Ledger(state_dir)
    integrity = "ok"
    try:
        book.verify(attempt_id=attempt, bundle_sha256=manifest.get("bundle_sha256"))
    except ECError as exc:
        integrity = exc.code
    rounds = book.max_round(attempt)
    last = book.last_verdict(attempt)
    max_rounds = int((manifest.get("policies") or {}).get("max_rounds") or 5)
    exit_code = 0
    if integrity != "ok":
        exit_code = exit_code_for(integrity)
    elif rounds >= max_rounds and (last or {}).get("outcome") != "PASS":
        exit_code = 4
    return {
        "command": "status",
        "attempt_id": attempt,
        "issue_id": manifest.get("issue_id"),
        "bundle_sha256": manifest.get("bundle_sha256"),
        "integrity": integrity,
        "base_commit": (manifest.get("base") or {}).get("commit"),
        "frozen": len(manifest.get("frozen_paths") or []),
        "closure": len(manifest.get("config_closure") or []),
        "rounds": rounds,
        "max_rounds": max_rounds,
        "last": {"outcome": (last or {}).get("outcome"),
                 "code": (last or {}).get("code")},
        "expected_tests": (manifest.get("test") or {}).get("expected_tests"),
        "exit_code": exit_code,
    }
