#!/usr/bin/env python3
"""Run an external audit corpus (AUDIT.md §1 format) against output-guard.

Usage:
    python scripts/run_audit_cases.py --cases ../handoffs/.../cases --out reports/audit-cases.md

The corpus uses a 3-value vocabulary (`pass|unverified|fail|config_error`). The mapping
to this tool's 4-value verdict is CASES-COVERAGE.md §4:
    pass -> PASS · unverified -> REVIEW · fail -> BLOCKED · config_error -> USAGE/SCHEMA_BLOCK
Results are classified as:
    OK       expectation met
    DIFF     expectation met only under a declared policy difference (documented in the note)
    MISS     expectation not met (false pass is called out separately)
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from decimal import Decimal

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from output_guard.claims import Claim, infer_claims  # noqa: E402
from output_guard.errors import OutputGuardError  # noqa: E402
from output_guard.gate import CheckRequest, check  # noqa: E402
from output_guard.schema import validate  # noqa: E402
from output_guard.schemacompile import compile_schema  # noqa: E402
from output_guard.jsonio import loads_strict  # noqa: E402

ACCEPT = {
    "pass": {"PASS"},
    # M12: 더 강한 거부(스키마 차단)도 'fail' 기대를 만족한다 — 출력이 나가지 않기 때문.
    "fail": {"BLOCKED", "SCHEMA_BLOCK"},
    "unverified": {"REVIEW"},
    "config_error": {"USAGE", "SCHEMA_BLOCK"},
    "pass_with_warning": {"PASS"},
    "pass_or_unverified": {"PASS", "REVIEW"},
    "fail_or_unverified": {"BLOCKED", "REVIEW", "SCHEMA_BLOCK"},
    "config_error_or_warned": {"SCHEMA_BLOCK", "USAGE", "PASS"},
    "config_error_or_fail": {"SCHEMA_BLOCK", "USAGE", "BLOCKED"},
    "config_error_or_pass": {"SCHEMA_BLOCK", "USAGE", "PASS"},
    "pass_or_config_error": {"PASS", "SCHEMA_BLOCK", "USAGE"},
    "declared": {"PASS", "BLOCKED", "REVIEW", "USAGE", "SCHEMA_BLOCK"},
}

# Cases whose expectation conflicts with a PLAN v2 policy. M12: 사유만 적어 두고
# 무조건 DIFF로 면제하지 않는다 — 실제 판정이 선언한 판정과 같을 때만 DIFF다.
DECLARED_DIFFERENCES = {
    "A-27": ("PASS", "format은 v2에서 주석으로 선언(§4.1). W1_FORMAT_IGNORED 경고만 내고 통과 — --format-check에서 OG106."),
    "G-06": ("BLOCKED", "minLength를 provider가 버리더라도 이 도구는 로컬에서 강제한다(§1.1 원칙 2) → BLOCKED가 의도된 결과."),
    "D-05": ("REVIEW", "C1 개정으로 http↔https는 FAIL이 아니라 REVIEW(W2_URL_SCHEME)."),
    "A-29": ("PASS", "v2는 oneOf를 지원하므로 config_error가 아니라 정상 검증한다."),
    "B-24": ("BLOCKED", "형식(type:number) 위반을 1단에서 차단(OG101). 값 정규화는 claim 문자열 파서가 처리한다."),
    "A-14": ("PASS", "JSON Schema 의미상 1≠true이므로 uniqueItems를 만족한다(감사 표의 기대와 그 주석이 서로 다름)."),
    "B-25": ("USAGE", "원문 없음은 PLAN §3에 따라 USAGE(OG404) — 'fail'이 아니라 검사 자체를 못 함."),
    "A-17": ("SCHEMA_BLOCK", "위험 pattern은 값 매칭 전에 OG141로 거부(exit 30)."),
    "C-02c": ("REVIEW", "W2_TWO_DIGIT_YEAR는 REVIEW(C1)."),
    "B-19a": ("REVIEW", "공백 천단위는 REVIEW(W2_SPACE_AMBIGUOUS, B12)."),
    "B-19b": ("REVIEW", "NBSP 천단위는 REVIEW(W2_SPACE_AMBIGUOUS, B12)."),
    "D-02": ("PASS", "공백 변형은 정규화로 일치(PASS) — pass_or_unverified의 허용 범위."),
    "D-09": ("PASS", "공백 변형은 정규화로 일치(PASS)."),
    "D-03": ("PASS", "㈜/NFKC 정규화로 일치(PASS)."),
    "B-06": ("PASS", "1억2천3백만 파서가 지원 → PASS."),
    "B-07": ("PASS", "한글 수사 파서가 지원 → PASS."),
    "B-17": ("PASS", "Decimal 비교로 정확히 일치 → PASS."),
}

SPECIAL_OPTIONS = {
    "G-04": {"no_crosscheck": True, "allow_incomplete": True},
}


def _looks_like_json(text: str) -> bool:
    """M12: 숫자로 시작하는 *문자열* 문서를 JSON으로 오인하지 않는다."""
    stripped = text.lstrip("\ufeff \t\r\n")
    if not stripped:
        return True
    if stripped[0] in "{[" or stripped in ("true", "false", "null"):
        return True
    return re.fullmatch(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", stripped) is not None


def _doc_input(raw):
    if isinstance(raw, str) and _looks_like_json(raw):
        if not raw.strip():
            raise OutputGuardError("OG402", "빈 입력 문서입니다")
        return loads_strict(raw, name="audit-input")
    return raw


def _translate_rules(rules):
    """The audit corpus sketches rules in a neutral DSL; map them to PLAN §6.3."""
    if not rules:
        return None
    if isinstance(rules, list):
        translated = []
        for index, rule in enumerate(rules):
            if not isinstance(rule, dict):
                continue
            if rule.get("kind") == "sum_equals_field":
                items = rule.get("items", "items")
                field = rule.get("item_field", "price")
                total = rule.get("total_field", "total")
                translated.append({"id": f"sum_{index}", "type": "sum",
                                   "sum_of": f"/{items}[*]/{field}",
                                   "equals_path": f"/{total}"})
            else:
                translated.append(rule)
        return {"version": 1, "fail_closed": True, "rules": translated}
    return rules


def _claims_for(document, schema, case_id):
    if not isinstance(document, (dict, list)):
        return []
    claims = infer_claims(document, schema if isinstance(schema, dict) else None, {})
    if not isinstance(document, dict):
        return claims
    # the audit corpus encodes intent in the document itself (currency/vat fields)
    currency = document.get("currency") if isinstance(document.get("currency"), str) else None
    vat = None
    if "vat_included" in document and isinstance(document.get("vat_included"), bool):
        vat = "included" if document["vat_included"] else "excluded"
    if currency or vat:
        adjusted = []
        for claim in claims:
            if claim.kind in ("amount", "number"):
                adjusted.append(Claim(pointer=claim.pointer, kind=claim.kind,
                                      currency=currency or claim.currency, vat=vat,
                                      origin=claim.origin))
            elif claim.kind in ("entity",) and claim.pointer == "/currency":
                continue
            else:
                adjusted.append(claim)
        return adjusted
    return claims


def _normalize_decision(decision: str, exit_code: int) -> str:
    if decision == "BLOCKED" and exit_code == 30:
        return "SCHEMA_BLOCK"
    if decision == "ERROR":
        return "USAGE"
    return decision


def run_case(case: dict) -> dict:
    case_id = case.get("id")
    try:
        document = _doc_input(case.get("input"))
    except OutputGuardError as exc:
        decision = ("SCHEMA_BLOCK" if exc.exit_code == 30 else
                    "BLOCKED" if exc.exit_code == 20 else "USAGE")
        return {"id": case_id, "decision": decision, "exit_code": exc.exit_code,
                "codes": [exc.code], "note": exc.message}
    options = dict(SPECIAL_OPTIONS.get(case_id, {}))
    if case.get("stage") == "schema":
        compiled = compile_schema(case.get("schema"), options)
        issues = list(compiled.issues)
        if compiled.ok:
            issues.extend(validate(document=document, schema=case.get("schema"), options=options))
        codes = [issue.code for issue in issues]
        if any(code in ("OG140", "OG141", "OG142", "OG143") for code in codes):
            decision = "SCHEMA_BLOCK"
        elif any(issue.severity.value == "error" for issue in issues):
            decision = "BLOCKED"
        else:
            decision = "PASS"
        return {"id": case_id, "decision": decision,
                "exit_code": 30 if decision == "SCHEMA_BLOCK" else (20 if decision == "BLOCKED" else 0),
                "codes": codes, "note": ""}
    if case.get("source") is None and case.get("stage") != "cli":
        options.setdefault("claims", "auto")
        options.setdefault("require_claims", False)
    claims = _claims_for(document, case.get("schema"), case_id)
    try:
        verdict = check(CheckRequest(schema=case.get("schema"), document=document,
                                     source_text=case.get("source"), claims=claims,
                                     contract=_translate_rules(case.get("rules")), options=options))
        return {"id": case_id, "decision": _normalize_decision(verdict.decision, verdict.exit_code),
                "exit_code": verdict.exit_code, "codes": verdict.codes(),
                "review": verdict.review.get("reasons", []), "note": ""}
    except OutputGuardError as exc:
        decision = ("SCHEMA_BLOCK" if exc.exit_code == 30 else
                    "BLOCKED" if exc.exit_code == 20 else "USAGE")
        return {"id": case_id, "decision": decision, "exit_code": exc.exit_code,
                "codes": [exc.code], "note": exc.message}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", required=True)
    parser.add_argument("--out", default="reports/audit-cases.md")
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args()

    paths = sorted(glob.glob(os.path.join(args.cases, "*.json")))
    rows = []
    for path in paths:
        if os.path.basename(path) == "MANIFEST.json":
            continue
        with open(path, encoding="utf-8") as fh:
            case = json.load(fh)
        expected = (case.get("expect") or {}).get("verdict")
        result = run_case(case)
        accepted = ACCEPT.get(expected, set())
        ok = result["decision"] in accepted
        declared = DECLARED_DIFFERENCES.get(case["id"])
        if ok:
            status = "OK"
            note = ""
        elif declared and result["decision"] == declared[0]:
            status = "DIFF"
            note = declared[1]
        else:
            status = "MISS"
            note = ""
        rows.append({"case": case["id"], "stage": case.get("stage"), "expected": expected,
                     "decision": result["decision"], "exit": result["exit_code"],
                     "codes": result["codes"], "status": status, "note": note,
                     "why": (case.get("why") or "")[:80]})

    total = len(rows)
    ok_count = sum(1 for row in rows if row["status"] == "OK")
    diff_count = sum(1 for row in rows if row["status"] == "DIFF")
    miss = [row for row in rows if row["status"] == "MISS"]
    false_pass = [row for row in rows
                  if row["expected"] in ("fail", "unverified", "fail_or_unverified")
                  and row["decision"] == "PASS"]
    declared_pass = [row for row in false_pass if row["status"] == "DIFF"]
    undeclared_false_pass = [row for row in false_pass if row["status"] != "DIFF"]

    lines = [f"# 감사 코퍼스 실행 결과 ({total}건)", "",
             f"- 코퍼스: `{args.cases}`",
             f"- 도구: output-guard 1.0.0 (로컬)",
             f"- 결과: **OK {ok_count} / DIFF {diff_count} / MISS {len(miss)}** (총 {total})",
             f"- **false_pass(선언 없는 기대 위반): {len(undeclared_false_pass)}건**",
             f"- 선언된 정책 차이로 PASS: {len(declared_pass)}건"
             + (f" ({', '.join(r['case'] for r in declared_pass)})" if declared_pass else ""), ""]
    if miss:
        lines.append("## MISS")
        lines.append("")
        lines.append("| ID | 기대 | 실제 | exit | 코드 | 사유 |")
        lines.append("|---|---|---|---|---|---|")
        for row in miss:
            lines.append(f"| {row['case']} | {row['expected']} | {row['decision']} | {row['exit']} | "
                         f"{', '.join(row['codes'][:4])} | {row['why']} |")
        lines.append("")
    lines.append("## 전체")
    lines.append("")
    lines.append("| ID | 단계 | 기대 | 실제 | exit | 코드 | 판정 | 비고 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for row in rows:
        mark = {"OK": "✓", "DIFF": "△(선언 차이)", "MISS": "✗"}[row["status"]]
        lines.append(f"| {row['case']} | {row['stage']} | {row['expected']} | {row['decision']} | "
                     f"{row['exit']} | {', '.join(row['codes'][:3])} | {mark} | {row['note'][:40]} |")
    lines.append("")
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump({"rows": rows, "ok": ok_count, "diff": diff_count,
                       "miss": len(miss), "false_pass": len(false_pass),
                       "false_pass_undeclared": len(undeclared_false_pass),
                       "declared_pass": [r["case"] for r in declared_pass]}, fh,
                      ensure_ascii=False, indent=2)
    print(f"OK {ok_count} / DIFF {diff_count} / MISS {len(miss)} (total {total}), "
          f"false_pass={len(undeclared_false_pass)} (선언된 PASS {len(declared_pass)})")
    for row in miss:
        print(f"  MISS {row['case']}: expected {row['expected']} → {row['decision']} {row['codes'][:3]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
