#!/usr/bin/env python3
"""Export canonical nanopublications and generic, contract-shaped result artifacts.

This program is deliberately offline and uses only the Python standard library.
It does not fetch metadata, register nanopublications, sign them, create trusty
URIs, or claim scientific/RDF validation beyond the checks recorded in its
artifacts.
"""

from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import io
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from pdf_evidence import find_quote


CANONICAL_SCHEMA = "nanopublication/result/v1"
INPUT_SCHEMA = "nanopublication/input/v1"
CANONICAL_FIELDS = (
    "case_id",
    "source",
    "coverage",
    "nanopublications",
    "conflicts",
    "uncertainties",
    "status",
    "status_reason",
)
GENERIC_FIELDS = ("assertions", "sources", "uncertainty", "change_records", "answer")
VALID_STATUSES = {"success", "partial", "unable_to_judge", "refused", "failed"}

RELATION_MAP = {
    "has_property": "describes",
    "has_value": "measures",
    "uses_method": "uses",
    "uses_material": "uses",
    "evaluated_on": "evaluates",
    "outperforms": "outperforms",
    "underperforms": "underperforms",
    "causes": "causes",
    "increases": "increases",
    "decreases": "decreases",
    "associated_with": "associates_with",
    "correlates_with": "correlates_with",
    "part_of": "part_of",
    "instance_of": "type_of",
    "has_limitation": "describes",
    "defines": "defines",
    "supports": "reports",
    "contradicts": "differs_from",
}
CLAIM_TYPE_MAP = {
    "finding": "observation",
    "method": "method",
    "result": "observation",
    "definition": "definition",
    "background": "other",
    "limitation": "interpretation",
    "assumption": "interpretation",
}
UNCERTAINTY_CODE_MAP = {
    "missing_field": "metadata_missing",
    "unreadable_material": "missing_material",
    "ambiguous_scope": "insufficient_evidence",
    "ocr_uncertain": "ocr_uncertain",
    "cross_language": "other",
    "offline_doi": "metadata_missing",
    "other": "other",
}


class ExportFailure(Exception):
    """An input could not be used without misrepresenting its contents."""


def reject_json_constant(value: str) -> None:
    raise ValueError("non-standard JSON numeric constant: %s" % value)


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8-sig") as handle:
        return json.load(handle, parse_constant=reject_json_constant)


def stable_json(value: Any, *, pretty: bool = False) -> str:
    options: Dict[str, Any] = {
        "ensure_ascii": False,
        "sort_keys": True,
        "allow_nan": False,
    }
    if pretty:
        options["indent"] = 2
    else:
        options["separators"] = (",", ":")
    return json.dumps(value, **options)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + path.name + ".export-tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def text_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and isinstance(value.get("text"), str):
        return value["text"]
    return ""


def object_value(value: Any) -> Any:
    if isinstance(value, dict) and isinstance(value.get("text"), str):
        return value["text"]
    return copy.deepcopy(value)


def safe_reason(parts: Iterable[Any]) -> str:
    return " ".join(str(part).strip() for part in parts if isinstance(part, str) and part.strip())


def input_case_id(case: Any, nanopubs: Any, requested: str) -> str:
    if isinstance(case, dict):
        value = case.get("case_id", case.get("id"))
        if isinstance(value, str) and value:
            return value
    if isinstance(nanopubs, dict) and isinstance(nanopubs.get("case_id"), str) and nanopubs["case_id"]:
        return nanopubs["case_id"]
    # This is only an identifier for an honest failure envelope, not extracted
    # scientific content. A non-path --case value is also accepted as an ID.
    if requested and not requested.lower().endswith(".json") and not Path(requested).exists():
        return requested
    return "unknown"


def load_case(argument: str, work: Path) -> Tuple[Any, Optional[Path], Optional[str]]:
    supplied = Path(argument).expanduser()
    candidates = [supplied]
    if not supplied.is_absolute():
        candidates.extend([work / supplied, work / "case.json"])
    if supplied.is_dir():
        candidates.insert(0, supplied / "case.json")
    for candidate in candidates:
        if candidate.is_file():
            try:
                value = read_json(candidate)
                if not isinstance(value, dict):
                    return None, candidate, "case.json top level must be an object"
                return value, candidate, None
            except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
                return None, candidate, "cannot parse %s: %s" % (candidate, exc)
    return None, None, "case.json was not found from --case=%s" % argument


def validate_canonical_input(document: Any, case: Any) -> None:
    if not isinstance(document, dict):
        raise ExportFailure("nanopubs.json top level must be an object")
    if document.get("schema") != INPUT_SCHEMA:
        raise ExportFailure("nanopubs.json schema must be %s" % INPUT_SCHEMA)
    if not isinstance(document.get("case_id"), str) or not document.get("case_id"):
        raise ExportFailure("nanopubs.json case_id must be a non-empty string")
    expected = case.get("case_id", case.get("id")) if isinstance(case, dict) else None
    if expected is not None and document.get("case_id") != expected:
        raise ExportFailure("nanopubs.json case_id does not match case.json")
    if not isinstance(document.get("source"), dict):
        raise ExportFailure("nanopubs.json source must be an object")
    if not isinstance(document.get("coverage"), dict):
        raise ExportFailure("nanopubs.json coverage must be an object")
    for field in ("nanopublications", "conflicts", "uncertainties"):
        if not isinstance(document.get(field), list):
            raise ExportFailure("nanopubs.json %s must be an array" % field)
    if document.get("status") not in {"success", "partial", "failed"}:
        raise ExportFailure("nanopubs.json status must be success, partial, or failed")
    for index, claim in enumerate(document["nanopublications"]):
        if not isinstance(claim, dict):
            raise ExportFailure("nanopublications[%d] must be an object" % index)
        if not isinstance(claim.get("id"), str) or not claim.get("id"):
            raise ExportFailure("nanopublications[%d].id must be a non-empty string" % index)
        if not isinstance(claim.get("assertion"), str) or not claim.get("assertion"):
            raise ExportFailure("nanopublications[%d].assertion must be non-empty" % index)
        if not isinstance(claim.get("evidence"), list):
            raise ExportFailure("nanopublications[%d].evidence must be an array" % index)


