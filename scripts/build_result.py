#!/usr/bin/env python3
"""Bind an agent's compact assertion draft to indexed evidence, verify, and export."""

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

import export_result
import verify_nanopubs


SEMANTIC_FIELDS = (
    "assertion", "claim_type", "predicate", "predicate_surface", "polarity",
    "modality", "confidence",
)
QUALIFIERS = ("scope", "population", "conditions", "comparator", "time", "location", "units", "other")
TABLE_FIGURE = re.compile(r"^(?:(?:figure|fig\.|table|图|表)\s*(?:[A-Z]?\d+[A-Z]?|[IVX]+))\b", re.I)


def nonempty(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be nonempty text")
    return value.strip()


def local_entity(text):
    key = " ".join(unicodedata.normalize("NFC", text).casefold().split())
    return {"text": text, "id": "local:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]}


def bind_evidence(spec, candidates, anchors):
    if not isinstance(spec, dict):
        raise ValueError("evidence items must be objects")
    candidate_id = nonempty(spec.get("candidate"), "candidate")
    if candidate_id not in candidates:
        raise ValueError(f"{candidate_id} is outside the indexed candidates")
    candidate = candidates[candidate_id]
    anchor = anchors[candidate["anchor_id"]]
    sentence = candidate["text"]
    start, end = candidate["start"], candidate["end"]
    if anchor["text"][start:end] != sentence or int(anchor["page"]) != candidate["page"]:
        raise ValueError(f"{candidate_id} index disagrees with its source anchor; rerun preparation")
    quote = nonempty(spec.get("quote", sentence), "quote")
    if quote not in sentence:
        raise ValueError(f"quote is not a contiguous substring of {candidate_id}; copy exact text or omit quote")
    support = spec.get("support", "direct")
    if support not in verify_nanopubs.SUPPORTS:
        raise ValueError("support must be direct, indirect or contradicts")
    covers = spec.get("covers")
    if not isinstance(covers, list) or not covers or not all(isinstance(x, str) and x.strip() for x in covers):
        raise ValueError("covers must list the roles this particular quote establishes")
    caption = TABLE_FIGURE.match(anchor["text"]) if anchor["kind"] in ("table", "figure") else None
    return candidate_id, {
        "anchor_id": anchor["anchor_id"],
        "page": candidate["page"],
        "quote": quote,
        "support": support,
        "covers": covers,
        "why_not_shorter": spec.get("why_not_shorter"),
        "fig_table_ref": spec.get("fig_table_ref", caption.group(0) if caption else None),
    }


def compile_claim(draft, ordinal, candidates, anchors, source):
    if not isinstance(draft, dict):
        raise ValueError("each claim must be an object")
    evidence_specs = draft.get("evidence")
    if not isinstance(evidence_specs, list) or not evidence_specs:
        raise ValueError("at least one evidence selector is required")
    bound = [bind_evidence(spec, candidates, anchors) for spec in evidence_specs]
    primary = next((cid for cid, item in bound if item["support"] == "direct"), bound[0][0])
    qualifiers = draft.get("qualifiers", {})
    if not isinstance(qualifiers, dict):
        raise ValueError("qualifiers must be an object")
    status = draft.get("status", "asserted")
    roles = {role for _, item in bound if item["support"] in ("direct", "indirect") for role in item["covers"]}
    if status == "asserted" and not {"subject", "predicate", "object"} <= roles:
        raise ValueError("supporting evidence must cover subject, predicate and object for an asserted claim")
    return {
        **{field: draft[field] for field in SEMANTIC_FIELDS},
        "id": draft.get("id", f"NP{ordinal:03d}"),
        "subject": local_entity(nonempty(draft.get("subject"), "subject")),
        "object": local_entity(nonempty(draft.get("object"), "object")),
        "qualifiers": dict.fromkeys(QUALIFIERS) | qualifiers,
        "source_candidate_id": primary,
        "derived_from": list(dict.fromkeys(cid for cid, _ in bound)),
        "evidence": [item for _, item in bound],
        "provenance": {
            "source_id": source["source_id"], "material_sha256": source["sha256"],
            "extraction": "agent_assertion_extraction",
        },
        "status": status,
        "conflict_group": draft.get("conflict_group"),
        "dup_of": draft.get("dup_of"),
    }


def build(args):
    work = args.work
    case = export_result.read_json(args.case)
    document = export_result.read_json(work / "case_seed.json")
    preparation = export_result.read_json(work / "parse_summary.json")
    draft = export_result.read_json(args.draft)
    if document["case_id"] != case["case_id"] or preparation["case_id"] != case["case_id"]:
        raise ValueError("case differs from preparation; use a fresh work directory")
    if preparation["status"] in ("failed", "no_text"):
        raise ValueError(preparation["status_reason"])
    if not isinstance(draft, dict) or not isinstance(draft.get("claims"), list):
        raise ValueError("draft must contain a claims array")
    source = document["source"]
    if export_result.sha256_file(Path(source["material_path"])) != source["sha256"]:
        raise ValueError("source SHA-256 changed after preparation; regenerate anchors")
    for key, value in draft.get("source_metadata", {}).items():
        if key in source and key not in {"source_id", "material_path", "sha256"}:
            if source[key] in (None, [], "unknown"):
                source[key] = value
            elif source[key] != value:
                raise ValueError(f"source_metadata.{key} differs from the declared source; record the conflict")
    findings = verify_nanopubs.Results()
    _, anchor_rows, candidate_rows = verify_nanopubs.load_inputs(work, findings)
    anchors = {row["anchor_id"]: row for row in anchor_rows}
    candidates = {row["candidate_id"]: row for row in candidate_rows}
    errors = []
    for ordinal, claim in enumerate(draft["claims"], 1):
        try:
            document["nanopublications"].append(compile_claim(claim, ordinal, candidates, anchors, source))
        except (TypeError, ValueError, KeyError) as exc:
            errors.append(f"claim {ordinal}: {exc}")
    if errors:
        raise ValueError("\n".join(errors))
    status = draft.get("status", "partial")
    reason = draft.get("status_reason")
    if status == "success" and preparation["status"] != "success":
        status = "partial"
        reason = " ".join(filter(None, [reason, preparation["status_reason"]]))
    document.update(status=status, status_reason=reason,
                    conflicts=draft.get("conflicts", []), uncertainties=draft.get("uncertainties", []))
    if draft.get("coverage_reason"):
        document["coverage"]["reason"] = draft["coverage_reason"]
    extras = draft.get("contract_fields", {})
    if not isinstance(extras, dict) or set(extras) & (set(document) | set(export_result.GENERIC_FIELDS) | {"contract_mapping"}):
        raise ValueError("contract_fields must be an object containing only additional case-specific fields")
    document.update(extras)

    export_result.atomic_write(work / "nanopubs.json", export_result.stable_json(document, pretty=True) + "\n")
    code = verify_nanopubs.run(work, case["case_id"])
    if code:
        print(f"Verification failed; correct {work / 'verify_report.md'} and rerun. The output checkpoint was preserved.",
              file=sys.stderr)
        return code
    code, summary = export_result.export(work, args.out, str(args.case))
    print(json.dumps(summary, ensure_ascii=False))
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("case", "work", "out", "draft"):
        parser.add_argument("--" + field, type=Path, required=True)
    try:
        return build(parser.parse_args())
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        print(f"build_result: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
