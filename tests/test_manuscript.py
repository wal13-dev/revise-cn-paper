"""Word package tests using synthetic XML only."""
import sys
import unittest
from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZipFile

from fixtures_local import test_folder as new_folder

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/revise-cn-paper/scripts"
sys.path.insert(0, str(SCRIPTS))
from manuscript import W, apply_plan, citation_reason, read_draft

BEFORE = "根据记录可以看出，本组共记录了 8 次读数。"
AFTER = "本组共记录了 8 次读数。"
PLAN = {"id": 2, "before": BEFORE, "after": AFTER}
XML = f"""<w:document xmlns:w="{W[1:-1]}"><w:body>
<w:p/>
<w:p><w:pPr><w:spacing w:after="30"/></w:pPr>
<w:r><w:t>{BEFORE[:9]}</w:t></w:r><w:r><w:t>{BEFORE[9:]}</w:t></w:r></w:p>
<w:p><w:r><w:t>系统处于模拟状态，尚未实测。</w:t></w:r></w:p>
<w:tbl><w:tr><w:tc><w:p><w:r><w:t>表中数据</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
<w:p><w:r><w:t>重要</w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>内容</w:t></w:r></w:p>
<w:p><w:hyperlink><w:r><w:t>查阅文档</w:t></w:r></w:hyperlink></w:p>
<w:p><w:r><w:drawing/></w:r><w:r><w:t>嵌入的图</w:t></w:r></w:p>
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>心得</w:t></w:r></w:p>
<w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
<w:p><w:r><w:t>书名</w:t></w:r></w:p>
</w:body></w:document>"""