def empty_canonical(case_id: str, reason: str) -> Dict[str, Any]:
    return {
        "schema": CANONICAL_SCHEMA,
        "case_id": case_id,
        "source": {},
        "coverage": {},
        "nanopublications": [],
        "conflicts": [],
        "uncertainties": [],
        "status": "failed",
        "status_reason": reason,
    }


def canonical_result(document: Dict[str, Any]) -> Dict[str, Any]:
    result = {"schema": CANONICAL_SCHEMA}
    for field in CANONICAL_FIELDS:
        result[field] = copy.deepcopy(document.get(field))
    return result


def indexed_locations(work: Path, source: Dict[str, Any], claims: List[Any]) -> Dict[Any, Any]:
    """Attach page offsets only for an unambiguous indexed anchor and quote."""
    try:
        index = read_json(work / "source.index.json")
        if index.get("sha256") != source.get("sha256"):
            return {}
        with (work / "anchors.csv").open(encoding="utf-8-sig", newline="") as handle:
            anchors = {item["anchor_id"]: item for item in csv.DictReader(handle)}
    except (OSError, ValueError, AttributeError, KeyError):
        return {}
    locations: Dict[Any, Any] = {}
    for claim in claims:
        for evidence in claim.get("evidence", []):
            if not isinstance(evidence, dict):
                continue
            page, anchor_id, quote = (evidence.get(field) for field in ("page", "anchor_id", "quote"))
            if not isinstance(page, int) or not isinstance(anchor_id, str) or not isinstance(quote, str) or not quote:
                continue
            anchor = anchors.get(anchor_id)
            if not anchor or quote not in anchor["text"]:
                continue
            location = {"section": anchor["section"] or None}
            entry = {"location": location}
            locations[page, anchor_id, quote] = entry
            try:
                matches = find_quote(index, anchor["text"], page)["matches"]
            except ValueError:
                continue
            if len(matches) != 1:
                continue
            anchor_match = matches[0]
            excerpt = {"pages": [{"pdf_page": page, "text": anchor_match["matched_text"]}]}
            matches = find_quote(excerpt, quote, page)["matches"]
            if len(matches) == 1:
                match = matches[0]
                location["char_start"] = anchor_match["char_start"] + match["char_start"]
                location["char_end"] = anchor_match["char_start"] + match["char_end"]
                entry["match_type"] = match["match_type"]
    return locations


def generic_evidence(item: Any, claim_id: str, index: int, source_id: Any,
                     locations: Optional[Dict[Tuple[Any, Any, Any], Dict[str, Any]]] = None) -> Dict[str, Any]:
    evidence = item if isinstance(item, dict) else {}
    support = evidence.get("support")
    role = {"direct": "main", "indirect": "premise", "contradicts": "counterevidence"}.get(
        support, "context"
    )
    covers = evidence.get("covers") if isinstance(evidence.get("covers"), list) else []
    if covers:
        supports = "Canonical evidence covers: %s." % ", ".join(str(value) for value in covers)
    elif support == "contradicts":
        supports = "Canonical counterevidence for this assertion."
    elif support == "indirect":
        supports = "Canonical indirect evidence used as an assertion premise."
    else:
        supports = "Canonical direct evidence for this assertion."
    anchor_id = evidence.get("anchor_id") if isinstance(evidence.get("anchor_id"), str) else ""
    evidence_id = "%s-E%03d" % (claim_id, index + 1)
    location = {
        "pdf_page": evidence.get("page") if isinstance(evidence.get("page"), int) else None,
        "anchor_id": anchor_id,
    }
    quote = evidence.get("quote") if isinstance(evidence.get("quote"), str) else ""
    indexed = (locations or {}).get((location["pdf_page"], anchor_id, quote), {})
    location.update(indexed.get("location", {}))
    return {
        "evidence_id": evidence_id,
        "source_id": source_id if isinstance(source_id, str) else "",
        "quote": quote,
        "location": location,
        "role": role,
        "match_type": indexed.get("match_type", "exact"),
        "supports": supports,
        "covers": copy.deepcopy(covers),
        "why_not_shorter": evidence.get("why_not_shorter"),
        "fig_table_ref": evidence.get("fig_table_ref"),
        "visual_verification": None,
    }


