"""Offline citation triage with fictional drafts, report evidence and identifiers."""
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/revise-cn-paper/scripts"
sys.path.insert(0, str(SCRIPTS))
from references import audit_references, reference_summary


def rows(*texts):
    # Keep original paragraph IDs when the draft reader omits empty rows.
    return [{"id": i, "text": text, "protected": ""}
            for i, text in enumerate(texts, 1) if text]


def mark(text, start=1, *, end=None, number=1, sources=()):
    return {"id": f"S{number}", "text": text, "sources": list(sources),
            "location": {"status": "唯一匹配", "start": start, "end": end or start}}


class ReferenceTests(unittest.TestCase):
    def test_no_bibliography_or_only_table_of_contents(self):
        for title in ("目录", "参考文献 12", "参考文献……12"):
            with self.subTest(title=title):
                draft = rows(title, "参考文献在文末列出。", "样本按颜色分组。")
                result = audit_references(draft, [mark("样本按颜色分组。", 3)])
                self.assertIsNone(result["heading"])
                self.assertEqual(result["entries"], [])
                self.assertEqual(result["checks"][0]["status"], "search")
                self.assertEqual(result["checks"][0]["candidates"], [])

    def test_number_lists_and_ranges_point_to_real_paragraphs(self):
        for citation in ("［１，３－５］", "【1、3—5】", "[1][3–5]", "〔1;3~5〕"):
            with self.subTest(citation=citation):
                text = "样本按颜色分组" + citation + "。"
                draft = rows("参考文献 12", text, "", "五、参考文献", "［１］ 文献甲",
                             "2. 文献乙", "3、文献丙", "4) 文献丁", "【5】 文献戊")
                result = audit_references(draft, [mark(text, 2)])
                self.assertEqual(result["heading"], 4)
                [check] = result["checks"]
                self.assertEqual(check["status"], "verify")
                self.assertEqual(check["candidates"], [5, 7, 8, 9])
                self.assertEqual(check["missing_labels"], [])

    def test_nearby_citation_is_only_a_lead(self):
        text = "上一句的计算见文献[7]。分组原则另行制定。"
        draft = rows(text, "参考文献", "[7] 虚构的计算规则。")
        direct, nearby = audit_references(draft, [
            mark("上一句的计算见文献[7]。"),
            mark("分组原则另行制定。", number=2),
        ])["checks"]
        for item in (direct, nearby):
            self.assertEqual(item["status"], "verify")
            self.assertEqual(item["candidates"], [3])
        self.assertNotEqual(direct["reasons"], nearby["reasons"])
        self.assertEqual(nearby["mark"], "S2")

    def test_source_title_and_doi_do_not_establish_support(self):
        text = "样本按颜色分组。"
        draft = rows(text, "6. References", "[1] 甲. 虚构分组方法.",
                     "https://example.invalid/manual", "乙. 另一虚构方法.",
                     "DOI: 10.99999/Example.Sample", "Appendix A", "[3] 附录样本。")
        result = audit_references(draft, [
            mark(text, sources=["题名：《虚构 分组方法》 是否引用：否"]),
            mark(text, number=2, sources=["https://doi.org/10.99999/example.sample."]),
            mark(text, number=3, sources=["题名：《附录样本》", "DOI: 10.99999/example.sample2"]),
        ])
        self.assertEqual(len(result["entries"]), 2)
        self.assertIn("https://example.invalid/manual", result["entries"][0]["text"])
        self.assertEqual([(c["status"], c["candidates"]) for c in result["checks"]],
                         [("verify", [3]), ("verify", [5]), ("search", [])])

    def test_missing_label_requires_lookup_despite_other_matches(self):
        text = "分组方法见文献[1–3]。"
        draft = rows(text, "参考文献", "[1] 虚构分组方法", "[3] 颜色样本表")
        [check] = audit_references(draft, [mark(text, sources=["题名：《虚构分组方法》"])])["checks"]
        self.assertEqual(check["status"], "search")
        self.assertEqual(check["candidates"], [3, 4])
        self.assertEqual(check["missing_labels"], ["2"])

    def test_bibliography_and_its_continuation_are_left_untouched(self):
        draft = rows("研究正文。", "## 参考文献", "[1] 样本集", "https://example.invalid/data",
                     "附录 B", "这里记述独立操作。")
        result = audit_references(draft, [
            mark("[1] 样本集", 3), mark("https://example.invalid/data", 4, number=2),
            mark("[1] 样本集\nhttps://example.invalid/data", 3, end=4, number=3),
            mark("这里记述独立操作。", 6, number=4),
        ])
        self.assertEqual([c["status"] for c in result["checks"]],
                         ["bibliography", "bibliography", "bibliography", "search"])
        self.assertEqual(len(result["entries"]), 1)

    def test_unresolved_or_context_only_marks_need_location_first(self):
        text = "分组依据见文献[1]。"
        draft = rows(text, "参考文献", "[1] 分组规则")
        for change in ({"location": {"status": "未匹配，核对版本"}},
                       {"location": {"status": "多处匹配"}}, {"ambiguous": True},
                       {"exact_highlight": False}, {"location": {}}):
            with self.subTest(change=change):
                [check] = audit_references(draft, [{**mark(text), **change}])["checks"]
                self.assertEqual(check["status"], "locate")

    def test_pending_checks_prompt_for_consent_but_existing_entries_do_not(self):
        draft = rows("样本分组。", "方法见文献[1]。", "参考文献", "[1] 分组方法")
        for i in (1, 2, 4):
            result = audit_references(draft, [mark(draft[i-1]["text"], i)])
            message = "\n".join(reference_summary(result, str))
            with self.subTest(row=i):
                self.assertEqual("逐条询问是否添加" in message, i != 4)
                self.assertEqual("用户明确同意前，只做批注" in message, i != 4)

    def test_summary_exposes_only_matched_entries_and_escapes_their_text(self):
        text = "分组依据见文献[1]。"
        draft = rows(text, "参考文献", "[1] 虚构条目 <甲>", "[2] 未涉及的条目")
        result = audit_references(draft, [mark(text)])
        summary = "\n".join(reference_summary(result, lambda s: s.replace("<甲>", "&lt;甲&gt;")))
        self.assertIn("&lt;甲&gt;", summary)
        self.assertNotIn("<甲>", summary)
        self.assertNotIn("未涉及的条目", summary)
        empty = audit_references(draft, [])
        self.assertEqual(empty["checks"], [])
        self.assertNotIn("虚构条目", "\n".join(reference_summary(empty, str)))


if __name__ == "__main__":
    unittest.main()
