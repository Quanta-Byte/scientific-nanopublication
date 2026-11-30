# Canonical output schema and field dictionary

Version: 1.0. This schema defines semantics, not a replacement for `case.json.output_contract`. Map these records into the case-specific field names and nesting. All list and object fields should use their declared JSON types rather than serialized JSON strings.

## Top-level records

| Field | Type | Meaning |
|---|---|---|
| `case_id` | string | Exact input case identifier; never generated from the paper title. |
| `status` | string | `success`, `partial`, `unable_to_judge`, `refused`, or `failed`. |
| `answer` | any | Primary answer when requested by the contract; may use the contract's alternative field. |
| `assertions` | array | Atomic assertion records. Use `--assertions-path` during validation if nested elsewhere. |
| `sources` | array | Actual source documents and their observed metadata. |
| `uncertainty` | array | Explicit missing, ambiguous, conflicting, inferred, or failed components. |
| `change_records` | array | Actual material revisions and audits, in chronological or sequence order. |

A successful extraction may contain zero supported assertions only when the task legitimately asks for an item that is not reported; this requires an explicit absence record and search scope. Otherwise, an empty assertion list is incomplete.

## Assertion record

| Field | Type | Required semantics |
|---|---|---|
| `assertion_id` | string | Unique within the result; recommended `A001`, `A002`, … in source order. |
| `text` | string | One independently truth-apt statement preserving all material scope and qualifiers. |
| `subject` | string | Entity, intervention, exposure, sample, or concept acting/experiencing the relation. |
| `relation` | string | A value from the controlled relation vocabulary below. |
| `relation_detail` | string/null | Original or more specific predicate; required when `relation` is `other`. |
| `object` | string/number/boolean/object/null | Other entity, measured outcome, value, comparator, or definition. Null is not a substitute for an omitted required value. |
| `polarity` | string | `positive` or `negative`; negative records explicit negation. |
| `claim_type` | string | `observation`, `association`, `causal`, `comparison`, `prediction`, `interpretation`, `recommendation`, `definition`, `method`, or `other`. |
| `derivation` | string | `direct`, `author_inference`, or `agent_inference`. |
| `qualifiers` | object | Material population, condition, intervention dose, comparator, time, location, subgroup, model, uncertainty, and statistical scope. Use null for individual entries that were not reported. |
| `support_status` | string | `supported`, `partially_supported`, `contradicted`, `not_reported`, or `uncertain`. |
| `evidence` | array | Evidence records supporting, qualifying, or contradicting this assertion. |
| `confidence` | object | `level`: `high`, `medium`, or `low`; `rationale`: evidence-based reason, not a probability. |
| `notes` | string/null | Material ambiguity, conflict, transformation, or reviewer note. |

Do not encode multiple independent outcomes in `object` merely to reduce the assertion count. Conversely, a numerical value, unit, and its comparator usually belong to one assertion, not three.

## Evidence record

| Field | Type | Required semantics |
|---|---|---|
| `evidence_id` | string | Globally unique within the result; recommended `E001`, `E002`, …. |
| `source_id` | string | Existing source record identifier. |
| `quote` | string | Exact source-language text as indexed; no ellipses, added brackets, or silent correction. |
| `location` | object | Stable original-document position, described below. |
| `role` | string | `main`, `condition`, `method`, `value`, `context`, `counterevidence`, or `premise`. |
| `match_type` | string | `exact`, `normalized`, `ocr`, `visual`, or `manual`. |
| `supports` | string | Brief explanation of which assertion components this span establishes. |
| `visual_verification` | object/null | For OCR without a separate OCR index, use `{"status":"verified","notes":"actual visual check"}`; use `unverified` with an `ocr_uncertain` record when checking was not possible. |

`location` supports the following keys. Include every applicable key and use null rather than inventing an unknown value.

