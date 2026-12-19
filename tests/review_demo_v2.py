"""Build local demos with synthetic source and deterministic judgments."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import init_job_root  # noqa: E402
import workflow  # noqa: E402


PROMO = "站外更新提示：请访问 https://reader.example.org/update 获取后续内容。"
MIXED = "岑禾在船票背面摸到一行新印的字。提示：请访问 https://reader.example.org/letter 获取后续内容。"
HUMAN = (
    "船票上的附字可能与渡口旧信有关。请确认后文还需不需要这行字。",
    "请确认这则站外提示是不是抄进小说的附记。",
    "这行文字紧跟旅人的留言，请确认它是否与情节中的约定有关。",
)
BODY = """
江风一紧，岸边的纸灯便一盏盏偏向水面。岑禾在石阶上等了许久，始终没有听见约好的三声橹响。
船夫从篷里取出一张被雨浸湿的票，放在她面前。他把伞侧过去，替她挡住从屋檐泼下来的水。
她顺着折痕把票翻过来。蓝墨沿着纤维洇开，只有右下角写着渡船停靠的时辰。
“先别扔。”船夫忽然收了篙，“你父亲留下的东西，就只剩这张船票了。”
她把票藏在外套内侧，沿着河岸向南走去。暮色中的堤岸几乎没有人，旧木桩上仍系着一段褪色的红绳。水涨过了系绳的地方，那点红色晃动一下，便沉进深处。
沿途的茶摊都已经收起来。只有一只空壶留在屋檐下，滴水敲在壶盖上，慢得像有人在数时间。岑禾坐到最后一张板凳上，把这些年记下的渡口名一口气念完。
她原记得这一段路有五级石阶，后来退潮才看见第六级。它一直埋在浅沙和水草里。每逢有人把脚踩上去，旧砖下的气泡就浮出水面，像沉在河底的人无声叹息。
远处亮起一盏矮灯。船上的竹篾在光里显出细密的纹路，普普通通，和昨夜在旧照片里看见的那只完全一样。岑禾等到风停，才终于听见约好的橹声。
她向船夫问起一封从未寄出的信。船夫没有应答，只把最里的一盏灯挪到船尾，让搁在船板上的木盒露出来。盒盖上没有锁，有一处经年被手掌抹去的漆。
她没有立刻掀开盒盖。过了桥，江面忽然变得很宽，两岸的灯在雾里几乎连成一线。她想起小时候父亲领她认的那颗星，说只要找得到它，回去的路就总在身后。
靠近对岸时，渡船蹭过一段突出的石壁。船夫站稳，把木盒递给她。岑禾低头看到盒里只有半张信纸和一片薄薄的竹签，信纸丁点儿也没湿，竹签上仍看得清去年的年月。
她从船上下来，听着橹响渐渐远了。雾里的路没有灯，她却意外记得每一道被雨水泡白的石缝。走到岸顶，她回身看了一眼，渡船已经藏进潮声里，仿佛刚才的一切从未发生。
""".strip().splitlines()


def source_text(variant: str) -> str:
    first, second, *remaining = BODY
    if variant == "completed":
        return "\n".join([
            "第三章 夜航", first, PROMO, second, *remaining,
            "她拾起一张纸条，纸条上写着：", PROMO, "这张纸条是案中的物证。",
        ]) + "\n"
    other = "取信提示：请访问 https://letters.example.org/inbox 获取后续内容。"
    last = "站外阅读：请访问 https://dock.example.org/notes 获取后续内容。"
    return "\n".join([
        "第三章 夜航", first, MIXED, second, *remaining[:3],
        "第八章 浮标", *remaining[3:5], other, *remaining[5:7],
        "第十二章 回信", *remaining[7:9], last, *remaining[9:],
        "河面安静下来，木桥边的草叶接住了一点灯光。" * 135,
    ]) + "\n"


def reply(response: dict[str, Any], command: str, values: dict[str, Any], root: Path) -> dict[str, Any]:
    path = root / "host-reply.json"
    path.write_text(json.dumps({
        "schema": workflow.REPLY_SCHEMA, "token": response["task"]["token"], "action": command, **values,
    }, ensure_ascii=False), encoding="utf-8")
    return workflow.submit(Path(response["workspace"]), path)


def drive(source: Path, root: Path, variant: str) -> dict[str, Any]:
    result = workflow.start(source, None, None, False, None)
    while result["kind"] == "task":
        task = result["task"]
        action = task["type"]
        if action == "profile":
            data: dict[str, Any] = {"profile": {}, "references": []}
        elif action == "discover":
            data = {"items": []}
        elif action == "review":
            rows = []
            for item in task["items"]:
                row = {"id": item["id"], "occurrences": [entry["id"] for entry in item["occurrences"]]}
                if item["decision_required"]:
                    first = item["occurrences"][0]["text"]
                    if (
                        variant == "completed" and first == PROMO
                        and "纸条上写着" not in item["occurrences"][0]["before"]
                    ):
                        row.update(verdict="delete", confidence=0.99, reason="独立站外推广，和渡船上的情节无关。")
                    elif variant == "needs_review" and "https://" in first:
                        index = 0 if first == MIXED else 1 if "letters.example" in first else 2
                        row.update(verdict="uncertain", owner="user", confidence=0.6, reason=HUMAN[index])
                    else:
                        row.update(verdict="keep", confidence=0.99, reason="原段落用于交代故事。")
                        row["basis_type"] = "plot_dependency" if first == PROMO else "narrative_context"
                rows.append(row)
            data = {"items": rows}
        else:
            raise AssertionError(f"unexpected demo task: {action}")
        result = reply(result, action, data, root)
    if result["kind"] != "terminal" or result["receipt"]["status"] != variant:
        raise AssertionError(result)
    return result


def build(root: Path, variant: str) -> tuple[Path, dict[str, Any]]:
    ready = init_job_root.run(root)
    source = Path(ready["input_dir"]) / ("江渡.txt" if variant != "blocked" else "稿件样本.txt")
    if variant == "blocked":
        source.write_bytes(b"\xff\x00\x81\x00\xff\x00\x00")
    else:
        source.write_text(source_text(variant), encoding="utf-8", newline="\n")
    return source, drive(source, root, variant)
