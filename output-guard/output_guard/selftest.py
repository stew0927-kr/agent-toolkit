"""Frozen-corpus runner (PLAN §11.8).

A case directory holds schema.json / input.json / source.txt / claims.json /
contract.json / options.json / expected.json. `selftest` reports false_pass_rate
(never allowed above 0) and false_block_rate (reported, not enforced).
"""

from __future__ import annotations

import json
import os
from decimal import Decimal

from .errors import OutputGuardError, Severity
from .gate import check
from .jsonio import dumps, load_json_file, sha256_bytes


def _read_text(path):
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8")


def load_case(directory: str) -> dict | None:
    if not os.path.isdir(directory):
        return None
    schema_path = os.path.join(directory, "schema.json")
    input_path = os.path.join(directory, "input.json")
    if not os.path.exists(schema_path) or not os.path.exists(input_path):
        return None
    case = {}
    case["schema"] = load_json_file(schema_path)
    from .jsonio import loads_strict

    case["document"] = loads_strict(_read_text(input_path), name="input.json")
    source_path = os.path.join(directory, "source.txt")
    case["source"] = _read_text(source_path) if os.path.exists(source_path) else None
    claims_path = os.path.join(directory, "claims.json")
    case["claims"] = load_json_file(claims_path) if os.path.exists(claims_path) else None
    contract_path = os.path.join(directory, "contract.json")
    case["contract"] = load_json_file(contract_path) if os.path.exists(contract_path) else None
    options_path = os.path.join(directory, "options.json")
    case["options"] = load_json_file(options_path) if os.path.exists(options_path) else {}
    expected_path = os.path.join(directory, "expected.json")
    case["expected"] = load_json_file(expected_path) if os.path.exists(expected_path) else {}
    return case


def verify_frozen(cases_dir: str, frozen_path: str | None) -> list[str]:
    """M10: FROZEN.json에 적힌 파일만 보면 "목록에서 지우고 변조"로 뚫린다.

    - 적힌 파일은 존재+해시 일치,
    - **케이스 폴더 안의 모든 파일**이 FROZEN에 있어야 하고(미등록 = 문제),
    - `case_count`와 실제 케이스 폴더 수가 같아야 한다(미등록 케이스 추가 금지).
    """
    problems = []
    if not frozen_path:
        frozen_path = os.path.join(cases_dir, "FROZEN.json")
    if not os.path.exists(frozen_path):
        return [f"FROZEN.json이 없습니다: {frozen_path}"]
    frozen = load_json_file(frozen_path)
    files = frozen.get("files") or {}
    for relative, digest in files.items():
        path = os.path.join(cases_dir, relative)
        if not os.path.exists(path):
            problems.append(f"케이스 파일이 없습니다: {relative}")
            continue
        with open(path, "rb") as fh:
            actual = sha256_bytes(fh.read())
        if actual != digest:
            problems.append(f"FROZEN 불일치: {relative}")

    actual_files = []
    for root, dirs, names in os.walk(cases_dir):
        dirs[:] = [name for name in dirs if name != "__pycache__"]
        for name in names:
            relative = os.path.relpath(os.path.join(root, name), cases_dir).replace(os.sep, "/")
            if relative == "FROZEN.json":
                continue
            actual_files.append(relative)
    for relative in sorted(set(actual_files) - set(files)):
        problems.append(f"FROZEN에 등록되지 않은 파일: {relative}")

    case_dirs = sorted(name for name in os.listdir(cases_dir)
                       if os.path.isdir(os.path.join(cases_dir, name)))
    declared = frozen.get("case_count")
    if declared is not None and int(declared) != len(case_dirs):
        problems.append(f"case_count 불일치: FROZEN {declared} vs 실제 {len(case_dirs)}")
    return problems


def run_corpus(cases_dir: str = "evals", frozen_path: str | None = None, *,
               verbose: bool = False) -> dict:
    import glob

    case_dirs = sorted(path for path in glob.glob(os.path.join(cases_dir, "*")) if os.path.isdir(path))
    results = []
    false_pass = 0
    false_block = 0
    passed = 0
    for directory in case_dirs:
        case = load_case(directory)
        if case is None:
            continue
        name = os.path.basename(directory)
        expected = case["expected"] or {}
        try:
            verdict = check(schema=case["schema"], document=case["document"],
                            source_text=case["source"], claims=case["claims"],
                            contract=case["contract"], options=case["options"])
            got_codes = [issue.code for issue in verdict.issues]
            expected_decision = expected.get("decision")
            expected_codes = expected.get("codes", [])
            decision_ok = expected_decision == verdict.decision
            codes_ok = all(code in got_codes for code in expected_codes)
            ok = decision_ok and codes_ok
            if expected_decision == "PASS" and verdict.decision != "PASS":
                false_block += 1
            if expected_decision in ("BLOCKED", "REVIEW") and verdict.decision == "PASS":
                false_pass += 1
            if ok:
                passed += 1
            results.append({
                "case": name, "ok": ok, "expected": expected_decision,
                "decision": verdict.decision, "exit_code": verdict.exit_code,
                "expected_codes": expected_codes, "codes": got_codes,
                "review": verdict.review,
            })
            if verbose or not ok:
                status = "OK" if ok else "MISMATCH"
                print(f"[{status}] {name}: expected {expected_decision} {expected_codes} "
                      f"→ {verdict.decision} (exit {verdict.exit_code}) {got_codes}")
        except OutputGuardError as exc:
            decision = "USAGE" if exc.exit_code == 40 else (
                "BLOCKED" if exc.exit_code == 30 else "ERROR")
            ok = expected.get("decision") == decision
            if ok:
                passed += 1
            if expected.get("decision") in ("BLOCKED", "REVIEW") and decision == "PASS":
                false_pass += 1
            results.append({"case": name, "ok": ok, "expected": expected.get("decision"),
                            "decision": decision, "exit_code": exc.exit_code,
                            "expected_codes": expected.get("codes", []), "codes": [exc.code]})
            if verbose or not ok:
                print(f"[{'OK' if ok else 'MISMATCH'}] {name}: expected {expected.get('decision')} "
                      f"→ {decision} ({exc.code})")
        except Exception as exc:  # noqa: BLE001
            results.append({"case": name, "ok": False, "expected": expected.get("decision"),
                            "decision": "ERROR", "error": f"{type(exc).__name__}: {exc}",
                            "codes": []})
            if expected.get("decision") in ("BLOCKED", "REVIEW"):
                false_pass += 1
    total = len(results)
    false_pass_rate = (false_pass / total) if total else 0.0
    false_block_rate = (false_block / total) if total else 0.0
    frozen_problems = verify_frozen(cases_dir, frozen_path)
    ok = bool(total) and false_pass_rate == 0.0 and not frozen_problems and passed == total
    summary = [
        "output-guard selftest — 동결 코퍼스",
        f"  케이스 {total}개: {passed} 통과, {total - passed} 불일치",
        f"  false_pass_rate = {false_pass_rate:.4f} (요구: 0.0)",
        f"  false_block_rate = {false_block_rate:.4f} (보고만)",
    ]
    if frozen_problems:
        summary.append("  FROZEN 문제:")
        summary.extend("    - " + problem for problem in frozen_problems)
    summary.append(f"  결과: {'PASS' if ok else 'FAIL'}")
    return {
        "ok": ok,
        "report": {
            "total": total, "passed": passed, "false_pass": false_pass,
            "false_block": false_block, "false_pass_rate": false_pass_rate,
            "false_block_rate": false_block_rate, "frozen_problems": frozen_problems,
            "cases": results,
        },
        "summary_text": "\n".join(summary),
    }
