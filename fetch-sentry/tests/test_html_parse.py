"""DOM 구축·암시적 닫기·<tbody> 합성·제외 태그·상한·엔터티 1회 (T-HTML-01..30)."""
from __future__ import annotations

import unittest

import support
from fetch_sentry import extractor as E


def parse(html: str, **limits):
    base = support.limits()
    base.update(limits)
    return E.parse_html(html, limits=base)


def node_of(dom, tag):
    for index, node in enumerate(dom.nodes):
        if node.tag == tag:
            return index, node
    return None, None


class HtmlParseTests(unittest.TestCase):
    def test_html01_clean_list(self):
        dom = parse(support.list_html(3))
        self.assertEqual(len(E.match_selector(dom, "li.product")), 3)
        texts = [text for _index, text in dom.text_nodes]
        self.assertIn("item0", texts)
        self.assertEqual(dom.nodes[0].tag, "#document")

    def test_html02_unclosed_li(self):
        dom = parse("<ul><li>one<li>two<li>three</ul>")
        items = E.match_selector(dom, "li")
        self.assertEqual(len(items), 3)
        self.assertEqual(dom.nodes[items[1]].parent, dom.nodes[items[0]].parent)

    def test_html03_missing_cell_close(self):
        dom = parse("<table><tr><td>a<td>b</tr></table>")
        cells = E.match_selector(dom, "td")
        self.assertEqual(len(cells), 2)
        self.assertEqual(E.text_of(dom, cells[1]), "b")

    def test_html04_depth_is_tracked(self):
        dom = parse("<div><div><div><div><div>x</div></div></div></div></div>")
        self.assertEqual(dom.max_depth, 5)   # #document=0 → 5 divs

    def test_html05_void_tags(self):
        dom = parse('<p><br><img src="x.png"></p>')
        _i, br = node_of(dom, "br")
        _j, img = node_of(dom, "img")
        self.assertEqual(br.children, ())
        self.assertEqual(img.attrs["src"], "x.png")
        self.assertEqual(img.children, ())

    def test_html06_script_text_excluded(self):
        dom = parse("<p>body</p><script>Sorry unusual traffic</script>")
        text = E.document_text(dom)
        self.assertNotIn("Sorry", text)
        self.assertIn("body", text)

    def test_html07_style_text_excluded(self):
        dom = parse("<style>.speed{color:red}</style><p>속도</p>")
        self.assertNotIn("color", E.document_text(dom))

    def test_html08_noscript_text_excluded(self):
        dom = parse("<noscript>JS를 켜세요</noscript><p>본문</p>")
        self.assertNotIn("JS를", E.document_text(dom))
        self.assertTrue(any(node.tag == "noscript" for node in dom.nodes))

    def test_html09_template_not_anchor(self):
        dom = parse('<template><li class="product">t</li></template>'
                    '<ul><li class="product">real</li></ul>')
        anchors = E.match_selector(dom, "li.product")
        self.assertEqual(len(anchors), 1)

    def test_html10_title(self):
        dom = parse("<title>가격</title><p>x</p>")
        self.assertEqual(dom.title, "가격")

    def test_html11_meta_uppercase(self):
        dom = parse('<meta property="OG:TITLE" content="X">')
        self.assertEqual(dom.meta["og:title"], "X")

    def test_html12_duplicate_attribute(self):
        dom = parse('<div class=a class=b></div>')
        _index, node = node_of(dom, "div")
        self.assertEqual(node.attrs["class"], "b")

    def test_html13_boolean_attribute(self):
        dom = parse("<input disabled>")
        _index, node = node_of(dom, "input")
        self.assertEqual(node.attrs["disabled"], "")

    def test_html14_uppercase_tag_and_class(self):
        dom = parse('<LI CLASS="P">x</LI>')
        _index, node = node_of(dom, "li")
        self.assertIsNotNone(node)
        self.assertEqual(node.attrs["class"], "P")

    def test_html15_entity_once(self):
        dom = parse("<p>A &amp; B</p>")
        self.assertIn("A & B", E.document_text(dom))

    def test_html16_double_entity_not_decoded_twice(self):
        dom = parse("<p>&amp;lt;script&amp;gt;</p>")
        text = E.document_text(dom)
        self.assertIn("&lt;script&gt;", text)
        self.assertNotIn("<script>", text)

    def test_html17_numeric_entity(self):
        dom = parse("<p>&#8361;189,000</p>")
        self.assertIn("₩", E.document_text(dom))

    def test_html18_comment_ignored(self):
        dom = parse("<!-- <li>x</li> --><ul><li>y</li></ul>")
        self.assertEqual(len(E.match_selector(dom, "li")), 1)

    def test_html19_pre_whitespace_collapsed(self):
        dom = parse("<pre>a   b\n\tc</pre>")
        self.assertEqual(E.text_of(dom, 0), "a b c")

    def test_html20_depth_cap(self):
        html = "<div>" * 260 + "x" + "</div>" * 260
        dom = parse(html, max_depth=50)
        self.assertTrue(dom.truncated)
        self.assertIn("depth_capped", dom.warnings)

    def test_html21_tag_cap(self):
        html = "<div></div>" * 210
        dom = parse(html, max_tags=50)
        self.assertTrue(dom.truncated)
        self.assertLessEqual(dom.tag_count, 60)

    def test_html22_crlf_same_dom(self):
        lf = parse("<ul>\n<li>a</li>\n</ul>")
        crlf = parse("<ul>\r\n<li>a</li>\r\n</ul>")
        self.assertEqual(lf.text_nodes, crlf.text_nodes)

    def test_html23_bom_removed(self):
        text, encoding, _warnings = E.decode_body("\ufeff<p>x</p>".encode("utf-8"))
        self.assertEqual(text, "<p>x</p>")
        self.assertEqual(encoding, "utf-8-sig")

    def test_html24_script_marker_not_in_text(self):
        dom = parse('<script>var a="&lt;script&gt; unusual traffic";</script><p>x</p>')
        self.assertNotIn("unusual traffic", E.document_text(dom))

    def test_html25_text_node_truncated(self):
        dom = parse("<p>" + "가" * 300 + "</p>", max_text_node=100)
        self.assertIn("text_node_truncated", dom.warnings)
        self.assertFalse(dom.truncated)

    def test_html26_stray_end_tag(self):
        dom = parse("</div><p>x</p>")
        self.assertIn("x", E.document_text(dom))

    def test_html27_implicit_tbody(self):
        dom = parse("<table><tr><td>a</td></tr></table>")
        self.assertEqual(len(E.match_selector(dom, "table tr")), 1)
        self.assertTrue(any(node.tag == "tbody" for node in dom.nodes))

    def test_html28_implicit_close(self):
        dom = parse("<p>a<p>b")
        self.assertEqual(len(E.match_selector(dom, "p")), 2)
        nested = parse("<ul><li>1<ul><li>2</ul></ul>")
        self.assertEqual(len(E.match_selector(nested, "li")), 2)

    def test_html29_large_text_node(self):
        dom = parse("<p>" + "x" * 500 + "</p>", max_text_node=200)
        self.assertLessEqual(len(E.document_text(dom)), 200)
        self.assertFalse(dom.truncated)

    def test_html30_escaped_input_is_text(self):
        dom = parse("<pre>&lt;input type=password&gt;</pre>")
        self.assertFalse(any(node.tag == "input" for node in dom.nodes))
        self.assertIn("<input", E.document_text(dom))


if __name__ == "__main__":
    unittest.main()
