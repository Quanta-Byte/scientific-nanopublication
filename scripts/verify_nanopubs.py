#!/usr/bin/env python3
"""Offline verifier for canonical nanopublication extraction packages.

Only Python's standard library is used.  The verifier deliberately treats source
quotes as exact, contiguous spans; normalized matching is diagnostic only.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from prepare_case import REFERENCE_HEADING, section_key


PREDICATES = {
    "has_property", "has_value", "uses_method", "uses_material",
    "evaluated_on", "outperforms", "underperforms", "causes", "increases",
    "decreases", "associated_with", "correlates_with", "part_of",
    "instance_of", "has_limitation", "defines", "supports", "contradicts",
}
CLAIM_TYPES = {
    "finding", "method", "result", "definition", "background", "limitation",
    "assumption",
}
POLARITIES = {"affirm", "negate", "unknown"}
MODALITIES = {"asserted", "hedged", "hypothesis"}
CLAIM_STATUSES = {"asserted", "uncertain", "conflicted"}
SUPPORTS = {"direct", "indirect", "contradicts"}
CONFLICT_STATUSES = {"unresolved", "resolved", "accepted"}
UNCERTAINTY_KINDS = {
    "missing_field", "unreadable_material", "ambiguous_scope", "ocr_uncertain",
    "cross_language", "offline_doi", "other",
}
CONFIDENCE_LEVELS = {"high", "medium", "low"}
CONFIDENCE_BASES = {
    "text_explicit", "figure_caption", "table_caption", "cross_section_inference",
}

TOP_FIELDS = {
    "schema", "case_id", "source", "coverage", "nanopublications", "conflicts",
    "uncertainties", "status", "status_reason",
}
SOURCE_FIELDS = {
    "source_id", "title", "authors", "year", "version", "version_type", "doi",
    "arxiv", "url", "venue", "material_path", "sha256",
}
COVERAGE_FIELDS = {"scope", "included_sections", "excluded_sections", "reason"}
CLAIM_FIELDS = {
    "id", "assertion", "claim_type", "source_candidate_id", "derived_from",
    "subject", "predicate", "predicate_surface", "object", "qualifiers",
    "polarity", "modality", "evidence", "provenance", "confidence", "status",
    "conflict_group", "dup_of",
}
EVIDENCE_FIELDS = {
    "anchor_id", "page", "quote", "support", "covers", "why_not_shorter",
    "fig_table_ref",
}
CONFLICT_FIELDS = {"conflict_group", "claim_ids", "reason", "status"}
UNCERTAINTY_FIELDS = {"kind", "detail", "claim_ids", "anchor_ids"}
ANCHOR_FIELDS = {"anchor_id", "page", "page_end", "kind", "section", "text"}
CANDIDATE_FIELDS = {"candidate_id", "anchor_id", "page", "section", "text"}

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_])[-+]?(?:(?:\d{1,3}(?:,\d{3})+)|(?:\d+))(?:\.\d+)?"
    r"(?:[eE][-+]?\d+)?|(?<![A-Za-z0-9_.])[-+]?\.\d+(?:[eE][-+]?\d+)?"
)
WORD_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "by", "can", "for",
    "from", "had", "has", "have", "in", "into", "is", "it", "its", "of", "on",
    "or", "our", "that", "the", "their", "this", "those", "these", "to", "was",
    "were", "will", "with", "using", "used", "use", "via", "than", "then",
}
NEGATION_RE = re.compile(
    r"\b(?:do|does|did|is|are|was|were|has|have|had|can|could|may|might|will|would|should)\s+not\b"
    r"|\bnot\s+(?:significantly\s+)?(?:increase|decrease|improve|reduce|change|affect|"
    r"associat|correlat|differ|outperform|underperform|cause|show|demonstrate)\w*\b"
    r"|\bno\s+(?:significant\s+)?(?:increase|decrease|change|effect|difference|association|"
    r"correlation|improvement|reduction|evidence)\b"
    r"|\b(?:not|no)\s+(?:statistically\s+)?significant\b|\bnon[- ]significant\b"
    r"|\bfailed\s+to\b|\bneither\b|\bnever\b|未(?!来)(?:见|能|达|发生|显示|发现|显著)?|没有|并无|并未|并不|不(?:增加|降低|改善|影响|相关|显著|支持|导致)",
    re.IGNORECASE,
)
HEDGE_RE = re.compile(
    r"\b(?:may|might|could|possibly|potentially|appears?|seems?|suggests?|suggested|"
    r"hypothesi[sz]e[sd]?|hypothes[ei]s|proposes?|proposed|likely)\b|可能|或许|推测|提示|假设|有望",
    re.IGNORECASE,
)
CAUSE_RE = re.compile(
    r"\b(?:causes?|caused|causing|leads?\s+to|led\s+to|results?\s+in|resulted\s+in|"
    r"drives?|induces?|produces?)\b|导致|引起|造成|促使",
    re.IGNORECASE,
)
CONDITION_RE = re.compile(
    r"\b(?:if|unless|when(?!\s+compared\b)|whenever|under\s+(?:the\s+)?(?:condition|conditions)|"
    r"conditional\s+on|only\s+when|after\s+(?:treatment|exposure|incubation)|"
    r"during\s+(?:treatment|exposure|incubation))\b|如果|若|当.{0,30}时|"
    r"在.{0,40}(?:条件|情况|环境)下|仅在|只有在",
    re.IGNORECASE,
)
COMPARATIVE_RE = re.compile(
    r"\b(?:outperform\w*|underperform\w*|better\s+than|worse\s+than|higher\s+than|"
    r"lower\s+than|greater\s+than|smaller\s+than|faster\s+than|slower\s+than|"
    r"(?:better|worse|higher|lower|greater|smaller)(?:\s+\w+){0,2}|"
    r"more\s+(?:\w+\s+){0,3}than|less\s+(?:\w+\s+){0,3}than|compared\s+(?:with|to))\b"
    r"|优于|劣于|高于|低于|相比|较.{0,20}(?:高|低|好|差)",
    re.IGNORECASE,
)
RELATION_CUES = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:increase[sd]?|increasing|rise[sn]?|rose)\b|增加|提高|上升",
        r"\b(?:decrease[sd]?|decreasing|reduces?|reduced|decline[sd]?|fell)\b|降低|减少|下降",
        r"\b(?:improves?|improved|improvement)\b|改善|改进",
        r"\b(?:worsens?|worsened)\b|恶化",
        r"\b(?:outperforms?|outperformed|underperforms?|underperformed)\b|优于|劣于",
        r"\b(?:causes?|caused|leads?\s+to|results?\s+in)\b|导致|引起",
        r"\b(?:associated\s+with|correlates?\s+with|correlated\s+with)\b|相关",
        r"\b(?:uses?|used|using|applies?|applied)\b|使用|采用",
        r"\b(?:defines?|defined)\b|定义",
        r"\b(?:evaluated\s+on|tested\s+on|measured)\b|评估|测量",
    )
]
METRIC_RE = re.compile(
    r"\b(?:accuracy|precision|recall|f1|auc|loss|error|specificity|sensitivity|latency|throughput)\b"
    r"|准确率|精度|召回率|损失|误差|特异性|敏感性|延迟|吞吐量",
    re.IGNORECASE,
)
INFERENCE_REASON_RE = re.compile(
    r"\b(?:calculat\w*|comput\w*|deriv\w*|infer\w*|subtract\w*|difference|ratio|"
    r"percentage\s+change|sum|summed|converted|conversion)\b|计算|推导|推算|差值|比值|"
    r"求和|换算|折算|间接",
    re.IGNORECASE,
)


class Results:
    """Mutable, deterministically ordered verification result buckets."""

    def __init__(self) -> None:
        self.blocking_failures: List[Dict[str, Any]] = []
        self.major_failures: List[Dict[str, Any]] = []
        self.warnings: List[Dict[str, Any]] = []
        self.human_review: List[Dict[str, Any]] = []

    def add(
        self,
        code: str,
        severity: str,
        message: str,
        path: str,
        **context: Any,
    ) -> None:
        item: Dict[str, Any] = {
            "code": code,
            "severity": severity,
            "message": message,
            "path": path,
        }
        for key in ("claim_id", "candidate_id", "anchor_id", "conflict_group"):
            value = context.get(key)
            if value not in (None, ""):
                item[key] = str(value)
        target = {
            "blocking": self.blocking_failures,
            "major": self.major_failures,
            "warning": self.warnings,
        }[severity]
        target.append(item)

    def review(self, code: str, message: str, path: str, **context: Any) -> None:
        item: Dict[str, Any] = {"code": code, "message": message, "path": path}
        for key in ("claim_id", "candidate_id", "anchor_id"):
            value = context.get(key)
            if value not in (None, ""):
                item[key] = str(value)
        self.human_review.append(item)


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def nonempty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def meaningful(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict, tuple, set)):
        return bool(value)
    return True


def normalized_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).split())


def search_text(value: Any) -> str:
    text = normalized_text(value).casefold()
    return " ".join(re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).split())


def content_tokens(value: Any) -> List[str]:
    if not isinstance(value, str):
        return []
    tokens = []
    for token in WORD_RE.findall(unicodedata.normalize("NFKC", value).casefold()):
        if token in STOP_WORDS or token.isdigit() or len(token) < 3:
            continue
        if token.endswith("'s"):
            token = token[:-2]
        if len(token) > 4 and token.endswith("s") and not token.endswith("ss"):
            token = token[:-1]
        tokens.append(token)
    return tokens


def entity_text(value: Any) -> str:
    if isinstance(value, dict):
        text = value.get("text", "")
        return text if isinstance(text, str) else ""
    return ""


def claim_context(claim: Any, index: int) -> Dict[str, Any]:
    if isinstance(claim, dict) and isinstance(claim.get("id"), str):
        return {"claim_id": claim["id"]}
    return {"claim_id": "index:%d" % index}


def require_fields(
    results: Results,
    obj: Dict[str, Any],
    required: Iterable[str],
    path: str,
    **context: Any,
) -> None:
    for field in sorted(required):
        if field not in obj:
            results.add("V01", "blocking", "Missing required field '%s'." % field,
                        path + "." + field, **context)


def parse_page(value: Any) -> Optional[int]:
    if is_int(value):
        return value
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def load_inputs(
    work: Path, results: Results
) -> Tuple[Optional[Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
    doc: Optional[Any] = None
    anchors: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []

    nanopubs_path = work / "nanopubs.json"
    try:
        with nanopubs_path.open("r", encoding="utf-8-sig") as handle:
            doc = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        results.add("V01", "blocking", "Cannot parse nanopubs.json: %s" % exc,
                    "nanopubs.json")

    anchors_path = work / "anchors.csv"
    try:
        with anchors_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fields = set(reader.fieldnames or [])
            for field in sorted(ANCHOR_FIELDS - fields):
                results.add("V01", "blocking", "anchors.csv lacks column '%s'." % field,
                            "anchors.csv")
            for line_number, row in enumerate(reader, 2):
                if None in row:
                    results.add("V01", "blocking", "CSV row has more values than headers.",
                                "anchors.csv:%d" % line_number)
                anchors.append(dict(row))
    except (OSError, UnicodeError, csv.Error) as exc:
        results.add("V01", "blocking", "Cannot parse anchors.csv: %s" % exc,
                    "anchors.csv")

    candidates_path = work / "candidates.jsonl"
    try:
        with candidates_path.open("r", encoding="utf-8-sig") as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError as exc:
                    results.add("V01", "blocking",
                                "Cannot parse candidates.jsonl line %d: %s" % (line_number, exc),
                                "candidates.jsonl:%d" % line_number)
                    continue
                if not isinstance(item, dict):
                    results.add("V01", "blocking", "Candidate row must be a JSON object.",
                                "candidates.jsonl:%d" % line_number)
                    continue
                item["__line__"] = line_number
                candidates.append(item)
    except (OSError, UnicodeError) as exc:
        results.add("V01", "blocking", "Cannot parse candidates.jsonl: %s" % exc,
                    "candidates.jsonl")
    return doc, anchors, candidates


def validate_structure(
    doc: Any,
    anchors: List[Dict[str, Any]],
    candidates: List[Dict[str, Any]],
    results: Results,
) -> None:
    seen_anchors: Dict[str, int] = {}
    for index, anchor in enumerate(anchors):
        path = "anchors[%d]" % index
        require_fields(results, anchor, ANCHOR_FIELDS, path)
        anchor_id = anchor.get("anchor_id")
        if not nonempty_text(anchor_id):
            results.add("V01", "blocking", "anchor_id must be a non-empty string.",
                        path + ".anchor_id")
        elif anchor_id in seen_anchors:
            results.add("V01", "blocking", "Duplicate anchor_id '%s'." % anchor_id,
                        path + ".anchor_id", anchor_id=anchor_id)
        else:
            seen_anchors[anchor_id] = index
        page = parse_page(anchor.get("page"))
        page_end = parse_page(anchor.get("page_end"))
        if page is None or page_end is None or page < 1 or page_end < page:
            results.add("V01", "blocking", "Anchor page/page_end must be a valid page range.",
                        path, anchor_id=anchor_id if isinstance(anchor_id, str) else None)
        for field in ("kind", "section", "text"):
            if field in anchor and not isinstance(anchor[field], str):
                results.add("V01", "blocking", "%s must be a string." % field,
                            path + "." + field)

    seen_candidates: Dict[str, int] = {}
    for index, candidate in enumerate(candidates):
        path = "candidates[%d]" % index
        require_fields(results, candidate, CANDIDATE_FIELDS, path)
        candidate_id = candidate.get("candidate_id")
        if not nonempty_text(candidate_id):
            results.add("V01", "blocking", "candidate_id must be a non-empty string.",
                        path + ".candidate_id")
        elif candidate_id in seen_candidates:
            results.add("V01", "blocking", "Duplicate candidate_id '%s'." % candidate_id,
                        path + ".candidate_id", candidate_id=candidate_id)
        else:
            seen_candidates[candidate_id] = index
        for field in ("anchor_id", "section", "text"):
            if field in candidate and not isinstance(candidate[field], str):
                results.add("V01", "blocking", "%s must be a string." % field,
                            path + "." + field)

    if not isinstance(doc, dict):
        if doc is not None:
            results.add("V01", "blocking", "nanopubs.json top level must be an object.",
                        "nanopubs")
        return
    require_fields(results, doc, TOP_FIELDS, "nanopubs")
    if doc.get("schema") != "nanopublication/input/v1":
        results.add("V01", "blocking", "schema must equal 'nanopublication/input/v1'.",
                    "nanopubs.schema")
    if not nonempty_text(doc.get("case_id")):
        results.add("V01", "blocking", "case_id must be a non-empty string.",
                    "nanopubs.case_id")
    if doc.get("status") not in {"success", "partial", "failed"}:
        results.add("V01", "blocking", "status must be success, partial, or failed.",
                    "nanopubs.status")
    if "status_reason" in doc and doc["status_reason"] is not None and not isinstance(doc["status_reason"], str):
        results.add("V01", "blocking", "status_reason must be a string or null.",
                    "nanopubs.status_reason")

    source = doc.get("source")
    if not isinstance(source, dict):
        results.add("V01", "blocking", "source must be an object.", "nanopubs.source")
    else:
        require_fields(results, source, SOURCE_FIELDS, "nanopubs.source")
        if not nonempty_text(source.get("source_id")):
            results.add("V01", "blocking", "source_id must be a non-empty string.",
                        "nanopubs.source.source_id")
        if "authors" in source and not isinstance(source["authors"], list):
            results.add("V01", "blocking", "authors must be an array.",
                        "nanopubs.source.authors")

    coverage = doc.get("coverage")
    if not isinstance(coverage, dict):
        results.add("V01", "blocking", "coverage must be an object.", "nanopubs.coverage")
    else:
        require_fields(results, coverage, COVERAGE_FIELDS, "nanopubs.coverage")
        for field in ("included_sections", "excluded_sections"):
            if field in coverage and not isinstance(coverage[field], list):
                results.add("V01", "blocking", "%s must be an array." % field,
                            "nanopubs.coverage." + field)

    claims = doc.get("nanopublications")
    if not isinstance(claims, list):
        results.add("V01", "blocking", "nanopublications must be an array.",
                    "nanopubs.nanopublications")
        claims = []
    seen_np: set = set()
    for index, claim in enumerate(claims):
        path = "nanopubs.nanopublications[%d]" % index
        context = claim_context(claim, index)
        if not isinstance(claim, dict):
            results.add("V01", "blocking", "Nanopublication must be an object.", path, **context)
            continue
        require_fields(results, claim, CLAIM_FIELDS, path, **context)
        claim_id = claim.get("id")
        if isinstance(claim_id, str):
            if claim_id in seen_np:
                # V04 owns duplicate diagnostics.
                pass
            seen_np.add(claim_id)
        for field in ("assertion", "predicate_surface"):
            if field in claim and not nonempty_text(claim[field]):
                results.add("V01", "blocking", "%s must be a non-empty string." % field,
                            path + "." + field, **context)
        if "claim_type" in claim and claim["claim_type"] not in CLAIM_TYPES:
            results.add("V01", "blocking", "Invalid claim_type.", path + ".claim_type", **context)
        for field in ("subject", "object"):
            value = claim.get(field)
            if not isinstance(value, dict) or not isinstance(value.get("text"), str) or "id" not in value:
                results.add("V01", "blocking", "%s must be an object with text and id." % field,
                            path + "." + field, **context)
        if not isinstance(claim.get("qualifiers"), dict):
            results.add("V01", "blocking", "qualifiers must be an object.",
                        path + ".qualifiers", **context)
        if "polarity" in claim and claim["polarity"] not in POLARITIES:
            results.add("V01", "blocking", "Invalid polarity.", path + ".polarity", **context)
        if "modality" in claim and claim["modality"] not in MODALITIES:
            results.add("V01", "blocking", "Invalid modality.", path + ".modality", **context)
        if "status" in claim and claim["status"] not in CLAIM_STATUSES:
            results.add("V01", "blocking", "Invalid nanopublication status.",
                        path + ".status", **context)
        derived = claim.get("derived_from")
        if not isinstance(derived, list) or not derived or not all(nonempty_text(x) for x in derived):
            results.add("V01", "blocking", "derived_from must be a non-empty array of CAND ids.",
                        path + ".derived_from", **context)
        if not isinstance(claim.get("source_candidate_id"), str):
            results.add("V01", "blocking", "source_candidate_id must be a string.",
                        path + ".source_candidate_id", **context)
        evidence = claim.get("evidence")
        if not isinstance(evidence, list):
            results.add("V01", "blocking", "evidence must be an array.", path + ".evidence", **context)
            evidence = []
        for evidence_index, item in enumerate(evidence):
            evidence_path = path + ".evidence[%d]" % evidence_index
            if not isinstance(item, dict):
                results.add("V01", "blocking", "Evidence item must be an object.",
                            evidence_path, **context)
                continue
            require_fields(results, item, EVIDENCE_FIELDS, evidence_path, **context)
            for field in ("anchor_id", "quote"):
                if field in item and not isinstance(item[field], str):
                    results.add("V01", "blocking", "%s must be a string." % field,
                                evidence_path + "." + field, **context)
            if "page" in item and not is_int(item["page"]):
                results.add("V01", "blocking", "evidence.page must be an integer.",
                            evidence_path + ".page", **context)
            if "support" in item and item["support"] not in SUPPORTS:
                results.add("V01", "blocking", "Invalid evidence support value.",
                            evidence_path + ".support", **context)
            if "covers" in item and not isinstance(item["covers"], list):
                results.add("V01", "blocking", "covers must be an array.",
                            evidence_path + ".covers", **context)
        if not isinstance(claim.get("provenance"), dict):
            results.add("V01", "blocking", "provenance must be an object.",
                        path + ".provenance", **context)
        confidence = claim.get("confidence")
        if not isinstance(confidence, dict):
            results.add("V01", "blocking", "confidence must be an object.",
                        path + ".confidence", **context)
        else:
            require_fields(results, confidence, {"level", "basis", "reason"},
                           path + ".confidence", **context)

    conflicts = doc.get("conflicts")
    if not isinstance(conflicts, list):
        results.add("V01", "blocking", "conflicts must be an array.", "nanopubs.conflicts")
    else:
        for index, conflict in enumerate(conflicts):
            path = "nanopubs.conflicts[%d]" % index
            if not isinstance(conflict, dict):
                results.add("V01", "blocking", "Conflict item must be an object.", path)
                continue
            require_fields(results, conflict, CONFLICT_FIELDS, path)
            if not isinstance(conflict.get("claim_ids"), list):
                results.add("V01", "blocking", "claim_ids must be an array.", path + ".claim_ids")
            if "status" in conflict and conflict["status"] not in CONFLICT_STATUSES:
                results.add("V01", "blocking", "Invalid conflict status.", path + ".status")

    uncertainties = doc.get("uncertainties")
    if not isinstance(uncertainties, list):
        results.add("V01", "blocking", "uncertainties must be an array.", "nanopubs.uncertainties")
    else:
        for index, uncertainty in enumerate(uncertainties):
            path = "nanopubs.uncertainties[%d]" % index
            if not isinstance(uncertainty, dict):
                results.add("V01", "blocking", "Uncertainty item must be an object.", path)
                continue
            require_fields(results, uncertainty, UNCERTAINTY_FIELDS, path)
            if "kind" in uncertainty and uncertainty["kind"] not in UNCERTAINTY_KINDS:
                results.add("V01", "blocking", "Invalid uncertainty kind.", path + ".kind")
            for field in ("claim_ids", "anchor_ids"):
                if field in uncertainty and not isinstance(uncertainty[field], list):
                    results.add("V01", "blocking", "%s must be an array." % field, path + "." + field)


def verify_document(
    doc: Any,
    anchors: List[Dict[str, Any]],
    candidates: List[Dict[str, Any]],
    requested_case: Optional[str],
    results: Results,
) -> None:
    validate_structure(doc, anchors, candidates, results)

    anchor_map: Dict[str, Dict[str, Any]] = {}
    for anchor in anchors:
        anchor_id = anchor.get("anchor_id")
        if nonempty_text(anchor_id) and anchor_id not in anchor_map:
            anchor_map[anchor_id] = anchor
    candidate_map: Dict[str, Dict[str, Any]] = {}
    for candidate in candidates:
        candidate_id = candidate.get("candidate_id")
        if nonempty_text(candidate_id) and candidate_id not in candidate_map:
            candidate_map[candidate_id] = candidate

    # V05 also verifies that the supplied candidate index itself points to real anchors.
    for index, candidate in enumerate(candidates):
        candidate_id = candidate.get("candidate_id")
        anchor_id = candidate.get("anchor_id")
        context = {"candidate_id": candidate_id, "anchor_id": anchor_id}
        anchor = anchor_map.get(anchor_id) if isinstance(anchor_id, str) else None
        if anchor is None:
            results.add("V05", "blocking", "Candidate references a missing anchor.",
                        "candidates[%d].anchor_id" % index, **context)
        else:
            page = parse_page(candidate.get("page"))
            start, end = parse_page(anchor.get("page")), parse_page(anchor.get("page_end"))
            if page is None or start is None or end is None or not start <= page <= end:
                results.add("V05", "blocking", "Candidate page is outside its anchor page range.",
                            "candidates[%d].page" % index, **context)
            candidate_text = candidate.get("text")
            if isinstance(candidate_text, str) and candidate_text not in str(anchor.get("text") or ""):
                results.add("V05", "blocking", "Candidate text is not an exact span of its anchor.",
                            "candidates[%d].text" % index, **context)
            if (candidate.get("section") or "") != (anchor.get("section") or ""):
                results.add("V05", "blocking", "Candidate section does not match its anchor.",
                            "candidates[%d].section" % index, **context)

    if not isinstance(doc, dict):
        return
    if not nonempty_text(doc.get("case_id")):
        results.add("V02", "blocking", "case_id must be present and non-empty.", "nanopubs.case_id")
    elif requested_case is not None and doc.get("case_id") != requested_case:
        results.add("V02", "blocking", "case_id does not match --case.", "nanopubs.case_id")

    source = doc.get("source") if isinstance(doc.get("source"), dict) else {}
    source_id = source.get("source_id")
    source_hash = source.get("sha256")
    coverage = doc.get("coverage") if isinstance(doc.get("coverage"), dict) else {}
    included_sections = {
        section_key(value) for value in coverage.get("included_sections", [])
        if isinstance(value, str) and normalized_text(value)
    } if isinstance(coverage.get("included_sections"), list) else set()
    excluded_sections = {
        section_key(value) for value in coverage.get("excluded_sections", [])
        if isinstance(value, str) and normalized_text(value)
    } if isinstance(coverage.get("excluded_sections"), list) else set()
    if not isinstance(source_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", source_hash):
        results.add("V03", "blocking", "source.sha256 must be 64 lowercase hexadecimal characters.",
                    "nanopubs.source.sha256")

    claims = doc.get("nanopublications")
    if not isinstance(claims, list):
        claims = []
    valid_claims: List[Tuple[int, Dict[str, Any]]] = [
        (index, claim) for index, claim in enumerate(claims) if isinstance(claim, dict)
    ]
    claim_ids = {
        claim.get("id") for _, claim in valid_claims if isinstance(claim.get("id"), str)
    }
    seen_np: set = set()
    for index, claim in valid_claims:
        claim_id = claim.get("id")
        path = "nanopubs.nanopublications[%d].id" % index
        context = claim_context(claim, index)
        if not isinstance(claim_id, str) or not re.fullmatch(r"NP\d{1,6}", claim_id):
            results.add("V04", "blocking", "id must match ^NP\\d{1,6}$.", path, **context)
        elif claim_id in seen_np:
            results.add("V04", "blocking", "Duplicate nanopublication id '%s'." % claim_id,
                        path, **context)
        if isinstance(claim_id, str):
            seen_np.add(claim_id)

        base_path = "nanopubs.nanopublications[%d]" % index
        provenance = claim.get("provenance")
        if not isinstance(provenance, dict):
            provenance = {}
        if provenance.get("source_id") != source_id:
            results.add("V03", "blocking", "provenance.source_id does not match source.source_id.",
                        base_path + ".provenance.source_id", **context)
        if provenance.get("material_sha256") != source_hash:
            results.add("V03", "blocking", "provenance.material_sha256 does not match source.sha256.",
                        base_path + ".provenance.material_sha256", **context)
        if provenance.get("extraction") != "agent_assertion_extraction":
            results.add("V03", "blocking", "provenance.extraction must be agent_assertion_extraction.",
                        base_path + ".provenance.extraction", **context)

        source_candidate_id = claim.get("source_candidate_id")
        if not isinstance(source_candidate_id, str) or source_candidate_id not in candidate_map:
            results.add("V05", "blocking", "source_candidate_id does not exist in candidates.jsonl.",
                        base_path + ".source_candidate_id",
                        candidate_id=source_candidate_id if isinstance(source_candidate_id, str) else None,
                        **context)
        derived = claim.get("derived_from")
        if isinstance(derived, list):
            for derived_index, candidate_id in enumerate(derived):
                if not isinstance(candidate_id, str) or candidate_id not in candidate_map:
                    results.add("V05", "blocking", "derived_from references a missing CAND id.",
                                base_path + ".derived_from[%d]" % derived_index,
                                candidate_id=candidate_id if isinstance(candidate_id, str) else None,
                                **context)

        evidence = claim.get("evidence")
        if not isinstance(evidence, list):
            evidence = []
        supporting_quotes: List[str] = []
        direct_quotes: List[str] = []
        normalized_evidence: List[str] = []
        has_indirect = False
        for evidence_index, item in enumerate(evidence):
            if not isinstance(item, dict):
                continue
            evidence_path = base_path + ".evidence[%d]" % evidence_index
            anchor_id = item.get("anchor_id")
            anchor = anchor_map.get(anchor_id) if isinstance(anchor_id, str) else None
            local_context = dict(context)
            local_context["anchor_id"] = anchor_id
            if anchor is None:
                results.add("V05", "blocking", "Evidence references a missing anchor.",
                            evidence_path + ".anchor_id", **local_context)
                continue
            evidence_section = section_key(anchor.get("section"))
            if included_sections and evidence_section not in included_sections:
                results.add("V23", "blocking", "Evidence lies outside coverage.included_sections.",
                            evidence_path + ".anchor_id", **local_context)
            if evidence_section in excluded_sections:
                results.add("V23", "blocking", "Evidence lies in coverage.excluded_sections.",
                            evidence_path + ".anchor_id", **local_context)
            if REFERENCE_HEADING.fullmatch(evidence_section) and evidence_section not in included_sections:
                results.add("V23", "blocking", "Reference or acknowledgment evidence requires explicit inclusion.",
                            evidence_path + ".anchor_id", **local_context)
            page = item.get("page")
            start, end = parse_page(anchor.get("page")), parse_page(anchor.get("page_end"))
            if is_int(page) and start is not None and end is not None and not start <= page <= end:
                results.add("V06", "blocking", "evidence.page is outside anchor page..page_end.",
                            evidence_path + ".page", **local_context)
            quote = item.get("quote")
            anchor_text = anchor.get("text")
            if isinstance(quote, str) and isinstance(anchor_text, str):
                if quote not in anchor_text:
                    results.add("V07", "blocking",
                                "quote is not an exact contiguous span within its single anchor; cross-anchor joins are never accepted.",
                                evidence_path + ".quote", **local_context)
                    normalized_quote = normalized_text(quote).casefold()
                    normalized_anchor = normalized_text(anchor_text).casefold()
                    if normalized_quote and normalized_quote in normalized_anchor:
                        results.review(
                            "V07",
                            "Quote matches only after NFKC/whitespace normalization; inspect and restore the exact source span.",
                            evidence_path + ".quote", **local_context,
                        )
            if item.get("support") in {"direct", "indirect"} and isinstance(quote, str):
                supporting_quotes.append(quote)
                normalized_evidence.append(normalized_text(quote))
            if item.get("support") == "direct" and isinstance(quote, str):
                direct_quotes.append(quote)
            if item.get("support") == "indirect":
                has_indirect = True

            why = item.get("why_not_shorter")
            if isinstance(quote, str) and (len(quote) > 400 or is_multi_sentence(quote)) and not nonempty_text(why):
                results.add("V08", "major",
                            "Long or multi-sentence quote requires why_not_shorter.",
                            evidence_path + ".why_not_shorter", **local_context)

        # V09: a repeated/contained span adds no textual information.
        quote_items = [item for item in evidence if isinstance(item, dict) and isinstance(item.get("quote"), str)]
        for left in range(len(quote_items)):
            for right in range(left + 1, len(quote_items)):
                a = normalized_text(quote_items[left].get("quote")).casefold()
                b = normalized_text(quote_items[right].get("quote")).casefold()
                if not a or not b:
                    continue
                if a == b or a in b or b in a:
                    results.add(
                        "V09", "major",
                        "Evidence quotes %d and %d are identical or one is a no-new-information slice of the other."
                        % (left, right), base_path + ".evidence", **context,
                    )

        # V10: NP/CAND identifiers are explicitly removed before numeric extraction.
        assertion = claim.get("assertion") if isinstance(claim.get("assertion"), str) else ""
        object_text = entity_text(claim.get("object"))
        claim_numbers = numeric_tokens(assertion + " " + object_text)
        evidence_numbers = numeric_tokens(" ".join(supporting_quotes))
        missing_numbers = sorted(claim_numbers - evidence_numbers, key=lambda value: str(value))
        confidence = claim.get("confidence") if isinstance(claim.get("confidence"), dict) else {}
        reason = confidence.get("reason") if isinstance(confidence.get("reason"), str) else ""
        if claim_numbers and has_indirect and not INFERENCE_REASON_RE.search(reason):
            results.add("V10", "major",
                        "Numerical claim uses indirect evidence but confidence.reason does not explain the calculation/derivation.",
                        base_path + ".confidence.reason", **context)
        if missing_numbers and not (has_indirect and INFERENCE_REASON_RE.search(reason)):
            results.add("V10", "major",
                        "Scientific number(s) absent from supporting evidence: %s."
                        % ", ".join(format_decimal(value) for value in missing_numbers),
                        base_path + ".evidence", **context)

        evidence_text = " ".join(supporting_quotes)
        for field, value in (
            ("subject", entity_text(claim.get("subject"))),
            ("object", object_text),
            ("predicate_surface", claim.get("predicate_surface")),
        ):
            check_surface(value, evidence_text, base_path + "." + field, results, context)

        predicate = claim.get("predicate")
        if predicate not in PREDICATES:
            results.add("V12", "blocking", "Predicate is not in the controlled vocabulary.",
                        base_path + ".predicate", **context)

        if obviously_nonatomic(assertion):
            results.add("V13", "major", "Assertion appears to coordinate multiple metrics or relations.",
                        base_path + ".assertion", **context)

        candidate = candidate_map.get(source_candidate_id, {}) if isinstance(source_candidate_id, str) else {}
        candidate_text = candidate.get("text") if isinstance(candidate.get("text"), str) else ""
        # A candidate can contain clauses of opposite polarity or different modalities.
        predicate_quotes = [item["quote"] for item in evidence
                            if isinstance(item, dict) and isinstance(item.get("quote"), str)
                            and item.get("support") in ("direct", "indirect")
                            and isinstance(item.get("covers"), list) and "predicate" in item["covers"]]
        source_claim_text = " ".join(predicate_quotes or direct_quotes) or candidate_text
        if claim.get("polarity") == "affirm" and contains_predicate_negation(source_claim_text):
            results.add("V14", "major", "Source contains predicate negation but polarity is affirm.",
                        base_path + ".polarity", **context)

        if claim.get("modality") == "asserted":
            candidate_hedged = bool(HEDGE_RE.search(source_claim_text))
            direct_hedges = [bool(HEDGE_RE.search(quote)) for quote in direct_quotes]
            if candidate_hedged or (direct_hedges and all(direct_hedges)):
                results.add("V15", "major", "Hedged/hypothetical source wording was upgraded to asserted modality.",
                            base_path + ".modality", **context)
            elif any(direct_hedges):
                results.review("V15", "Only some direct evidence is hedged; review modality manually.",
                               base_path + ".modality", **context)

        qualifiers = claim.get("qualifiers") if isinstance(claim.get("qualifiers"), dict) else {}
        if CONDITION_RE.search(source_claim_text):
            condition_recorded = any(
                meaningful(qualifiers.get(field))
                for field in ("scope", "population", "conditions", "time", "location", "other")
            )
            if not condition_recorded:
                results.add("V16", "major", "Explicit source condition is not preserved in qualifiers.",
                            base_path + ".qualifiers", **context)

        comparative = predicate in {"outperforms", "underperforms"} or bool(
            COMPARATIVE_RE.search(assertion + " " + str(claim.get("predicate_surface") or ""))
        )
        if comparative:
            comparator = qualifiers.get("comparator")
            if not meaningful(comparator):
                results.add("V17", "major", "Comparative claim lacks qualifiers.comparator.",
                            base_path + ".qualifiers.comparator", **context)
            elif not surface_in_evidence(comparator, evidence_text):
                results.add("V17", "major", "Comparator is not traceable in supporting evidence.",
                            base_path + ".qualifiers.comparator", **context)

        if predicate == "causes":
            for quote in supporting_quotes:
                association_only = bool(re.search(
                    r"\b(?:associated\s+with|correlates?\s+with|correlated\s+with)\b|相关",
                    quote, re.IGNORECASE,
                ))
                if association_only and not CAUSE_RE.search(quote):
                    results.add("V18", "blocking",
                                "Association/correlation evidence cannot be promoted to a causal predicate.",
                                base_path + ".evidence", **context)
                    break

        confidence = claim.get("confidence") if isinstance(claim.get("confidence"), dict) else {}
        if confidence.get("level") not in CONFIDENCE_LEVELS:
            results.add("V20", "major", "Invalid confidence.level.", base_path + ".confidence.level", **context)
        if confidence.get("basis") not in CONFIDENCE_BASES:
            results.add("V20", "major", "Invalid confidence.basis.", base_path + ".confidence.basis", **context)
        if not nonempty_text(confidence.get("reason")):
            results.add("V20", "major", "confidence.reason must be non-empty.",
                        base_path + ".confidence.reason", **context)

    # V19 is intentionally based only on the five fields specified by the contract.
    duplicate_groups: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {}
    for index, claim in valid_claims:
        try:
            signature = json.dumps(
                [claim.get("subject"), claim.get("predicate"), claim.get("object"), claim.get("qualifiers")],
                ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
            )
        except (TypeError, ValueError):
            continue
        duplicate_groups.setdefault(signature, []).append((index, claim))
    for group in duplicate_groups.values():
        if len(group) < 2:
            continue
        first_id = group[0][1].get("id")
        for index, claim in group[1:]:
            context = claim_context(claim, index)
            if claim.get("dup_of") != first_id:
                results.add("V19", "blocking",
                            "Exact subject/predicate/object/qualifiers duplicate must set dup_of to '%s'." % first_id,
                            "nanopubs.nanopublications[%d].dup_of" % index, **context)
    for index, claim in valid_claims:
        dup_of = claim.get("dup_of")
        if meaningful(dup_of) and (not isinstance(dup_of, str) or dup_of not in claim_ids):
            results.add("V19", "blocking", "dup_of references a missing nanopublication id.",
                        "nanopubs.nanopublications[%d].dup_of" % index, **claim_context(claim, index))

    validate_metadata(source, results)
    validate_conflicts(doc, valid_claims, results)

    # V23 is evaluated after all other substantive checks.
    status = doc.get("status")
    if status == "success":
        if not claims:
            results.add("V23", "blocking", "success requires at least one nanopublication.",
                        "nanopubs.nanopublications")
        if results.blocking_failures:
            results.add("V23", "blocking", "success is incompatible with blocking failures.",
                        "nanopubs.status")
    elif status in {"partial", "failed"} and not nonempty_text(doc.get("status_reason")):
        results.add("V23", "blocking", "partial/failed requires a non-empty status_reason.",
                    "nanopubs.status_reason")

    try:
        stable_json(doc)
    except (TypeError, ValueError, OverflowError) as exc:
        results.add("V24", "blocking", "Input is not stably JSON serializable: %s" % exc,
                    "nanopubs")


def numeric_tokens(text: str) -> set:
    # IDs can contain digits but are identifiers, never scientific measurements.
    cleaned = re.sub(r"\b(?:NP|CAND)[-_]?\d+\b", " ", text, flags=re.IGNORECASE)
    values = set()
    for match in NUMBER_RE.finditer(cleaned):
        token = match.group(0).replace(",", "")
        try:
            value = Decimal(token)
        except InvalidOperation:
            continue
        if value.is_finite():
            values.add(value)
    return values


def format_decimal(value: Decimal) -> str:
    return format(value, "f")


def is_multi_sentence(text: str) -> bool:
    boundary = re.compile(r"[.!?。！？]+[\"'”’)\]]*\s+")
    abbreviations = {"fig", "figs", "eq", "dr", "mr", "ms", "prof", "vs", "e.g", "i.e"}
    for match in boundary.finditer(text):
        prefix = text[:match.start()].rstrip()
        last_word = re.search(r"([A-Za-z.]+)$", prefix)
        if last_word and last_word.group(1).casefold() in abbreviations:
            continue
        if text[match.end():].strip():
            return True
    return False


def check_surface(
    value: Any,
    evidence_text: str,
    path: str,
    results: Results,
    context: Dict[str, Any],
) -> None:
    if not isinstance(value, str) or not value.strip():
        return
    if CJK_RE.search(value) and not re.search(r"[A-Za-z]", value):
        if evidence_text and not CJK_RE.search(evidence_text) and re.search(r"[A-Za-z]", evidence_text):
            results.review("V11", "Chinese surface with English evidence requires cross-language human review.",
                           path, **context)
        return
    if not re.search(r"[A-Za-z]", value):
        return
    if not evidence_text.strip():
        results.add("V11", "major", "English surface cannot be checked because supporting evidence is empty.",
                    path, **context)
        return
    normalized_value = search_text(value)
    normalized_evidence = search_text(evidence_text)
    if normalized_value and normalized_value in normalized_evidence:
        return
    # Translation to/from Chinese is a review task, not an automatic mismatch.
    if CJK_RE.search(evidence_text):
        results.review("V11", "English surface and Chinese/mixed evidence may be cross-language; review translation manually.",
                       path, **context)
        return
    tokens = content_tokens(value)
    if not tokens:
        return
    evidence_tokens = set(content_tokens(evidence_text))
    matched = sum(token in evidence_tokens for token in tokens)
    if matched / len(tokens) < 0.70:
        results.add("V11", "major",
                    "English surface is not sufficiently traceable in supporting evidence (%d/%d content tokens found)."
                    % (matched, len(tokens)), path, **context)


def surface_in_evidence(comparator: Any, evidence_text: str) -> bool:
    if not isinstance(comparator, str):
        comparator = json.dumps(comparator, ensure_ascii=False, sort_keys=True)
    normalized = search_text(comparator)
    evidence_normalized = search_text(evidence_text)
    if normalized and normalized in evidence_normalized:
        return True
    tokens = content_tokens(comparator)
    numbers = numeric_tokens(comparator)
    if numbers and not numbers.issubset(numeric_tokens(evidence_text)):
        return False
    if not tokens:
        return bool(numbers and numbers.issubset(numeric_tokens(evidence_text)))
    found = set(content_tokens(evidence_text))
    return all(token in found for token in tokens)


def contains_predicate_negation(text: str) -> bool:
    # "not only" is additive, not a negated scientific predicate.
    cleaned = re.sub(r"\bnot\s+only\b", "", text, flags=re.IGNORECASE)
    return bool(NEGATION_RE.search(cleaned))


def obviously_nonatomic(assertion: str) -> bool:
    conjunction = bool(re.search(r"\b(?:and|while|whereas|but)\b|[;；]|以及|并且|而|同时", assertion,
                                 flags=re.IGNORECASE))
    if not conjunction:
        return False
    groups = {index for index, cue in enumerate(RELATION_CUES) if cue.search(assertion)}
    if len(groups) >= 2:
        return True
    metric_mentions = METRIC_RE.findall(assertion)
    if len({metric.casefold() for metric in metric_mentions}) >= 2 and len(numeric_tokens(assertion)) >= 2:
        return True
    # A semicolon separating two numerical clauses is also a strong atomicity signal.
    return bool(re.search(r"[;；]", assertion) and len(numeric_tokens(assertion)) >= 2 and groups)


def validate_metadata(source: Dict[str, Any], results: Results) -> None:
    doi = source.get("doi")
    if meaningful(doi):
        if not isinstance(doi, str) or not re.fullmatch(r"10\.\d{4,9}/[^\s]+", doi.strip(), flags=re.IGNORECASE):
            results.add("V21", "major", "DOI must have the form 10.<registrant>/<suffix> without a URL prefix.",
                        "nanopubs.source.doi")
    arxiv = source.get("arxiv")
    if meaningful(arxiv):
        value = arxiv.strip() if isinstance(arxiv, str) else ""
        value = re.sub(r"^arxiv:\s*", "", value, flags=re.IGNORECASE)
        pattern = r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?"
        if not value or not re.fullmatch(pattern, value, flags=re.IGNORECASE):
            results.add("V21", "major", "arXiv identifier has an invalid format.",
                        "nanopubs.source.arxiv")
    version_type = source.get("version_type")
    if not nonempty_text(version_type) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", version_type.strip()):
        results.add("V21", "major", "version_type must be a non-empty lowercase identifier (for example, preprint or published).",
                    "nanopubs.source.version_type")


def validate_conflicts(
    doc: Dict[str, Any],
    claims: List[Tuple[int, Dict[str, Any]]],
    results: Results,
) -> None:
    conflicts = doc.get("conflicts") if isinstance(doc.get("conflicts"), list) else []
    claim_map = {claim.get("id"): (index, claim) for index, claim in claims if isinstance(claim.get("id"), str)}
    memberships: Dict[str, List[str]] = {}
    groups: Dict[str, List[str]] = {}
    for conflict_index, conflict in enumerate(conflicts):
        if not isinstance(conflict, dict):
            continue
        path = "nanopubs.conflicts[%d]" % conflict_index
        group = conflict.get("conflict_group")
        ids = conflict.get("claim_ids") if isinstance(conflict.get("claim_ids"), list) else []
        if not nonempty_text(group):
            results.add("V22", "major", "Conflict group must be a non-empty string.",
                        path + ".conflict_group")
        if len(ids) < 2:
            results.add("V22", "major", "A conflict must name at least two claim ids.", path + ".claim_ids")
        if not nonempty_text(conflict.get("reason")):
            results.add("V22", "major", "Conflict reason must be non-empty.", path + ".reason")
        for claim_id in ids:
            if not isinstance(claim_id, str) or claim_id not in claim_map:
                results.add("V22", "major", "Conflict references a missing claim id.",
                            path + ".claim_ids", conflict_group=group)
                continue
            index, claim = claim_map[claim_id]
            if claim.get("status") != "conflicted" or claim.get("conflict_group") != group:
                results.add("V22", "major",
                            "Conflict membership disagrees with claim status/conflict_group.",
                            "nanopubs.nanopublications[%d]" % index,
                            claim_id=claim_id, conflict_group=group)
            memberships.setdefault(claim_id, []).append(group)
            if isinstance(group, str):
                groups.setdefault(group, []).append(claim_id)
    for index, claim in claims:
        claim_id = claim.get("id")
        path = "nanopubs.nanopublications[%d]" % index
        if claim.get("status") == "conflicted":
            group = claim.get("conflict_group")
            if not nonempty_text(group) or claim_id not in groups.get(group, []):
                results.add("V22", "major", "Conflicted claim has no matching conflicts entry.",
                            path + ".conflict_group", claim_id=claim_id, conflict_group=group)
        elif meaningful(claim.get("conflict_group")):
            results.add("V22", "major", "Non-conflicted claim must not carry a conflict_group.",
                        path + ".conflict_group", claim_id=claim_id,
                        conflict_group=claim.get("conflict_group"))


def stable_json(value: Any) -> str:
    # Reject NaN/Infinity, which Python otherwise emits as non-standard JSON tokens.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def markdown_report(verification: Dict[str, Any]) -> str:
    lines = [
        "# Nanopublication verification",
        "",
        "- Case: `%s`" % (verification.get("case_id") or "(unavailable)"),
        "- Input nanopubs SHA-256: `%s`" % ((verification.get("input_sha256") or {}).get("nanopubs.json") or "unavailable"),
        "- Exit code: **%d**" % verification["exit_code"],
        "- Blocking failures: **%d**" % verification["summary"]["blocking"],
        "- Major failures: **%d**" % verification["summary"]["major"],
        "- Warnings: **%d**" % verification["summary"]["warnings"],
        "- Human review: **%d**" % verification["summary"]["human_review"],
        "",
    ]
    sections = (
        ("Blocking failures", "blocking_failures"),
        ("Major failures", "major_failures"),
        ("Warnings", "warnings"),
        ("Human review", "human_review"),
    )
    for title, key in sections:
        lines.extend(["## " + title, ""])
        items = verification[key]
        if not items:
            lines.extend(["- None.", ""])
            continue
        for item in items:
            context = []
            for field in ("claim_id", "candidate_id", "anchor_id", "conflict_group"):
                if field in item:
                    context.append("%s=%s" % (field, item[field]))
            suffix = ("; " + ", ".join(context)) if context else ""
            lines.append("- **%s** `%s`%s: %s" % (
                item["code"], item["path"], suffix, item["message"],
            ))
        lines.append("")
    lines.extend([
        "Exit codes: 0 = no blocking/major; 1 = major without blocking; 2 = blocking or unparseable input.",
        "Normalized quote matches and cross-language surfaces are diagnostic only; they never waive exact-source requirements.",
        "",
    ])
    return "\n".join(lines)


def input_hashes(work: Path) -> Dict[str, Optional[str]]:
    hashes: Dict[str, Optional[str]] = {}
    for name in ("nanopubs.json", "anchors.csv", "candidates.jsonl"):
        path = work / name
        try:
            hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            hashes[name] = None
    return hashes


def atomic_write_text(path: Path, text: str) -> None:
    temporary = path.with_name("." + path.name + ".verify-tmp")
    try:
        temporary.write_text(text, encoding="utf-8", newline="\n")
        os.replace(str(temporary), str(path))
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def run(work: Path, requested_case: Optional[str]) -> int:
    results = Results()
    hashes = input_hashes(work)
    doc, anchors, candidates = load_inputs(work, results)
    try:
        verify_document(doc, anchors, candidates, requested_case, results)
    except Exception as exc:
        # Malformed user data must still produce a report rather than a bare traceback.
        results.add("V01", "blocking", "Verifier could not complete input validation: %s: %s"
                    % (type(exc).__name__, exc), "nanopubs")

    exit_code = 2 if results.blocking_failures else (1 if results.major_failures else 0)
    case_id = doc.get("case_id") if isinstance(doc, dict) and isinstance(doc.get("case_id"), str) else requested_case
    verification: Dict[str, Any] = {
        "schema": "nanopublication/verification/v1",
        "case_id": case_id,
        "exit_code": exit_code,
        "input_sha256": hashes,
        "summary": {
            "blocking": len(results.blocking_failures),
            "major": len(results.major_failures),
            "warnings": len(results.warnings),
            "human_review": len(results.human_review),
        },
        "blocking_failures": results.blocking_failures,
        "major_failures": results.major_failures,
        "warnings": results.warnings,
        "human_review": results.human_review,
    }
    try:
        payload = stable_json(verification) + "\n"
        report = markdown_report(verification)
        work.mkdir(parents=True, exist_ok=True)
        atomic_write_text(work / "verification.json", payload)
        atomic_write_text(work / "verify_report.md", report)
    except (OSError, TypeError, ValueError) as exc:
        print("verify_nanopubs.py: cannot write reports: %s" % exc, file=sys.stderr)
        return 2
    return exit_code


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Offline canonical Nanopublication verifier")
    parser.add_argument("--work", required=True, help="Directory containing nanopubs.json, anchors.csv, candidates.jsonl")
    parser.add_argument("--case", help="Expected case_id or path to case.json")
    args = parser.parse_args(argv)
    requested = args.case
    if requested:
        case_path = Path(requested).expanduser()
        if case_path.is_file():
            try:
                case_data = json.loads(case_path.read_text(encoding="utf-8-sig"))
                requested = case_data.get("case_id") if isinstance(case_data, dict) else None
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                print("verify_nanopubs.py: cannot read case.json: %s" % exc, file=sys.stderr)
                return 2
            if not isinstance(requested, str) or not requested:
                print("verify_nanopubs.py: case.json lacks a non-empty case_id", file=sys.stderr)
                return 2
    return run(Path(args.work).expanduser(), requested)


if __name__ == "__main__":
    sys.exit(main())
