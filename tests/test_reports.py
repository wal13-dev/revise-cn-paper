"""Synthetic, offline regression cases. Do not use submitted papers as fixtures."""
import sys
import unittest
from pathlib import Path
from fixtures_local import test_folder as new_folder
from unittest.mock import patch
from zipfile import ZipFile

import pymupdf

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/revise-cn-paper/scripts"
sys.path.insert(0, str(SCRIPTS))
from daya import build_queue, collect, html_report, markdown, merge, parse, parts
from daya_pdf import AI_COLORS, TOTAL_AI, TOTAL_SIM, parse_pdf, summary, table_rows
from manuscript import Index, queue_permissions, read_draft

HTML = """
<html><body>
<p class="p_title">示例.docx</p><p class="p_name">检测时间：2020-01-01</p>
<div class="similar_piece">
 <div class="piece_left">
  <div class="similar_percent"><p>本段重复比例：50%</p><p>重复字符数：9</p></div>
  <p class="part">保留上下文。<green>本次记录了借阅时间</green>。</p>
 </div>
 <div class="piece_right"><p><green>比对来源的长句不能混入原文。</green></p>
  <div class="net_detail">题名：《虚构样例》</div>
 </div>
</div><script>doNotRun()</script></body></html>
"""
BRIEF = """<p class="p_title">示例.docx</p><div class="overall_conclusion_box">
<li><span>总文献相似度</span><span>2.25%</span></li>
<li><span>正文字符数</span><span>400</span></li></div>"""


def similarity_pdf(identifier="R001", scope="示例库", body=True):
    with pymupdf.open() as doc:
        p = doc.new_page()
        lines = [f"报告编号：{identifier}", "检测文献：示例.docx", "检测时间：2020-01-01 13:05:06",
                 f"检测范围：{scope}", "过滤操作：已过滤参考文献", "正文字符数：400", "检测结论",
                 TOTAL_SIM, "2.25%", "去除参考文献相似度", "1.0%", "文献相似度（去除自引、参考）", "0.5%"]
        for n, text in enumerate(lines):
            p.insert_text((20, 30 + n * 22), text, fontname="china-s", fontsize=10)
        if body:
            p = doc.new_page()
            p.insert_text((20, 30), "全文对比", fontname="china-s", fontsize=10)
            p.insert_text((20, 55), "本次记录了借阅时间", fontname="china-s", fontsize=10,
                          color=(1, 165/255, 0))  # #FFA500 in this export
        return doc.tobytes()


