"""selftest — replay the frozen corpus through the real pipeline (§16.3)."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time

from . import (canon, freeze as freeze_mod, ledger, model, paths, qualify, sandbox,
               verify as verify_mod)
from .errors import ECError

HERE = os.path.dirname(os.path.abspath(__file__))
CASES_DIR = os.path.join(os.path.dirname(HERE), "evals", "cases")
FROZEN_PATH = os.path.join(os.path.dirname(HERE), "evals", "FROZEN.json")
CATEGORIES = ("weak", "strong", "verify", "tamper", "bypass", "state", "limits")


def case_paths():
    if not os.path.isdir(CASES_DIR):
        return []
    return sorted(os.path.join(CASES_DIR, name) for name in os.listdir(CASES_DIR)
                  if name.endswith(".json"))


def load_cases():
    cases = []
    for path in case_paths():
        with open(path, "rb") as handle:
            cases.append(json.loads(handle.read().decode("utf-8")))
    return cases


def frozen_manifest():
    with open(FROZEN_PATH, "rb") as handle:
        return json.loads(handle.read().decode("utf-8"))


def verify_frozen():
    if not os.path.isfile(FROZEN_PATH):
        raise ECError("E_SCHEMA", "evals/FROZEN.json is missing")
    frozen = frozen_manifest()
    recorded = frozen.get("cases") or {}
    actual = {}
    for path in case_paths():
        rel = os.path.basename(path)
        actual[rel] = canon.file_sha256(path)
    if recorded != actual:
        raise ECError("E_BUNDLE_TAMPERED", "corpus files differ from FROZEN.json")
    return actual


def pytest_available():
    return importlib.util.find_spec("pytest") is not None


def _write(root, rel, text):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Windows 텍스트 모드의 CRLF 변환은 패치·해시 계약을 깨므로 LF로 고정한다.
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _git(root, *args):
    subprocess.run(["git", "-C", root] + list(args), check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


_POSIX_TMP = "/tmp/"


def _localize_temp_paths(value):
    """픽스처의 POSIX ``/tmp/...`` 경로를 이 플랫폼의 임시 디렉터리로 옮긴다.

    동결 케이스 파일은 플랫폼 독립 표기로 ``/tmp``를 쓰는데 Windows에는 ``/tmp``가
    없다(``D:\\tmp``). 파일 내용 안의 같은 문자열까지 바꿔야 픽스처가 만드는
    마커와 그 마커를 보는 테스트 코드가 같은 경로를 가리킨다. POSIX에서는 그대로 둔다.
    """
    if os.name != "nt":
        return value
    root = tempfile.gettempdir().replace("\\", "/").rstrip("/") + "/"
    if isinstance(value, str):
        return value.replace(_POSIX_TMP, root)
    if isinstance(value, list):
        return [_localize_temp_paths(item) for item in value]
    if isinstance(value, dict):
        return {key: _localize_temp_paths(item) for key, item in value.items()}
    return value


def _apply_actions(root, actions):
    for rel, text in (actions.get("write") or {}).items():
        _write(root, rel, text)
    for rel in actions.get("delete") or []:
        target = os.path.join(root, *rel.split("/"))
        if os.path.isdir(target):
            paths.safe_rmtree(target)
        elif os.path.exists(target):
            os.unlink(target)
    for old, new in (actions.get("rename") or {}).items():
        source = os.path.join(root, *old.split("/"))
        target = os.path.join(root, *new.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.replace(source, target)
    for rel, target_path in (actions.get("symlink") or {}).items():
        source = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(source), exist_ok=True)
        if os.path.exists(source):
            os.unlink(source)
        os.symlink(target_path, source)
    for marker in actions.get("remove_markers") or []:
        if os.path.exists(marker):
            os.unlink(marker)
    for marker in actions.get("touch") or []:
        os.makedirs(os.path.dirname(marker) or ".", exist_ok=True)
        with open(marker, "w", encoding="utf-8") as handle:
            handle.write("1")
    if actions.get("git_add"):
        subprocess.run(["git", "-C", root, "add", "-A"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except ECError as exc:
        return {"verdict": "ERROR", "code": exc.code, "exit_code": exc.exit_code,
                "reasons": [exc.code], "warnings": [], "error": exc.message}


def _issue_token(state_dir, bundle, root, max_rounds):
    book = ledger.Ledger(state_dir)
    token = book.issue_token(bundle.issue_id, bundle.attempt_id,
                             max_rounds=max_rounds, approve_new=True)
    token_path = os.path.join(root, "token.json")
    canon.atomic_write_json(token_path, token)
    return token_path


def _merge_bundle(spec):
    data = dict(spec.get("bundle") or {})
    default = {
        "schema": "exec-critic.test-bundle/1",
        "issue_id": "CR-1",
        "attempt_id": "CR-1-a1",
        "base_commit": "HEAD",
        "framework": "unittest",
        "test_command": ["python", "-m", "unittest", "test_orders.TestOrders.test_sum"],
        "frozen_paths": ["tests/test_orders.py"],
        "editable_paths": ["src/shop/orders.py"],
        "under_test": ["src/shop/orders.py"],
        "pythonpath": ["src", "tests"],
        "timeout_s": 30,
        "repeat": 1,
        "behavior_contract": {
            "schema": "exec-critic.contract/1",
            "requirement": "total returns the sum of the numbers",
            "observable": ["return_value"],
            "must_fail_on_base": True,
            "excludes": ["empty input returns 42"],
        },
    }
    for key, value in data.items():
        if key == "behavior_contract":
            merged = dict(default["behavior_contract"])
            merged.update(value)
            default[key] = merged
        else:
            default[key] = value
    return default


def _matches(expect, result):
    if "rounds" in expect:
        if sorted(int(item) for item in (result.get("rounds") or [])) != \
                sorted(int(item) for item in expect["rounds"]):
            return False
    codes = expect.get("codes") or ([expect["code"]] if expect.get("code") else [])
    if codes and result.get("code") not in codes:
        return False
    if expect.get("verdict") and result.get("verdict") != expect["verdict"]:
        return False
    if expect.get("exit") is not None and int(result.get("exit_code", -1)) != int(expect["exit"]):
        return False
    for warning in expect.get("warnings") or []:
        if warning not in (result.get("warnings") or []):
            return False
    return True


def _tamper(kind, repo, state_dir, attempt_id):
    book = ledger.Ledger(state_dir)
    mirror = os.path.join(repo, ".exec-critic", "FROZEN_BUNDLE.json")
    authority = os.path.join(state_dir, "bundles", attempt_id, "FROZEN_BUNDLE.json")
    if kind == "ledger_edit":
        path = book.ledger_path
        with open(path, "rb") as handle:
            lines = handle.read().splitlines()
        entry = json.loads(lines[-1].decode("utf-8"))
        entry["code"] = "FORGED"
        lines[-1] = canon.canonical_json(entry)
        with open(path, "wb") as handle:
            handle.write(b"\n".join(lines) + b"\n")
    elif kind == "ledger_truncate":
        path = book.ledger_path
        with open(path, "rb") as handle:
            lines = handle.read().splitlines()
        with open(path, "wb") as handle:
            handle.write(b"\n".join(lines[:-1]) + (b"\n" if len(lines) > 1 else b""))
    elif kind in ("bundle_rewrite", "bundle_edit"):
        with open(mirror, "rb") as handle:
            manifest = json.loads(handle.read().decode("utf-8"))
        manifest["behavior_contract"]["requirement"] = "forged requirement text"
        if kind == "bundle_rewrite":
            manifest["bundle_sha256"] = canon.bundle_sha256(manifest)
        for target in (mirror, authority):
            canon.atomic_write_json(target, manifest)
    elif kind == "qualification":
        pass
    else:
        raise ECError("E_INTERNAL", "unknown tamper kind: %s" % kind)


def _parallel_verify(repo, attempt_id, state_dir, count):
    """Run ``count`` verifies at once and report the rounds they were given."""
    repo_root = os.path.dirname(HERE)
    env = dict(os.environ)
    env["PYTHONPATH"] = repo_root + (os.pathsep + env["PYTHONPATH"]
                                     if env.get("PYTHONPATH") else "")
    command = [sys.executable, "-m", "exec_critic", "verify", "--repo", repo,
               "--attempt", attempt_id, "--state-dir", state_dir, "--json"]
    processes = [subprocess.Popen(command, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True,
                                  encoding="utf-8", errors="replace")
                 for _ in range(int(count))]
    rounds = []
    verdicts = []
    codes = []
    for process in processes:
        out, _err = process.communicate()
        try:
            payload = json.loads(out)
        except ValueError:
            codes.append("E_INTERNAL")
            continue
        if payload.get("verdict") == "ERROR":
            codes.append(payload.get("code"))
            continue
        verdicts.append(payload.get("verdict"))
        if payload.get("round") is not None:
            rounds.append(int(payload["round"]))
    return {"command": "verify", "verdict": "BLOCK", "code": None, "exit_code": 1,
            "rounds": rounds, "verdicts": verdicts, "errors": codes, "warnings": []}


def run_case(spec, workroot):
    spec = _localize_temp_paths(spec)
    name = spec["name"]
    root = tempfile.mkdtemp(prefix="case-" + name + "-", dir=workroot)
    repo = os.path.join(root, "repo")
    os.makedirs(repo)
    for rel, text in (spec.get("files") or {}).items():
        _write(repo, rel, text)
    _git(repo, "init", "-q")
    _apply_actions(repo, {"write": spec.get("worktree") or {}})
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "base")
    _apply_actions(repo, {"write": spec.get("worktree") or {}})

    bundle_data = _merge_bundle(spec)
    bundle_path = os.path.join(root, "bundle.json")
    canon.atomic_write_json(bundle_path, bundle_data)
    state_dir = os.path.join(root, "state")
    steps = spec.get("steps") or ["qualify"]
    max_rounds = int(spec.get("max_rounds", 5))

    _apply_actions(repo, {"remove_markers": spec.get("remove_markers") or []})

    original_mode = sandbox.nonce_mode
    if spec.get("nonce_mode"):
        sandbox.nonce_mode = lambda: spec["nonce_mode"]
    try:
        return _run_steps(spec, root, repo, state_dir, bundle_data, bundle_path,
                          steps, max_rounds)
    finally:
        sandbox.nonce_mode = original_mode


def _run_steps(spec, root, repo, state_dir, bundle_data, bundle_path, steps, max_rounds):
    name = spec["name"]
    actual = None
    if "qualify" in steps and "freeze" in steps:
        flags = spec.get("qualify") or {}
        actual = _call(qualify.run, repo, bundle_path, state_dir=state_dir,
                       repeat=int(flags.get("repeat", bundle_data.get("repeat", 1))),
                       plan_only=bool(flags.get("plan_only")))
        if actual.get("verdict") == "QUALIFIED":
            token_path = _issue_token(state_dir, model.Bundle(bundle_data), root, max_rounds)
            if spec.get("tamper") == "qualification":
                verdict_path = actual.get("verdict_path")
                forged_dir = os.path.join(state_dir, "runs", "forged")
                os.makedirs(forged_dir, exist_ok=True)
                with open(verdict_path, "rb") as handle:
                    forged = json.loads(handle.read().decode("utf-8"))
                forged.pop("qualification_hmac", None)
                forged["run_id"] = "forged"
                report_source = os.path.join(os.path.dirname(verdict_path), "report.json")
                if os.path.exists(report_source):
                    with open(report_source, "rb") as handle:
                        canon.atomic_write_bytes(os.path.join(forged_dir, "report.json"),
                                                 handle.read())
                canon.atomic_write_json(os.path.join(forged_dir, "verdict.json"), forged)
                actual = _call(freeze_mod.freeze, repo, bundle_path, bundle_data["attempt_id"],
                               token_path, state_dir=state_dir, no_run=True,
                               qualification_path=os.path.join(forged_dir, "verdict.json"),
                               max_rounds=max_rounds)
            else:
                actual = _call(freeze_mod.freeze, repo, bundle_path, bundle_data["attempt_id"],
                               token_path, state_dir=state_dir, no_run=True,
                               qualification_path=actual.get("verdict_path"),
                               max_rounds=max_rounds)
        _apply_actions(repo, spec.get("after_freeze") or {})
        if actual is not None and actual.get("verdict") == "FROZEN":
            if spec.get("tamper") and spec.get("tamper") != "qualification":
                _tamper(spec["tamper"], repo, state_dir, bundle_data["attempt_id"])
            verify_args = dict(spec.get("verify") or {})
            if spec.get("patch"):
                patch_path = os.path.join(root, "changes.patch")
                _write(root, "changes.patch", spec["patch"])
                verify_args["patch"] = patch_path
            if spec.get("verify_bundle"):
                swapped = os.path.join(root, "verify-bundle.json")
                canon.atomic_write_json(swapped, _merge_bundle(
                    {"bundle": spec["verify_bundle"]}))
                verify_args["bundle_path"] = swapped
            if spec.get("parallel_verify"):
                actual = _parallel_verify(repo, bundle_data["attempt_id"], state_dir,
                                          spec["parallel_verify"])
                return _judge(spec, actual)
            if spec.get("verify_rounds"):
                for _ in range(int(spec["verify_rounds"])):
                    actual = _call(verify_mod.verify, repo, bundle_data["attempt_id"],
                                   state_dir=state_dir, **verify_args)
            else:
                actual = _call(verify_mod.verify, repo, bundle_data["attempt_id"],
                               state_dir=state_dir, **verify_args)
    elif "freeze" in steps:
        token_path = None if spec.get("no_token") else _issue_token(
            state_dir, model.Bundle(bundle_data), root, max_rounds)
        actual = _call(freeze_mod.freeze, repo, bundle_path, bundle_data["attempt_id"],
                       token_path, state_dir=state_dir, max_rounds=max_rounds)
    else:
        actual = _call(qualify.run, repo, bundle_path, state_dir=state_dir,
                       repeat=int(spec.get("repeat", bundle_data.get("repeat", 1))))

    return _judge(spec, actual)


def _judge(spec, actual):
    name = spec["name"]
    expected = spec.get("expect") or {}
    ok = _matches(expected, actual or {})
    return {
        "name": name,
        "category": spec.get("category"),
        "status": "ok" if ok else "fail",
        "expected": expected,
        "actual": {key: actual.get(key) for key in
                   ("verdict", "code", "exit_code", "reasons", "warnings", "rounds")},
        "accept": expected.get("accept"),
        "accepted": (actual or {}).get("verdict") in ("QUALIFIED", "PASS", "FROZEN"),
    }


def _case_sensitive_fs() -> bool:
    """파일 이름 대소문자를 구분하는 파일시스템인지 확인한다.

    NTFS(Windows)와 기본 APIPA 맥 파일시스템은 구분하지 않는다. `39_case_collision`처럼
    대소문자만 다른 두 경로를 만드는 케이스는 그런 호스트에서 재현할 수 없다.
    """
    root = tempfile.mkdtemp(prefix="ec-case-sense-")
    try:
        with open(os.path.join(root, "a"), "w", encoding="utf-8") as handle:
            handle.write("x")
        return not os.path.exists(os.path.join(root, "A"))
    finally:
        paths.safe_rmtree(root)


def _symlink_supported() -> bool:
    """심볼릭 링크를 만들 수 있는지 확인한다.

    Windows에서 개발자 모드·관리자 권한이 없으면 `os.symlink`는 `OSError`
    (WinError 1314)를 던진다. 그 호스트에서 심링크 픽스처 케이스를 "실패"로
    집계하면 selftest가 빨간불이 되는데, 이는 도구 결함이 아니라 환경 제약이다
    (audit B 6-2). 만들 수 없으면 그 케이스는 사유와 함께 건너뛴다.
    """
    root = tempfile.mkdtemp(prefix="ec-symlink-")
    try:
        target = os.path.join(root, "target")
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("x")
        link = os.path.join(root, "link")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError, AttributeError):
            return False
        return True
    finally:
        paths.safe_rmtree(root)


def _needs_symlink(spec) -> bool:
    """이 케이스가 심링크를 만들어야 재현되는가."""
    for stage in ("worktree", "after_freeze"):
        if (spec.get(stage) or {}).get("symlink"):
            return True
    return False


def run(case_name=None, list_only=False, keep=False):
    if list_only:
        return {"cases": [spec["name"] for spec in load_cases()]}
    hashes = verify_frozen()
    cases = load_cases()
    if case_name:
        cases = [spec for spec in cases if spec["name"] == case_name]
        if not cases:
            raise ECError("E_USAGE", "unknown selftest case: %s" % case_name)
    workroot = tempfile.mkdtemp(prefix="ec-selftest-")
    results = []
    symlinks_ok = _symlink_supported()
    try:
        for spec in cases:
            if spec.get("requires_pytest") and not pytest_available():
                results.append({"name": spec["name"], "category": spec.get("category"),
                                "status": "skipped", "reason": "no_pytest",
                                "accept": spec.get("expect", {}).get("accept"),
                                "accepted": False})
                continue
            if spec.get("requires_case_sensitive_fs") and not _case_sensitive_fs():
                results.append({"name": spec["name"], "category": spec.get("category"),
                                "status": "skipped", "reason": "case_insensitive_fs",
                                "accept": spec.get("expect", {}).get("accept"),
                                "accepted": False})
                continue
            if _needs_symlink(spec) and not symlinks_ok:
                results.append({"name": spec["name"], "category": spec.get("category"),
                                "status": "skipped", "reason": "no_symlink",
                                "accept": spec.get("expect", {}).get("accept"),
                                "accepted": False})
                continue
            results.append(run_case(spec, workroot))
    finally:
        if not keep:
            paths.safe_rmtree(workroot)
    summary = summarize(results)
    summary["corpus_sha256"] = canon.sha256_tag(canon.canonical_json(hashes))
    return summary


def summarize(results):
    by_category = {}
    false_accept = 0
    false_pass = 0
    reject_expected = 0
    accept_expected = 0
    skipped = 0
    for item in results:
        category = item.get("category") or "other"
        bucket = by_category.setdefault(category, {"ok": 0, "fail": 0, "skipped": 0,
                                                   "total": 0})
        bucket["total"] += 1
        if item["status"] == "skipped":
            bucket["skipped"] += 1
            skipped += 1
            continue
        if item["status"] == "ok":
            bucket["ok"] += 1
        else:
            bucket["fail"] += 1
        if item.get("accept"):
            accept_expected += 1
            if not item.get("accepted"):
                false_pass += 1
        else:
            reject_expected += 1
            if item.get("accepted"):
                false_accept += 1
    deny_base = max(1, reject_expected)
    pass_base = max(1, accept_expected)
    return {
        "command": "selftest",
        "cases": len(results),
        "skipped": skipped,
        "by_category": by_category,
        "results": results,
        "false_accept": false_accept,
        "false_pass": false_pass,
        "false_accept_rate": round(false_accept / deny_base, 4) if reject_expected else 0.0,
        "false_pass_rate": round(false_pass / pass_base, 4) if accept_expected else 0.0,
        "failed": [item["name"] for item in results if item["status"] == "fail"],
    }
