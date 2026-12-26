"""Extract local DayA ZIP, PDF or HTML evidence without uploading or altering a draft."""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path
from collections import defaultdict
from zipfile import BadZipFile, ZipFile

from bs4 import BeautifulSoup

from daya_pdf import PCT, SIM_METRICS, TOTAL_AI, TOTAL_SIM, parse_pdf
from manuscript import Index, normalize, read_draft

MAX_BYTES = 64 * 1024**2
SUPPORTED = (".pdf", ".html", ".htm")
PRIORITY = {"相似": 0, "引用他人": 0, "重度疑似": 1, "轻度疑似": 2}


def parts(path):
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("输入超过 64 MiB，请单独提供所需报告。")
    ext = path.suffix.lower()
    if ext == ".zip":
        with ZipFile(path) as z:
            infos = z.infolist()
            if len(infos) > 128 or sum(i.file_size for i in infos) > MAX_BYTES:
                raise ValueError("压缩包解压后总大小或文件数超过限制。")
            for info in infos:
                suffix = Path(info.filename).suffix.lower()
                if suffix in SUPPORTED and not info.is_dir():
                    # Never extract member paths, load external resources or execute scripts.
                    yield suffix, z.read(info)
    elif ext in SUPPORTED:
        yield ext, path.read_bytes()
    else:
        raise ValueError("请输入大雅 ZIP、PDF 或 HTML。原稿使用 --draft。")


