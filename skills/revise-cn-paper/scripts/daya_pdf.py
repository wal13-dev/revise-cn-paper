"""Parse text-layer DayA exports, keeping table rows separate from colored passages."""
import re

import pymupdf

from manuscript import normalize

PCT = re.compile(r"(?:100(?:\.0+)?|\d{1,2}(?:\.\d+)?)%")
AI_COLORS = {0xEA002E: "重度疑似", 0xFCC765: "轻度疑似"}
SIM_COLORS = {0xFF0000: "相似", 0xFFA500: "引用他人"}
TOTAL_AI = "疑似AIGC全文占比"
TOTAL_SIM = "总文献相似度"
SIM_METRICS = {normalize(k): k for k in (
    TOTAL_SIM, "文献相似度（去除自引、参考）", "去除可能自引文献相似度", "去除参考文献相似度"
)}


def center(box):
    return (box[1] + box[3]) / 2


def summary(blocks, ai):
    values = {}
    cleaned = [normalize(b[4]) for b in blocks]
    if not ai:
        for i, text in enumerate(cleaned[:-1]):
            if text in SIM_METRICS and PCT.fullmatch(cleaned[i + 1]):
                values[SIM_METRICS[text]] = cleaned[i + 1]
        return values
    # The PDF content stream puts the numbers before their labels. Pair by geometry.
    for key in (TOTAL_AI, "重度疑似占比", "轻度疑似占比"):
        for block, line in zip(blocks, cleaned):
            if not (line == key or line.startswith(key + "(")):
                continue
            matches = [number for box, number in zip(blocks, cleaned)
                       if PCT.fullmatch(number) and box[0] > block[0]
                       and abs(center(box) - center(block)) < 4]
            if len(matches) == 1:
                values[key] = matches[0]
                break
    return values


def color_tag(drawings, row):
    tags = set()
    for obj in drawings:
        fill, rect = obj.get("fill"), obj["rect"]
        if not fill or len(fill) != 3 or rect.x0 < row[2] or abs(center(rect) - center(row)) > 4:
            continue
        rgb = int.from_bytes(bytes(round(v * 255) for v in fill), "big")
        if rgb in AI_COLORS:
            tags.add(AI_COLORS[rgb])
    return next(iter(tags)) if len(tags) == 1 else "未识别"


def table_rows(report, page, blocks, ai):
    drawings = None
    for b in blocks:
        row = [col.strip() for col in b[4].splitlines() if col.strip()]
        if not row or not PCT.fullmatch(row[-1]):
            continue
        if ai and len(row) == 3 and row[0].isdigit() and normalize(row[1]) == "疑似AIGC片段" + row[0]:
            if drawings is None:
                drawings = page.get_drawings()
            report["segments"].append({"id": int(row[0]), "probability": row[2],
                                       "level": color_tag(drawings, b)})
        elif len(row) == (3 if ai else 4) and all(x.isdigit() for x in row[1:-1]) and not row[0].isdigit():
            item = {"title": row[0], "characters": int(row[1]), "rate": row[-1]}
            if not ai:
                item["repeated"] = int(row[2])
            report["chapters"].append(item)


def body_regions(report, page, start_y, palette, section):
    current = None
    headings = {normalize(ch["title"]) for ch in report["chapters"]}
    if "中文摘要" in headings:
        headings.add("摘要")
    for block in page.get_text("dict", flags=0, sort=True)["blocks"]:
        if block["bbox"][1] < start_y:
            continue
        for line in block.get("lines", []):
            raw = "".join(s["text"] for s in line["spans"]).strip()
            if not raw:
                continue
            if normalize(raw) in headings or (len(raw) <= 60 and re.fullmatch(
                    r"\d+(?:[.．]\d+){1,4}\s+(?!倍|℃|%)[^。；！]+", raw)):
                section = raw[:90]
            for span in line["spans"]:
                value = span["text"]
                if not value.strip():
                    continue
                level = palette.get(span["color"])
                if not level:
                    current = None
                    continue
                if current is None or current["level"] != level or current["section"] != section:
                    current = {"level": level, "page": page.number + 1, "section": section, "text": value}
                    report["marks"].append(current)
                else:
                    current["text"] += "\n" + value
    return section


