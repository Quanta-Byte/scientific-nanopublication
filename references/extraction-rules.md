# Assertion and evidence rules

## 1. Atomicity test

A candidate is atomic only when changing any one of its subject, relation, object/comparator, or material conditions would change its truth value independently of the other retained content.

Split a candidate when it contains:

1. two or more principal subjects that do not act as one explicitly defined group;
2. two independent predicates or outcomes joined by “and”, “while”, “whereas”, semicolons, or equivalent structures;
3. an association and its proposed causal explanation;
4. separate populations, experiments, doses, endpoints, time points, or comparisons;
5. a main result and a distinct recommendation, prediction, or limitation.

Do not split:

- a value from its unit, uncertainty interval, comparator, or experimental condition;
- a causal claim from the population or model in which it was tested;
- a negation from its predicate;
- a necessary definition of an abbreviation from its first assertion unless the definition itself is requested;
- correlated clauses whose combination is the single reported relation and none is independently asserted.

After splitting, every assertion must remain understandable without referring to “above”, “the former”, or an omitted sentence.

## 2. Scope preservation

Carry forward all material qualifiers: study organism, sample, dataset, intervention/exposure, dose, duration, comparator, endpoint, subgroup, environment, model assumptions, statistical uncertainty, and author hedging. Do not upgrade “may”, “suggests”, “was associated with”, or a numerical trend into a demonstrated causal or significant effect.

Preserve numerical signs and comparison directions. Distinguish absolute from relative change, percentage from percentage points, and non-significant difference from demonstrated equivalence. A missing P value or interval is `not_reported`, not zero.

## 3. Minimal sufficient evidence test

For each assertion, enumerate its required components: subject, relation/direction, object/value, comparator, and each material qualifier. The selected evidence union must cover every component.

A quote is minimal when removing any included sentence or span would remove no redundant material. It is sufficient only when adding no further span is necessary to prevent misinterpretation. Prefer a clause or sentence over a paragraph, but never truncate away a condition or negation.

Use multiple records for distributed evidence:

- `main`: principal relation or observation;
- `condition`: population, dose, environment, subgroup, or restriction;
- `method`: method needed to interpret the claim;
- `value`: numerical result, interval, or statistical detail;
- `context`: definition or comparison needed to interpret the assertion;
- `premise`: premise for an explicitly labeled inference;
- `counterevidence`: evidence that conflicts with the candidate.

Do not concatenate noncontiguous fragments with ellipses and call the result a verbatim quote. Do not bind an assertion to a whole section when a smaller span suffices.

## 4. Task-specific handling

### Question answering

Answer the exact question first in the contract's primary field. Represent each material answer component as an assertion. Include contrary and null results when they limit the answer. If the question cannot be settled, say so and provide the search scope or conflicting evidence.

### Translation

Translate the requested content faithfully in the primary result, but retain the original-language evidence quotes. Map important translated conclusions to assertions when required by the contract. Do not improve terminology by adding claims not in the source.

### Numerical/table extraction

Record value, unit, denominator, comparator, group, and conditions together. Add table and cell-header locations. Transcribe table headers verbatim; do not infer a column meaning from nearby prose when the header is ambiguous.

### Verification

Create the candidate assertion, then bind supporting and counterevidence. `contradicted` requires actual conflicting evidence, not mere absence. `uncertain` is appropriate when evidence exists but remains ambiguous or incomplete.

### Agent inference

Make the inference explicit as `agent_inference`, provide every premise, and state the reasoning in `notes` or confidence rationale. Do not attribute the inference to the authors. If the task asks only for reported results, omit optional Agent inferences.

## 5. Source and version traceability

The chain is:

`case_id → assertion_id → evidence_id → source_id → actual file/hash and original location`.

Use the same source for repeated evidence from one document version. Record DOI/version differences rather than merging versions. For supplementary material, use a separate source even if it shares the paper DOI.

## 6. Conflict and absence protocol

For apparent conflicts, first check population, condition, endpoint, time, units, version, and whether one statement is an observation and the other an interpretation. Retain distinct assertions when scopes differ. If the conflict is genuine, bind both evidence spans and add an `evidence_conflict` uncertainty; do not silently choose the preferred result.

For `not_reported`, record the files and the sections/pages/tables/figures searched. “No text match” alone is insufficient when a scanned page, figure, supplement, or inaccessible source could contain the item.

## 7. Manual release checklist

Review every assertion, not only a sample:

- [ ] It makes one independently verifiable claim and is not a copied abstract paragraph.
- [ ] Subject, relation direction, object, comparator, polarity, and qualifiers match the source.
- [ ] Observation, association, causation, author interpretation, and Agent inference are not conflated.
- [ ] Every evidence quote is verbatim and its source/page/offset has been checked.
- [ ] The evidence union is minimally sufficient, including conditions and uncertainty language.
- [ ] All requested outputs and output-contract fields are present with the correct types.
- [ ] IDs are unique, references resolve, and duplicate assertions have been handled without losing evidence.
- [ ] Missing metadata and unreported items are explicit rather than fabricated.
- [ ] Conflicting, unfavorable, and null findings are retained where relevant.
- [ ] Confidence rationale names concrete evidence properties.
- [ ] Status reflects remaining limitations, and change records describe actual corrections.
- [ ] The validator was rerun after the last content edit; remaining warnings were reviewed.