def html_report(data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("gb18030")
    soup = BeautifulSoup(text, "html.parser")
    content = soup.select(".similar_piece")
    if not content and not soup.select_one(".overall_conclusion_box"):
        return None
    title = soup.select_one(".p_title")
    report = {"kind": "similarity", "metrics": {}, "chapters": [], "segments": [],
              "marks": [], "warnings": [], "_name": normalize(title.get_text()) if title else "",
              "_body": False, "characters": None}
    if stamp := soup.select_one(".p_name"):
        time = re.search(r"检测时间[：:]\s*(\d{4}-\d{2}-\d{2} \d\d:\d\d:\d\d)", stamp.get_text())
        if time:
            report["detected_at"] = time[1]
    for line in soup.select(".overall_conclusion_box li"):
        cells = [normalize(t.get_text()) for t in line.select("span")]
        if len(cells) == 2 and cells[0] in SIM_METRICS and PCT.fullmatch(cells[1]):
            report["metrics"][SIM_METRICS[cells[0]]] = cells[1]
        if len(cells) == 2 and cells[0] == "正文字符数" and cells[1].isdigit():
            report["characters"] = int(cells[1])
    for piece in content:
        original = piece.select_one(".piece_left .part")
        if not original:
            continue
        meta = piece.select_one(".piece_left .similar_percent")
        count = re.search(r"重复字符数[：:](\d+)", normalize(meta.get_text())) if meta else None
        rate = re.search(r"本段重复比例[：:]([\d.]+%)", normalize(meta.get_text())) if meta else None
        sources = [" ".join(t.stripped_strings) for t in piece.select(".piece_right .net_detail")]
        # In 相似片段.html even third-party quotations use the literal <green> tag.
        snippets = [x.get_text().strip() for x in original.select("green, red, yellow, font[color='red']")
                    if x.get_text().strip()]
        mark = {"level": "相似", "text": "\n".join(snippets) or original.get_text().strip(),
                "context": original.get_text().strip(), "exact_highlight": bool(snippets),
                "section": "", "page": None, "sources": sources,
                "repeated": int(count[1]) if count else None, "local_rate": rate[1] if rate else None}
        if mark["text"]:
            report["marks"].append(mark)
    return report


def merge(items):
    kinds = {r["kind"] for r in items}
    names = {r["_name"] for r in items if r["_name"]}
    counts = {r["characters"] for r in items if r["characters"]}
    if len(kinds) != 1 or len(names) > 1 or len(counts) > 1:
        raise ValueError("同一压缩包含不同文稿或检测类型，请分开提供。")
    if sum(bool(r["_body"]) for r in items) > 1:
        raise ValueError("同一压缩包里有多份全文，请选定一个版本。")
    report = max(items, key=lambda x: (x["_body"], len(x["chapters"]), len(x["metrics"])))
    report["characters"] = next(iter(counts), None)
    report["_name"] = next(iter(names), "")
    report["platform"] = "daya"
    for key in ("detected_at", "_report_id", "scope"):
        values = {r[key] for r in items if r.get(key)}
        if len(values) > 1:
            raise ValueError("同包报告的检测时间、编号或范围有冲突，请按版本拆开。")
        if values and key != "_report_id":
            report[key] = values.pop()
    report.pop("_report_id", None)
    for src in items:
        for key, val in src["metrics"].items():
            if key in report["metrics"] and report["metrics"][key] != val:
                raise ValueError("同包报告的指标冲突，请按版本拆开。")
            report["metrics"][key] = val
    if report["kind"] == "similarity":
        detailed = [m for r in items for m in r["marks"] if "context" in m]
        pdf_by_text = defaultdict(list)
        for mark in report["marks"]:
            if "context" not in mark:
                pdf_by_text[normalize(mark["text"])].append(mark)
        repeated = {text for text, matches in pdf_by_text.items() if len(matches) > 1}
        if repeated:
            report["warnings"].append("相同文字在 PDF 多处标色，请逐一核实页码和引用归属。")
            for text in repeated:
                for mark in pdf_by_text[text]:
                    mark["ambiguous"] = True
        if detailed:
            html_texts = {normalize(m["text"]) for m in detailed}
            for m in detailed:
                matches = pdf_by_text.get(normalize(m["text"]), [])
                if len(matches) == 1:
                    m.update(page=matches[0]["page"], section=matches[0]["section"], level=matches[0]["level"])
                elif len(matches) > 1:
                    m["ambiguous"] = True
                    m["pdf_candidates"] = [{k: p[k] for k in ("page", "section", "level")} for p in matches]
                if not m["exact_highlight"]:
                    report["warnings"].append("部分 HTML 仅定位到原段，不能视为整段重复。")
            unmatched = [p for text, marks in pdf_by_text.items() if text not in html_texts for p in marks]
            if unmatched:
                report["warnings"].append("PDF 和 HTML 标记未完全对齐，请人工核对。")
            report["marks"] = detailed + unmatched
    report["metric_labels"] = {k: k for k in report["metrics"]}
    is_sim = report["kind"] == "similarity"
    report["metric_labels"]["chapters.rate"] = "章节相似度" if is_sim else "章节重度疑似占比"
    total = report["metrics"].get(TOTAL_SIM if is_sim else TOTAL_AI)
    if not total:
        report["warnings"].append("缺少全文指标，不能用局部比例代替。")
    if report["chapters"] and report["characters"]:
        subtotal = sum(ch["characters"] for ch in report["chapters"])
        if subtotal != report["characters"]:
            report["warnings"].append(f"章节表字数合计 {subtotal}，与送检字符数不同。全文比例以首页为准。")
    if not report["marks"] and not (is_sim and re.fullmatch(r"0(?:\.0+)?%", total or "")):
        report["warnings"].append("未提取到正文标注。请核对是否为简洁版、无标注或版式变化。")
    return report


def parse(path):
    groups = []
    for ext, data in parts(path):
        r = parse_pdf(data) if ext == ".pdf" else html_report(data)
        if r:
            groups.append(r)
    if not groups:
        raise ValueError("未识别到受支持的大雅报告，请提供含文字层的全文 PDF 或相似片段 HTML。")
    return merge(groups)


def collect(paths, draft=None, *, rows=None):
    reports = [parse(p) for p in paths]
    if len({r["kind"] for r in reports}) < len(reports):
        raise ValueError("每次每类报告只选一份，请把不同版本分开运行。")
    if any(len({r[k] for r in reports if r[k]}) > 1 for k in ("_name", "characters")):
        raise ValueError("两份报告的送检文件名或字符数不一致。请核对版本或分开运行。")
    index = Index(rows if rows is not None else read_draft(draft)) if draft else None
    for r in reports:
        if len(reports) > 1 and (not r["_name"] or not r["characters"]):
            r["warnings"].append("缺少版本信息，需确认两份报告对应同一稿件。")
        if draft and r["_name"] and normalize(draft.name) != r["_name"]:
            r["warnings"].append("原稿文件名与送检名称不同，需核对版本。")
        r.pop("_name")
        r.pop("_body")
        r["marks"].sort(key=lambda mark: PRIORITY[mark["level"]])
        for i, mark in enumerate(r["marks"], 1):
            mark["id"] = ("A" if r["kind"] == "aigc" else "S") + str(i)
            if index:
                mark["location"] = index.locate(mark["text"])
                if mark["location"]["status"] != "唯一匹配":
                    # PDF line wraps may cross paragraphs. Anchors are hints, never automatic edits.
                    anchors = [index.locate(line) for line in mark["text"].splitlines()
                               if len(normalize(line)) >= 12]
                    mark["anchors"] = [a for a in anchors if a["status"] == "唯一匹配"][:5]
        missing = [m["id"] for m in r["marks"] if m.get("location", {}).get("status", "").startswith("未匹配")]
        if missing:
            r["warnings"].append("以下标注未在原稿中完整找到，先核对版本和断行，不补写缺段：" + "、".join(missing))
    return reports


def safe(value):
    clean = html.escape(" ".join(str(value).split()), quote=False)
    return re.sub(r"([\\\[\]_*<>|#!~\x60])", r"\\\1", clean)


def build_queue(reports, rows):
    """Join evidence by nonempty paragraph, keeping protected and uncertain items separate."""
    by_id, unresolved = {}, []
    for report in reports:
        for mark in report["marks"]:
            loc = mark.get("location", {})
            reason = loc.get("status", "无原稿")
            if mark.get("ambiguous"):
                reason = "报告中多次标色"
            elif mark.get("exact_highlight") is False:
                reason = "只有上下文"
            if reason != "唯一匹配":
                unresolved.append({"mark": mark["id"], "reason": reason})
                continue
            for row in rows:
                if loc["start"] <= row["id"] <= loc["end"]:
                    item = by_id.setdefault(row["id"], {
                        "id": row["id"], "before": row["text"], "protected": row["protected"], "marks": {}
                    })
                    item["marks"][mark["id"]] = mark["level"]

    def order(item):
        return min(PRIORITY[v] for v in item["marks"].values()), item["id"]

    queue = {"review": [], "protected": [], "unresolved": unresolved}
    for item in sorted(by_id.values(), key=order):
        levels = item["marks"].values()
        checks = []
        if "引用他人" in levels or re.search(r"[\[［【]\d+[\]］】]", item["before"]):
            checks.append("核实原引文及出处，保留引注")
        if "相似" in levels:
            checks.append("区分固定表达与借用论述")
        if "重度疑似" in levels:
            checks.append("核对证据和结论，删去重复解释")
        if re.search(r"(?:AI|模型|工具).{0,8}(?:辅助|参与编写|协助)", item["before"], re.I):
            checks.append("保留工具使用说明")
        if re.search(r"演练|模拟|合成|计划|待复测|预测|估算", item["before"]):
            checks.append("区分实测、设计与推断")
        item["checks"] = checks or ["轻度疑似，仅复核具体问题"]
        queue["protected" if item["protected"] else "review"].append(item)
    return queue


def queue_markdown(queue):
    review, protected, unresolved = (queue[k] for k in ("review", "protected", "unresolved"))
    lines = ["## 按原稿段落复核", "",
             f"普通段落 {len(review)} 段，受保护 {len(protected)} 段，另有 {len(unresolved)} 处标注需人工定位。"
             "同段标注合并审读，标注可能只覆盖段内部分文字。", ""]
    if review:
        lines += ["| 段号 | 正文标注 | 复核事项 | 原段开头 |", "|---:|---|---|---|"]
        for item in review:
            marks = "、".join(f"{k} {v}" for k, v in item["marks"].items())
            snippet = item["before"][:30] + ("…" if len(item["before"]) > 30 else "")
            lines.append(f"| {item['id']} | {marks} | {'，'.join(item['checks'])} | {safe(snippet)} |")
        lines.append("")
    if protected:
        lines += ["**受保护段落**　逐项检查引用、表格、代码或版式，不整段写入。", ""]
        groups = {}
        for item in protected:
            groups.setdefault(item["protected"], []).append(str(item["id"]))
        for reason, ids in groups.items():
            lines.append(f"- {reason}　{'、'.join(ids)}")
        lines.append("")
    if unresolved:
        lines += ["**需人工定位**　" + "，".join(f"{x['mark']} {x['reason']}" for x in unresolved), ""]
    return lines


def markdown(reports, queue=None):
    lines = ["# 大雅复核清单", "", "按原报告列示。标注用于定位，修改后的指标须由同平台复检确认。", ""]
    for r in reports:
        key = TOTAL_AI if r["kind"] == "aigc" else TOTAL_SIM
        lines.append(f"- {key} **{r['metrics'].get(key, '未提取')}**")
    lines.append("")
    if queue is not None:
        lines.extend(queue_markdown(queue))
    for r in reports:
        ai = r["kind"] == "aigc"
        lines += ["## " + ("AIGC 检测" if ai else "相似度检测"), ""]
        for field, label in (("detected_at", "检测时间"), ("scope", "检测口径")):
            if r.get(field):
                lines.append(f"- {label}　{safe(r[field])}")
        for key, value in r["metrics"].items():
            lines.append(f"- {key} **{value}**")
        if r["characters"]:
            lines.append(f"- 送检字符数 {r['characters']}")
        for part in r.get("distribution", []):
            lines.append(f"- 首页{part['label']}　{part['characters']} 字符（{part['rate']}）")
        if basis := r.get("basis"):
            lines.append(f"- PDF 第 {basis['page']} 页计算口径　{basis['formula']}")
        if ai:
            lines += ["", "正文按页、章节和连续颜色分区，与结果表的片段编号未必一一对应。"
                      "轻度疑似单列，不与重度相加。", ""]
            if r["segments"]:
                lines += ["| 报告片段 | 疑似概率 | 等级 |", "|---|---|---|"]
                lines.extend(f"| {s['id']} | {s['probability']} | {s['level']} |" for s in r["segments"])
        lines += ["", *[f"> {safe(w)}" for w in r["warnings"]], ""]
        if r["chapters"]:
            metric = "重度疑似占比" if ai else "章节相似度"
            lines += [f"| 章节 | 字符数 | {metric} |" + ("" if ai else " 重复字数 |"),
                      "|---|---|---|" + ("" if ai else "---|")]
            for ch in r["chapters"]:
                repeated = "" if ai else f" {ch['repeated']} |"
                lines.append(f"| {safe(ch['title'])} | {ch['characters']} | {ch['rate']} |{repeated}")
            lines.append("")
        for m in r["marks"]:
            page = f"报告第 {m['page']} 页" if m["page"] else "HTML 原文段落"
            lines += [f"### {m['id']} · {m['level']} · {page}", ""]
            if m["section"]:
                lines += [f"所在节　{safe(m['section'])}", ""]
            if m.get("repeated") is not None:
                lines += [f"本段重复 {m['repeated']} 字符，段落重复比例 {m['local_rate'] or '未提取'}。", ""]
            if m.get("exact_highlight") is False:
                lines += ["仅定位到上下文，需人工确认具体重复处。", ""]
            for candidate in m.get("pdf_candidates", []):
                lines += [f"候选标注　PDF 第 {candidate['page']} 页 · {candidate['level']} "
                          + safe(candidate["section"]), ""]
            if loc := m.get("location"):
                position = loc["status"]
                if "start" in loc:
                    position += f" · 原稿位置 {loc['start']}–{loc['end']}"
                    if loc["protected"]:
                        position += " · 含受保护段落"
                if m.get("anchors"):
                    position += " · 局部线索 " + "、".join(str(a["start"]) for a in m["anchors"])
                lines += [position, ""]
            lines += ["> " + safe(m["text"]), ""]
            for item in m.get("sources", []):
                lines += ["报告列出的比对来源（须核实）　" + safe(item), ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path, nargs="+")
    parser.add_argument("--draft", type=Path, help="可选，送检版 DOCX、TXT 或 MD")
    parser.add_argument("--out", type=Path, help="新建私有目录，保存清单和可选段落复核队列")
    args = parser.parse_args()
    try:
        rows = read_draft(args.draft) if args.draft else None
        reports = collect(args.reports, args.draft, rows=rows)
        queue = build_queue(reports, rows) if rows is not None else None
        doc = markdown(reports, queue)
        if args.out:
            # Windows inherits the existing workspace ACL, including sandbox identities.
            args.out.mkdir(parents=True, exist_ok=False, mode=0o777 if sys.platform == "win32" else 0o700)
            (args.out / "review.md").write_text(doc, encoding="utf-8")
            (args.out / "review.json").write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
            if queue is not None:
                (args.out / "queue.json").write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")
            for r in reports:
                print(r["kind"], r["metrics"], "正文标注区", len(r["marks"]))
                for w in r["warnings"]:
                    print("注意", w)
        else:
            print(doc)
    except (ValueError, OSError, BadZipFile, RuntimeError, SyntaxError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
