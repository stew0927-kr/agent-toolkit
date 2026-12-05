#!/usr/bin/env python3
"""최종 감사(AUDIT-FINAL.md) 항목별 재검증 스크립트.

`handoffs/🔎-검증-1-output-guard-최종감사/AUDIT-FINAL.md`가 지적한 C1·C2·M1~M12를
한 번에 재현하고, 수정 후 기대 동작(차단/통과)을 확인한다.

    python scripts/verify_audit_fixes.py

종료 코드: 모든 항목이 기대대로면 0, 하나라도 어긋나면 1.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from decimal import Decimal

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from output_guard.claims import Claim  # noqa: E402
from output_guard.errors import OutputGuardError  # noqa: E402
from output_guard.gate import CheckRequest, check  # noqa: E402
from output_guard.schemacompile import pattern_is_safe  # noqa: E402

AMOUNT_SCHEMA = {"type": "object", "required": ["total"], "additionalProperties": False,
                 "properties": {"total": {"type": "number"}}}
DATE_SCHEMA = {"type": "object", "required": ["d"], "additionalProperties": False,
               "properties": {"d": {"type": "string"}}}
AMOUNT = [Claim("/total", "amount", currency="KRW")]
DATE = [Claim("/d", "date")]

results: list[tuple[str, str, str, bool]] = []


def record(item: str, label: str, got: str, want: str) -> None:
    results.append((item, label, f"{got} (기대 {want})", got == want))


def verdict_label(verdict) -> str:
    return f"{verdict.decision} {verdict.exit_code} {','.join(verdict.codes()) or '-'}"


def run(document, source, claims=None, schema=AMOUNT_SCHEMA, contract=None, **options):
    return check(CheckRequest(schema=schema, document=document, source_text=source,
                              claims=AMOUNT if claims is None else claims,
                              contract=contract, options=options))


def main() -> int:
    # ---------------------------------------------------------------- C1
    for source in ("참석자 3명", "3개", "3건", "3시간 소요", "3배"):
        record("C1", f"amount 3 vs {source!r}", run({"total": 3}, source).decision, "BLOCKED")
    record("C1", "count 3 vs '3개'",
           run({"q": 3}, "수량 3개", claims=[Claim("/q", "count")],
               schema={"type": "object", "properties": {"q": {"type": "integer"}}}).decision, "PASS")

    # ---------------------------------------------------------------- C2
    record("C2", "-1000 vs '(1,000)'", run({"total": -1000}, "정산 (1,000)").decision, "PASS")
    record("C2", "+1000 vs '(1,000)'", run({"total": 1000}, "정산 (1,000)").decision, "BLOCKED")
    record("C2", "-250 vs '△250'", run({"total": -250}, "전월 대비 △250").decision, "PASS")
    record("C2", "+250 vs '△250'", run({"total": 250}, "전월 대비 △250").decision, "BLOCKED")
    record("C2", "-3000 vs '마이너스 3,000원'", run({"total": -3000}, "마이너스 3,000원").decision, "PASS")

    # ---------------------------------------------------------------- M1
    for source, want in (("배송비 3,000원", "REVIEW"), ("수수료 3,000원", "REVIEW"),
                         ("3,000원 인상", "REVIEW"), ("3,000원 증액", "REVIEW"),
                         ("선납금 3,000원", "REVIEW"), ("3,000원 할인", "REVIEW")):
        record("M1", f"amount 3000 vs {source!r}", run({"total": 3000}, source).decision, want)

    # ---------------------------------------------------------------- M2
    for source in ("010-8051-7360", "010 8051 7360", "(010) 8051-7360", "+82-10-8051-7360"):
        record("M2", f"amount 8051 vs {source!r}", run({"total": 8051}, source).decision, "BLOCKED")

    # ---------------------------------------------------------------- M3
    try:
        check(CheckRequest(schema=AMOUNT_SCHEMA, document={"total": 1000},
                           source_text="1,000원", claims=None))
        record("M3", "check 기본 claims", "PASS", "OG404")
    except OutputGuardError as exc:
        record("M3", "check 기본 claims", f"{exc.code} {exc.exit_code}", "OG404 40")
    record("M3", "--claims auto 명시",
           check(CheckRequest(schema=AMOUNT_SCHEMA, document={"total": 1000},
                              source_text="1,000원", claims=None,
                              options={"claims": "auto"})).decision, "PASS")

    # ---------------------------------------------------------------- M4
    record("M4", "float 3000.5 (원문에 없음)",
           check(CheckRequest(schema=AMOUNT_SCHEMA, document={"total": 3000.5},
                              source_text="수치 없음", claims=None,
                              options={"claims": "auto"})).decision, "BLOCKED")
    record("M4", "float 3000.5 (원문 일치)",
           check(CheckRequest(schema=AMOUNT_SCHEMA, document={"total": 3000.5},
                              source_text="단가 3,000.5원", claims=None,
                              options={"claims": "auto"})).decision, "PASS")

    # ---------------------------------------------------------------- M5
    verdict = run({"total": 999999}, "지난달 1 000원이었고, 총액 2,000원입니다")
    record("M5", "무관한 '1 000'이 날조값을 낮추지 않음", verdict.decision, "BLOCKED")
    record("M5", "같은 값 '1 000'은 REVIEW", run({"total": 1000}, "1 000원").decision, "REVIEW")

    # ---------------------------------------------------------------- M6
    record("M6", "09:00 vs 날짜만", run({"d": "2026-12-05T09:00:00+09:00"}, "2026-12-05",
                                      claims=DATE, schema=DATE_SCHEMA).decision, "REVIEW")
    record("M6", "00:00 vs 날짜만", run({"d": "2026-12-05T00:00:00+09:00"}, "2026-12-05",
                                      claims=DATE, schema=DATE_SCHEMA).decision, "PASS")

    # ---------------------------------------------------------------- M7
    record("M7", "--amount-tolerance 5000", run({"total": 1235000}, "원문 1,234,567원",
                                                amount_tolerance="5000").decision, "PASS")
    record("M7", "--range-policy reject", run({"total": 50000000}, "5천만~6천만원",
                                              range_policy="reject").decision, "BLOCKED")
    record("M7", "--range-policy within", run({"total": 50000000}, "5천만~6천만원",
                                              range_policy="within").decision, "PASS")
    record("M7", "--date-order mdy", run({"d": "2026-12-05"}, "12/05/2026", claims=DATE,
                                         schema=DATE_SCHEMA, date_order="mdy").decision, "PASS")
    record("M7", "--date-order dmy", run({"d": "2026-05-12"}, "12/05/2026", claims=DATE,
                                         schema=DATE_SCHEMA, date_order="dmy").decision, "PASS")
    record("M7", "--date-order 없음", run({"d": "2026-12-05"}, "12/05/2026", claims=DATE,
                                          schema=DATE_SCHEMA).decision, "REVIEW")
    contract = {"version": 1, "rules": [{"id": "r", "type": "range", "path": "/total", "min": 0}]}
    stopped = check(CheckRequest(schema=AMOUNT_SCHEMA, document={"total": "x"},
                                 source_text="1,000원", claims=AMOUNT, contract=contract,
                                 options={"stop_on_first": True}))
    record("M7", "--stop-on-first", f"{stopped.exit_code} {stopped.stages['values'].status}", "20 skipped")
    many = check(CheckRequest(schema={"type": "object", "additionalProperties": False,
                                      "properties": {"a": {"type": "integer"}}},
                              document={f"x{i}": i for i in range(10)},
                              source_text="1,000원", claims=AMOUNT,
                              options={"max_issues": 3}))
    record("M7", "--max-issues 3", many.decision + (" OG406" if "OG406" in many.codes() else ""),
           "BLOCKED OG406")

    # --encoding은 CLI 경로라 별도 확인
    from output_guard.cli import main

    tmp = tempfile.mkdtemp()
    schema_path = os.path.join(tmp, "schema.json")
    input_path = os.path.join(tmp, "input.json")
    source_path = os.path.join(tmp, "source.txt")
    claims_path = os.path.join(tmp, "claims.json")
    with open(schema_path, "w", encoding="utf-8") as fh:
        fh.write('{"type":"object","required":["total"],"additionalProperties":false,'
                 '"properties":{"total":{"type":"number"}}}')
    with open(input_path, "w", encoding="utf-8") as fh:
        fh.write('{"total":1000}')
    with open(source_path, "w", encoding="cp949") as fh:
        fh.write("금액 1,000원")
    with open(claims_path, "w", encoding="utf-8") as fh:
        fh.write('{"version":1,"claims":[{"pointer":"/total","kind":"amount"}]}')
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = main(["check", "--schema", schema_path, "--input", input_path,
                     "--source", source_path, "--claims", claims_path, "--encoding", "cp949"])
    record("M7", "--encoding cp949", str(code), "0")

    # ---------------------------------------------------------------- M8
    redos = {"version": 1, "fail_closed": True, "rules": [
        {"id": "r1", "type": "implies", "if": {"path": "/x", "op": "exists"},
         "then": {"path": "/x", "op": "matches", "value": "^(a+)+$"}}]}
    started = time.monotonic()
    verdict = check(CheckRequest(schema={"type": "object", "properties": {"x": {"type": "string"}},
                                         "additionalProperties": False},
                                 document={"x": "a" * 38 + "b"}, source_text="a" * 38 + "b",
                                 claims=[], contract=redos, options={}))
    elapsed = time.monotonic() - started
    record("M8", "계약 matches ReDoS", f"{verdict.decision} {verdict.codes()} {elapsed:.2f}s",
           "BLOCKED ['W2_NOTHING_CHECKED', 'OG306', 'OG312'] 0.00s" if elapsed < 1 else "빠른 BLOCKED")

    # ---------------------------------------------------------------- M9
    for pattern in (r"^\d{1,3}(,\d{3})*$", r"^(\d{3}-)?\d{4}$", r"^0\d{1,2}-\d{3,4}-\d{4}$"):
        record("M9", f"정상 패턴 {pattern}", str(pattern_is_safe(pattern)[0]), "True")
    for pattern in ("^(a+)+$", "^(a*)*$", "^(x|xx)*$"):
        record("M9", f"위험 패턴 {pattern}", str(pattern_is_safe(pattern)[0]), "False")

    # ---------------------------------------------------------------- M10
    import json
    import shutil

    from output_guard.selftest import verify_frozen

    cases = os.path.join(os.path.dirname(__file__), "..", "evals", "cases")
    copy = os.path.join(tmp, "cases")
    shutil.copytree(cases, copy)
    record("M10", "정상 기준선", str(verify_frozen(copy, None)), "[]")
    frozen_path = os.path.join(copy, "FROZEN.json")
    with open(frozen_path, encoding="utf-8") as fh:
        frozen = json.load(fh)
    frozen["files"].pop("e03_multiplier_missing/expected.json")
    with open(frozen_path, "w", encoding="utf-8") as fh:
        json.dump(frozen, fh, ensure_ascii=False)
    record("M10", "목록에서 지운 파일 변조", "차단" if verify_frozen(copy, None) else "통과", "차단")
    shutil.copytree(os.path.join(copy, "e01_pass_amount"), os.path.join(copy, "e99_backdoor"))
    record("M10", "미등록 케이스 추가", "차단" if verify_frozen(copy, None) else "통과", "차단")

    # ---------------------------------------------------------------- M11 · M12
    import importlib.util

    path = os.path.join(os.path.dirname(__file__), "run_audit_cases.py")
    spec = importlib.util.spec_from_file_location("run_audit_cases", path)
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    record("M12", "'2026-13-45'를 JSON으로 오인",
           str(harness._looks_like_json("2026-13-45")), "False")
    record("M12", "fail 기대에 SCHEMA_BLOCK 허용",
           str("SCHEMA_BLOCK" in harness.ACCEPT["fail"]), "True")
    record("M12", "선언 차이는 (판정, 사유) 쌍",
           str(all(isinstance(v, tuple) and len(v) == 2
                   for v in harness.DECLARED_DIFFERENCES.values())), "True")

    report = os.path.join(os.path.dirname(__file__), "..", "reports", "audit-cases.json")
    if os.path.exists(report):
        with open(report, encoding="utf-8") as fh:
            stored = json.load(fh)
        record("M11", "감사 리포트 MISS", str(stored["miss"]), "0")
        record("M11", "감사 리포트 선언 없는 false_pass",
               str(stored.get("false_pass_undeclared")), "0")

    # ---------------------------------------------------------------- 출력
    failed = 0
    for item, label, got, ok in results:
        mark = "OK  " if ok else "FAIL"
        if not ok:
            failed += 1
        print(f"[{mark}] {item:3} {label:38} {got}")
    print()
    print(f"검증 {len(results)}건: 통과 {len(results) - failed}, 실패 {failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
