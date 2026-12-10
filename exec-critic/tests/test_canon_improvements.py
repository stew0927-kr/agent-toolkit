"""exec-critic 개선 회귀 테스트.

깊게 중첩된(또는 초대형 정수 리터럴이 든) JSON 문서가 깊이 검사 전에 RecursionError로
프로세스를 죽이지 않고 ``ValueError``(→ E_SCHEMA / E_LEDGER_TAMPERED)로 정리된다.
"""

import unittest

from exec_critic import canon


class DocumentLimitsRobustnessTest(unittest.TestCase):
    def test_depth_matches_previous_definition(self):
        self.assertEqual(canon.document_depth({}), 1)
        self.assertEqual(canon.document_depth({"a": 1}), 2)
        self.assertEqual(canon.document_depth({"a": {}}), 2)
        self.assertEqual(canon.document_depth([1, [2]]), 3)

    def test_very_deep_document_is_rejected_with_valueerror(self):
        raw = "[" * 5000 + "]" * 5000
        with self.assertRaises(ValueError) as ctx:
            canon.check_document(raw)
        # 파서가 RecursionError를 내는 빌드(Windows CPython)에서는 파싱 단계에서,
        # 그렇지 않은 빌드에서는 깊이 검사에서 거절된다 — 둘 다 ValueError 계약이다.
        message = str(ctx.exception)
        self.assertTrue("deeper than" in message or "nested too deeply" in message, message)

    def test_very_deep_but_shallow_limit_document_parses(self):
        # 깊이 20은 허용 범위 안이다.
        raw = "[" * 19 + "1" + "]" * 19
        obj = canon.check_document(raw)
        self.assertEqual(canon.document_depth(obj), 20)

    def test_huge_integer_literal_becomes_valueerror(self):
        raw = '{"n": ' + "9" * 5000 + "}"
        with self.assertRaises(ValueError) as ctx:
            canon.check_document(raw)
        self.assertIn("unparsable literal", str(ctx.exception))

    def test_deep_document_error_is_not_recursionerror(self):
        raw = "[" * 5000 + "]" * 5000
        try:
            canon.check_document(raw)
        except ValueError:
            pass
        except RecursionError:  # pragma: no cover - 실패해야 하는 경로
            self.fail("check_document raised RecursionError")


if __name__ == "__main__":
    unittest.main()
