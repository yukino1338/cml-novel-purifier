from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ad_decision_policy as policy  # noqa: E402
import apply_decisions  # noqa: E402
import common  # noqa: E402
import finalize_ad_decisions as finalize  # noqa: E402
import make_ad_decisions  # noqa: E402
import parse_structure  # noqa: E402
import preprocess  # noqa: E402
import scan_ads  # noqa: E402
import scan_identity  # noqa: E402

VERSE = "山有木兮木有枝，心悦君兮君不知。"
AD = "站外更新提示：请访问 https://reader.example.com/update 获取后续内容。"


def scan(root: Path, text: str, *, page_size: int = 300) -> tuple[Path, dict, list[dict]]:
    source = root / "匿名试读.txt"
    source.write_text(text, encoding="utf-8", newline="\n")
    workspace = preprocess.run(source, encoding="utf-8")
    parse_structure.run(workspace)
    report = scan_ads.run(workspace, "versions/v1_preprocessed.txt", "candidates/ads.jsonl", 12, page_size, 120)
    candidates = scan_identity.load_validated_pages(workspace, report)
    return workspace, report, candidates


def decision(candidate: dict, report: dict, verdict: str = "delete") -> dict:
    return {
        "candidate_id": candidate["candidate_id"], "candidate_fingerprint": candidate["candidate_fingerprint"],
        "scan_id": report["scan_id"], "verdict": verdict, "confidence": 0.99, "reason": "合成样本故障注入",
    }


def drafts_for(workspace: Path) -> list[dict]:
    make_ad_decisions.run(
        workspace, "candidates/ads_pages", "decisions/ads_decisions.draft.jsonl",
        "meta/book_profile.json", True,
    )
    return common.load_jsonl(workspace / "decisions/ads_decisions.draft.jsonl")


class DeleteAuthorityV2Tests(unittest.TestCase):
    def test_independent_review_thresholds_include_the_boundary_across_decisions(self) -> None:
        def batch(chapters: int, characters: int) -> list[dict]:
            return [
                {"verdict": "delete", "anchors": [{"chapter": {"index": index}}],
                 "deletion_evidence": [{"characters": characters}]}
                for index in range(chapters)
            ]

        self.assertEqual(policy.independent_review_reasons(batch(19, 30), 28_501), [])
        self.assertEqual(
            policy.independent_review_reasons(batch(19, 30), 28_500), ["large_deletion_share"]
        )
        self.assertEqual(
            policy.independent_review_reasons(batch(19, 30), 28_499), ["large_deletion_share"]
        )
        self.assertEqual(policy.independent_review_reasons(batch(20, 10), 100_000), ["many_chapters"])
        self.assertEqual(policy.independent_review_reasons(batch(21, 10), 100_000), ["many_chapters"])

    def test_three_verses_have_no_deletion_authority_even_on_confident_verdict(self) -> None:
        novel = f"第一章 渡口\n{VERSE}\n她默诵了一遍。\n{VERSE}\n灯光暗下。\n{VERSE}\n"
        with tempfile.TemporaryDirectory() as directory:
            workspace, report, candidates = scan(Path(directory), novel)
            self.assertEqual(len(candidates), 1)
            self.assertEqual(candidates[0]["occurrence_count"], 3)
            drafts = drafts_for(workspace)
            self.assertEqual(drafts[0]["verdict"], "uncertain")
            formal = workspace / "decisions/ads_decisions.jsonl"
            before = (workspace / "versions/v0_original.txt").read_bytes()
            with self.assertRaisesRegex(ValueError, "insufficient_bound_evidence"):
                finalize.compile_formal_decisions(
                    candidates, [decision(candidates[0], report)], drafts,
                    scan_id=report["scan_id"],
                )
            self.assertFalse(formal.exists())
            self.assertFalse(policy.delete_eligibility(candidates[0])["delete_allowed"])
            self.assertEqual((workspace / "versions/v0_original.txt").read_bytes(), before)

    def test_standalone_ad_still_compiles_and_leaves_exact_neighbours(self) -> None:
        novel = f"第一章 渡口\n眼前是远山和灯火。\n{AD}\n她没有回头。\n"
        with tempfile.TemporaryDirectory() as directory:
            workspace, report, candidates = scan(Path(directory), novel)
            self.assertEqual(len(candidates), 1)
            formal = finalize.compile_formal_decisions(
                candidates, [decision(candidates[0], report)], drafts_for(workspace), scan_id=report["scan_id"],
            )
            operations = apply_decisions.collect_operations(novel, formal, workspace / "unused.jsonl", "ads")
            self.assertEqual(len(operations), 1)
            self.assertEqual(apply_decisions.apply_operations(novel, operations), novel.replace(AD + "\n", ""))
