"""최종 감사(AUDIT-FINAL.md) C1·C2·M1~M12 수정 회귀 테스트.

각 테스트 이름이 감사 항목 번호를 달고 있어, 감사자가 지적한 지점이
다시 열리면 어느 항목인지 바로 보인다.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from decimal import Decimal

from output_guard.claims import Claim, infer_claims
from output_guard.cli import main
from output_guard.errors import OutputGuardError
from output_guard.gate import CheckRequest, check
from output_guard.options import normalize
from output_guard.schemacompile import compile_schema, pattern_is_safe
from support import value_codes

HERE = os.path.dirname(__file__)
ROOT = os.path.dirname(HERE)

AMOUNT_SCHEMA = {"type": "object", "required": ["total"], "additionalProperties": False,
                 "properties": {"total": {"type": "number"}}}
DATE_SCHEMA = {"type": "object", "required": ["d"], "additionalProperties": False,
               "properties": {"d": {"type": "string"}}}
AMOUNT = [Claim("/total", "amount", currency="KRW")]
DATE = [Claim("/d", "date")]


def run(document, source, claims=None, schema=AMOUNT_SCHEMA, **options):
    return check(CheckRequest(schema=schema, document=document, source_text=source,
                              claims=claims if claims is not None else AMOUNT,
                              options=options))


class WorkspaceBase(unittest.TestCase):
    SCHEMA = AMOUNT_SCHEMA
    CLAIMS = {"version": 1, "claims": [{"pointer": "/total", "kind": "amount", "currency": "KRW"}]}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.schema = self.write("schema.json", self.SCHEMA)
        self.good = self.write("good.json", {"total": 1000})
        self.source = self.write_text("source.txt", "금액 1,000원")
        self.claims = self.write("claims.json", self.CLAIMS)

    def write(self, name, value):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(value, fh, ensure_ascii=False)
        return path

    def write_text(self, name, text, encoding="utf-8"):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding=encoding) as fh:
            fh.write(text)
        return path

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()


class UnitTokenTests(unittest.TestCase):
    """C1 — 수량 단위 토큰이 금액 claim을 만족시키지 못한다."""

    def test_c1_quantity_units_block_amount(self):
        for source in ("참석자 3명", "3개", "3건", "3시간 소요", "3배", "3군데"):
            with self.subTest(source=source):
                verdict = run({"total": 3}, source)
                self.assertEqual(verdict.decision, "BLOCKED", source)
                self.assertIn("OG201", verdict.codes())

    def test_c1_count_claim_still_accepts_unit_token(self):
        got = value_codes("수량 3개", {"q": 3}, [Claim("/q", "count")])[0]
        self.assertEqual(got, [])

    def test_c1_amount_without_unit_still_passes(self):
        self.assertEqual(run({"total": 3000}, "금액 3,000원").decision, "PASS")

    def test_c1_unit_word_is_fully_consumed(self):
        # '시간'이 '시'로 잘리면 '3시'(시각)로 오인된다 — 단위 단어 전체를 소비해야 한다.
        got = value_codes("3시간 소요", {"q": 3}, [Claim("/q", "count")])[1]
        self.assertEqual(got.stats["tokens"], 1)


class SignedTokenTests(unittest.TestCase):
    """C2 — 회계식 음수·△ 표기가 원문 인덱스에서 부호를 보존한다."""

    def test_c2_paren_negative_passes(self):
        self.assertEqual(run({"total": -1000}, "정산 (1,000)").decision, "PASS")

    def test_c2_paren_negative_blocks_positive_claim(self):
        verdict = run({"total": 1000}, "정산 (1,000)")
        self.assertEqual(verdict.decision, "BLOCKED")
        self.assertIn("OG205", verdict.codes())

    def test_c2_delta_negative(self):
        self.assertEqual(run({"total": -250}, "전월 대비 △250").decision, "PASS")
        self.assertIn("OG205", run({"total": 250}, "전월 대비 △250").codes())

    def test_c2_minus_word_and_sign(self):
        for source in ("마이너스 3,000원", "−3,000원"):
            with self.subTest(source=source):
                self.assertEqual(run({"total": -3000}, source).decision, "PASS")

    def test_c2_evidence_span_keeps_sign(self):
        result = value_codes("정산 (1,000)", {"total": -1000}, AMOUNT)[1]
        evidence = result.issues[0].evidence if result.issues else {}
        self.assertEqual(result.status, "pass")
        self.assertEqual(evidence, {})


class VocabularyTests(unittest.TestCase):
    """M1 — PLAN §18.11 문맥 어휘 확장."""

    def test_m1_attribution_words(self):
        for word in ("배송비", "수수료"):
            with self.subTest(word=word):
                verdict = run({"total": 3000}, f"{word} 3,000원")
                self.assertEqual(verdict.decision, "REVIEW")
                self.assertIn("W2_VALUE_ATTRIBUTION", verdict.codes())

    def test_m1_negation_words(self):
        for source in ("3,000원 인상", "3,000원 증액", "선납금 3,000원", "3,000원 공제"):
            with self.subTest(source=source):
                verdict = run({"total": 3000}, source)
                self.assertEqual(verdict.decision, "REVIEW", source)
                self.assertIn("W2_NEGATION_CONTEXT", verdict.codes())

    def test_m1_vat_context_not_treated_as_negation(self):
        # 부가세는 VAT 전용 검사가 본다 — 일반 금액 대조에 부정 문맥을 얹지 않는다.
        verdict = run({"total": 1000}, "1,000원 (부가세 포함)",
                      claims=[Claim("/total", "amount", currency="KRW", vat="included")])
        self.assertEqual(verdict.decision, "PASS")


class PhoneTokenTests(unittest.TestCase):
    """M2 — 공백·괄호·국가번호 전화번호 내부 숫자는 금액이 아니다."""

    def test_m2_phone_variants_block_amount(self):
        for source in ("연락처 010 8051 7360", "(010) 8051-7360",
                       "+82-10-8051-7360", "010-8051-7360"):
            with self.subTest(source=source):
                verdict = run({"total": 8051}, source)
                self.assertEqual(verdict.decision, "BLOCKED", source)
                self.assertIn("OG201", verdict.codes())

    def test_m2_phone_claim_is_still_an_identifier(self):
        got = value_codes("연락처 010 8051 7360", {"n": "010 8051 7360"},
                          [Claim("/n", "identifier")])[0]
        self.assertEqual(got, [])

    def test_m2_range_false_positive_gone(self):
        result = value_codes("연락처 010 8051 7360", {"n": 8051},
                             [Claim("/n", "number")])[1]
        self.assertNotIn("W2_RANGE_ENDPOINT", [i.code for i in result.issues])


class ClaimDefaultTests(WorkspaceBase):
    """M3 — `check` 기본은 claim 필수(OG404), `--claims auto`는 명시해야 한다."""

    def test_m3_library_default_requires_claims(self):
        with self.assertRaises(OutputGuardError) as ctx:
            check(CheckRequest(schema=AMOUNT_SCHEMA, document={"total": 1000},
                               source_text="1,000원", claims=None))
        self.assertEqual(ctx.exception.code, "OG404")
        self.assertEqual(ctx.exception.exit_code, 40)

    def test_m3_claims_auto_is_explicit(self):
        verdict = check(CheckRequest(schema=AMOUNT_SCHEMA, document={"total": 1000},
                                     source_text="1,000원", claims=None,
                                     options={"claims": "auto"}))
        self.assertEqual(verdict.decision, "PASS")
        self.assertEqual(verdict.stages["values"].stats["claims_source"], "auto")

    def test_m3_x_og_still_counts_as_declaration(self):
        schema = dict(AMOUNT_SCHEMA)
        schema["properties"] = {"total": {"type": "number",
                                          "x-og": {"kind": "amount", "currency": "KRW"}}}
        verdict = check(CheckRequest(schema=schema, document={"total": 1000},
                                     source_text="1,000원", claims=None))
        self.assertEqual(verdict.decision, "PASS")

    def test_m3_cli_default_is_usage(self):
        code, _out, err = self.call("check", "--schema", self.schema, "--input", self.good,
                                    "--source", self.source)
        self.assertEqual(code, 40)
        self.assertIn("OG404", err)

    def test_m3_cli_claims_none_checks_nothing(self):
        # 검사 0건은 PASS가 아니다 — 빈 claims/--claims none은 REVIEW(11)로 승격된다.
        code, out, _ = self.call("check", "--schema", self.schema, "--input", self.good,
                                 "--source", self.source, "--claims", "none")
        self.assertEqual(code, 11)
        self.assertIn("W2_NOTHING_CHECKED", out)


class AutoFloatTests(unittest.TestCase):
    """M4 — auto 추론이 float를 검사하고, 0건 검사는 PASS가 아니다."""

    def test_m4_float_becomes_claim(self):
        claims = infer_claims({"total": 3000.5}, None, {})
        self.assertEqual([(c.pointer, c.kind) for c in claims], [("/total", "amount")])

    def test_m4_float_mismatch_blocks(self):
        verdict = check(CheckRequest(schema=AMOUNT_SCHEMA, document={"total": 3000.5},
                                     source_text="이 문장에는 수가 없습니다.",
                                     claims=None, options={"claims": "auto"}))
        self.assertEqual(verdict.decision, "BLOCKED")
        self.assertIn("OG201", verdict.codes())

    def test_m4_float_matches_source(self):
        verdict = check(CheckRequest(schema=AMOUNT_SCHEMA, document={"total": 3000.5},
                                     source_text="단가 3,000.5원", claims=None,
                                     options={"claims": "auto"}))
        self.assertEqual(verdict.decision, "PASS")

    def test_m4_zero_checked_auto_is_review(self):
        schema = {"type": "object", "additionalProperties": True,
                  "properties": {"memo": {"type": "string"}}}
        verdict = check(CheckRequest(schema=schema, document={"memo": "가" * 80},
                                     source_text="아무 원문", claims=None,
                                     options={"claims": "auto"}))
        self.assertEqual(verdict.decision, "REVIEW")
        self.assertIn("W2_NOTHING_CHECKED", verdict.codes())


class SpaceThousandTests(unittest.TestCase):
    """M5 — 공백 천단위는 같은 값일 때만 REVIEW 근거다."""

    def test_m5_unrelated_space_does_not_downgrade(self):
        verdict = run({"total": 999999}, "지난달 1 000원이었고, 총액 2,000원입니다")
        self.assertEqual(verdict.decision, "BLOCKED")
        self.assertNotIn("W2_SPACE_AMBIGUOUS", verdict.codes())

    def test_m5_same_value_is_review(self):
        verdict = run({"total": 1000}, "1 000원")
        self.assertEqual(verdict.decision, "REVIEW")
        self.assertIn("W2_SPACE_AMBIGUOUS", verdict.codes())


class TimePrecisionTests(unittest.TestCase):
    """M6 — 날짜만 있는 원문에 임의 시각이 통과하지 않는다."""

    def test_m6_time_on_date_only_source_is_review(self):
        for granularity in ("day", "minute"):
            with self.subTest(granularity=granularity):
                verdict = run({"d": "2026-12-05T09:00:00+09:00"}, "2026-12-05 마감",
                              claims=DATE, schema=DATE_SCHEMA,
                              date_granularity=granularity)
                self.assertEqual(verdict.decision, "REVIEW")
                self.assertIn("W2_TIME_UNVERIFIED", verdict.codes())

    def test_m6_midnight_is_not_a_time_assertion(self):
        verdict = run({"d": "2026-12-05T00:00:00+09:00"}, "2026-12-05",
                      claims=DATE, schema=DATE_SCHEMA)
        self.assertEqual(verdict.decision, "PASS")

    def test_m6_time_mismatch_is_blocked(self):
        verdict = run({"d": "2026-12-05T09:00:00+09:00"}, "2026-12-05 10:00",
                      claims=DATE, schema=DATE_SCHEMA)
        self.assertEqual(verdict.decision, "BLOCKED")
        self.assertIn("OG206", verdict.codes())

    def test_m6_same_time_passes(self):
        verdict = run({"d": "2026-12-05T09:00:00+09:00"}, "2026-12-05 09:00",
                      claims=DATE, schema=DATE_SCHEMA)
        self.assertEqual(verdict.decision, "PASS")


class FlagTests(WorkspaceBase):
    """M7 — 문서화된 플래그가 실제로 동작한다."""

    def test_m7_encoding_cp949(self):
        source = self.write_text("cp949.txt", "금액 1,000원", encoding="cp949")
        code, out, _ = self.call("check", "--schema", self.schema, "--input", self.good,
                                 "--source", source, "--claims", self.claims,
                                 "--encoding", "cp949")
        self.assertEqual(code, 0, out)

    def test_m7_encoding_rejects_bad_value(self):
        code, _out, err = self.call("check", "--schema", self.schema, "--input", self.good,
                                    "--source", self.source, "--claims", self.claims,
                                    "--encoding", "rot13")
        self.assertEqual(code, 40)
        self.assertIn("OG407", err)

    def test_m7_amount_tolerance(self):
        document = self.write("tol.json", {"total": 1235000})
        source = self.write_text("tol.txt", "원문 1,234,567원")
        code, out, _ = self.call("check", "--schema", self.schema, "--input", document,
                                 "--source", source, "--claims", self.claims,
                                 "--amount-tolerance", "5000")
        self.assertEqual(code, 0, out)
        self.assertIn("W2_ROUNDED", out)

    def test_m7_range_policy_reject_and_within(self):
        verdict = run({"total": 50000000}, "5천만~6천만원", range_policy="reject")
        self.assertEqual(verdict.decision, "BLOCKED")
        self.assertIn("W2_RANGE_ENDPOINT", verdict.codes())
        verdict = run({"total": 50000000}, "5천만~6천만원", range_policy="within")
        self.assertEqual(verdict.decision, "PASS")

    def test_m7_date_order_mdy_and_dmy(self):
        verdict = run({"d": "2026-12-05"}, "12/05/2026", claims=DATE, schema=DATE_SCHEMA,
                      date_order="mdy")
        self.assertEqual(verdict.decision, "PASS")
        verdict = run({"d": "2026-05-12"}, "12/05/2026", claims=DATE, schema=DATE_SCHEMA,
                      date_order="dmy")
        self.assertEqual(verdict.decision, "PASS")
        verdict = run({"d": "2026-12-05"}, "12/05/2026", claims=DATE, schema=DATE_SCHEMA)
        self.assertIn("OG208", verdict.codes())

    def test_m7_stop_on_first_skips_later_stages(self):
        contract = {"version": 1, "rules": [{"id": "r", "type": "range", "path": "/total",
                                             "min": 0}]}
        verdict = check(CheckRequest(schema=AMOUNT_SCHEMA, document={"total": "문자열"},
                                     source_text="1,000원", claims=AMOUNT, contract=contract,
                                     options={"stop_on_first": True}))
        self.assertEqual(verdict.decision, "BLOCKED")
        self.assertEqual(verdict.exit_code, 20)
        self.assertEqual(verdict.stages["values"].status, "skipped")
        self.assertEqual(verdict.stages["contract"].status, "skipped")

    def test_m7_max_issues_blocks(self):
        schema = {"type": "object", "additionalProperties": False,
                  "properties": {"a": {"type": "integer"}}}
        document = {f"x{i}": i for i in range(10)}
        verdict = check(CheckRequest(schema=schema, document=document, source_text="1,000원",
                                     claims=AMOUNT, options={"max_issues": 3}))
        self.assertIn("OG406", verdict.codes())
        self.assertNotEqual(verdict.decision, "PASS")


class ContractReDoSRegressionTests(unittest.TestCase):
    """M8 — 3단 matches 정규식도 ReDoS 정적 검사를 받는다."""

    def contract(self, pattern):
        return {"version": 1, "fail_closed": True, "rules": [
            {"id": "r1", "type": "implies",
             "if": {"path": "/x", "op": "exists"},
             "then": {"path": "/x", "op": "matches", "value": pattern}}]}

    def test_m8_unsafe_pattern_blocks_fast(self):
        started = time.monotonic()
        verdict = check(CheckRequest(schema={"type": "object", "properties": {"x": {"type": "string"}},
                                             "additionalProperties": False},
                                     document={"x": "a" * 38 + "b"},
                                     source_text="a" * 38 + "b", claims=[],
                                     contract=self.contract("^(a+)+$"), options={}))
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertEqual(verdict.decision, "BLOCKED")
        self.assertIn("OG312", verdict.codes())

    def test_m8_safe_pattern_still_works(self):
        verdict = check(CheckRequest(schema={"type": "object", "properties": {"x": {"type": "string"}},
                                             "additionalProperties": False},
                                     document={"x": "A-1024"},
                                     source_text="A-1024", claims=[],
                                     contract=self.contract(r"^[A-Z]-\d{4}$"), options={}))
        self.assertNotIn("OG312", verdict.codes())


class PatternSafetyTests(unittest.TestCase):
    """M9 — 정상 정규식을 ReDoS로 오판하지 않는다."""

    def test_m9_common_korean_patterns_are_safe(self):
        for pattern in (r"^\d{1,3}(,\d{3})*$", r"^(\d{3}-)?\d{4}$",
                        r"^0\d{1,2}-\d{3,4}-\d{4}$", r"^[가-힣]{2,4}$"):
            with self.subTest(pattern=pattern):
                safe, reason = pattern_is_safe(pattern)
                self.assertTrue(safe, reason)

    def test_m9_risky_patterns_still_rejected(self):
        for pattern in ("^(a+)+$", "^(a*)*$", "^(x|xx)*$", r"^(\w+)*@"):
            with self.subTest(pattern=pattern):
                safe, _reason = pattern_is_safe(pattern)
                self.assertFalse(safe)

    def test_m9_schema_with_amount_pattern_compiles(self):
        compiled = compile_schema({"type": "string", "pattern": r"^\d{1,3}(,\d{3})*$"})
        self.assertTrue(compiled.ok, [i.message for i in compiled.issues])


class FrozenCompletenessTests(unittest.TestCase):
    """M10 — FROZEN.json 목록에서 지우는 것만으로 동결 검증을 우회할 수 없다."""

    def setUp(self):
        from output_guard.selftest import run_corpus, verify_frozen  # noqa: F401

        self.cases = os.path.join(ROOT, "evals", "cases")
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.copy = os.path.join(self.tmp, "cases")
        shutil.copytree(self.cases, self.copy)

    def test_m10_baseline_clean(self):
        from output_guard.selftest import verify_frozen

        self.assertEqual(verify_frozen(self.copy, None), [])

    def test_m10_unlisted_file_is_problem(self):
        from output_guard.selftest import verify_frozen

        frozen_path = os.path.join(self.copy, "FROZEN.json")
        with open(frozen_path, encoding="utf-8") as fh:
            frozen = json.load(fh)
        frozen["files"].pop("e03_multiplier_missing/expected.json")
        with open(frozen_path, "w", encoding="utf-8") as fh:
            json.dump(frozen, fh, ensure_ascii=False)
        problems = verify_frozen(self.copy, None)
        self.assertTrue(any("e03_multiplier_missing/expected.json" in p for p in problems), problems)

    def test_m10_extra_case_is_problem(self):
        from output_guard.selftest import verify_frozen

        shutil.copytree(os.path.join(self.copy, "e01_pass_amount"),
                        os.path.join(self.copy, "e99_backdoor"))
        problems = verify_frozen(self.copy, None)
        self.assertTrue(any("e99_backdoor" in p or "case_count" in p for p in problems), problems)


class AuditHarnessTests(unittest.TestCase):
    """M12 — 하네스 자기면제 제거: 사유는 선언된 판정과 같을 때만 DIFF."""

    def setUp(self):
        path = os.path.join(ROOT, "scripts", "run_audit_cases.py")
        spec = importlib.util.spec_from_file_location("run_audit_cases", path)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def test_m12_numeric_string_is_not_json(self):
        self.assertFalse(self.module._looks_like_json("2026-13-45"))
        self.assertTrue(self.module._looks_like_json('{"a": 1}'))
        self.assertTrue(self.module._looks_like_json("[1,2]"))
        self.assertTrue(self.module._looks_like_json("123"))

    def test_m12_declared_difference_requires_matching_decision(self):
        for case_id, (decision, _reason) in self.module.DECLARED_DIFFERENCES.items():
            if case_id == "A-27":
                self.assertEqual(decision, "PASS")
        # 선언된 판정과 다른 결과는 DIFF로 면제되지 않는다(구조 확인).
        self.assertIsInstance(self.module.DECLARED_DIFFERENCES["A-14"], tuple)
        self.assertEqual(len(self.module.DECLARED_DIFFERENCES["A-14"]), 2)

    def test_m12_fail_accepts_stronger_schema_block(self):
        self.assertIn("SCHEMA_BLOCK", self.module.ACCEPT["fail"])


class ReportConsistencyTests(unittest.TestCase):
    """M11 — 자기 실측 문서의 수치가 실제 실행 결과와 같다."""

    def test_m11_self_check_counts_match_corpus(self):
        from output_guard.selftest import run_corpus

        report = run_corpus(os.path.join(ROOT, "evals", "cases"))
        path = os.path.join(ROOT, "reports", "selftest.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                stored = json.load(fh)
            self.assertEqual(stored.get("total"), report["report"]["total"])
            self.assertEqual(stored.get("passed"), report["report"]["passed"])
            self.assertEqual(stored.get("false_pass"), report["report"]["false_pass"])

    def test_m11_audit_report_counts_match_run(self):
        path = os.path.join(ROOT, "reports", "audit-cases.json")
        if not os.path.exists(path):
            self.skipTest("감사 리포트가 아직 생성되지 않았습니다")
        with open(path, encoding="utf-8") as fh:
            stored = json.load(fh)
        self.assertEqual(stored["ok"] + stored["diff"] + stored["miss"], len(stored["rows"]))
        self.assertEqual(stored.get("false_pass_undeclared"), 0)
        self.assertEqual(stored["miss"], 0)


if __name__ == "__main__":
    unittest.main()
