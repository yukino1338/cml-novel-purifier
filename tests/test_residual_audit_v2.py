from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.support_formal_ads import write_test_review_pages
from tests.test_delete_authority_v2 import apply_decisions, drafts_for, finalize, scan
from tests.test_workflow_v2 import call, decide, empty_discovery, submit
import verify
import residual_audit

RESIDUAL = "请在阅读器输入 雨窗R7A9 取得续章。"


class ResidualAuditV2Tests(unittest.TestCase):
    def test_physical_pairs_are_not_double_counted_and_bound_keep_is_position_specific(self) -> None:
        first = "关注公众号【松灯书亭】"
        second = "回复书名领取完整版"
        hint = "站外更新提示：请访问 https://reader.example.org/updates 获取后续内容。"
        text = f"灯光暗了。\n{first}\n{second}\n窗外正下雨。\n{hint}\n{RESIDUAL}\n次日出门时，河面起了薄雾。\n{RESIDUAL}\n"
        result = residual_audit.scan_lines(text, hints=(hint,))
        hits = result["hits"]
        self.assertEqual([row["text"] for row in hits], [first + "\n" + second, hint, RESIDUAL, RESIDUAL])
        self.assertEqual(hits[0]["routes"], ["adjacent-reader-invitation"])
        kept = hits[-1]
        bound = {(kept["offset"], kept["end"], kept["text_sha256"])}
        rescanned = residual_audit.scan_lines(text, hints=(hint,), authorizations=bound)
        self.assertEqual([row["accounted_for"] for row in rescanned["hits"]], [False, False, False, True])
        self.assertEqual(rescanned["strong_count"], 3)
        quoted = f"她拾起一张纸条，纸条上写着：\n{RESIDUAL}\n这张纸条是案中的物证。\n"
        self.assertEqual(residual_audit.scan_lines(quoted)["hits"], [])

    def test_real_workflow_rebuilds_from_v1_before_delivering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "漏检样本.txt"
            body = "第一章 灯\n" + "所有灯光都落在窗外的潮汐上。" * 95 + "\n"
            source.write_text(body + RESIDUAL + "\n", encoding="utf-8", newline="\n")
            started = call(root, "start", "--source", source)
            scan = empty_discovery(root, started)
            self.assertEqual(scan["task"]["items"], [])
            residual = decide(root, scan, "keep")
            self.assertEqual(residual["task"]["type"], "residual_review")
            self.assertNotIn("receipt", residual)
            rebuilt = submit(root, residual, {
                "action": "residual_review",
                "items": [{"id": "r1", "verdict": "delete", "reason": "书外续章的特定阅读码"}],
            })
            self.assertEqual(rebuilt["task"]["items"][0]["occurrences"][0]["text"], RESIDUAL)
            receipt = decide(root, rebuilt, "delete")["receipt"]
            self.assertEqual(receipt["status"], "completed")
            self.assertEqual(Path(receipt["primary_output"]).read_text(encoding="utf-8"), body)
            self.assertEqual(source.read_text(encoding="utf-8"), body + RESIDUAL + "\n")

    def test_second_scan_finds_promotion_with_no_first_pass_match(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            text = f"第一章 雨\n钟声从旧桥上传来。\n{RESIDUAL}\n灯光落在台阶。\n"
            workspace, _report, candidates = scan(Path(directory), text)
            self.assertEqual(candidates, [])
            drafts_for(workspace)
            write_test_review_pages(workspace, [])
            finalize.run(
                workspace, "candidates/ads_pages", "decisions/ads_agent_reviews.jsonl",
                "decisions/ads_decisions.draft.jsonl", "decisions/ads_decisions.jsonl",
            )
            apply_decisions.run(workspace, "ads", "versions/v1_preprocessed.txt", "decisions/ads_decisions.jsonl",
                                "versions/v2_ads_removed.txt", "2_ads")
            report = verify.run(workspace, "ads", "versions/v1_preprocessed.txt", "auto",
                                "decisions/ads_decisions.jsonl", False)
            self.assertEqual(report["status"], "blocked")
            self.assertEqual(report["independent_residual_scan"]["strong_count"], 1)
            self.assertEqual(report["independent_residual_scan"]["hits"][0]["text"], RESIDUAL)
