# ChatGPT Deep Research Citation Repair

`repair_citations.py` is a small Python CLI for fixing broken citations in Markdown files downloaded from ChatGPT Deep Research reports.

It repairs the common case where:

- the exported Markdown contains unusable marker-based citations
- the paired PDF still contains clickable citation links
- you want a final Markdown file with usable footnote references

This project is an independent utility and is not affiliated with or endorsed by OpenAI.

It works by aligning:

1. Markdown markers in reading order
2. Citation-style clickable links from a paired PDF in reading order

Then it:

- keeps `entity` markers as plain text
- replaces `cite` markers with footnote references
- appends a usable references section to the end of the Markdown file

## What It Repairs

This tool is designed for ChatGPT Deep Research Markdown exports that contain markers such as:

```text
\uE200cite\uE202turn18view0\uE202turn22view0\uE201
\uE200entity\uE202["organization","NIST","..."]\uE201
```

The current implementation does **not** use a manual mapping file.
Instead, it relies on positional alignment between:

- all Markdown markers (`cite` + `entity`)
- all citation-style clickable links in the paired PDF

## Features

- Pure Python, no third-party dependencies
- Extracts clickable links directly from PDF objects
- Converts `entity` markers into readable text
- Converts `cite` markers into Markdown footnotes
- Targets citation failures in downloaded ChatGPT Deep Research Markdown reports
- Can optionally export the PDF link inventory as JSON

## Requirements

- Python 3.10 or newer

## Usage

### 1. Extract PDF links

```bash
python repair_citations.py extract-pdf-links input.pdf
```

Optional output path:

```bash
python repair_citations.py extract-pdf-links input.pdf -o input.pdf-links.json
```

### 2. Repair a downloaded Markdown report

```bash
python repair_citations.py repair input.md input.pdf -o input.fixed.md
```

Optional PDF inventory output:

```bash
python repair_citations.py repair input.md input.pdf -o input.fixed.md --emit-pdf-inventory
```

## How It Works

The repair flow is:

1. Parse the Markdown export and collect every special marker in order.
2. Parse the PDF export and collect every small clickable citation link in reading order.
3. Align the two sequences one by one.
4. Replace:
   - `entity` with plain text
   - `cite` with footnote labels such as `[^1]`
5. Append a `## References` section at the end of the Markdown.

## Output

Running `repair` produces:

- a repaired Markdown file
- optionally, a `*.pdf-links.json` file containing the extracted PDF links

## Limitations

This tool assumes the downloaded Markdown and its paired PDF export are structurally aligned.
It works best when:

- the Markdown and PDF come from the same ChatGPT Deep Research report
- the PDF still contains clickable citation links
- the number and order of Markdown markers matches the number and order of citation links in the PDF

If the export format changes, or if the PDF no longer preserves clickable citation links, the alignment may be incorrect.

## Privacy Notes

If you plan to publish this repository:

- do not commit private PDFs or private Markdown exports unless they are safe to share
- do not include absolute local paths in docs, examples, or screenshots
- review generated outputs for personal names, organization names, internal links, or confidential content
- prefer generic filenames such as `input.md`, `input.pdf`, and `output.fixed.md` in public documentation

This README intentionally avoids local machine paths and user-specific information.

## Example Repository Layout

```text
.
├── README.md
├── repair_citations.py
├── input.md
└── input.pdf
```

## License

Released under the terms of the [GNU General Public License, version 3](https://www.gnu.org/licenses/gpl-3.0.html)

See the [LICENSE](LICENSE) file for the full license text.
