"""Freeze: seal the qualified bundle and its closure (§10)."""

import os
import shutil
import time

from . import (bypass, canon, closure, diffscan, frameworks, inventory, ledger, model, objects,
               paths, qualify, sandbox)
from .errors import ECError, exit_code_for

FROZEN_SCHEMA = "exec-critic.frozen/1"
MIRROR_DIR = ".exec-critic"


def _file_entry(repo, rel, store, auto, reason):
    absolute = os.path.join(repo, *rel.split("/"))
    if not os.path.isfile(absolute):
        raise ECError("Q_PATH_INVALID", "missing file for freeze: %s" % rel)
    if os.path.islink(absolute):
        raise ECError("Q_SYMLINK", "symlink cannot be frozen: %s" % rel)
    with open(absolute, "rb") as handle:
        data = handle.read()
    stat = os.stat(absolute)
    mode = "100755" if (stat.st_mode & 0o111) else "100644"
    return {
        "path": rel,
        "sha256": canon.sha256_hex(data),
        "bytes": len(data),
        "mode": mode,
        "nlink": int(stat.st_nlink),
        "object": store.put(data),
        "auto": bool(auto),
        "reason": reason,
    }


def _allowlist_digest(repo):
    return bypass.allowlist_digest(repo)


def _config_closure(bundle, repo, store, closure_files, frozen_set, runtime_modules=()):
    entries = []
    excluded = set(bundle.excluded_paths)
    test_dirs = inventory.test_dirs_of(bundle.frozen_paths)
    seen = set()
    for rel_dir in [""] + test_dirs:
        candidate = (rel_dir + "/conftest.py") if rel_dir else "conftest.py"
        if os.path.isfile(os.path.join(repo, *candidate.split("/"))):
            seen.add(candidate)
    for rel in sorted(seen):
        if rel in frozen_set or rel in excluded:
            continue
        entries.append(_file_entry(repo, rel, store, True, "conftest"))
    for rel in sorted(closure_files):
        if rel in frozen_set or rel in seen or rel in excluded:
            continue
        entries.append(_file_entry(repo, rel, store, True, "test_dependency"))
    # Modules the qualified run actually loaded from the repository.  The static
    # import closure cannot see ``importlib``/``__import__``, so the runtime table
    # is what makes a dynamically imported oracle frozen too (§10.1, M-3).
    for rel in sorted(set(runtime_modules)):
        if rel in frozen_set or rel in seen or rel in excluded:
            continue
        # ``under_test`` is the subject of the attempt and stays editable; every
        # other module the test actually loaded becomes frozen material, even if
        # the bundle declared a wider editable pattern (M-3).
        if paths.matches_any(rel, bundle.under_test):
            continue
        absolute = os.path.join(repo, *rel.split("/"))
        if not os.path.isfile(absolute) or os.path.islink(absolute):
            continue
        seen.add(rel)
        entries.append(_file_entry(repo, rel, store, True, "runtime_module"))
    for name, reason in (("pytest.ini", "pytest_config"), (".pytest.ini", "pytest_config"),
                         ("pyproject.toml", "pytest_config"), ("setup.cfg", "pytest_config"),
                         ("tox.ini", "pytest_config"), ("sitecustomize.py", "site_hook"),
                         ("usercustomize.py", "site_hook")):
        if name in frozen_set or name in excluded or rel_in(entries, name):
            continue
        if os.path.isfile(os.path.join(repo, name)):
            entries.append(_file_entry(repo, name, store, True, reason))
    return entries


def rel_in(entries, name):
    return any(entry["path"] == name for entry in entries)


