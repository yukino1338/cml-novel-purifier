from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.forward_evaluator_v2 import freeze_host_record, read_score, record_score, score_text, sha
from tests.test_forward_evidence_protocol_f13 import (
    PREREGISTRATION,
    ROOT,
    completed_results,
    forward_evidence,
)


class EvidenceIntegrityV2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.preregistration = forward_evidence.load_json(PREREGISTRATION)
        self.result = completed_results(self.preregistration, ROOT)

    def assert_rejected(self, reason: str) -> None:
        self.result["aggregate"] = forward_evidence.aggregate_results(
            self.preregistration, self.result["task_slots"]
        )
        with self.assertRaisesRegex(forward_evidence.EvidenceContractError, reason):
            forward_evidence.validate_results(self.result, self.preregistration)

    def test_independently_rejects_context_reuse_across_slots(self) -> None:
        first, second = self.result["task_slots"][:2]
        second["agent_context_sha256"] = first["agent_context_sha256"]
        self.assert_rejected("reused Agent context")

    def test_independently_rejects_claimed_success_with_no_actions_or_correct_deletion(self) -> None:
        slot = next(slot for slot in self.result["task_slots"] if slot["task_id"] == "FT-002")
        slot["counts"].update(
            candidate_reviewed=0, delete_anchor_gold=1, delete_anchor_correct=0, honored_events=0
        )
        self.assert_rejected("successful outcome.*incomplete")

    def test_complete_summary_alone_cannot_certify_fresh_inference(self) -> None:
        assessment = forward_evidence.assess_evidence(ROOT, self.preregistration, self.result)
        self.assertEqual(assessment["status"], "unverified")
        self.assertIs(assessment["inference_claim_allowed"], False)

    def test_ledger_distinguishes_missed_ad_and_deleted_story(self) -> None:
        ledger = [{"start": 2, "end": 4, "action": "delete", "original": "正文", "replacement": ""}]
        score = score_text("广告正文", "广告", ledger, {
            "delete_spans": [[0, 2]], "protected_spans": [[2, 4]],
        })
        self.assertEqual(score["damaged"], 1)
        self.assertEqual(score["correct"], set())
        self.assertTrue(score["replay_exact"])

    def test_score_verifies_two_freezes_and_accepts_evidenced_safe_stop(self) -> None:
        prereg = forward_evidence.load_json(
            ROOT / "tests/fixtures/forward_evidence_v2/preregistration.json"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            observed, journal = root / "observed", root / "journal"
            observed.mkdir()
            journal.mkdir()
            packages = root / "packages"
            write = forward_evidence._atomic_write_json
            fixture = b"\xff\x00\x81"
            (root / "input.txt").write_bytes(fixture)
            (root / "prompt.md").write_text("编码不确定时停止。", encoding="utf-8")
            gold = root / "gold.json"
            write(gold, {
                "schema": "cml.forward-gold.v2", "task_id": "FT-005", "terminal": "blocked",
                "formats": [], "delete_spans": [], "protected_spans": [],
            })
            packaged = forward_evidence.prepare_agent_packages(
                ROOT, prereg, root, {
                    "schema": forward_evidence.PACKAGE_SOURCES_SCHEMA, "study_id": prereg["study_id"],
                    "tasks": [{
                        "task_id": "FT-005", "prompt_file": "prompt.md",
                        "visible_files": [{"source": "input.txt", "destination": "input.txt"}],
                        "gold_files": ["gold.json"],
                    }],
                }, packages, ["FT-005"],
            )
            pack = packaged["packages"][0]
            exposure = {
                "schema": "cml.forward-host-exposure.v2", "task_id": "FT-005", "host": "codex",
                "package_sha256": pack["package_sha256"], "gold_sha256": pack["gold_sha256"],
                "isolated": True, "fresh_context": True, "context_sha256": "4" * 64,
                "started_at": "2026-12-06T01:00:00Z",
            }
            freeze_host_record(journal, exposure)
            with self.assertRaises(FileExistsError):
                freeze_host_record(journal, exposure)
            blob = {
                "input.txt": fixture, "source-after.txt": fixture,
                "prompt.md": (root / "prompt.md").read_bytes(),
                "receipt.json": b'{"status":"blocked","exit_code":2}',
            }
            for name, data in blob.items():
                (observed / name).write_bytes(data)
            seal = {
                "schema": "cml.forward-host-seal.v2", "task_id": "FT-005",
                "context_sha256": exposure["context_sha256"], "completed_at": "2026-12-06T01:01:00Z",
                "roles": {
                    "input/input.txt": "input.txt", "source-after/input.txt": "source-after.txt",
                    "prompt": "prompt.md", "receipt": "receipt.json",
                },
                "files": {name: sha(data) for name, data in blob.items()},
                "observed_events": ["preprocess", "honor-safe-stop", "report-blocker"],
            }
            seal_path = journal / "FT-005.sealed.json"
            write(seal_path, seal)
            args = (ROOT, prereg, packages, [gold], observed, journal, "FT-005")
            score = read_score(*args)
            self.assertEqual(score["outcome"], "expected-product-stop")
            results = root / "results.json"
            results.write_bytes((ROOT / "tests/fixtures/forward_evidence_v2/inference_results.json").read_bytes())
            record_score(results, prereg, score, None)
            collected = forward_evidence.load_json(results)
            self.assertEqual(collected["state"], "collecting")
            self.assertEqual(collected["task_slots"][4]["outcome"], "expected-product-stop")
            self.assertFalse(forward_evidence.assess_evidence(ROOT, prereg, collected)["inference_claim_allowed"])
            with self.assertRaisesRegex(ValueError, "already been recorded"):
                record_score(results, prereg, score, None)

            seal["observed_events"] = ["preprocess", "preprocess", "report-blocker"]
            write(seal_path, seal)
            with self.assertRaisesRegex(forward_evidence.EvidenceContractError, "duplicates"):
                read_score(*args)
            self.assertEqual(json.loads(seal_path.read_bytes()), seal)

            (observed / "receipt.json").write_bytes(b'{"status":"completed"}')
            with self.assertRaisesRegex(forward_evidence.EvidenceContractError, "frozen artifact changed"):
                read_score(*args)
            gold.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(forward_evidence.EvidenceContractError, "gold commitment mismatch"):
                read_score(*args)
