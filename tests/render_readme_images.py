"""Render README images from the verified and waiting synthetic deliveries."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.review_demo_v2 import MIXED, PROMO, build  # noqa: E402
from build_review_html import RIVER  # noqa: E402
from tests.test_review_browser_f6 import browser_executable, sync_playwright  # noqa: E402


DIMENSIONS = {
    "hero.webp": (1440, 620), "review-desktop.webp": (1440, 960),
    "review-mobile.webp": (780, 1688), "workflow.webp": (1660, 860),
}
MAX_BYTES = 2 * 1024 * 1024


def hero_html(original: str, cleaned: str) -> str:
    before, after = original.splitlines(), cleaned.splitlines()
    if len(before) < 4 or before[2] != PROMO or before[:2] + before[3:] != after or after.count(PROMO) != 1:
        raise ValueError("verified demo no longer matches the before/after example")

    def paragraphs(lines: list[str]) -> str:
        return "".join(
            f"<p><mark>{html.escape(line)}</mark></p>" if line == PROMO else f"<p>{html.escape(line)}</p>"
            for line in lines
        )

    witness = after.index(PROMO)
    if witness < 1 or witness == len(after) - 1:
        raise ValueError("the retained occurrence needs both sides of the story")
    return f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><title>江渡 · 两处原文</title>
<style>
* {{ box-sizing: border-box }}
body {{ margin: 0; padding: 30px 54px; background: #f6f6f0; color: #183530;
  font: 19px/1.65 "Microsoft YaHei", "PingFang SC", "Noto Sans SC", sans-serif; }}
header {{ display: flex; align-items: center; justify-content: space-between; height: 160px; }}
.river {{ width: 595px; }}
header p {{ margin: 0; color: #14584d; font-weight: 600; letter-spacing: .12em; }}
h1 {{ margin: 8px 0 0; font-size: 48px; line-height: 1.35; letter-spacing: .02em; }}
main {{ display: grid; grid-template-columns: 1fr 1fr; margin-top: 20px; overflow: hidden;
  border: 1px solid #cfdacf; border-radius: 18px; background: #fff; }}
article {{ min-width: 0; padding: 25px 36px; height: 367px; --accent: #a43b23; --tint: #ffeddd; }}
article + article {{ border-left: 1px solid #d6ded6; --accent: #17594c; --tint: #e2efe5; }}
h2 {{ display: flex; justify-content: space-between; align-items: center; margin: 0 0 20px;
  padding-bottom: 14px; border-bottom: 1px solid #dee5dc; font-size: 24px; }}
h2 span {{ color: var(--accent); background: var(--tint); border-radius: 6px; padding: 2px 13px; font-size: 19px; }}
article p {{ margin: 9px 0; font: 22px/1.62 "Noto Sans SC", "Microsoft YaHei", sans-serif; }}
mark {{ background: var(--tint); color: var(--accent); overflow-wrap: anywhere; }}
</style>
<header><div><p>CML　/　《江渡》 · {html.escape(before[0])}</p><h1>同一句话，只删一处。</h1></div>{RIVER}</header>
<main>
  <article><h2>打断叙事的更新提示<span>已删除</span></h2>{paragraphs(before[1:4])}</article>
  <article><h2>写在纸条上的线索<span>已保留</span></h2>{paragraphs(after[witness-1:witness+2])}</article>
</main>
</html>"""


def capture(browser, url: str, width: int, height: int, scale: int, state: str) -> bytes:
    context = browser.new_context(
        offline=True, viewport={"width": width, "height": height}, device_scale_factor=scale,
        is_mobile=width < 500, has_touch=width < 500,
    )
    try:
        page = context.new_page()
        requests = []
        page.on("request", lambda request: requests.append(request.url) if request.url.startswith(("http:", "https:")) else None)
        page.goto(url)
        page.evaluate("document.fonts.ready")
        if state == "hero":
            if page.evaluate("Array.from(document.querySelectorAll('article')).some(e => e.scrollHeight > e.clientHeight)"):
                raise ValueError("hero text exceeds the canvas")
        elif state == "needs_review":
            choice = page.get_by_text("仅删高亮", exact=True)
            if not choice.is_visible() or not page.get_by_role("button", name="查看处理后").is_visible():
                raise ValueError("real demo did not open the authorized mixed candidate")
            if MIXED.split("提示：")[0] not in page.locator("[data-proof-before]").inner_text():
                raise ValueError("retained story text is missing from the opening proof")
            if float(page.locator("[data-proof-before]").evaluate("e => parseFloat(getComputedStyle(e).fontSize)")) < 17:
                raise ValueError("review proof font is too small")
        elif state == "completed" and not page.get_by_role("link", name="打开清洗稿").is_visible():
            raise ValueError("completed demo is missing its primary output")
        elif state == "blocked" and page.locator("a.reading-cta").count():
            raise ValueError("blocked demo advertises a reading file")
        if requests:
            raise ValueError(f"offline page requested external resources: {requests}")
        return page.screenshot()
    finally:
        context.close()