def _check_qualification(state_dir, path, bundle_digest):
    if not path:
        raise ECError("E_QUALIFICATION_INVALID", "--no-run requires --qualification")
    real = os.path.realpath(path)
    runs_root = os.path.realpath(os.path.join(state_dir, "runs"))
    try:
        inside = os.path.commonpath([real, runs_root]) == runs_root
    except ValueError:
        inside = False
    if not inside or os.path.basename(real) != "verdict.json":
        raise ECError("E_QUALIFICATION_INVALID",
                      "--qualification must be <state>/runs/<run_id>/verdict.json")
    run_dir = os.path.dirname(real)
    run_id = os.path.basename(run_dir)
    try:
        with open(real, "rb") as handle:
            verdict = canon.check_document(handle.read(), what="qualification")
    except (OSError, ValueError) as exc:
        raise ECError("E_QUALIFICATION_INVALID", str(exc))
    if not isinstance(verdict, dict) or verdict.get("verdict") != "QUALIFIED":
        raise ECError("E_QUALIFICATION_INVALID", "qualification verdict is not QUALIFIED")
    if verdict.get("bundle_sha256") != bundle_digest:
        raise ECError("E_QUALIFICATION_INVALID", "qualification is for another bundle")
    payload = {k: v for k, v in verdict.items() if k != "qualification_hmac"}
    signer = ledger.Ledger(state_dir)
    if not signer.check_signature(payload, verdict.get("qualification_hmac")):
        raise ECError("E_QUALIFICATION_INVALID", "qualification HMAC mismatch")
    report_path = os.path.join(run_dir, "report.json")
    if not os.path.isfile(report_path):
        raise ECError("E_QUALIFICATION_INVALID", "qualification report is missing")
    if canon.file_sha256_tag(report_path) != verdict.get("report_sha256"):
        raise ECError("E_QUALIFICATION_INVALID", "qualification report hash changed")
    qualification = dict(verdict.get("qualification") or {})
    qualification["run_id"] = run_id
    return qualification


