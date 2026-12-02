#!/usr/bin/env python3
"""Prepare traceable anchors and extraction candidates from one real case source."""

import argparse
import contextlib
import csv
import io
import json
import re
import sys
from pathlib import Path

import pdf_evidence


GENERATED_FILES = [
    "source.index.json", "anchors.csv", "full.md", "digest.md",
    "candidates.jsonl", "candidates.md", "paper.json",
    "parse_summary.json", "nanopubs.json",
]
SOURCE_FIELDS = [
    "source_id", "title", "authors", "year", "version", "version_type",
    "doi", "arxiv", "url", "venue", "material_path", "sha256",
]
SUPPORTED_SUFFIXES = {".pdf", ".txt", ".md"}
REFERENCE_HEADING = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:references|bibliography|acknowledg(?:e)?ments?)$", re.I)
NUMBER_RE = re.compile(r"(?<![\w.])[-+]?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][-+]?\d+)?(?:\s?(?:%|ppm|ppb))?")


def write_json(path, value):
    pdf_evidence.write_json(path, value)


def clean_line(value):
    """Join wrapped lines without silently removing possibly meaningful characters."""
    value = value.strip()
    # Undo only an ASCII end-of-line hyphenation between two ASCII letters.
    return re.sub(r"(?<=[A-Za-z])-\s*$", "", value)


def paragraph_text(raw):
    return " ".join(part for part in (clean_line(line) for line in raw.splitlines()) if part)


def looks_like_heading(text):
    if len(text) > 160 or not text:
        return False
    if re.match(r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:abstract|introduction|background|methods?|materials and methods|results?(?: and discussion)?|discussion|conclusions?|limitations?|references|bibliography|acknowledg(?:e)?ments?)\s*:?$", text, re.I):
        return True
    return bool(re.match(r"^\d+(?:\.\d+)*\.?\s+[A-Z][^.!?]{1,120}$", text))


def page_chunks(raw):
    """Split on blank lines, while keeping standalone heading lines separate."""
    blank_chunks = re.split(r"(?:\r?\n)[\t ]*(?:\r?\n)+", raw)
    for chunk in blank_chunks:
        buffered = []
        for line in chunk.splitlines():
            stripped = line.strip()
            is_heading = bool(re.match(r"^#{1,6}\s+.+", stripped)) or looks_like_heading(stripped)
            if is_heading:
                if buffered:
                    yield "\n".join(buffered)
                    buffered = []
                yield stripped
            else:
                buffered.append(line)
        if buffered:
            yield "\n".join(buffered)


def build_anchors(index):
    anchors = []
    section = None
    excluded = set()
    for page in index.get("pages", []):
        page_number = page.get("pdf_page")
        raw = page.get("text", "")
        for chunk in page_chunks(raw):
            text = paragraph_text(chunk)
            if not text:
                continue
            markdown_heading = re.match(r"^#{1,6}\s+(.+?)\s*#*$", text)
            if markdown_heading:
                section = markdown_heading.group(1).strip()
            elif looks_like_heading(text):
                section = re.sub(r"\s*:$", "", text)
            lowered = text.lower()
            if lowered.startswith(("figure", "fig.")):
                prefix, kind = "f", "figure"
            elif lowered.startswith("table"):
                prefix, kind = "t", "table"
            elif lowered.startswith("equation"):
                prefix, kind = "e", "equation"
            elif markdown_heading or looks_like_heading(text):
                prefix, kind = "p", "heading"
            else:
                prefix, kind = "p", "paragraph"
            anchor = {
                "anchor_id": "%s%04d" % (prefix, len(anchors) + 1),
                "page": page_number,
                "page_end": page_number,
                "kind": kind,
                "section": section,
                "text": text,
            }
            anchors.append(anchor)
            if section and REFERENCE_HEADING.match(str(section).strip()):
                excluded.add(anchor["anchor_id"])
    return anchors, excluded


def split_sentences(text):
    """Conservative sentence spans; every result is an exact substring of text."""
    spans = []
    start = 0
    for match in re.finditer(r"[.!?](?:[\"')\]]+)?(?=\s|$)", text):
        end = match.end()
        piece = text[start:end].strip()
        if piece:
            leading = len(text[start:end]) - len(text[start:end].lstrip())
            spans.append((start + leading, start + leading + len(piece)))
        start = end
    if start < len(text):
        piece = text[start:].strip()
        if piece:
            leading = len(text[start:]) - len(text[start:].lstrip())
            spans.append((start + leading, start + leading + len(piece)))
    return [(text[a:b], a, b) for a, b in spans]