def webp(browser, png: bytes) -> bytes:
    import base64

    page = browser.new_page()
    try:
        data = page.evaluate("""async (source) => {
          const img = new Image();
          img.src = 'data:image/png;base64,' + source;
          await img.decode();
          const canvas = document.createElement('canvas');
          canvas.width = img.width;
          canvas.height = img.height;
          canvas.getContext('2d').drawImage(img, 0, 0);
          return canvas.toDataURL('image/webp', 0.94).split(',')[1];
        }""", base64.b64encode(png).decode("ascii"))
        return base64.b64decode(data)
    finally:
        page.close()


def verify_image(browser, path: Path, dimensions: tuple[int, int]) -> None:
    data = path.read_bytes()
    if len(data) >= MAX_BYTES or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError(f"{path.name} is oversized or is not WebP")
    page = browser.new_page()
    try:
        page.goto(path.as_uri())
        size = page.locator("img").evaluate("async img => { await img.decode(); return [img.naturalWidth, img.naturalHeight]; }")
        if tuple(size) != dimensions:
            raise ValueError(f"{path.name} dimensions {size}, expected {dimensions}")
    finally:
        page.close()


def render(browser, root: Path, destination: Path, evidence: Path | None) -> None:
    complete_source, complete = build(root / "complete", "completed")
    _, waiting = build(root / "review", "needs_review")
    hero = root / "comparison.html"
    hero.write_text(hero_html(
        complete_source.read_text(encoding="utf-8"),
        Path(complete["receipt"]["primary_output"]).read_text(encoding="utf-8"),
    ), encoding="utf-8")
    rows = (
        ("hero", hero, 1440, 620, 1, "hero"),
        ("review-desktop", Path(waiting["receipt"]["review"]), 1440, 960, 1, "needs_review"),
        ("review-mobile", Path(waiting["receipt"]["review"]), 390, 844, 2, "needs_review"),
    )
    destination.mkdir(parents=True, exist_ok=True)
    if evidence:
        evidence.mkdir(parents=True, exist_ok=True)
    for label, path, width, height, scale, state in rows:
        png = capture(browser, path.as_uri(), width, height, scale, state)
        output = destination / f"{label}.webp"
        output.write_bytes(webp(browser, png))
        verify_image(browser, output, DIMENSIONS[output.name])
        if evidence:
            (evidence / f"{label}.png").write_bytes(png)
        print(json.dumps({"file": output.name, "bytes": output.stat().st_size,
                          "sha256": hashlib.sha256(output.read_bytes()).hexdigest()}))
    if evidence:
        _, blocked = build(root / "blocked", "blocked")
        for data, state in ((complete, "completed"), (blocked, "blocked")):
            for device, width, height in (("desktop", 1440, 960), ("mobile", 390, 844)):
                png = capture(browser, Path(data["receipt"]["review"]).as_uri(), width, height, 1, state)
                (evidence / f"{state}-{device}.png").write_bytes(png)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_mutually_exclusive_group(required=True)
    command.add_argument("--out-dir", type=Path)
    command.add_argument("--check", action="store_true")
    parser.add_argument("--evidence-dir", type=Path)
    args = parser.parse_args()
    if sync_playwright is None:
        parser.error("install requirements-dev.txt and Playwright Chromium first")
    if args.check and args.evidence_dir:
        parser.error("--check verifies without writing public or evidence files")
    with tempfile.TemporaryDirectory(prefix="cml-images-") as stage, sync_playwright() as pw:
        executable = browser_executable(pw)
        if executable is None:
            parser.error("Playwright Chromium is required")
        with pw.chromium.launch(executable_path=executable) as browser:
            root = Path(stage)
            print(f"Chromium {browser.version}")
            render(browser, root, (args.out_dir or root / "webp").resolve(), args.evidence_dir)
            if args.check:
                readme = (ROOT / "README.md").read_text(encoding="utf-8")
                for file, size in DIMENSIONS.items():
                    relative = f"docs/images/{file}"
                    if relative not in readme:
                        raise ValueError(f"README does not reference {relative}")
                    verify_image(browser, ROOT / relative, size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
