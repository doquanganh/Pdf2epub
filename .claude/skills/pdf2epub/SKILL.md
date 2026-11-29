---
name: pdf2epub
description: Convert a PDF book (especially Vietnamese, including OCR'd scans) into a clean EPUB, proofreading long books with many parallel subagents on user-chosen models. Use when the user asks to convert a PDF to EPUB or to clean up an ebook made from a PDF.
---

# PDF → EPUB với soát lỗi song song

Tool: `pdf2epub.py` in the project root (needs poppler-utils, pandoc, fontconfig). Run `python3 pdf2epub.py selftest` once if unsure the setup works.

## 1. Settle the options (ask only what the user has not said)
- **PDF path**, **title**, **author** (title/author go into the EPUB metadata; the reader's footer shows them).
- **Models** for the proofreading assistants: one or more of `haiku`, `sonnet`, `opus` (default `sonnet`). With several models, chunks are assigned round-robin (chunk 0 → model 1, chunk 1 → model 2, …).
- **Parallelism**: how many assistants at once (default 10).

## 2. Prepare
```bash
python3 pdf2epub.py prepare "IN.pdf" --work "WORK"
```
This extracts text and images, builds Markdown, applies safe automatic OCR fixes and splits the book into `WORK/chunks/NNN.md` (one chapter or ≤60 000 characters each). If it reports the PDF has no text layer, tell the user to OCR it first (`ocrmypdf -l vie --force-ocr IN.pdf IN_ocr.pdf`) — do not continue.

Check `grep '^# ' WORK/book.md`: headings should be the book's chapters. If chapters were missed (unusual heading style), tell the user; the proofreaders will still work, only the table of contents is affected.

## 3. Proofread in parallel
List `WORK/chunks/*.md`. Skip chunks whose `WORK/corr/NNN.jsonl` already exists (resume support).
For every remaining chunk, launch one Agent with `subagent_type: "epub-proofreader"` and `model` = the chosen model for that chunk (round-robin), in the background, at most the chosen parallelism at a time. Prompt for each:

> Chunk: `WORK/chunks/NNN.md` — output: `WORK/corr/NNN.jsonl`. Project root: `<abs path of directory containing pdf2epub.py>`.

Wait for all to finish. If one failed or wrote no file, relaunch it once.

## 4. Build
```bash
python3 pdf2epub.py build --work "WORK" -o "OUT.epub" --title "TITLE" --author "AUTHOR"
```
It applies every fix whose "old" matches exactly once, skips fixes that change digits (numbers and dates stay as in the original), embeds a Vietnamese-capable font, writes metadata through a UTF-8 file and fails if any broken character (U+FFFD) is left.

Read `WORK/skipped.log`; mention notable skipped fixes to the user. Report: number of chunks, fixes applied, models used, output path. Remind the user to delete the old copy (and reader cache) on their e-reader before copying a new version with the same file name.

## Without Claude Code subagents
`python3 pdf2epub.py convert IN.pdf -o OUT.epub --models claude-opus-5-5,claude-sonnet-5-5 --workers 8 --title "..."` does all steps using the Anthropic API (`pip install anthropic`, `ANTHROPIC_API_KEY`).
