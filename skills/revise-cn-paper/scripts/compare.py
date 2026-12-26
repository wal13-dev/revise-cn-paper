"""Compare percentage metrics within one platform, document and detection scope."""
import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

from daya import safe
from daya_pdf import TOTAL_AI, TOTAL_SIM, PCT
from manuscript import normalize

PLATFORMS = {"daya": "大雅", "cnki": "知网"}
KINDS = {"similarity": "相似度", "aigc": "AIGC"}
DAYA_METRICS = {"similarity": (TOTAL_SIM,), "aigc": (TOTAL_AI, "重度疑似占比", "轻度疑似占比")}
DAYA_CHAPTERS = {"similarity": "章节相似度", "aigc": "章节重度疑似占比"}
CHAPTER_RATE = "chapters.rate"


def platform_of(reports):
    # Old exports were arrays of DayA reports without a platform field.
    platforms = [r.get("platform", "daya") for r in reports]
    if not platforms or any(not isinstance(p, str) or p not in PLATFORMS for p in platforms):
        raise ValueError("平台须为 daya 或 cnki。")
    if len(set(platforms)) != 1:
        raise ValueError("不同平台的报告不能计算升降，请分平台整理并分别复检。")
    return platforms[0]


def load(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, list) or not data:
        raise ValueError("请选择包含检测结果的 review.json。")
    results = {}
    for r in data:
        if not isinstance(r, dict) or r.get("kind") not in KINDS or not isinstance(r.get("metrics"), dict):
            raise ValueError("检测类型或指标不完整。")
        labels = r.get("metric_labels", {})
        if not isinstance(labels, dict) or not all(isinstance(v, str) and v.strip() for v in labels.values()):
            raise ValueError("metric_labels 应将指标键映射到报告原名。")
        if not isinstance(r.get("scope", ""), str):
            raise ValueError("scope 应为检测范围或版本口径的文字说明。")
        if r["kind"] in results:
            raise ValueError("每轮每类报告仅允许一个版本。")
        results[r["kind"]] = r
    platform_of(data)
    return results


def diff(old, new):
    if not all(isinstance(value, str) and PCT.fullmatch(value) for value in (old, new)):
        return "—"
    return f"{Decimal(new[:-1]) - Decimal(old[:-1]):+.2f}"


def row(label, old, new):
    change = diff(old, new)
    values = [v if isinstance(v, str) and PCT.fullmatch(v) else "缺失" for v in (old, new)]
    return f"| {safe(label)} | {values[0]} | {values[1]} | {change} |"


def chapters(report):
    unique = {}
    for ch in report.get("chapters", []):
        key = normalize(ch["title"])
        if key:
            unique[key] = None if key in unique else ch
    return {k: v for k, v in unique.items() if v}


def compare(before, after):
    reports = [*before.values(), *after.values()]
    platform = platform_of(reports)
    lines = [f"# {PLATFORMS[platform]}复检对比", "", "变化按复检减初检计算，单位为百分点。"
             "请核实两轮为同一文稿、同一检测范围。各项分列，缺项不按零计算。", "",
             "| 指标 | 初检 | 复检 | 变化（百分点） |", "|---|---:|---:|---:|"]
    notes = []
    if any("platform" not in r for r in reports):
        notes.append("缺少平台标识，按旧版大雅清单读取，请核实来源。")
    for kind, name in KINDS.items():
        if kind not in before and kind not in after:
            continue
        a, b = before.get(kind, {}), after.get(kind, {})
        scopes = [r.get("scope", "").strip() for r in (a, b)]
        if all(scopes) and scopes[0] != scopes[1]:
            notes.append(f"{name}检测范围或版本口径不同，跳过该类报告及章节。")
            continue
        if not all(scopes):
            notes.append(f"{name}缺少检测范围或版本口径，请核实两轮是否可比。")
        old, new = a.get("metrics", {}), b.get("metrics", {})
        left, right = a.get("metric_labels", {}), b.get("metric_labels", {})
        if any(k not in left or k not in right for k in old.keys() & new.keys()):
            notes.append(f"{name}部分指标未另标原名，按指标键读取，请核实报告原名。")
        defaults = DAYA_METRICS[kind] if platform == "daya" else ()
        keys = dict.fromkeys([*defaults, *old, *new])
        prefix = f"{name} · " if platform == "cnki" and len(before.keys() | after.keys()) > 1 else ""
        for k in keys:
            label_a, label_b = left.get(k, k).strip(), right.get(k, k).strip()
            if k in old and k in new and label_a != label_b:
                notes.append(f"{name}指标原名不同，跳过「{safe(label_a)}」与「{safe(label_b)}」。")
                continue
            label = label_a if k in old else label_b
            lines.append(row(prefix + label, old.get(k), new.get(k)))
        if not a.get("characters") or a.get("characters") != b.get("characters"):
            notes.append(f"{name}的送检字符数不同或缺失，请核对分母。")
        if not a.get("chapters") and not b.get("chapters"):
            continue
        # A provider's chapter percentage need not measure its headline metric.
        default = DAYA_CHAPTERS[kind] if platform == "daya" else ""
        metric, other = (labels.get(CHAPTER_RATE, default).strip() for labels in (left, right))
        if not metric or metric != other:
            notes.append(f"{name}章节指标原名缺失或不同，跳过章节对比。")
            continue
        x, y = chapters(a), chapters(b)
        for key, chapter in x.items():
            if key in y:
                lines.append(row(prefix + metric + " · " + chapter["title"], chapter["rate"], y[key]["rate"]))
        if len(x.keys() & y.keys()) < max(len(a.get("chapters", [])), len(b.get("chapters", []))):
            notes.append(f"{safe(metric)}仅比较两轮中标题一致且各自唯一的章节。")
    return "\n".join([*lines, "", *["- " + t for t in notes]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    try:
        print(compare(load(args.before), load(args.after)))
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as e:
        parser.error(str(e))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
