from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_workflow_v2 import ROOT, call, empty_discovery, submit


def check_receipt(case: unittest.TestCase, receipt: dict, formats: set[str]) -> None:
    directory = Path(receipt["delivery_dir"])
    case.assertTrue(directory.is_absolute() and directory.is_dir())
    for key, parent in (("review", directory), ("start_here", directory.parent)):
        path = Path(receipt[key])
        case.assertTrue(path.is_file() and path.is_absolute())
        case.assertEqual(path.resolve().parent, parent.resolve())
    case.assertEqual(set(receipt["outputs"]), formats)
    case.assertEqual(set(receipt["formats"]), formats)
    if formats:
        case.assertIn(receipt["primary_output"], receipt["outputs"].values())
        case.assertTrue(receipt["source_v0_unchanged"])
    else:
        case.assertIsNone(receipt["primary_output"])
    outputs = [Path(name) for name in receipt["outputs"].values()]
    case.assertEqual({path.resolve() for path in outputs}, set(directory.glob("02_*")))
    for path in outputs:
        case.assertTrue(path.is_file() and path.is_absolute())
        case.assertEqual(path.resolve().parent, directory.resolve())


class ReadmeOnboardingV2Tests(unittest.TestCase):
    def test_prepare_discover_and_resume_the_same_real_txt_delivery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cml-onboard-") as directory:
            root = Path(directory)
            job = root / "小说任务 & 试读"
            args = ("--job-root", job)
            ready = call(root, "init", *args)
            self.assertEqual(ready["next_action"], "place_input")
            self.assertEqual(call(root, "inputs", *args)["inputs"], [])
            raw_promo = "请访问 https://reader.example.org/updates 获取后续。"
            rhyme = "春潮接暮色，疏灯照小舟。"
            raw = (
                "第一章 渡口\n" + rhyme + "\n"
                + "她记起师父教的句子，站在岸边又唱了一遍。\n" + rhyme + "\n"
                + raw_promo + "\n"
                + ("她在石桥边的旧箱里找到了冬天遗失的钥匙。\n" * 42)
            )
            source = Path(ready["input_dir"]) / "渡口 & 夜航 (校样).TXT"
            source.write_bytes(raw.encode("utf-8"))
            self.assertEqual(ready, call(root, "init", *args))
            self.assertEqual(list(Path(ready["workspace_root"]).iterdir()), [])
            self.assertEqual(list(Path(ready["result_dir"]).iterdir()), [])
            nested = Path(ready["input_dir"]) / "备份.txt"
            nested.mkdir()
            (nested / "内页.txt").write_bytes(b"ineligible")
            inputs = call(root, "inputs", *args)
            self.assertEqual(inputs["next_action"], "start")
            self.assertEqual(inputs["inputs"], [{"name": source.name, "path": str(source)}])
            second = Path(ready["input_dir"]) / "另一本.txt"
            second.write_bytes(b"unselected")
            self.assertEqual(call(root, "inputs", *args)["next_action"], "choose_input")

            started = call(root, "start", "--source", source)
            self.assertEqual(call(root, "resume", "--workspace", started["workspace"]), started)
            current = empty_discovery(root, started)
            while current["kind"] == "task":
                self.assertEqual(current["task"]["type"], "review")
                items = []
                for candidate in current["task"]["items"]:
                    row = {"id": candidate["id"], "occurrences": [value["id"] for value in candidate["occurrences"]]}
                    if candidate["decision_required"]:
                        ad = all(value["text"] == raw_promo for value in candidate["occurrences"])
                        row.update(verdict="delete" if ad else "keep", confidence=0.99, reason="匿名新手链路固定判断")
                        if not ad:
                            row["basis_type"] = "narrative_context"
                    items.append(row)
                current = submit(root, current, {"action": "review", "items": items})
            self.assertEqual(current["kind"], "terminal")
            receipt = current["receipt"]
            check_receipt(self, receipt, {"txt"})
            self.assertEqual(Path(receipt["primary_output"]).read_bytes(), raw.replace(raw_promo + "\n", "").encode("utf-8"))
            self.assertEqual(source.read_bytes(), (Path(started["workspace"]) / "versions/v0_original.txt").read_bytes())
            self.assertEqual(second.read_bytes(), b"unselected")
            self.assertEqual(call(root, "resume", "--workspace", started["workspace"])["receipt"], receipt)

    def test_inputs_leave_external_link_target_unread(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cml-input-link-") as directory:
            root = Path(directory)
            job = root / "书房"
            ready = call(root, "init", "--job-root", job)
            outside = root / "外部"
            outside.mkdir()
            (outside / "不读取.txt").write_bytes(b"outside")
            link = Path(ready["input_dir"]) / "别名.txt"
            if os.name == "nt":
                result = subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                                        check=False, capture_output=True)
                self.assertEqual(result.returncode, 0)
            else:
                link.symlink_to(outside / "不读取.txt")
            status = call(root, "inputs", "--job-root", job)
            self.assertEqual(status["next_action"], "place_input")
            self.assertEqual(status["inputs"], [])
            self.assertEqual(list(Path(ready["workspace_root"]).iterdir()), [])

    def test_first_prompt_is_ready_and_all_local_readme_references_resolve(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        code = re.search(r"^```text\n(.*?)\n```", readme, re.M | re.S)
        self.assertIsNotNone(code)
        prompt = code[1]
        for phrase in ("https://github.com/yukino1338/cml-novel-purifier.git", "放好了", "workflow.py init",
                       "workflow.py inputs", "开始页", "复核请求", "绝对路径"):
            self.assertIn(phrase, prompt)
        self.assertNotIn("<", prompt)
        images = set(re.findall(r"docs/images/[\w-]+\.webp", readme))
        self.assertEqual(images, {
            "docs/images/hero.webp", "docs/images/review-desktop.webp",
            "docs/images/review-mobile.webp", "docs/images/workflow.webp",
        })
        self.assertIn("actions/workflows/ci.yml/badge.svg?branch=main", readme)
        self.assertIn("releases/latest", readme)
        for url in re.findall(r"\[[^]]+\]\(([^)]+)\)", readme) + sorted(images):
            if ":" not in url and not url.startswith("#"):
                self.assertTrue((ROOT / url).is_file(), url)
