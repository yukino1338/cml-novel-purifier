from __future__ import annotations

import unittest

from tests.test_delete_authority_v2 import policy, scan_ads

ADS = (
    "关注公众号【星河书屋】，回复书名领取完整版。",
    "记住本站域名：reader.example.com精彩继续。",
    "全本无删减，搜「星河书屋」继续看！",
)
PROTECTED = (
    "她把公众号【星河书屋】写进笔录。",
    "孩子打开地图，却没有访问过 reader.example.computer。",
    "他让人去搜星河书屋的地下室。",
)


class DiscoveryV2Tests(unittest.TestCase):
    def test_three_old_misses_have_candidate_coverage_in_both_scopes(self) -> None:
        text = "\n".join(["第一章 潮声", *ADS, *PROTECTED]) + "\n"
        for scope in ("boundary", "all"):
            with self.subTest(scope=scope):
                candidates, _ = scan_ads.scan_text(text, near_scan_scope=scope)
                covered = {anchor["original"] for item in candidates for anchor in item["anchors"]}
                self.assertTrue(set(ADS) <= covered)
                deletable = {
                    anchor["original"] for item in candidates if policy.delete_eligibility(item, source_text=text)["delete_allowed"]
                    for anchor in item["anchors"]
                }
                self.assertTrue(set(ADS) <= deletable)
                self.assertFalse(set(PROTECTED) & deletable)

    def test_multiline_promotion_anchors_both_positions_but_not_across_story(self) -> None:
        left, right = "关★注 公\u200b众号【星河书屋】", "回复书名领取完整版"
        for between, should_pair in (("\n", True), ("\n\n", True), ("\n她看见一盏灯。\n", False)):
            with self.subTest(between=between):
                text = f"第一章 夜\n{left}{between}{right}\n"
                candidates, _ = scan_ads.scan_text(text)
                units = [item for item in candidates if [anchor["original"] for anchor in item["anchors"]] == [left, right]]
                self.assertEqual(bool(units), should_pair)
                if units:
                    self.assertTrue(policy.delete_eligibility(units[0], source_text=text)["delete_allowed"])
                    self.assertTrue(all(text[anchor["offset"]:anchor["end"]] == anchor["original"] for anchor in units[0]["anchors"]))
