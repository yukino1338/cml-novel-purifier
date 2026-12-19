"""Compare actual product stages with a deterministic oracle on synthetic books."""

from __future__ import annotations

import hashlib
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter, process_time
from typing import Any


VERSE = "春潮接暮色，疏灯照小舟。"
SCRIPT = "请访问 https://station{:03d}.example.org/updates 获取后续。"
V1 = "versions/v1_preprocessed.txt"
V2 = "versions/v2_ads_removed.txt"
FORMAL = "decisions/ads_decisions.jsonl"
DRAFT = "decisions/ads_decisions.draft.jsonl"
MERGED = "decisions/ads_agent_reviews.jsonl"


def synthetic(case: str, seed: int) -> tuple[str, str, list[str]]:
    rng = random.Random(seed)
    count, size = {
        "zero": (0, 2000), "short": (3, 12_000), "verse": (0, 5000),
        "dense-100k": (8, 100 * 1024), "dense-1m": (40, 1024 * 1024),
        "late-conflict": (24, 240_000),
    }[case]
    lines = ["第一章 海风"]
    body = ["".join(rng.choices("春河映山月书廊远林照星舟岸墨衣微灯心野藤藤清柳雾窗夜岸云海石", k=38)) + "。" for _ in range(max(3, size // 115))]
    gold = [SCRIPT.format(index % 6 if case == "late-conflict" else index) for index in range(count)]
    for index, value in enumerate(body):
        if index in {len(body) // 3, 2 * len(body) // 3}:
            lines.append("第二章 江桥" if index == len(body) // 3 else "第三章 鱼灯")
        lines.append(value)
        if index < len(gold):
            if case == "late-conflict" and index == 18:
                lines.extend(("她拾起一张纸条，纸条上写着：", gold[index], "这张纸条是案中的物证。"))
            else:
                lines.append(gold[index])
        if case == "verse" and index % 5 == 0:
            lines.append(VERSE)
    text = "\n".join(lines) + "\n"
    expected = []
    for index, line in enumerate(lines):
        if line not in gold or index > 0 and lines[index - 1].endswith("纸条上写着："):
            expected.append(line)
    return text, "\n".join(expected) + "\n", gold


def run(engine: Path, case: str, seed: int) -> dict[str, Any]:
    sys.path.insert(0, str(engine / "scripts"))
    import ad_decision_policy
    import ad_review_protocol
    import apply_decisions
    import benchmark_scan
    import common
    import finalize_ad_decisions
    import make_ad_decisions
    import normalize_layout
    import parse_structure
    import preprocess
    import publish_result
    import scan_ads
    import scan_identity
    import verify

    text, expected, gold = synthetic(case, seed)
    actual_before = text.encode("utf-8")
    steps: dict[str, float] = {}
    read_bytes = response_bytes = mechanical = short_ids = calls = resumed = 0
    start, cpu = perf_counter(), process_time()

    def timed(key: str, function, *args, **kwargs):
        nonlocal calls
        then = perf_counter()
        try:
            return function(*args, **kwargs)
        finally:
            calls += 1
            steps[key] = steps.get(key, 0) + perf_counter() - then

    with tempfile.TemporaryDirectory(prefix="cml-replay-") as directory:
        root = Path(directory)
        source = root / "海风.txt"
        source.write_bytes(actual_before)
        workspace = timed("preprocess", preprocess.run, source, encoding="utf-8")
        timed("structure", parse_structure.run, workspace)
        common.write_json(workspace / "meta/book_profile.json", {"genre": "悬疑", "rename_verified": False})
        report = timed("scan", scan_ads.run, workspace, V1, "candidates/ads.jsonl", 12, 300, 120)
        candidates = scan_identity.load_validated_pages(workspace, report)
        modern = (engine / "scripts/workflow.py").is_file()

        def eligible(anchor: dict[str, Any]) -> bool:
            return (
                anchor["original"] in gold
                and not text[max(0, anchor["offset"] - 40):anchor["offset"]].rstrip().endswith("纸条上写着：")
            )

        if modern and case == "late-conflict":
            conflicts = [
                item for item in candidates
                if {eligible(anchor) for anchor in item["anchors"]} == {False, True}
            ]
            if conflicts:
                item, = conflicts
                partition = [
                    [str(i) for i, anchor in enumerate(item["anchors"], 1) if eligible(anchor) == expected]
                    for expected in (True, False)
                ]
                report = timed("split", scan_ads.split_occurrences, workspace, report["scan_id"], item["candidate_id"], partition)
                candidates = scan_identity.load_validated_pages(workspace, report)
            if not any(anchor["original"] in gold and not eligible(anchor) for item in candidates for anchor in item["anchors"]):
                raise RuntimeError("the protected occurrence was not presented for a keep decision")
        by_id = {item["candidate_id"]: item for item in candidates}
        timed("draft_projection", make_ad_decisions.run, workspace, "candidates/ads_pages", DRAFT, "meta/book_profile.json", True)
        manifest_path = workspace / "candidates/ads_review_pages/manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest_sha = common.sha256_file(manifest_path)
        request = None
        if modern:
            import workflow

            config = normalize_layout.load_config(None)
            fields = {
                "schema": workflow.SCHEMA, "source_id": publish_result.source_id(common.load_manifest(workspace)),
                "formats": ["txt"], "reports": [], "report_only": False, "config": config,
            }
            request = {"request_id": workflow.digest(fields), **fields}
        group_ids = {
            name: group["review_group_id"]
            for group in manifest["review_groups"] for name in group["member_candidate_ids"]
        }
        last_page = {
            name: page["page_number"]
            for page in manifest["pages"] for name in page["candidate_ids"]
        }
        if not modern:
            read_bytes += len(manifest_path.read_bytes())
        unresolved = 0
        for entry in manifest["pages"]:
            number = entry["page_number"]
            page_data = (workspace / entry["file"]).read_bytes()
            if modern:
                task = timed("host_projection", workflow._review_task, workspace, request, manifest, manifest_sha, entry)
                read_bytes += len(json.dumps(task, ensure_ascii=False).encode("utf-8"))
                short_ids += len(task["items"]) + sum(len(item["occurrences"]) for item in task["items"])
            else:
                read_bytes += len(page_data)
                mechanical += 5
            receipt = {
                "record_type": "page_attestation", "schema": ad_review_protocol.REVIEW_ATTESTATION_SCHEMA,
                "page_number": number, "page_sha256": entry["sha256"], "manifest_sha256": manifest_sha,
                "projection_set_sha256": manifest["projection_set_sha256"],
                "occurrence_coverage_sha256": entry["occurrence_coverage_sha256"],
            }
            rows = [receipt]
            for name in entry["candidate_ids"]:
                if last_page[name] != number:
                    continue
                candidate = by_id[name]
                anchors = candidate["anchors"]
                gold_count = sum(map(eligible, anchors))
                verdict = "delete" if gold_count and gold_count == len(anchors) else "uncertain" if gold_count else "keep"
                unresolved += verdict == "uncertain"
                row = {
                    "record_type": "candidate_verdict", "candidate_id": name, "review_group_id": group_ids[name],
                    "candidate_fingerprint": candidate["candidate_fingerprint"], "verdict": verdict,
                    "confidence": 0.99, "reason": "匿名合成样本确定性回放",
                }
                if verdict == "delete":
                    row["splice_strategy"] = "remove_paragraph"
                elif verdict == "uncertain":
                    row["blocking_reasons"] = ["需拆分不同叙事用途的位置"]
                else:
                    occurrences = ad_decision_policy.validate_candidate_occurrences(candidate)
                    row["keep_basis"] = {
                        "type": "narrative_context", "schema": ad_decision_policy.KEEP_BASIS_SCHEMA,
                        "note": "匿名样本的保留范围", "reviewed_occurrences": occurrences,
                        "occurrence_coverage_sha256": ad_decision_policy.occurrence_coverage_sha256(occurrences),
                    }
                mechanical += int(not modern) * (3 + (2 * len(anchors) + 1 if verdict == "keep" else 0))
                rows.append(row)
            payload = ad_review_protocol.jsonl_bytes(rows)
            response_bytes += len(payload)
            timed("page_commit", common.write_jsonl, workspace / entry["review_file"], rows)
            if number == 1:
                then = perf_counter()
                resumed = sum((workspace / page["review_file"]).is_file() for page in manifest["pages"])
                steps["resume_probe"] = perf_counter() - then
        timed("compile", finalize_ad_decisions.run, workspace, "candidates/ads_pages", MERGED, DRAFT, FORMAL)
        if not unresolved:
            timed("apply", apply_decisions.run, workspace, "ads", V1, FORMAL, V2, "2_ads")
            timed("layout", normalize_layout.run, workspace, "auto", "versions/v5_layout_final.txt", None)
            timed("verify", verify.run, workspace, "ads", V1, "auto", FORMAL, False)
        receipt = timed("publish", publish_result.run, workspace, delivery_root=root / "results")
        delivered = Path(receipt["primary_output"]).read_bytes() if receipt["primary_output"] else None
        source_intact = actual_before == source.read_bytes() == (workspace / "versions/v0_original.txt").read_bytes()
        expected_status = "needs_review" if not modern and case == "late-conflict" and unresolved else "completed"
        if (
            not source_intact or receipt["status"] != expected_status
            or expected_status == "completed" and delivered != expected.encode("utf-8")
        ):
            raise RuntimeError(f"replay mismatch: {case} observed {receipt['status']}, expected {expected_status}")
        return {
            "status": receipt["status"], "output_sha256": hashlib.sha256(delivered).hexdigest() if delivered is not None else None,
            "source_intact": source_intact, "input_sha256": hashlib.sha256(actual_before).hexdigest(),
            "input_bytes": len(actual_before), "candidates": len(candidates),
            "occurrences": manifest["occurrence_count"], "pages": len(manifest["pages"]),
            "agent_input_bytes": read_bytes, "serialized_reply_bytes": response_bytes,
            "mechanical_fields": mechanical, "short_identifier_fields": short_ids, "human_cases": unresolved,
            "workspace_bytes": sum(path.stat().st_size for path in workspace.rglob("*") if path.is_file()),
            "io_bytes": None, "tool_calls": calls, "host_decision_requests": len(manifest["pages"]),
            "retries": 0, "exceptions": 0, "same_request_resume_verified": False,
            "resume_seconds": steps["resume_probe"], "retained_pages_after_probe": resumed,
            "token_input": None, "token_cached_input": None, "token_output": None,
            "seconds": perf_counter() - start, "cpu_seconds": process_time() - cpu,
            "stage_seconds": steps, "peak_rss_bytes": benchmark_scan.peak_rss_bytes(),
            "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=engine, text=True).strip(),
            "engine": str(engine),
        }


if __name__ == "__main__":
    print(json.dumps(run(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])), ensure_ascii=False))
