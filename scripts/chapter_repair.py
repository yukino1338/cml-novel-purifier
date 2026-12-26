"""Conservative, opt-in chapter edits on standalone UTF-8 copies, after ad verification."""
from __future__ import annotations

import argparse
import codecs
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import unicodedata

import common
from parse_structure import CHAPTER_PATTERNS, CN_DIGITS, match_chapter, parse
from scan_titles import bracket_issues, number_family, scan_text


RECEIPT = "章节改动.json"
# Replace a whitespace range, or insert a single user-supplied block at a boundary.
Edit = tuple[int, int, str]
GAP = re.compile(r"\t+|　{2,}| {4,}")
TITLE = re.compile(r"(?:《[^《》]{1,24}》|【[^【】]{1,24}】)")
VOLUME = re.compile(r"第.+[卷部集篇]|卷.+|(?:part|volume|book).+", re.I)
NUMBER_MAP = str.maketrans({**{k: str(v) for k, v in CN_DIGITS.items()}, **dict(zip("拾佰仟萬", "十百千万"))})
ZERO_WIDTH = str.maketrans("", "", "\ufeff\u200b\u200c\u200d\u2060")


def read(path: Path, expected: str | None) -> tuple[str, bytes, str]:
    if not path.is_file() or path.suffix.casefold() != ".txt" or path.is_symlink():
        raise ValueError("请指定本地 UTF-8 TXT 普通文件。")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if expected is not None and digest != expected:
        raise ValueError("文件版本已改变，请重新检查。")
    text = raw.decode("utf-8-sig")
    if not text.strip() or "\0" in text:
        raise ValueError("正文为空或含空字符。")
    return text, codecs.BOM_UTF8 if raw.startswith(codecs.BOM_UTF8) else b"", digest


def consecutive(left: dict, middle: dict, right: dict) -> bool:
    return bool(
        number_family(left) and number_family(left) == number_family(middle) == number_family(right)
        and left["number"] + 1 == middle["number"] == right["number"] - 1
        and left["title_tail"] and right["title_tail"]
    )


def layout_edits(text: str, chapters: list[dict]) -> dict[int, Edit]:
    """Permit a join only for a marked title; split only at an explicit paragraph indent."""
    lines = text.splitlines(keepends=True)
    edits = {}
    for i, current in enumerate(chapters):
        n = current["line"]
        if 0 < i < len(chapters)-1 and not current["title_tail"] and n < len(lines):
            tail = lines[n].strip()
            if (TITLE.fullmatch(tail) and consecutive(chapters[i-1], current, chapters[i+1])
                    and text[current["heading_end_offset"] + len(lines[n]):current["end_offset"]].strip()):
                end = current["heading_end_offset"]
                edits[n] = (end - len(lines[n-1]) + len(lines[n-1].rstrip()), end, " ")
        if i + 1 == len(chapters):
            continue
        right = chapters[i+1]
        if current["number"] is None or right["number"] != current["number"] + 2:
            continue
        # If several lines could fill the same gap there is no unique seam to change.
        offset = current["heading_end_offset"]
        choices = []
        for line in range(n+1, right["line"]):
            raw = lines[line-1]
            if raw.lstrip().startswith("第") and re.search(r"[。！？!?]", raw):
                for separator in GAP.finditer(raw[:81]):
                    left, body = raw[:separator.start()].strip(), raw[separator.end():]
                    heading = match_chapter(left)
                    if (heading and heading["title_tail"] and not bracket_issues(left)
                            and consecutive(current, heading, right)
                            and body.strip() and not match_chapter(body)
                            and text[current["heading_end_offset"]:offset].strip()):
                        start = offset + separator.start()
                        choices.append((line, (start, start, "\r\n" if raw.endswith("\r\n") else "\n")))
            offset += len(raw)
        if len(choices) == 1:
            edits.update(choices)
    return edits


