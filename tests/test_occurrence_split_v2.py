from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_delete_authority_v2 import (
    AD,
    VERSE,
    apply_decisions,
    decision,
    drafts_for,
    finalize,
    policy,
    scan,
    scan_ads,
    scan_identity,
)
from tests.support_formal_ads import write_test_review_pages
import rollback
import verify


class OccurrenceSplitV2Tests(unittest.TestCase):
    def test_context_is_checked_at_every_occurrence_before_anchor_limits(self) -> None:
        for total, conflict in ((30, 1), (30, 5), (30, 30), (121, 121)):
            with self.subTest(total=total, conflict=conflict), tempfile.TemporaryDirectory() as directory:
                lines = ["第一章 散页"]
                for index in range(1, total + 1):
                    if index == conflict:
                        lines.extend(("她拾起一张纸条，纸条上写着：", AD, "这张纸条是案中的物证。"))
                    else:
                        lines.extend((f"第{index}盏灯依次熄灭。", AD, f"他们经过第{index}段台阶。"))
                # Keep the 29+1 proof independent of the aggregate deletion gate.
                if total == 30:
                    lines.append("江面上的灯在雨里散成无数碎片。" * 5200)
                text = "\n".join(lines) + "\n"
                workspace, report, candidates = scan(Path(directory), text, page_size=1)
                eligible = [item for item in candidates if policy.delete_eligibility(item)["delete_allowed"]]
                self.assertEqual(sum(item["occurrence_count"] for item in eligible), total - 1)
                cited = [
                    anchor for item in candidates for anchor in item["anchors"]
                    if anchor.get("story_context_conflict") and anchor["original"] == AD
                ]
                self.assertEqual(len(cited), 1)
                self.assertEqual(report["pages"]["page_count"], report["summary"]["total_candidate_count"])
                if total == 30:
                    rows = [decision(item, report, "delete" if item in eligible else "keep") for item in candidates]
                    for item, row in zip(candidates, rows):
                        if row["verdict"] == "keep":
                            occurrences = policy.validate_candidate_occurrences(item)
                            row["keep_basis"] = {
                                "schema": policy.KEEP_BASIS_SCHEMA, "type": "plot_dependency",
                                "reviewed_occurrences": occurrences,
                                "occurrence_coverage_sha256": policy.occurrence_coverage_sha256(occurrences),
                                "note": "纸条的内容在调查中作为证物，逐处保持原样",
                            }
                    compiled = finalize.compile_formal_decisions(
                        candidates, rows, drafts_for(workspace), scan_id=report["scan_id"],
                        source_text=text,
                    )
                    deletions = [anchor for row in compiled if row["verdict"] == "delete" for anchor in row["anchors"]]
                    self.assertEqual(len(deletions), 29)
                    self.assertNotIn(cited[0]["offset"], {anchor["offset"] for anchor in deletions})
                    if conflict == 30:
                        write_test_review_pages(workspace, rows)
                        formal = "decisions/ads_decisions.jsonl"
                        draft = "decisions/ads_decisions.draft.jsonl"
                        finalize.run(workspace, "candidates/ads_pages", "decisions/ads_agent_reviews.jsonl", draft, formal)
                        before = "versions/v1_preprocessed.txt"
                        after = "versions/v2_ads_removed.txt"
                        apply_decisions.run(workspace, "ads", before, formal, after, "2_ads")
                        cleaned = (workspace / after).read_bytes()
                        self.assertEqual(cleaned.count(AD.encode("utf-8")), 1)
                        self.assertIn("这张纸条是案中的物证。".encode("utf-8"), cleaned)
                        self.assertEqual(verify.run(workspace, "ads", before, "auto", formal, False)["status"], "passed")
                        deleted_id = next(row["candidate_id"] for row in compiled if row["verdict"] == "delete")
                        rolled = rollback.rollback_point(workspace, "ads", deleted_id)
                        self.assertEqual((workspace / rolled["output"]).read_bytes(), text.encode("utf-8"))
                        self.assertEqual((workspace / "versions/v0_original.txt").read_bytes(), text.encode("utf-8"))

    def test_split_request_has_exact_partition_and_invalidates_old_candidate_identity(self) -> None:
        text = f"第一章 雨\n{VERSE}\n江风很冷。\n{VERSE}\n舟停了。\n{VERSE}\n"
        with tempfile.TemporaryDirectory() as directory:
            workspace, old, candidates = scan(Path(directory), text)
            original = candidates[0]
            for bad_groups in ([["1"], ["2"]], [["1", "1"], ["2", "3"]], [["1", "2", "3"]]):
                with self.subTest(groups=bad_groups), self.assertRaisesRegex(ValueError, "invalid_occurrence_partition"):
                    scan_ads.split_occurrences(workspace, old["scan_id"], original["candidate_id"], bad_groups)
            new = scan_ads.split_occurrences(
                workspace, old["scan_id"], original["candidate_id"], [["2"], ["1", "3"]],
            )
            self.assertNotEqual(old["scan_id"], new["scan_id"])
            children = scan_identity.load_validated_pages(workspace, new)
            self.assertEqual(sorted(child["occurrence_count"] for child in children), [1, 2])
            self.assertEqual(len({child["split_parent_sha256"] for child in children}), 1)
            with self.assertRaisesRegex(ValueError, "stale"):
                scan_ads.split_occurrences(workspace, old["scan_id"], original["candidate_id"], [["1"], ["2", "3"]])
            self.assertEqual((workspace / "versions/v0_original.txt").read_bytes(), text.encode("utf-8"))
