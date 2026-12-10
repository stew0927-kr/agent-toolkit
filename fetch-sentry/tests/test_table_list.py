"""표 헤더 매핑·JSON 모양·CSV 구분자·열 매핑 (T-TBL-01..19)."""
from __future__ import annotations

import unittest

import support
from fetch_sentry import extractor as E
from fetch_sentry.models import ContractError


def table_contract(**overrides):
    payload = {
        "name": "notice", "kind": "table", "item_anchor": "table.notices tbody tr",
        "min_items": 1,
        "table": {"header_row": 0, "skip_rows": 0,
                  "header_map": {"번호": "no", "제목": "title", "작성일": "date",
                                 "조회": "views"}},
        "fields": {"no": {"type": "number", "required": True},
                   "title": {"type": "text", "required": True},
                   "date": {"type": "date", "required": True},
                   "views": {"type": "number", "required": False}},
    }
    payload.update(overrides)
    return support.load_contract(payload)


def rows_html(*rows: str, cls: str = "notices") -> str:
    body = "".join(rows)
    return (f'<table class="{cls}"><thead><tr><th>번호</th><th>제목</th>'
            f"<th>작성일</th><th>조회</th></tr></thead><tbody>{body}</tbody></table>")


def row_html(no="1", title="공지", date="2026-12-11", views="10") -> str:
    return f"<tr><td>{no}</td><td>{title}</td><td>{date}</td><td>{views}</td></tr>"


def run_table(html: str, contract=None):
    contract = contract or table_contract()
    dom = support.parse(html)
    return E.extract(support.raw_doc(html), dom, contract, support.limits(),
                     support.policy_obj())


def run_json(payload, contract):
    import json
    text = json.dumps(payload, ensure_ascii=False)
    obj = E.parse_json(text)
    records = E.json_records(obj, contract)
    raw = support.raw_doc(text, mode="file")
    return E.extract(raw, records, contract, support.limits(), support.policy_obj())


def json_contract(**overrides):
    payload = {"name": "j", "kind": "json", "min_items": 1,
               "fields": {"title": {"type": "text", "required": True},
                          "price": {"type": "money", "required": False,
                                    "currency": "KRW"}}}
    payload.update(overrides)
    return support.load_contract(payload)


def csv_contract(**overrides):
    payload = {"name": "c", "kind": "csv", "min_items": 1,
               "table": {"delimiter": ","},
               "fields": {"title": {"type": "text", "required": True},
                          "price": {"type": "money", "required": False,
                                    "currency": "KRW"}}}
    payload.update(overrides)
    return support.load_contract(payload)


