"""Local host entry point. The host supplies semantic judgments as bounded replies."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

import ad_decision_policy
import ad_review_protocol
import apply_decisions
import book_profile
import export_outputs
import finalize_ad_decisions
import init_job_root
import make_ad_decisions
import normalize_layout
import parse_structure
import preprocess
import publish_result
import reading_evidence
import scan_ads
import scan_blocked
import scan_identity
import scan_titles
import verify
from common import (
    WorkspacePathError,
    _PathTransactionLock,
    _manifest_source_path,
    _resolve_in_validated_workspace,
    load_jsonl,
    load_jsonl_for_run,
    load_manifest,
    read_utf8,
    recover_workspace_transactions,
    resolve_in_workspace,
    resolve_workspace_paths,
    sha256_file,
    workspace_for_source,
    workspace_transaction_lock,
    write_json,
    write_jsonl,
)


SCHEMA = "cml.workflow.v2"
REPLY_SCHEMA = "cml.reply.v2"
V1 = "versions/v1_preprocessed.txt"
V2 = "versions/v2_ads_removed.txt"
V5 = "versions/v5_layout_final.txt"
CANDIDATES = "candidates/ads_pages"
DRAFT = "decisions/ads_decisions.draft.jsonl"
MERGED = "decisions/ads_agent_reviews.jsonl"
FORMAL = "decisions/ads_decisions.jsonl"
REVIEW_MANIFEST = "candidates/ads_review_pages/manifest.json"
RESPONSES = "decisions/ads_agent_reviews/pages"
PROFILE = "meta/book_profile.json"
PROFILE_REPLY = "meta/workflow_profile_reply.json"
DISCOVERY = "meta/workflow_discovery.json"
USER_REVIEW = "meta/workflow_user_review.json"
REQUEST = "meta/workflow_request.json"
CONFIG = "meta/workflow_config.json"
REPORTS = {"titles": "3_titles", "blocked": "4_blocked_words"}
MAX_REPLY_BYTES = 1024 * 1024
TOKEN_RE = re.compile(r"[0-9a-f]{64}")


class WorkflowError(ValueError):
    """A named protocol error safe to return to a host."""


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise WorkflowError("invalid_arguments")


def digest(value: Any) -> str:
    return ad_review_protocol.canonical_sha256(value)


def output(kind: str, workspace: Path | None = None, request: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
    return {
        "schema": SCHEMA, "kind": kind, "workspace": str(workspace) if workspace else None,
        "request_id": request["request_id"] if request else None, "next_action": None, **fields,
    }


def absolute(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("an absolute path is required")
    return path


def strict_object(path: Path, limit: int = MAX_REPLY_BYTES) -> dict[str, Any]:
    return publish_result._strict_json_file(path, max_bytes=limit, label="workflow document")


def path_for(workspace: Path, relative: str, *, write: bool = False) -> Path:
    return resolve_in_workspace(workspace, relative, role="write" if write else "read")


def _lookup(workspace: Path, relative: str, *, write: bool = False) -> Path:
    """Path checks within a poll already validated by read_request, before any writes."""
    return _resolve_in_validated_workspace(workspace.resolve(), relative, "write" if write else "read", (), ())


def stage(manifest: dict[str, Any], name: str) -> dict[str, Any]:
    return manifest["stages"][name]


def read_request(workspace: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    request = strict_object(path_for(workspace, REQUEST))
    fields = {key: value for key, value in request.items() if key != "request_id"}
    if (
        request.get("schema") != SCHEMA or request.get("request_id") != digest(fields)
        or request.get("source_id") != publish_result.source_id(manifest)
    ):
        raise WorkflowError("request_binding_invalid")
    return request


def _task(workspace: Path, request: dict[str, Any], action: str, binding: Any, **fields: Any) -> dict[str, Any]:
    token = digest([SCHEMA, str(workspace), request["request_id"], action, binding])
    return {"type": action, "token": token, **fields}


def _profile_task(workspace: Path, request: dict[str, Any]) -> dict[str, Any]:
    source = path_for(workspace, V1)
    text = read_utf8(source)
    structure = scan_identity.load_bound_structure(source, path_for(workspace, "meta/chapters.json"))
    locators = structure["locators"]
    indices = sorted({0, len(locators) // 4, len(locators) // 2, 3 * len(locators) // 4, len(locators) - 1})
    samples = []
    seen: set[str] = set()
    for index in indices:
        if 0 <= index < len(locators):
            entry = locators[index]
            start, end = entry["start_offset"], entry["end_offset"]
            for left, right in ((start, min(end, start + 540)), (max(start, end - 420), end)):
                excerpt = text[left:right]
                if excerpt and excerpt not in seen:
                    seen.add(excerpt)
                    samples.append({"id": f"s{len(samples) + 1}", "title": entry.get("title"), "text": excerpt})
    fields = {
        **dict.fromkeys(book_profile.PROFILE_STRING_LIMITS, "string"),
        **dict.fromkeys(book_profile.PROFILE_ARRAY_LIMITS, "string[]"),
        "rename_verified": "boolean",
    }
    return _task(workspace, request, "profile", digest(samples), samples=samples, profile_fields=fields)


def _discovery_identity(workspace: Path, profile: Path) -> str:
    return digest([sha256_file(_lookup(workspace, V1)), sha256_file(profile), scan_identity.build_scan_rule_pack("ads")])


def _discovery(workspace: Path) -> dict[str, Any] | None:
    path = _lookup(workspace, DISCOVERY, write=True)
    if not path.is_file():
        return None
    plan = strict_object(path)
    if plan.get("source_binding") != _discovery_identity(workspace, _lookup(workspace, PROFILE)):
        return None
    return plan


def _residual_task(
    workspace: Path, request: dict[str, Any], manifest: dict[str, Any], discovery: dict[str, Any],
) -> dict[str, Any] | None:
    verification = stage(manifest, "6_verify")
    if verification.get("status") != "blocked" or len(discovery.get("rounds", [])) >= 2:
        return None
    report = strict_object(path_for(workspace, verification["report"]), 8 * MAX_REPLY_BYTES)
    independent = report.get("independent_residual_scan", {})
    if not independent.get("strong_count"):
        return None
    source = read_utf8(path_for(workspace, V1))
    run = stage(manifest, "2_ads").get("active_run_id")
    operations = load_jsonl_for_run(path_for(workspace, "logs/operations.jsonl"), run) if run else []
    original, issues = verify.replay_operations(source, operations)
    if issues or original is None:
        return None
    # A layout transformation without an exact source map cannot create deletion authority.
    if run and (original != read_utf8(path_for(workspace, V2)) or original != read_utf8(path_for(workspace, V5))):
        return None
    hits = reading_evidence.residual_origins(source, original, operations, independent)
    if not hits:
        return None
    fingerprint = digest([(item["start"], item["end"], item["text"]) for item in hits])
    if fingerprint in discovery.get("rounds", []):
        return None
    readings = reading_evidence.windows(source, [(h["start"], h["end"], h["id"]) for h in hits])
    return _task(
        workspace, request, "residual_review", [verification.get("run_id") or report["run_id"], fingerprint, digest(readings)],
        items=hits, readings=readings, evidence_id=fingerprint, remaining_rounds=2 - len(discovery.get("rounds", [])),
    )


def _page_file(workspace: Path, number: int, *, write: bool = False) -> Path:
    return path_for(workspace, f"{RESPONSES}/page_{number:04d}.jsonl", write=write)


def _review_response_paths(workspace: Path, entries: list[dict[str, Any]]) -> dict[int, Path]:
    # All names are generated below a single, validated parent. Bind protected
    # file identities once per poll, including when the first receipt is absent.
    checked = workspace.resolve()
    directory = _resolve_in_validated_workspace(checked, RESPONSES, "write", (), ())
    protected = [checked / "manifest.json", checked / "versions/v0_original.txt", _manifest_source_path(checked)]
    identities = [p.stat() for p in protected if p is not None and p.exists()]
    paths = {}
    for entry in entries:
        number = entry["page_number"]
        if type(number) is not int or number < 1 or number in paths:
            raise WorkflowError("invalid_review_page_number")
        path = directory / f"page_{number:04d}.jsonl"
        if path in protected:
            raise WorkspacePathError(f"review page conflicts with a protected input: {path}")
        try:
            info = path.lstat()
        except FileNotFoundError:
            paths[number] = path
            continue
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise WorkspacePathError(f"review page must be a regular file: {path}")
        if any(os.path.samestat(info, original) for original in identities):
            raise WorkspacePathError(f"review page conflicts with a protected input: {path}")
        paths[number] = path
    return paths


def _page_current(path: Path, attestation: dict[str, Any]) -> bool:
    try:
        with path.open(encoding="utf-8") as stream:
            return json.loads(stream.readline(4096)) == attestation
    except (FileNotFoundError, ValueError):
        return False


def _user_review(workspace: Path, manifest_sha: str) -> dict[str, Any] | None:
    path = _lookup(workspace, USER_REVIEW, write=True)
    if not path.is_file():
        return None
    result = strict_object(path)
    return result if result.get("projection_sha256") == manifest_sha else None


def _review_task(
    workspace: Path, request: dict[str, Any], projection: dict[str, Any],
    manifest_sha: str, entry: dict[str, Any],
) -> dict[str, Any]:
    page = _lookup(workspace, entry["file"])
    if sha256_file(page) != entry["sha256"]:
        raise WorkflowError("review_projection_stale")
    payload = strict_object(page, ad_review_protocol.HARD_PAGE_BYTES)
    number = entry["page_number"]
    later = {item for row in projection["pages"][number:] for item in row["candidate_ids"]}
    candidate_groups = {
        candidate_id: group for group in projection["review_groups"]
        for candidate_id in group["member_candidate_ids"]
    }
    items: dict[str, Any] = {}
    for record in payload["records"]:
        if record["record_type"] != "candidate_occurrences":
            raise WorkflowError("review_projection_requires_rebuild")
        candidate_id = record["candidate_id"]
        plan = record.get("segment_identity")
        group = candidate_groups[candidate_id]
        item = items.setdefault(candidate_id, {
            "id": candidate_id, "suggestion": record["system_suggestion"],
            "can_request_delete": record["can_request_delete"],
            "scope": "only_segment" if plan else "whole",
            "plan": "segment" if plan else None, "decision_required": candidate_id not in later,
            "group": group["review_group_id"], "can_group_delete": group["delete_group_allowed"],
            "occurrences": [],
        })
        for occurrence in record["occurrences"]:
            item["occurrences"].append({
                "id": str(occurrence["ordinal"]), "before": occurrence["context_before"],
                "text": occurrence["original_preview"], "after": occurrence["context_after"],
                "line": occurrence["physical_line"], "location": occurrence["location"],
                "truncated": occurrence["original_truncated"],
                "blockers": occurrence.get("delete_blockers", []),
                **{k: occurrence[k] for k in ("layout_evidence", "group_line") if k in occurrence},
                **{
                    field: occurrence[field] for field in ("keep_text_preview", "delete_text_preview", "after_text_preview")
                    if field in occurrence
                },
            })
    return _task(
        workspace, request, "review", [manifest_sha, entry["sha256"], number],
        page=number, pages=len(projection["pages"]), items=list(items.values()),
    )


def _attach_reading(workspace: Path, task: dict[str, Any], discovery: dict[str, Any]) -> dict[str, Any]:
    """Deliver overlapping risky passages once. The submission token covers the exact evidence shown."""
    prior = discovery.get("residuals", [])
    selected = [
        (item, occ) for item in task["items"] for occ in item["occurrences"]
        if prior or "previous_reason" in item or "distant_narrative_context" in occ["blockers"] or (
            item["can_request_delete"] and "layout_evidence" not in occ
            and (item["plan"] or occ["truncated"] or max(len(occ["before"]), len(occ["after"])) >= 160)
        )
    ]
    if not selected:
        return task
    report = make_ad_decisions.parse_ads_scan_report(_lookup(workspace, "report/ads_scan_report.json"))
    source = reading_evidence.bound_text(read_utf8(_lookup(workspace, V1)), report["input_sha256"])
    candidates = {c["candidate_id"]: c for c in scan_identity.load_validated_pages(workspace, report)}
    spans = []
    for item, occ in selected:
        anchor = candidates[item["id"]]["anchors"][int(occ["id"])-1]
        start, end = anchor["offset"], anchor["end"]
        reason = next((row for row in reversed(prior) if row["start"] <= start and end <= row["end"]), None)
        if reason:
            occ["residual"] = {"verdict": reason["verdict"], "reason": reason["reason"]}
        if (reason or "previous_reason" in item or "distant_narrative_context" in occ["blockers"]
                or (item["can_request_delete"] and "layout_evidence" not in occ)):
            spans.append((start, end, item["id"] + "/" + occ["id"]))
    if spans:
        retry = any("previous_reason" in item for item in task["items"])
        task["readings"] = reading_evidence.windows(source, spans, 1800 if retry else reading_evidence.RADIUS)
        task["token"] = digest([task["token"], report["input_sha256"], task["readings"], prior])
    return task


def _next(workspace: Path, request: dict[str, Any], manifest: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    if not publish_result.source_matches_v0(workspace, manifest):
        return "publish", None
    pre = stage(manifest, "0_preprocess").get("status")
    if pre in {"blocked", "failed"}:
        return "publish", None
    if pre != "done":
        return "preprocess", None
    if stage(manifest, "1_parse_structure").get("status") != "done":
        return "structure", None
    if request["report_only"]:
        action = _next_report(request, manifest, V1)
        return action or "publish", None
    profile = _lookup(workspace, PROFILE, write=True)
    if not profile.is_file():
        return "profile", _profile_task(workspace, request)
    discovery = _discovery(workspace)
    if discovery is None:
        samples = _profile_task(workspace, request)["samples"]
        return "discover", _task(
            workspace, request, "discover", [_discovery_identity(workspace, profile), digest(samples)],
            samples=samples,
        )
    ads = stage(manifest, "2_ads")
    rule_sha = digest(scan_identity.build_scan_rule_pack("ads"))
    if ads.get("status") == "pending" or ads.get("scan_rule_pack_sha256") != rule_sha:
        return "scan", None
    scan = make_ad_decisions.parse_ads_scan_report(_lookup(workspace, "report/ads_scan_report.json"))
    if scan["scan_config"].get("discovery_literals", []) != discovery["literals"]:
        return "scan", None
    profile_identity = scan_identity.build_profile_identity(profile)
    if (
        ads.get("status") == "candidates_ready"
        or ads.get("draft_rule_pack_sha256") != digest(scan_identity.build_draft_rule_pack())
        or any(ads.get(field) != value for field, value in profile_identity.items())
    ):
        return "draft", None
    projection_path = _lookup(workspace, REVIEW_MANIFEST)
    projection = strict_object(projection_path, 8 * MAX_REPLY_BYTES)
    manifest_sha = sha256_file(projection_path)
    if (
        projection["scan_id"] != ads.get("scan_id")
        or manifest_sha != ads.get("review_pages_manifest_sha256")
    ):
        return "draft", None
    response_paths = _review_response_paths(workspace, projection["pages"])
    for entry in projection["pages"]:
        path = response_paths[entry["page_number"]]
        if not _page_current(path, ad_review_protocol.page_attestation(projection, manifest_sha, entry)):
            task = _review_task(workspace, request, projection, manifest_sha, entry)
            return "review", _attach_reading(workspace, task, discovery)
    response = _user_review(workspace, manifest_sha)
    if response is not None:
        for entry in projection["pages"]:
            number = entry["page_number"]
            prior_sha = response["prior_pages"].get(str(number))
            if prior_sha is None or sha256_file(response_paths[number]) != prior_sha:
                continue
            task = _review_task(workspace, request, projection, manifest_sha, entry)
            selected = {row["candidate_id"]: row for row in response["requests"]}
            task["items"] = [item for item in task["items"] if item["id"] in selected]
            task["user_requests"] = []
            for item in task["items"]:
                row = selected[item["id"]]
                if "previous_reason" in row:
                    item["previous_reason"] = row["previous_reason"]
                else:
                    task["user_requests"].append(row)
            task["token"] = digest([task["token"], response["request_sha256"], prior_sha])
            return "review", _attach_reading(workspace, task, discovery)
    bundle_sha = ad_review_protocol.review_bundle_sha256(workspace)
    if ads.get("status") == "draft_decisions_ready" or ads.get("review_bundle_sha256") != bundle_sha:
        return "compile", None
    if ads.get("formal_by_verdict", {}).get("uncertain", 0):
        return "publish", None
    if ads.get("status") == "formal_decisions_ready":
        return "apply", None
    report = _next_report(request, manifest, V2)
    if report:
        return report, None
    layout = stage(manifest, "5_layout")
    if (
        layout.get("status") != "done" or layout.get("config_sha256") != digest(request["config"])
        or manifest.get("current_head") != V5
    ):
        return "layout", None
    if stage(manifest, "6_verify").get("status") == "pending":
        return "verify", None
    residual = _residual_task(workspace, request, manifest, discovery)
    if residual is not None:
        return "residual_review", residual
    return "publish", None


def _next_report(request: dict[str, Any], manifest: dict[str, Any], version: str) -> str | None:
    # A titles scan invalidates downstream stages, including blocked words.
    for report, stage_name in REPORTS.items():
        if report not in request["reports"]:
            continue
        data = stage(manifest, stage_name)
        if data.get("status") not in {"done", "candidates_ready"} or str(data.get("input")).replace("\\", "/") != version:
            return report
    return None


def _publication_key(request: dict[str, Any], manifest: dict[str, Any]) -> str:
    inputs = {
        name: value.get("run_id") for name, value in manifest["stages"].items()
        if name != "7_export"
    }
    # Keep the v2 key for successful and ordinary stopped deliveries.
    return digest([request["request_id"], inputs, manifest.get("current_head"), False])


def _pause_key(workspace: Path, request: dict[str, Any], manifest: dict[str, Any]) -> str:
    # A rejected compilation commits no stage. Bind its uncommitted replies and
    # compiler separately, including candidate files superseded by the draft stage.
    scan = make_ad_decisions.read_ads_scan_report(workspace)
    inputs = [
        DRAFT, "report/ad_decision_draft_report.json", "report/ads_scan_report.json",
        *(entry["file"] for entry in scan["pages"]["manifest"]),
    ]
    _, paths, _ = resolve_workspace_paths(workspace, reads={name: name for name in inputs})
    return digest([
        request["request_id"], manifest, sha256_file(Path(finalize_ad_decisions.__file__)),
        ad_review_protocol.review_bundle_sha256(workspace),
        [sha256_file(paths[name]) for name in inputs],
    ])


def _compile_pause(workspace: Path, request: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any] | None:
    root = publish_result.default_delivery_root(manifest)
    latest = publish_result.book_root_for(root, manifest) / publish_result.LATEST_NAME
    if not latest.is_file():
        return None
    receipt = publish_result.read_current_receipt(workspace, manifest, _pause_key(workspace, request, manifest))
    if receipt and receipt["status"] == "needs_review" and (receipt["reason"] or {}).get("code") == "second_review_required":
        return receipt
    return None


def _terminal(
    workspace: Path, request: dict[str, Any], manifest: dict[str, Any], *, preview: dict[str, Any] | None = None,
) -> dict[str, Any]:
    receipt = publish_result.run(
        workspace, requested_formats=request["formats"] or None,
        config_path=path_for(workspace, CONFIG) if request["formats"] else None,
        publication_key=_pause_key(workspace, request, manifest) if preview else _publication_key(request, manifest),
        report_only=request["report_only"], second_review_required=preview is not None, risk_preview=preview,
    )
    return output("terminal", workspace, request, next_action=receipt["next_action"], receipt=receipt,
                  **_chapter_notice(workspace, request, manifest, receipt))


def _chapter_notice(workspace: Path, request: dict[str, Any], manifest: dict[str, Any], receipt: dict | None) -> dict:
    if "titles" not in request["reports"] or not receipt or receipt["status"] not in {"completed", "report_only"}:
        return {}
    titles = stage(manifest, "3_titles")
    report = strict_object(_lookup(workspace, titles["report"]), 8 * MAX_REPLY_BYTES)
    if report["scan_id"] != titles["scan_id"]:
        raise WorkflowError("stale_chapter_report")
    alerts = report["summary"].get("chapter_alerts")
    return {"chapter_alerts": alerts} if alerts and alerts["total"] else {}


def _reopen_judgments(workspace: Path, verdict: str, binding: str) -> bool:
    projection = path_for(workspace, REVIEW_MANIFEST)
    entries = strict_object(projection, 8 * MAX_REPLY_BYTES)["pages"]
    selected = [
        {"candidate_id": row["candidate_id"], "previous_reason": row["reason"]}
        for path in _review_response_paths(workspace, entries).values()
        for row in load_jsonl(path)
        if row.get("record_type") == "candidate_verdict" and row.get("verdict") == verdict
        and row.get("review_owner", "agent") == "agent"
    ]
    if selected:
        _queue_recheck(workspace, projection, selected, binding)
        return True
    elif verdict == "delete":
        raise WorkflowError("deletion_recheck_not_available")
    return False


def _retry_once(workspace: Path, manifest: dict[str, Any]) -> bool:
    """The combined profile path can revisit agent-only ambiguity once per projection."""
    proof = _lookup(workspace, PROFILE_REPLY, write=True)
    if not proof.is_file() or "literals" not in strict_object(proof):
        return False
    projection = sha256_file(_lookup(workspace, REVIEW_MANIFEST))
    if _user_review(workspace, projection) is not None:
        return False
    return _reopen_judgments(workspace, "uncertain", digest(["expand", projection, manifest["source"]]))


def advance(workspace: Path, *, retry_agent: bool = False, recheck_deletions: bool = False) -> dict[str, Any]:
    with workspace_transaction_lock(workspace):
        recover_workspace_transactions(workspace, _lock_held=True)
        if recheck_deletions:
            receipt = status(workspace).get("receipt") or {}
            reason = receipt.get("reason") or {}
            if not reason.get("preview") or reason["code"] not in {"second_review_required", "verification_blocked"}:
                raise WorkflowError("deletion_recheck_not_available")
            _reopen_judgments(workspace, "delete", digest(["recheck_deletions", receipt["delivery_dir"]]))
        elif retry_agent:
            manifest = load_manifest(workspace)
            request = read_request(workspace, manifest)
            action, _ = _next(workspace, request, manifest)
            ads = stage(manifest, "2_ads")
            if (action == "publish" and not request["report_only"] and ads.get("formal_by_verdict", {}).get("uncertain")
                    and publish_result.source_matches_v0(workspace, manifest)):
                _reopen_judgments(workspace, "uncertain", digest(["retry_agent", ads["review_bundle_sha256"]]))
            elif action == "compile":
                paused = _compile_pause(workspace, request, manifest)
                if paused and paused["reason"]["preview"]["unresolved_agent"]:
                    _reopen_judgments(workspace, "uncertain", digest(["retry_agent", paused["delivery_dir"]]))
        return _advance_locked(workspace)


def _advance_locked(workspace: Path) -> dict[str, Any]:
    seen: set[str] = set()
    while True:
        manifest = load_manifest(workspace)
        request = read_request(workspace, manifest)
        action, task = _next(workspace, request, manifest)
        if task is not None:
            return output("task", workspace, request, next_action=action, task=task)
        if action in seen:
            raise WorkflowError("no_progress")
        seen.add(action)
        if action == "publish":
            if (not request["report_only"] and stage(manifest, "2_ads").get("formal_by_verdict", {}).get("uncertain")
                    and publish_result.source_matches_v0(workspace, manifest) and _retry_once(workspace, manifest)):
                continue
            return _terminal(workspace, request, manifest)
        if action == "preprocess":
            preprocess.run(Path(manifest["source"]["path"]), str(workspace))
        elif action == "structure":
            parse_structure.run(workspace)
        elif action == "scan":
            discovery = _discovery(workspace)
            literals = tuple(discovery["literals"]) if discovery is not None else ()
            scan_ads.run(workspace, V1, "candidates/ads.jsonl", 12, 300,
                         scan_ads.MAX_ANCHORS_PER_CANDIDATE, discovery_literals=literals)
        elif action == "draft":
            make_ad_decisions.run(workspace, CANDIDATES, DRAFT, PROFILE, True)
        elif action == "compile":
            cached = _compile_pause(workspace, request, manifest)
            if cached:
                return output("terminal", workspace, request, next_action=cached["next_action"], receipt=cached)
            try:
                finalize_ad_decisions.run(workspace, CANDIDATES, MERGED, DRAFT, FORMAL)
            except finalize_ad_decisions.SecondReviewRequired as error:
                if error.preview["unresolved_agent"] and _retry_once(workspace, manifest):
                    continue
                return _terminal(workspace, request, manifest, preview=error.preview)
        elif action == "apply":
            apply_decisions.run(workspace, "ads", V1, FORMAL, V2, "2_ads")
        elif action == "titles":
            scan_titles.run(workspace, V1 if request["report_only"] else V2, "candidates/titles.jsonl")
        elif action == "blocked":
            scan_blocked.run(workspace, V1 if request["report_only"] else V2, "candidates/blocked.jsonl", 300)
        elif action == "layout":
            normalize_layout.run(workspace, V2, V5, path_for(workspace, CONFIG))
        elif action == "verify":
            verify.run(workspace, "ads", V1, "auto", FORMAL, False)
        else:
            raise WorkflowError("unknown_workflow_action")


def start(source: Path, formats: list[str] | None, reports: list[str] | None, report_only: bool, config: Path | None) -> dict[str, Any]:
    if not source.is_absolute() or source.suffix.casefold() != ".txt":
        raise WorkflowError("source_must_be_absolute_txt")
    if report_only and (not reports or formats):
        raise WorkflowError("report_only_requires_reports_without_formats")
    requested = [] if report_only else list(export_outputs.normalize_requested_formats(formats))
    settings = normalize_layout.load_config(config)
    with _PathTransactionLock("workflow-source", source):
        workspace = workspace_for_source(source)
        if not (workspace / "manifest.json").is_file():
            workspace = preprocess.run(source, str(workspace))
        with workspace_transaction_lock(workspace):
            recover_workspace_transactions(workspace, _lock_held=True)
            manifest = load_manifest(workspace)
            fields = {
                "schema": SCHEMA, "source_id": publish_result.source_id(manifest),
                "formats": requested, "reports": sorted(set(reports or []) | (set() if report_only else {"titles"})),
                "report_only": report_only, "config": settings,
            }
            request = {"request_id": digest(fields), **fields}
            write_json(path_for(workspace, CONFIG, write=True), settings)
            write_json(path_for(workspace, REQUEST, write=True), request)
            return _advance_locked(workspace)


def _keys(row: Any, required: set[str], optional: set[str] | None = None) -> None:
    if not isinstance(row, dict) or not required <= set(row) <= required | (optional or set()):
        raise WorkflowError("unexpected_or_missing_reply_fields")


def _reason(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 640:
        raise WorkflowError("invalid_reason")
    return value.strip()


def _profile_response(workspace: Path, task: dict[str, Any], reply: dict[str, Any], reply_sha: str) -> None:
    _keys(reply, {"schema", "token", "action", "profile", "references"}, {"discoveries"})
    try:
        profile = book_profile.validate_book_profile(reply["profile"])
    except ValueError as error:
        raise WorkflowError("invalid_profile_fields") from error
    samples = {sample["id"]: sample["text"] for sample in task["samples"]}
    refs = reply["references"]
    if (
        not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in samples for ref in refs)
        or len(set(refs)) != len(refs) or (profile and not refs)
    ):
        raise WorkflowError("invalid_profile_references")
    evidence = "\n".join(samples[ref] for ref in refs)
    if any(term not in evidence for term in book_profile.protection_terms(profile)):
        raise WorkflowError("profile_term_without_source_reference")
    profile.setdefault("rename_verified", False)
    proof = {"token": task["token"], "reply_sha256": reply_sha, "profile": profile}
    if "discoveries" in reply:
        proof["literals"] = _observed_literals(task, reply["discoveries"])
    write_json(path_for(workspace, PROFILE_REPLY, write=True), proof)
    write_json(path_for(workspace, PROFILE, write=True), profile)
    if "literals" in proof:
        _save_discovery(workspace, proof)


def _observed_literals(task: dict[str, Any], items: Any) -> list[str]:
    if not isinstance(items, list) or len(items) > 16:
        raise WorkflowError("discovery_limit")
    sources = {sample["id"]: sample["text"] for sample in task["samples"]}
    literals = set()
    for row in items:
        _keys(row, {"sample_id", "literal", "kind", "reason"})
        literal = row["literal"]
        reference = row["sample_id"]
        _reason(row["reason"])
        if (
            row["kind"] not in ("named_destination", "repeated_phrase", "promotion_template")
            or not isinstance(literal, str) or not 3 <= len(literal) <= 64
            or not isinstance(reference, str) or literal not in sources.get(reference, "")
            or not literal.strip() or "\n" in literal or "\r" in literal
        ):
            raise WorkflowError("discovery_requires_observed_literal")
        literals.add(literal)
    return sorted(literals)


def _save_discovery(workspace: Path, proof: dict[str, Any]) -> None:
    write_json(path_for(workspace, DISCOVERY, write=True), {
        "source_binding": _discovery_identity(workspace, path_for(workspace, PROFILE)),
        "literals": proof["literals"], "rounds": [],
        "token": proof["token"], "reply_sha256": proof["reply_sha256"],
    })


def _discovery_response(workspace: Path, task: dict[str, Any], reply: dict[str, Any], reply_sha: str) -> None:
    _keys(reply, {"schema", "token", "action", "items"})
    _save_discovery(workspace, {
        "literals": _observed_literals(task, reply["items"]), "token": task["token"], "reply_sha256": reply_sha,
    })


def _residual_response(workspace: Path, task: dict[str, Any], reply: dict[str, Any]) -> None:
    _keys(reply, {"schema", "token", "action", "items"})
    if not isinstance(reply["items"], list):
        raise WorkflowError("residual_review_items_must_be_array")
    items = {item["id"]: item for item in task["items"]}
    judged = set()
    for row in reply["items"]:
        _keys(row, {"id", "verdict", "reason"})
        if row["id"] not in items or row["id"] in judged or row["verdict"] not in ("delete", "keep", "uncertain"):
            raise WorkflowError("invalid_residual_review")
        _reason(row["reason"])
        judged.add(row["id"])
    if judged != set(items):
        raise WorkflowError("residual_review_coverage")
    plan = _discovery(workspace)
    if plan is None:
        raise WorkflowError("discovery_binding_stale")
    unseen = sorted(set(plan["literals"]) | {
        line.strip() for item in items.values() for line in item["text"].splitlines() if line.strip()
    })
    if len(unseen) > 32:
        raise WorkflowError("residual_discovery_limit")
    plan["literals"] = unseen
    plan.setdefault("residuals", []).extend(
        {"start": items[row["id"]]["start"], "end": items[row["id"]]["end"],
         "verdict": row["verdict"], "reason": _reason(row["reason"])} for row in reply["items"]
    )
    plan["rounds"].append(task["evidence_id"])
    write_json(path_for(workspace, DISCOVERY, write=True), plan)


def _make_review_rows(
    workspace: Path, task: dict[str, Any], reply: dict[str, Any], reply_sha: str,
) -> list[dict[str, Any]]:
    _keys(reply, {"schema", "token", "action", "items"})
    if not isinstance(reply["items"], list):
        raise WorkflowError("review_items_must_be_array")
    mapping: dict[str, dict[str, Any]] = {}
    for row in reply["items"]:
        _keys(
            row, {"id", "occurrences"},
            {"verdict", "confidence", "reason", "scope", "plan", "basis_type", "conflict", "owner"},
        )
        identifier = row["id"]
        if not isinstance(identifier, str) or identifier in mapping:
            raise WorkflowError("duplicate_or_invalid_candidate_id")
        mapping[identifier] = row
    if set(mapping) != {item["id"] for item in task["items"]}:
        raise WorkflowError("review_page_candidate_coverage")
    candidates = {}
    if any(item["decision_required"] for item in task["items"]):
        report = make_ad_decisions.parse_ads_scan_report(_lookup(workspace, "report/ads_scan_report.json"))
        candidates = {item["candidate_id"]: item for item in scan_identity.load_validated_pages(workspace, report)}
    projection_path = _lookup(workspace, REVIEW_MANIFEST)
    projection = strict_object(projection_path, 8 * MAX_REPLY_BYTES)
    entry = projection["pages"][task["page"] - 1]
    attestation = ad_review_protocol.page_attestation(projection, sha256_file(projection_path), entry)
    rows = [attestation, {"record_type": "workflow_submission", "token": task["token"], "reply_sha256": reply_sha}]
    requested = {row["candidate_id"]: row["verdict"] for row in task.get("user_requests", [])}
    # Reject cross-page conflicts before receipt, while the final page is still editable.
    deletions = {key for key, row in mapping.items() if row.get("verdict") == "delete"}
    earlier = [
        page for page in projection["pages"][:task["page"] - 1]
        if deletions.intersection(page["candidate_ids"])
    ]
    if earlier and any(
        row.get("record_type") == "occurrence_conflict" and row.get("candidate_id") in deletions
        for path in _review_response_paths(workspace, earlier).values()
        for row in load_jsonl(path)
    ):
        raise WorkflowError("split_or_keep_occurrence_conflict")
    if "user_requests" in task:
        # A correction replaces only the requested judgments, not the rest of their page.
        rows.extend(
            previous for previous in load_jsonl(_page_file(workspace, task["page"]))
            if previous["record_type"] in {"candidate_verdict", "occurrence_conflict"}
            and previous["candidate_id"] not in mapping
        )
    for item in task["items"]:
        row = mapping[item["id"]]
        ids = [occurrence["id"] for occurrence in item["occurrences"]]
        if row["occurrences"] != ids:
            raise WorkflowError("review_page_occurrence_coverage")
        if "conflict" in row:
            rows.append({
                "record_type": "occurrence_conflict", "candidate_id": item["id"],
                "reason": _reason(row["conflict"]),
            })
        if not item["decision_required"]:
            if set(row) - {"id", "occurrences", "conflict"}:
                raise WorkflowError("decision_precedes_last_occurrence_page")
            continue
        candidate = candidates[item["id"]]
        verdict = row.get("verdict")
        confidence = row.get("confidence")
        if verdict not in ("keep", "delete", "uncertain"):
            raise WorkflowError("invalid_verdict")
        intent = requested.get(item["id"])
        if intent == "uncertain" and verdict != "uncertain":
            raise WorkflowError("user_deferred_this_occurrence")
        if intent == "keep" and verdict == "delete":
            raise WorkflowError("user_requested_keep")
        if type(confidence) not in (int, float) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
            raise WorkflowError("invalid_confidence")
        reason = _reason(row.get("reason"))
        record = {
            "record_type": "candidate_verdict", "candidate_id": item["id"],
            "candidate_fingerprint": candidate["candidate_fingerprint"], "review_group_id": item["group"],
            "verdict": verdict, "confidence": confidence, "reason": reason,
        }
        if verdict == "delete":
            # The bound page records the preflight of the entire candidate.
            # Neither formal compilation nor application trusts this hint.
            allowed = item["can_request_delete"] is True
            if "conflict" in row:
                raise WorkflowError("split_or_keep_occurrence_conflict")
            if item["scope"] == "only_segment":
                if row.get("scope") != "only_segment" or row.get("plan") != "segment" or not allowed:
                    raise WorkflowError("segment_delete_is_not_authorized")
                record.update(splice_strategy="exact_segment", edit_plan_id=candidate["edit_plan"]["edit_plan_id"])
            elif not allowed or row.get("scope", "whole") != "whole" or "plan" in row:
                raise WorkflowError("whole_delete_is_not_authorized")
            else:
                record["splice_strategy"] = "remove_paragraph"
        elif "scope" in row or "plan" in row:
            raise WorkflowError("non_delete_has_splice_selection")
        if verdict == "keep" and "basis_type" in row:
            occurrences = ad_decision_policy.validate_candidate_occurrences(candidate)
            try:
                record["keep_basis"] = ad_decision_policy.normalize_keep_basis({
                    "schema": ad_decision_policy.KEEP_BASIS_SCHEMA, "type": row["basis_type"],
                    "reviewed_occurrences": occurrences, "note": reason,
                    "occurrence_coverage_sha256": ad_decision_policy.occurrence_coverage_sha256(occurrences),
                }, candidate)
            except ValueError as error:
                raise WorkflowError("invalid_keep_basis") from error
        elif "basis_type" in row:
            raise WorkflowError("non_keep_has_keep_basis")
        if verdict == "uncertain":
            record["blocking_reasons"] = [reason]
            owner = row.get("owner", "user" if intent in ("keep", "uncertain") else "agent")
            if owner not in ("agent", "user"):
                raise WorkflowError("invalid_review_owner")
            if owner == "agent" and intent in ("keep", "uncertain"):
                raise WorkflowError("user_decision_cannot_be_reassigned")
            record["review_owner"] = owner
        elif "owner" in row:
            raise WorkflowError("only_uncertain_has_review_owner")
        if verdict == "keep" and item["suggestion"] == "delete" and "keep_basis" not in record:
            raise WorkflowError("keep_basis_required")
        rows.append(record)
    return rows


def _replayed(workspace: Path, token: str, reply_sha: str) -> bool:
    profile = path_for(workspace, PROFILE_REPLY, write=True)
    receipts = [strict_object(profile)] if profile.is_file() else []
    discovery = path_for(workspace, DISCOVERY, write=True)
    if discovery.is_file():
        receipts.append(strict_object(discovery))
    pages = path_for(workspace, RESPONSES, write=True)
    for page in pages.glob("page_*.jsonl"):
        with page.open(encoding="utf-8") as stream:
            stream.readline(4096)
            line = stream.readline(4096)
        if line:
            row = json.loads(line)
            if row.get("record_type") == "workflow_submission":
                receipts.append(row)
    for old in receipts:
        if old.get("token") == token:
            if old.get("reply_sha256") != reply_sha:
                raise WorkflowError("task_already_has_different_response")
            if "profile" in old and not path_for(workspace, PROFILE, write=True).is_file():
                write_json(path_for(workspace, PROFILE, write=True), old["profile"])
            if "profile" in old and "literals" in old and not discovery.is_file():
                _save_discovery(workspace, old)
            return True
    return False


def _write_review_response(workspace: Path, number: int, records: list[dict[str, Any]]) -> None:
    # submit holds the transaction lock and validated the manifest in read_request.
    target = _lookup(workspace, f"{RESPONSES}/page_{number:04d}.jsonl", write=True)
    if target.exists():
        # Preserve the old judgment for audit. Only the current bound page is executable.
        archive = path_for(workspace, f"decisions/ads_agent_reviews/history/{sha256_file(target)}.jsonl", write=True)
        if not archive.is_file():
            write_jsonl(archive, load_jsonl(target))
    write_jsonl(target, records)


def _archive_extra_pages(workspace: Path, page_count: int) -> None:
    directory = _lookup(workspace, RESPONSES, write=True)
    expected = {f"page_{number:04d}.jsonl" for number in range(1, page_count + 1)}
    for path in directory.glob("page_*.jsonl"):
        if path.name not in expected:
            destination = path_for(workspace, f"decisions/ads_agent_reviews/history/{sha256_file(path)}.jsonl", write=True)
            if not destination.exists():
                write_jsonl(destination, load_jsonl(path))
            path.unlink()


def submit(workspace: Path, input_path: Path) -> dict[str, Any]:
    reply = strict_object(input_path)
    token = reply.get("token")
    if reply.get("schema") != REPLY_SCHEMA or not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        raise WorkflowError("invalid_reply_schema_or_token")
    reply_sha = digest(reply)
    with workspace_transaction_lock(workspace):
        recover_workspace_transactions(workspace, _lock_held=True)
        manifest = load_manifest(workspace)
        request = read_request(workspace, manifest)
        action, task = _next(workspace, request, manifest)
        if task is None or task["token"] != token:
            if _replayed(workspace, token, reply_sha):
                return _advance_locked(workspace)
            raise WorkflowError("stale_or_foreign_task")
        reply_action = reply.get("action")
        if action == "profile" and reply_action == action:
            _profile_response(workspace, task, reply, reply_sha)
        elif action == "discover" and reply_action == action:
            _discovery_response(workspace, task, reply, reply_sha)
        elif action == "residual_review" and reply_action == action:
            _residual_response(workspace, task, reply)
        elif action == "review" and reply_action == action:
            _write_review_response(workspace, task["page"], _make_review_rows(workspace, task, reply, reply_sha))
            _archive_extra_pages(workspace, task["pages"])
        elif action == "review" and reply_action == "split":
            _keys(reply, {"schema", "token", "action", "id", "groups"})
            if reply["id"] not in {item["id"] for item in task["items"]}:
                raise WorkflowError("split_candidate_not_in_task")
            if "user_requests" in task:
                raise WorkflowError("partial_review_cannot_replace_projection")
            scan_ads.split_occurrences(workspace, stage(manifest, "2_ads")["scan_id"], reply["id"], reply["groups"])
        else:
            raise WorkflowError("reply_action_not_valid_for_task")
        return _advance_locked(workspace)


def context(workspace: Path, token: str, identifier: str, level: str, cursor: int) -> dict[str, Any]:
    manifest = load_manifest(workspace)
    request = read_request(workspace, manifest)
    action, task = _next(workspace, request, manifest)
    if action not in {"review", "residual_review"} or task is None or token != task["token"] or cursor < 0:
        raise WorkflowError("stale_or_foreign_task")
    candidate_id, _, occurrence_id = identifier.partition("/")
    if candidate_id not in {item["id"] for item in task["items"]}:
        raise WorkflowError("context_candidate_not_in_task")
    report = make_ad_decisions.read_ads_scan_report(workspace)
    if action == "residual_review":
        hit = next(item for item in task["items"] if item["id"] == candidate_id)
        occurrence_id = occurrence_id or "1"
        candidate = {"anchors": [{"offset": hit["start"], "end": hit["end"],
                                  "line": hit["source_line"], "original": hit["text"]}]}
    else:
        candidate = next(
            item for item in scan_identity.load_validated_pages(workspace, report) if item["candidate_id"] == candidate_id
        )
    source_path = path_for(workspace, V1)
    text = reading_evidence.bound_text(read_utf8(source_path), report["input_sha256"])
    if level == "related":
        anchors = candidate["anchors"][cursor : cursor + 8]
        details = [
            {"id": str(index), "line": anchor["line"],
             "before": text[max(0, anchor["offset"] - 180) : anchor["offset"]],
             "text": anchor["original"][:400], "after": text[anchor["end"] : anchor["end"] + 180]}
            for index, anchor in enumerate(anchors, cursor + 1)
        ]
        next_cursor = cursor + len(anchors) if cursor + len(anchors) < len(candidate["anchors"]) else None
    else:
        if not occurrence_id.isdecimal() or not 1 <= int(occurrence_id) <= len(candidate["anchors"]):
            raise WorkflowError("invalid_context_occurrence")
        anchor = candidate["anchors"][int(occurrence_id) - 1]
        left, right = max(0, anchor["offset"] - 800), min(len(text), anchor["end"] + 800)
        if level == "chapter":
            structure = scan_identity.load_bound_structure(source_path, path_for(workspace, "meta/chapters.json"))
            locator = scan_ads.chapter_lookup(structure["locators"], anchor["offset"])
            if locator is not None:
                left, right = locator["start_offset"], locator["end_offset"]
            left, right, next_cursor = reading_evidence.chapter_slice(left, right, anchor["offset"], anchor["end"], cursor)
        elif level == "paragraph":
            left = min(right, left + cursor)
            next_cursor = cursor + 3000 if left + 3000 < right else None
        else:
            raise WorkflowError("invalid_context_level")
        selected = text[left:min(right, left + 3000)]
        details = [{"id": occurrence_id, "text": selected}]
    return output(
        "task", workspace, request, next_action=action,
        task={"type": "context", "token": token, "id": identifier, "items": details,
              "next_cursor": next_cursor, "reference": digest([token, identifier, level, cursor, details])},
    )


def status(workspace: Path) -> dict[str, Any]:
    manifest = load_manifest(workspace)
    request = read_request(workspace, manifest)
    if any((workspace / ".runs").glob("*")):
        return output("status", workspace, request, next_action="resume", blocker="transaction_recovery_pending")
    action, task = _next(workspace, request, manifest)
    receipt = None
    if action == "publish":
        receipt = publish_result.read_current_receipt(workspace, manifest, _publication_key(request, manifest))
    elif action == "compile":
        receipt = _compile_pause(workspace, request, manifest)
    if receipt and receipt["reason"]:
        action = receipt["reason"]["code"]
    return output("status", workspace, request, next_action=action, task=task, receipt=receipt,
                  **_chapter_notice(workspace, request, manifest, receipt))


def _queue_recheck(workspace: Path, projection: Path, requests: list[dict[str, Any]], request_sha: str) -> None:
    affected = {row["candidate_id"] for row in requests}
    selected = [
        entry
        for entry in strict_object(projection, 8 * MAX_REPLY_BYTES)["pages"]
        if affected.intersection(entry["candidate_ids"])
    ]
    pages = {str(number): sha256_file(path) for number, path in _review_response_paths(workspace, selected).items()}
    write_json(path_for(workspace, USER_REVIEW, write=True), {
        "request_sha256": request_sha, "projection_sha256": sha256_file(projection),
        "requests": requests, "prior_pages": pages,
    })


def import_review(workspace: Path, input_path: Path) -> dict[str, Any]:
    # Only the current delivery's machine-bound exception list can be imported.
    from build_review_html import validate_review_request

    with workspace_transaction_lock(workspace):
        recover_workspace_transactions(workspace, _lock_held=True)
        manifest = load_manifest(workspace)
        request = read_request(workspace, manifest)
        raw = strict_object(input_path)
        projection = path_for(workspace, REVIEW_MANIFEST)
        manifest_sha = sha256_file(projection)
        try:
            imported = validate_review_request(workspace, raw)
            ad_review_protocol.review_bundle_sha256(workspace)
        except (OSError, ValueError) as error:
            raise WorkflowError("review_request_stale_or_invalid") from error
        imported_sha = digest(raw)
        prior = _user_review(workspace, manifest_sha)
        if prior:
            action, task = _next(workspace, request, manifest)
            if prior.get("request_sha256") == imported_sha:
                if task is not None:
                    return output("task", workspace, request, next_action=action, task=task)
                raise WorkflowError("review_request_already_consumed")
            if task is not None:
                raise WorkflowError("review_request_pending")
        _queue_recheck(workspace, projection, imported, imported_sha)
        action, task = _next(workspace, request, manifest)
        if task is None:
            raise WorkflowError("review_request_has_no_bound_page")
        return output("task", workspace, request, next_action=action, task=task)


def second_review(workspace: Path, page: int, reply: dict[str, Any] | None = None) -> dict[str, Any]:
    """Blind comparison only. Local files cannot authenticate an independent reviewer."""
    with workspace_transaction_lock(workspace):
        current = status(workspace)
        if current["next_action"] != "second_review_required":
            raise WorkflowError("no_pending_second_review")
        manifest = load_manifest(workspace)
        request = read_request(workspace, manifest)
        report = make_ad_decisions.read_ads_scan_report(workspace)
        source = reading_evidence.bound_text(read_utf8(_lookup(workspace, V1)), report["input_sha256"])
        # Include retained candidates too, so the first verdict cannot be inferred from membership.
        candidates = scan_identity.load_validated_pages(workspace, report)
        positions = [
            (candidate["candidate_id"], i, anchor)
            for candidate in candidates
            for i, anchor in enumerate(candidate["anchors"], 1)
        ]
        size = 12
        if not 1 <= page <= math.ceil(len(positions) / size):
            raise WorkflowError("invalid_second_review_page")
        selected = positions[(page-1)*size:page*size]
        keys = {f"{key}/{i}": a for key, i, a in selected}
        segments = {
            f"{candidate['candidate_id']}/{i}": preview["delete_text"]
            for candidate in candidates if candidate.get("edit_plan")
            for i, preview in enumerate(ad_decision_policy.edit_plan_preview(candidate), 1)
            if f"{candidate['candidate_id']}/{i}" in keys
        }
        readings = reading_evidence.windows(source, [(a["offset"], a["end"], k) for k, a in keys.items()])
        task = _task(workspace, request, "second_review",
                     [_pause_key(workspace, request, manifest), page, digest(readings), segments],
                     page=page, pages=math.ceil(len(positions) / size), ids=list(keys),
                     readings=readings, segment_targets=segments)
        if reply is None:
            return output("task", workspace, request, next_action="second_review", task=task)
        _keys(reply, {"token", "items"})
        if reply["token"] != task["token"] or not isinstance(reply["items"], list):
            raise WorkflowError("invalid_second_review")
        for row in reply["items"]:
            _keys(row, {"id", "verdict", "reason"})
            _reason(row["reason"])
            if row["verdict"] not in ("delete", "keep", "uncertain"):
                raise WorkflowError("invalid_verdict")
        if [row["id"] for row in reply["items"]] != list(keys):
            raise WorkflowError("incomplete_second_review")
        projection = strict_object(_lookup(workspace, REVIEW_MANIFEST), 8 * MAX_REPLY_BYTES)
        first = {row["candidate_id"]: row["verdict"]
                 for path in _review_response_paths(workspace, projection["pages"]).values()
                 for row in load_jsonl(path) if row["record_type"] == "candidate_verdict"}
        differences = [row["id"] for row in reply["items"] if row["verdict"] != first[row["id"].split("/")[0]]]
        target = path_for(workspace, f"meta/observations/{task['token']}.json", write=True)
        if target.exists() and strict_object(target) != reply:
            raise WorkflowError("observation_already_recorded")
        write_json(target, reply)
        return output("observation", workspace, request, next_action="second_review_required",
                      authorized=False, differences=differences, page=page, pages=task["pages"])


def main() -> int:
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init_parser = commands.add_parser("init")
    init_parser.add_argument("--job-root", type=absolute, required=True)
    inputs_parser = commands.add_parser("inputs", help="List direct TXT inputs after the reader confirms")
    inputs_parser.add_argument("--job-root", type=absolute, required=True)
    start_parser = commands.add_parser("start")
    start_parser.add_argument("--source", type=absolute, required=True)
    start_parser.add_argument("--format", dest="formats", choices=export_outputs.ALL_FORMATS, action="append")
    start_parser.add_argument("--report", dest="reports", choices=tuple(REPORTS), action="append")
    start_parser.add_argument("--report-only", action="store_true")
    start_parser.add_argument("--config", type=absolute)
    for name in ("status", "resume", "submit", "context", "import-review", "second-review"):
        command = commands.add_parser(name)
        command.add_argument("--workspace", type=absolute, required=True)
        if name in {"submit", "import-review"}:
            command.add_argument("--input", type=absolute, required=True)
        elif name == "second-review":
            command.add_argument("--page", type=int, required=True)
            command.add_argument("--input", type=absolute)
        elif name == "resume":
            mode = command.add_mutually_exclusive_group()
            mode.add_argument("--retry-agent", action="store_true", help="Reopen unresolved agent judgments only")
            mode.add_argument("--recheck-deletions", action="store_true", help="Reconsider proposed removals after a scope stop")
        elif name == "context":
            command.add_argument("--task", required=True)
            command.add_argument("--id", required=True)
            command.add_argument("--level", choices=("paragraph", "chapter", "related"), required=True)
            command.add_argument("--cursor", type=int, default=0)
    try:
        args = parser.parse_args()
        name = args.command
        if name == "init":
            ready = init_job_root.run(args.job_root)
            ready.pop("schema")
            result = output("ready", next_action="place_input", **ready)
        elif name == "inputs":
            directory, files = init_job_root.list_inputs(args.job_root)
            action = "place_input" if not files else "start" if len(files) == 1 else "choose_input"
            result = output("status", next_action=action, input_dir=str(directory),
                            inputs=[{"name": path.name, "path": str(path)} for path in files])
        elif name == "start":
            result = start(args.source, args.formats, args.reports, args.report_only, args.config)
        else:
            workspace = args.workspace.resolve()
            if name == "resume":
                result = advance(workspace, retry_agent=args.retry_agent, recheck_deletions=args.recheck_deletions)
            elif name == "status":
                result = status(workspace)
            elif name == "submit":
                result = submit(workspace, args.input)
            elif name == "context":
                result = context(workspace, args.task, args.id, args.level, args.cursor)
            elif name == "second-review":
                result = second_review(workspace, args.page, strict_object(args.input) if args.input else None)
            else:
                result = import_review(workspace, args.input)
    except WorkflowError as error:
        result = output("error", reason=str(error), next_action="check_current_request")
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
        # A lower-level exception can contain a source fragment or a private path.
        result = output(
            "error", reason="operation_rejected", error_type=type(error).__name__,
            next_action="status_or_resume",
        )
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n")
    if result["kind"] == "error":
        return 1
    if result["kind"] == "terminal":
        return result["receipt"]["exit_code"]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
