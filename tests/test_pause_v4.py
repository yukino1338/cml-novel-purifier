from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_delete_authority_v2 import AD
from tests.test_workflow_v2 import call
import workflow


class PauseTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="cml-pause-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "春江.txt"

    def answer(self, result: dict, **fields) -> dict:
        task = result["task"]
        reply = self.root / "reply.json"
        reply.write_text(json.dumps({
            "schema": workflow.REPLY_SCHEMA, "token": task["token"], "action": task["type"], **fields,
        }), encoding="utf-8")
        return workflow.submit(self.workspace, reply)

    def review(self, text: str) -> dict:
        self.source.write_bytes(text.encode())
        first = workflow.start(self.source, None, None, False, None)
        self.workspace = Path(first["workspace"])
        return self.answer(self.answer(first, profile={}, references=[]), items=[])

    def start(self, count: int, *, length: int = 1350, repeat: int = 1) -> dict:
        ads = "\n".join(AD.replace("reader", f"reader{letter}") for letter in "abc"[:count] for _ in range(repeat))
        prefix = f"第一章 归舟\n{ads}\n"
        review = self.review(prefix + ("江上风轻。" * length)[:length - len(prefix) - 1] + "\n")
        self.assertEqual(len(review["task"]["items"]), count)
        return review

    def decide(self, review: dict, *verdicts: str) -> dict:
        rows = []
        for item, verdict in zip(review["task"]["items"], verdicts, strict=True):
            row = {"id": item["id"], "occurrences": [occ["id"] for occ in item["occurrences"]],
                   "confidence": 0.98, "reason": "人工合成，逐处核对。", "verdict": verdict}
            if verdict == "keep":
                row["basis_type"] = "plot_dependency"
            if verdict in ("user", "agent"):
                row.update(verdict="uncertain", owner=verdict)
            rows.append(row)
        return self.answer(review, items=rows)

    def test_second_opinion_preview_is_read_only_bound_and_reusable(self) -> None:
        stopped = self.decide(self.start(2, repeat=5), "delete", "delete")
        receipt = stopped["receipt"]
        self.assertEqual(receipt["reason"]["code"], "second_review_required")
        self.assertIsNone(receipt["primary_output"])
        self.assertEqual(receipt["counts"]["operations"], 0)
        self.assertEqual(receipt["counts"]["delete"], 0)
        self.assertFalse((self.workspace / workflow.FORMAL).exists())
        self.assertEqual(workflow.status(self.workspace)["receipt"], receipt)
        preview = receipt["reason"]["preview"]
        self.assertEqual(preview["reasons"], ["large_deletion_share"])
        self.assertEqual((preview["operations"], preview["chapters"]), (10, 1))
        self.assertEqual(preview["characters"], 10 * (len(AD) + 1))
        self.assertEqual(preview["ratio"], preview["characters"] / len(self.source.read_text(encoding="utf-8")))
        self.assertIn("readera.example", preview["examples"][0]["text"])
        self.assertIn("10 处", Path(receipt["review"]).read_text(encoding="utf-8"))
        snapshot = {path for path in self.root.rglob("*")}
        with patch.object(workflow.finalize_ad_decisions, "run", side_effect=AssertionError("recompiled")):
            self.assertEqual(workflow.advance(self.workspace), stopped)
            self.assertEqual(workflow.advance(self.workspace, retry_agent=True), stopped)
        self.assertEqual(snapshot, {path for path in self.root.rglob("*")})
        page = workflow._page_file(self.workspace, 1)
        original = page.read_bytes()
        page.write_bytes(original.replace(b"0.98", b"0.97"))
        self.assertNotEqual(original, page.read_bytes())
        self.assertIsNone(workflow.status(self.workspace)["receipt"])
        refreshed = workflow.advance(self.workspace)
        self.assertNotEqual(refreshed["receipt"]["delivery_dir"], receipt["delivery_dir"])
        self.assertIsNone(refreshed["receipt"]["primary_output"])
        self.assertEqual(workflow.status(self.workspace)["receipt"], refreshed["receipt"])

    def test_recheck_reopens_deletions_only_and_still_checks_the_whole_book(self) -> None:
        page = self.start(3, repeat=5)
        result = self.decide(page, "delete", "delete", "keep")
        retry = call(self.root, "resume", "--workspace", self.workspace, "--recheck-deletions")
        self.assertEqual([item["id"] for item in retry["task"]["items"]],
                         [item["id"] for item in page["task"]["items"][:-1]])
        self.assertEqual(workflow.advance(self.workspace), retry)
        stopped = self.decide(retry, "delete", "delete")
        self.assertEqual(stopped["receipt"]["reason"]["code"], result["receipt"]["reason"]["code"])
        self.assertFalse((self.workspace / workflow.FORMAL).exists())
        retry = workflow.advance(self.workspace, recheck_deletions=True)
        completed = self.decide(retry, "keep", "keep")
        self.assertEqual(completed["receipt"]["status"], "completed")
        self.assertEqual(Path(completed["receipt"]["primary_output"]).read_bytes(), self.source.read_bytes())
        with self.assertRaisesRegex(workflow.WorkflowError, "deletion_recheck_not_available"):
            workflow.advance(self.workspace, recheck_deletions=True)

    def test_pending_agent_question_can_be_resolved_before_the_scope_stop(self) -> None:
        stopped = self.decide(self.start(3, repeat=5), "delete", "delete", "agent")
        self.assertEqual(stopped["receipt"]["reason"]["preview"]["unresolved_agent"], 1)
        pending = workflow.advance(self.workspace, retry_agent=True)
        self.assertEqual(len(pending["task"]["items"]), 1)
        blocked = self.decide(pending, "keep")
        self.assertEqual(blocked["receipt"]["reason"]["code"], "second_review_required")
        self.assertEqual(blocked["receipt"]["reason"]["preview"]["unresolved_agent"], 0)
        self.assertFalse((self.workspace / workflow.FORMAL).exists())

    def test_eight_percent_inclusive_is_not_a_stop(self) -> None:
        receipt = self.decide(self.start(2), "delete", "delete")["receipt"]
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["counts"]["deleted_characters"] / 1350, 0.08)

    def test_chapter_shrink_must_exceed_five_hundred_characters(self) -> None:
        for amount in (500, 501):
            self.source = self.root / f"春江{amount}.txt"
            ads = (AD.replace("reader", "abc") + "\n") * 9
            ads += AD.replace("reader", "abc" if amount == 500 else "abcd") + "\n"
            self.assertEqual(len(ads), amount)
            page = self.review(f"第一章 归舟\n{ads}" + "江上风轻。" * 150 + "\n第二章 远山\n" + "远山如黛。" * 1200 + "\n")
            result = self.decide(page, *(["delete"] * len(page["task"]["items"])))["receipt"]
            if amount == 500:
                self.assertEqual(result["status"], "completed")
            else:
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(result["reason"]["preview"]["reasons"], ["chapter_shrink"])
                self.assertEqual(result["reason"]["preview"]["characters"], amount)

    def test_verify_stop_reports_actual_loss_and_recovers_from_original(self) -> None:
        result = self.decide(self.start(2, length=1349), "delete", "delete")
        receipt = result["receipt"]
        self.assertEqual(receipt["reason"]["code"], "verification_blocked")
        preview = receipt["reason"]["preview"]
        self.assertEqual(preview["reasons"], ["deletion_ratio"])
        self.assertEqual(preview["characters"], 2 * (len(AD) + 2))
        self.assertEqual(preview["operations"], 2)
        self.assertEqual(workflow.status(self.workspace)["receipt"], receipt)
        self.assertEqual(workflow.advance(self.workspace), result)
        retry = workflow.advance(self.workspace, recheck_deletions=True)
        final = self.decide(retry, "keep", "delete")["receipt"]
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["counts"]["operations"], 1)
        self.assertEqual(Path(final["primary_output"]).read_bytes(),
                         self.source.read_bytes().replace((AD.replace("reader", "readerb") + "\n").encode(), b""))

    def test_agent_and_reader_pauses_have_different_recovery_paths(self) -> None:
        stopped = self.decide(self.start(2), "agent", "user")
        self.assertEqual(stopped["receipt"]["reason"]["code"], "agent_review_required")
        self.assertEqual(workflow.status(self.workspace)["receipt"], stopped["receipt"])
        self.assertIn("--retry-agent", stopped["receipt"]["next_action"])
        agent = workflow.advance(self.workspace, retry_agent=True)
        reader = self.decide(agent, "keep")
        self.assertEqual(reader["receipt"]["reason"]["code"], "reader_review_required")
        self.assertEqual(workflow.advance(self.workspace, retry_agent=True), reader)
        self.source.write_bytes(self.source.read_bytes() + b"!")
        self.assertIsNone(workflow.status(self.workspace)["receipt"])
        mismatch = workflow.advance(self.workspace)
        self.assertEqual(mismatch["receipt"]["reason"]["code"], "source_identity_changed")
        self.assertEqual(workflow.status(self.workspace)["receipt"], mismatch["receipt"])
