---
name: "office"
description: "Use when a task involves Office or OpenDocument files (.docx, .doc, .pptx, .ppt, .xlsx, .xls, .odt, .odp, .ods, .rtf): convert them to PDF with headless LibreOffice, render the pages to PNG with Poppler, and look at them, so slides, page layout, charts and embedded images are visible."
---

# Office documents

Word, PowerPoint and Excel files, and their OpenDocument counterparts, are zip
archives of XML. Reading that XML gives you the text but not what the document
looks like: slide layout, charts, shapes, images and formatting only show up
once the document is rendered. Render it, then look at it.

## Workflow

1. Convert the file to PDF with headless LibreOffice:
   ```
   mkdir -p /tmp/office
   soffice -env:UserInstallation=file:///tmp/office/profile --headless \
     --convert-to pdf --outdir /tmp/office /media/report.docx
   ```
   This writes `/tmp/office/report.pdf`. The first run takes a few seconds
   while LibreOffice creates its profile.
2. Render the pages to PNG with Poppler:
   ```
   pdftoppm -png -r 100 /tmp/office/report.pdf /tmp/office/report
   ```
   This writes one PNG per page or slide: `report-1.png`, `report-2.png`, ...
   For a long document, render a range with `-f FIRST -l LAST`.
3. Open each PNG with your image-viewing tool and look at it.

## Notes

- Each slide becomes one page. A spreadsheet prints each sheet over as many
  pages as it needs, so a wide sheet can split across pages, and hidden
  sheets, rows and columns are not printed.
- For the text as well, run `pdftotext -layout /tmp/office/report.pdf -` after
  step 1.
- A `.pdf` needs no conversion: skip step 1 (see the pdf skill).
- Keep every output under `/tmp/office`. Files written inside the repository
  become part of your change.
- `soffice`, `pdftoppm` and `pdftotext` are installed. If one is missing, say
  so; there is no network access to install it.
- Arial, Times New Roman, Courier New, Calibri and Cambria render with
  metric-compatible substitutes, so text keeps its size and line breaks.
  Other fonts may be replaced and look different.
