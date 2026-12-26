from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.test_delete_authority_v2 import AD
from tests.test_residual_audit_v2 import RESIDUAL
import workflow as wf
import residual_audit
import reading_evidence


class AutonomousTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="autonomy-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def start(self, text, name="书"):
        path = self.root / (name + ".txt")
        path.write_bytes(text.encode())
        result = wf.start(path, None, None, False, None)
        self.ws = Path(result["workspace"])
        return result

    def send(self, result, **data):
        task = result["task"]
        file = self.root / "reply.json"
        file.write_text(json.dumps({
            "schema": wf.REPLY_SCHEMA, "token": task["token"], "action": task["type"], **data,
        }), encoding="utf8")
        return wf.submit(self.ws, file)

    def review(self, text, name="书"):
        return self.send(self.send(self.start(text, name), profile={}, references=[]), items=[])

    def test_paired_residual_and_mapping(self):
        pair = "关注公众号【松灯书亭】\n \n  回复书名领取完整版"
        doc = "第一章 灯\n" + pair + "\n"
        self.review(doc)
        mf = wf.load_manifest(self.ws)
        test_report = "report/isolated_route.json"
        (self.ws / test_report).write_text(json.dumps({
            "independent_residual_scan": residual_audit.scan_lines(doc), "run_id": "probe"
        }), encoding="utf8")
        mf["stages"]["6_verify"] = {"status": "blocked", "report": test_report}
        task = wf._residual_task(self.ws, wf.read_request(self.ws, mf), mf, {"rounds": []})
        self.assertIsNotNone(task)
        self.assertEqual(task["items"][0]["text"], pair)
        self.assertEqual(task["items"][0]["source_line"], 2)
        wf._residual_response(self.ws, task, {"action": "residual_review", "token": task["token"],
                              "schema": wf.REPLY_SCHEMA, "items": [{"id": "r1", "verdict": "keep", "reason": "证物"}]})
        self.assertEqual(set(wf._discovery(self.ws)["literals"]), {"关注公众号【松灯书亭】", "回复书名领取完整版"})

    def test_residual_gets_bound_reading_and_prior_reason(self):
        doc = "第一章 灯\n" + "听见脚步声。"*180 + "停电了。\n" + RESIDUAL + "\n"
        res = self.send(self.review(doc), items=[])
        self.assertEqual(res["next_action"], "residual_review")
        text = wf.context(self.ws, res["task"]["token"], "r1", "paragraph", 0)["task"]["items"][0]["text"]
        self.assertIn("停电了。", text)
        review = self.send(res, items=[{"id": "r1", "verdict": "uncertain", "reason": "核实阅读码"}])
        self.assertEqual(review["task"]["items"][0]["occurrences"][0]["residual"]["reason"], "核实阅读码")
        with self.assertRaises(wf.WorkflowError):
            wf.context(self.ws, res["task"]["token"], "r1", "paragraph", 0)

    def test_joined_profile_validates_before_commit_and_is_idempotent(self):
        first = self.start("第一章 灯\n窗外夜雨初歇。\n")
        hint = {"sample_id": "s1", "kind": "named_destination", "literal": "别书词汇", "reason": "待核实"}
        with self.assertRaisesRegex(wf.WorkflowError, "observed_literal"):
            self.send(first, profile={}, references=[], discoveries=[hint])
        self.assertEqual(wf.advance(self.ws), first)
        hint["literal"] = "窗外夜雨"
        review = self.send(first, profile={}, references=[], discoveries=[hint])
        self.assertEqual(review["next_action"], "review")
        self.assertEqual(self.send(first, profile={}, references=[], discoveries=[hint]), review)
        self.assertEqual(wf._discovery(self.ws)["literals"], ["窗外夜雨"])

    def test_merged_evidence_reaches_beyond_preview_and_centered_chapter(self):
        doc = "第一章 手记\n" + "风停了。" * 1600 + "\n" + AD + "\n" + "路灯微亮。" * 96 + "\n灯罩忽然碎了。\n"
        doc += AD.replace("reader", "readerb") + "\n" + "纸片在飞。" * 900 + "\n"
        result = self.review(doc)
        task = result["task"]
        self.assertEqual(len(task["readings"]), 1)
        self.assertIn("灯罩忽然碎了。", task["readings"][0]["text"])
        self.assertEqual(len(task["readings"][0]["targets"]), 2)
        chapter = wf.context(self.ws, task["token"], task["items"][0]["id"]+"/1", "chapter", 0)["task"]
        self.assertIn("灯罩忽然碎了。", chapter["items"][0]["text"])
        self.assertIsNotNone(chapter["next_cursor"])
        self.assertEqual(wf.status(self.ws)["task"], task)
        path = self.ws / wf.V1
        path.write_bytes(path.read_bytes().replace("灯罩".encode(), "石头".encode()))
        with self.assertRaises(ValueError):
            wf.advance(self.ws)

    def test_recovery_revisits_only_agent_owned_positions_once(self):
        start = self.start("第一章 甲\n" + AD + "\n" + "旧城风声。" * 580 + "\n")
        review = self.send(start, profile={}, references=[], discoveries=[])
        row = {"id": review["task"]["items"][0]["id"], "occurrences": ["1"],
               "confidence": .6, "verdict": "uncertain", "reason": "需核对文中旁白"}
        retry = self.send(review, items=[row])
        self.assertEqual(retry["next_action"], "review")
        self.assertIn("previous_reason", retry["task"]["items"][0])
        self.assertGreater(len(retry["task"]["readings"][0]["text"]), len(review["task"]["readings"][0]["text"]))
        self.assertEqual(self.send(retry, items=[row])["receipt"]["status"], "needs_review")

    def test_diagnostic_in_delivery_does_not_modify_chapters(self):
        text = "第一章 甲\n他来过。\n第三章 乙\n他又来了。\n"
        result = self.send(self.review(text), items=[])
        self.assertEqual(result["chapter_alerts"]["by_category"], {"missing_chapter_number": 1})
        self.assertEqual(wf.status(self.ws)["chapter_alerts"], result["chapter_alerts"])
        self.assertEqual(Path(result["receipt"]["primary_output"]).read_bytes(), text.encode())

    def test_only_unchanged_contiguous_occurrences_map_back(self):
        original = RESIDUAL + "\n移去此行\n" + RESIDUAL + "\n"
        a = len(RESIDUAL)+1
        final = original[:a]+original[a+5:]
        ops = [{"start": a, "end": a+5, "replacement": ""}]
        audit = residual_audit.scan_lines(final)
        hits = reading_evidence.residual_origins(original, final, ops, audit)
        self.assertEqual([r["source_line"] for r in hits], [1, 3])
        with self.assertRaises(ValueError):
            reading_evidence.residual_origins(original, final+"！", ops, audit)
        seam = RESIDUAL[:5]+"甲"+RESIDUAL[5:]
        ops = [{"start": 5, "end": 6, "replacement": ""}]
        self.assertFalse(reading_evidence.residual_origins(seam, RESIDUAL, ops, residual_audit.scan_lines(RESIDUAL)))

    def test_secondary_observations_do_not_grant_deletion(self):
        page = self.review("第一章 甲\n" + (AD + "\n") * 10 + "旧城风声。" * 180 + "\n")
        row = {"id": page["task"]["items"][0]["id"], "occurrences": [str(i) for i in range(1, 11)],
               "confidence": .98, "verdict": "delete", "reason": "反复推广"}
        blocked = self.send(page, items=[row])
        self.assertEqual(blocked["receipt"]["reason"]["code"], "second_review_required")
        packet = wf.second_review(self.ws, 1)["task"]
        self.assertNotIn("反复推广", str(packet))
        self.assertNotIn("suggestion", str(packet))
        rows = [{"id": k, "verdict": "delete", "reason": "孤立推广"} for k in packet["ids"]]
        packet_reply = {"token": packet["token"], "items": rows}
        for bad in ({"token": "0"*64, "items": rows}, {**packet_reply, "items": rows[1:]}):
            with self.assertRaises(wf.WorkflowError):
                wf.second_review(self.ws, 1, bad)
        rows[2]["verdict"] = "keep"
        comparison = wf.second_review(self.ws, 1, packet_reply)
        self.assertEqual(len(comparison["differences"]), 1)
        self.assertFalse(comparison["authorized"])
        self.assertEqual(wf.advance(self.ws), blocked)
        self.assertFalse((self.ws / wf.FORMAL).exists())
