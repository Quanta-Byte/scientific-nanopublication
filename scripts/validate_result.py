#!/usr/bin/env python3
"""Audit case-contract coverage and atomic-evidence result consistency."""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from pdf_evidence import exact_matches, normalized_matches

STATUSES = {"success", "partial", "unable_to_judge", "refused", "failed"}
SUPPORT = {"supported", "partially_supported", "contradicted", "not_reported", "uncertain"}
POLARITY = {"positive", "negative"}
DERIVATION = {"direct", "author_inference", "agent_inference"}
CONFIDENCE = {"high", "medium", "low"}
CLAIM_TYPES = {"observation", "association", "causal", "comparison", "prediction", "interpretation", "recommendation", "definition", "method", "other"}
ROLES = {"main", "condition", "method", "value", "context", "counterevidence", "premise"}
MATCH_TYPES = {"exact", "normalized", "ocr", "visual", "manual"}
UNCERTAINTY_CODES = {"not_reported", "missing_material", "ocr_uncertain", "evidence_conflict", "insufficient_evidence", "metadata_missing", "processing_error", "other"}
CHANGE_OPERATIONS = {"created", "split", "merged", "corrected", "validated", "status_changed"}
RELATIONS = {
    "reports", "observes", "measures", "defines", "describes", "uses", "evaluates",
    "increases", "decreases", "improves", "worsens", "outperforms", "underperforms",
    "equals", "differs_from", "unchanged", "associates_with", "correlates_with", "causes",
    "mediates", "moderates", "predicts", "prevents", "produces", "inhibits", "activates",
    "contains", "part_of", "type_of", "located_in", "recommends", "other",
}


class Audit:
    def __init__(self):
        self.errors = []
        self.warnings = []

    def error(self, code, path, message):
        self.errors.append({"code": code, "path": path, "message": message})

    def warning(self, code, path, message):
        self.warnings.append({"code": code, "path": path, "message": message})


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def at_path(value, path):
    current = value
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def is_schema(contract):
    return isinstance(contract, dict) and any(
        key in contract for key in (
            "$schema", "$ref", "$defs", "definitions", "properties", "items",
            "additionalProperties", "allOf", "anyOf", "oneOf", "not",
        )
    )


def json_type_ok(value, expected):
    checks = {
        "object": lambda x: isinstance(x, dict),
        "array": lambda x: isinstance(x, list),
        "string": lambda x: isinstance(x, str),
        "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
        "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
        "boolean": lambda x: isinstance(x, bool),
        "null": lambda x: x is None,
    }
    return expected not in checks or checks[expected](value)


