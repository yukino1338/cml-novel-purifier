from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.test_delete_authority_v2 import decision, drafts_for, finalize, scan
import ad_decision_policy as policy
import ad_watermarks
import build_review_html
import parse_structure


def periodic(count=24):
    text = []
    for i in range(count):
        text += [f"第{i+1}章 夜渡"] + [f"山坡那边亮起第{i*24+j}盏灯。河流很静，" + "夜色笼罩山谷。" * 24 for j in range(23)]
        text.append("")
        if i % 2:
            text += ["作者推荐：喜欢小说的朋友，请不要错过：青灯小说网(ｒｅａｄｅｒ点org)"]
        else:
            text += ["作者：优秀的在线阅读网站", "青灯小说网(reader.org)"]
    return "\n".join(text) + "\n尾声。\n"


def footers():
    intro = "本书下载自青灯书库：www.reader2020.org\n备用地址：www.reader2021.org\n\n"
    return intro + "".join(
        f"第{i+1}章 新月\n" + "水面像一面安静的镜子。" * 200 + f"{i}。\n\n    "
        + ("reader52.org" if i % 2 else "远帆中文网") + "\n\n------------\n\n"
        for i in range(24)
    ) + "终章\n"


class WatermarkTests(unittest.TestCase):
    def test_part_headings_must_share_a_title_and_follow_the_printed_order(self):
        headings = ["第一章 去哪儿？（一）", "第一章 去哪儿？（二）", "第二章 出发！",
                    "第三章 抵达！（上）", "第三章 抵达！（中）", "第三章 抵达！（下）"]
        text = "".join(title + "\n他们一直走。\n" for title in headings)
        chapters, _ = parse_structure.parse(text)
        self.assertEqual([c["title"] for c in chapters], headings)
        for bad in (text.replace("（二）", "（一）"), text.replace("去哪儿", "回家", 1),
                    text.replace("去哪儿", "最新章节"), text.replace("他们一直走。\n", "", 1)):
            self.assertEqual([c["title"] for c in parse_structure.parse(bad)[0]], headings[3:])
        self.assertNotIn(headings[2], [c["title"] for c in parse_structure.parse(text.replace("第三章", "第五章"))[0]])

    def test_punctuated_heading_needs_a_sequence_of_matching_chapter_dividers(self):
        text = "".join(f"------------\n\n第{i}章 出发了吗？\n\n船靠岸了。\n" for i in (1, 2, 3))
        chapters, _ = parse_structure.parse(text)
        self.assertEqual([c["number"] for c in chapters], [1, 2, 3])
        for c in chapters:
            self.assertEqual(text[c["start_offset"]:c["heading_end_offset"]], c["title"] + "\n")
        self.assertIsNone(parse_structure.match_chapter("第2章 出发了吗？"))
        for bad in (text.replace("第2章", "第7章"), text.replace("------------", "～"),
                    text.replace("？\n\n", "？\n"), text.replace("第2章", "第2章 最新章节")):
            self.assertFalse(parse_structure.parse(bad)[0])

    def test_only_the_verified_title_slot_may_repeat_profile_terms(self):
        title = "青灯远山II夜渡"
        text = periodic().replace("第1章 夜渡", title + " 作者：梅子", 1)
        text = text.replace("喜欢小说的朋友，请不要错过", f"想看更多{title}相关小说，请访问")
        proof = ad_watermarks.detect(text)
        self.assertTrue(proof)
        with tempfile.TemporaryDirectory() as tmp:
            work, report, candidates = scan(Path(tmp), text)
            ad = next(c for c in candidates if "想看更多" in c["anchors"][0]["original"])
            args = dict(source_text=text, watermarks=proof)
            terms = [title, "夜渡", "远山"]
            self.assertTrue(policy.delete_eligibility(ad, protected_terms=terms, **args)["delete_allowed"])
            for term in ("青灯", "作者", "夜渡相关", "更多青灯"):
                self.assertFalse(policy.delete_eligibility(ad, protected_terms=[term], **args)["delete_allowed"])
            self.assertFalse(policy.delete_eligibility(ad, protected_terms=terms, source_text=text)["delete_allowed"])
            reviews = [decision(c, report, "delete" if c["anchors"][0]["offset"] in proof else "keep")
                       for c in candidates]
            rows = finalize.compile_formal_decisions(candidates, reviews, drafts_for(work), source_text=text,
                                                     scan_id=report["scan_id"], protected_terms=terms)
            row = next(r for r in rows if r["candidate_id"] == ad["candidate_id"])
            for operation in (None, {"candidate_id": ad["candidate_id"]}):
                view = build_review_html.review_candidate(
                    work, "ads", ad, {"protected_terms": terms}, row, operation, source_text=text,
                )
                self.assertEqual(view["protection_conflict"], operation is None)
                self.assertFalse(view["delete_allowed"])
        self.assertFalse(ad_watermarks.detect(text.replace(title, "另一本书", 1)))

    def test_update_notice_must_be_bound_to_a_proven_stamp(self):
        notice = "《远山夜渡》无错章节将持续在更新,"
        text = footers().replace("    远帆中文网", f"    {notice}\n\n    远帆中文网", 1)
        proof = ad_watermarks.detect(text)
        start = text.index(notice)
        self.assertIn(start, set(proof))
        self.assertEqual(proof[start].group, proof[text.index("远帆中文网")].group)
        with tempfile.TemporaryDirectory() as tmp:
            _, _, candidates = scan(Path(tmp), text)
            ad = next(c for c in candidates if c["anchors"][0]["offset"] == start)
            self.assertTrue(policy.delete_eligibility(ad, source_text=text, watermarks=proof)["delete_allowed"])
            self.assertFalse(policy.delete_eligibility(ad, source_text=text)["delete_allowed"])
        for bad in (text.replace("备用地址", "档案编号"), text.replace(notice, "他说：" + notice),
                    text.replace(notice, notice + "他点了点头。"),
                    text.replace("。\n\n    《", "。纸条上写着：\n\n    《", 1),
                    text.replace(notice, notice + "\n\n扉页")):
            self.assertNotIn(bad.index(notice), set(ad_watermarks.detect(bad)))

    def test_full_source_proof_and_formal_scope(self):
        for text, count in ((periodic(), 36), (footers(), 26)):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as tmp:
                proof = ad_watermarks.detect(text)
                self.assertEqual(len(proof), count)
                work, report, candidates = scan(Path(tmp), text)
                drafts = drafts_for(work)
                pages = work / "candidates/ads_review_pages"
                records = [
                    row for page in pages.glob("page_*.json")
                    for row in json.loads(page.read_bytes())["records"]
                ]
                for row in records:
                    if any("layout_evidence" in o for o in row["occurrences"]):
                        self.assertTrue(row["can_request_delete"])
                reviews = [
                    decision(c, report, "delete" if c["anchors"][0]["offset"] in proof else "keep")
                    for c in candidates
                ]
                args = dict(scan_id=report["scan_id"], source_text=text)
                rows = finalize.compile_formal_decisions(candidates, reviews, drafts, **args)
                deleted = [r for r in rows if r["verdict"] == "delete"]
                self.assertEqual(sum(len(r["anchors"]) for r in deleted), count)
                self.assertTrue(all(r["watermark_check"]["lines"] == count for r in deleted))
                review = next(r for r in reviews if r["verdict"] == "delete")
                for change in ({"risk": "high"}, {"confidence": 0.0},
                               {"verdict": "uncertain", "blocking_reasons": ["需复查上一行"]}):
                    changed = [dict(r, **change) if r is review else r for r in reviews]
                    reason = "incomplete_or_mixed_watermarks" if "verdict" in change else "watermark_judgment_risk"
                    with self.assertRaisesRegex(finalize.SecondReviewRequired, reason):
                        finalize.compile_formal_decisions(candidates, changed, drafts, **args)
                self.assertFalse(policy.delete_eligibility(
                    next(c for c in candidates if c["anchors"][0]["offset"] in proof),
                    source_text=text, watermarks=proof, protected_terms=["青灯", "远帆", "reader", "作者"],
                )["delete_allowed"])

    def test_citation_mixed_dialogue_other_target_and_off_grid_fail_closed(self):
        text = periodic()
        self.assertTrue(ad_watermarks.detect(text))
        for bad in [
            text.replace("。\n\n作者", "。纸条上写着：\n\n作者", 1),
            text.replace("。\n\n作者", "。这是他的密码。\n\n作者", 1),
            text.replace("作者推荐", "她说：作者推荐", 1),
            text.replace("作者推荐", "不要访问。作者推荐", 1),
            text.replace("青灯小说网(reader.org)", "青灯小说网(reader.org)她赶紧合上书。", 1),
            text.replace("reader.org", "other.org", 1),
            text + "她抄下 READER。org。\n",
            text.replace("\n\n作者", "\n一阵风。\n\n作者", 1),
            periodic(3),
            footers().replace("备用地址", "档案编号", 1),
            footers().replace("远帆中文网", "远帆中文网。她合上了书。", 1) + "她在远帆中文网上找到了他。",
            footers().replace("。\n\n    ", "。纸条上写着：\n\n    ", 1),
        ]:
            with self.subTest(start=bad[:8]):
                self.assertFalse(ad_watermarks.detect(bad))

    def test_site_as_answer_attribution_and_quoted_messages_are_protected(self):
        for text in ("本章首发于", "最后附上那个署名。", "“你在哪家网站连载？”", "他在屏幕上敲下了五个字。"):
            with self.subTest(text=text):
                self.assertFalse(ad_watermarks.detect(footers().replace("。\n\n    ", f"。{text}\n\n    ", 1)))
        self.assertFalse(ad_watermarks.detect(periodic().replace("。\n\n作者", "。他复述了那条短信。\n\n作者", 1)))
        self.assertFalse(ad_watermarks.detect(footers().replace("第2章 新月", "这只是另一条访谈记录。")))
        self.assertFalse(ad_watermarks.detect(footers().replace("第2章 新月", "第1章 新月")))
        self.assertFalse(ad_watermarks.detect(footers().replace("章 新月", "章节里的问题，小明说：")))
        for phrase in ("谁在中文网", "再见文学网", "原载小说网"):
            self.assertFalse(ad_watermarks.detect(footers().replace("远帆中文网", phrase)))

    def test_related_destinations_in_the_story_block_structural_authority(self):
        for other in ("她登录了 reader2029.org。", "她在青灯书库发表过作品。", "远 帆 中 文 网"):
            self.assertFalse(ad_watermarks.detect(footers() + other))
        for other in ("READER·ORG", "ＲＥＡＤＥＲ 點 兒 ＯＲＧ", "reader 。 org", "rea\u200bder[.]org"):
            with self.subTest(other=other):
                self.assertFalse(ad_watermarks.detect(periodic() + f"案卷上记录着 {other}。"))

    def test_evidence_cannot_authorize_a_substring_or_a_different_line(self):
        text = periodic()
        proof = ad_watermarks.detect(text)
        start = next(iter(proof))
        value = text[start:text.index("\n", start)]
        for offset, fragment in [(start, value[:-1]), (start+1, value[1:])]:
            anchor = {"offset": offset, "original": fragment, "end": offset+len(fragment)}
            candidate = {"anchors": [anchor], "occurrence_count": 1, "anchors_truncated": False}
            self.assertFalse(policy.delete_eligibility(candidate, source_text=text, watermarks=proof)["delete_allowed"])
