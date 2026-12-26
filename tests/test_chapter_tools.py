from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import parse_structure  # noqa: E402
import scan_identity  # noqa: E402
import scan_titles  # noqa: E402
import chapter_repair as tool  # noqa: E402


class ChapterAlerts(unittest.TestCase):
    def test_low_confidence_long_book_keeps_its_single_verified_heading(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text = "故事简介。\n第一章 卷宗\n" + ("记录里反复出现同一张纸条。\n" * 10_000)
            source = root / "book.txt"
            source.write_bytes(text.encode())
            model, metadata = parse_structure.build_structure_artifact(text, source)
            self.assertEqual(metadata["structure_confidence"]["level"], "low")
            structure = root / "structure.json"
            structure.write_text(json.dumps(model), encoding="utf-8")
            checked = scan_identity.load_bound_structure(source, structure)
            self.assertEqual([row["kind"] for row in checked["slices"]], ["front_matter", "chapter"])
            self.assertEqual(len(checked["chapters"]), 1)
            self.assertFalse(checked["fallback_chunking"]["enabled"])

    def test_structure_is_shared_with_the_title_checker(self):
        text = "".join(f"------------\n\n第{i}章 风（来了？\n\n江面平静如镜。\n" for i in range(1, 4))
        _, summary = scan_titles.scan_text(text)
        self.assertEqual(summary["by_category"], {"unbalanced_brackets": 3})
        _, summary = scan_titles.scan_text("第一章 夜归" + "水声一直没有停过" * 5 + "。\n灯灭了。\n")
        self.assertIn("title_body_glued", summary["by_category"])

    def test_distinct_titles_can_still_be_a_duplicate_number(self):
        text = "第一章 灯\n他走向渡船。\n第三章 雨\n他走到中途。\n第三章 舟\n他回来了。\n"
        candidates, summary = scan_titles.scan_text(text)
        alerts = summary["chapter_alerts"]
        self.assertEqual(alerts["by_category"], {"duplicate_chapter_number": 1, "missing_chapter_number": 1})
        self.assertEqual(alerts["total"], 2)
        self.assertEqual([row["line"] for row in alerts["examples"]], [3, 5])
        self.assertTrue(all(c["report_only"] for c in candidates))
        self.assertNotIn("他走", str(alerts))

    def test_catalogues_volumes_parts_and_dialogue_do_not_trigger_false_alarms(self):
        for text in (
            "目录\n第一章 甲\n第四章 乙\n\n第一章 甲\n他醒了。\n第二章 乙\n又睡了。",
            "第一卷 初\n第一章 灯\n他走了。\n第二卷 终\n第一章 灯\n他回来了。",
            "第一章 雨（上）\n雨来了。\n第一章 雨（下）\n雨停了。\n番外一\n他说第三章跳过了。",
            "第一章 风\n“第二章和第三章差不多。”\n番外\n故事。\n第四章 终\n再见。",
        ):
            with self.subTest(text=text):
                self.assertEqual(scan_titles.scan_text(text)[1]["chapter_alerts"]["total"], 0)

    def test_repeated_chapter_content_and_paragraphs_warn_without_deletion(self):
        paragraph = "他打开桌上的日记本，盯着上面那个失踪已久的名字发呆。"
        text = f"第一章 早晨\n{paragraph}\n第二章 夜晚\n  {paragraph}\n第三章 别处\n{paragraph}\n{paragraph}\n"
        _, report = scan_titles.scan_text(text)
        self.assertEqual(report["by_category"]["duplicate_chapter_body"], 1)
        self.assertEqual(report["by_category"]["duplicate_paragraph"], 1)

    def test_summary_is_bounded_in_large_books(self):
        text = "".join(f"第{i * 2}章 标题\n这是包含第{i}个不同地点的旅程。\n" for i in range(1, 1002))
        _, report = scan_titles.scan_text(text)
        self.assertEqual(report["chapter_alerts"]["total"], 1000)
        self.assertLessEqual(len(report["chapter_alerts"]["examples"]), 6)


class ChapterEdits(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.book = self.root / "清洗稿.txt"
        self.missing = self.root / "用户补稿.txt"
        self.book.write_bytes("第一章 暮\n他看窗外。\n第三章 雨\n风来了。\n".encode())
        self.missing.write_bytes("第二章 冬夜\n他关上窗户。".encode())

    @staticmethod
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def command(self, action, path, *args, ok=True):
        argv = [action, str(path)]
        if action != "inspect":
            argv.extend(["--source-sha256", self.digest(path)])
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            status = tool.main([*argv, *map(str, args)])
        self.assertEqual(status, 0 if ok else 1, buffer.getvalue())
        return json.loads(buffer.getvalue())

    def insert(self, line=3, *, ok=True):
        return self.command("insert", self.book, "--chapter", self.missing, "--chapter-sha256",
                            self.digest(self.missing), "--before-line", line, ok=ok)

    def round_trip(self, result, original, expected):
        output = Path(result["output"])
        self.assertEqual(output.read_bytes(), expected)
        self.assertEqual(self.book.read_bytes(), original)
        restored = self.command("rollback", output)
        self.assertEqual(Path(restored["output"]).read_bytes(), original)
        self.assertEqual(output.read_bytes(), expected)

    def test_repair_mixed_line_endings_bom_and_reinspect_after_edits(self):
        text = ("\ufeff第一章 暮\r\n他看窗外。\r\n第二章\r\n《冬夜》\r\n他关上窗户。\n"
                "第三章 雨\n风来了。\n第四章 归途　　他朝来路走去。\r\n第五章 终场\r\n灯灭了。")
        self.book.write_bytes(text.encode())
        info = self.command("inspect", self.book)
        self.assertEqual(info["source_sha256"], self.digest(self.book))
        self.assertEqual(info["repair_lines"], [3, 8])
        patched = self.command("repair", self.book)
        expected = text.replace("章\r\n《", "章 《").replace("归途　", "归途\r\n　")
        self.round_trip(patched, text.encode(), expected.encode())
        self.assertEqual(patched["chapter_alerts"]["total"], 0)

    def test_plain_short_sentence_and_unproven_boundaries_stay_unchanged(self):
        for text in (
            "第一章 早\n天亮了。\n第二章\n小心\n他听到了声音。\n第三章 追\n山道寂静。",
            "第一章 早\n天亮了。\n第二章 走他听到了声音。\n第三章 追\n山道寂静。",
            "第二章 走　　他听到了声音。\n第三章 追\n山道寂静。",
        ):
            self.book.write_bytes(text.encode())
            result = self.command("repair", self.book)
            self.assertEqual(result["status"], "unchanged")
            self.assertIsNone(result["output"])
            self.assertEqual(self.book.read_bytes(), text.encode())

    def test_unrecognisable_merged_heading_never_removes_a_chapter_boundary(self):
        raw = "第一章 早\n天亮了。\n第二章\n《是谁？》\n他听到了声音。\n第三章 追\n山道寂静。".encode()
        self.book.write_bytes(raw)
        self.command("repair", self.book, ok=False)
        self.assertEqual(self.book.read_bytes(), raw)
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_inspection_cli_yields_utf8_json(self):
        output = subprocess.check_output([sys.executable, tool.__file__, "inspect", str(self.book)], cwd=self.root)
        self.assertEqual(json.loads(output.decode("utf-8"))["gaps"][0]["before_line"], 3)

    def test_insert_only_user_supplied_text_within_gap_and_restore(self):
        old = self.book.read_bytes()
        supplied = self.missing.read_bytes()
        info = self.command("inspect", self.book)
        self.assertEqual(info["gaps"][0]["before_line"], 3)
        result = self.insert()
        self.round_trip(result, old, old.replace("第三章".encode(), supplied + "\n第三章".encode()))
        self.assertEqual(self.missing.read_bytes(), supplied)
        self.assertEqual(result["chapter_alerts"]["total"], 0)
        self.assertNotEqual(result["output"], self.insert()["output"])

    def test_refuse_to_guess_an_insertion(self):
        for supplied in (
            "第三章 错\n内容。",
            "第二章 空标题",
            "第二章 甲\n甲。\n第三章 乙\n乙。",
            "第二回 甲\n甲。",
            "说明\n第二章 甲\n甲。",
            "没有章号的正文。",
            "第二章 冬夜\n他看窗外。",
        ):
            with self.subTest(supplied=supplied):
                self.missing.write_bytes(supplied.encode())
                self.insert(ok=False)
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_refuse_stale_and_invalid_material(self):
        self.insert(1, ok=False)
        self.command("insert", self.book, "--chapter", self.missing, "--chapter-sha256", "0"*64,
                     "--before-line", 3, ok=False)
        self.command("repair", self.book, "--source-sha256", "0"*64, ok=False)
        self.missing.write_bytes(b"\xff")
        self.command("inspect", self.missing, ok=False)
        self.missing.write_bytes(b"-\x00")
        self.command("inspect", self.missing, ok=False)
        self.missing.rename(self.root / "file.bin")
        self.command("inspect", self.root / "file.bin", ok=False)

    def test_version_or_undo_tampering_stops_without_changing_prior_files(self):
        output = Path(self.insert()["output"])
        raw = output.read_bytes()
        output.write_bytes(raw + b"!")
        self.command("rollback", output, ok=False)
        output.write_bytes(raw)
        receipt = output.parent / tool.RECEIPT
        metadata = json.loads(receipt.read_bytes())
        metadata["undo"][0]["original"] = "擅加文字"
        receipt.write_text(json.dumps(metadata), encoding="utf8")
        self.command("rollback", output, ok=False)
        self.assertEqual(output.read_bytes(), raw)

    def test_repeated_number_elsewhere_and_boundaries_are_not_gaps(self):
        for source in (
            "第一章 风\n甲。\n第二卷 雨\n第三章 夜\n丙。",
            "第一章 风\n甲。\n第二章 雨　　丢失的题目其实在这里。\n第三章 夜\n丙。",
            "第一章 风\n甲。\n第三章 夜\n丙。\n第二章 雨\n乙。",
        ):
            self.book.write_bytes(source.encode())
            self.insert(4 if "丙。\n第二" not in source else 3, ok=False)

    def test_same_gap_in_two_volumes_is_ambiguous_even_with_a_line_number(self):
        self.book.write_bytes((
            "第一卷 春\n第一章 风\n甲。\n第三章 夜\n丙。\n"
            "第二卷 秋\n第一章 雨\n丁。\n第三章 灯\n己。\n"
        ).encode())
        for line in (4, 9):
            self.insert(line, ok=False)

    def test_supplement_and_neighbors_need_body_without_disguised_headings(self):
        for body in ("------------", "乙。\nChapter 3 风停了。", "乙。\n第３章 云", "乙。\n\ufeff第\u200b三章 风"):
            with self.subTest(body=body):
                self.book.write_bytes("第一章 暮\n甲。\n第三章 雨\n丙。".encode())
                self.missing.write_bytes(f"第二章 夜\n{body}".encode())
                self.insert(ok=False)
                self.book.write_bytes(f"第一章 暮\n{body}\n第三章 雨\n丙。".encode())
                self.missing.write_bytes("第二章 夜\n月亮升起。".encode())
                self.insert(2 + len(body.splitlines()), ok=False)
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_interlude_is_not_a_volume_boundary_for_existing_chapter_numbers(self):
        self.book.write_bytes("第一章 暮\n甲。\n第三章 雨\n丙。\n番外\n下雪。\n第二章 冬\n后来。".encode())
        self.insert(ok=False)

    def test_ambiguous_chinese_numbers_cannot_locate_a_gap(self):
        for left, middle, right in (("101", "一百一二", "103"), ("101", "一百二", "103"),
                                    ("一百一", "102", "103"), ("101", "102", "一百三")):
            with self.subTest(left=left, middle=middle, right=right):
                self.book.write_bytes(f"第{left}章 暮\n甲。\n第{right}章 雨\n丙。".encode())
                self.missing.write_bytes(f"第{middle}章 夜\n乙。".encode())
                self.insert(ok=False)

    def test_standard_chinese_chapter_numbers_still_work(self):
        for label, number in (("十二", 12), ("一百零二", 102), ("二百", 200), ("一千零二十", 1020)):
            with self.subTest(label=label):
                self.book.write_bytes(f"第{number-1}章 暮\n甲。\n第{number+1}章 雨\n丙。".encode())
                self.missing.write_bytes(f"第{label}章 夜\n乙。".encode())
                self.assertEqual(self.insert()["status"], "completed")

    def test_insert_between_existing_volumes_keeps_every_other_byte(self):
        old = ("\ufeff第一卷 雾\r\n第一章 初\r\n甲。\r\n第二章 夜\r\n乙。\r\n"
               "第二卷 风\r\n第一章 晨\r\n丙。\r\n第三章 起身\r\n丁。").encode()
        self.book.write_bytes(old)
        self.missing.write_bytes("\ufeff第二章 风声\n山雨落了。\n".encode())
        result = self.insert(9)
        self.round_trip(result, old, old.replace("第三章".encode(), "第二章 风声\n山雨落了。\n第三章".encode()))

    def test_duplicate_rollbacks_and_internal_workspaces_are_rejected(self):
        self.command("rollback", self.book, ok=False)
        workspace = self.root / "private.cleanwork"
        workspace.mkdir()
        self.book = self.book.rename(workspace / "clean.txt")
        self.insert(ok=False)
        self.assertEqual(list(workspace.iterdir()), [self.book])

    def test_refuse_overlapping_or_content_removing_edits(self):
        with self.assertRaises(ValueError):
            tool.apply("旧稿", [(0, 1, "新")])
        with self.assertRaises(ValueError):
            tool.apply("　　旧稿", [(0, 2, " "), (1, 2, " ")])

    def test_restore_metadata_cannot_be_used_to_synthesize_content(self):
        output = Path(self.insert()["output"])
        receipt = output.parent / tool.RECEIPT
        metadata = json.loads(receipt.read_bytes())
        metadata["source_sha256"] = "0" * 64
        receipt.write_text(json.dumps(metadata), encoding="utf8")
        self.command("rollback", output, ok=False)

    def test_insert_refuses_disguised_chapters_partial_duplicates_and_wrong_numbers(self):
        text = "远处的树影越来越暗，街角只剩一盏灯，最后的行人匆匆转身离去了。"
        self.book.write_bytes(f"第一章 风\n甲。\n{text}\n第三章 云\n乙。\n".encode())
        for supplied in (
            "第二章 夜\n乙。\n第三章 接下来还有一章躲在这里。",
            "第一二章 夜\n后面的文字。",
            f"第二章 夜\n{text}",
        ):
            with self.subTest(supplied=supplied):
                self.missing.write_bytes(supplied.encode())
                self.insert(4, ok=False)
