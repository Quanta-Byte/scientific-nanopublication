#!/usr/bin/env python3
"""Build page-level PDF text indices and verify verbatim evidence locations."""

import argparse
import hashlib
import json
import subprocess
import sys
import unicodedata
from pathlib import Path


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path, value):
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def normalize_with_map(text):
    """NFKC/whitespace normalization with a map to original character offsets."""
    chars = []
    offsets = []
    pending_space = None
    for index, original in enumerate(text):
        for char in unicodedata.normalize("NFKC", original):
            if char.isspace():
                if chars:
                    pending_space = index
                continue
            if pending_space is not None and chars and chars[-1] != " ":
                chars.append(" ")
                offsets.append(pending_space)
            chars.append(char)
            offsets.append(index)
            pending_space = None
    while chars and chars[-1] == " ":
        chars.pop()
        offsets.pop()
    return "".join(chars), offsets


def exact_matches(text, quote):
    if not quote:
        return []
    starts = []
    start = text.find(quote)
    while start >= 0:
        starts.append(start)
        start = text.find(quote, start + 1)
    return starts


def normalized_matches(text, quote):
    normalized_text, text_map = normalize_with_map(text)
    normalized_quote, _ = normalize_with_map(quote)
    if not normalized_quote:
        return []
    matches = []
    start = normalized_text.find(normalized_quote)
    while start >= 0:
        end = start + len(normalized_quote)
        if end > len(text_map):
            break
        matches.append((text_map[start], text_map[end - 1] + 1))
        start = normalized_text.find(normalized_quote, start + 1)
    return matches


def tool_version():
    try:
        result = subprocess.run(
            ["pdftotext", "-v"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (result.stderr + result.stdout).decode("utf-8", errors="replace").strip()
    return text.splitlines()[0] if text else None


def index_pdf(args):
    pdf = Path(args.pdf)
    if not pdf.is_file():
        raise ValueError(f"PDF not found: {pdf}")
    layout = getattr(args, "layout", False)
    command = ["pdftotext"] + (["-layout"] if layout else []) + [str(pdf), "-"]
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=args.timeout_seconds,
        )
    except FileNotFoundError as exc:
        raise ValueError("pdftotext is unavailable; use the runtime-declared PDF/OCR tool or report a partial result") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"pdftotext exceeded the {args.timeout_seconds}-second timeout; render/OCR affected pages or save a partial result") from exc
    warnings = []
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"pdftotext failed with exit {result.returncode}: {message}")
    try:
        text = result.stdout.decode("utf-8")
    except UnicodeDecodeError:
        text = result.stdout.decode("utf-8", errors="replace")
        warnings.append("Invalid UTF-8 bytes were replaced during extraction; inspect affected quotations.")
    page_texts = text.split("\f")
    if len(page_texts) > 1 and not page_texts[-1].strip():
        page_texts.pop()
    offset = 0
    pages = []
    for number, page_text in enumerate(page_texts, 1):
        pages.append({
            "pdf_page": number,
            "char_offset": offset,
            "text_length": len(page_text.strip()),
            "text": page_text,
        })
        offset += len(page_text) + 1
    empty_pages = [page["pdf_page"] for page in pages if not page["text"].strip()]
    nonempty = len(pages) - len(empty_pages)
    status = "no_text" if nonempty == 0 else ("partial" if empty_pages else "success")
    if empty_pages:
        warnings.append(f"Pages without extracted text: {empty_pages}; inspect them for scanned or figure-only content before claiming absence.")
    payload = {
        "schema_version": "1.0",
        "file_name": pdf.name,
        "sha256": sha256_file(pdf),
        "status": status,
        "page_count": len(pages),
        "empty_pages": empty_pages,
        "extraction": {
            "tool": "pdftotext",
            "method": "text_layer",
            "version": tool_version(),
            "layout": layout,
            "page_separator": "form-feed",
            "offset_convention": "0-based, end-exclusive within each page text",
        },
        "warnings": warnings,
        "pages": pages,
    }
    write_json(args.out, payload)
    print(json.dumps({"status": status, "out": str(args.out), "pages": len(pages), "empty_pages": empty_pages, "warnings": warnings}, ensure_ascii=False))
    return 0 if nonempty else 3