def read_basis(pdf, report, first, ai):
    """Keep source counts by type. Overlapping sources need not be additive."""
    if not ai:
        distribution = []
        for line in first.splitlines():
            match = re.fullmatch(r"(相似[\u4e00-\u9fff]{1,10}):([\d.]+%)\((\d+)字符数\)", normalize(line))
            if match and PCT.fullmatch(match[2]):
                distribution.append({"label": match[1], "rate": match[2], "characters": int(match[3])})
        if distribution:
            report["distribution"] = distribution
    formula = ("重度疑似占比=重度疑似AIGC生成的字符数/全文总字符数" if ai
               else "总文献相似度=送检文献中相似字符数/送检文献总字符数")
    for number in range(len(pdf) - 1, max(-1, len(pdf) - 3), -1):
        if formula in normalize(pdf[number].get_text()):
            report["basis"] = {"formula": formula, "page": number + 1}
            break


def parse_pdf(data):
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        if pdf.needs_pass or not 0 < len(pdf) <= 300:
            raise ValueError("加密、空白或超过 300 页的 PDF 请单独核对。")
        blocks = pdf[0].get_text("blocks")
        first = "\n".join(b[4].strip() for b in blocks)
        compact = normalize(first)
        ai = "AIGC检测结果报告单" in compact or TOTAL_AI in compact
        if not ai and TOTAL_SIM not in compact:
            return None
        name = re.search(r"检测文献[：:]\s*([^\n]+)", first)
        count = re.search(r"(?:正文)?字符数[：:\s]+(\d+)", first)
        # One visual row can share a PDF text block even when its columns are separate lines.
        labels = [(*line["bbox"], "".join(s["text"] for s in line["spans"]))
                  for block in pdf[0].get_text("dict", flags=0)["blocks"]
                  for line in block.get("lines", [])]
        report = {"kind": "aigc" if ai else "similarity",
                  "metrics": summary(labels, ai), "chapters": [], "segments": [],
                  "marks": [], "warnings": [], "_name": normalize(name[1]) if name else "",
                  "characters": int(count[1]) if count else None, "_body": False}
        # Read metadata only from the cover, never from the submitted writing.
        header = first.split("检测结论", 1)[0]
        for field, pattern in (
            ("detected_at", r"检测时间[：:][ \t]*(\d{4}-\d{2}-\d{2} \d\d:\d\d:\d\d)"),
            ("_report_id", r"报告编号[：:][ \t]*([A-Za-z0-9-]+)"),
            ("scope", r"检测范围[：:][ \t]*([^\n]+)"),
        ):
            if match := re.search(pattern, header):
                report[field] = match[1].strip()
        if ai and "疑似AIGC全文占比=重度疑似占比" in compact:
            report["scope"] = "全文占比仅计重度疑似"
        if not ai and "scope" in report:
            filters = re.search(r"过滤操作[：:]([^\n]*)", header)
            if filters:
                report["scope"] += "，过滤操作 " + (filters[1].strip() or "未注明")
        read_basis(pdf, report, first, ai)
        palette = AI_COLORS if ai else SIM_COLORS.copy()
        if not ai and "绿色文字表示自引" in normalize(pdf[-1].get_text()):
            # Match familiar PDF greens only when this PDF explicitly defines them.
            palette.update({0x008000: "自引", 0x00FF00: "自引"})
        boundary = "原文内容" if ai else "全文对比"
        section = ""
        for page in pdf:
            start_y = -1
            if not report["_body"]:
                blocks = page.get_text("blocks")
                cutoff = next((b for b in blocks if normalize(b[4]) == boundary), None)
                table_rows(report, page, [b for b in blocks if cutoff is None or b[1] < cutoff[1]], ai)
                if cutoff is None:
                    continue
                report["_body"] = True
                start_y = cutoff[3]
            section = body_regions(report, page, start_y, palette, section)
        if (TOTAL_AI if ai else TOTAL_SIM) not in report["metrics"]:
            report["warnings"].append("未可靠读出全文指标，请核对报告首页。")
        if ai and any(s["level"] == "未识别" for s in report["segments"]):
            report["warnings"].append("部分片段色块未识别，未按概率推断等级。")
        return report