def candidate_priority(text, numbers):
    method = bool(re.search(r"\b(?:method|using|used|measured|collected|performed|protocol|assay|model|analy[sz]ed|simulat(?:e|ed|ion))\b", text, re.I))
    comparison = bool(re.search(r"\b(?:than|versus|vs\.?|compared|relative|increase[sd]?|decrease[sd]?|higher|lower|outperform\w*|differ\w*)\b", text, re.I))
    causal = bool(re.search(r"\b(?:cause[sd]?|causal|effect|due to|because|therefore|associat\w*|correlat\w*|predict\w*|lead(?:s|ing)? to|result(?:s|ed)? in)\b", text, re.I))
    limitation = bool(re.search(r"\b(?:limitation|limited|caveat|cannot|could not|uncertain|unclear|future work|generaliz\w*)\b", text, re.I))
    negation = bool(re.search(r"\b(?:not|no|never|neither|without|may|might|could|suggests?|possibly|approximately)\b", text, re.I))
    score = int(bool(numbers)) + int(method) + int(comparison) + int(causal) + int(limitation) + int(negation)
    return "high" if score >= 2 else ("medium" if score == 1 else "low")


def build_candidates(anchors, excluded, coverage=None):
    coverage = coverage if isinstance(coverage, dict) else {}
    included = {
        " ".join(value.split()).casefold() for value in coverage.get("included_sections", [])
        if isinstance(value, str) and value.strip()
    } if isinstance(coverage.get("included_sections"), list) else set()
    excluded_sections = {
        " ".join(value.split()).casefold() for value in coverage.get("excluded_sections", [])
        if isinstance(value, str) and value.strip()
    } if isinstance(coverage.get("excluded_sections"), list) else set()
    scope = coverage.get("scope")
    candidates = []
    for anchor in anchors:
        if anchor["anchor_id"] in excluded:
            continue
        section_key = " ".join(str(anchor["section"] or "").split()).casefold()
        if included and section_key not in included:
            continue
        if section_key in excluded_sections:
            continue
        if scope == "abstract_only" and not re.search(r"(?:^|\s)abstract$", section_key):
            continue
        if scope == "figures_and_tables" and anchor["kind"] not in ("figure", "table"):
            continue
        for sentence, _, _ in split_sentences(anchor["text"]):
            # Defend the evidence invariant even if the splitter is changed later.
            if sentence not in anchor["text"]:
                continue
            numbers = NUMBER_RE.findall(sentence)
            candidates.append({
                "candidate_id": "CAND%04d" % (len(candidates) + 1),
                "anchor_id": anchor["anchor_id"],
                "page": anchor["page"],
                "section": anchor["section"] or "",
                "text": sentence,
                "numbers": numbers,
                "priority": candidate_priority(sentence, numbers),
            })
    return candidates


def read_text_source(path):
    raw = path.read_bytes()
    encoding = "utf-8-sig"
    try:
        text = raw.decode(encoding)
        warnings = []
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
        warnings = ["Invalid UTF-8 bytes were replaced; inspect affected quotations."]
    page = {"pdf_page": 1, "char_offset": 0, "text_length": len(text.strip()), "text": text}
    empty = [1] if not text.strip() else []
    return {
        "schema_version": "1.0",
        "file_name": path.name,
        "sha256": pdf_evidence.sha256_file(path),
        "status": "no_text" if empty else "success",
        "page_count": 1,
        "empty_pages": empty,
        "extraction": {"tool": "python", "method": "plain_text", "encoding": encoding,
                       "layout": False, "page_separator": None,
                       "offset_convention": "0-based, end-exclusive within the single page text"},
        "warnings": warnings + (["The text material contains no non-whitespace text."] if empty else []),
        "pages": [page],
    }


def discover_material(input_dir):
    files = sorted(
        (p for p in input_dir.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES),
        key=lambda p: p.name.lower(),
    )
    if not files:
        raise ValueError("No supported PDF, TXT, or MD primary material was found in the input directory.")
    return files[0], (["Multiple supported materials were present; selected %s deterministically by filename. Verify that it is the primary material." % files[0].name] if len(files) > 1 else [])


def resolve_material(case, args):
    warnings = []
    source = case.get("source") if isinstance(case.get("source"), dict) else {}
    declared = source.get("material_path")
    explicit = Path(args.text).expanduser() if args.text else None
    input_dir = Path(args.input)
    if declared:
        path = Path(str(declared)).expanduser()
        if not path.is_absolute():
            path = input_dir / path
        if path.is_file():
            if explicit and explicit.resolve() != path.resolve():
                warnings.append("source.material_path took precedence over the different --text path.")
            return path.resolve(), warnings
        if explicit:
            warnings.append("Declared source.material_path was not found; using --text instead.")
        else:
            raise ValueError("Declared source.material_path was not found: %s" % path)
    if explicit:
        if not explicit.is_file():
            raise ValueError("--text material was not found: %s" % explicit)
        return explicit.resolve(), warnings
    path, more_warnings = discover_material(input_dir)
    return path.resolve(), warnings + more_warnings


