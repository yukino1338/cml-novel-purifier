from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_delete_authority_v2 import AD, apply_decisions, common, decision, drafts_for, finalize, scan
from tests.support_formal_ads import write_test_review_pages


class ReviewBindingV2Tests(unittest.TestCase):
    def test_merged_file_without_current_page_receipt_cannot_authorize_apply(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace, report, candidates = scan(Path(directory), f"第一章 渡口\n文稿仍留在桌上。\n{AD}\n")
            drafts_for(workspace)
            merged = workspace / "decisions/ads_agent_reviews.jsonl"
            common.write_jsonl(merged, [decision(candidates[0], report)])
            with self.assertRaisesRegex(ValueError, "review page set is incomplete"):
                finalize.run(
                    workspace, "candidates/ads_pages", "decisions/ads_agent_reviews.jsonl",
                    "decisions/ads_decisions.draft.jsonl", "decisions/ads_decisions.jsonl",
                )
            self.assertFalse((workspace / "decisions/ads_decisions.jsonl").exists())
            self.assertFalse((workspace / "versions/v2_ads_removed.txt").exists())

    def test_apply_rejects_semantic_and_receipt_drift_without_writing_text(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            text = f"第一章 渡口\n文稿仍留在桌上。\n{AD}\n"
            workspace, scanned, candidates = scan(Path(directory), text)
            drafts_for(workspace)
            write_test_review_pages(workspace, [decision(candidates[0], scanned)])
            finalize.run(
                workspace, "candidates/ads_pages", "decisions/ads_agent_reviews.jsonl",
                "decisions/ads_decisions.draft.jsonl", "decisions/ads_decisions.jsonl",
            )
            page = workspace / "decisions/ads_agent_reviews/pages/page_0001.jsonl"
            rows = common.load_jsonl(page)
            same_verdict = [
                rows[0], {"record_type": "workflow_submission", "token": "a" * 64, "reply_sha256": "b" * 64}, *rows[1:],
            ]
            changed_verdict = [rows[0], {**rows[1], "reason": "同位置采用了另一条判断。"}]
            current_manifest = (workspace / "manifest.json").read_bytes()
            for payload, reason in (
                (same_verdict, "formal review page bundle identity is stale"),
                (changed_verdict, "merged_reviews_drift"),
            ):
                with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                    common.write_jsonl(page, payload)
                    apply_decisions.run(
                        workspace, "ads", "versions/v1_preprocessed.txt",
                        "decisions/ads_decisions.jsonl", "versions/v2_ads_removed.txt", "2_ads",
                    )
                self.assertFalse((workspace / "versions/v2_ads_removed.txt").exists())
                self.assertEqual((workspace / "manifest.json").read_bytes(), current_manifest)
                self.assertEqual((workspace / "versions/v0_original.txt").read_bytes(), text.encode("utf-8"))

    def test_review_projection_rejects_corrupt_shapes_and_unbound_identities(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace, scanned, _ = scan(Path(directory), f"第一章 渡口\n{AD}\n")
            drafts_for(workspace)
            projection = workspace / "candidates/ads_review_pages/manifest.json"
            current = finalize.validate_bound_review_manifest(
                workspace, scanned, json.loads(projection.read_bytes()),
            )
            for payload, reason in (
                (b"{", "missing or invalid"),
                (b"[]", "must be an object"),
                (b'{"scan_id":"stale"}', "scan_id identity is stale"),
            ):
                with self.subTest(reason=reason), patch.object(finalize, "read_utf8", return_value=payload.decode("utf-8")):
                    with self.assertRaisesRegex(ValueError, reason):
                        finalize.validate_bound_review_manifest(workspace, scanned, current)
            self.assertFalse((workspace / "decisions/ads_decisions.jsonl").exists())
