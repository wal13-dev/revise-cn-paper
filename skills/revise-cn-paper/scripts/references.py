"""Local bibliography triage. Candidate links require a human reading of the source."""
from __future__ import annotations

import re
import unicodedata

from manuscript import NUMBERED_CITATION, normalize, references_heading

ENTRY = re.compile(r"^\s*(?:[\[【〔]\s*(\d{1,6})\s*[\]】〕]|(\d{1,6})[.、)](?!\d))\s*")
END = re.compile(r"^(?:附录|致谢|后记|作者声明|学术诚信声明|附表|Appendix|Acknowledg[e]?ments)", re.I)
DOI = re.compile(r"10\.\d{4,9}/[-._;()/:a-z0-9]+", re.I)


def bibliography(rows):
    """Read the last stand-alone heading, including wrapped URL/DOI lines."""
    boundary = next((i for i in reversed(range(len(rows))) if references_heading(rows[i]["text"])), None)
    if boundary is None:
        return None, [], set()
    heading = rows[boundary]["id"]
    entries, positions = [], {heading}
    for row in rows[boundary + 1:]:
        raw = row["text"].strip()
        value = unicodedata.normalize("NFKC", raw).strip("#* ")
        if END.match(value):
            break
        if not value:
            continue
        positions.add(row["id"])
        match = ENTRY.match(value)
        if entries and not match and re.match(r"(?:https?://|doi\b|10\.\d{4,9}/)", value, re.I):
            entries[-1]["text"] += "\n" + raw
            continue
        label = (match[1] or match[2]) if match else ""
        entries.append({"id": row["id"], "label": label, "text": raw})
    return heading, entries, positions


def labels(text):
    found = set()
    for match in NUMBERED_CITATION.finditer(unicodedata.normalize("NFKC", text)):
        if match[0].startswith("[^"):
            continue
        for part in re.split("[,、;]", match[0][1:-1]):
            numbers = re.findall(r"\d{1,6}", part)
            if len(numbers) == 1:
                found.add(numbers[0])
            elif len(numbers) == 2:
                a, b = map(int, numbers)
                if 0 <= b - a <= 100:
                    found.update(str(i) for i in range(a, b + 1))
    return found


def identifiers(text):
    return {s.lower().rstrip(".,;)") for s in DOI.findall(unicodedata.normalize("NFKC", text))}


def audit_references(rows, marks):
    """Keep nearby citations separate from direct ones. Never infer source support."""
    heading, entries, positions = bibliography(rows)
    checks = []
    for mark in marks:
        loc = mark.get("location", {})
        exact = (loc.get("status") == "唯一匹配" and not mark.get("ambiguous")
                 and mark.get("exact_highlight") is not False)
        spans = [r for r in rows if exact and loc["start"] <= r["id"] <= loc["end"]]
        inside = bool(spans) and all(r["id"] in positions for r in spans)
        numbers = labels(mark["text"])
        nearby = set().union(*(labels(r["text"]) for r in spans)) - numbers
        sources = "\n".join(mark.get("sources", []))
        dois = identifiers(mark["text"]) | identifiers(sources)
        titles = [normalize(s).casefold() for s in re.findall("《([^》]+)》", sources + "\n" + mark["text"])]
        matches, reasons = [], []
        for entry in entries:
            why = []
            if entry["label"] in numbers:
                why.append("标色内引注")
            elif entry["label"] in nearby:
                why.append("同段引注，可能属于别句")
            if dois & identifiers(entry["text"]):
                why.append("DOI 一致")
            if any(t and t in normalize(entry["text"]).casefold() for t in titles):
                why.append("题名线索")
            if why:
                matches.append(entry["id"])
                reasons.append(f"第 {entry['id']} 段（{'、'.join(why)}）")
        dangling = (numbers | nearby) - {e["label"] for e in entries}
        if not spans:
            status = "locate"
        elif inside:
            status = "bibliography"
        elif matches and not dangling:
            status = "verify"
        else:
            status = "search"
        checks.append({"mark": mark["id"], "status": status, "candidates": matches,
                       "reasons": reasons, "missing_labels": sorted(dangling)})
    return {"heading": heading, "entries": entries, "checks": checks}


ACTIONS = {
    "locate": "先人工定位并查文献，无法对应时检索",
    "bibliography": "属于文后题录，原样保留",
    "verify": "核读候选原文，支持则保留，否则检索",
    "search": "核查未编号条目后检索出处，批注并询问是否添加",
    "declined": "不添加该文献，按段落复核结果修订自写内容",
}


def reference_summary(audit, escape):
    heading = audit["heading"]
    note = (f"第 {heading} 段起识别到 {len(audit['entries'])} 条候选题录。"
            if heading else "未识别到独立参考文献标题。请检查自动编号、脚注、尾注及未分节题录。")
    lines = ["## 先核对参考文献", "", note + "编号和题名只能用于定位。核实前保留原文，不自动补引。", ""]
    if not audit["checks"]:
        return lines + ["未提取到相似标注，无可逐条核对的查重片段。", ""]
    if any(c["status"] not in ("bibliography", "declined") for c in audit["checks"]):
        lines += ["若需补引，在对话中列出候选题名、链接、证据与位置，逐条询问是否添加。"
                  "用户明确同意前，只做批注，不新增引注或题录。选择不添加后，按规则修订已核实的自写内容。", ""]
    lines += ["| 标注 | 现有文献线索 | 后续操作 |", "|---|---|---|"]
    for check in audit["checks"]:
        clues = list(check["reasons"])
        if check["missing_labels"]:
            clues.append("正文编号未配对 " + "、".join(check["missing_labels"]))
        lines.append(f"| {check['mark']} | {'，'.join(clues) or '无明确对应'} | {ACTIONS[check['status']]} |")
    lines.append("")
    candidates = {v for c in audit["checks"] for v in c["candidates"]}
    for entry in audit["entries"]:
        if entry["id"] in candidates:
            lines += [f"- 第 {entry['id']} 段　{escape(entry['text'])}"]
    return lines + [""]
