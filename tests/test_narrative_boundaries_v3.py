from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from tests.test_delete_authority_v2 import policy, scan_ads
from tests.test_workflow_v2 import call, empty_discovery, submit
import residual_audit


VISIT = "请访问 https://reader.example.com 获取后续内容"
CHANNEL = "关注公众号【松灯书亭】"
REPLY = "回复书名领取完整版"
SEARCH = "全本无删减，搜「星河书屋」继续看！"


def candidate_for(line: str) -> dict:
    candidates, _ = scan_ads.scan_text(line)
    scan_ads.attach_candidate_fingerprints(candidates)
    scan_ads.attach_anchor_ids(candidates)
    scan_ads.bind_edit_plans(candidates)
    candidate, = candidates
    return candidate


class NarrativeBoundariesTests(unittest.TestCase):
    def test_dialogue_negation_and_ambiguous_splices_never_get_deletion_authority(self) -> None:
        for line in (
            f"“{CHANNEL}，{REPLY}。”她读完便把纸条揉成一团。",
            "“请加入书友群 123456，获取更新。”他说。",
            f"不必{CHANNEL}，{REPLY}。",
            f"她合上书。{VISIT}，船夫起身离开。",
            f"她关上门，站外更新提示：{VISIT}。",
            f"她笑着说：{VISIT}。",
            f"他指着墙上的字念道：{VISIT}。",
            f"墙上写道：{VISIT}。",
            f"她叮嘱他：{VISIT}。",
            f"船夫说：站外更新提示：{VISIT}。",
            f"走！{VISIT}。",
            f"她关上门。{VISIT}。走！",
        ):
            with self.subTest(line=line):
                result = policy.delete_eligibility(candidate_for(line), source_text=line)
                self.assertFalse(result["delete_allowed"])
                self.assertFalse(result["segment_delete_allowed"])

    def test_a_visit_cue_does_not_grant_authority_over_adjacent_text(self) -> None:
        suffix = f"{VISIT}。".ljust(505, "站")
        self.assertFalse(policy.delete_eligibility(candidate_for(suffix), source_text=suffix)["delete_allowed"])
        line = f"{VISIT}。"
        text = "船夫对她说：\n" + line
        candidates, _ = scan_ads.scan_text(text)
        self.assertTrue(candidates)
        for candidate in candidates:
            result = policy.delete_eligibility(candidate, source_text=text)
            self.assertIn("narrative_context", result["delete_blockers"])

    def test_middle_ad_preserves_the_narrators_own_punctuation(self) -> None:
        for line, expected in (
            (f"她大喊！{VISIT}。他没有听见。", "她大喊！他没有听见。"),
            (f"有人吗？{VISIT}！他没有听见。", "有人吗？他没有听见。"),
            (f"她合上书。{SEARCH}", "她合上书。"),
        ):
            with self.subTest(line=line):
                candidate = candidate_for(line)
                result = policy.delete_eligibility(candidate, source_text=line)
                self.assertFalse(result["delete_allowed"])
                self.assertTrue(result["segment_delete_allowed"])
                self.assertEqual(policy.edit_plan_preview(candidate)[0]["after_text"], expected)

    def test_unambiguous_external_lines_remain_deletable(self) -> None:
        for line in (f"{VISIT}。", f"站外阅读：{VISIT}。", f"{CHANNEL}，{REPLY}。", SEARCH):
            with self.subTest(line=line):
                self.assertTrue(policy.delete_eligibility(candidate_for(line), source_text=line)["delete_allowed"])

    def test_pair_keep_needs_both_exact_occurrences_and_cannot_cover_a_repeat(self) -> None:
        pair = f"  {CHANNEL} \n\n  {REPLY}  \n"
        text = pair + "月亮升起来了。\n" + pair
        first, second = [
            (text.index(line), text.index(line) + len(line), hashlib.sha256(line.encode()).hexdigest())
            for line in (CHANNEL, REPLY)
        ]
        for auth in ({first}, {second}, {first, (*second[:2], first[2])}, {second, (0, *first[1:])}):
            self.assertEqual(residual_audit.scan_lines(text, authorizations=auth)["strong_count"], 2)
        result = residual_audit.scan_lines(text, authorizations={first, second})
        self.assertEqual([row["accounted_for"] for row in result["hits"]], [True, False])

    def test_formal_keep_of_a_paired_invitation_reaches_publication(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "孤舟.txt"
            text = f"第一章 夜\n她站在桥上。\n{CHANNEL}\n\n  {REPLY}\n夜深了。\n"
            source.write_text(text, encoding="utf-8", newline="\n")
            review = empty_discovery(root, call(root, "start", "--source", source))
            item, = review["task"]["items"]
            receipt = submit(root, review, {
                "action": "review",
                "items": [{
                    "id": item["id"], "occurrences": [entry["id"] for entry in item["occurrences"]],
                    "verdict": "keep", "confidence": 0.99, "basis_type": "plot_dependency",
                    "reason": "两行连起来是后文破案所用的暗号。",
                }],
            })["receipt"]
            self.assertEqual(receipt["status"], "completed")
            self.assertEqual(Path(receipt["primary_output"]).read_bytes(), text.encode())
            self.assertEqual(source.read_bytes(), text.encode())
