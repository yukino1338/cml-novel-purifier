from __future__ import annotations

import hashlib
import random
import tempfile
import unittest
from pathlib import Path

from tests.test_delete_authority_v2 import AD, common, decision, finalize, scan_identity
from tests.test_workflow_v2 import call, decide, empty_discovery


def book(*, head: bool = False, paragraphs: int = 25, count: int = 20) -> str:
    rng = random.Random(1234)
    chapters = []
    for i in range(1, count + 1):
        body = "".join(
            "".join(rng.choices("春河映山月书廊远林照星舟岸墨衣微灯心野藤藤清柳雾窗夜岸云海石", k=120)) + "。\n"
            for _ in range(paragraphs)
        )
        chapters.append(f"第{i}章 江桥\n" + (AD + "\n" + body if head else body + AD + "\n"))
    return "".join(chapters)


def compile_book(
    text: str, *, source: bool = True, spoof_title: bool = False, spoof_index: bool = False,
    omit_last: bool = False, evidence_type: str = "automatic_delete_gate",
) -> dict:
    """Simulate a fully approved scan, including faulty or incomplete chapter metadata."""
    anchors = []
    cursor = 0
    for number, line in enumerate(text.splitlines(True), 1):
        if line.startswith("第"):
            title = line.strip()
        if line.startswith("站外更新提示"):
            original = line.strip()
            index = len(anchors) + 1
            anchors.append({
                "line": number, "offset": cursor, "end": cursor + len(original), "original": original,
                "prefix": text[max(0, cursor - 10):cursor], "suffix": text[cursor + len(original):][:10],
                "chapter": {"index": 1 if spoof_index else index, "title": f"第{index}章 伪造" if spoof_title else title},
            })
        cursor += len(line)
    if omit_last:
        anchors.pop()
    candidate = {
        "candidate_id": "AD-0001", "anchors": anchors, "occurrence_count": len(anchors),
        "anchors_truncated": False, "risk_hint": "low",
    }
    scan_identity.attach_candidate_fingerprints([candidate])
    scan_identity.attach_anchor_ids([candidate])
    scan_id = "a" * 64
    review = decision(candidate, {"scan_id": scan_id})
    draft = {**review, "risk": "low", "evidence": [{"type": evidence_type}]}
    return finalize.compile_formal_decisions(
        [candidate], [review], [draft], scan_id=scan_id, source_text=text if source else None,
    )[0]


class ChapterRepeatGuardTests(unittest.TestCase):
    def test_public_workflow_removes_only_verified_twenty_chapter_footers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "匿名江渡.txt"
            text = book()
            source.write_bytes(text.encode())
            first = call(root, "start", "--source", source)
            page = empty_discovery(root, first)
            while page["kind"] == "task":
                self.assertEqual(page["task"]["type"], "review")
                page = decide(root, page, "delete")
            receipt = page["receipt"]
            self.assertEqual(receipt["status"], "completed")
            self.assertEqual(receipt["counts"]["operations"], 20)
            self.assertEqual(Path(receipt["primary_output"]).read_bytes(), text.replace(AD + "\n", "").encode())
            workspace = Path(first["workspace"])
            formal, = common.load_jsonl(workspace / "decisions/ads_decisions.jsonl")
            check = formal["chapter_repeat_check"]
            self.assertEqual(check["source_sha256"], hashlib.sha256(text.encode()).hexdigest())
            self.assertEqual(check["line_sha256"], hashlib.sha256(AD.encode()).hexdigest())
            self.assertEqual(check["boundary"], "end")
            self.assertEqual(check["chapters"], 20)
            self.assertEqual(check["deleted_characters"], receipt["counts"]["deleted_characters"])
            self.assertEqual(call(root, "resume", "--workspace", workspace)["receipt"], receipt)
            self.assertEqual(source.read_bytes(), text.encode())

    def test_heading_repeat_and_unchanged_below_threshold(self) -> None:
        self.assertNotIn("chapter_repeat_check", compile_book(book(count=19)))
        head = compile_book(book(head=True, count=30))
        self.assertEqual(head["chapter_repeat_check"]["boundary"], "start")

    def test_two_percent_including_removed_line_breaks_is_not_exempt(self) -> None:
        text = book(paragraphs=21)
        removed = 20 * (len(AD) + 1)
        margin = 50 * removed - len(text)
        self.assertGreater(margin, 0)
        exact = text.replace("。", "柳" * margin + "。", 1)
        self.assertEqual(len(exact), 50 * removed)
        with self.assertRaisesRegex(ValueError, "second_review_required"):
            compile_book(exact)
        smaller = compile_book(exact.replace("。", "柳。", 1))
        self.assertEqual(smaller["chapter_repeat_check"]["deleted_characters"], removed)

    def test_unsafe_or_unverifiable_repeats_still_stop(self) -> None:
        text = book()
        cases = {
            "large share": (book(paragraphs=20), {}),
            "unbound": (text, {"source": False}),
            "title spoof": (text, {"spoof_title": True}),
            "collapsed chapter indexes": (text, {"spoof_index": True}),
            "family evidence only": (text, {"evidence_type": "family_similarity"}),
            "omitted appearance": (book(count=21), {"omit_last": True}),
            "chapter number spoof": (text.replace("第8章", "第88章"), {}),
            "quoted elsewhere": (text.replace("。", f"。\n他写下“{AD}”。", 1), {}),
            "target elsewhere": (text.replace("。", "。她记下 READER.example.com。", 1), {}),
            "fullwidth target": (text.replace("。", "。她抄下 ｒｅａｄｅｒ．ｅｘａｍｐｌｅ．ｃｏｍ。", 1), {}),
            "substituted dots": (text.replace("。", "。她按下 reader。example。com。", 1), {}),
            "target split by invisible spaces": (text.replace("。", "。她看见 rea\u200bder 点 example .com。", 1), {}),
            "two targets": (text.replace("reader.example", "other.example", 1), {}),
            "inside chapter": (text.replace(AD, AD + "\n江水推开小船。", 1), {}),
            "mixed sentence": (text.replace(AD, AD + "她合上手册。"), {}),
            "warning": (text.replace(AD, "切莫相信接下来的消息。\n\n\n" + AD, 1), {}),
            "implicit warning": (text.replace(AD, "下边这段千万不能照做。\n" + AD, 1), {}),
            "plot clue": (text.replace(AD, "那是父亲留给她的最后一行密码。\n" + AD, 1), {}),
            "dying words": (text.replace(AD, "临死前，他留下这样一段遗言。\n" + AD, 1), {}),
            "deferred reference": (text.replace("。", "。下一页原来是案件的关键。", 1), {}),
            "implicit reference across heading": (
                text.replace("第2章 江桥\n", "第2章 江桥\n她照着上一页末尾的地址找到了父亲。\n"), {}),
            "evidence beyond scan context": (
                text.replace(AD, "她找到了一件证物。" + "风起。" * 100 + "\n" + AD, 1), {}),
            "other side of heading": (text.replace("第2章 江桥\n", "第2章 江桥\n上述网址是关键线索。\n"), {}),
        }
        for name, (source, kwargs) in cases.items():
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "second_review_required|narrative_context"):
                compile_book(source, **kwargs)
