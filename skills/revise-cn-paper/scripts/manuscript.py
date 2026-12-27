"""Read draft locations and apply reviewed edits to simple DOCX paragraphs."""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import unicodedata
from bisect import bisect_right
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from lxml import etree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DOC = "word/document.xml"
# Includes units, identifiers, percentages, citation numbers and symbol signs.
LOCKED = re.compile(
    r"[\[［【][\d\s,，、\-–]+[\]］】]|[A-Za-z_][a-zA-Z0-9_./+-]*|[+\-−]?\d+(?:[.．]\d+)*"
    r"(?:\s?(?:°C|℃|%|％|‰|[kmunM]?[gAVWHzs]+|毫秒|分钟|小时|天|帧|次|张|组|人|件|米|秒|条|个|倍|元|年|月|日))?"
    r"|[≥≤<>±≠≈=⁰¹²³⁴⁵⁶⁷⁸⁹₀-₉]|[一二三四五六七八九十百千万两]+(?:次|帧|秒|组|天|人|件|张|条|个|倍|元)"
)
QUALIFIERS = re.compile(r"尚未|未能|不能|无法|未|无|不|仅|待[验证核复测确认]+|模拟|仿真|假设|预计|计划|实测|显著|证明|可能|建议")
PROTECTED_STYLE = re.compile(r"Heading|Title|Caption|TOC|Code|标题|题注|目录", re.I)
CITATION_STYLE = re.compile(r"Citation|Bibliog|Footnote|Endnote|Quote|引文|引用|参考文献|脚注|尾注", re.I)
NUMBERED_CITATION = re.compile(
    r"[\[【〔]\s*[1-9]\d*(?:\s*[,、;–—~−-]\s*\d+)*\s*[\]】〕]|\[\^[^\]\n]+\]"
)
YEAR = r"(?:1[5-9]|20)\d{2}[a-z]?"
AUTHOR_YEAR = re.compile(
    # Parenthetical references, including multiple authors and page locators.
    rf"\(\s*[A-Za-z\u4e00-\u9fff][^()。！？\n]{{0,76}}?[,\s]\s*{YEAR}(?=[,;:)\s])"
    # Narrative references. Avoid treating a bare date in parentheses as a citation.
    rf"|(?:[A-Z][A-Za-z'’\-]+|et al\.?|等)\s*\(\s*{YEAR}\s*\)"
    rf"|[\u4e00-\u9fff]{{2,8}}\s*\(\s*{YEAR}\s*\)\s*(?:指出|提出|认为|发现|研究|表明|报道|分析|证实|将|对)"
)
ATTRIBUTED = re.compile(
    r"(?:根据|据|参见|引自|摘自|出自|依据|参考)\s*《[^》\n]+》"
    r"|《[^》\n]+》[^。！？\n]{0,16}(?:指出|记载|规定|提出|显示|认为|表明|提到|写道)"
    r"|(?:指出|提出|认为|写道|记载|原文|引文|引自|文献所述)\s*[:，,]?\s*[“「『\"]"
    r"|^\s*>\s+"
)
REFERENCES = re.compile(
    r"(?:\d+(?:\.\d+)*[.、]?|[一二三四五六七八九十]+、)?"
    r"(?:参考文献(?:\(references\))?|参考资料|references|bibliography):?", re.I
)
STANDALONE_LABEL = re.compile(
    r"(?:中文|英文)?摘要|abstract|目录|致谢|附录|关键词|学号|姓名|班级|专业|指导教师|"
    r"(?:实习|课程设计|实验)(?:报告|任务书|要求)", re.I)
MONOSPACE = {"consolas", "courier new", "courier", "menlo", "monaco", "cascadia mono", "source code pro"}
NS_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def citation_reason(text):
    """An inline citation protects its entire paragraph, not just its reference number."""
    value = unicodedata.normalize("NFKC", text)
    if NUMBERED_CITATION.search(value) or AUTHOR_YEAR.search(value) or ATTRIBUTED.search(value):
        return "文献引用"
    return ""


def references_heading(text):
    return REFERENCES.fullmatch(normalize(text).strip("#*"))


