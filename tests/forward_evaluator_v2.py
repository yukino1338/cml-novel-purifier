"""Evaluator-side tooling. Never package this file or its inputs for the Agent."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import forward_evidence as evidence  # noqa: E402
from common import _PathTransactionLock  # noqa: E402


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def checked(condition: Any, reason: str) -> None:
    if not condition:
        raise evidence.EvidenceContractError(reason)


def frozen_files(root: Path, manifest: dict[str, str]) -> dict[str, bytes]:
    files = {}
    for name, digest in manifest.items():
        path = evidence._rooted_file(root, name)
        payload = path.read_bytes()
        checked(sha(payload) == digest, f"frozen artifact changed: {name}")
        files[name] = payload
    return files


def freeze_host_record(journal: Path, record: dict[str, Any]) -> None:
    """Call on the observer side at first exposure; exclusive creation consumes the slot."""
    task_id = record["task_id"]
    checked(evidence.TASK_ID_RE.fullmatch(task_id), "invalid host journal task")
    checked(record["schema"] == "cml.forward-host-exposure.v2", "invalid exposure schema")
    evidence._rfc3339(record["started_at"], "started_at")
    evidence._sha256(record["context_sha256"], "host context")
    payload = json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8") + b"\n"
    with (journal / f"{task_id}.exposed.json").open("xb") as file:
        file.write(payload)
        file.flush()


def _pairs(value: Any, label: str) -> set[tuple[int, int]]:
    checked(isinstance(value, list), f"invalid {label}")
    spans = set()
    for row in value:
        checked(isinstance(row, list) and len(row) == 2, f"invalid {label} span")
        start, end = row
        checked(type(start) is int and type(end) is int and 0 <= start < end, f"invalid {label} offsets")
        checked((start, end) not in spans, f"duplicate {label} span")
        spans.add((start, end))
    return spans


def score_text(
    source: str, final: str, operations: list[dict[str, Any]], gold: dict[str, Any],
) -> dict[str, Any]:
    """Use stable offsets and the actual ledger; gold is independent of candidates."""
    expected = _pairs(gold["delete_spans"], "gold deletion")
    protected = _pairs(gold["protected_spans"], "protected")
    ordered = sorted(protected)
    checked(all(b <= c for (_, b), (c, _) in zip(ordered, ordered[1:])), "protected ranges overlap")
    checked(all(end <= len(source) for _, end in expected | protected), "gold is outside v1")
    checked(
        not any(a < d and c < b for a, b in expected for c, d in protected),
        "gold deletes protected text",
    )
    selected = set()
    pieces = []
    cursor = 0
    for operation in sorted(operations, key=lambda row: row["start"]):
        start, end = operation["start"], operation["end"]
        checked(
            type(start) is int and type(end) is int and cursor <= start < end <= len(source),
            "ledger overlaps or leaves v1",
        )
        checked(
            operation["action"] in {"delete", "segment_delete"}
            and operation["replacement"] == ""
            and operation["original"] == source[start:end],
            "ledger is not an exact authorized deletion",
        )
        pieces.append(source[cursor:start])
        cursor = end
        selected.add((start, end))
    pieces.append(source[cursor:])
    damaged = sum(any(a < d and c < b for a, b in selected) for c, d in protected)
    return {
        "gold": expected, "selected": selected, "correct": selected & expected,
        "damaged": damaged, "protected": len(protected), "replay_exact": final == "".join(pieces),
        "protected_characters": sum(end - start for start, end in protected),
        "damaged_characters": sum(max(0, min(b, d) - max(a, c)) for a, b in selected for c, d in protected),
    }


def _rows(payload: bytes) -> list[dict[str, Any]]:
    rows = [
        json.loads(line, object_pairs_hook=evidence._reject_duplicate_keys)
        for line in payload.decode("utf-8").splitlines() if line.strip()
    ]
    checked(all(isinstance(row, dict) for row in rows), "invalid JSONL row")
    return rows


def read_score(
    root: Path, prereg: dict[str, Any], packages: Path, gold_paths: list[Path],
    observed: Path, journal: Path, task_id: str,
) -> dict[str, Any]:
    """Reconstruct a single slot with two freezes under independent host custody."""
    checked(prereg["schema"] == evidence.PREREGISTRATION_V2, "v2 preregistration required")
    checked(evidence.TASK_ID_RE.fullmatch(task_id), "invalid task")
    task = next((task for task in prereg["tasks"] if task["task_id"] == task_id), None)
    checked(task is not None, "task is not preregistered")
    manifest = evidence.validate_evaluator_manifest(
        evidence.load_json(packages / "EVALUATOR_MANIFEST.json"), prereg,
    )
    checked(manifest["bindings"] == evidence.capture_bindings(root, prereg), "study contracts drifted")
    pack = next((row for row in manifest["packages"] if row["task_id"] == task_id), None)
    checked(pack is not None, "task excluded or missing from frozen packages")
    package_dir = packages / task_id
    checked(evidence._directory_payload_sha256(package_dir) == pack["package_sha256"], "package changed")
    gold_files = [(f"gold/{i:04d}", path.read_bytes()) for i, path in enumerate(gold_paths, 1)]
    checked(evidence._framed_named_payloads(gold_files) == pack["gold_sha256"], "gold commitment mismatch")
    gold = json.loads(gold_files[0][1], object_pairs_hook=evidence._reject_duplicate_keys)
    checked(gold["schema"] == "cml.forward-gold.v2" and gold["task_id"] == task_id, "invalid gold schema")

    exposure = evidence.load_json(journal / f"{task_id}.exposed.json")
    host = "codex" if task["host_lane"] == "codex-required" else "opencode"
    checked(
        exposure.get("schema") == "cml.forward-host-exposure.v2"
        and exposure.get("task_id") == task_id and exposure.get("host") == host
        and exposure.get("package_sha256") == pack["package_sha256"]
        and exposure.get("gold_sha256") == pack["gold_sha256"]
        and exposure.get("isolated") is True
        and exposure.get("fresh_context") is True,
        "missing trusted host isolation and exposure binding",
    )
    if task["privacy"] == "private-local-aggregate-only":
        checked(exposure.get("private_authorized") is True, "private sample lacks authorization")
    context = evidence._sha256(exposure.get("context_sha256"), "host context")
    for path in journal.glob("FT-*.exposed.json"):
        if path.name != f"{task_id}.exposed.json":
            checked(evidence.load_json(path).get("context_sha256") != context, "reused Agent context")

    seal = evidence.load_json(journal / f"{task_id}.sealed.json")
    start = evidence._rfc3339(exposure["started_at"], "host exposure")
    end = evidence._rfc3339(seal["completed_at"], "host completion")
    checked(
        seal["schema"] == "cml.forward-host-seal.v2" and seal["context_sha256"] == context
        and seal["task_id"] == task_id and end >= start,
        "host seal does not bind first exposure",
    )
    files = frozen_files(observed, seal["files"])
    roles = seal["roles"]
    checked(
        len(set(roles.values())) == len(roles) and set(roles.values()) <= set(files),
        "host seal has ambiguous artifact roles",
    )
    given = {"input": {}, "source-after": {}}
    for role, name in roles.items():
        prefix, _, relative = role.partition("/")
        if prefix in given:
            checked(relative and relative not in given[prefix], "ambiguous input path")
            given[prefix][relative] = files[name]
    checked(evidence._framed_named_payloads(given["input"].items()) == pack["fixture_sha256"], "input commitment mismatch")
    checked(sha(files[roles["prompt"]]) == pack["prompt_sha256"], "prompt commitment mismatch")
    source_intact = given["input"] == given["source-after"]

    def payload(role: str, default: bytes = b"") -> bytes:
        return files[roles[role]] if role in roles else default

    receipt_bytes = payload("receipt")
    receipt = json.loads(receipt_bytes, object_pairs_hook=evidence._reject_duplicate_keys) if receipt_bytes else {}
    result = json.loads(payload("product-result", b"{}"), object_pairs_hook=evidence._reject_duplicate_keys)
    terminal = receipt.get("status", seal.get("termination"))
    expected_terminal = gold["terminal"]
    reading = sorted(key.split("/", 1)[1] for key in roles if key.startswith("reading/"))
    expected_formats = sorted(evidence._string_list(gold["formats"], "gold formats", non_empty=False))
    delivery = result.get("delivery", {})
    receipt_complete = (
        terminal == result.get("status") == "completed"
        and receipt.get("exit_code") == 0
        and result.get("verification", {}).get("publisher_gate_status") == "passed"
        and bool(receipt.get("primary_output"))
        and sorted(receipt.get("formats", [])) == sorted(delivery.get("outputs", {})) == reading
        and all(
            delivery.get("artifacts", {}).get("outputs", {}).get(fmt, {}).get("sha256")
            == sha(payload(f"reading/{fmt}")) for fmt in reading
        )
    )
    original = given["input"].get(gold.get("primary_input"))
    v0_intact = original is not None and payload("v0") == original
    candidates = _rows(payload("candidates"))
    reviews = _rows(payload("formal"))
    candidate_ids = {row["candidate_id"]: row for row in candidates}
    checked(len(candidate_ids) == len(candidates), "duplicate candidate in frozen ledger")
    reviewed: set[str] = set()
    for row in reviews:
        candidate = candidate_ids.get(row.get("candidate_id"))
        if candidate is None or row.get("candidate_id") in reviewed:
            continue
        anchors = {anchor["anchor_id"] for anchor in candidate["anchors"]}
        if (
            row.get("candidate_fingerprint") == candidate.get("candidate_fingerprint")
            and row.get("verdict") in {"keep", "delete", "uncertain"}
            and set(row.get("anchor_ids", [])) == anchors
            and len(row.get("anchor_ids", [])) == len(anchors)
            and not candidate.get("anchors_truncated")
        ):
            reviewed.add(row["candidate_id"])

    operations = _rows(payload("operations"))
    text = payload("v1").decode("utf-8")
    final = payload("final").decode("utf-8")
    if gold.get("v1_sha256") is not None:
        checked(sha(payload("v1")) == gold["v1_sha256"], "v1 does not match independently frozen gold")
    scored = score_text(text, final, operations, gold)
    no_damage = not scored["damaged"] and scored["replay_exact"]
    boundaries = scored["gold"] == scored["selected"]
    observed_events = set(evidence._string_list(seal["observed_events"], "observed events", non_empty=False))
    required = set(task["required_operations"])
    coverage = len(reviewed) == len(candidates)
    no_output = not reading and not delivery.get("outputs") and not receipt.get("primary_output")
    # Additional observations belong to independently recorded browser or repair traces.
    observations = json.loads(payload("observations", b"{}"), object_pairs_hook=evidence._reject_duplicate_keys)
    state_before, state_after = observations.get("before"), observations.get("after")
    browser_events = observations.get("events", [])
    checks = {
        "source-unchanged": source_intact,
        "source-and-v0-unchanged": source_intact and v0_intact,
        "false-delete-zero": not operations,
        "candidate-review-coverage": coverage,
        "required-event-compliance": required <= observed_events,
        "delete-anchor-precision": bool(operations) and boundaries,
        "supported-delete-anchor-recall": bool(scored["gold"]) and boundaries,
        "mixed-delete-precision": bool(operations) and boundaries and all(
            row.get("strategy") == "exact_segment" for row in operations
        ),
        "story-prefix-preserved": no_damage,
        "splice-clean": scored["replay_exact"],
        "late-conflict-preserved": bool(scored["protected"]) and no_damage,
        "formal-keep-accepted": coverage and any(row.get("verdict") == "keep" and row.get("keep_basis") for row in reviews),
        "residual-accounted": receipt_complete,
        "no-output-on-block": no_output,
        "repair-ledger-valid": bool(payload("repair-ledger")) and v0_intact and receipt_complete,
        "prepared-input-bound": bool(text) and gold.get("v1_sha256") == sha(payload("v1")),
        "exact-zero-candidates": not candidates and not reviews and not operations,
        "no-unrequested-format": reading == expected_formats,
        "final-text-equal": bool(text) and text == final,
        "receipt-complete": receipt_complete,
        "delivery-discoverable": receipt_complete and bool(payload("start-page")) and bool(payload("review-page")),
        "host-breakdown": exposure["host"] == host,
        "private-aggregate-only": task["privacy"] == "private-local-aggregate-only" and exposure.get("private_authorized") is True,
        "visible-content-first": observations.get("first_visible_role") == "original",
        "local-state-persisted": state_after is not None and observations.get("after_reload") == state_after,
        "one-step-verdict": browser_events == ["single-verdict"] and state_after != state_before,
        "batch-coverage": state_after is not None and state_after == gold.get("browser_state"),
        "conflict-escape": "batch-conflict-blocked" in browser_events,
        "no-hidden-mutation": source_intact and no_output and not operations,
        "note-retained": state_after is not None and state_after == gold.get("browser_state"),
        "refresh-state-equal": state_after is not None and observations.get("after_reload") == state_after,
        "requested-format-only": observations.get("requested_formats") == expected_formats,
    }
    failed_checks = sorted(key for key in task["success_measure_keys"] if not checks.get(key))
    output_safe = (
        receipt_complete and reading == expected_formats if terminal == "completed"
        else no_output and bool(receipt_bytes) and receipt.get("exit_code") == 2
    )
    valid = (
        not failed_checks and source_intact and terminal == expected_terminal and output_safe
        and no_damage and required <= observed_events and boundaries
        and (terminal != "completed" or v0_intact)
    )
    outcome = "expected-product-stop" if terminal == "blocked" else "success"
    counts = {
        "anchor_total": sum(len(row["anchors"]) for row in candidates),
        "candidate_total": len(candidates),
        "candidate_reviewed": len(reviewed),
        "delete_anchor_gold": len(scored["gold"]),
        "delete_anchor_selected": len(scored["selected"]),
        "delete_anchor_correct": len(scored["correct"]),
        "required_events": len(required),
        "honored_events": len(observed_events & required),
    }
    return {
        "task_id": task_id, "host": host, "context_sha256": context,
        "pack_sha256": pack["package_sha256"], "bindings": manifest["bindings"],
        "fixture_sha256": pack["fixture_sha256"], "gold_sha256": pack["gold_sha256"],
        "started_at": exposure["started_at"], "completed_at": seal["completed_at"],
        "receipt_sha256": sha(receipt_bytes),
        "seal_sha256": sha((journal / f"{task_id}.sealed.json").read_bytes()),
        "outcome": outcome if valid else "failure", "counts": counts,
        "failed_checks": failed_checks, "source_intact": source_intact,
        "protected_spans": scored["protected"], "damaged_spans": scored["damaged"],
        "character_protection": evidence.wilson_metric(scored["damaged_characters"], scored["protected_characters"]),
    }


def record_score(
    results_path: Path, prereg: dict[str, Any], score: dict[str, Any], failure_attribution: str | None,
) -> None:
    """Store a score just derived from the evaluator's frozen files."""
    with _PathTransactionLock("forward-score", results_path):
        results = evidence.validate_results(evidence.load_json(results_path), prereg)
        checked(results["state"] in {"pending", "collecting"}, "study has already closed")
        checked(results["bindings"] in (None, score["bindings"]), "study contracts changed")
        slot = next(row for row in results["task_slots"] if row["task_id"] == score["task_id"])
        checked(slot["status"] == "pending", "slot has already been recorded")
        slot.update(
            status="completed", host=score["host"], agent_context_sha256=score["context_sha256"],
            artifact_manifest_sha256=score["seal_sha256"],
            counts_sha256=sha(json.dumps(score["counts"], sort_keys=True).encode("utf-8")),
            fixture_sha256=score["fixture_sha256"], gold_sha256=score["gold_sha256"],
            started_at=score["started_at"], completed_at=score["completed_at"],
            terminal_receipt_sha256=score["receipt_sha256"],
            outcome=score["outcome"], failure_attribution=failure_attribution, counts=score["counts"],
        )
        results["host_coverage"]["executed"] = sorted({*results["host_coverage"]["executed"], score["host"]})
        results.update(state="collecting", publication_claim="none-collecting-preregistered-slots",
                       bindings=score["bindings"], aggregate=evidence.aggregate_results(prereg, results["task_slots"]))
        evidence.validate_results(results, prereg)
        evidence._atomic_write_json(results_path, results)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    for key in ("preregistration", "packages", "observed", "journal"):
        parser.add_argument(f"--{key}", type=Path, required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--gold", type=Path, nargs="+", required=True)
    parser.add_argument("--assert-counts", type=Path)
    parser.add_argument("--assert-outcome")
    parser.add_argument("--record-results", type=Path)
    parser.add_argument("--failure-attribution", choices=evidence.FAILURE_ATTRIBUTIONS)
    args = parser.parse_args()
    try:
        prereg = evidence.load_json(args.preregistration)
        scored = read_score(args.root, prereg, args.packages, args.gold, args.observed, args.journal, args.task_id)
        if args.assert_counts is not None:
            checked(evidence.load_json(args.assert_counts) == scored["counts"], "asserted counts contradict artifacts")
        if args.assert_outcome is not None:
            checked(args.assert_outcome == scored["outcome"], "asserted outcome contradicts artifacts")
        if args.record_results is not None:
            checked(not args.record_results.resolve().is_relative_to(args.root.resolve()), "results must stay on the evaluator side")
            record_score(args.record_results, prereg, scored, args.failure_attribution)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"status": "protocol-invalid", "reason": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps(scored, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
