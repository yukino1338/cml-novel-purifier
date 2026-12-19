from __future__ import annotations

import json
import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests.test_delete_authority_v2 import AD
import workflow

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "scripts/workflow.py"


def call(root: Path, *arguments: str | Path, exit_code: int = 0) -> dict:
    process = subprocess.run(
        [sys.executable, str(WORKFLOW), *(str(argument) for argument in arguments)], cwd=root,
        capture_output=True, check=False, encoding="utf-8",
    )
    if process.returncode != exit_code:
        raise AssertionError(f"expected exit {exit_code}, got {process.returncode}: {process.stdout} {process.stderr}")
    if process.stderr:
        raise AssertionError(process.stderr)
    return json.loads(process.stdout)


def submit(root: Path, response: dict, args: dict, *, exit_code: int = 0) -> dict:
    reply = root / "回复.json"
    reply.write_text(
        json.dumps({"schema": "cml.reply.v2", "token": response["task"]["token"], **args}, ensure_ascii=False),
        encoding="utf-8",
    )
    return call(root, "submit", "--workspace", response["workspace"], "--input", reply, exit_code=exit_code)


def decide(root: Path, response: dict, verdict: str, *, exit_code: int = 0) -> dict:
    return submit(root, response, {
        "action": "review",
        "items": [
            {"id": item["id"], "occurrences": [occurrence["id"] for occurrence in item["occurrences"]],
             **({"verdict": verdict, "confidence": 0.99, "reason": "合成样本固定答案"}
                if item["decision_required"] else {})}
            for item in response["task"]["items"]
        ],
    }, exit_code=exit_code)


def empty_discovery(root: Path, started: dict) -> dict:
    discovery = submit(root, started, {"action": "profile", "references": [], "profile": {}})
    if discovery["task"]["type"] != "discover":
        raise AssertionError(discovery)
    return submit(root, discovery, {"action": "discover", "items": []})