def resolve_ref(root, reference):
    if not isinstance(reference, str) or not reference.startswith("#/"):
        return None
    value = root
    for raw in reference[2:].split("/"):
        key = raw.replace("~1", "/").replace("~0", "~")
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def validate_schema(value, schema, path, audit, root=None, seen_refs=None):
    if not isinstance(schema, dict):
        return
    root = root or schema
    seen_refs = set(seen_refs or [])
    if "$ref" in schema:
        reference = schema["$ref"]
        if reference in seen_refs:
            audit.warning("recursive_ref", path, "Recursive reference was not expanded at this location")
            return
        resolved = resolve_ref(root, reference)
        if resolved is None:
            audit.warning("unresolved_ref", path, f"Only local, resolvable JSON Schema references are checked: {reference!r}")
        else:
            validate_schema(value, resolved, path, audit, root, seen_refs | {reference})
    for combinator in ("allOf", "anyOf", "oneOf"):
        branches = schema.get(combinator)
        if not isinstance(branches, list):
            continue
        if combinator == "allOf":
            for branch in branches:
                validate_schema(value, branch, path, audit, root, seen_refs)
            continue
        valid = 0
        for branch in branches:
            trial = Audit()
            validate_schema(value, branch, path, trial, root, seen_refs)
            if not trial.errors:
                valid += 1
        if (combinator == "anyOf" and valid == 0) or (combinator == "oneOf" and valid != 1):
            audit.error(combinator, path, f"Value matched {valid} branches; expected {'at least one' if combinator == 'anyOf' else 'exactly one'}")
    if "not" in schema:
        trial = Audit()
        validate_schema(value, schema["not"], path, trial, root, seen_refs)
        if not trial.errors:
            audit.error("not", path, "Value matches a forbidden schema")
    if "const" in schema and value != schema["const"]:
        audit.error("const", path, "Value differs from the required constant")
    if "enum" in schema and value not in schema["enum"]:
        audit.error("enum", path, f"Value is outside {schema['enum']!r}")
    expected = schema.get("type")
    if expected:
        expected_types = expected if isinstance(expected, list) else [expected]
        if not any(json_type_ok(value, item) for item in expected_types):
            audit.error("type", path, f"Expected type {expected_types}, got {type(value).__name__}")
            return
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                audit.error("required", f"{path}.{name}", "Required field is absent")
        properties = schema.get("properties", {})
        for name, child in properties.items():
            if name in value:
                validate_schema(value[name], child, f"{path}.{name}", audit, root, seen_refs)
        if schema.get("additionalProperties") is False:
            for name in value:
                if name not in properties:
                    audit.error("additional_property", f"{path}.{name}", "Contract forbids this field")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            audit.error("min_items", path, "Array has too few items")
        if "items" in schema:
            for index, item in enumerate(value):
                validate_schema(item, schema["items"], f"{path}[{index}]", audit, root, seen_refs)
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            audit.error("min_length", path, "String is too short")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            audit.error("pattern", path, "String does not match the contract pattern")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            audit.error("minimum", path, "Number is below the contract minimum")
        if "maximum" in schema and value > schema["maximum"]:
            audit.error("maximum", path, "Number is above the contract maximum")


def unique(items):
    return list(dict.fromkeys(items))


def field_names(spec):
    if isinstance(spec, str):
        return [spec]
    if isinstance(spec, list):
        names = []
        for item in spec:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                name = item.get("name", item.get("key", item.get("field")))
                if name:
                    names.append(name)
        return unique(names)
    if not isinstance(spec, dict):
        return []
    if "fields" in spec:
        return field_names(spec["fields"])
    if is_schema(spec):
        names = list(spec.get("properties", {}))
        names.extend(spec.get("required", []))
        for branch in spec.get("allOf", []):
            names.extend(field_names(branch))
        return unique(names)
    for key in ("name", "key", "field"):
        if key in spec and len(spec) <= 3:
            return field_names(spec[key])
    metadata = {
        "description", "title", "version", "format", "type", "required", "additionalProperties",
        "$schema", "$ref", "$defs", "definitions", "items", "allOf", "anyOf", "oneOf", "not",
    }
    return [name for name in spec if name not in metadata]


def check_contract(result, case, audit):
    contract = case.get("output_contract") if isinstance(case, dict) else None
    if contract is None:
        audit.warning("contract_absent", "case.output_contract", "No output contract was available for mechanical checking")
        return
    if is_schema(contract):
        validate_schema(result, contract, "result", audit, contract)
    for name in field_names(contract):
        if name not in result:
            audit.error("contract_field_missing", f"result.{name}", "Original output-contract field is absent")


def matching_indices(source, indices, path, audit):
    if not indices:
        return []
    if not source:
        audit.error("source_index_unlinked", path, "Cannot select an index without a resolved source record")
        return []
    source_hash = source.get("sha256")
    file_name = source.get("file_name")
    if source_hash:
        candidates = [index for index in indices if index.get("sha256") == source_hash]
        if not candidates:
            audit.error("source_index_mismatch", path, "No supplied index has the source's exact SHA-256; evidence was not checked against another version")
        return candidates
    if file_name:
        candidates = [index for index in indices if index.get("file_name") == file_name]
        if not candidates:
            audit.error("source_index_missing", path, "No supplied index has the source filename")
        return candidates
    audit.error("source_index_unlinked", path, "Source needs a SHA-256 or filename to select an evidence index")
    return []


