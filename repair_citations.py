#!/usr/bin/env python3
# ChatGPT Deep Research Citation Repair
# Copyright (C) 2026 The Citation Repair Authors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.

"""
Repair broken citations in ChatGPT Deep Research Markdown exports by aligning
Markdown markers to a paired PDF export.

This tool targets Markdown files downloaded from ChatGPT Deep Research reports
where the inline citations are no longer directly usable in Markdown.

It expects markers such as:
    \uE200cite\uE202turn18view0\uE202turn22view0\uE201
    \uE200entity\uE202["organization","NIST","..."]\uE201

The repair flow is position-based:
    1. Extract Markdown markers in reading order (`cite` + `entity`).
    2. Extract citation-style clickable links from the paired PDF export in reading order.
    3. Align the two sequences one by one.
    4. Keep `entity` markers as plain text and replace `cite` markers with footnotes
       built from the aligned PDF URLs.

Subcommands:
    extract-pdf-links   Extract clickable PDF links into a JSON inventory.
    repair              Produce a fixed Markdown file with footnote references.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional


MARKER_START = "\uE200"
MARKER_MID = "\uE202"
MARKER_END = "\uE201"

MARKER_RE = re.compile(
    re.escape(MARKER_START)
    + r"(?P<kind>cite|entity)"
    + re.escape(MARKER_MID)
    + r"(?P<body>.*?)"
    + re.escape(MARKER_END),
    re.DOTALL,
)

INDIRECT_OBJECT_RE = re.compile(rb"(?s)(\d+)\s+(\d+)\s+obj(.*?)endobj")
STREAM_RE = re.compile(rb"(?s)<<(.*?)>>\s*stream\r?\n(.*?)\r?\nendstream")
REF_RE = re.compile(rb"(\d+)\s+(\d+)\s+R")
PAGES_REF_RE = re.compile(rb"/Pages\s+(\d+)\s+(\d+)\s+R")
OBJSTM_META_RE = re.compile(rb"/N\s+(\d+).*?/First\s+(\d+)", re.DOTALL)
RECT_RE = re.compile(rb"/Rect\s*\[([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)\]")
URI_RE = re.compile(rb"/URI\s*\(((?:\\.|[^\\)])*)\)")


@dataclass
class PdfLink:
    page_object: int
    page_index: int
    annot_index: int
    object_number: int
    x: float
    y: float
    width: float
    height: float
    url: str
    is_small_link: bool


@dataclass
class MarkdownMarker:
    index: int
    kind: str
    body: str


class CitationRepairError(RuntimeError):
    """Raised when the input pair cannot be repaired safely."""


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def write_text(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8", newline="\n")


def decode_pdf_literal_string(raw: bytes) -> str:
    text = raw.decode("latin-1")
    text = text.replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
    return text


def parse_pdf_objects(pdf_bytes: bytes) -> Dict[int, bytes]:
    objects: Dict[int, bytes] = {}
    object_streams: List[bytes] = []

    for match in INDIRECT_OBJECT_RE.finditer(pdf_bytes):
        object_number = int(match.group(1))
        body = match.group(3).strip()
        objects[object_number] = body

        stream_match = STREAM_RE.search(body)
        if not stream_match:
            continue

        dictionary = stream_match.group(1)
        stream_data = stream_match.group(2)
        if b"/Type /ObjStm" in dictionary and b"/Filter /FlateDecode" in dictionary:
            object_streams.append(body)

    for object_stream_body in object_streams:
        stream_match = STREAM_RE.search(object_stream_body)
        if not stream_match:
            continue

        dictionary = stream_match.group(1)
        stream_data = stream_match.group(2)
        meta_match = OBJSTM_META_RE.search(dictionary)
        if not meta_match:
            continue

        item_count = int(meta_match.group(1))
        first_offset = int(meta_match.group(2))

        try:
            inflated = zlib.decompress(stream_data)
        except zlib.error:
            inflated = zlib.decompress(stream_data, -15)

        header = inflated[:first_offset]
        payload = inflated[first_offset:]
        numbers = [int(value) for value in re.findall(rb"\d+", header)]
        if len(numbers) < item_count * 2:
            continue

        entries = [(numbers[index * 2], numbers[index * 2 + 1]) for index in range(item_count)]
        for index, (object_number, offset) in enumerate(entries):
            next_offset = entries[index + 1][1] if index + 1 < len(entries) else len(payload)
            objects[object_number] = payload[offset:next_offset].strip()

    return objects


def extract_ref_list(payload: bytes) -> List[int]:
    return [int(match.group(1)) for match in REF_RE.finditer(payload)]


def get_ref_array(objects: Dict[int, bytes], owner: bytes, key: bytes) -> List[int]:
    direct_pattern = re.compile(rb"/" + re.escape(key) + rb"\s*\[(.*?)\]", re.DOTALL)
    direct_match = direct_pattern.search(owner)
    if direct_match:
        return extract_ref_list(direct_match.group(1))

    indirect_pattern = re.compile(rb"/" + re.escape(key) + rb"\s+(\d+)\s+(\d+)\s+R")
    indirect_match = indirect_pattern.search(owner)
    if not indirect_match:
        return []

    ref_object = int(indirect_match.group(1))
    referenced = objects.get(ref_object, b"")
    return extract_ref_list(referenced)


def find_pages_root_ref(objects: Dict[int, bytes]) -> int:
    for object_number, payload in objects.items():
        if b"/Type /Catalog" not in payload:
            continue

        pages_match = PAGES_REF_RE.search(payload)
        if pages_match:
            return int(pages_match.group(1))

    raise CitationRepairError("Unable to find /Type /Catalog with a /Pages reference in the PDF.")


def iter_page_refs(objects: Dict[int, bytes], pages_root_ref: int) -> Iterator[int]:
    visited: set[int] = set()

    def walk(ref: int) -> Iterator[int]:
        if ref in visited:
            return
        visited.add(ref)

        payload = objects.get(ref)
        if payload is None:
            return

        if re.search(rb"/Type\s*/Pages\b", payload):
            for kid_ref in get_ref_array(objects, payload, b"Kids"):
                yield from walk(kid_ref)
            return

        if re.search(rb"/Type\s*/Page\b", payload):
            yield ref

    yield from walk(pages_root_ref)


def extract_pdf_links(pdf_path: Path) -> List[PdfLink]:
    objects = parse_pdf_objects(pdf_path.read_bytes())
    pages_root_ref = find_pages_root_ref(objects)
    page_refs = list(iter_page_refs(objects, pages_root_ref))
    if not page_refs:
        raise CitationRepairError("Unable to find any /Type /Page objects in the PDF.")

    links: List[PdfLink] = []
    for page_index, page_object in enumerate(page_refs, start=1):
        page_payload = objects[page_object]
        annot_refs = get_ref_array(objects, page_payload, b"Annots")
        for annot_index, annot_object in enumerate(annot_refs):
            annot_payload = objects.get(annot_object, b"")
            if b"/Subtype /Link" not in annot_payload:
                continue

            rect_match = RECT_RE.search(annot_payload)
            uri_match = URI_RE.search(annot_payload)
            if not rect_match or not uri_match:
                continue

            x1 = float(rect_match.group(1))
            y1 = float(rect_match.group(2))
            x2 = float(rect_match.group(3))
            y2 = float(rect_match.group(4))
            width = round(abs(x2 - x1), 2)
            height = round(abs(y2 - y1), 2)

            links.append(
                PdfLink(
                    page_object=page_object,
                    page_index=page_index,
                    annot_index=annot_index,
                    object_number=annot_object,
                    x=x1,
                    y=y1,
                    width=width,
                    height=height,
                    url=decode_pdf_literal_string(uri_match.group(1)),
                    is_small_link=width <= 13.1 and height <= 12.0,
                )
            )

    return links

def extract_markdown_markers(markdown_text: str) -> List[MarkdownMarker]:
    markers: List[MarkdownMarker] = []
    for index, match in enumerate(MARKER_RE.finditer(markdown_text), start=1):
        markers.append(MarkdownMarker(index=index, kind=match.group("kind"), body=match.group("body")))
    return markers


def entity_display_text(entity_body: str) -> str:
    quoted_parts = re.findall(r'"([^"]+)"', entity_body)
    if len(quoted_parts) >= 2:
        return quoted_parts[1]
    return entity_body


def order_pdf_links_for_reading(links: List[PdfLink]) -> List[PdfLink]:
    return sorted(links, key=lambda link: (link.page_index, -link.y, link.x, link.annot_index, link.object_number))


def select_pdf_links_for_marker_alignment(pdf_links: List[PdfLink], marker_count: int) -> tuple[List[PdfLink], bool]:
    small_links = [link for link in pdf_links if link.is_small_link]
    selected_links = small_links if len(small_links) >= marker_count else list(pdf_links)

    if len(selected_links) < marker_count:
        raise CitationRepairError(
            f"Unable to auto-align markers: Markdown contains {marker_count} markers, "
            f"but the PDF only exposes {len(selected_links)} clickable links."
        )

    ordered_links = order_pdf_links_for_reading(selected_links)
    return ordered_links[:marker_count], selected_links is small_links


def footnote_text(title: str, url: str) -> str:
    title = title.strip()
    url = url.strip()
    return f"{title}. {url}" if title else url


def repair_markdown(
    md_path: Path,
    pdf_path: Path,
    output_path: Path,
    bibliography_title: str,
    emit_pdf_inventory: bool,
) -> Dict[str, Any]:
    markdown_text = read_text(md_path)
    markers = extract_markdown_markers(markdown_text)
    pdf_links = extract_pdf_links(pdf_path)

    if emit_pdf_inventory:
        inventory_path = output_path.with_suffix(".pdf-links.json")
        inventory_path.write_text(
            json.dumps([asdict(link) for link in pdf_links], indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    aligned_links, used_small_links_only = select_pdf_links_for_marker_alignment(pdf_links, len(markers))

    source_order: List[str] = []
    source_numbers: Dict[str, int] = {}
    alignment_index = 0

    def replace_marker(match: re.Match[str]) -> str:
        nonlocal alignment_index

        if alignment_index >= len(aligned_links):
            raise CitationRepairError("Marker alignment ran out of PDF links before the Markdown markers were exhausted.")

        marker_kind = match.group("kind")
        marker_body = match.group("body")
        link = aligned_links[alignment_index]
        alignment_index += 1

        if marker_kind == "entity":
            return entity_display_text(marker_body)

        url = link.url.strip()
        if not url:
            return ""

        if url not in source_numbers:
            source_numbers[url] = len(source_order) + 1
            source_order.append(url)

        return " " + f"[^{source_numbers[url]}]"

    repaired_text = MARKER_RE.sub(replace_marker, markdown_text)
    repaired_text = re.sub(r"[ \t]+(\r?\n)", r"\1", repaired_text).rstrip()

    footnotes: List[str] = ["", bibliography_title, ""]
    for url in source_order:
        footnotes.append(f"[^{source_numbers[url]}]: {footnote_text('', url)}")

    final_text = repaired_text + "\n" + "\n".join(footnotes) + "\n"
    write_text(output_path, final_text)

    warnings_path = output_path.with_suffix(".warnings.txt")
    if warnings_path.exists():
        warnings_path.unlink()

    return {
        "output_path": str(output_path.resolve()),
        "mode": "marker-position-alignment",
        "citation_count": len(source_order),
        "warning_count": 0,
        "pdf_url_count": len({link.url for link in pdf_links}),
        "pdf_link_count": len(pdf_links),
        "aligned_marker_count": len(markers),
        "aligned_pdf_link_count": len(aligned_links),
        "used_small_links_only": used_small_links_only,
    }


def command_extract_pdf_links(args: argparse.Namespace) -> int:
    links = extract_pdf_links(args.pdf_path)
    payload = [asdict(link) for link in links]
    output_path = args.output or args.pdf_path.with_suffix(".pdf-links.json")
    output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {len(links)} PDF links to {output_path.resolve()}")
    return 0


def command_repair(args: argparse.Namespace) -> int:
    output_path = args.output or args.markdown_path.with_name(args.markdown_path.stem + ".fixed.md")
    summary = repair_markdown(
        md_path=args.markdown_path,
        pdf_path=args.pdf_path,
        output_path=output_path,
        bibliography_title=args.bibliography_title,
        emit_pdf_inventory=args.emit_pdf_inventory,
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Repair Deep Research style Markdown citations by aligning Markdown markers "
            "(`cite` + `entity`) to citation-style links from a paired PDF."
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    extract_parser = subparsers.add_parser(
        "extract-pdf-links",
        help="Extract clickable links from a PDF into JSON.",
    )
    extract_parser.add_argument("pdf_path", type=Path, help="Path to the source PDF.")
    extract_parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Where to write the link inventory JSON. Default: <pdf>.pdf-links.json",
    )
    extract_parser.set_defaults(func=command_extract_pdf_links)

    repair_parser = subparsers.add_parser(
        "repair",
        help="Repair a Markdown file by aligning its markers to citation-style PDF links.",
    )
    repair_parser.add_argument("markdown_path", type=Path, help="Path to the source Markdown.")
    repair_parser.add_argument("pdf_path", type=Path, help="Path to the paired PDF.")
    repair_parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Where to write the repaired Markdown. Default: <markdown>.fixed.md",
    )
    repair_parser.add_argument(
        "--bibliography-title",
        default="## References",
        help="Heading to place above the generated footnote list. Default: '## References'.",
    )
    repair_parser.add_argument(
        "--emit-pdf-inventory",
        action="store_true",
        help="Also write <output>.pdf-links.json with the extracted PDF link inventory.",
    )
    repair_parser.set_defaults(func=command_repair)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        return int(args.func(args))
    except CitationRepairError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
