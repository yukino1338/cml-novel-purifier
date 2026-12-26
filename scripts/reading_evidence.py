"""Bounded reading windows and exact inverse positions for independent review."""

from __future__ import annotations

from bisect import bisect_right
from hashlib import sha256
from typing import Any

RADIUS = 1024
CHAPTER_PAGE = 3000


def bound_text(text: str, expected: str) -> str:
    if sha256(text.encode("utf-8")).hexdigest() != expected:
        raise ValueError("reading source has changed")
    return text


def windows(source: str, spans: list[tuple[int, int, str]], radius: int = RADIUS) -> list[dict[str, Any]]:
    """Share overlaps, referring to each target only within its own excerpt."""
    out = []
    left = right = 0
    targets = []
    for start, end, key in sorted(spans):
        if not 0 <= start < end <= len(source):
            raise ValueError("reading span outside the source")
        lo, hi = max(0, start-radius), min(len(source), end+radius)
        if targets and lo > right:
            out.append({"text": source[left:right], "targets": targets})
            targets = []
        if not targets:
            left = lo
        right = max(hi, right)
        targets.append({"id": key, "from": start-left, "to": end-left})
    if targets:
        out.append({"text": source[left:right], "targets": targets})
    return out


def chapter_slice(left: int, right: int, start: int, end: int, cursor: int) -> tuple[int, int, int | None]:
    """First show the target, then page outwards without skipping either side."""
    size = CHAPTER_PAGE
    if cursor < 0 or cursor % size or not left <= start < end <= right:
        raise ValueError("invalid chapter cursor or locator")
    first = max(left, min((start+end-size)//2, right-size))
    spans = [(first, min(right, first+size))]
    lo, hi = spans[0]
    while lo > left or hi < right:
        if lo > left:
            spans.append((max(left, lo-size), lo))
            lo = spans[-1][0]
        if hi < right:
            spans.append((hi, min(right, hi+size)))
            hi = spans[-1][1]
    index = cursor//size
    if index >= len(spans):
        raise ValueError("chapter cursor past end")
    return *spans[index], cursor+size if index+1 < len(spans) else None


def residual_origins(
    source: str, output: str, operations: list[dict[str, Any]], audit: dict[str, Any],
) -> list[dict[str, Any]]:
    """Only untouched contiguous source spans can trigger re-discovery.

    The caller replays all logged operations before invoking this function.
    A hit straddling a deletion seam has no unique original occurrence.
    """
    bound_text(output, audit["input_sha256"])
    intervals = []
    pos = final = 0
    for op in sorted(operations, key=lambda op: op["start"]):
        size = op["start"] - pos
        intervals.append((final, final+size, pos))
        final += size + len(op["replacement"])
        pos = op["end"]
    intervals.append((final, final+len(source)-pos, pos))
    starts = [a for a, _, _ in intervals]
    hits = []
    previous = 0
    line = 1
    for hit in sorted(audit["hits"], key=lambda h: h["offset"]):
        if hit["accounted_for"]:
            continue
        a, b = hit["offset"], hit["end"]
        value = hit["text"]
        if not 0 <= a < b <= len(output) or output[a:b] != value:
            raise ValueError("residual report does not match the output")
        bound_text(value, hit["text_sha256"])
        lo, hi, pos = intervals[bisect_right(starts, a)-1]
        offset = pos + a - lo
        end = offset + len(value)
        if b > hi or source[offset:end] != value:
            continue
        parts = [s.strip() for s in value.splitlines() if s.strip()]
        line_end = source.find("\n", end)
        if (not 1 <= len(parts) <= 2 or not all(3 <= len(s) <= 160 for s in parts)
                or source[source.rfind("\n", 0, offset)+1:offset].strip()
                or source[end:line_end if line_end >= 0 else None].strip()):
            continue
        line += source.count("\n", previous, offset)
        previous = offset
        hits.append({"id": f"r{len(hits)+1}", "line": hit["line"], "source_line": line,
                     "text": value, "routes": hit["routes"], "start": offset, "end": end})
        if len(hits) == 12:
            break
    return hits