def freeze(repo, bundle_path, attempt_id, token_path, state_dir=None, no_run=False,
           qualification_path=None, max_rounds=5, keep=False, sandbox_root=None,
           allow_oserror=False):
    repo = os.path.abspath(repo)
    bundle = model.Bundle.load(bundle_path)
    if attempt_id != bundle.attempt_id:
        raise ECError("E_USAGE", "--attempt must equal bundle.attempt_id")
    qualify.validate_paths(bundle, repo)
    scope = qualify.check_scope(bundle, repo)
    qualify.check_source_clean(repo, bundle, scope["closure"])
    state_dir = os.path.abspath(state_dir or ledger.default_state_dir(repo))
    ledger.ensure_state(state_dir)
    book = ledger.Ledger(state_dir)
    digest = qualify.bundle_digest(bundle)

    with ledger.StateLock(state_dir) as lock:
        token = book.check_token(token_path, bundle.issue_id, bundle.attempt_id)
        if int(token.get("max_rounds") or max_rounds) < int(max_rounds):
            max_rounds = int(token["max_rounds"])

        if qualification_path or no_run:
            qualification = _check_qualification(state_dir, qualification_path, digest)
        else:
            result = qualify.run(repo, bundle_path, state_dir=state_dir, keep=keep,
                                 sandbox_root=sandbox_root,
                                 allow_oserror=allow_oserror)
            if result.get("verdict") != "QUALIFIED":
                raise ECError(result.get("code") or "Q_INCONCLUSIVE",
                              "bundle is not qualified",
                              {"qualify": result})
            qualification = result["qualification"]
        toolchain = qualification.get("toolchain") or qualify.basic_toolchain()
        base_commit = diffscan.resolve_commit(repo, bundle.base_commit)

        adapter = frameworks.adapter_for(bundle.framework)
        exec_plan = adapter.build_plan(bundle, nonce=sandbox.nonce_mode())
        expected_tests = []
        for identifier in qualification.get("evidence_ids") or []:
            expected_tests.append({"id": identifier, "expected": "fail_on_base"})
        for identifier in bundle.p2p:
            if identifier not in [item["id"] for item in expected_tests]:
                expected_tests.append({"id": identifier, "expected": "pass_on_base"})

        store = objects.ObjectStore(state_dir)
        frozen_entries = [_file_entry(repo, rel, store, False, "declared")
                          for rel in bundle.frozen_paths]
        frozen_set = set(bundle.frozen_paths)
        runtime_modules = [entry.get("path") for entry in
                           (qualification.get("modules") or {}).values()
                           if isinstance(entry, dict) and entry.get("path")]
        config_entries = _config_closure(bundle, repo, store, scope["closure"], frozen_set,
                                         runtime_modules)
        config_inventory = inventory.enumerate_config(
            repo, inventory.test_dirs_of(bundle.frozen_paths))

        manifest = {
            "schema": FROZEN_SCHEMA,
            "tool": {"name": "exec-critic", "version": "1.0.0"},
            "issue_id": bundle.issue_id,
            "attempt_id": bundle.attempt_id,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "state_dir_id": ledger.repo_key(repo),
            "base": {
                "commit": base_commit,
                "short": diffscan.short(base_commit),
                "archive_sha256": qualification.get("archive_sha256"),
                "source_clean": True,
            },
            "toolchain": toolchain,
            "test": {
                "framework": bundle.framework,
                "test_command": bundle.test_command,
                "exec_plan": exec_plan,
                "expected_tests": expected_tests,
                "repeat": bundle.repeat,
            },
            "frozen_paths": frozen_entries,
            "config_closure": config_entries,
            "config_inventory": config_inventory,
            "behavior_contract": bundle.contract,
            "under_test": bundle.under_test,
            "editable_paths": bundle.editable_paths,
            "exclude_from_freeze": bundle.exclude_from_freeze,
            "pythonpath": bundle.pythonpath,
            "pytest_plugins": bundle.pytest_plugins,
            "qualification": {
                "verdict": "QUALIFIED",
                "counts": qualification.get("counts"),
                "failure_tier": qualification.get("failure_tier"),
                "evidence_ids": qualification.get("evidence_ids"),
                "junit_sha256": qualification.get("junit_sha256"),
            },
            "policies": {
                "max_rounds": int(max_rounds),
                "timeout_s": bundle.timeout_s,
                "bypass_allowlist_sha256": _allowlist_digest(repo),
                "allow_oserror": bool(allow_oserror),
            },
        }
        head = book.head()
        anchors = book.anchor_entries()
        manifest["ledger_head"] = head["entry_sha256"] if head else ledger.GENESIS
        manifest["anchor_head"] = (anchors[-1]["anchor_sha256"] if anchors
                                   else ledger.GENESIS)
        with open(token_path, "rb") as handle:
            manifest["attempt_token_sha256"] = canon.sha256_hex(handle.read())
        manifest["state_dir_id"] = ledger.repo_key(repo)
        manifest["bundle_digest"] = digest
        manifest["bundle_sha256"] = canon.bundle_sha256(manifest)

        existing_path = os.path.join(state_dir, "bundles", bundle.attempt_id,
                                     "FROZEN_BUNDLE.json")
        if os.path.isfile(existing_path):
            try:
                existing = canon.read_json(existing_path, what="frozen")
            except (OSError, ValueError):
                existing = None
            if existing and existing.get("bundle_sha256") == manifest["bundle_sha256"]:
                return {
                    "command": "freeze",
                    "verdict": "FROZEN",
                    "code": None,
                    "exit_code": 0,
                    "attempt_id": bundle.attempt_id,
                    "bundle_sha256": manifest["bundle_sha256"],
                    "idempotent": True,
                    "anchor_seq": len(anchors),
                }
            raise ECError("E_BUNDLE_EXISTS", "a different bundle is already frozen")

        entry = book.append(kind="freeze", attempt_id=bundle.attempt_id,
                            issue_id=bundle.issue_id, outcome="FROZEN",
                            max_rounds=max_rounds,
                            bundle_sha256=manifest["bundle_sha256"])
        book.anchor_append(bundle.attempt_id, entry["seq"],
                           manifest["bundle_sha256"], entry["entry_sha256"])

        mirror_dir = os.path.join(repo, MIRROR_DIR)
        os.makedirs(mirror_dir, exist_ok=True)
        mirror = os.path.join(mirror_dir, "FROZEN_BUNDLE.json")
        canon.atomic_write_json(mirror, manifest)
        canon.atomic_write_bytes(os.path.join(mirror_dir, "FROZEN_BUNDLE.sha256"),
                                 (manifest["bundle_sha256"] + "\n").encode("ascii"))
        authority = os.path.join(state_dir, "bundles", bundle.attempt_id,
                                 "FROZEN_BUNDLE.json")
        canon.atomic_write_json(authority, manifest)
        return {
            "command": "freeze",
            "verdict": "FROZEN",
            "code": None,
            "exit_code": 0,
            "attempt_id": bundle.attempt_id,
            "bundle_sha256": manifest["bundle_sha256"],
            "frozen": len(frozen_entries),
            "closure": len(config_entries),
            "objects": len(frozen_entries) + len(config_entries),
            "anchor_seq": entry["seq"],
            "mirror": mirror,
            "warnings": scope["warnings"] + lock.warnings,
        }