def make_pdf(body=True):
    with pymupdf.open() as doc:
        p = doc.new_page()
        def label(x, y, text, color=0):
            rgb = tuple(v / 255 for v in color.to_bytes(3, "big"))
            p.insert_text((x, y), text, fontname="china-s", fontsize=10, color=rgb)
        label(20, 35, "AIGC检测结果报告单")
        label(20, 65, "检测文献：示例.docx")
        label(20, 90, "字符数：400")
        for y, key, val in [(145, TOTAL_AI, "5%"), (165, "重度疑似占比", "5%"), (185, "轻度疑似占比", "10%")]:
            label(410, y, val)
            label(40, y, key)
        label(40, 210, "疑似AIGC全文占比=重度疑似占比")
        if body:
            p = doc.new_page()
            label(30, 55, "原文内容")
            label(30, 85, "第一次记录后检查借阅表。", 0xEA002E)
            label(30, 110, "中间不计入标记。")
            label(30, 130, "第二次记录后检查借阅表。", 0xFCC765)
        return doc.tobytes()


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.base = new_folder(self)

    def bundle(self):
        path = self.base / "one.zip"
        with ZipFile(path, "w") as z:
            z.writestr("../do-not-write.html", HTML.encode())
            z.writestr("综合评估.html", BRIEF.encode())
            z.writestr("ignored.js", "throw Error()")
        return path

    def test_original_not_source(self):
        item = html_report(HTML.encode())
        self.assertEqual(item["_name"], "示例.docx")
        [mark] = item["marks"]
        self.assertEqual(mark["text"], "本次记录了借阅时间")
        self.assertEqual(mark["repeated"], 9)
        self.assertIn("虚构样例", mark["sources"][0])
        self.assertNotIn("比对来源", mark["context"])

    def test_similarity_requires_source_check_before_an_overlapping_ai_edit(self):
        sim, ai = self.base / "sim.pdf", self.base / "ai.pdf"
        sim.write_bytes(similarity_pdf())
        ai.write_bytes(make_pdf())
        draft = self.base / "paper.txt"
        text = "本次记录了借阅时间。第一次记录后检查借阅表。"
        for suffix, status, ids in (
            ("", "search", []),
            ("\n参考文献\n[1] 无关的文章。", "search", []),
            ("[2]\n参考文献\n[2] 虚构的记录方法。", "verify", [3]),
        ):
            with self.subTest(suffix=suffix):
                draft.write_text(text + suffix, encoding="utf-8")
                rows = read_draft(draft)
                reports = collect([sim, ai], draft, rows=rows)
                [check] = reports[0]["references"]["checks"]
                self.assertEqual((check["status"], check["candidates"]), (status, ids))
                queue = build_queue(reports, rows)
                self.assertEqual(queue["review"], [])
                [protected] = queue["protected"]
                self.assertEqual(set(protected["marks"]), {"S1", "A1"})

    def decline_case(self, suffix=""):
        sim, ai, draft = self.base / "sim.html", self.base / "ai.pdf", self.base / "draft.txt"
        sim.write_text(HTML.replace("green>", "red>"), encoding="utf-8")
        ai.write_bytes(make_pdf())
        draft.write_text("本次记录了借阅时间。第一次记录后检查借阅表。" + suffix, encoding="utf-8")
        choice = {"mark": "S1", "id": 1, "before": read_draft(draft)[0]["text"],
                  "decision": "不添加", "author_evidence": "作者的借阅日志记录了两次操作。"}
        return sim, ai, draft, choice

    def test_decline_with_author_evidence_releases_only_the_checked_passage(self):
        sim, ai, draft, choice = self.decline_case()
        rows = read_draft(draft)
        reports = collect([sim, ai], draft, rows=rows)
        self.assertFalse(queue_permissions(build_queue(reports, rows)))
        reports = collect([sim, ai], draft, rows=rows, declined=[choice])
        queue = build_queue(reports, rows)
        [item] = queue["review"]
        self.assertEqual(item["marks"], {"S1": "相似", "A1": "重度疑似"})
        self.assertEqual(queue_permissions(queue), {1: choice["before"]})

    def test_decline_rejects_unconfirmed_stale_or_protected_passages(self):
        sim, ai, draft, choice = self.decline_case()
        for change in ({"decision": "仅保留批注"}, {"decision": "继续"}, {"decision": "同意添加"},
                       {"author_evidence": " "}, {"before": "旧版原文"}, {"id": 2}, {"mark": "S2"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                collect([sim, ai], draft, declined=[{**choice, **change}])
        with self.assertRaises(ValueError):
            collect([sim, ai], draft, declined=[choice, choice])
        quoted = self.base / "quoted.pdf"
        quoted.write_bytes(similarity_pdf())
        with self.assertRaises(ValueError):
            collect([quoted, ai], draft, declined=[choice])
        for suffix in ("[1]\n参考文献\n[1] 虚构文献。", "\n本次记录了借阅时间。"):
            sim, ai, draft, choice = self.decline_case(suffix)
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                collect([sim, ai], draft, declined=[choice])

    def test_each_similarity_in_same_paragraph_requires_its_own_decision(self):
        sim, ai, draft, choice = self.decline_case()
        rows = read_draft(draft)
        html = sim.read_text(encoding="utf-8")
        extra = html[html.index('<div class="similar_piece">'):html.index("<script>")]
        extra = extra.replace("本次记录了借阅时间", "第一次记录后检查借阅表")
        sim.write_text(html.replace("</body>", extra + "</body>"), encoding="utf-8")
        partial = collect([sim, ai], draft, declined=[choice])
        self.assertFalse(queue_permissions(build_queue(partial, rows)))
        both = collect([sim, ai], draft, declined=[choice, {**choice, "mark": "S2"}])
        self.assertEqual(queue_permissions(build_queue(both, rows)), {1: choice["before"]})

    def test_combined_html(self):
        [a] = collect([self.bundle()])
        self.assertEqual(a["metrics"][TOTAL_SIM], "2.25%")
        self.assertEqual(a["marks"][0]["local_rate"], "50%")
        self.assertNotIn("doNotRun", markdown([a]))
        self.assertFalse((self.base.parent / "do-not-write.html").exists())

    def test_quotation_in_pdf_matches_green_html_without_losing_source(self):
        path = self.bundle()
        with ZipFile(path, "a") as z:
            z.writestr("全文.pdf", similarity_pdf())
        [report] = collect([path])
        [m] = report["marks"]
        self.assertEqual((m["level"], m["page"], m["repeated"]), ("引用他人", 2, 9))
        self.assertIn("虚构样例", m["sources"][0])
        self.assertEqual(report["platform"], "daya")
        self.assertEqual(report["detected_at"], "2020-01-01 13:05:06")
        self.assertIn("示例库", report["scope"])
        self.assertIn("已过滤参考文献", report["scope"])
        self.assertEqual(report["metrics"], {TOTAL_SIM: "2.25%", "去除参考文献相似度": "1.0%",
                                            "文献相似度（去除自引、参考）": "0.5%"})
        self.assertEqual(report["metric_labels"]["去除参考文献相似度"], "去除参考文献相似度")
        self.assertNotIn("_report_id", report)
        self.assertNotIn("R001", markdown([report]))

    def test_same_title_counts_and_rates_do_not_prove_same_version(self):
        file = self.base / "mixed.zip"
        for change in ({"identifier": "R002"}, {"scope": "不同库"}):
            with self.subTest(change=change):
                with ZipFile(file, "w") as z:
                    z.writestr("全文.pdf", similarity_pdf())
                    z.writestr("简洁.pdf", similarity_pdf(body=False, **change))
                with self.assertRaises(ValueError):
                    parse(file)
        with ZipFile(file, "w") as z:
            z.writestr("全文.pdf", similarity_pdf())
            z.writestr("相似片段.html", HTML.replace("2020-01-01", "2020-01-02 13:05:06").encode())
        with self.assertRaises(ValueError):
            parse(file)

    def test_identical_pdf_passages_keep_both_attributions_for_manual_check(self):
        path = self.bundle()
        with pymupdf.open(stream=similarity_pdf(), filetype="pdf") as pdf, ZipFile(path, "a") as z:
            page = pdf.new_page()
            page.insert_text((20, 60), "本次记录了借阅时间", fontname="china-s", fontsize=10, color=(1, 0, 0))
            z.writestr("全文.pdf", pdf.tobytes())
        draft = self.base / "示例.txt"
        draft.write_text("本次记录了借阅时间。", encoding="utf8")
        reports = collect([path], draft)
        [mark] = reports[0]["marks"]
        self.assertEqual([(c["page"], c["level"]) for c in mark["pdf_candidates"]],
                         [(2, "引用他人"), (3, "相似")])
        queue = build_queue(reports, read_draft(draft))
        self.assertFalse(queue["review"])
        self.assertEqual(queue["unresolved"][0]["mark"], "S1")
        self.assertIn("PDF 第 2 页 · 引用他人", markdown(reports, queue))

    def test_distribution_and_explanation_come_from_pdf(self):
        with pymupdf.open(stream=similarity_pdf(), filetype="pdf") as pdf:
            pdf[0].insert_text((20, 370), "相似论文：2.25%（9字符数）", fontname="china-s", fontsize=10)
            pdf[1].insert_text((20, 470), "总文献相似度=送检文献中相似字符数/送检文献总字符数",
                               fontname="china-s", fontsize=10)
            file = self.base / "distribution.pdf"
            file.write_bytes(pdf.tobytes())
        [report] = collect([file])
        self.assertEqual(report["distribution"], [{"label": "相似论文", "rate": "2.25%", "characters": 9}])
        self.assertEqual(report["basis"]["page"], 2)
        self.assertIn("相似论文　9 字符", markdown([report]))
        clean = parse_pdf(similarity_pdf())
        self.assertNotIn("distribution", clean)
        self.assertNotIn("basis", clean)

    def test_number_in_section_name_and_abstract_alias(self):
        with pymupdf.open(stream=make_pdf(False), filetype="pdf") as pdf:
            page = pdf.new_page()
            for i, (line, red) in enumerate([("中文摘要\n400\n5%", False), ("原文内容", False),
                                              ("摘 要", True), ("这里是摘要文字。", True),
                                              ("3.1 11 月的样本", False), ("1.5 倍 IQR", True)]):
                page.insert_text((20, 55 + i * 65), line, fontname="china-s", fontsize=10,
                                 color=(234/255, 0, 46/255) if red else (0, 0, 0))
            result = parse_pdf(pdf.tobytes())
        self.assertEqual([m["section"] for m in result["marks"]], ["摘 要", "3.1 11 月的样本"])

    def test_secondary_rate_cannot_be_used_as_total_or_imply_zero(self):
        html = BRIEF.replace(TOTAL_SIM, "去除参考文献相似度")
        report = merge([html_report(html.encode())])
        self.assertEqual(report["metrics"], {"去除参考文献相似度": "2.25%"})
        self.assertTrue(report["warnings"])
        self.assertNotIn(TOTAL_SIM + " **0%", markdown([report]))
        for value in ("0%", "0.00%"):
            with self.subTest(value=value):
                zero = merge([html_report(BRIEF.replace("2.25%", value).encode())])
                self.assertEqual(zero["metrics"][TOTAL_SIM], value)
                self.assertEqual(zero["warnings"], [])
                self.assertEqual(zero["marks"], [])

    def test_html_context_only(self):
        r = merge([html_report(HTML.replace("green>", "i>").encode())])
        self.assertFalse(r["marks"][0]["exact_highlight"])
        self.assertTrue(r["warnings"])
        self.assertFalse(r["metrics"])

    def test_zip_limits(self):
        z = self.bundle()
        with patch("daya.MAX_BYTES", 64):
            with self.assertRaises(ValueError):
                list(parts(z))
        with ZipFile(z, "w") as f:
            for i in range(129):
                f.writestr(str(i), "")
        with self.assertRaises(ValueError):
            parse(z)

    def test_unsupported_report(self):
        path = self.base / "unknown.html"
        path.write_text("<p>支付 90%</p>", encoding="utf8")
        with self.assertRaises(ValueError):
            parse(path)

    def test_coordinates_not_order(self):
        b = [(50, 10, 90, 20, TOTAL_AI), (50, 60, 90, 70, "轻度疑似占比"),
             (200, 60, 270, 70, "30%"), (200, 10, 270, 20, "9.1%")]
        self.assertEqual(summary(b, True), {TOTAL_AI: "9.1%", "轻度疑似占比": "30%"})
        b.append((250, 10, 290, 20, "80%"))
        self.assertNotIn(TOTAL_AI, summary(b, True))

    def test_table_level_is_not_a_threshold(self):
        class Page:
            def get_drawings(self):
                return [{"rect": pymupdf.Rect(200, 21, 220, 28), "fill": (252/255, 199/255, 101/255)}]
        report = {"segments": [], "chapters": []}
        table_rows(report, Page(), [(0, 20, 110, 30, "1\n疑似AIGC片段1\n95%"),
                                     (0, 40, 110, 50, "2\n疑似AIGC片段2\n90%"),
                                     (0, 60, 120, 70, "测试\n360\n10%")], True)
        self.assertEqual([s["level"] for s in report["segments"]], ["轻度疑似", "未识别"])
        self.assertEqual(report["chapters"][0]["characters"], 360)

    def test_full_pdf_wins(self):
        file = self.base / "two.zip"
        with ZipFile(file, "w") as z:
            z.writestr("version-short.pdf", make_pdf(False))
            z.writestr("version-full.pdf", make_pdf())
        [r] = collect([file])
        self.assertEqual(r["metrics"][TOTAL_AI], "5%")
        self.assertIn("重度", r["scope"])
        self.assertEqual(r["metrics"]["轻度疑似占比"], "10%")
        self.assertEqual([m["level"] for m in r["marks"]], list(AI_COLORS.values()))
        self.assertNotIn("中间", markdown([r]))
        self.assertEqual(len(r["marks"]), 2)

    def test_simple_pdf_has_no_fake_highlights(self):
        r = merge([parse_pdf(make_pdf(False))])
        self.assertFalse(r["marks"])
        self.assertTrue(r["warnings"])

    def test_duplicate_and_conflicting_inputs(self):
        a = self.bundle()
        with self.assertRaises(ValueError):
            collect([a, a])
        with self.assertRaises(ValueError):
            merge([html_report(BRIEF.encode()), html_report(BRIEF.replace("2.25%", "0%").encode())])
        with self.assertRaises(ValueError):
            merge([html_report(BRIEF.encode()), html_report(HTML.replace("示例", "新稿").encode())])

    def test_draft_matches_two_reports(self):
        draft = self.base / "source.md"
        draft.write_text("标题\n\n第一次记录后检查借阅表。\n本次记录了 借阅时间。\n", encoding="utf-8")
        pdf = self.base / "demo.pdf"
        pdf.write_bytes(make_pdf())
        a, b = collect([self.bundle(), pdf], draft)
        self.assertEqual(a["marks"][0]["location"]["start"], 4)
        self.assertEqual(b["marks"][0]["location"]["start"], 3)
        self.assertNotIn("_name", a)
        self.assertNotIn("start", b["marks"][1]["location"])
        self.assertTrue(any("文件名" in w for w in a["warnings"]))
        self.assertTrue(any("A2" in w for w in b["warnings"]))

    def test_queue_merges_marks_splits_protected_rows_and_isolates_uncertainty(self):
        path = self.bundle()
        with ZipFile(path, "a") as z:
            z.writestr("全文.pdf", similarity_pdf())
        ai = self.base / "ai.pdf"
        ai.write_bytes(make_pdf())
        rows = [
            {"id": 1, "text": "第一次记录后", "protected": "特殊样式"},
            {"id": 3, "text": "检查借阅表。本次记录了借阅时间。AI 辅助编写。", "protected": ""},
            {"id": 4, "text": "第二次记录后检查借阅表。", "protected": ""},
            {"id": 5, "text": "第二次记录后检查借阅表。", "protected": ""},
        ]
        reports = collect([ai, path], self.base / "示例.docx", rows=rows)
        q = build_queue(reports, rows)
        self.assertEqual(q["review"], [])
        self.assertEqual({i["id"] for i in q["protected"]}, {1, 3})
        item = next(i for i in q["protected"] if i["id"] == 3)
        self.assertEqual(item["before"], rows[1]["text"])
        self.assertIn("引用他人", item["protected"])
        self.assertEqual(item["marks"], {"A1": "重度疑似", "S1": "引用他人"})
        self.assertTrue(any("引" in s for s in item["checks"]))
        self.assertTrue(any("工具" in s for s in item["checks"]))
        self.assertFalse(any("删去" in s for s in item["checks"]))
        self.assertEqual(reports[0]["marks"][0]["location"]["protected"], [1, 3])
        protected = next(i for i in q["protected"] if i["id"] == 1)
        self.assertEqual(protected["marks"], {"A1": "重度疑似"})
        self.assertEqual(q["unresolved"], [{"mark": "A2", "reason": "多处匹配"}])
        self.assertNotIn("文件名", markdown(reports, q))

    def test_reference_holds_overlapping_aigc_even_when_location_is_uncertain(self):
        rows = [{"id": 1, "text": "多次出现的文献原句。", "protected": ""},
                {"id": 2, "text": "作者独立分析的段落。", "protected": ""},
                {"id": 3, "text": "多次出现的文献原句。", "protected": ""}]
        repeated = {"id": "S1", "level": "相似", "text": rows[0]["text"],
                    "location": {"status": "多处匹配"}, "ambiguous": True,
                    "pdf_candidates": [{"level": "相似"}, {"level": "引用他人"}]}
        ai = {"id": "A1", "level": "重度疑似", "text": "".join(r["text"] for r in rows),
              "location": {"status": "唯一匹配", "start": 1, "end": 3}}
        for items in ([ai, repeated], [repeated, ai]):
            queue = build_queue([{"marks": items}], rows)
            self.assertEqual([r["id"] for r in queue["review"]], [2])
            self.assertEqual([r["id"] for r in queue["protected"]], [1, 3])
            self.assertEqual(queue["unresolved"][0]["mark"], "S1")

    def test_html_never_overrules_a_citation(self):
        draft = self.base / "示例.txt"
        draft.write_text("本次记录了借阅时间。", encoding="utf8")
        for tag in ("green", "red"):
            src = self.base / "piece.html"
            data = HTML if tag == "green" else HTML.replace("green>", "red>").replace(
                "虚构样例", "虚构样例 是否引用： 是")
            src.write_text(data, encoding="utf8")
            reports = collect([src], draft)
            q = build_queue(reports, read_draft(draft))
            self.assertFalse(q["review"])
            self.assertIn("保留待核", q["protected"][0]["protected"])

    def test_self_citation_uses_pdf_legend(self):
        for with_legend in (True, False):
            with pymupdf.open(stream=similarity_pdf(), filetype="pdf") as pdf:
                page = pdf[1]
                page.insert_text((20, 100), "这里是一段引用文字。", color=(0, 128/255, 0), fontname="china-s")
                if with_legend:
                    page.insert_text((20, 280), "绿色文字表示自引", fontname="china-s")
                r = parse_pdf(pdf.tobytes())
            self.assertEqual("自引" in [m["level"] for m in r["marks"]], with_legend)

    def test_context_only_is_never_promoted_to_editable_highlight(self):
        html = self.base / "sample.html"
        html.write_text(HTML.replace("green>", "i>"), encoding="utf8")
        draft = self.base / "sample.txt"
        draft.write_text("保留上下文。本次记录了借阅时间。", encoding="utf8")
        reports = collect([html], draft)
        self.assertEqual(reports[0]["marks"][0]["location"]["status"], "唯一匹配")
        q = build_queue(reports, read_draft(draft))
        self.assertEqual(q["review"], [])
        self.assertEqual(q["unresolved"][0]["mark"], "S1")

    def test_ambiguous_and_cross_paragraph(self):
        file = self.base / "a.txt"
        file.write_text("甲方到场以后完成签到。\n乙方登记后开门。\n甲方到场以后完成签到。\n", encoding="utf8")
        index = Index(read_draft(file))
        self.assertEqual(index.locate("甲方到场以后完成签到。")["status"], "多处匹配")
        self.assertEqual(index.locate("开门。")["status"], "过短，需人工定位")
        self.assertEqual(index.locate("完成签到。 乙方登记")["end"], 2)


if __name__ == "__main__":
    unittest.main()