def clear_number(chapter: dict) -> bool:
    """Do not use a loose parse such as 一百二 -> 102 to place a chapter."""
    label = chapter["label"]
    if not label.startswith("第") or label[1:-1].isdigit():
        return True
    digits = str(chapter["number"])
    if len(digits) > 8:
        return False
    expected = "0" if digits == "0" else ""
    for index, digit in enumerate(digits):
        power = len(digits) - index - 1
        if digit != "0":
            if index and digits[index-1] == "0":
                expected += "0"
            expected += digit + ("", "十", "百", "千")[power % 4]
        if power == 4:
            expected += "万"
    printed = label[1:-1].translate(NUMBER_MAP)
    return printed == expected or (expected.startswith("1十") and printed == expected[1:])


def clear_body(part: str) -> bool:
    if not any(c.isalnum() for c in part):
        return False
    for line in part.splitlines():
        probe = unicodedata.normalize("NFKC", line).translate(ZERO_WIDTH).lstrip()[:80]
        if any(CHAPTER_PATTERNS[i].match(probe) for i in (0, 1, 3, 4)):
            return False
    return True


def insert_edit(text: str, chapters: list[dict], before: int, supplied: str) -> Edit:
    additions, _ = parse(supplied)
    if len(additions) != 1 or supplied[:additions[0]["start_offset"]].strip():
        raise ValueError("补稿必须仅含一个有明确章号的完整章节。")
    chapter = additions[0]
    original = supplied[chapter["heading_end_offset"]:]
    if not clear_body(original):
        raise ValueError("补稿中没有有效正文或还有疑似章节标题，请先核对。")
    body = "".join(original.split())
    family = number_family(chapter)
    if not family or not clear_number(chapter) or bracket_issues(chapter["title"]):
        raise ValueError("补稿缺少有效章号、完整标题或正文。")
    matches = [
        i for i in range(1, len(chapters))
        if number_family(chapters[i-1]) == family == number_family(chapters[i])
        and chapters[i-1]["number"] < chapter["number"] < chapters[i]["number"]
    ]
    if len(matches) != 1 or chapters[matches[0]]["line"] != before:
        raise ValueError("补稿必须与全书中唯一的章号缺口及指定行号相符。")
    index = matches[0]
    left, right = chapters[index-1:index+1]
    if not clear_number(left) or not clear_number(right):
        raise ValueError("缺口两侧的章号有歧义，请先核对。")
    lo, hi = index-1, index+1
    while lo and not VOLUME.fullmatch(chapters[lo-1]["label"]):
        lo -= 1
    while hi < len(chapters) and not VOLUME.fullmatch(chapters[hi]["label"]):
        hi += 1
    segment = chapters[lo:hi]
    if any(c["number"] == chapter["number"] for c in segment):
        raise ValueError("本卷已存在相同章号。")
    for item in chapters:
        part = text[item["heading_end_offset"]:item["end_offset"]]
        normalized = "".join(part.split())
        if body == normalized or (len(body) >= 24 and body in normalized):
            raise ValueError("书中已有相同章节正文。")
        if item is left or item is right:
            if not clear_body(part):
                raise ValueError("缺口旁有目录或疑似未识别的标题，请先核对。")
    at = right["start_offset"]
    newline = "\r\n" if text.endswith("\r\n", 0, at) else "\n"
    return at, at, supplied if supplied.endswith(("\r", "\n")) else supplied + newline


def apply(text: str, edits: list[Edit]) -> tuple[str, list[dict]]:
    out, undo = [], []
    previous = shift = 0
    for start, end, replacement in sorted(edits):
        if not previous <= start <= end <= len(text) or text[start:end].strip():
            raise ValueError("改动越界、重叠或会删除非空白字符。")
        out.extend([text[previous:start], replacement])
        undo.append({"offset": start+shift, "length": len(replacement), "original": text[start:end]})
        shift += len(replacement) - (end-start)
        previous = end
    out.append(text[previous:])
    return "".join(out), undo