def generic_assertion(claim: Dict[str, Any], source_id: Any,
                      locations: Optional[Dict[Tuple[Any, Any, Any], Dict[str, Any]]] = None) -> Dict[str, Any]:
    claim_id = str(claim["id"])
    evidence_items = [
        generic_evidence(item, claim_id, index, source_id, locations)
        for index, item in enumerate(claim.get("evidence", []))
    ]
    original_supports = [
        item.get("support") for item in claim.get("evidence", []) if isinstance(item, dict)
    ]
    if "direct" in original_supports:
        derivation = "direct"
    elif "indirect" in original_supports:
        derivation = "agent_inference"
    else:
        derivation = "direct"
    status = claim.get("status")
    original_polarity = claim.get("polarity")
    if status == "conflicted":
        support_status = "uncertain"
    elif status == "uncertain" or original_polarity == "unknown":
        support_status = "uncertain"
    elif original_supports and all(value == "contradicts" for value in original_supports):
        support_status = "contradicted"
    elif "indirect" in original_supports and "direct" not in original_supports:
        support_status = "partially_supported"
    elif evidence_items:
        support_status = "supported"
    else:
        support_status = "uncertain"
    predicate = claim.get("predicate") if isinstance(claim.get("predicate"), str) else "other"
    relation = RELATION_MAP.get(predicate, "other")
    surface = claim.get("predicate_surface")
    relation_detail = surface if isinstance(surface, str) and surface else predicate
    polarity = "negative" if original_polarity == "negate" else "positive"
    confidence = claim.get("confidence") if isinstance(claim.get("confidence"), dict) else {}
    level = confidence.get("level") if confidence.get("level") in {"high", "medium", "low"} else "low"
    rationale = confidence.get("reason")
    if not isinstance(rationale, str) or not rationale:
        rationale = "No confidence rationale was supplied in nanopubs.json."
    notes: List[str] = []
    if isinstance(claim.get("claim_type"), str):
        notes.append("Canonical claim_type: %s." % claim["claim_type"])
    if original_polarity == "unknown":
        notes.append("Original polarity was unknown; the generic positive value is only a structural fallback.")
    if claim.get("dup_of"):
        notes.append("Canonical duplicate-of reference: %s." % claim.get("dup_of"))
    if claim.get("conflict_group"):
        notes.append("Canonical conflict group: %s." % claim.get("conflict_group"))
    if isinstance(claim.get("modality"), str):
        notes.append("Canonical modality: %s." % claim["modality"])
    return {
        "assertion_id": claim_id,
        "text": claim["assertion"],
        "subject": text_value(claim.get("subject")),
        "relation": relation,
        "relation_detail": relation_detail,
        "object": object_value(claim.get("object")),
        "polarity": polarity,
        "claim_type": CLAIM_TYPE_MAP.get(claim.get("claim_type"), "other"),
        "derivation": derivation,
        "qualifiers": copy.deepcopy(claim.get("qualifiers")) if isinstance(claim.get("qualifiers"), dict) else {},
        "support_status": support_status,
        "evidence": evidence_items,
        "confidence": {"level": level, "rationale": rationale},
        "notes": " ".join(notes) if notes else None,
    }


def generic_source(source: Dict[str, Any]) -> List[Dict[str, Any]]:
    if not source:
        return []
    item = copy.deepcopy(source)
    material_path = source.get("material_path")
    if isinstance(material_path, str) and material_path:
        item["file_name"] = re.split(r"[/\\]", material_path)[-1]
    else:
        item["file_name"] = None
    item.setdefault("authors", [])
    item.setdefault("title", None)
    item.setdefault("year", None)
    item.setdefault("doi", None)
    item.setdefault("url", None)
    item.setdefault("version", None)
    item["source_type"] = "other"
    notes = "Derived from the canonical source record."
    existing_notes = source.get("metadata_notes")
    if isinstance(existing_notes, str) and existing_notes:
        notes = existing_notes + " " + notes
    if isinstance(material_path, str) and material_path:
        notes += " Canonical material_path: %s." % material_path
    item["metadata_notes"] = notes
    return [item]


def generic_uncertainties(items: List[Any]) -> List[Dict[str, Any]]:
    result = []
    for index, raw in enumerate(items):
        item = raw if isinstance(raw, dict) else {}
        kind = item.get("kind")
        targets = []
        for field in ("claim_ids", "anchor_ids"):
            values = item.get(field)
            if isinstance(values, list):
                targets.extend(value for value in values if isinstance(value, str))
        detail = item.get("detail")
        result.append({
            "uncertainty_id": "U%03d" % (index + 1),
            "code": UNCERTAINTY_CODE_MAP.get(kind, "other"),
            "message": detail if isinstance(detail, str) and detail else "Canonical uncertainty had no detail.",
            "target_ids": list(dict.fromkeys(targets)),
            "search_scope": None,
            "blocking": False,
        })
    return result


def verification_counts(verification: Any) -> Tuple[int, int, int, int]:
    if not isinstance(verification, dict) or not isinstance(verification.get("summary"), dict):
        return (0, 0, 0, 0)
    summary = verification["summary"]
    values = []
    for field in ("blocking", "major", "warnings", "human_review"):
        value = summary.get(field, 0)
        values.append(value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0)
    return tuple(values)  # type: ignore[return-value]


def append_status_reason(canonical: Dict[str, Any], message: str) -> None:
    old = canonical.get("status_reason")
    canonical["status_reason"] = safe_reason([old, message]) or message