| Key | Meaning |
|---|---|
| `pdf_page` | 1-based physical PDF page index. |
| `printed_page` | Page label printed by the publisher, kept distinct from `pdf_page`. |
| `section` | Actual section heading. |
| `paragraph` | 1-based paragraph within the named section when reliably countable; otherwise null. |
| `char_start`, `char_end` | 0-based, end-exclusive offsets in the indexed page text. |
| `figure`, `panel` | Figure and panel labels; use axis/legend details in `notes` when needed. |
| `table`, `row`, `column` | Table label and stable row/column or cell-header identifiers. |
| `equation` | Equation number or nearby stable label. |
| `line_start`, `line_end` | 1-based source lines for plain-text inputs. |
| `field` | Field path for structured source inputs. |

For OCR, `quote` is the OCR transcription and `match_type` is `ocr`. Prefer a separate page index with the original PDF hash and `extraction.method="ocr"`. Without that index, visual verification is mandatory before text-layer equality checks are waived. Record uncertainty if critical characters were not visually checked. For a visual measurement, use `visual`, identify the exact visual feature, and label any read-off number as an estimate.

## Source record

| Field | Type | Meaning |
|---|---|---|
| `source_id` | string | Unique source identifier, recommended `S001`. |
| `file_name` | string/null | Actual supplied filename. |
| `sha256` | string/null | Lowercase hash of the actual supplied file. |
| `title`, `year`, `doi`, `url`, `version` | string/null | Observed metadata only. |
| `authors` | array | Observed author names in source order; empty if unavailable. |
| `source_type` | string | `paper`, `supplement`, `dataset`, `webpage`, `other`. |
| `metadata_notes` | string/null | Missing, conflicting, or version-specific metadata information. |

Do not complete bibliographic metadata from memory. An externally retrieved metadata record, if authorized, needs its own retrieval source and must be matched to the same work and version.

## Controlled relation vocabulary

Use the narrowest applicable relation. Preserve the source predicate in `relation_detail` when useful.

- Measurement and description: `reports`, `observes`, `measures`, `defines`, `describes`, `uses`, `evaluates`.
- Direction and comparison: `increases`, `decreases`, `improves`, `worsens`, `outperforms`, `underperforms`, `equals`, `differs_from`, `unchanged`.
- Association and mechanism: `associates_with`, `correlates_with`, `causes`, `mediates`, `moderates`, `predicts`, `prevents`, `produces`, `inhibits`, `activates`.
- Composition and classification: `contains`, `part_of`, `type_of`, `located_in`.
- Guidance and fallback: `recommends`, `other`.

`associates_with` is not `causes`; `predicts` is not necessarily `causes`; `outperforms` requires an explicit comparator and outcome in the assertion. `unchanged` already expresses the absence of change, so it normally takes `polarity="positive"`; use `relation="other"`, `relation_detail="alter"`, and negative polarity for “did not alter”.

## Status, uncertainty, and changes

`uncertainty` entries use:

```json
{
  "uncertainty_id": "U001",
  "code": "not_reported|missing_material|ocr_uncertain|evidence_conflict|insufficient_evidence|metadata_missing|processing_error|other",
  "message": "Specific unresolved issue and its consequence.",
  "target_ids": ["A001"],
  "search_scope": "Required for absence claims; otherwise null.",
  "blocking": false
}
```

`change_records` entries use:

```json
{
  "sequence": 1,
  "operation": "created|split|merged|corrected|validated|status_changed",
  "target_ids": ["A001"],
  "reason": "Actual action and reason.",
  "validation_errors": 0
}
```

Record only changes that occurred. Timestamps may be added from the actual clock, but are not required and must not be fabricated.

## Confidence rubric

Confidence expresses evidence alignment, not external truth or statistical probability:

- `high`: complete direct evidence, clear source/location, no unresolved conflict, and no Agent-only inferential step;
- `medium`: complete but distributed evidence, an explicitly reported author interpretation, or a limited documented inferential step;
- `low`: ambiguous wording, OCR/visual uncertainty, incomplete conditions, conflicting evidence, or material unresolved inference.

A low-confidence supported statement must explain the residual issue. Contradicted, not-reported, and uncertain records also need rationales; do not assign a high level merely because the record is syntactically complete.