def load_docx(path):
    with ZipFile(path) as z:
        info = z.infolist()
        if len(info) > 4096 or sum(f.file_size for f in info) > 256 * 1024**2:
            raise ValueError("Word 文件过大，请单独处理。")
        if len(set(z.namelist())) != len(info) or DOC not in z.namelist():
            raise ValueError("Word 部件重名或缺少正文。")
        if z.getinfo(DOC).file_size > 32 * 1024**2:
            raise ValueError("正文 XML 过大。")
        xml = z.read(DOC)
    parser = ET.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
    tree = ET.fromstring(xml, parser)
    if tree.getroottree().docinfo.doctype:
        raise ValueError("不支持含 DTD 的文档。")
    return tree


def paragraph_text(p):
    pieces = []
    for node in p.iter():
        if node.tag not in (W + "t", W + "tab", W + "br", W + "cr"):
            continue
        if next(node.iterancestors(W + "p"), None) is not p:
            continue
        if any(a.tag in (W + "del", W + "moveFrom", W + "pPr") for a in node.iterancestors()):
            continue
        pieces.append((node.text or "") if node.tag == W + "t" else " ")
    return "".join(pieces)


def code_line(p, text):
    line = text.strip()
    if re.match(r"(?:#include|def |class |import |from \w+ import |SELECT |UPDATE |INSERT |//)", line, re.I):
        return True
    # A code block can be split into many ordinary paragraphs, including closing
    # braces and continued string literals. Inspect the actual runs, not pPr defaults.
    if not line or re.search(r"[。！？]", line):
        return False
    fonts = [r.find(W + "rPr/" + W + "rFonts") for r in p.findall(W + "r")
             if any((t.text or "").strip() for t in r.findall(W + "t"))]
    if fonts and all(f is not None and any(f.get(W + k, "").casefold() in MONOSPACE
                                          for k in ("ascii", "hAnsi")) for f in fonts):
        return True
    return bool(re.match(r"(?:[{}]$|(?:if|elif|else|while|for|switch|return)\b|"
                         r"[A-Za-z_]\w*(?:(?:->|\.)\w+)*\s*(?:[+\-*/|&]?=|\())", line))


def protected(p, text):
    if reason := citation_reason(text):
        return reason
    if any(CITATION_STYLE.search(n.get(W + "val", "")) for n in p.iter(W + "pStyle", W + "rStyle")):
        return "引文或注释样式"
    if next(p.iter(W + "footnoteReference", W + "endnoteReference"), None) is not None:
        return "脚注或尾注"
    if any(a.tag != W + "body" and a.tag != W + "document" for a in p.iterancestors()):
        return "表格或嵌套段落"
    if any(n.tag not in (W + "pPr", W + "r") for n in p):
        return "域、修订或嵌入结构"
    if any(n.tag not in (W + "rPr", W + "t") for r in p.findall(W + "r") for n in r):
        return "含图、换行、域或其他对象"
    style = p.find(W + "pPr/" + W + "pStyle")
    if style is not None and PROTECTED_STYLE.search(style.get(W + "val", "")):
        return "特殊样式"
    if any(p.find(".//" + W + tag) is not None for tag in
           ("numPr", "outlineLvl", "sectPr", "vertAlign", "rPrChange", "pPrChange", "vanish")):
        return "编号、特殊字符或版式"
    compact = re.sub(r"\s+", "", text)
    if re.search(r"[_＿]{4,}|^【(?:待补充?|待填写|截图|插图|占位)】", compact):
        return "占位或填写提示"
    if re.match(r"^\s*(?:[图表]\s*\d|第.{1,8}[章节]|\[\d+\]|\d+．|(?:\d+\.)+\d*\s|参考文献)", text):
        return "标题、图表、引文或提示"
    align = p.find(W + "pPr/" + W + "jc")
    if (STANDALONE_LABEL.fullmatch(compact.rstrip("：:"))
            or (align is not None and align.get(W + "val") == "center"
                and 0 < len(compact) <= 60 and not re.search(r"[。！？]", compact))):
        return "独立标题或封面信息"
    if code_line(p, text):
        return "代码"
    if len(run_formats(p)) > 1:
        return "混合行内样式"
    return ""


def run_formats(p):
    formats = set()
    for run in p.findall(W + "r"):
        if run.find(W + "t") is not None:
            prop = run.find(W + "rPr")
            formats.add(ET.tostring(prop, method="c14n") if prop is not None else b"")
    return formats


def assignment_range(tree):
    """Protect a school assignment sheet only when both boundaries are present."""
    start = None
    for number, p in enumerate(tree.iter(W + "p"), 1):
        label = re.sub(r"\s+", "", paragraph_text(p))
        if label in {"目录", "摘要", "中文摘要", "正文"}:
            return range(start, number) if start is not None else range(0)
        if label in {"实习任务书", "课程设计任务书", "毕业设计任务书"}:
            start = number
    return range(0)