def local_schema(root: Dict[str, Any], reference: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(reference, str) or not reference.startswith("#/"):
        return None
    value: Any = root
    for raw in reference[2:].split("/"):
        key = raw.replace("~1", "/").replace("~0", "~")
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value if isinstance(value, dict) else None


def schema_layers(schema: Dict[str, Any], root: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    root = root or schema
    layers: List[Dict[str, Any]] = []

    def visit(current: Dict[str, Any], seen: set) -> None:
        layers.append(current)
        reference = current.get("$ref")
        if isinstance(reference, str) and reference not in seen:
            resolved = local_schema(root, reference)
            if resolved is not None:
                visit(resolved, seen | {reference})
        branches = current.get("allOf")
        if isinstance(branches, list):
            for branch in branches:
                if isinstance(branch, dict):
                    visit(branch, seen)

    visit(schema, set())
    return layers


def expected_types(schema: Dict[str, Any]) -> List[str]:
    value = schema.get("type")
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    if "properties" in schema or "required" in schema:
        return ["object"]
    if "items" in schema:
        return ["array"]
    return []


def type_matches(value: Any, expected: str) -> bool:
    return {
        "object": lambda: isinstance(value, dict),
        "array": lambda: isinstance(value, list),
        "string": lambda: isinstance(value, str),
        "number": lambda: isinstance(value, (int, float)) and not isinstance(value, bool),
        "integer": lambda: isinstance(value, int) and not isinstance(value, bool),
        "boolean": lambda: isinstance(value, bool),
        "null": lambda: value is None,
    }.get(expected, lambda: True)()


def empty_for_schema(schema: Dict[str, Any], field: str = "") -> Any:
    if "const" in schema:
        return copy.deepcopy(schema["const"])
    if "default" in schema:
        return copy.deepcopy(schema["default"])
    types = expected_types(schema)
    expected = next((item for item in types if item != "null"), types[0] if types else "")
    if field == "status":
        enum = schema.get("enum")
        if isinstance(enum, list):
            for candidate in ("failed", "partial"):
                if candidate in enum:
                    return candidate
    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        return copy.deepcopy(enum[0])
    return {
        "object": {},
        "array": [],
        "string": "",
        "number": 0,
        "integer": 0,
        "boolean": False,
        "null": None,
    }.get(expected, "")


def conform_value(value: Any, schema: Dict[str, Any], root: Dict[str, Any], field: str = "") -> Any:
    layers = schema_layers(schema, root)
    merged: Dict[str, Any] = {}
    for layer in layers:
        merged.update(layer)
    if "const" in merged:
        return copy.deepcopy(merged["const"])
    types = expected_types(merged)
    if types and not any(type_matches(value, item) for item in types):
        value = empty_for_schema(merged, field)
    enum = merged.get("enum")
    if isinstance(enum, list) and enum and value not in enum:
        value = empty_for_schema(merged, field)
    if isinstance(value, dict):
        properties = merged.get("properties") if isinstance(merged.get("properties"), dict) else {}
        required = merged.get("required") if isinstance(merged.get("required"), list) else []
        for name in required:
            if isinstance(name, str) and name not in value:
                child = properties.get(name, {})
                value[name] = conform_value(empty_for_schema(child, name), child, root, name)
        for name, child in properties.items():
            if name in value and isinstance(child, dict):
                value[name] = conform_value(value[name], child, root, name)
        if merged.get("additionalProperties") is False:
            value = {name: item for name, item in value.items() if name in properties}
    if isinstance(value, list) and isinstance(merged.get("items"), dict):
        value = [conform_value(item, merged["items"], root, field) for item in value]
    return value


def answer_text(assertions: List[Dict[str, Any]], status_reason: Any, status: Any = None) -> str:
    reason = status_reason if isinstance(status_reason, str) and status_reason else ""
    if status == "failed" and reason:
        return reason
    texts = [item["text"].strip() for item in assertions if isinstance(item.get("text"), str) and item["text"].strip()]
    answer = "; ".join(texts)
    if answer and status != "success" and reason:
        return answer + " Status: %s. %s" % (status, reason)
    if answer:
        return answer
    return reason or "No assertion text is available."


def apply_contract(
    canonical: Dict[str, Any],
    aliases: Dict[str, Any],
    case: Dict[str, Any],
    original_input: Any,
) -> Tuple[Dict[str, Any], Dict[str, Any], List[str]]:
    contract = case.get("output_contract")
    if not isinstance(contract, dict):
        contract = {"type": "object", "properties": {}, "additionalProperties": True}
    layers = schema_layers(contract)
    properties: Dict[str, Dict[str, Any]] = {}
    required: List[str] = []
    strict = False
    for layer in layers:
        if isinstance(layer.get("properties"), dict):
            properties.update(layer["properties"])
        if isinstance(layer.get("required"), list):
            required.extend(item for item in layer["required"] if isinstance(item, str))
        if layer.get("additionalProperties") is False:
            strict = True
    requested = list(dict.fromkeys(list(properties) + required))
    combined: Dict[str, Any] = dict(canonical)
    combined.update(aliases)
    combined["contract_mapping"] = {}
    result: Dict[str, Any] = {} if strict else copy.deepcopy(combined)
    if strict:
        for name in list(properties) + ["case_id"]:
            if name in combined:
                result[name] = copy.deepcopy(combined[name])
    mapping: Dict[str, Any] = {}
    unmet: List[str] = []
    for field in requested:
        if field == "contract_mapping":
            value = {}
            target = "result.contract_mapping"
            reason = "Contains the field-level mapping audit for this export."
            satisfied = True
        elif field in CANONICAL_FIELDS or field == "schema":
            value = copy.deepcopy(canonical.get(field))
            target = "result.%s (canonical %s)" % (field, field)
            reason = "Preserved from nanopubs.json; only schema/version and honest run status may be updated."
            satisfied = field in canonical
        elif field in aliases:
            value = copy.deepcopy(aliases[field])
            targets = {
                "assertions": "nanopublications",
                "sources": "source",
                "uncertainty": "uncertainties plus actual export issues",
                "change_records": "this export and supplied verification events",
                "answer": "assertion text or status_reason",
            }
            target = "result.%s" % field
            reason = "Derived from %s without JSON-stringifying assertion records." % targets[field]
            satisfied = True
        elif isinstance(original_input, dict) and field in original_input:
            value = copy.deepcopy(original_input[field])
            target = "result.%s" % field
            reason = "Copied from the same-named non-canonical nanopubs.json field."
            satisfied = True
        else:
            value = empty_for_schema(properties.get(field, {}), field)
            target = "result.%s" % field
            reason = "No canonical or generic source field exists; an empty typed fallback was emitted and this field is unsatisfied."
            satisfied = False
            unmet.append(field)
        child_schema = properties.get(field, {})
        value = conform_value(value, child_schema, contract, field)
        result[field] = value
        mapping[field] = {"satisfied": satisfied, "target": target, "reason": reason}
    if "case_id" not in result:
        result["case_id"] = canonical["case_id"]
    if "case_id" not in mapping:
        mapping["case_id"] = {
            "satisfied": True,
            "target": "result.case_id",
            "reason": "Preserved as the authoritative case identifier.",
        }
    if "contract_mapping" in result or not strict:
        result["contract_mapping"] = mapping
        mapping["contract_mapping"] = {
            "satisfied": True,
            "target": "result.contract_mapping or provenance.json contract_mapping",
            "reason": "Records field-level mappings; provenance retains the map when a strict contract forbids this top-level field.",
        }
        if "contract_mapping" in result:
            result["contract_mapping"] = mapping
    if unmet:
        message = "Output contract fields could not be semantically satisfied: %s." % ", ".join(unmet)
        if result.get("status") == "success" or canonical.get("status") == "success":
            canonical["status"] = "partial" if aliases["assertions"] else "failed"
            append_status_reason(canonical, message)
            if "status" in result:
                result["status"] = conform_value(canonical["status"], properties.get("status", {}), contract, "status")
            if "status_reason" in result:
                result["status_reason"] = canonical["status_reason"]
            if "answer" in result and not aliases["assertions"]:
                result["answer"] = conform_value(canonical["status_reason"], properties.get("answer", {}), contract, "answer")
        for field in unmet:
            mapping[field]["satisfied"] = False
    return result, mapping, unmet


def turtle_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return stable_json(value)
    if not isinstance(value, str):
        value = str(value)
    # JSON and Turtle share the escapes used here; ensure_ascii keeps control
    # characters and line breaks out of the physical TriG source lines.
    return json.dumps(value, ensure_ascii=True, allow_nan=False)


def trig_for_claims(case_id: str, claims: List[Dict[str, Any]], source: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
    prefix = """# Local nanopublication drafts only: unregistered, unsigned, non-trusty URIs.
@prefix np: <http://www.nanopub.org/nschema#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix dct: <http://purl.org/dc/terms/> .
@prefix ex: <urn:nanopub:draft:vocabulary:> .

"""
    blocks: List[str] = []
    specifications: List[Dict[str, Any]] = []
    source_id = source.get("source_id") if isinstance(source.get("source_id"), str) else ""
    source_digest = hashlib.sha256((case_id + "\0" + source_id).encode("utf-8")).hexdigest()
    source_urn = "urn:nanopub:draft:source:" + source_digest
    for claim in claims:
        identity = stable_json({"case_id": case_id, "nanopublication": claim})
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        np_urn = "urn:nanopub:draft:" + digest
        head = np_urn + ":head"
        assertion = np_urn + ":assertion"
        provenance = np_urn + ":provenance"
        publication_info = np_urn + ":publication_info"
        specifications.append({
            "claim_id": claim["id"],
            "nanopublication": np_urn,
            "head": head,
            "assertion": assertion,
            "provenance": provenance,
            "publication_info": publication_info,
        })
        np_ref, head_ref = "<%s>" % np_urn, "<%s>" % head
        assertion_ref = "<%s>" % assertion
        provenance_ref, pubinfo_ref = "<%s>" % provenance, "<%s>" % publication_info
        lines = [
            "%s {" % head_ref,
            "  %s a np:Nanopublication ;" % np_ref,
            "    np:hasAssertion %s ;" % assertion_ref,
            "    np:hasProvenance %s ;" % provenance_ref,
            "    np:hasPublicationInfo %s ." % pubinfo_ref,
            "}",
            "",
            "%s {" % assertion_ref,
            "  %s a np:Assertion ;" % assertion_ref,
            "    dct:description %s ;" % turtle_literal(claim["assertion"]),
            "    ex:subject %s ;" % turtle_literal(text_value(claim.get("subject"))),
            "    ex:relation %s ;" % turtle_literal(claim.get("predicate", "")),
            "    ex:object %s ;" % turtle_literal(text_value(claim.get("object"))),
            "    ex:polarity %s ." % turtle_literal(claim.get("polarity", "")),
            "}",
            "",
            "%s {" % provenance_ref,
            "  %s prov:wasDerivedFrom <%s> ;" % (assertion_ref, source_urn),
            "    prov:wasGeneratedBy <urn:nanopub:draft:local-export> .",
            "  <%s> dct:identifier %s ." % (source_urn, turtle_literal(source_id)),
            "}",
            "",
            "%s {" % pubinfo_ref,
            "  %s dct:creator <urn:nanopub:draft:local-exporter> ;" % np_ref,
            "    dct:description \"Local draft; unregistered; unsigned; not a trusty URI.\" ;",
            "    ex:registrationStatus \"unregistered\" ;",
            "    ex:signed false ;",
            "    ex:trustyUri false .",
            "}",
            "",
        ]
        blocks.append("\n".join(lines))
    return prefix + "\n".join(blocks), specifications


def check_trig(text: str, specifications: List[Dict[str, Any]]) -> Dict[str, Any]:
    errors: List[str] = []
    urns = [item["nanopublication"] for item in specifications]
    if len(urns) != len(set(urns)):
        errors.append("nanopublication URNs are not unique")
    for item in specifications:
        claim_id = item["claim_id"]
        np_urn = item["nanopublication"]
        if not re.fullmatch(r"urn:nanopub:draft:[0-9a-f]{64}", np_urn):
            errors.append("%s has an unstable or non-absolute draft URN" % claim_id)
        for graph in ("head", "assertion", "provenance", "publication_info"):
            if "<%s> {" % item[graph] not in text:
                errors.append("%s lacks %s graph" % (claim_id, graph))
        head_start = text.find("<%s> {" % item["head"])
        head_end = text.find("\n}", head_start)
        head = text[head_start:head_end] if head_start >= 0 and head_end >= 0 else ""
        for token in (
            "<%s> a np:Nanopublication" % np_urn,
            "np:hasAssertion <%s>" % item["assertion"],
            "np:hasProvenance <%s>" % item["provenance"],
            "np:hasPublicationInfo <%s>" % item["publication_info"],
        ):
            if token not in head:
                errors.append("%s head lacks %s" % (claim_id, token))
        prov_start = text.find("<%s> {" % item["provenance"])
        prov_end = text.find("\n}", prov_start)
        prov = text[prov_start:prov_end] if prov_start >= 0 and prov_end >= 0 else ""
        if "<%s> prov:wasDerivedFrom" % item["assertion"] not in prov:
            errors.append("%s provenance does not reference its assertion" % claim_id)
        pub_start = text.find("<%s> {" % item["publication_info"])
        pub_end = text.find("\n}", pub_start)
        pub = text[pub_start:pub_end] if pub_start >= 0 and pub_end >= 0 else ""
        if "<%s> dct:creator" % np_urn not in pub:
            errors.append("%s publication_info creator is not the nanopublication subject" % claim_id)
    if "unregistered" not in text or "ex:signed false" not in text or "ex:trustyUri false" not in text:
        if specifications:
            errors.append("draft registration/signature/trusty-URI declarations are incomplete")
    checks = [
        {"name": "stable_absolute_urns", "passed": not any("URN" in error for error in errors)},
        {"name": "four_graphs_per_nanopublication", "passed": not any("graph" in error for error in errors)},
        {"name": "head_links_and_type", "passed": not any("head lacks" in error for error in errors)},
        {"name": "provenance_references_assertion", "passed": not any("provenance does not" in error for error in errors)},
        {"name": "publication_info_creator_subject", "passed": not any("creator" in error for error in errors)},
        {"name": "draft_limitations_stated", "passed": not any("declarations" in error for error in errors)},
    ]
    return {
        "performed": True,
        "method": "Internal graph-shape and generated-TriG token checks; no external RDF parser or validator was used.",
        "passed": not errors,
        "nanopublication_count": len(specifications),
        "checks": checks,
        "error_count": len(errors),
        "errors": errors,
    }


def csv_text(fieldnames: List[str], rows: List[Dict[str, Any]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue()


def csv_cell(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return stable_json(value)


def markdown_verify(verification: Dict[str, Any], source_note: str) -> str:
    blocking, major, warnings, review = verification_counts(verification)
    lines = [
        "# Nanopublication verification",
        "",
        "- Case: `%s`" % verification.get("case_id", "unknown"),
        "- Source: %s" % source_note,
        "- Blocking failures: **%d**" % blocking,
        "- Major failures: **%d**" % major,
        "- Warnings: **%d**" % warnings,
        "- Human review items: **%d**" % review,
        "- External RDF validation: **not performed**",
        "",
    ]
    for title, field in (
        ("Blocking failures", "blocking_failures"),
        ("Major failures", "major_failures"),
        ("Warnings", "warnings"),
        ("Human review", "human_review"),
    ):
        lines.extend(["## " + title, ""])
        items = verification.get(field)
        if not isinstance(items, list) or not items:
            lines.extend(["- None recorded.", ""])
            continue
        for item in items:
            if isinstance(item, dict):
                lines.append("- `%s` `%s`: %s" % (item.get("code", "unknown"), item.get("path", ""), item.get("message", "")))
            else:
                lines.append("- %s" % item)
        lines.append("")
    lines.extend([
        "These mechanical results do not establish scientific correctness. TriG structure checks are local only and are not external RDF validation.",
        "",
    ])
    return "\n".join(lines)


def generated_verification(case_id: str, errors: List[str], note: str) -> Dict[str, Any]:
    failures = [
        {"code": "EXPORT", "severity": "blocking", "path": "export", "message": message}
        for message in errors
    ]
    return {
        "schema": "nanopublication/export-verification/v1",
        "case_id": case_id,
        "exit_code": 2 if failures else 0,
        "summary": {
            "blocking": len(failures),
            "major": 0,
            "warnings": 0,
            "human_review": 0,
        },
        "blocking_failures": failures,
        "major_failures": [],
        "warnings": [],
        "human_review": [],
        "scope": note,
    }


def markdown_report(
    result: Dict[str, Any],
    canonical: Dict[str, Any],
    mapping: Dict[str, Any],
    verification: Dict[str, Any],
    verification_supplied: bool,
    self_check: Dict[str, Any],
) -> str:
    assertions = canonical.get("nanopublications", [])
    lines = [
        "# Nanopublication export report",
        "",
        "- Case: `%s`" % canonical.get("case_id", "unknown"),
        "- Result status: **%s**" % result.get("status", canonical.get("status", "failed")),
        "- Status reason: %s" % result.get("status_reason", canonical.get("status_reason") or "(none)"),
        "- Canonical nanopublications: **%d**" % (len(assertions) if isinstance(assertions, list) else 0),
        "- Supplied canonical verification: **%s**" % ("yes" if verification_supplied else "no"),
        "- TriG internal structure self-check passed: **%s**" % str(self_check.get("passed", False)).lower(),
        "- External RDF validation: **not performed**",
        "- TriG identity: local deterministic URNs; unregistered, unsigned, and not trusty URIs.",
        "",
        "## Output-contract mapping",
        "",
        "| Field | Satisfied | Actual target | Reason |",
        "|---|---|---|---|",
    ]
    for field, raw in mapping.items():
        item = raw if isinstance(raw, dict) else {}
        values = [
            field,
            str(item.get("satisfied", False)).lower(),
            str(item.get("target", "")),
            str(item.get("reason", "")),
        ]
        values = [value.replace("|", "\\|").replace("\n", " ") for value in values]
        lines.append("| %s | %s | %s | %s |" % tuple(values))
    lines.extend(["", "## Companion artifacts", ""])
    for name in (
        "result.json", "nanopublications.jsonl", "claims.csv", "evidence.csv",
        "provenance.json", "verification.json", "verify_report.md", "report.md",
        "nanopublications.trig", "artifacts_manifest.json",
    ):
        lines.append("- `%s`" % name)
    lines.extend([
        "",
        "The manifest contains hashes and sizes of the other actual output files; it excludes itself because a self-hash would be recursive.",
        "",
    ])
    return "\n".join(lines)


def export(work: Path, out: Path, case_argument: str) -> Tuple[int, Dict[str, Any]]:
    work = work.expanduser().resolve()
    out = out.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    errors: List[str] = []
    nanopubs: Any = None
    try:
        nanopubs = read_json(work / "nanopubs.json")
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        errors.append("Cannot parse %s: %s" % (work / "nanopubs.json", exc))
    case, case_path, case_error = load_case(case_argument, work)
    if case_error:
        errors.append(case_error)
    case = case if isinstance(case, dict) else {}
    case_id = input_case_id(case, nanopubs, case_argument)
    if not errors:
        try:
            validate_canonical_input(nanopubs, case)
        except ExportFailure as exc:
            errors.append(str(exc))
    fatal = bool(errors)
    canonical = empty_canonical(case_id, "; ".join(errors)) if fatal else canonical_result(nanopubs)
    case_id = canonical["case_id"]

    verification: Any = None
    verification_supplied = False
    verification_error: Optional[str] = None
    verification_path = work / "verification.json"
    if verification_path.is_file():
        try:
            verification = read_json(verification_path)
            if not isinstance(verification, dict):
                raise ValueError("verification.json top level must be an object")
            verification_supplied = True
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
            verification_error = "Cannot parse %s: %s" % (verification_path, exc)
            errors.append(verification_error)
    if verification_supplied:
        verified_case = verification.get("case_id")
        if isinstance(verified_case, str) and verified_case and verified_case != case_id:
            errors.append("verification.json case_id does not match the exported case")
        reported_hashes = verification.get("input_sha256")
        stale = []
        if not isinstance(reported_hashes, dict) or not isinstance(reported_hashes.get("nanopubs.json"), str):
            stale.append("missing input_sha256 binding")
        else:
            for name in ("nanopubs.json", "anchors.csv", "candidates.jsonl"):
                reported = reported_hashes.get(name)
                current_path = work / name
                if not isinstance(reported, str) or not current_path.is_file() or sha256_file(current_path) != reported:
                    stale.append(name)
        if stale:
            errors.append("verification.json is stale or unbound to current inputs: %s" % ", ".join(stale))
            verification = None
            verification_supplied = False
    blocking, major, warning_count, review_count = verification_counts(verification)
    verification_error_count = blocking + major

    claims = canonical["nanopublications"]
    source = canonical["source"] if isinstance(canonical["source"], dict) else {}
    source_id = source.get("source_id")
    locations = indexed_locations(work, source, claims) if claims else {}
    assertions = [] if fatal else [generic_assertion(claim, source_id, locations) for claim in claims]
    sources = [] if fatal else generic_source(source)
    uncertainty = [] if fatal else generic_uncertainties(canonical["uncertainties"])
    issue_start = len(uncertainty) + 1
    if canonical["status"] == "success" and not verification_supplied:
        errors.append("Success requires a verification report bound to the current assertions and source anchors.")
    actual_issues = list(errors)
    if verification_error_count:
        actual_issues.append("Supplied verification reported %d blocking and %d major errors." % (blocking, major))
    for offset, message in enumerate(actual_issues):
        uncertainty.append({
            "uncertainty_id": "UEXP%03d" % (issue_start + offset),
            "code": "processing_error",
            "message": message,
            "target_ids": [],
            "search_scope": None,
            "blocking": fatal,
        })
    if not fatal and (errors or verification_error_count):
        canonical["status"] = "partial" if claims else "failed"
        append_status_reason(canonical, "Export/verification issues: " + " ".join(actual_issues))
    if canonical.get("status") == "success" and not claims:
        canonical["status"] = "failed"
        append_status_reason(canonical, "A successful empty nanopublication result is not valid for this canonical pipeline.")
    if canonical.get("status") in {"partial", "failed"} and not canonical.get("status_reason"):
        canonical["status_reason"] = "The canonical input was incomplete; see uncertainty and verification artifacts."

    changes: List[Dict[str, Any]] = [{
        "sequence": 1,
        "operation": "created",
        "target_ids": [claim["id"] for claim in claims],
        "reason": "Exported %d canonical nanopublication(s) and generated companion artifacts." % len(claims),
        "validation_errors": len(errors),
    }]
    if verification_supplied:
        changes.append({
            "sequence": len(changes) + 1,
            "operation": "validated",
            "target_ids": [],
            "reason": "Read the supplied canonical verification report: blocking=%d, major=%d, warnings=%d, human_review=%d." % (
                blocking, major, warning_count, review_count,
            ),
            "validation_errors": verification_error_count,
        })

    aliases: Dict[str, Any] = {
        "assertions": assertions,
        "sources": sources,
        "uncertainty": uncertainty,
        "change_records": changes,
        "answer": "",
    }
    aliases["answer"] = answer_text(assertions, canonical.get("status_reason"), canonical.get("status"))
    result, mapping, unmet = apply_contract(canonical, aliases, case, nanopubs)
    if unmet and not fatal:
        message = "Unsatisfied contract fields: %s." % ", ".join(unmet)
        uncertainty.append({
            "uncertainty_id": "UEXP%03d" % (len(uncertainty) + 1),
            "code": "processing_error",
            "message": message,
            "target_ids": [],
            "search_scope": None,
            "blocking": False,
        })
        aliases["uncertainty"] = uncertainty
        if "uncertainty" in result:
            result["uncertainty"] = uncertainty
        aliases["answer"] = answer_text(assertions, canonical.get("status_reason"), canonical.get("status"))
        if "answer" in result:
            active_contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else {}
            active_properties = active_contract.get("properties") if isinstance(active_contract.get("properties"), dict) else {}
            result["answer"] = conform_value(aliases["answer"], active_properties.get("answer", {}), active_contract, "answer")

    trig, specifications = trig_for_claims(case_id, claims, source)
    self_check = check_trig(trig, specifications)
    if not self_check["passed"]:
        canonical["status"] = "partial" if claims else "failed"
        append_status_reason(canonical, "Generated TriG failed its internal structure self-check.")
        if result.get("status") == "success":
            result["status"] = canonical["status"]
        if "status_reason" in result:
            result["status_reason"] = canonical["status_reason"]
    changes.append({
        "sequence": len(changes) + 1,
        "operation": "validated",
        "target_ids": [],
        "reason": "Performed export-time internal TriG graph-shape and output-contract checks; no external RDF validation was performed.",
        "validation_errors": self_check["error_count"] + len(unmet),
    })
    if "change_records" in result:
        result["change_records"] = changes

    verification_note = "Loaded from WORK/verification.json without claiming new scientific verification."
    if verification_supplied:
        output_verification = copy.deepcopy(verification)
    else:
        generated_errors = list(errors) + list(self_check["errors"]) + ["Unsatisfied contract field: " + field for field in unmet]
        note = verification_error or "No usable WORK/verification.json was supplied; this report covers export/structure checks only."
        output_verification = generated_verification(case_id, generated_errors, note)
        verification_note = "Generated for export/structure checks because no usable canonical verification was supplied."

    provenance = {
        "schema": "nanopublication/export-provenance/v1",
        "case_id": case_id,
        "export_status": result.get("status", canonical["status"]),
        "input_files": {
            "nanopubs": str(work / "nanopubs.json"),
            "case": str(case_path) if case_path else None,
            "verification": str(verification_path) if verification_supplied else None,
        },
        "nanopublication_count": len(claims),
        "nanopublication_urns": specifications,
        "draft": {
            "local_only": True,
            "registered": False,
            "signed": False,
            "trusty_uri": False,
            "urn_derivation": "SHA-256 of stable JSON containing case_id and the complete canonical nanopublication; no random UUID.",
        },
        "structure_self_check": self_check,
        "external_rdf_validation": {
            "performed": False,
            "status": "not_performed",
            "reason": "Only standard-library structural/token checks were run; no external RDF parser, validator, registry, or network was used.",
        },
        "contract_mapping": mapping,
        "verification_error_count": verification_error_count,
        "export_input_error_count": len(errors),
        "unsatisfied_contract_fields": unmet,
    }
    report = markdown_report(result, canonical, mapping, output_verification, verification_supplied, self_check)
    verify_report = markdown_verify(output_verification, verification_note)

    claim_rows = []
    evidence_rows = []
    for assertion in assertions:
        claim_rows.append({
            "assertion_id": assertion["assertion_id"],
            "text": assertion["text"],
            "subject": assertion["subject"],
            "relation": assertion["relation"],
            "relation_detail": assertion["relation_detail"],
            "object": csv_cell(assertion["object"]),
            "polarity": assertion["polarity"],
            "claim_type": assertion["claim_type"],
            "derivation": assertion["derivation"],
            "qualifiers": csv_cell(assertion["qualifiers"]),
            "support_status": assertion["support_status"],
            "evidence_ids": ";".join(item["evidence_id"] for item in assertion["evidence"]),
            "confidence_level": assertion["confidence"]["level"],
            "confidence_rationale": assertion["confidence"]["rationale"],
            "notes": assertion["notes"],
        })
        for evidence in assertion["evidence"]:
            evidence_rows.append({
                "evidence_id": evidence["evidence_id"],
                "assertion_id": assertion["assertion_id"],
                "source_id": evidence["source_id"],
                "quote": evidence["quote"],
                "pdf_page": evidence["location"]["pdf_page"],
                "anchor_id": evidence["location"]["anchor_id"],
                "section": evidence["location"].get("section"),
                "char_start": evidence["location"].get("char_start"),
                "char_end": evidence["location"].get("char_end"),
                "role": evidence["role"],
                "match_type": evidence["match_type"],
                "supports": evidence["supports"],
            })
    claim_fields = [
        "assertion_id", "text", "subject", "relation", "relation_detail", "object",
        "polarity", "claim_type", "derivation", "qualifiers", "support_status",
        "evidence_ids", "confidence_level", "confidence_rationale", "notes",
    ]
    evidence_fields = [
        "evidence_id", "assertion_id", "source_id", "quote", "pdf_page",
        "anchor_id", "section", "char_start", "char_end", "role", "match_type", "supports",
    ]
    jsonl = "".join(stable_json(claim) + "\n" for claim in claims)
    artifacts = {
        "result.json": stable_json(result, pretty=True) + "\n",
        "nanopublications.jsonl": jsonl,
        "claims.csv": csv_text(claim_fields, claim_rows),
        "evidence.csv": csv_text(evidence_fields, evidence_rows),
        "provenance.json": stable_json(provenance, pretty=True) + "\n",
        "verification.json": stable_json(output_verification, pretty=True) + "\n",
        "verify_report.md": verify_report,
        "report.md": report,
        "nanopublications.trig": trig,
    }
    for name, content in artifacts.items():
        atomic_write(out / name, content)
    entries = []
    for name in artifacts:
        path = out / name
        entries.append({"path": name, "sha256": sha256_file(path), "bytes": path.stat().st_size})
    manifest = {
        "schema": "nanopublication/artifacts-manifest/v1",
        "case_id": case_id,
        "artifacts": entries,
        "manifest_self_included": False,
        "self_exclusion_reason": "A cryptographic self-hash would change the manifest recursively.",
    }
    atomic_write(out / "artifacts_manifest.json", stable_json(manifest, pretty=True) + "\n")

    final_status = result.get("status", canonical["status"])
    if final_status == "failed":
        code = 2
    elif errors or verification_error_count or unmet or not self_check["passed"]:
        code = 1
    else:
        code = 0
    return code, {
        "case_id": case_id,
        "status": final_status,
        "nanopublications": len(claims),
        "output": str(out),
        "verification_errors": verification_error_count,
        "export_errors": len(errors) + len(unmet) + self_check["error_count"],
    }


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--work", required=True, help="Directory containing nanopubs.json and optional verification.json")
    result.add_argument("--out", required=True, help="Output directory (normally /app/output in the runtime)")
    result.add_argument("--case", required=True, help="Path to case.json (or a case ID for an unreadable-case failure envelope)")
    return result


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parser().parse_args(argv)
    try:
        code, summary = export(Path(args.work), Path(args.out), args.case)
        print(stable_json(summary))
        return code
    except (OSError, UnicodeError, TypeError, ValueError, OverflowError) as exc:
        # Output failures cannot honestly be reported as success. The normal
        # missing/corrupt-input path is handled inside export and still writes
        # all required fallback artifacts.
        print(stable_json({"status": "failed", "error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