class TableListTests(unittest.TestCase):
    def test_tbl01_thead_table(self):
        result = run_table(rows_html(row_html("1", "a"), row_html("2", "b"),
                                     row_html("3", "c")))
        self.assertEqual(len(result.items), 3)
        self.assertEqual(result.items[0].values["title"].raw, "a")

    def test_tbl02_first_row_header(self):
        html = ("<table class=\"notices\"><tr><th>번호</th><th>제목</th><th>작성일</th></tr>"
                "<tr><td>1</td><td>a</td><td>2026-12-11</td></tr></table>")
        contract = table_contract(table={"header_row": 0, "header_map": {
            "번호": "no", "제목": "title", "작성일": "date"}})
        result = run_table(html, contract)
        self.assertEqual(len(result.items), 1)

    def test_tbl03_header_row_skipped(self):
        html = ('<table class="notices"><tr><th colspan="3">공지 목록</th></tr>'
                "<tr><th>번호</th><th>제목</th><th>작성일</th></tr>"
                "<tr><td>1</td><td>a</td><td>2026-12-11</td></tr></table>")
        contract = table_contract(table={"header_row": 1, "header_map": {
            "번호": "no", "제목": "title", "작성일": "date"}})
        result = run_table(html, contract)
        self.assertEqual(len(result.items), 1)

    def test_tbl04_colspan_warning(self):
        html = rows_html('<tr><td colspan="2">1</td><td>2026-12-11</td></tr>')
        result = run_table(html)
        self.assertIn("colspan", result.warnings)

    def test_tbl05_rowspan_warning(self):
        html = rows_html('<tr><td rowspan="2">1</td><td>a</td><td>2026-12-11</td></tr>')
        result = run_table(html)
        self.assertIn("rowspan", result.warnings)

    def test_tbl06_empty_row_skipped(self):
        result = run_table(rows_html("<tr></tr>", row_html("2", "b")))
        self.assertEqual(len(result.items), 1)

    def test_tbl07_tbody_th_is_header(self):
        html = ('<table class="notices"><tbody><tr><th>번호</th><th>제목</th>'
                '<th>작성일</th></tr><tr><td>1</td><td>a</td><td>2026-12-11</td>'
                "</tr></tbody></table>")
        contract = table_contract(table={"header_row": 0, "header_map": {
            "번호": "no", "제목": "title", "작성일": "date"}})
        result = run_table(html, contract)
        self.assertEqual(len(result.items), 1)

    def test_tbl08_korean_headers_mapped(self):
        contract = table_contract(table={"header_row": 0, "header_map": {
            "상품명": "title", "가격": "price"}},
            fields={"title": {"type": "text", "required": True},
                    "price": {"type": "money", "required": True, "currency": "KRW"}})
        html = ('<table class="notices"><tr><th>상품명</th><th>가격</th></tr>'
                "<tr><td>a</td><td>1,000원</td></tr></table>")
        result = run_table(html, contract)
        self.assertEqual(result.items[0].values["price"].norm, "KRW:1000")

    def test_tbl09_unmapped_column_warns(self):
        html = ('<table class="notices"><tr><th>번호</th><th>제목</th><th>작성일</th>'
                '<th>비고</th></tr><tr><td>1</td><td>a</td><td>2026-12-11</td>'
                "<td>x</td></tr></table>")
        result = run_table(html)
        self.assertTrue(any("unmapped_column" in warning for warning in result.warnings))

    def test_tbl10_json_array(self):
        result = run_json([{"title": "a"}, {"title": "b"}], json_contract())
        self.assertEqual(len(result.items), 2)

    def test_tbl11_json_items_key(self):
        result = run_json({"items": [{"title": "a"}, {"title": "b"},
                                     {"title": "c"}]}, json_contract())
        self.assertEqual(len(result.items), 3)

    def test_tbl12_json_data_key(self):
        result = run_json({"data": [{"title": "a"}, {"title": "b"}]}, json_contract())
        self.assertEqual(len(result.items), 2)

    def test_tbl13_json_single_object(self):
        result = run_json({"title": "solo"}, json_contract())
        self.assertEqual(len(result.items), 1)

    def test_tbl14_json_item_path(self):
        contract = json_contract(item_path="result.list")
        result = run_json({"result": {"list": [{"title": "a"}, {"title": "b"}]}},
                          contract)
        self.assertEqual(len(result.items), 2)

    def test_tbl15_csv_rows(self):
        text = "title,price\na,1000원\nb,2000원\nc,3000원\n"
        contract = csv_contract()
        records, _warnings = E.parse_csv(text, contract)
        raw = support.raw_doc(text, mode="file")
        result = E.extract(raw, records, contract, support.limits(), support.policy_obj())
        self.assertEqual(len(result.items), 3)

    def test_tbl16_csv_semicolon(self):
        contract = csv_contract(table={"delimiter": ";"})
        records, _warnings = E.parse_csv("title;price\na;1000원\n", contract)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["price"], "1000원")

    def test_tbl17_csv_unmapped_headers(self):
        contract = csv_contract()
        with self.assertRaises(ContractError) as ctx:
            E.parse_csv("foo,bar\n1,2\n", contract)
        self.assertEqual(ctx.exception.code, "FS-C004")

    def test_tbl18_csv_bom(self):
        contract = csv_contract()
        text, _encoding, _warnings = E.decode_body("\ufefftitle,price\na,1000원\n"
                                                   .encode("utf-8"), "text/csv")
        records, _warnings = E.parse_csv(text, contract)
        self.assertEqual(records[0]["title"], "a")

    def test_tbl19_header_map_explicit(self):
        contract = table_contract(table={"header_row": 0,
                                         "header_map": {"상품명": "title",
                                                        "가격": "price"}},
                                  fields={"title": {"type": "text", "required": True},
                                          "price": {"type": "money", "required": True,
                                                    "currency": "KRW"}})
        html = ('<table class="notices"><tr><th>상품명</th><th>가격</th></tr>'
                "<tr><td>a</td><td>1,000원</td></tr></table>")
        result = run_table(html, contract)
        self.assertEqual(result.items[0].values["title"].raw, "a")


if __name__ == "__main__":
    unittest.main()