def paragraphs(tree):
    in_references = False
    field_depth = 0
    assignment = assignment_range(tree)
    for number, p in enumerate(tree.iter(W + "p"), 1):
        text = paragraph_text(p)
        if references_heading(text):
            in_references = True
        reason = "参考文献及后置部分" if in_references else protected(p, text)
        if number in assignment:
            reason = "任务书"
        if field_depth:
            reason = "跨段域"
        for tag in p.iter(W + "fldChar"):
            if next(tag.iterancestors(W + "p"), None) is not p:
                continue
            kind = tag.get(W + "fldCharType")
            field_depth = max(0, field_depth + (kind == "begin") - (kind == "end"))
        yield {"id": number, "text": text, "protected": reason}, p


def read_draft(path):
    ext = path.suffix.lower()
    if ext == ".docx":
        return [row for row, _ in paragraphs(load_docx(path)) if row["text"].strip()]
    if ext in (".txt", ".md"):
        if path.stat().st_size > 16 * 1024**2:
            raise ValueError("文本过大。")
        rows = []
        in_references = False
        for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            if not line.strip():
                continue
            if references_heading(line):
                in_references = True
            reason = "参考文献及后置部分" if in_references else citation_reason(line)
            rows.append({"id": n, "text": line, "protected": reason})
        return rows
    raise ValueError("原稿须为 DOCX 或 UTF-8 的 TXT、MD。")


def normalize(s):
    return "".join(unicodedata.normalize("NFKC", s).split())


class Index:
    """Only unique, whitespace-insensitive, normalized matches are candidates."""
    def __init__(self, rows):
        self.rows, self.starts, parts = [], [], []
        total = 0
        for row in rows:
            part = normalize(row["text"])
            if part:
                self.rows.append(row)
                self.starts.append(total)
                parts.append(part)
                total += len(part)
        self.full = "".join(parts)

    def locate(self, text):
        target = normalize(text)
        if len(target) < 8:
            return {"status": "过短，需人工定位"}
        pos = self.full.find(target)
        if pos < 0:
            return {"status": "未匹配，核对版本"}
        if self.full.find(target, pos + 1) != -1:
            return {"status": "多处匹配"}
        a = bisect_right(self.starts, pos) - 1
        b = bisect_right(self.starts, pos + len(target) - 1) - 1
        rows = self.rows[a:b + 1]
        return {"status": "唯一匹配", "start": rows[0]["id"], "end": rows[-1]["id"],
                "protected": [r["id"] for r in rows if r["protected"]]}


def declined_for_revision(record, mark, paragraph, before):
    """Require an explicit decision and independent evidence for this exact passage."""
    return (isinstance(record, dict)
            and record.get("decision") == "不添加"
            and record.get("mark") == mark and re.fullmatch(r"S[1-9]\d*", mark) is not None
            and type(record.get("id")) is int and record["id"] == paragraph
            and record.get("before") == before
            and isinstance(record.get("author_evidence"), str)
            and bool(record["author_evidence"].strip()))


def queue_permissions(queue):
    """Accept only explicitly reviewed rows. Detect stale and conflicting queue records."""
    if not isinstance(queue, dict) or not all(isinstance(queue.get(k), list) for k in ("review", "protected")):
        raise ValueError("复核队列须含 review 和 protected 数组。")
    seen, allowed = set(), {}
    for group in ("review", "protected"):
        for item in queue[group]:
            if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] < 1:
                raise ValueError("复核队列段号无效。")
            key = item["id"]
            if key in seen:
                raise ValueError(f"复核队列第 {key} 段重复或保护状态冲突。")
            seen.add(key)
            if group == "protected" or item.get("protected") != "":
                continue
            marks = item.get("marks")
            decisions = item.get("declined", {})
            before = item.get("before")
            if (not isinstance(marks, dict) or not marks or not isinstance(before, str)
                    or not isinstance(decisions, dict)):
                continue
            # A simultaneous AIGC mark must never unlock an unresolved similarity.
            if all(isinstance(mark, str) and (
                    (re.fullmatch(r"A[1-9]\d*", mark) and level in ("重度疑似", "轻度疑似"))
                    or (level == "相似" and declined_for_revision(decisions.get(mark), mark, key, before)))
                    for mark, level in marks.items()):
                allowed[key] = before
    return allowed