class WorkflowV2Tests(unittest.TestCase):
    def test_review_response_batch_preserves_immutable_alias_protection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "归档.txt"
            source.write_text("第一章 舟影\n纸灯一盏。\n", encoding="utf-8")
            workspace = workflow.preprocess.run(source, encoding="utf-8")
            entries = [{"page_number": number} for number in (1, 2, 17)]
            checked = workflow._review_response_paths(workspace, entries)
            before = {entry["page_number"]: workflow._page_file(workspace, entry["page_number"], write=True)
                      for entry in entries}
            self.assertEqual(checked, before)
            version = workspace / "versions/v0_original.txt"
            checked[17].parent.mkdir(parents=True)
            os.link(version, checked[17])
            with self.assertRaisesRegex(ValueError, "protected input"):
                workflow._review_response_paths(workspace, entries)
            self.assertEqual(version.read_bytes(), source.read_bytes())

    def test_current_context_and_retried_host_reply_cannot_move_to_another_task(self) -> None:
        def invoke(*args: str | Path, code: int = 0) -> dict:
            buffer = io.BytesIO()
            with (
                mock.patch.object(sys, "argv", [str(WORKFLOW), *(str(arg) for arg in args)]),
                mock.patch.object(sys, "stdout", io.TextIOWrapper(buffer, encoding="utf-8")),
            ):
                self.assertEqual(workflow.main(), code)
                return json.loads(buffer.getvalue())

        with tempfile.TemporaryDirectory(prefix="cml-task-retry-") as directory:
            root = Path(directory)
            ready = invoke("init", "--job-root", root / "任务")
            self.assertEqual(invoke("inputs", "--job-root", ready["job_root"])["next_action"], "place_input")
            invoke("start", "--source", "relative.txt", code=1)
            source = Path(ready["input_dir"]) / "匿名.txt"
            text = f"第一章 舟影\n{AD}\n" + "纸灯贴着江面浮动，岸上的人静静听风。\n" * 200
            source.write_bytes(text.encode("utf-8"))
            started = invoke("start", "--source", source)
            workspace = started["workspace"]
            status = invoke("status", "--workspace", workspace)
            self.assertEqual(status["task"], started["task"])
            self.assertEqual(invoke("resume", "--workspace", workspace), started)
            attachment = root / "reply.json"

            def send(task: dict, action: str, *, code: int = 0, **fields) -> dict:
                attachment.write_text(json.dumps({
                    "schema": workflow.REPLY_SCHEMA, "token": task["task"]["token"], "action": action, **fields,
                }), encoding="utf-8")
                return invoke("submit", "--workspace", workspace, "--input", attachment, code=code)

            bad = send(started, "profile", references=["outside-page"], profile={}, code=1)
            self.assertEqual(bad["reason"], "invalid_profile_references")
            discover = send(started, "profile", references=[], profile={})
            self.assertEqual(send(started, "profile", references=[], profile={}), discover)
            self.assertEqual(
                send(started, "profile", references=["not-a-retry"], profile={}, code=1)["reason"],
                "task_already_has_different_response",
            )
            review = send(discover, "discover", items=[])
            match = next(item for item in review["task"]["items"] if item["occurrences"][0]["text"] == AD)
            context = ("context", "--workspace", workspace, "--task", review["task"]["token"])
            candidate = match["id"]
            related = invoke(*context, "--id", candidate, "--level", "related")
            self.assertEqual(related["task"]["items"][0]["text"], AD)
            chapter = invoke(*context, "--id", candidate + "/1", "--level", "chapter")
            self.assertIn("第一章 舟影", chapter["task"]["items"][0]["text"])
            self.assertGreater(chapter["task"]["next_cursor"], 0)
            invalid = invoke(*context, "--id", candidate + "/0", "--level", "paragraph", code=1)
            self.assertEqual(invalid["reason"], "invalid_context_occurrence")
            base = [
                {"id": item["id"], "occurrences": [entry["id"] for entry in item["occurrences"]],
                 "verdict": "keep", "reason": "签收页的合成判断。", "confidence": 0.99}
                for item in review["task"]["items"]
            ]
            self.assertEqual(send(review, "review", items=[], code=1)["reason"], "review_page_candidate_coverage")
            self.assertEqual(send(review, "split", id="AD-0000", groups=[], code=1)["reason"], "split_candidate_not_in_task")
            for change, error in (
                ({"occurrences": ["000"]}, "review_page_occurrence_coverage"),
                ({"verdict": "skip"}, "invalid_verdict"),
                ({"confidence": True}, "invalid_confidence"),
                ({"scope": "only_segment"}, "non_delete_has_splice_selection"),
                ({"basis_type": "unbound"}, "invalid_keep_basis"),
                ({"verdict": "uncertain", "owner": "system"}, "invalid_review_owner"),
                ({"owner": "user"}, "only_uncertain_has_review_owner"),
            ):
                with self.subTest(error=error):
                    altered = [{**row, **change} if row["id"] == candidate else row for row in base]
                    rejected = send(review, "review", items=altered, code=1)
                    self.assertEqual(rejected["reason"], error)
            self.assertEqual(invoke("resume", "--workspace", workspace), review)
            self.assertFalse((Path(workspace) / workflow.V2).exists())

    def test_real_subprocess_reads_empty_page_and_republishes_exclusive_formats(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ready = call(root, "init", "--job-root", root / "小说 (试读)")
            self.assertEqual(ready["kind"], "ready")
            source = Path(ready["input_dir"]) / "渡口 (合成).txt"
            text = "第一章 归来\n她走过长街，望见岸边熄灭的灯。\n"
            source.write_text(text, encoding="utf-8", newline="\n")
            raw = source.read_bytes()
            first = call(root, "start", "--source", source, "--format", "epub")
            self.assertEqual(first["task"]["type"], "profile")
            page = empty_discovery(root, first)
            self.assertEqual(page["task"]["items"], [])
            receipt = decide(root, page, "keep")["receipt"]
            self.assertEqual(list(receipt["outputs"]), ["epub"])
            epub = Path(receipt["primary_output"])
            with zipfile.ZipFile(epub) as packaged:
                self.assertEqual(packaged.read("mimetype"), b"application/epub+zip")
            self.assertTrue(Path(receipt["start_here"]).is_file())
            self.assertEqual(call(root, "resume", "--workspace", first["workspace"])["receipt"], receipt)
            self.assertEqual(call(root, "status", "--workspace", first["workspace"])["receipt"], receipt)

            markdown = call(root, "start", "--source", source, "--format", "markdown")
            self.assertEqual(list(markdown["receipt"]["outputs"]), ["markdown"])
            self.assertIn("她走过长街", Path(markdown["receipt"]["primary_output"]).read_text(encoding="utf-8"))
            self.assertTrue(epub.is_file())
            self.assertEqual(source.read_bytes(), raw)
            self.assertEqual((Path(first["workspace"]) / "versions/v0_original.txt").read_bytes(), raw)

    def test_missing_committed_page_cannot_create_a_new_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "试读.txt"
            text = f"第一章 渡口\n{AD}\n" + "江面的灯还亮着，船影慢慢掠过石桥。" * 70 + "\n"
            source.write_text(text, encoding="utf-8", newline="\n")
            started = call(root, "start", "--source", source)
            page = empty_discovery(root, started)
            complete = decide(root, page, "delete")["receipt"]
            self.assertNotIn(AD, Path(complete["primary_output"]).read_text(encoding="utf-8"))
            workspace = Path(started["workspace"])
            response_path = workspace / "decisions/ads_agent_reviews/pages/page_0001.jsonl"
            response_path.unlink()
            waiting = call(root, "resume", "--workspace", workspace)
            self.assertEqual(waiting["task"]["type"], "review")
            self.assertTrue(Path(complete["primary_output"]).is_file())
            result = call(root, "submit", "--workspace", workspace, "--input", source, exit_code=1)
            self.assertEqual(result["kind"], "error")

    def test_reports_only_and_argparse_have_distinct_terminal_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "只检查.txt"
            source.write_text("第一章 风\n她深吸一口气，收起手记。\n", encoding="utf-8")
            result = call(root, "start", "--source", source, "--report", "titles", "--report-only", exit_code=2)
            self.assertEqual(result["receipt"]["status"], "report_only")
            self.assertEqual(result["receipt"]["outputs"], {})
            self.assertEqual(call(root, "start", "--source", Path("relative.txt"), exit_code=1)["kind"], "error")