def find_quote(data, quote, page_number=None):
    if not quote:
        raise ValueError("quote must not be empty")
    pages = data.get("pages", [])
    if page_number is not None:
        pages = [page for page in pages if page.get("pdf_page") == page_number]
        if not pages:
            raise ValueError(f"PDF page {page_number} is absent from the index")
    matches = []
    for page in pages:
        text = page.get("text", "")
        for start in exact_matches(text, quote):
            matches.append({
                "pdf_page": page.get("pdf_page"),
                "char_start": start,
                "char_end": start + len(quote),
                "match_type": "exact",
                "matched_text": text[start:start + len(quote)],
            })
        page_matches = [item for item in matches if item["pdf_page"] == page.get("pdf_page")]
        if not page_matches:
            for start, end in normalized_matches(text, quote):
                matches.append({
                    "pdf_page": page.get("pdf_page"),
                    "char_start": start,
                    "char_end": end,
                    "match_type": "normalized",
                    "matched_text": text[start:end],
                })
    return {
        "status": "matched" if matches else "not_found",
        "source_sha256": data.get("sha256"),
        "match_count": len(matches),
        "matches": matches,
        "note": None if matches else "Check page selection, OCR needs, hyphenation, and whether the quote is actually verbatim.",
    }


def locate_quote(args):
    data = json.loads(Path(args.index).read_text(encoding="utf-8"))
    payload = find_quote(data, args.quote, args.page)
    if args.out:
        write_json(args.out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["matches"] else 1


def locate_batch(args):
    data = json.loads(Path(args.index).read_text(encoding="utf-8"))
    requests = json.loads(Path(args.quotes).read_text(encoding="utf-8"))
    if not isinstance(requests, list):
        raise ValueError("Batch quote input must be a JSON array of {evidence_id, quote, pdf_page} objects")
    results = []
    for number, request in enumerate(requests):
        if not isinstance(request, dict):
            raise ValueError(f"Batch item {number} must be an object")
        result = find_quote(data, request.get("quote", ""), request.get("pdf_page"))
        result["evidence_id"] = request.get("evidence_id")
        results.append(result)
    payload = {
        "status": "matched" if all(item["match_count"] for item in results) else "partial",
        "source_sha256": data.get("sha256"),
        "request_count": len(results),
        "unmatched_ids": [item["evidence_id"] for item in results if not item["match_count"]],
        "results": results,
    }
    write_json(args.out, payload)
    print(json.dumps({"status": payload["status"], "request_count": len(results), "unmatched_ids": payload["unmatched_ids"], "out": args.out}, ensure_ascii=False))
    return 0 if payload["status"] == "matched" else 1


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    index = commands.add_parser("index", help="Extract page-delimited PDF text and source hash")
    index.add_argument("--pdf", required=True)
    index.add_argument("--out", required=True)
    index.add_argument("--timeout-seconds", type=int, default=120)
    index.set_defaults(function=index_pdf)
    locate = commands.add_parser("locate", help="Locate an exact or explicitly normalized quote")
    locate.add_argument("--index", required=True)
    locate.add_argument("--quote", required=True)
    locate.add_argument("--page", type=int)
    locate.add_argument("--out")
    locate.set_defaults(function=locate_quote)
    batch = commands.add_parser("locate-batch", help="Verify many quotes in one invocation")
    batch.add_argument("--index", required=True)
    batch.add_argument("--quotes", required=True, help="JSON array of {evidence_id, quote, pdf_page}")
    batch.add_argument("--out", required=True)
    batch.set_defaults(function=locate_batch)
    return root


def main():
    args = parser().parse_args()
    try:
        return args.function(args)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
