---
name: "pdf"
description: "Use when tasks involve reading, creating, or reviewing PDF files where rendering and layout matter; prefer visual checks by rendering pages (Poppler) and use Python tools such as `reportlab`, `pdfplumber`, and `pypdf` for generation and extraction."
---

<!--
Adapted from openai/skills, skills/.curated/pdf/SKILL.md at commit
33a75a7b572867072dc0674bee8e63e06c19e67b, licensed under the Apache License 2.0
(see LICENSE.txt). Changes: intermediate files go under /tmp instead of the
working directory, and the output/pdf/ convention is dropped; Poppler is preinstalled, so the install steps and the
"ask the user" fallback are replaced by reporting a missing tool; text
extraction uses Poppler's pdftotext; added the step of opening rendered pages
with the image-viewing tool.
-->

# PDF Skill

## When to use
- Read or review PDF content where layout and visuals matter.
- Create PDFs programmatically with reliable formatting.
- Validate final rendering before delivery.

## Workflow
1. Prefer visual review: render PDF pages to PNGs and inspect them.
   - Use `pdftoppm`, which is installed in this environment.
   - Open each rendered PNG with your image-viewing tool and look at it; the
     page's charts, tables and layout are only visible that way.
   - If `pdftoppm` is missing, say so; do not try to install it, because this
     environment has no network access.
2. Use `reportlab` to generate PDFs when creating new documents.
3. Use `pdftotext` (Poppler) for text extraction and quick checks; do not rely on it for layout fidelity.
4. After each meaningful update, re-render pages and verify alignment, spacing, and legibility.

## Temp and output conventions
- Use `/tmp/pdfs/` for intermediate files; delete when done. Never write
  rendered pages inside the repository: anything there becomes part of your
  change.
- Keep filenames stable and descriptive.

## Dependencies
Poppler (`pdftoppm`, `pdftotext`) is preinstalled. Python PDF libraries are
not installed, and packages cannot be installed here.

## Environment
No required environment variables.

## Rendering command
```
mkdir -p /tmp/pdfs && pdftoppm -png $INPUT_PDF /tmp/pdfs/$OUTPUT_PREFIX
```

## Quality expectations
- Maintain polished visual design: consistent typography, spacing, margins, and section hierarchy.
- Avoid rendering issues: clipped text, overlapping elements, broken tables, black squares, or unreadable glyphs.
- Charts, tables, and images must be sharp, aligned, and clearly labeled.
- Use ASCII hyphens only. Avoid U+2011 (non-breaking hyphen) and other Unicode dashes.
- Citations and references must be human-readable; never leave tool tokens or placeholder strings.

## Final checks
- Do not deliver until the latest PNG inspection shows zero visual or formatting defects.
- Confirm headers/footers, page numbering, and section transitions look polished.
- Keep intermediate files organized or remove them after final approval.