class WordTests(unittest.TestCase):
    def setUp(self):
        base = new_folder(self)
        self.src, self.dst = base / "原稿.docx", base / "新稿.docx"
        with ZipFile(self.src, "w") as file:
            file.writestr("word/document.xml", XML.encode())
            file.writestr("word/media/example.bin", b"keep image bytes")
            file.writestr("word/styles.xml", b"<styles/>")

    def test_unchanged_non_body_parts_and_source(self):
        snapshot = self.src.read_bytes()
        original = read_draft(self.src)
        self.assertEqual(apply_plan(self.src, [PLAN], self.dst), [2])
        self.assertEqual(self.src.read_bytes(), snapshot)
        new = read_draft(self.dst)
        self.assertEqual(new[0]["text"], AFTER)
        self.assertEqual(new[1:], original[1:])
        with ZipFile(self.src) as a, ZipFile(self.dst) as b:
            self.assertEqual(a.namelist(), b.namelist())
            self.assertIn(b'w:after="30"', b.read("word/document.xml"))
            for name in a.namelist():
                if name != "word/document.xml":
                    self.assertEqual(a.read(name), b.read(name))

    def test_stale_duplicate_and_invalid_plan(self):
        for plan in [[], [PLAN, PLAN], [{**PLAN, "before": "过期原文"}],
                     [{**PLAN, "id": 80}], [{**PLAN, "id": True}],
                     [{**PLAN, "after": " "}], [{"after": "错误结构"}]]:
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                apply_plan(self.src, plan, self.dst)
            self.assertFalse(self.dst.exists())

    def test_guarded_tokens(self):
        for altered in ("本组共记录了 9 次读数。", "本组共记录了 8 次读数[3]。",
                        "本组共记录了 8 帧读数。", "本组共记录了 8 次\u200b读数。"):
            with self.subTest(text=altered), self.assertRaises(ValueError):
                apply_plan(self.src, [{**PLAN, "after": altered}], self.dst)
            self.assertFalse(self.dst.exists())

    def test_plain_edits_cannot_introduce_new_attributions_or_bibliography(self):
        text = "在当年对样本进行分组。"
        self.make_paragraphs([f"<w:r><w:t>{text}</w:t></w:r>"])
        for after in ("根据《示例研究》对样本进行分组。", "对样本进行分组[1]。", "参考文献"):
            with self.subTest(after=after), self.assertRaisesRegex(ValueError, "询问用户是否添加"):
                apply_plan(self.src, [{"id": 1, "before": text, "after": after}], self.dst)
            self.assertFalse(self.dst.exists())

    def test_inline_citation_blocks_rewriting_words_even_if_number_is_unchanged(self):
        examples = [
            "文中采用此方法[1]。", "文中采用此方法［１，３－５］。", "文中采用此方法【2、4—6】。",
            "文中采用此方法[2][3]。", "文中采用此方法（张某等，2020）。",
            "文中采用此方法 (Smith et al., 2021a, p. 32)。", "张某（2021）提出此方法。",
            "Chen (2018) 提出此方法。", "文中采用此方法[^note]。",
            "《示例研究》指出，宜采用此方法。", "作者写道：“采用此方法。”",
        ]
        self.make_paragraphs([f"<w:r><w:t>{text[:-3]}</w:t></w:r><w:r><w:t>{text[-3:]}</w:t></w:r>"
                              for text in examples] + ["<w:r><w:t>作者的独立分析。</w:t></w:r>"])
        for i, text in enumerate(examples, 1):
            edit = {"id": i, "before": text, "after": text.replace("此方法", "另一个方法")}
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "文献引用"):
                apply_plan(self.src, [edit], self.dst)
            self.assertFalse(self.dst.exists())
        keep = {"id": len(examples) + 1, "before": "作者的独立分析。", "after": "作者的分析。"}
        apply_plan(self.src, [keep], self.dst)
        self.assertEqual([r["text"] for r in read_draft(self.dst)[:-1]], examples)

    def make_paragraphs(self, contents):
        body = "".join(f"<w:p>{content}</w:p>" for content in contents)
        with ZipFile(self.src, "w") as file:
            file.writestr("word/document.xml", f'<w:document xmlns:w="{W[1:-1]}"><w:body>'
                          f'{body}</w:body></w:document>'.encode())

    def test_citation_styles_fields_and_notes(self):
        self.make_paragraphs([
            '<w:pPr><w:pStyle w:val="Quote"/></w:pPr><w:r><w:t>引文段落</w:t></w:r>',
            '<w:r><w:rPr><w:rStyle w:val="Citation"/></w:rPr><w:t>引文字符</w:t></w:r>',
            '<w:r><w:t>脚注正文</w:t><w:footnoteReference w:id="1"/></w:r>',
            '<w:r><w:t>尾注正文</w:t><w:endnoteReference w:id="1"/></w:r>',
            '<w:fldSimple w:instr="CITATION Example"><w:r><w:t>引文域</w:t></w:r></w:fldSimple>',
            '<w:r><w:t>五、参考文献</w:t></w:r>',
            '<w:r><w:t>文献条目</w:t></w:r>',
        ])
        rows = read_draft(self.src)
        self.assertEqual(len(rows), 7)
        self.assertTrue(all(row["protected"] for row in rows))

    def test_non_citation_technical_text_and_plain_text_references(self):
        for text in ("记录日期为 2022 年。", "本次观测（2021）共记录 3 次。",
                     "令 y = x + 1。", "概率范围为 [0,1]。", "读取 arr[0] 中的记录。"):
            self.assertFalse(citation_reason(text), text)
        for ext, heading in [(".md", "## 参考文献"), (".txt", "6. References")]:
            file = self.src.with_suffix(ext)
            file.write_text(f"普通文本\n\n有来源的结果［2–4］。\n{heading}\n某刊某期", encoding="utf8")
            rows = read_draft(file)
            self.assertEqual([row["id"] for row in rows], [1, 3, 4, 5])
            self.assertFalse(rows[0]["protected"])
            self.assertTrue(all(row["protected"] for row in rows[1:]))

    def test_queue_denies_report_only_citations_and_conflicts(self):
        item = {"id": 2, "before": BEFORE, "protected": "", "marks": {"A1": "重度疑似"}}
        for queue in (
            {}, {"review": [], "protected": [item]},
            {"review": [item], "protected": [item]},
            {"review": [item, item], "protected": []},
            {"review": [{**item, "id": 7}], "protected": []},
            {"review": [{**item, "before": "不同版本"}], "protected": []},
            {"review": [{**item, "protected": "文献引用"}], "protected": []},
            *({"review": [{**item, "marks": {"S1": level, "A1": "重度疑似"}}], "protected": []}
              for level in ("引用他人", "自引", "未知标注", "相似", "重度疑似")),
        ):
            with self.subTest(queue=queue), self.assertRaises(ValueError):
                apply_plan(self.src, [PLAN], self.dst, queue=queue)
            self.assertFalse(self.dst.exists())
        self.assertEqual(apply_plan(self.src, [PLAN], self.dst, queue={"review": [item], "protected": []}), [2])

    def test_batch_stops_if_qualifier_changes(self):
        second = {"id": 3, "before": "系统处于模拟状态，尚未实测。", "after": "系统已实测。"}
        with self.assertRaisesRegex(ValueError, "限定语"):
            apply_plan(self.src, [PLAN, second], self.dst)
        self.assertFalse(self.dst.exists())

    def test_declined_similarity_is_checked_again_at_word_write(self):
        record = {"mark": "S1", "id": 2, "decision": "不添加", "before": BEFORE,
                  "author_evidence": "本组的读数记录表中有对应的八行数据"}
        row = {"id": 2, "before": BEFORE, "protected": "",
               "marks": {"S1": "相似", "A1": "重度疑似"}}

        def queue(entry):
            return {"review": [{**row, "declined": {"S1": entry}}], "protected": []}

        for mismatch in ({"mark": "S2"}, {"id": 3}, {"decision": "仅保留批注"},
                         {"decision": "同意添加"}, {"author_evidence": " "}, {"before": "旧版"}):
            with self.subTest(mismatch=mismatch), self.assertRaises(ValueError):
                apply_plan(self.src, [PLAN], self.dst, queue=queue({**record, **mismatch}))
            self.assertFalse(self.dst.exists())
        for change in ("本组共记录了 9 次读数。", "本组共记录了 8 次读数[1]。"):
            with self.subTest(change=change), self.assertRaises(ValueError):
                apply_plan(self.src, [{**PLAN, "after": change}], self.dst, queue=queue(record))
        self.assertEqual(apply_plan(self.src, [PLAN], self.dst, queue=queue(record)), [2])
        self.assertEqual(read_draft(self.dst)[0]["text"], AFTER)
        self.assertEqual(read_draft(self.dst)[1:], read_draft(self.src)[1:])

    def test_complex_sections(self):
        for row in read_draft(self.src):
            if row["id"] >= 4:
                edit = {"id": row["id"], "before": row["text"], "after": "更新内容"}
                with self.subTest(id=row["id"]), self.assertRaises(ValueError):
                    apply_plan(self.src, [edit], self.dst)
                self.assertFalse(self.dst.exists())

    def test_manual_headings_placeholders_and_code(self):
        mono = '<w:rPr><w:rFonts w:ascii="Consolas"/></w:rPr>'
        centered = '<w:pPr><w:jc w:val="center"/></w:pPr>'
        # No named style, and each source line is a separate Word paragraph.
        blocked = [
            ("摘　要", "", ""), ("目 录", "", ""), ("学  号：", "", ""),
            ("传输过程分析", centered, ""), ("小组分工：________", "", ""),
            ("【待补充】实验记录", "", ""),
            ("if (p->count <= 0) {", "", ""), ("}", "", ""),
            ("    result = cursor.fetchone()", "", ""), ("return result", "", ""),
            ('    "FROM results"', "", mono), ("    continue", "", mono),
        ]
        allowed = [
            ("摘要中的采样次数需要核对。", "", ""),
            ("monitor.c 中的函数每次收到数据后进行判断。", "", ""),
            ("ESP32 与终端采用串口通信。", "", mono),
            ("程序以 T = 15 为条件开始计数。", "", ""),
        ]
        paragraphs_xml = "".join(
            f"<w:p>{props}<w:r>{font}<w:t>{escape(text)}</w:t></w:r></w:p>"
            for text, props, font in blocked + allowed)
        with ZipFile(self.src, "w") as file:
            file.writestr("word/document.xml", f'<w:document xmlns:w="{W[1:-1]}"><w:body>'
                          f'{paragraphs_xml}</w:body></w:document>'.encode())
        rows = read_draft(self.src)
        self.assertEqual(len(rows), len(blocked + allowed))
        for row in rows[:len(blocked)]:
            edit = {"id": row["id"], "before": row["text"], "after": row["text"] + "。"}
            with self.subTest(id=row["id"]), self.assertRaisesRegex(ValueError, "受保护"):
                apply_plan(self.src, [edit], self.dst)
        self.assertFalse(self.dst.exists())
        self.assertTrue(all(not row["protected"] for row in rows[len(blocked):]))

    def test_assignment_sheet_must_have_an_end_marker(self):
        for boundary in ("目 录", "摘　要", "非边界"):
            labels = ["实习任务书", "按要求完成记录。", boundary, "采集后核对记录。"]
            body = "".join(f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>" for t in labels)
            with ZipFile(self.src, "w") as file:
                file.writestr("word/document.xml", f'<w:document xmlns:w="{W[1:-1]}"><w:body>'
                              f'{body}</w:body></w:document>'.encode())
            rows = read_draft(self.src)
            with self.subTest(boundary=boundary):
                self.assertEqual(bool(rows[1]["protected"]), boundary != "非边界")
                self.assertFalse(rows[-1]["protected"])

    def test_no_overwrite(self):
        self.dst.write_bytes(b"existing")
        for target in (self.src, self.dst):
            with self.assertRaises(ValueError):
                apply_plan(self.src, [PLAN], target)
        self.assertEqual(self.dst.read_bytes(), b"existing")

    def test_signed_and_entity_docs(self):
        with ZipFile(self.src, "a") as z:
            z.writestr("_xmlsignatures/sig1.xml", b"signature")
        with self.assertRaisesRegex(ValueError, "数字签名"):
            apply_plan(self.src, [PLAN], self.dst)
        with ZipFile(self.src, "w") as z:
            z.writestr("word/document.xml", ('<!DOCTYPE x [<!ENTITY x "text">]>' + XML).encode())
        with self.assertRaisesRegex(ValueError, "DTD"):
            read_draft(self.src)


if __name__ == "__main__":
    unittest.main()
