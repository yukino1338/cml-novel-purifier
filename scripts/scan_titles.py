from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from common import (
    WorkspaceTransaction,
    read_utf8,
    resolve_current_head,
    resolve_workspace_paths,
    workspace_transaction_lock,
    write_json,
    write_jsonl,
)
from parse_structure import (
    CATALOG_TRAP_RE,
    CHAPTER_PATTERNS,
    CN_DIGITS,
    build_structure_artifact,
    match_chapter,
    parse as parse_chapters,
)
from scan_identity import (
    attach_anchor_ids,
    attach_candidate_fingerprints,
    build_scan_identity,
    load_bound_structure,
)


CHAPTER_MENTION_RE = re.compile(r"第[0-9零〇一二两三四五六七八九十百千万]+[章节卷集部篇回]")
OPENERS = "（([{【《「『"
CLOSERS = "）)]}】》」』"
PAIRED = dict(zip(OPENERS, CLOSERS))
MAX_LOW_CONFIDENCE_PSEUDO_TITLES = 50


def choose_input(workspace: Path, value: str) -> str:
    if value != "auto":
        return value
    return resolve_current_head(workspace).relative_to(Path(workspace).resolve()).as_posix()


def line_records(text: str, headings: dict[int, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    offset = 0
    previous, previous_line = "", 0
    possible_tail = repeated = False
    for line_no, line in enumerate(text.splitlines(keepends=True), 1):
        stripped = line.strip()
        heading = match_chapter(stripped) if headings is None else headings.get(line_no)
        start = offset + len(line) - len(line.lstrip())
        offset += len(line)
        # Keep only heading evidence in a real scan, not a dictionary for every line of a book.
        duplicate = bool(not heading and len(stripped) >= 24 and stripped == previous)
        keep = headings is None or heading or possible_tail and stripped or (
            duplicate and not repeated or CHAPTER_MENTION_RE.search(stripped)
        )
        if keep:
            records.append(
                {
                    "line": line_no,
                    "raw": line.rstrip("\n"),
                    "text": stripped,
                    "start": start,
                    "end": start + len(stripped),
                    "line_end": offset,
                    "heading": heading,
                    "duplicate_of": previous_line if duplicate and not repeated else None,
                }
            )
        if stripped:
            previous = "" if heading else stripped
            previous_line = line_no
            repeated = duplicate
            possible_tail = bool(heading and not heading.get("title_tail"))
    return records


def anchor(text: str, start: int, end: int) -> dict[str, Any]:
    return {
        "offset": start,
        "end": end,
        "original": text[start:end],
        "prefix": text[max(0, start - 10) : start],
        "suffix": text[end : min(len(text), end + 10)],
    }


def locator_lookup(
    locators: list[dict[str, Any]], offset: int, starts: list[int] | None = None,
) -> dict[str, Any] | None:
    if starts is None:
        starts = [int(item.get("start_offset", 0)) for item in locators]
    index = bisect.bisect_right(starts, offset) - 1
    if index < 0 or index >= len(locators):
        return None
    locator = locators[index]
    end = locator.get("end_offset")
    if isinstance(end, int) and offset >= end:
        return None
    return {
        "kind": locator.get("kind", "chapter"),
        "index": locator.get("index"),
        "title": locator.get("title"),
        "line": locator.get("line"),
    }


def base_candidate(
    candidate_id: str,
    category: str,
    severity: str,
    message: str,
    record: dict[str, Any] | None,
    anchors: list[dict[str, Any]],
    proposed: str | None = None,
    locator: dict[str, Any] | None = None,
) -> dict[str, Any]:
    candidate: dict[str, Any] = {
        "candidate_id": candidate_id,
        "category": category,
        "severity": severity,
        "message": message,
        "line": record.get("line") if record else None,
        "current": record.get("text") if record else None,
        "report_only": True,
        "locator": locator,
        "anchors": anchors,
        "suggested_decision": {
            "candidate_id": candidate_id,
            "verdict": "uncertain",
            "confidence": None,
            "reason": "report-only in this release; no supported title compiler/apply/verify mutation path",
            "risk": severity,
        },
    }
    if proposed is not None:
        candidate["proposed"] = proposed
    return candidate


def bracket_issues(title: str) -> list[str]:
    issues: list[str] = []
    for opener, closer in PAIRED.items():
        if title.count(opener) != title.count(closer):
            issues.append(f"unbalanced {opener}{closer}")
    return issues


def next_non_empty(records: list[dict[str, Any]], index: int) -> dict[str, Any] | None:
    for item in range(index + 1, len(records)):
        record = records[item]
        if record["text"]:
            return record
    return None


def number_family(chapter: dict[str, Any]) -> str | None:
    """Only compare explicit chapter numbers within an uninterrupted series."""
    label = chapter["label"]
    if chapter["number"] is None:
        return None
    if label.startswith("第") and label[-1] in "章节節回话話":
        # The shared unit parser interprets 一二 as 2. Never use such a label to address a gap.
        digits = label[1:-1]
        if len(digits) > 1 and all(c in CN_DIGITS for c in digits):
            return None
        return label[-1].replace("節", "节").replace("話", "话")
    if label.casefold().startswith("chapter"):
        return "chapter"
    return None


PART_RE = re.compile(r"(.*?)(?:[（(]([上中下一二三四五六七八九十])[）)]|(?:^|\s)([上中下]))$")


def successive_parts(left: str, right: str) -> bool:
    first, second = PART_RE.fullmatch(left), PART_RE.fullmatch(right)
    if not first or not second or first[1].strip() != second[1].strip():
        return False
    pair = (first[2] or first[3]) + (second[2] or second[3])
    return pair in {"上中", "中下", "上下"} or pair in "一二三四五六七八九十"


def scan_text(
    text: str,
    parsed_structure: tuple[list[dict[str, Any]], dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    chapters, structure_report = parse_chapters(text) if parsed_structure is None else parsed_structure
    # The parser also recognises decorated headings that contain sentence punctuation.
    headings = {c["line"]: c for c in chapters}
    records = line_records(text, headings)
    title_rows = {r["line"]: r for r in records if r["heading"]}
    confidence = structure_report.get("structure_confidence", {})
    locators = structure_report.get("locators", [])
    if not isinstance(locators, list):
        locators = []
    starts = [int(item["start_offset"]) for item in locators]
    candidates: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    examples: list[dict[str, Any]] = []
    low_confidence = confidence.get("level") == "low"
    pseudo_count = 0

    def note(
        row: dict[str, Any], category: str, message: str, severity: str = "high",
        end: int | None = None, proposed: str | None = None,
    ) -> None:
        start = row["start"]
        item = base_candidate(
            f"TT-{len(candidates) + 1:04d}", category, severity, message, row,
            [anchor(text, start, end or row["end"])], proposed, locator_lookup(locators, start, starts),
        )
        candidates.append(item)
        if category != "possible_pseudo_title":
            counts[category] = counts.get(category, 0) + 1
            if len(examples) < 6:
                examples.append({"category": category, "line": row["line"], "message": message})

    # Scope comparisons to one volume and numbering style. Skip empty catalogue entries.
    seen: dict[int, dict[str, Any]] = {}
    bodies: dict[bytes, int] = {}
    previous = None
    for chapter in chapters:
        row = title_rows[chapter["line"]]
        family = number_family(chapter)
        body = text[chapter["heading_end_offset"]:chapter["end_offset"]]
        if not family or not body.strip():
            previous = None
            seen.clear()
            continue
        if previous and family != number_family(previous):
            previous = None
            seen.clear()
        number = chapter["number"]
        first = seen.get(number)
        if first and not (previous and number == previous["number"]
                          and successive_parts(previous["title_tail"], chapter["title_tail"])):
            category = "duplicate_chapter_label" if first["title"] == chapter["title"] else "duplicate_chapter_number"
            note(row, category, f"与第 {first['line']} 行的章号 {number} 相同，请核对是否分篇。")
        if previous:
            prior = previous["number"]
            if number < prior:
                note(row, "non_monotonic_chapter_number", f"编号从 {prior} 降至 {number}，可能另起一卷。")
            elif number > prior + 1:
                note(row, "missing_chapter_number", f"编号从 {prior} 跳至 {number}，可能缺章或标题未识别。")
        normalized = "".join(body.split())
        if len(normalized.strip("-=")) >= 12:
            key = hashlib.sha256(normalized.encode("utf-8")).digest()
            earlier = bodies.setdefault(key, row["line"])
            if earlier != row["line"]:
                note(row, "duplicate_chapter_body", f"忽略空白后，本章正文与第 {earlier} 行开始的章节相同。")
        seen[number] = chapter
        previous = chapter

    for index, record in enumerate(records):
        title = record["text"]
        if not title:
            continue
        heading = record["heading"]
        if heading:
            if bracket_issues(title):
                note(record, "unbalanced_brackets", "章节标题中的括号或引号没有配对。", "medium")
            if not heading.get("title_tail"):
                nxt = next_non_empty(records, index)
                if nxt and not nxt["heading"] and len(nxt["text"]) <= 30 and not re.search(r"[。！？!?]$", nxt["text"]):
                    note(record, "broken_title_line", "章号与短标题可能分成了两行。", "medium",
                         nxt["end"], f"{title} {nxt['text']}")
            continue

        if record["duplicate_of"]:
            note(record, "duplicate_paragraph", f"与第 {record['duplicate_of']} 行的上一段重复。", "medium")
        if not CHAPTER_MENTION_RE.search(title):
            continue
        # A long sentence after a chapter label is deliberately rejected by the structure parser.
        match = CHAPTER_PATTERNS[0].match(title[:256])
        if (match and not CATALOG_TRAP_RE.search(title[:80])
                and (len(match["rest"] or "") > 35 or re.search(r"\t|　　| {4}", match["rest"] or ""))
                and re.search(r"[。！？!?]", title)):
            note(record, "title_body_glued", "章号后的长句可能把标题和正文连在了一行。")
            continue
        pseudo_count += 1
        if not low_confidence or pseudo_count <= MAX_LOW_CONFIDENCE_PSEUDO_TITLES:
            note(record, "possible_pseudo_title", "正文提及章节编号，仅供查阅。", "low")

    shown = min(MAX_LOW_CONFIDENCE_PSEUDO_TITLES, pseudo_count) if low_confidence else pseudo_count
    return candidates, {
        "candidate_count": len(candidates),
        "chapter_count": len(chapters),
        "structure_confidence": confidence,
        "fallback_chunking": structure_report.get("fallback_chunking", {}),
        "execution_suggestions_enabled": False,
        "suppressed_report_only_count": pseudo_count - shown,
        "by_category": {**counts, **({"possible_pseudo_title": shown} if shown else {})},
        "chapter_alerts": {"total": sum(counts.values()), "by_category": counts, "examples": examples},
    }


def run(workspace: Path, input_value: str, output_value: str) -> dict[str, Any]:
    with workspace_transaction_lock(workspace):
        return _run_locked(workspace, input_value, output_value)


def _run_locked(workspace: Path, input_value: str, output_value: str) -> dict[str, Any]:
    selected_input = choose_input(workspace, input_value)
    workspace, read_paths, write_paths = resolve_workspace_paths(
        workspace,
        reads={"input": selected_input},
        writes={
            "output": output_value,
            "report": "report/titles_scan_report.json",
            "structure": "meta/titles_structure.json",
        },
    )
    input_path = read_paths["input"]
    output_path = write_paths["output"]
    text = read_utf8(input_path)
    structure, structure_report = build_structure_artifact(text, input_path)
    chapters = structure["chapters"]
    if not isinstance(chapters, list):
        raise ValueError("generated title structure chapters are invalid")
    candidates, summary = scan_text(text, (chapters, structure_report))
    attach_candidate_fingerprints(candidates)
    attach_anchor_ids(candidates)
    scan_config: dict[str, Any] = {}
    structure_value = write_paths["structure"].relative_to(workspace).as_posix()
    with WorkspaceTransaction(workspace) as transaction:
        staged_structure = transaction.stage_path(write_paths["structure"])
        write_json(staged_structure, structure)
        load_bound_structure(input_path, staged_structure)
        scan_identity = build_scan_identity(
            "titles",
            input_path,
            staged_structure,
            scan_config,
            candidates,
        )
        report = {
            **scan_identity,
            "input": str(input_path.relative_to(workspace)),
            "structure": structure_value,
            "output": str(output_path.relative_to(workspace)),
            "scan_config": scan_config,
            "summary": summary,
        }
        write_jsonl(transaction.stage_path(output_path), candidates)
        write_json(transaction.stage_path(write_paths["report"]), report)
        transaction.commit(
            {
                "3_titles": (
                    "candidates_ready",
                    {
                        "input": str(input_path.relative_to(workspace)),
                        "structure": structure_value,
                        "candidates": str(output_path.relative_to(workspace)),
                        "report": "report/titles_scan_report.json",
                        "candidate_count": summary["candidate_count"],
                        **scan_identity,
                    },
                )
            }
        )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Scan chapter title anomalies.")
    parser.add_argument("workspace", help="Path to the .cleanwork directory.")
    parser.add_argument("--input", default="auto")
    parser.add_argument("--output", default="candidates/titles.jsonl")
    args = parser.parse_args()
    report = run(Path(args.workspace).resolve(), args.input, args.output)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
