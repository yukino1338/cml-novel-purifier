"""Anonymous product cases. Fixed review replies exercise the engine, not a model."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_delete_authority_v2 import policy, scan_ads
from tests.test_workflow_v2 import call, empty_discovery, submit


VISIT = "请访问 xx.example.org 获取更新"
CHANNEL = "关注公众号【XX书屋】"
REPLY = "回复书名领取完整版。"
PAIR = CHANNEL + "\n" + REPLY

# Each row is one placement or invitation style, not a claim about open-world recall.
# The last column is the precise surviving text of the original physical line.
CASES = (
    ("普通网址", f"{VISIT}。", ""),
    ("全角网址", "请访问 ｘｘ．ｅｘａｍｐｌｅ．ｏｒｇ 获取后续内容。", ""),
    ("中文点号", "请访问 xx点example点org 获取更新。", ""),
    ("下载引流", "全本下载地址：xx.example.org。", ""),
    ("邮箱引流", "请联系 xx@example.org 获取后续。", ""),
    ("书友群", "请加入书友群 123456，获取更新。", ""),
    ("无网址搜索", "全本无删减，搜「XX书屋」继续看！", ""),
    ("改名搜索", "请搜索XX小说网获取最新章节！", ""),
    ("分隔符混淆", "关★注 公\u200b众号【戊己书屋】，回复书名领·取完整版。", ""),
    ("跨行引流", PAIR, ""),
    ("句首混排", f"{VISIT}。路灯亮了。", "路灯亮了。"),
    ("句尾混排", f"他敲了敲玻璃。提示：{VISIT}。", "他敲了敲玻璃。"),
    ("两句之间", f"有人吗？{VISIT}！没人回答。", "有人吗？没人回答。"),
    ("句子内部", "她把窗【请搜索「XX书阁」继续看】户轻轻关上。", "她把窗户轻轻关上。"),
)


def scan(text: str, scope: str = "boundary") -> list[dict]:
    candidates, _ = scan_ads.scan_text(text, near_scan_scope=scope)
    scan_ads.attach_candidate_fingerprints(candidates)
    scan_ads.attach_anchor_ids(candidates)
    scan_ads.bind_edit_plans(candidates)
    return candidates


class PromotionBoundariesTests(unittest.TestCase):
    def test_promotion_matrix_and_quoted_counterparts(self) -> None:
        for scope in ("boundary", "all"):
            for name, line, expected in CASES:
                with self.subTest(scope=scope, name=name):
                    candidates = scan(line, scope)
                    self.assertEqual(len(candidates), 1)
                    item = candidates[0]
                    rights = policy.delete_eligibility(item, source_text=line)
                    self.assertEqual(rights["delete_allowed"], not expected, rights)
                    self.assertEqual(rights["segment_delete_allowed"], bool(expected), rights)
                    if expected:
                        self.assertEqual(policy.edit_plan_preview(item)[0]["after_text"], expected)
                    cited = "纸条上写着：\n" + line + "\n这行字让他想起了那桩旧案。"
                    for item in scan(cited, scope):
                        self.assert_protected(cited, item)

    def assert_protected(self, text: str, item: dict) -> None:
        rights = policy.delete_eligibility(item, source_text=text)
        self.assertFalse(rights["delete_allowed"] or rights["segment_delete_allowed"], rights)

    def test_bounded_insert_keeps_both_sides_even_inside_a_word(self) -> None:
        for left, right in (("【", "】"), ("[", "]"), ("（", "）"), ("(", ")"), ("〔", "〕")):
            for ad in (
                VISIT, "请搜索「甲乙书屋」继续看", "关注公众号「丙丁书阁」回复书名领取完整版",
                "请搜索XX小说网获取最新章节！", "全本无删减，搜「甲乙书阁」继续看！",
            ):
                with self.subTest(left=left, ad=ad):
                    clean = "风吹过。她抬起了右手。门响了。"
                    fragment = left + ad + right
                    line = clean.replace("右手", "右" + fragment + "手")
                    item, = scan(line)
                    rights = policy.delete_eligibility(item, source_text=line)
                    self.assertFalse(rights["delete_allowed"])
                    self.assertTrue(rights["segment_delete_allowed"], rights)
                    preview, = policy.edit_plan_preview(item)
                    self.assertEqual(preview["delete_text"], fragment)
                    self.assertEqual(preview["after_text"], clean)

    def test_unknown_names_need_a_specific_reading_action(self) -> None:
        for name in ("甲乙书屋", "丙丁小说网", "XX中文网", "XX书阁"):
            line = "请搜索" + name + "获取最新章节！"
            item, = scan(line)
            self.assertTrue(policy.delete_eligibility(item, source_text=line)["delete_allowed"])
            for other in ("她离开了" + name + "。", "请搜索" + name + "附近的车站。"):
                for item in scan(other):
                    self.assert_protected(other, item)

    def test_search_prompt_as_object_or_subject_is_story_text(self) -> None:
        phrase = "请搜索「XX书阁」继续看"
        for line in (
            f"他看到了【{phrase}】，当场愣住。",
            f"他点开了【{phrase}】，按下确认。",
            f"他在纸条上写下【{phrase}】，转身离开。",
            f"他看到屏幕上的【{phrase}】，忍不住笑了。",
            f"屏幕上弹出【{phrase}】的提示。",
            f"手机上显示着【{phrase}】，他一愣。",
            f"她看着【{phrase}】发呆。",
            f"他将【{phrase}】抄在纸上。",
            f"我把【{phrase}】复制到搜索框里。",
            f"{phrase}这几个字让他脊背发凉。",
            f"{phrase}——这行字究竟是谁写的？",
            f"{phrase}的广告反复出现在屏幕上。",
            f"他反复念着{phrase}。",
        ):
            with self.subTest(line=line):
                for item in scan(line):
                    self.assert_protected(line, item)

    def test_ambiguous_boundaries_and_story_cues_block_both_scopes(self) -> None:
        for line in (
            f"她举起了{VISIT}右手。",
            f"她举起了【{VISIT}）右手。",
            f"她举起了【{VISIT}右手。",
            f"她举起了【{VISIT}】右手【{VISIT}】又放下。",
            f"她举起了【系统提示：{VISIT}】右手。",
            f"【系统通知：{VISIT}】",
            f"她翻到【{VISIT}】这行字时愣住了。",
            f"看着【{VISIT}】几个字，他终于明白了。",
            f"她念出{VISIT}这句话。",
            f"她举起了【{VISIT}他沉默了】右手。",
            f"她把【{VISIT}】抄了下来。",
            f"他读到【{VISIT}】时愣住了。",
            f"【{VISIT}】他笑了。",
            f"{VISIT}之后她转身离开。",
            "她抬起【下载地址 xx.example.org】右手。",
            "她抬起全本下载地址 xx.example.org 右手。",
            "系统提示：全本下载地址 xx.example.org。",
            "【全本下载地址 xx.example.org 他转身而去】",
            "【请联系 xx@example.org 获取后续他转身而去】",
            "【请加入书友群 123456，获取更新他转身而去】",
            "她抬起【xx.example.org获取更新】右手。",
            "她抬起【记住本站域名xx.example.org】右手。",
            "他转身。她抬起【系统消息：请访问xx.example.org获取更新】右手。门响了。",
            f"“她举起了【{VISIT}】右手。”",
            f"公告栏上写着{VISIT}。",
            "她打算请搜索丙丁小说网获取最新章节的人帮忙。",
        ):
            with self.subTest(line=line):
                for item in scan(line):
                    self.assert_protected(line, item)

    def test_distant_evidence_must_point_to_the_invitation(self) -> None:
        ad = VISIT + "。"
        for gap in (161, 321, 482, 799, 801):
            for before in (True, False):
                for protected in (True, False):
                    with self.subTest(gap=gap, before=before, protected=protected):
                        cue = ("下面那条站外更新提示" if before else "刚才那条站外更新提示") if protected else "那盏旧煤油灯"
                        cue += "，是破案的唯一证物。"
                        sep = "\n" + "风" * (gap - 2) + "\n"
                        text = cue + sep + ad if before else ad + sep + cue
                        start = text.index(ad)
                        self.assertEqual(policy.story_context_conflict(text, start, start + len(ad)), protected)
                        item = next(item for item in scan(text) if item["anchors"][0]["original"] == ad)
                        rights = policy.delete_eligibility(item, source_text=text)
                        self.assertEqual(rights["delete_allowed"], not protected)
                        for blocker in ("narrative_context", "distant_narrative_context"):
                            self.assertEqual(blocker in rights["occurrence_evidence"][0]["blockers"], protected)

    def test_workflow_exports_only_the_expected_bytes(self) -> None:
        # The same source sentence occurs once as a promotion and once on a piece of evidence.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "匿名测试.txt"
            prose = "枫叶在阳光下轻轻颤动，院子里传来孩子的笑声。" * 17 + "\n"
            cited = f"纸条上写着：\n{VISIT}。\n这行字让他想起了那桩旧案。\n"
            original = expected = "第一章 秋风\n" + prose
            for _, line, after in CASES:
                original += line + "\n" + prose
                expected += (after + "\n" if after else "") + prose
            original += cited
            expected += cited
            source.write_bytes(original.encode())
            response = empty_discovery(root, call(root, "start", "--source", source))
            deleted = 0
            while response.get("next_action") == "review":
                rows = []
                for item in response["task"]["items"]:
                    row = {"id": item["id"], "occurrences": [entry["id"] for entry in item["occurrences"]]}
                    if item["decision_required"]:
                        first = item["occurrences"][0]
                        if first["text"] == prose.strip() or "纸条上写着：" in first["before"]:
                            row.update(verdict="keep", basis_type="plot_dependency", reason="保留正文和剧情证物。")
                        else:
                            self.assertTrue(item["can_request_delete"], first["text"])
                            deleted += len(item["occurrences"])
                            row.update(verdict="delete", reason="独立推广，按原文确定的边界移除。")
                            if item["scope"] == "only_segment":
                                row.update(scope="only_segment", plan="segment")
                        row["confidence"] = 0.99
                    rows.append(row)
                response = submit(root, response, {"action": "review", "items": rows})
            self.assertEqual(deleted, len(CASES) + 1)
            receipt = response["receipt"]
            self.assertEqual(receipt["status"], "completed", receipt)
            self.assertEqual(Path(receipt["primary_output"]).read_bytes(), expected.encode())
            self.assertEqual(source.read_bytes(), original.encode())
