from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_delete_authority_v2 import AD
from tests.test_verify_keep_basis_mapping import anchor, keep_decision, residual_candidate, source_candidate
import finalize_ad_decisions as finalize
import scan_ads
import verify
import workflow


def send(root: Path, result: dict, **fields) -> dict:
    task = result["task"]
    reply = root / "reply.json"
    reply.write_text(json.dumps({
        "schema": workflow.REPLY_SCHEMA, "token": task["token"], "action": task["type"], **fields,
    }), encoding="utf-8")
    return workflow.submit(Path(result["workspace"]), reply)


def repeated_quotes(root: Path, count: int) -> tuple[int, dict]:
    original = root / "卷宗.txt"
    text = "第一章 卷宗\n" + "".join(f"翻阅第{i}页。\n纸条上写着：\n{AD}\n" for i in range(count))
    original.write_bytes(text.encode())
    profile = workflow.start(original, None, None, False, None)
    discover = send(root, profile, references=[], profile={})
    result = send(root, discover, items=[])
    reviewed = 0
    while result["next_action"] == "review":
        rows = []
        for item in result["task"]["items"]:
            row = {"id": item["id"], "occurrences": [occ["id"] for occ in item["occurrences"]]}
            reviewed += len(row["occurrences"])
            if item["decision_required"]:
                row.update(verdict="keep", confidence=0.99, basis_type="plot_dependency", reason="每处都是纸条上的证物。")
            rows.append(row)
        result = send(root, result, items=rows)
    return reviewed, result["receipt"]


class OccurrenceVerificationTests(unittest.TestCase):
    def test_invalid_page_numbers_and_links_never_resolve_to_receipts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "原书.txt"
            source.write_bytes("第一章 卷宗\n灯光很暗。\n".encode())
            workspace = workflow.preprocess.run(source, encoding="utf-8")
            for numbers in ((1, 1), (0,), (True,), ("../原书.txt",)):
                with self.subTest(numbers=numbers), self.assertRaisesRegex(ValueError, "invalid_review_page"):
                    workflow._review_response_paths(workspace, [{"page_number": n} for n in numbers])
            one = [{"page_number": 1}]
            with patch.object(workflow, "RESPONSES", "../outside"), self.assertRaises(ValueError):
                workflow._review_response_paths(workspace, one)
            page = workflow._review_response_paths(workspace, one)[1]
            page.parent.mkdir(parents=True)
            try:
                page.symlink_to(source)
            except OSError:
                # Non-privileged Windows environments can still exercise lstat's link result.
                with patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=stat.S_IFLNK)):
                    with self.assertRaisesRegex(ValueError, "regular file"):
                        workflow._review_response_paths(workspace, one)
            else:
                with self.assertRaisesRegex(ValueError, "regular file"):
                    workflow._review_response_paths(workspace, one)

    def test_page_batch_checks_all_aliases_without_resolving_every_normal_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "卷宗.txt"
            source.write_bytes("第一章 卷宗\n灯光很暗。\n".encode())
            workspace = workflow.preprocess.run(source, encoding="utf-8")
            entries = [{"page_number": n} for n in range(1, 386)]
            target = workspace / workflow.RESPONSES / "page_0385.jsonl"
            target.parent.mkdir(parents=True)
            target.write_bytes(b'{"valid":true}\n')
            with patch.object(workflow, "_resolve_in_validated_workspace",
                              wraps=workflow._resolve_in_validated_workspace) as resolver:
                paths = workflow._review_response_paths(workspace, entries)
            self.assertEqual(len(paths), len(entries))
            self.assertLess(resolver.call_count, 3)
            self.assertFalse(workflow._page_current(paths[1], {"valid": True}))
            self.assertTrue(workflow._page_current(paths[385], {"valid": True}))
            self.assertFalse(workflow._page_current(paths[385], {"valid": False}))
            for index, protected in enumerate((source, workspace / "manifest.json", workspace / "versions/v0_original.txt")):
                os.link(protected, paths[384 - index])
                with self.assertRaisesRegex(ValueError, "protected input"):
                    workflow._review_response_paths(workspace, entries)

    def test_review_and_delivery_on_both_sides_of_legacy_preview_limit(self) -> None:
        for count in (119, 120, 121):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                with patch.object(finalize, "resolve_workspace_paths", wraps=finalize.resolve_workspace_paths) as resolve:
                    reviewed, receipt = repeated_quotes(root, count)
                batches = [
                    reads for call in resolve.call_args_list
                    if (reads := call.kwargs.get("reads"))
                    and all(name.startswith("candidates/ads_review_pages/page_") for name in reads)
                ]
                self.assertEqual(len(batches), 1)
                self.assertGreater(len(batches[0]), 1)
                self.assertEqual(reviewed, count)
                self.assertEqual(receipt["status"], "completed")
                self.assertEqual(Path(receipt["primary_output"]).read_bytes(), (root / "卷宗.txt").read_bytes())

    def test_large_group_missing_moved_duplicate_and_truncated_occurrences_block(self) -> None:
        maximum = scan_ads.MAX_ANCHORS_PER_CANDIDATE
        text = (AD + "\n") * maximum
        candidates, _ = scan_ads.scan_candidates(text, max_anchors=maximum)
        candidate, = candidates
        self.assertEqual(len(candidate["anchors"]), maximum)
        source = source_candidate("original", [
            anchor(str(i), AD, entry["offset"]) for i, entry in enumerate(candidate["anchors"])
        ])
        decision = keep_decision(source)

        def leftover(rows, formal=decision):
            return verify.residual_records(rows, [formal], source_candidates=[source])

        self.assertEqual(leftover(candidates), [])
        incomplete = {**decision, "anchor_ids": decision["anchor_ids"][:-1]}
        self.assertTrue(leftover(candidates, incomplete))
        self.assertTrue(leftover([candidate, candidate]))
        last = candidate["anchors"][-1]
        shifted = dict(last, offset=last["offset"] + 1, end=last["end"] + 1)
        self.assertTrue(leftover([dict(candidate, anchors=candidate["anchors"][:-1] + [shifted])]))
        extra, _ = scan_ads.scan_candidates(text + AD + "\n", max_anchors=maximum)
        self.assertTrue(extra[0]["anchors_truncated"])
        self.assertTrue(leftover(extra))

    def test_direct_signal_alone_cannot_authorize_other_locations_or_duplicate_claims(self) -> None:
        source = source_candidate("original", [anchor("first", AD, 20)])
        decision = keep_decision(source)
        del decision["keep_basis"]
        decision["evidence"] = [{"type": "direct_signal", "value": ["url"]}]
        same = residual_candidate([anchor("A", AD, 20)])
        different = residual_candidate([anchor("B", AD, 21)])
        self.assertEqual(verify.residual_records([same], [decision], source_candidates=[source]), [])
        for records in ([different], [same, same], [same, different]):
            self.assertEqual(len(verify.residual_records(records, [decision], source_candidates=[source])), 1)
