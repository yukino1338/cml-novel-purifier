from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.test_delete_authority_v2 import AD
import build_review_html
import workflow


class WorkflowAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(prefix="cml-audit-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "渡口.txt"
        self.source.write_text(
            f"第一章 渡口\n{AD}\n他**合上书。\n{AD.replace('reader', 'reader2')}\n"
            + "江面的灯还亮着，船影慢慢掠过石桥。" * 70 + "\n",
            encoding="utf-8",
        )

    def send(self, result: dict, **fields) -> dict:
        reply = self.root / "答复.json"
        task = result["task"]
        reply.write_text(json.dumps({
            "schema": workflow.REPLY_SCHEMA, "token": task["token"], "action": task["type"], **fields,
        }), encoding="utf-8")
        return workflow.submit(self.workspace, reply)

    def review(self) -> dict:
        profile = workflow.start(self.source, None, None, False, None)
        self.workspace = Path(profile["workspace"])
        discover = self.send(profile, references=[], profile={})
        result = self.send(discover, items=[])
        self.assertEqual([row["suggestion"] for row in result["task"]["items"]], ["delete", "delete"])
        return result

    @staticmethod
    def rows(result: dict, verdict: str, **fields) -> list[dict]:
        return [
            {"id": item["id"], "occurrences": [occ["id"] for occ in item["occurrences"]],
             "verdict": verdict, "reason": "需要核对纸条上的链接。", "confidence": 0.95, **fields}
            for item in result["task"]["items"]
        ]

    def test_large_short_story_deletion_tells_the_reader_why_it_stopped(self) -> None:
        self.source.write_text(
            f"第一章 渡口\n{AD}\n{AD.replace('reader', 'reader2')}\n" + "河风很轻。" * 90 + "\n", encoding="utf-8",
        )
        review = self.review()
        result = self.send(review, items=self.rows(review, "delete"))
        receipt = result["receipt"]
        self.assertEqual(receipt["status"], "blocked")
        self.assertIsNone(receipt["primary_output"])
        self.assertIn("8%", receipt["reason"]["message"])
        self.assertIn("8%", Path(receipt["review"]).read_text(encoding="utf-8"))
        self.assertTrue(receipt["source_v0_unchanged"])

    def test_profile_fields_come_from_the_validator_and_allow_correction(self) -> None:
        first = workflow.start(self.source, None, None, False, None)
        self.workspace = Path(first["workspace"])
        refs = [first["task"]["samples"][0]["id"]]
        with self.assertRaisesRegex(workflow.WorkflowError, "invalid_profile_fields"):
            self.send(first, profile={"locations": ["渡口"]}, references=refs)
        self.assertEqual(workflow.advance(self.workspace), first)
        fields = first["task"]["profile_fields"]
        self.assertEqual(set(fields), workflow.book_profile.PROFILE_KEYS)
        self.assertEqual(fields["places"], "string[]")
        discovery = self.send(first, profile={"places": ["渡口"]}, references=refs)
        self.assertEqual(discovery["task"]["type"], "discover")

    def test_two_reports_show_masked_words_and_resume_the_same_delivery(self) -> None:
        result = workflow.start(self.source, None, ["blocked", "titles"], True, None)
        workspace = Path(result["workspace"])
        self.assertEqual(result["receipt"]["status"], "report_only")
        self.assertGreater(build_review_html.workspace_review(workspace, 80, 3)["summary"]["blocked_candidates"], 0)
        self.assertEqual(workflow.advance(workspace)["receipt"]["delivery_dir"], result["receipt"]["delivery_dir"])

    def test_keep_basis_is_checked_before_the_judgment_becomes_immutable(self) -> None:
        review = self.review()
        with self.assertRaisesRegex(workflow.WorkflowError, "keep_basis_required"):
            self.send(review, items=self.rows(review, "keep"))
        self.assertEqual(workflow.advance(self.workspace), review)
        rows = self.rows(review, "keep", basis_type="plot_dependency")
        rows[0]["reason"] = "文" * 501
        with self.assertRaisesRegex(workflow.WorkflowError, "invalid_keep_basis"):
            self.send(review, items=rows)
        self.assertEqual(workflow.advance(self.workspace), review)
        rows[0]["reason"] = "文" * 500
        result = self.send(review, items=rows)
        self.assertEqual(result["receipt"]["status"], "completed")
        self.assertIn(AD, Path(result["receipt"]["primary_output"]).read_text(encoding="utf-8"))

    def test_partial_reader_request_preserves_other_judgments_and_cannot_be_reversed(self) -> None:
        review = self.review()
        waiting = self.send(review, items=self.rows(review, "uncertain", owner="user"))
        payload = build_review_html.build_review_payload(build_review_html.workspace_review(self.workspace, 80, 3))
        first, other = payload["modules"]["ads"]["items"]
        request = {key: payload[key] for key in ("workspace_identity", "review_state_id")}
        request.update(schema="cml.review-request.v2", delivery_id=Path(waiting["receipt"]["delivery_dir"]).name, requests=[{
            "candidate_id": first["candidate_id"], "candidate_fingerprint": first["candidate_fingerprint"],
            "verdict": "keep", "reason_code": "narrative_text", "note": "",
        }])
        path = self.root / "读者选择.json"
        path.write_text(json.dumps(request), encoding="utf-8")
        route = workflow.import_review(self.workspace, path)
        self.assertEqual(workflow.import_review(self.workspace, path), route)
        request["requests"][0].update(verdict="delete", reason_code="external_ad_block")
        path.write_text(json.dumps(request), encoding="utf-8")
        with self.assertRaisesRegex(workflow.WorkflowError, "review_request_pending"):
            workflow.import_review(self.workspace, path)
        self.assertEqual(workflow.advance(self.workspace), route)
        with self.assertRaisesRegex(workflow.WorkflowError, "user_requested_keep"):
            self.send(route, items=self.rows(route, "delete"))
        with self.assertRaisesRegex(workflow.WorkflowError, "user_decision_cannot_be_reassigned"):
            self.send(route, items=self.rows(route, "uncertain", owner="agent"))
        self.assertEqual([row["id"] for row in route["task"]["items"]], [first["candidate_id"]])
        result = self.send(route, items=self.rows(route, "keep", basis_type="plot_dependency"))
        self.assertEqual(result["receipt"]["status"], "needs_review")
        formal = {row["candidate_id"]: row for row in workflow.load_jsonl(self.workspace / workflow.FORMAL)}
        self.assertEqual(formal[first["candidate_id"]]["verdict"], "keep")
        self.assertEqual(formal[other["candidate_id"]]["review_owner"], "user")
        self.assertEqual(workflow.advance(self.workspace, retry_agent=True), result)

    def test_cross_page_conflict_can_be_corrected_before_compilation(self) -> None:
        self.source.write_text(
            "第一章 渡口\n" + "".join(f"她赶到第{i}个渡口。\n{AD}\n那是第{i}个晚上。\n" for i in range(40)),
            encoding="utf-8", newline="\n",
        )
        profile = workflow.start(self.source, None, None, False, None)
        self.workspace = Path(profile["workspace"])
        result = self.send(self.send(profile, references=[], profile={}), items=[])
        self.assertGreater(result["task"]["pages"], 1)
        while result["task"]["page"] < result["task"]["pages"]:
            item, = result["task"]["items"]
            fields = {"id": item["id"], "occurrences": [occ["id"] for occ in item["occurrences"]]}
            if result["task"]["page"] == 1:
                fields["conflict"] = "首处与后文情节有关。"
            result = self.send(result, items=[fields])
        with self.assertRaisesRegex(workflow.WorkflowError, "split_or_keep_occurrence_conflict"):
            self.send(result, items=self.rows(result, "delete"))
        self.assertEqual(workflow.advance(self.workspace), result)
        resolved = self.send(result, items=self.rows(result, "keep", basis_type="plot_dependency"))
        self.assertEqual(resolved["receipt"]["status"], "completed")
        self.assertEqual(Path(resolved["receipt"]["primary_output"]).read_bytes(), self.source.read_bytes())

    def test_retry_agent_is_explicit_and_bound_to_unresolved_agent_items(self) -> None:
        review = self.review()
        keep, pending = self.rows(review, "keep", basis_type="plot_dependency")[0], self.rows(review, "uncertain")[1]
        waiting = self.send(review, items=[keep, pending])
        self.assertEqual(waiting["receipt"]["status"], "needs_review")
        self.assertEqual(workflow.advance(self.workspace)["receipt"]["delivery_dir"], waiting["receipt"]["delivery_dir"])
        retry = workflow.advance(self.workspace, retry_agent=True)
        self.assertEqual([item["id"] for item in retry["task"]["items"]], [pending["id"]])
        self.assertEqual(retry["task"]["items"][0]["previous_reason"], pending["reason"])
        self.assertNotEqual(retry["task"]["token"], review["task"]["token"])
        self.assertEqual(workflow.advance(self.workspace), retry)
        result = self.send(retry, items=self.rows(retry, "delete"))
        self.assertEqual(result["receipt"]["status"], "completed")
        text = Path(result["receipt"]["primary_output"]).read_text(encoding="utf-8")
        self.assertIn(AD, text)
        self.assertNotIn(AD.replace("reader", "reader2"), text)
        self.assertEqual(workflow.advance(self.workspace)["receipt"]["delivery_dir"], result["receipt"]["delivery_dir"])