def apply_plan(source, plan, destination, *, queue=None):
    if source.suffix.lower() != ".docx" or destination.suffix.lower() != ".docx":
        raise ValueError("只向新的 DOCX 副本写入。")
    if not isinstance(plan, list) or not plan:
        raise ValueError("修改清单须为非空 JSON 数组。")
    if destination.exists():
        raise ValueError("输出已存在。请使用新文件名。")
    allowed = queue_permissions(queue) if queue is not None else None
    tree = load_docx(source)
    table = {row["id"]: (row, p) for row, p in paragraphs(tree)}
    expected = {}
    for edit in plan:
        if not isinstance(edit, dict) or set(edit) != {"id", "before", "after"}:
            raise ValueError("每条修改须包含 id、before 和 after。")
        key, before, after = edit["id"], edit["before"], edit["after"]
        if type(key) is not int or key not in table or key in expected:
            raise ValueError(f"段号无效或重复 {key!r}")
        row, p = table[key]
        if row["protected"]:
            raise ValueError(f"第 {key} 段受保护，{row['protected']}。")
        if allowed is not None and allowed.get(key) != row["text"]:
            raise ValueError(f"第 {key} 段受保护、未列入可修改队列或原文已变更。")
        if not isinstance(after, str) or not after.strip() or re.search(r"[\x00-\x1f\u200b-\u200f\ufeff]", after):
            raise ValueError(f"第 {key} 段新文为空或含控制字符。")
        if not row["text"].strip() or before != row["text"] or before == after:
            raise ValueError(f"第 {key} 段原文不符、为空或没有修改。")
        if citation_reason(after) or references_heading(after):
            raise ValueError(f"第 {key} 段含新增引文或参考文献标题。请先询问用户是否添加，"
                             "获明确同意后用文档工具单独补引。")
        for regex, label in [(LOCKED, "数据、标识或引用"), (QUALIFIERS, "限定语")]:
            if regex.findall(before) != regex.findall(after):
                raise ValueError(f"第 {key} 段{label}变化，请人工核对。")
        nodes = list(p.iter(W + "t"))
        nodes[0].text = after
        nodes[0].set(NS_SPACE, "preserve")
        for node in nodes[1:]:
            node.text = ""
        expected[key] = after
    result = io.BytesIO()
    with ZipFile(source) as zin, ZipFile(result, "w") as zout:
        if any(n.lower().startswith("_xmlsignatures/") for n in zin.namelist()):
            raise ValueError("不改动带数字签名的文档。")
        for item in zin.infolist():
            payload = ET.tostring(tree, encoding="UTF-8", xml_declaration=True, standalone=True) if item.filename == DOC else zin.read(item)
            zout.writestr(item, payload)
    with ZipFile(result) as check:
        if check.testzip():
            raise ValueError("输出文件完整性校验失败。")
    actual = {row["id"]: row["text"] for row, _ in paragraphs(load_docx(result))}
    if actual != {k: expected.get(k, row["text"]) for k, (row, _) in table.items()}:
        raise ValueError("写入后段落对照失败。")
    with destination.open("xb") as f:
        f.write(result.getvalue())
    return sorted(expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("draft", type=Path)
    parser.add_argument("--ids", nargs="+", type=int, help="只列出指定位置")
    parser.add_argument("--plan", type=Path, help="完整段落的 JSON 修改清单")
    parser.add_argument("--queue", type=Path, help="对应检测报告的 queue.json，仅可写入复核通过的普通段落")
    parser.add_argument("--save", type=Path, help="新的 DOCX 路径")
    args = parser.parse_args()
    if bool(args.plan) != bool(args.save) or (args.plan and args.ids) or (args.queue and not args.plan):
        parser.error("请使用 --ids 或同时提供 --plan 与 --save。")
    try:
        if args.plan:
            plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
            queue = None
            if args.queue:
                queue = json.loads(args.queue.read_text(encoding="utf-8-sig"))
                if queue is None:
                    raise ValueError("复核队列为空。")
            print("已写入并核对段号", apply_plan(args.draft, plan, args.save, queue=queue))
        else:
            for row in read_draft(args.draft):
                if not args.ids or row["id"] in args.ids:
                    print(json.dumps(row, ensure_ascii=False))
    except (ValueError, OSError, BadZipFile, ET.XMLSyntaxError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
