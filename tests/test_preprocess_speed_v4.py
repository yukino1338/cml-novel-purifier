from __future__ import annotations

import sys
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import preprocess  # noqa: E402


class PreprocessSpeedTests(unittest.TestCase):
    def test_repetition_does_not_repeat_unicode_classification(self) -> None:
        text = "甲乙，丁。\n" * 256
        with mock.patch.object(preprocess, "unicodedata", wraps=unicodedata) as db:
            score, metrics = preprocess.text_quality(text)
        self.assertEqual(score, 100.0)
        self.assertEqual(metrics["cjk_char_count"], 3 * 256)
        self.assertLessEqual(db.category.call_count, len(set(text)))

    def test_weighted_quality_preserves_scores_and_nonoverlapping_markers(self) -> None:
        text = (
            "甲" * 256 + "Ａ１！？§\xad\uFE10\U0010ffff\ud800\ue000\U000f0000"
            "\U0010fffd\U00020000ぁㄅㆠ烫烫烫烫烫烫烫鈥銆锟斤拷\t\r\n\u200d"
        )
        score, metrics = preprocess.text_quality(text)
        self.assertEqual(score, 80.764)
        self.assertEqual(metrics["non_whitespace_char_count"], 285)
        self.assertEqual(metrics["text_char_count"], 274)
        self.assertEqual(metrics["invalid_unicode_count"], 2)
        self.assertEqual(metrics["private_use_char_count"], 3)
        self.assertEqual(metrics["punctuation_count"], 4)
        self.assertEqual(metrics["abnormal_punctuation_count"], 3)
        self.assertEqual(metrics["unexpected_script_count"], 3)
        self.assertEqual(metrics["mojibake_marker_count"], 5)
        self.assertEqual(metrics["cjk_char_count"], 269)

    def test_newlines_are_normalized_before_zero_width_removal(self) -> None:
        text = (
            "\u200b甲\r\u2060\n乙\r\n丙\u2029丁\ufeff\u200d戊\u2028\u200c"
            "\U000f0000\U0010fffd\ue123\ufeff\n\u200b"
        )
        result, metrics = preprocess.normalize_text(text)
        self.assertEqual(result, "甲\n\n乙\n丙\n丁戊\n\U000f0000\U0010fffd\ue123\n")
        self.assertEqual(metrics["zero_width_removed"], 7)
        self.assertEqual(metrics["private_use_char_count"], 3)
        self.assertFalse(metrics["source_had_final_line_terminator"])
        self.assertTrue(metrics["output_has_final_lf"])
        self.assertEqual(metrics["line_count"], 7)

    def test_controls_and_replacement_keep_blocking_priority(self) -> None:
        for value, reason in (
            ("\x00\x7f\x9f", "disallowed_control_character"),
            ("\x00\x7f\x9f\ufffd", "replacement_character"),
        ):
            text = "段落\t\n\r" * 8 + value * 3
            self.assertEqual(preprocess.text_quality(text)[1]["control_char_count"], 9)
            with self.assertRaisesRegex(ValueError, reason):
                preprocess.normalize_text(text)
            for fmt in ("utf-8", "utf-8-sig", "utf-16"):
                decoded, report = preprocess.detect_and_decode(text.encode(fmt))
                self.assertIsNone(decoded)
                self.assertEqual(report["blocked_reason"], reason)
