from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from tests.review_demo_v2 import MIXED, build, reply, workflow
from tests.test_build_review_html_f6 import workspace_item
from tests.test_review_browser_f6 import browser_executable, sync_playwright
import build_review_html as review


VIEWPORTS = ((1440, 1000), (1024, 900), (768, 900), (720, 500), (390, 844), (375, 812), (320, 640))


@unittest.skipUnless(sync_playwright is not None, "Playwright is not installed")
class ReviewExperienceV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = tempfile.TemporaryDirectory(prefix="cml-review-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        executable = browser_executable(cls.playwright)
        if executable is None:
            if os.environ.get("CML_REQUIRE_BROWSER_TESTS") == "1":
                raise RuntimeError("Chromium is required by this gate")
            raise unittest.SkipTest("No Chromium executable was found")
        cls.browser = cls.playwright.chromium.launch(executable_path=executable)
        cls.addClassCleanup(cls.browser.close)
        cls.review_source, cls.waiting = build(cls.root / "review", "needs_review")
        cls.complete_source, cls.complete = build(cls.root / "complete", "completed")

    def open(self, path: Path, size: tuple[int, int]):
        width, height = size
        context = self.browser.new_context(
            offline=True, accept_downloads=True, viewport={"width": width, "height": height},
            is_mobile=width < 500, has_touch=width < 500,
        )
        self.addCleanup(context.close)
        page = context.new_page()
        page.route("http*://**", lambda route: self.fail(f"unexpected network request {route.request.url}"))
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: self.fail(str(error)))
        page.goto(path.as_uri())
        return page

    def test_desktop_and_mobile_have_readable_proof_and_no_horizontal_overflow(self) -> None:
        path = Path(self.waiting["receipt"]["review"])
        for size in VIEWPORTS:
            with self.subTest(viewport=size):
                page = self.open(path, size)
                self.assertEqual(page.locator(".workspace-hero h1").inner_text(), "有 3 处需要你确认")
                self.assertTrue(page.locator(".review-original mark").first.is_visible())
                self.assertTrue(page.locator("label.choice-delete").is_visible())
                self.assertEqual(
                    page.evaluate("document.documentElement.scrollWidth"),
                    page.evaluate("document.documentElement.clientWidth"),
                )
                self.assertFalse(page.locator(".reading-cta").count())
                if size[0] < 500:
                    choice = page.locator("label.choice-delete").bounding_box()
                    if size[0] >= 375:
                        self.assertLessEqual(choice["y"] + choice["height"], size[1])
                    else:
                        page.locator("label.choice-delete").scroll_into_view_if_needed()
                        page.locator("label.choice-delete").click(trial=True)
                    trigger = page.locator("[data-review-directory]")
                    trigger.click()
                    self.assertTrue(page.get_by_role("dialog", name="复核目录").is_visible())
                    page.keyboard.press("Escape")
                    self.assertEqual(trigger.get_attribute("aria-expanded"), "false")
                    self.assertTrue(trigger.evaluate("e => document.activeElement === e"))
                page.close()

    def test_desktop_keeps_the_review_and_the_return_action_in_reach(self) -> None:
        page = self.open(Path(self.waiting["receipt"]["review"]), (1366, 768))
        self.assertFalse(page.locator(".pager").is_visible(), "one page needs no pagination")
        self.assertEqual(len(set(page.locator(".queue-open b").all_inner_texts())), 3)
        self.assertFalse(page.locator("[data-review-check]").first.is_visible())
        progress = page.locator("[data-review-progress]")
        self.assertIn("0 / 3", progress.inner_text())
        self.assertFalse(page.locator("[data-review-download]").is_enabled())
        page.locator("label.choice-keep").click()
        self.assertIn("1 / 3", progress.inner_text())
        page.locator("[data-review-undo-global]").click()
        self.assertIn("0 / 3", progress.inner_text())
        self.assertIn("船票", page.locator("[data-proof-before]").inner_text())
        for _ in range(3):
            page.locator("label.choice-keep").click()
        self.assertIn("3 / 3", progress.inner_text())
        download = page.locator("[data-review-download]")
        self.assertTrue(download.is_enabled())
        self.assertTrue(download.evaluate("e => e.getBoundingClientRect().bottom <= innerHeight"))
        page.reload()
        self.assertIn("3 / 3", progress.inner_text())

    def test_switch_back_from_all_records_and_undo_across_pages(self) -> None:
        item = workspace_item("一册", "needs-review")
        item["terminal"] = "needs_review"
        item["review_summary"] = {"review_candidate_count": 26, "human_occurrences": 26}
        item["modules"]["ads"]["review_items"] = [
            {"candidate_id": f"AD-{i:04d}", "candidate_fingerprint": f"{i + 1:064x}",
             "owner": "user", "formal_decision": "uncertain", "original": f"第 {i} 项",
             "display_title": "待判断", "occurrence_count": 1}
            for i in range(26)
        ]
        path = self.root / "undo.html"
        path.write_text(review.render_html({"workspaces": [item]}, "一册"), encoding="utf-8")
        page = self.open(path, (1280, 800))
        page.locator("[data-review-open-all]").click()
        page.locator("[data-review-open-all]").click()
        self.assertEqual(page.locator("[data-review-scope]").input_value(), "review")
        page.locator("[data-review-open='AD-0024']").click()
        page.keyboard.press("ArrowDown")
        self.assertEqual(page.locator(".pager span").inner_text(), "2 / 2")
        self.assertIn("第 25 项", page.locator("[data-proof-before]").inner_text())
        page.keyboard.press("ArrowUp")
        self.assertEqual(page.locator(".pager span").inner_text(), "1 / 2")
        self.assertTrue(page.locator("[data-review-active-heading]").evaluate("e => document.activeElement === e"))
        self.assertEqual(page.locator("[data-review-progress]").inner_text(), "0 / 26")
        page.locator("label.choice-keep").click()
        self.assertEqual(page.locator(".pager span").inner_text(), "2 / 2")
        page.locator("[data-review-undo-global]").click()
        self.assertEqual(page.locator(".pager span").inner_text(), "1 / 2")
        self.assertIn("第 24 项", page.locator("[data-proof-before]").inner_text())

    def repeated_proof(self, name: str, original: str, *, kept: bool = False) -> Path:
        source = ""
        anchors = []
        for index in range(1, 5):
            source += f"第{index}章\n第{index}次开船之前，船夫收拾好了岸边的竹竿。\n"
            start = len(source)
            source += original + f"\n灯笼熄了，渡船驶向第{index}座码头。\n"
            anchors.append({
                "anchor_id": f"AN-{index}", "chapter": {"index": index, "title": f"第{index}章"},
                "offset": start, "end": start + len(original), "line": 4 * index - 1,
                "original": original, "prefix": source[start - 10:start], "suffix": source[start + len(original):][:10],
            })
        candidate = {
            "candidate_id": "AD-1", "candidate_fingerprint": "a" * 64, "sample": original,
            "anchors": anchors, "occurrence_count": len(anchors), "anchors_truncated": False,
        }
        plan = review.ad_decision_policy.build_edit_plan(candidate)
        if plan:
            candidate["edit_plan"] = plan
        verdict = {"verdict": "keep"} if kept else {"verdict": "uncertain", "review_owner": "user"}
        row = review.review_candidate(self.root, "ads", candidate, None, verdict, None, source_text=source)
        item = workspace_item("一册", "needs-review")
        item["terminal"] = "completed" if kept else "needs_review"
        item["modules"]["ads"]["review_items"] = [row]
        item["review_summary"] = review.annotate_review_items(item["modules"], {}, [])
        path = self.root / name
        path.write_text(review.render_html({"workspaces": [item]}, "一册"), encoding="utf-8")
        return path

    def test_long_mixed_proof_centers_exact_mark_and_keeps_all_four_locations_readable(self) -> None:
        ad = "请访问https://reader.example.com获取更新；"
        original = "潮起潮落，" * 100 + "他停步；" + ad + "她回头。" + "雨疏风骤，" * 100 + "门关上了。"
        path = self.repeated_proof("long.html", original)
        for size in ((1366, 768), (1440, 960), (1024, 768), (390, 844)):
            with self.subTest(size=size):
                page = self.open(path, size)
                page.evaluate("document.documentElement.style.fontSize='24px'")
                proof = page.locator("[data-proof-before]")
                mark = proof.locator("mark")
                self.assertEqual(mark.inner_text(), ad)
                self.assertTrue(mark.evaluate("""e => {
                    const r = e.getBoundingClientRect(), p = e.parentElement.getBoundingClientRect();
                    return r.top >= p.top && r.bottom <= Math.min(p.bottom, innerHeight);
                }"""), "the mark must be visible without scrolling or expanding")
                self.assertGreaterEqual(proof.evaluate("e => parseFloat(getComputedStyle(e).fontSize)"), 24)
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), size[0])
                self.assertIn("他停步；" + ad + "她回头。", proof.inner_text())
                page.locator("[data-review-text-toggle]").click()
                self.assertIn(original, proof.inner_text())
                page.locator(".mixed-panel summary").click()
                last = page.locator("[data-proof-occurrence]").last
                self.assertIn("第4次开船之前", last.inner_text())
                self.assertIn("驶向第4座码头", last.inner_text())
                self.assertIn(original, last.inner_text())
                self.assertEqual(last.locator("mark").inner_text(), ad)
                page.locator("[data-proof-mode='after']").click()
                self.assertIn("他停步；她回头。", last.inner_text())
                self.assertNotIn(ad, last.inner_text())
                page.close()

    def test_all_whole_line_locations_are_visible_and_keep_requests_have_no_private_context(self) -> None:
        ad = "站外更新提示：请访问 https://reader.example.org/update 获取后续内容。"
        page = self.open(self.repeated_proof("whole.html", ad), (1366, 768))
        self.assertEqual(page.locator("[data-proof-occurrence]").count(), 3)
        page.locator(".mixed-panel summary").click()
        for number, proof in enumerate(page.locator("[data-proof-occurrence]").all(), 2):
            self.assertIn(f"第{number}次开船之前", proof.inner_text())
            self.assertIn(f"驶向第{number}座码头", proof.inner_text())
            self.assertEqual(proof.locator("mark").inner_text(), ad)
        page.locator("label.choice-keep").click()
        with page.expect_download() as pending:
            page.locator("[data-review-download]").click()
        saved = pending.value.path().read_text(encoding="utf-8")
        self.assertEqual(len(json.loads(saved)["requests"]), 1)
        self.assertNotIn(ad, saved)
        self.assertNotIn("开船", saved)

    def test_long_whole_lines_have_no_silent_cut_or_authority_with_missing_content(self) -> None:
        for n in (600, 5000):
            ad = "请访问 https://reader.example.org/" + "x" * n + " 获取更新。"
            page = self.open(self.repeated_proof(f"whole-{n}.html", ad), (1366, 768))
            if n == 600:
                self.assertEqual(page.locator("[data-proof-before] mark").text_content(), ad)
                self.assertTrue(page.locator("[data-review-choice='delete']").is_enabled())
            else:
                self.assertTrue(page.locator("[data-review-choice='delete']").is_disabled())
                self.assertIn("摘录", page.locator(".review-current").inner_text())

    def test_retained_mixed_line_is_not_advertised_as_a_deletion(self) -> None:
        page = self.open(self.repeated_proof("kept.html", MIXED, kept=True), (1366, 768))
        page.locator("[data-all-records]").click()
        self.assertIn(MIXED, page.locator("[data-proof-before]").inner_text())
        self.assertEqual(page.locator("[data-proof-mode='after']").count(), 0)
        self.assertEqual(page.locator(".proof-sheet mark").count(), 0)

    def test_deferrals_missing_notes_and_export_changes_are_not_counted_as_submissions(self) -> None:
        page = self.open(Path(self.waiting["receipt"]["review"]), (1366, 768))
        summary = page.locator(".review-summary")
        page.locator("label.choice-uncertain").click()
        self.assertIn("缺备注 1", summary.inner_text())
        self.assertIn("未选 2", summary.inner_text())
        self.assertNotIn("已准备 1", summary.inner_text())
        self.assertTrue(page.locator("[data-review-download]").is_disabled())
        page.locator("[data-review-note]").fill("缺少后文中纸条的来历。")
        self.assertIn("暂缓 1", summary.inner_text())
        self.assertIn("未选 2", summary.inner_text())
        with page.expect_download():
            page.locator("[data-review-download]").click()
        status = page.locator("[data-review-copy-status]")
        self.assertIn("完整路径", status.inner_text())
        self.assertIn("尚未提交", status.inner_text())
        page.locator("[data-review-note]").fill("改为查看纸条原话。")
        self.assertIn("重新", status.inner_text())
        self.assertNotIn("已发起下载", status.inner_text())

    def test_completed_primary_link_opens_actual_reading_file(self) -> None:
        receipt = self.complete["receipt"]
        page = self.open(Path(receipt["review"]), (1440, 960))
        self.assertTrue(page.get_by_role("link", name="打开清洗稿").is_visible())
        self.assertFalse(page.locator(".review-current").is_visible())
        excerpt = page.locator(".change-proof section").last.locator("p").text_content()
        self.assertIn(excerpt, Path(receipt["primary_output"]).read_text(encoding="utf-8"))
        self.assertTrue(excerpt.endswith("。"))
        self.assertNotIn("reader.example.org", excerpt)
        self.assertIn("reader.example.org", page.locator(".change-proof mark").inner_text())
        page.get_by_role("link", name="打开清洗稿").click()
        self.assertEqual(page.url, Path(receipt["primary_output"]).as_uri())
        self.assertIn("江风一紧", page.locator("body").inner_text())
        start = self.open(Path(receipt["start_here"]), (390, 844))
        start.get_by_role("link", name="打开清洗稿").click()
        self.assertEqual(start.url, Path(receipt["primary_output"]).as_uri())

    def test_300_records_default_to_three_real_exceptions(self) -> None:
        item = workspace_item("测试书", "needs-review")
        item["terminal"] = "needs_review"
        item["review_summary"] = {"review_candidate_count": 3, "human_occurrences": 3}
        item["modules"]["ads"]["review_items"] = [
            {"candidate_id": f"AD-{index:04d}", "candidate_fingerprint": f"{index + 1:064x}",
             "owner": "user" if index in {0, 152, 299} else "resolved",
             "formal_decision": "uncertain" if index in {0, 152, 299} else "keep",
             "original": f"第 {index} 项的原文", "display_title": f"纸条记录 {index}", "occurrence_count": 1}
            for index in range(300)
        ]
        path = self.root / "three-exceptions.html"
        path.write_text(review.render_html({"workspaces": [item]}, "测试书"), encoding="utf-8")
        page = self.open(path, (1440, 960))
        self.assertEqual(page.locator("[data-queue-candidate]").count(), 3)
        self.assertIn("第 0 项", page.locator(".review-original").inner_text())
        page.get_by_role("button", name="查看全部记录 · 300").click()
        self.assertIn("300 / 300", page.locator("[data-review-count]").inner_text())
        self.assertEqual(page.locator("[data-queue-candidate]").count(), 25)
        self.assertFalse(page.locator("[data-review-batch='delete']").is_enabled())

    def test_downloaded_request_rechecks_current_authority_and_reaches_completion(self) -> None:
        case = self.root / "roundtrip"
        source, waiting = build(case, "needs_review")
        original_source = source.read_bytes()
        workspace = Path(waiting["workspace"])
        page = self.open(Path(waiting["receipt"]["review"]), (1440, 960))
        self.assertEqual(page.locator("label.choice-delete").inner_text(), "仅删高亮")
        self.assertIn("复制复核请求", page.locator(".workspace-hero").inner_text())
        copy = page.get_by_role("button", name="复制复核请求", exact=True)
        self.assertTrue(copy.is_disabled())
        self.assertIn(MIXED.split("提示：")[0], page.locator("[data-proof-before]").inner_text())
        page.get_by_role("button", name="查看处理后").click()
        self.assertTrue(page.locator("[data-proof-after]").is_visible())
        self.assertNotIn("reader.example.org", page.locator("[data-proof-after]").inner_text())
        for _ in range(3):
            page.locator("label.choice-delete").click()
        self.assertTrue(copy.evaluate("e => document.activeElement === e"))
        page.evaluate("""Object.defineProperty(navigator, 'clipboard', {
            value: {writeText: async content => {window.copied = content;}},
        })""")
        copy.click()
        self.assertIn("粘贴到原对话", page.locator("[data-review-copy-status]").inner_text())
        destination = case / "复核附件.json"
        with page.expect_download() as pending:
            page.get_by_role("button", name="下载复核请求").click()
        pending.value.save_as(destination)
        exported = json.loads(destination.read_bytes())
        self.assertEqual(exported, json.loads(page.evaluate("window.copied")))
        self.assertEqual(exported["schema"], "cml.review-request.v2")
        self.assertEqual(len(exported["requests"]), 3)
        self.assertEqual(list(row.get("splice_strategy") for row in exported["requests"]).count("exact_segment"), 1)
        self.assertNotIn(str(workspace), destination.read_text(encoding="utf-8"))
        self.assertNotIn(MIXED, destination.read_text(encoding="utf-8"))
        imported = workflow.import_review(workspace, destination)
        self.assertEqual(imported["kind"], "task")
        self.assertFalse((workspace / workflow.V2).exists())
        while imported["kind"] == "task":
            rows = []
            for item in imported["task"]["items"]:
                fields = {"id": item["id"], "occurrences": [row["id"] for row in item["occurrences"]]}
                if item["decision_required"]:
                    fields.update(verdict="delete", confidence=0.99, reason="重新确认是外部推广。")
                    if item["scope"] == "only_segment":
                        fields.update(scope="only_segment", plan="segment")
                rows.append(fields)
            imported = reply(imported, "review", {"items": rows}, case)
        self.assertEqual(imported["receipt"]["status"], "completed")
        cleaned = Path(imported["receipt"]["primary_output"]).read_text(encoding="utf-8")
        self.assertIn("岑禾在船票背面摸到一行新印的字。", cleaned)
        self.assertNotIn("https://", cleaned)
        self.assertEqual(source.read_bytes(), (workspace / "versions/v0_original.txt").read_bytes())
        self.assertEqual(source.read_bytes(), original_source)
        with self.assertRaisesRegex(ValueError, "stale"):
            workflow.import_review(workspace, destination)

    def test_forged_attachments_are_atomic_and_reader_deferral_keeps_delivery_pending(self) -> None:
        current = self.waiting
        workspace = Path(current["workspace"])
        page = self.open(Path(current["receipt"]["review"]), (1440, 960))
        payload = json.loads(page.locator(".review-payload").text_content())
        items = payload["modules"]["ads"]["items"]
        mixed = next(item for item in items if item["segment_delete_allowed"])
        request = {key: payload[key] for key in ("workspace_identity", "review_state_id", "delivery_id")}
        row = {
            "candidate_id": mixed["candidate_id"], "candidate_fingerprint": mixed["candidate_fingerprint"],
            "verdict": "delete", "reason_code": "external_ad_block", "note": "",
            "splice_strategy": "exact_segment", "edit_plan_id": mixed["edit_plan_id"],
        }
        request.update(schema="cml.review-request.v2", requests=[row])
        attachment = self.root / "review-attachment.json"

        def save(payload) -> None:
            attachment.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        before = (workspace / "manifest.json").read_bytes()
        for change in (
            {"workspace_identity": "0" * 64},
            {"delivery_id": "0" * 32},
            {"requests": []},
            {"requests": [row, row]},
            {"requests": [{**row, "offset": 0}]},
            {"requests": [{**row, "edit_plan_id": "old-plan"}]},
            {"requests": [{**row, "batch_group_id": "wrong-group"}]},
            {"requests": [{**row, "note": "待" * 501}]},
            {"requests": [{**row, "reason_code": "segment_boundary_wrong", "note": "请继续核对。"}]},
        ):
            with self.subTest(change=list(change)), self.assertRaisesRegex(ValueError, "review_request_stale_or_invalid"):
                save({**request, **change})
                workflow.import_review(workspace, attachment)
            self.assertFalse((workspace / workflow.USER_REVIEW).exists())
            self.assertEqual((workspace / "manifest.json").read_bytes(), before)

        deferred = {key: row[key] for key in ("candidate_id", "candidate_fingerprint")}
        deferred.update(verdict="uncertain", note="我现在无法确认剧情。", reason_code="insufficient_context")
        save({**request, "requests": [deferred]})
        route = workflow.import_review(workspace, attachment)
        self.assertEqual(route, workflow.import_review(workspace, attachment))
        verdicts = []
        for item in route["task"]["items"]:
            answer = {"id": item["id"], "occurrences": [occurrence["id"] for occurrence in item["occurrences"]]}
            if item["decision_required"]:
                answer.update(verdict="uncertain", reason="保持读者请求的待复核状态。", confidence=0.6, owner="user")
            verdicts.append(answer)
        forced = [
            {**entry, "verdict": "delete"} if entry["id"] == deferred["candidate_id"] else entry
            for entry in verdicts
        ]
        with self.assertRaisesRegex(ValueError, "user_deferred_this_occurrence"):
            reply(route, "review", {"items": forced}, self.root)
        result = reply(route, "review", {"items": verdicts}, self.root)
        self.assertEqual(result["receipt"]["status"], "needs_review")
        self.assertEqual(result["receipt"]["outputs"], {})
        self.assertFalse((workspace / workflow.V2).exists())
        self.assertEqual(self.review_source.read_bytes(), (workspace / "versions/v0_original.txt").read_bytes())
