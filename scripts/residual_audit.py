"""Scan final physical lines with a separate retrieval strategy."""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_right
from pathlib import Path
from typing import Any

from ad_decision_policy import safe_external_segment, story_context_conflict
from ad_rules import (
    CHANNEL_FOLLOW_RE,
    NAMED_SEARCH_RE,
    READING_CODE_RE,
    fold_target_words,
    normalize_match_text,
    supported_promotion_pair,
)


VERSION = "1"
_RETRIEVAL_RE = re.compile(r"阅读器|读书软件|领[★·\u200b]?取|公众号|关[★·\u200b]?注|继续看|请搜索")


def version_sha256() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def scan_lines(
    text: str,
    *,
    hints: tuple[str, ...] = (),
    authorizations: set[tuple[int, int, str]] | None = None,
) -> dict[str, Any]:
    """Examine every physical line and adjacent short promotional pair."""
    protected = authorizations or set()
    discoveries = []
    prior: tuple[int, int, int, str] | None = None
    position = 0
    line_no = 0
    for line_no, raw in enumerate(text.splitlines(keepends=True), 1):
        line = raw.strip()
        left = position + len(raw) - len(raw.lstrip())
        position += len(raw)
        if not line:
            continue
        right = left + len(line)
        routes = []
        if _RETRIEVAL_RE.search(line) or any(hint in line for hint in hints):
            folded = fold_target_words(normalize_match_text(line))
            if READING_CODE_RE.fullmatch(folded):
                routes.append("reading-code")
            elif (CHANNEL_FOLLOW_RE.search(folded) or NAMED_SEARCH_RE.search(folded)) and safe_external_segment(line):
                routes.append("reader-invitation")
            elif any(hint in line for hint in hints) and safe_external_segment(line):
                routes.append("book-local-literal")
        if (
            prior and line_no - prior[0] <= 2 and len(prior[3]) <= 96 and len(line) <= 80
            and line.startswith(("回复", "发送", "请回复", "请发送")) and supported_promotion_pair(prior[3], line)
        ):
            pair_start = prior[1]
            pair_text = text[pair_start:right]
            if not story_context_conflict(text, pair_start, right):
                pair = _hit(prior[0], pair_start, right, pair_text, ["adjacent-reader-invitation"], protected)
                # The primary scanner binds two separate trimmed anchors. Both
                # must match at their mapped positions, including the text hash.
                if protected and not pair["accounted_for"]:
                    pair["accounted_for"] = all(
                        (start, end, hashlib.sha256(part.encode("utf-8")).hexdigest()) in protected
                        for start, end, part in (prior[1:], (left, right, line))
                    )
                discoveries.append(pair)
        if routes and not story_context_conflict(text, left, right):
            discoveries.append(_hit(line_no, left, right, line, routes, protected))
        prior = (line_no, left, right, line)
    # A physical pair already explains its own component lines.
    pairs = sorted((row["offset"], row["end"]) for row in discoveries if row["routes"] == ["adjacent-reader-invitation"])
    starts = [start for start, _ in pairs]

    def covered(row: dict[str, Any]) -> bool:
        index = bisect_right(starts, row["offset"]) - 1
        return index >= 0 and row["end"] <= pairs[index][1]

    hits = [
        row for row in discoveries if row["routes"] == ["adjacent-reader-invitation"]
        or not covered(row)
    ]
    return {
        "version": VERSION, "implementation_sha256": version_sha256(),
        "scope": "all-physical-lines-and-adjacent-promotional-pairs",
        "input_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "lines_checked": line_no,
        "complete": True, "strong_count": sum(not hit["accounted_for"] for hit in hits), "hits": hits,
    }


def _hit(
    line: int, start: int, end: int, value: str, routes: list[str],
    authorizations: set[tuple[int, int, str]],
) -> dict[str, Any]:
    value_hash = hashlib.sha256(value.encode("utf-8")).hexdigest()
    return {
        "line": line, "offset": start, "end": end, "text": value,
        "text_sha256": value_hash, "routes": routes,
        "accounted_for": (start, end, value_hash) in authorizations,
    }