def choose_index(source, indices, match_type, path, audit):
    candidates = matching_indices(source, indices, path, audit)
    if not candidates:
        return None, False
    def is_ocr(index):
        return index.get("extraction", {}).get("method") == "ocr"
    preferred = [index for index in candidates if is_ocr(index)] if match_type == "ocr" else [index for index in candidates if not is_ocr(index)]
    if len(preferred) == 1:
        return preferred[0], False
    if not preferred and match_type == "ocr" and len(candidates) == 1:
        return candidates[0], True
    if len(candidates) == 1:
        return candidates[0], False
    audit.error("index_ambiguous", path, "Multiple matching indices remain after text-layer/OCR selection")
    return None, False


def check_evidence_location(evidence, path, source, indices, audit):
    if not indices:
        return
    match_type = evidence.get("match_type")
    index, ocr_without_index = choose_index(source, indices, match_type, path, audit)
    if index is None:
        return
    location = evidence.get("location", {})
    page_number = location.get("pdf_page")
    if not isinstance(page_number, int) or isinstance(page_number, bool) or page_number < 1:
        audit.error("pdf_page_missing", path + ".location.pdf_page", "A positive physical PDF page is required")
        return
    pages = {page.get("pdf_page"): page for page in index.get("pages", [])}
    if page_number not in pages:
        audit.error("pdf_page_invalid", path + ".location.pdf_page", f"Page {page_number} is absent from the matched index")
        return
    if ocr_without_index:
        verification = evidence.get("visual_verification", {})
        if not isinstance(verification, dict) or verification.get("status") != "verified":
            audit.error("ocr_visual_verification_required", path + ".visual_verification", "Without an OCR index, record visual_verification.status=verified after inspecting the original page")
        else:
            audit.warning("ocr_text_index_missing", path, "OCR quote was visually verified but not replayable against a separate OCR page index")
        return
    quote = evidence.get("quote", "")
    text = pages[page_number].get("text", "")
    start = location.get("char_start")
    end = location.get("char_end")
    if start is not None and end is not None:
        if not isinstance(start, int) or not isinstance(end, int) or isinstance(start, bool) or isinstance(end, bool) or start < 0 or end < start:
            audit.error("offsets_invalid", path + ".location", "Offsets must be nonnegative integers with end >= start")
        elif text[start:end] != quote:
            audit.error("offsets_quote_mismatch", path + ".location", "Indexed text at char_start:char_end differs from quote")
    else:
        audit.warning("offsets_missing", path + ".location", "Add checked page-text offsets for precise replay")
    starts = exact_matches(text, quote)
    if not starts:
        normalized = normalized_matches(text, quote)
        if normalized:
            if match_type == "exact":
                audit.error("match_type_mismatch", path + ".match_type", "Quote matches only after normalization but is declared exact")
            else:
                audit.warning("normalized_quote_only", path + ".quote", "Quote matches only after normalization; use matched_text and recheck offsets")
        elif match_type in {"visual", "manual"}:
            audit.warning("manual_quote_check", path + ".quote", "Visual/manual evidence requires direct inspection")
        else:
            audit.error("quote_not_found", path + ".quote", "Quote was not found on the stated page of the matched source index")
    else:
        if match_type == "normalized":
            audit.warning("match_type_mismatch", path + ".match_type", "Quote is exact in this index; declared normalized")
        if start is not None and start not in starts:
            audit.error("offset_not_match_start", path + ".location.char_start", "Offset is not an exact quote occurrence on this page")


def check_uncertainty(uncertainty, audit):
    identifiers = []
    for number, item in enumerate(uncertainty):
        path = f"uncertainty[{number}]"
        if not isinstance(item, dict):
            audit.error("uncertainty_record", path, "Uncertainty entry must be an object")
            continue
        if not item.get("uncertainty_id"):
            audit.error("uncertainty_id", path + ".uncertainty_id", "uncertainty_id is required")
        else:
            identifiers.append(item["uncertainty_id"])
        if item.get("code") not in UNCERTAINTY_CODES:
            audit.error("uncertainty_code", path + ".code", f"Use one of {sorted(UNCERTAINTY_CODES)}")
        if not item.get("message"):
            audit.error("uncertainty_message", path + ".message", "State the specific issue and its consequence")
        if not isinstance(item.get("target_ids"), list):
            audit.error("uncertainty_targets", path + ".target_ids", "target_ids must be an array")
        if not isinstance(item.get("blocking"), bool):
            audit.error("uncertainty_blocking", path + ".blocking", "blocking must be boolean")
        if item.get("code") == "not_reported" and not item.get("search_scope"):
            audit.error("search_scope", path + ".search_scope", "Absence claims require the actual files/sections/pages searched")
    for identifier, count in Counter(identifiers).items():
        if count > 1:
            audit.error("uncertainty_id_duplicate", "uncertainty", f"Duplicate uncertainty_id {identifier!r}")