def make_nanopubs(case, material, digest, status, reason):
    original = case.get("source") if isinstance(case.get("source"), dict) else {}
    source = {key: original.get(key) for key in SOURCE_FIELDS}
    source["source_id"] = original.get("source_id") or "src:source-1"
    source["authors"] = original.get("authors") if isinstance(original.get("authors"), list) else []
    source["version_type"] = original.get("version_type") or "unknown"
    source["material_path"] = str(material) if material else None
    source["sha256"] = digest
    coverage = dict(case.get("coverage")) if isinstance(case.get("coverage"), dict) else {}
    coverage.setdefault("scope", "custom")
    coverage.setdefault("included_sections", coverage.pop("included", []))
    coverage.setdefault("excluded_sections", coverage.pop("excluded", []))
    coverage.setdefault("reason", "Initial parsing envelope; update after applying the requested coverage.")
    return {
        "schema": "nanopublication/input/v1",
        "case_id": case.get("case_id"),
        "source": source,
        "coverage": coverage,
        "nanopublications": [],
        "conflicts": [],
        "uncertainties": [],
        "status": "failed" if status in ("no_text", "failed") else "partial",
        "status_reason": reason,
    }


def write_anchor_products(out, anchors, candidates, index):
    with (out / "anchors.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["anchor_id", "page", "page_end", "kind", "section", "text"])
        writer.writeheader()
        writer.writerows(anchors)
    full = ["# Full anchored text", ""]
    for anchor in anchors:
        section = anchor["section"] if anchor["section"] is not None else "null"
        full.extend(["<!-- anchor_id %s p.%s section %s -->" % (anchor["anchor_id"], anchor["page"], section), anchor["text"], ""])
    (out / "full.md").write_text("\n".join(full), encoding="utf-8")
    with (out / "candidates.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for candidate in candidates:
            handle.write(json.dumps(candidate, ensure_ascii=False) + "\n")
    lines = ["# Extraction candidates", ""]
    for item in candidates:
        lines.extend(["## %s | %s | page %s | priority %s" % (item["candidate_id"], item["anchor_id"], item["page"], item["priority"]), item["text"], ""])
    (out / "candidates.md").write_text("\n".join(lines), encoding="utf-8")


def write_digest(out, anchors, index):
    section_map = []
    for anchor in anchors:
        section = anchor["section"]
        if section is not None and section not in section_map:
            section_map.append(section)
    lines = ["# Source digest", "", "## Section map", ""]
    lines.extend(["- %s" % section for section in section_map] or ["- No explicit section headings were identified."])
    lines.extend(["", "## Empty-page warnings", ""])
    empty = index.get("empty_pages", [])
    lines.append("- Pages without extracted text: %s. These pages require inspection before any absence claim." % empty if empty else "- No empty extracted pages were reported.")
    lines.extend(["", "## Abstract / first paragraph / figures and tables", ""])
    abstracts = [a for a in anchors if a["section"] and re.match(r"^(?:\d+(?:\.\d+)*\.?\s+)?abstract$", str(a["section"]), re.I) and a["kind"] != "heading"]
    if abstracts:
        lines.extend(["- Identified abstract anchor: %s" % abstracts[0]["anchor_id"], "", abstracts[0]["text"]])
    else:
        lines.append("- No abstract section was identified; no abstract is asserted here.")
    first = next((a for a in anchors if a["kind"] not in ("heading", "figure", "table", "equation")), None)
    lines.extend(["", "### First paragraph", "", ("%s: %s" % (first["anchor_id"], first["text"])) if first else "No prose paragraph was identified."])
    visual = [a for a in anchors if a["kind"] in ("figure", "table")]
    lines.extend(["", "### Figure/table anchors", ""])
    lines.extend(["- %s (page %s): %s" % (a["anchor_id"], a["page"], a["text"]) for a in visual] or ["- No figure or table caption anchors were identified."])
    (out / "digest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    case = None
    material = None
    digest = None
    status = "failed"
    reason = "Preparation failed before case parsing completed."
    index = {"page_count": 0, "empty_pages": [], "warnings": []}
    anchors, candidates = [], []
    try:
        case_path = Path(args.case)
        case = json.loads(case_path.read_text(encoding="utf-8-sig"))
        if not isinstance(case, dict) or not isinstance(case.get("case_id"), str):
            raise ValueError("case.json must be an object containing a string case_id.")
        material, selection_warnings = resolve_material(case, args)
        if material.suffix.lower() not in SUPPORTED_SUFFIXES:
            raise ValueError("Unsupported primary material type: %s" % material.suffix)
        digest = pdf_evidence.sha256_file(material)
        index_path = out / "source.index.json"
        if material.suffix.lower() == ".pdf":
            pdf_args = argparse.Namespace(pdf=str(material), out=str(index_path), timeout_seconds=args.timeout_seconds)
            # index_pdf emits its own summary; keep this command's stdout to one JSON line.
            with contextlib.redirect_stdout(io.StringIO()):
                pdf_evidence.index_pdf(pdf_args)
            index = json.loads(index_path.read_text(encoding="utf-8"))
            if index.get("sha256") != digest:
                raise ValueError("The source index SHA-256 does not match the selected PDF.")
        else:
            index = read_text_source(material)
            write_json(index_path, index)
        anchors, excluded = build_anchors(index)
        coverage = case.get("coverage") if isinstance(case.get("coverage"), dict) else {}
        candidates = build_candidates(anchors, excluded, coverage)
        write_anchor_products(out, anchors, candidates, index)
        write_digest(out, anchors, index)
        warnings = selection_warnings + list(index.get("warnings", []))
        if not anchors:
            status = "no_text"
            reason = "The selected material yielded no usable text; extraction is waiting for OCR or a readable source."
        elif index.get("status") == "partial":
            status = "partial"
            reason = "Anchors and candidates were prepared, but some pages have no extracted text; manual inspection and assertion extraction remain."
        else:
            status = "success"
            reason = "Parsing succeeded; nanopublications await human/model assertion extraction and evidence review."
        if selection_warnings:
            if status != "no_text":
                status = "partial"
            reason += " Material selection requires review: " + " ".join(selection_warnings)
        case_source = case.get("source") if isinstance(case.get("source"), dict) else {}
        paper = {
            "case_id": case["case_id"], "source": case_source.get("source_id") or material.name,
            "source_file_name": material.name,
            "material_path": str(material), "sha256": digest,
            "page_count": len(index.get("pages", [])),
            "paragraph_count": len(anchors), "candidate_count": len(candidates),
            "empty_pages": index.get("empty_pages", []), "generated_files": GENERATED_FILES,
            "status": status, "status_reason": reason,
        }
        write_json(out / "paper.json", paper)
        summary = dict(paper)
        summary["warnings"] = warnings
        summary["excluded_anchor_count"] = len(excluded)
        summary["source_index_status"] = index.get("status")
        write_json(out / "parse_summary.json", summary)
        write_json(out / "nanopubs.json", make_nanopubs(case, material, digest, status, reason))
        code = 3 if status in ("partial", "no_text") else 0
    except (ValueError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        reason = str(exc)
        status = "failed"
        case_id = case.get("case_id") if isinstance(case, dict) else None
        base = {
            "case_id": case_id, "source": material.name if material else None,
            "material_path": str(material) if material else None, "sha256": digest,
            "page_count": len(index.get("pages", [])), "paragraph_count": len(anchors),
            "candidate_count": len(candidates), "empty_pages": index.get("empty_pages", []),
            "generated_files": ["parse_summary.json", "nanopubs.json"],
            "status": status, "status_reason": reason,
        }
        try:
            write_json(out / "parse_summary.json", dict(base, warnings=[reason]))
            write_json(out / "nanopubs.json", make_nanopubs(case if isinstance(case, dict) else {}, material, digest, status, reason))
        except OSError as write_exc:
            reason += "; additionally could not write failure artifacts: %s" % write_exc
        print(json.dumps({"status": status, "message": reason}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"status": status, "case_id": case["case_id"], "material_path": str(material),
                      "sha256": digest, "pages": len(index.get("pages", [])),
                      "paragraphs": len(anchors), "candidates": len(candidates),
                      "empty_pages": index.get("empty_pages", []), "out": str(out)}, ensure_ascii=False))
    return code


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument("--case", required=True)
    root.add_argument("--input", required=True)
    root.add_argument("--out", required=True)
    root.add_argument("--text")
    root.add_argument("--timeout-seconds", type=int, default=120)
    return root


def main():
    args = parser().parse_args()
    if args.timeout_seconds <= 0:
        print(json.dumps({"status": "failed", "message": "--timeout-seconds must be positive."}), file=sys.stderr)
        return 2
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
