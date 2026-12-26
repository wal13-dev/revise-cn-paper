import json
import sys
import unittest
from pathlib import Path

from fixtures_local import test_folder as new_folder

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/revise-cn-paper/scripts"
sys.path.insert(0, str(SCRIPTS))
from compare import compare, diff, load


class CompareTests(unittest.TestCase):
    def test_difference_in_points(self):
        self.assertEqual(diff("9.02%", "8.92%"), "-0.10")
        self.assertEqual(diff("0%", "1.1%"), "+1.10")
        for item in (None, "", 0, "-2%", "101%", "hello"):
            self.assertEqual(diff(item, "8.92%"), "—")

    def test_missing_report_is_not_zero(self):
        old = {"aigc": {"metrics": {"疑似AIGC全文占比": "4%"}}}
        new = {"similarity": {"metrics": {"总文献相似度": "3%"}}}
        result = compare(old, new)
        self.assertIn("4% | 缺失 | —", result)
        self.assertIn("缺失 | 3% | —", result)

    def test_no_duplicates_or_passage_quotes(self):
        narrative = "private text"
        item = {"kind": "aigc", "metrics": {"疑似AIGC全文占比": "8.2%"},
                "chapters": [{"title": "引言", "rate": "3%"}] * 2, "marks": [{"text": narrative}]}
        file = new_folder(self) / "review.json"
        file.write_text(json.dumps([item]), encoding="utf-8")
        result = compare(load(file), load(file))
        self.assertNotIn("引言", result)
        self.assertNotIn(narrative, result)
        file.write_text(json.dumps([item, item]), encoding="utf-8")
        with self.assertRaises(ValueError):
            load(file)

    def test_legacy_daya_extra_metrics_respect_missing_data(self):
        old = {"similarity": {"metrics": {"总文献相似度": "6.1%", "去除参考文献相似度": "5%"}}}
        new = {"similarity": {"platform": "daya", "metrics": {"总文献相似度": "4.9%",
                "去除参考文献相似度": "3%", "去除可能自引文献相似度": "4%"}}}
        result = compare(old, new)
        self.assertIn("总文献相似度 | 6.1% | 4.9% | -1.20", result)
        self.assertIn("去除参考文献相似度 | 5% | 3% | -2.00", result)
        self.assertIn("去除可能自引文献相似度 | 缺失 | 4% | —", result)
        self.assertIn("缺少平台标识", result)
        self.assertIn("缺少检测范围", result)
        self.assertIn("核实报告原名", result)

    def test_refuse_mixed_platforms(self):
        item = {"kind": "similarity", "metrics": {"示例": "20%"}}
        other = dict(item, platform="cnki")
        for old in (item, dict(item, platform="daya")):
            with self.assertRaisesRegex(ValueError, "平台"):
                compare({"similarity": old}, {"similarity": other})
        path = new_folder(self) / "review.json"
        path.write_text(json.dumps([dict(item, kind="aigc"), other]), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "平台"):
            load(path)

    def test_scope_mismatch_skips_only_affected_kind(self):
        a = {"platform": "daya", "scope": "范围甲", "metrics": {"总文献相似度": "12%"},
             "chapters": [{"title": "示例章", "rate": "7%"}]}
        b = dict(a, scope="范围乙", metrics={"总文献相似度": "1%"})
        c = {"platform": "daya", "scope": "范围丙", "metrics": {"疑似AIGC全文占比": "5%"}}
        result = compare({"similarity": a, "aigc": c}, {"similarity": b, "aigc": c})
        self.assertNotIn("-11.00", result)
        self.assertNotIn("示例章", result)
        self.assertIn("范围或版本口径不同", result)
        self.assertIn("5% | 5% | +0.00", result)

    def test_non_daya_uses_only_supplied_labels(self):
        # Synthetic data only. No assumptions about real CNKI report labels.
        a = {"platform": "cnki", "kind": "aigc", "scope": "示例范围", "characters": 500,
             "metric_labels": {"m1": "指标甲", "m2": "指标乙", "chapters.rate": "章节示例"},
             "metrics": {"m1": "7%", "m2": "8%"}, "chapters": [{"title": "结果", "rate": "4%"}]}
        b = dict(a, metrics={"m1": "6%", "m2": "0%"}, chapters=[{"title": "结果", "rate": "9%"}],
                 metric_labels={"m1": "指标甲", "m2": "指标丙", "chapters.rate": "章节示例"})
        path = new_folder(self) / "review.json"
        path.write_text(json.dumps([a]), encoding="utf-8")
        result = compare(load(path), {"aigc": b})
        self.assertIn("知网复检对比", result)
        self.assertIn("指标甲 | 7% | 6% | -1.00", result)
        self.assertIn("指标原名不同", result)
        self.assertNotIn("-8.00", result)
        self.assertIn("章节示例 · 结果 | 4% | 9% | +5.00", result)
        self.assertNotIn("重度疑似", result)
        for label in (None, "其他口径"):
            if label:
                b["metric_labels"]["chapters.rate"] = label
            else:
                del b["metric_labels"]["chapters.rate"]
            result = compare({"aigc": a}, {"aigc": b})
            self.assertNotIn("+5.00", result)
            self.assertIn("跳过章节对比", result)

    def test_invalid_metadata_cannot_be_silently_ignored(self):
        path = new_folder(self) / "review.json"
        for bad in ({"platform": "unknown"}, {"scope": 12}, {"metric_labels": {"m1": ""}}):
            path.write_text(json.dumps([{"kind": "aigc", "metrics": {}, **bad}]), encoding="utf-8")
            with self.assertRaises(ValueError):
                load(path)


if __name__ == "__main__":
    unittest.main()