def restore(text: str, undo: list[dict]) -> str:
    out = []
    previous = 0
    for change in undo:
        start, length, original = change["offset"], change["length"], change["original"]
        if (type(start) is not int or type(length) is not int or not isinstance(original, str)
                or original.strip() or length <= 0 or not previous <= start < start+length <= len(text)):
            raise ValueError("回退记录不完整。")
        out.extend([text[previous:start], original])
        previous = start+length
    out.append(text[previous:])
    return "".join(out)


def run(args: argparse.Namespace) -> dict:
    src = args.source
    text, bom, source_sha = read(src, getattr(args, "source_sha256", None))
    action = args.action
    details = {"source_sha256": source_sha, "action": action}
    inputs = {src: source_sha}
    if action == "rollback":
        receipt = src.with_name(RECEIPT)
        if receipt.is_symlink() or not receipt.is_file():
            raise ValueError("未找到本次改动的回退记录。")
        previous = json.loads(receipt.read_bytes())
        if previous["output_sha256"] != source_sha:
            raise ValueError("回退记录与文件版本不符。")
        result = restore(text, previous["undo"])
        if hashlib.sha256(bom + result.encode()).hexdigest() != previous["source_sha256"]:
            raise ValueError("无法逐字节还原。")
    else:
        parsed = parse(text)
        chapters = parsed[0]
        if action == "insert":
            supplied, _, digest = read(args.chapter, args.chapter_sha256)
            inputs[args.chapter] = digest
            details.update(chapter_sha256=digest, before_line=args.before_line)
            edits = [insert_edit(text, chapters, args.before_line, supplied)]
        else:
            plans = layout_edits(text, chapters)
            candidates, report = scan_text(text, parsed)
            gaps = [{"before_line": item["line"], "message": item["message"]} for item in candidates
                    if item["category"] == "missing_chapter_number"]
            details.update(repair_lines=sorted(plans))
            if action == "inspect" or not plans:
                return dict(details, status="inspected" if action == "inspect" else "unchanged",
                            output=None, chapter_alerts=report["chapter_alerts"], gaps=gaps)
            edits = list(plans.values())
        result, undo = apply(text, edits)
        if restore(result, undo) != text or (
            action == "repair" and "".join(text.split()) != "".join(result.split())
        ):
            raise ValueError("修订无法通过无损检查。")
        details["undo"] = undo
    reparsed = parse(result)
    if action != "rollback":
        # A whitespace-only seam must not swallow other headings or turn the body into a heading.
        added = sum(start == end for start, end, _ in edits)
        if len(reparsed[0]) != len(chapters) + added:
            raise ValueError("修订后识别到的章界与预期不符。")
    _, report = scan_text(result, reparsed)
    data = bom + result.encode()
    parent = common.resolve_external_output_dir(src.parent)
    if common._inside_skill_public_root(parent) or any(
        part.casefold().endswith(".cleanwork") or part.casefold() == common.JOB_INTERNAL_DIR_NAME for part in parent.parts
    ):
        raise ValueError("仅支持在项目和内部工作区之外另存 TXT 副本。")
    if any(common.sha256_file(path) != digest for path, digest in inputs.items()):
        raise ValueError("输入在处理期间发生变化。")
    directory = Path(tempfile.mkdtemp(prefix="章节修订_", dir=parent))
    output = directory / ("回退稿.txt" if action == "rollback" else "章节修订稿.txt")
    details.update(output_sha256=hashlib.sha256(data).hexdigest(), chapter_alerts=report["chapter_alerts"])
    if action != "rollback":
        common.write_json(directory / RECEIPT, details)
        del details["undo"]
    common.write_bytes(output, data)
    return dict(details, status="completed", output=str(output))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check or revise a separate UTF-8 chapter copy.")
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("inspect", "repair", "insert", "rollback"):
        cmd = sub.add_parser(action)
        cmd.add_argument("source", type=Path)
        if action != "inspect":
            cmd.add_argument("--source-sha256", required=True)
        if action == "insert":
            cmd.add_argument("--chapter", required=True, type=Path)
            cmd.add_argument("--chapter-sha256", required=True)
            cmd.add_argument("--before-line", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        result = run(args)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