def check_changes(changes, audit):
    for number, item in enumerate(changes):
        path = f"change_records[{number}]"
        if not isinstance(item, dict):
            audit.error("change_record", path, "Change record must be an object")
            continue
        if not isinstance(item.get("sequence"), int) or isinstance(item.get("sequence"), bool):
            audit.error("change_sequence", path + ".sequence", "sequence must be an integer")
        if item.get("operation") not in CHANGE_OPERATIONS:
            audit.error("change_operation", path + ".operation", f"Use one of {sorted(CHANGE_OPERATIONS)}")
        if not item.get("reason"):
            audit.error("change_reason", path + ".reason", "Record the actual action and reason")
        if not isinstance(item.get("target_ids"), list):
            audit.error("change_targets", path + ".target_ids", "target_ids must be an array")


def check_result(result, case, indices, args):
    audit = Audit()
    if not isinstance(result, dict):
        audit.error("result_type", "result", "Top-level result must be an object")
        return audit
    if "case_id" not in result or not result.get("case_id"):
        audit.error("case_id", "result.case_id", "case_id is required")
    elif isinstance(case, dict):
        expected = case.get("case_id", case.get("id"))
        if expected is not None and result["case_id"] != expected:
            audit.error("case_id_mismatch", "result.case_id", f"Expected {expected!r}")
    check_contract(result, case if isinstance(case, dict) else {}, audit)

    status = at_path(result, args.status_path)
    if status not in STATUSES:
        audit.error("status", "result." + args.status_path, f"Use one of {sorted(STATUSES)}")
    sources = at_path(result, args.sources_path)
    assertions = at_path(result, args.assertions_path)
    uncertainty = at_path(result, args.uncertainty_path)
    changes = at_path(result, args.changes_path)
    for value, path, code in (
        (sources, args.sources_path, "sources_type"),
        (assertions, args.assertions_path, "assertions_type"),
        (uncertainty, args.uncertainty_path, "uncertainty_type"),
        (changes, args.changes_path, "changes_type"),
    ):
        if not isinstance(value, list):
            audit.error(code, "result." + path, "Value must be an array")
    sources = sources if isinstance(sources, list) else []
    assertions = assertions if isinstance(assertions, list) else []
    uncertainty = uncertainty if isinstance(uncertainty, list) else []
    changes = changes if isinstance(changes, list) else []
    check_uncertainty(uncertainty, audit)
    check_changes(changes, audit)
    valid_absence = any(
        isinstance(item, dict) and item.get("code") == "not_reported" and item.get("search_scope") and item.get("blocking") is False
        for item in uncertainty
    )
    if status == "success" and not assertions and not valid_absence:
        audit.error("assertions_empty", "result." + args.assertions_path, "Success requires assertions or a not_reported uncertainty with nonempty search_scope")
    if status == "success" and any(item.get("blocking") is True for item in uncertainty if isinstance(item, dict)):
        audit.error("blocking_uncertainty", "result." + args.uncertainty_path, "Success is incompatible with a blocking unresolved issue")
    if not changes:
        audit.warning("changes_empty", "result." + args.changes_path, "Record at least the actual creation/validation action")

    source_by_id = {}
    for number, source in enumerate(sources):
        path = f"sources[{number}]"
        if not isinstance(source, dict):
            audit.error("source_type", path, "Source must be an object")
            continue
        source_id = source.get("source_id")
        if not source_id:
            audit.error("source_id", path + ".source_id", "source_id is required")
        elif source_id in source_by_id:
            audit.error("source_id_duplicate", path + ".source_id", "Duplicate source identifier")
        else:
            source_by_id[source_id] = source
        source_hash = source.get("sha256")
        if source_hash is not None and not re.fullmatch(r"[0-9a-f]{64}", source_hash):
            audit.error("source_hash", path + ".sha256", "Use a lowercase SHA-256 hex digest")
        if not source_hash:
            audit.warning("source_hash_missing", path + ".sha256", "Record the actual file hash when available")

    assertion_ids = []
    evidence_ids = []
    duplicate_keys = []
    required_assertion = ["assertion_id", "text", "subject", "relation", "object", "polarity", "claim_type", "derivation", "qualifiers", "support_status", "evidence", "confidence"]
    required_evidence = ["evidence_id", "source_id", "quote", "location", "role", "match_type", "supports"]
    for number, assertion in enumerate(assertions):
        path = f"assertions[{number}]"
        if not isinstance(assertion, dict):
            audit.error("assertion_type", path, "Assertion must be an object")
            continue
        for field in required_assertion:
            if field not in assertion:
                audit.error("assertion_field", path + "." + field, "Required assertion field is absent")
        assertion_id = assertion.get("assertion_id")
        if assertion_id:
            assertion_ids.append(assertion_id)
        if not isinstance(assertion.get("text"), str) or not assertion.get("text") or not isinstance(assertion.get("subject"), str) or not assertion.get("subject"):
            audit.error("assertion_empty", path, "text and subject must be nonempty strings")
        if isinstance(assertion.get("text"), str) and len(assertion["text"]) > 1200:
            audit.warning("assertion_overlong", path + ".text", "Review whether multiple independent assertions were combined")
        if not isinstance(assertion.get("qualifiers"), dict):
            audit.error("qualifiers", path + ".qualifiers", "qualifiers must be an object")
        relation = assertion.get("relation")
        if relation not in RELATIONS:
            audit.error("relation", path + ".relation", "Use the controlled relation vocabulary")
        if relation == "other" and not assertion.get("relation_detail"):
            audit.error("relation_detail", path + ".relation_detail", "relation_detail is required for relation=other")
        for field, vocabulary in (("polarity", POLARITY), ("derivation", DERIVATION), ("support_status", SUPPORT), ("claim_type", CLAIM_TYPES)):
            if assertion.get(field) not in vocabulary:
                audit.error(field, path + "." + field, f"Use one of {sorted(vocabulary)}")
        confidence = assertion.get("confidence")
        if not isinstance(confidence, dict) or confidence.get("level") not in CONFIDENCE or not confidence.get("rationale"):
            audit.error("confidence", path + ".confidence", "Provide level=high/medium/low and an evidence-based rationale")
        elif confidence.get("level") == "high" and assertion.get("derivation") == "agent_inference":
            audit.warning("inference_confidence", path + ".confidence", "High confidence for Agent-only inference needs explicit justification")
        support_status = assertion.get("support_status")
        evidence = assertion.get("evidence")
        if not isinstance(evidence, list):
            audit.error("evidence_type", path + ".evidence", "Evidence must be an array")
            continue
        if support_status in {"supported", "partially_supported", "contradicted"} and not evidence:
            audit.error("evidence_empty", path + ".evidence", "This support status requires evidence")
        related = [item for item in uncertainty if isinstance(item, dict) and isinstance(item.get("target_ids"), list) and assertion_id in item.get("target_ids", [])]
        if support_status == "not_reported" and not any(item.get("code") == "not_reported" and item.get("search_scope") for item in related):
            audit.error("uncertainty_link", path, "not_reported requires a linked not_reported uncertainty with search_scope")
        if support_status == "uncertain" and not related:
            audit.error("uncertainty_link", path, "uncertain requires a linked uncertainty with an unresolved reason")
        if support_status == "contradicted" and not any(isinstance(item, dict) and item.get("role") == "counterevidence" for item in evidence):
            audit.error("counterevidence_missing", path + ".evidence", "contradicted requires at least one counterevidence record")
        duplicate_keys.append(json.dumps({key: assertion.get(key) for key in ("subject", "relation", "object", "polarity", "qualifiers")}, sort_keys=True, ensure_ascii=False))
        for e_number, item in enumerate(evidence):
            e_path = f"{path}.evidence[{e_number}]"
            if not isinstance(item, dict):
                audit.error("evidence_record", e_path, "Evidence must be an object")
                continue
            for field in required_evidence:
                if field not in item:
                    audit.error("evidence_field", e_path + "." + field, "Required evidence field is absent")
            if item.get("evidence_id"):
                evidence_ids.append(item["evidence_id"])
            if not isinstance(item.get("quote"), str) or not item.get("quote"):
                audit.error("quote_empty", e_path + ".quote", "Quote must be a nonempty string")
            if isinstance(item.get("quote"), str) and len(item["quote"]) > 2000:
                audit.warning("quote_overlong", e_path + ".quote", "Review minimal sufficiency; avoid whole-paragraph evidence by default")
            if not item.get("supports"):
                audit.error("evidence_supports", e_path + ".supports", "Explain which assertion components this evidence establishes")
            if item.get("source_id") not in source_by_id:
                audit.error("source_reference", e_path + ".source_id", "Evidence source_id does not resolve")
            if item.get("role") not in ROLES:
                audit.error("evidence_role", e_path + ".role", f"Use one of {sorted(ROLES)}")
            if item.get("match_type") not in MATCH_TYPES:
                audit.error("match_type", e_path + ".match_type", f"Use one of {sorted(MATCH_TYPES)}")
            visual_verification = item.get("visual_verification")
            if item.get("match_type") == "ocr" and (not isinstance(visual_verification, dict) or visual_verification.get("status") != "verified") and not any(u.get("code") == "ocr_uncertain" for u in related):
                audit.warning("ocr_uncertainty_link", e_path, "Unverified OCR evidence should link an ocr_uncertain uncertainty")
            if not isinstance(item.get("location"), dict) or not item.get("location"):
                audit.error("location", e_path + ".location", "A nonempty original-source location is required")
            else:
                check_evidence_location(item, e_path, source_by_id.get(item.get("source_id")), indices, audit)
    for identifier, count in Counter(assertion_ids).items():
        if count > 1:
            audit.error("assertion_id_duplicate", "assertions", f"Duplicate assertion_id {identifier!r}")
    for identifier, count in Counter(evidence_ids).items():
        if count > 1:
            audit.error("evidence_id_duplicate", "assertions", f"Duplicate evidence_id {identifier!r}")
    for key, count in Counter(duplicate_keys).items():
        if count > 1:
            audit.warning("possible_duplicate_assertion", "assertions", f"{count} records share subject/relation/object/polarity/qualifiers: {key[:240]}")
    return audit


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument("--result", required=True)
    root.add_argument("--case")
    root.add_argument("--index", action="append", default=[])
    root.add_argument("--audit-out")
    root.add_argument("--assertions-path", default="assertions")
    root.add_argument("--sources-path", default="sources")
    root.add_argument("--uncertainty-path", default="uncertainty")
    root.add_argument("--changes-path", default="change_records")
    root.add_argument("--status-path", default="status")
    return root


def main():
    args = parser().parse_args()
    try:
        result = read_json(args.result)
        case = read_json(args.case) if args.case else {}
        indices = [read_json(path) for path in args.index]
        audit = check_result(result, case, indices, args)
        payload = {
            "schema_version": "1.0",
            "status": "passed" if not audit.errors else "failed",
            "error_count": len(audit.errors),
            "warning_count": len(audit.warnings),
            "errors": audit.errors,
            "warnings": audit.warnings,
            "note": "Mechanical validation does not establish scientific correctness or evidence sufficiency.",
        }
        if args.audit_out:
            output = Path(args.audit_out)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if not audit.errors else 1
    except (OSError, json.JSONDecodeError, AttributeError, TypeError, re.error, RecursionError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
