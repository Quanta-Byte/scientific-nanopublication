# Canonical nanopublication contract

Use this profile when `case.json.schema` is `nanopublication/input/v1` or its output contract requests `nanopublications`. The working file is `/app/work/nanopubs.json`; the exported result uses `schema="nanopublication/result/v1"`. The case-specific `output_contract` remains authoritative for required fields and nesting.

## Top level

Required fields are `schema`, exact `case_id`, `source`, `coverage`, `nanopublications`, `conflicts`, `uncertainties`, `status`, and `status_reason`.

`source` contains `source_id`, `title`, `authors`, `year`, `version`, `version_type`, `doi`, `arxiv`, `url`, `venue`, `material_path`, and actual lowercase file `sha256`. Unknown bibliographic values are null; `version_type` is `preprint`, `published`, `accepted_manuscript`, `dataset_release`, or `unknown`. Do not infer missing identity fields.

`coverage` contains `scope`, `included_sections`, `excluded_sections`, and `reason`. It describes the actual extraction boundary. References and acknowledgements are not assertion sources unless the task explicitly requests them.

Run status is `success`, `partial`, or `failed`. Success requires nonempty assertions and no blocking failure. Partial/failed requires a specific `status_reason`.

## Nanopublication record

Every record contains:

- `id`: stable `NP001`, `NP002`, …; unique in the run.
- `assertion`: one independently truth-apt sentence with one relation and, where applicable, one metric.
- `claim_type`: `finding`, `method`, `result`, `definition`, `background`, `limitation`, or `assumption`.
- `source_candidate_id` and nonempty `derived_from`: actual `CAND0001…` identifiers from `candidates.jsonl`.
- `subject` and `object`: objects with `text` and stable local `id` (`local:…`). Retain values and units in `object.text`.
- `predicate`: one controlled identifier below; `predicate_surface`: the source wording.
- `qualifiers`: `scope`, `population`, `conditions`, `comparator`, `time`, `location`, `units`, `other`; use null rather than `N/A` for unavailable values.
- `polarity`: `affirm`, `negate`, or `unknown`; `modality`: `asserted`, `hedged`, or `hypothesis`.
- `evidence`: one or more records described below.
- `provenance`: `source_id`, `material_sha256`, and exact `extraction="agent_assertion_extraction"`, all consistent with the top-level source.
- `confidence`: `level` (`high`, `medium`, `low`), `basis` (`text_explicit`, `figure_caption`, `table_caption`, `cross_section_inference`), and a concrete `reason`.
- `status`: `asserted`, `uncertain`, or `conflicted`; `conflict_group` and `dup_of`, null when inapplicable.

A complete synthetic record is in `examples/canonical-nanopubs.json`; it is not an official case answer.

## Evidence record

Required keys are `anchor_id`, integer `page`, `quote`, `support`, `covers`, `why_not_shorter`, and `fig_table_ref`.

- `anchor_id` must occur in `anchors.csv`; `page` must lie in its `page..page_end` range.
- `quote` must be an exact contiguous substring of that one anchor. Never join noncontiguous text or combine anchors with ellipses.
- `support` is `direct`, `indirect`, or `contradicts`.
- `covers` names the elements established by the quote: normally `subject`, `predicate`, `object`, and `qualifier`; finer roles include `number`, `condition`, `comparator`, `scope`, `population`, `time`, `location`, `unit`, and `metric`.
- `why_not_shorter` states what necessary element a shorter span would lose; it is mandatory for long or multi-sentence quotes.
- `fig_table_ref` identifies the actual table/figure or is null.

If one span does not cover all necessary elements, add a second nonredundant anchor. If the union remains insufficient, mark the assertion `uncertain` and record exactly what is missing; do not fill it from domain knowledge.

## Conflicts and uncertainties

A conflict has `conflict_group`, at least two `claim_ids`, a concrete `reason`, and `status` (`unresolved`, `resolved`, or `accepted`). Every involved claim has `status="conflicted"` and the same group. Do not silently choose a side.

An uncertainty has `kind` (`missing_field`, `unreadable_material`, `ambiguous_scope`, `ocr_uncertain`, `cross_language`, `offline_doi`, or `other`), a concrete `detail`, and `claim_ids`/`anchor_ids` arrays. Record missing DOI/year/authors, empty pages, OCR uncertainty, scope ambiguity, and unresolved evidence gaps specifically.

## Controlled predicates

`has_property`, `has_value`, `uses_method`, `uses_material`, `evaluated_on`, `outperforms`, `underperforms`, `causes`, `increases`, `decreases`, `associated_with`, `correlates_with`, `part_of`, `instance_of`, `has_limitation`, `defines`, `supports`, `contradicts`.

Direction is always subject → object. Association/correlation cannot be promoted to `causes`. Comparison requires `qualifiers.comparator`. Preserve source negation in `polarity` and hedging in `modality`; absence is not negation.
