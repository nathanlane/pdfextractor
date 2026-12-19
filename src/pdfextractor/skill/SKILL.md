---
name: pdfextractor
description: Inspect research PDFs, extract embedded text locally, clean extracted Markdown, or run explicitly authorized OCR with PDFExtractor. Use for text coverage, scanned papers, PDF page ranges, Markdown or plain-text extraction, interpreting OCR reports, and reviewing transcription fidelity on request. Use other workflows for reviewing paper content, arbitrary Markdown editing, rewriting unresolved passages, or ingesting documents into an index.
metadata:
  version: "1.1.1"
  provenance: original
---

# Process a PDF selection

## Inspect locally

Start with PDFs on disk. If given a web link, ask the user to save the PDF
and share its path. Do not request website credentials or cookies, repeat
signed links, or pass them to the CLI.

1. Check that `pdfextractor --help` works from the user's paper directory. If
   the command is missing or older, follow the
   [repository setup procedure](https://github.com/nathanlane/pdfextractor#use-pdfextractor-in-claude-code-or-codex).
   Use `doctor --json` to check the running executable and local extraction.
   Consult `pdfextractor <command> --help` for the installed version's options
   and the [repository usage guide](https://github.com/nathanlane/pdfextractor/blob/main/docs/usage.md) for procedure details.
2. Identify the named files and physical PDF pages, starting at 1. Use an
   explicit file list and pass `--pages N` or `--pages N-M` for a single page or
   inclusive range in each PDF. Omit `--pages` for whole files only. Separate
   calls can handle files with different ranges.
3. Run `pdfextractor inspect --non-interactive --json [--pages N-M] PDF...`.
   Use embedded-text counts, `sparse_pages`, `empty_pages`, `suspect_pages`
   (advisory flags that catch possible rotated tables, degraded OCR, or broken
   font mappings and emit an advisory OCR warning), and file errors to explain
   what can be extracted locally and which pages may need OCR. Report
   `suspect_pages` alongside sparse and empty pages; you may recommend targeted
   `--pages` OCR, and run OCR only after an explicit user request. Sparse or
   empty embedded text can also occur on a visually blank page. For
   inspection-only requests, stop after reporting the findings and options.
   Inspection is read-only and grants no permission to upload.

## Preview the requested work

- For local extraction, use `extract --dry-run --non-interactive --json`. Show
  the files, page ranges, destinations, skips and any replacements, including
  requested raw copies. Parse JSON to recover executable and output paths
  with their original Unicode characters. Run without `--dry-run` when
  extraction is requested and the preview matches the scope, and report any
  `suspect_pages` or advisory warnings from the completed result (you may
  recommend targeted `--pages` OCR, and run it only after an explicit user
  request). Keep page markers unless the user asks to omit them. Use
  `--overwrite` only when replacement is authorized.
- For OCR choices, use `providers --non-interactive --json`, then consult
  `models --help` and query `models --non-interactive --json` for the chosen
  provider. Include DeepInfra among the options when the CLI lists it and
  check that the installed CLI can use it. Catalogue queries retrieve metadata
  and can contact the provider without sending PDF pages. Use `doctor` for
  local diagnostics. Follow the usage guide for private keys, model defaults
  and provider settings. Keep keys out of chat, commands, preferences and
  user-visible output.
- Preview OCR with `ocr --dry-run --non-interactive --json` and the exact
  selection and options. Report destinations, skips and replacements as for
  local extraction. Include the resolved provider, model, applicable PDF
  engine, any separate parser fee, and that model charges can apply. Use CLI
  results to distinguish known incompatibility or unavailability from an
  unlisted model or a catalogue outage. Label fallback choices and unverified
  IDs. If the requested choice is unavailable, report the reason and offer
  compatible options. A manual ID can be used when its compatibility is known
  or the user authorizes that exact unverified choice.
- To keep one structured batch report, include `--save-report PATH` in the
  preview and execution. Use a fresh lowercase `.json` path away from inputs
  and transcription outputs. Preview and decline create no report. An explicit
  all-skipped execution can save the report without credentials or upload
  approval when nothing needs OCR.

## Clean extracted Markdown

1. Use `pdfextractor clean paper.md --out paper.cleaned.md --dry-run --json
   --non-interactive` to preview mechanical normalization of one local file.
   To check split words, add `--repair --source paper.pdf` using the original
   local PDF. Choose a fresh destination separate from both inputs.
2. Check the exit code, `verified`, the planned `destination` and findings.
   For verified repair runs, also check `verified_joins` and PDF coverage.
   Zero joins can be a successful result. Repair without a source reports
   `missing_source` for each detected candidate with a known physical page.
   Candidates without usable page locations receive `missing_markers` or
   `uncertain_page` findings.
   Explain skips and remaining damage using their reasons and original lines
   and physical pages when available.
3. For an explicitly requested save, repeat with the same inputs, options
   and destination and remove `--dry-run`. Check `status`, `published` and the
   returned destination, then verify the saved text and page markers. Leave
   unresolved passages intact. Cleaning never starts OCR or rewrites them.

## Run authorized OCR

After the dry run, show the exact files, pages, destinations, replacements,
provider, model and applicable parser fees. Ask for explicit approval of the
previewed batch before upload. Repeat the preview and approval for changes to
files, pages, destinations, replacements or OCR settings. If a choice becomes
unavailable, wait for the user's choice even when the CLI suggests alternatives.

Use `ocr --yes --non-interactive --json` only for the authorized selection.
Pass the previewed provider, model and applicable PDF engine explicitly so
that a change in defaults cannot change the route. Preserve the exact file
list, pages, destinations and replacement options from the preview. Use any
requested custom prompt through the CLI's prompt-file option.

## Interpret the finished report

Capture stdout JSON, stderr diagnostics and the exit status. Exit 0 covers
completions and skips. Exit 1 can include completed files alongside partial
or failed files, or a separate `report_error`. Exit 2 rejects the invocation
before document writes or uploads.

- Give the actual `saved_destination`, any `partial_destination` or recovery
  location, and any saved raw-copy and report paths. Verify reported files when
  accessible and flag unverified paths. Check completed files for readability,
  expected format and physical page markers when enabled. A planned
  `destination` does not establish that a file was written. Identify skipped
  and preserved prior outputs as earlier work. Keep partials, range samples,
  raw copies and reports outside ordinary whole-document ingestion.
- Summarize document outcomes and batch completeness. Reconcile selected
  physical pages as transcribed, verified blank, failed or unattempted.
  Skips sit outside processing totals. Use `failed_ranges` for the missing
  physical ranges, `failures` for each failed page's cause and
  `unattempted_ranges` for why processing stopped. Report unavailable page
  counts explicitly. Include text volume and timing when useful. Time per
  attempted page is unavailable when no page was attempted.
- Give submitted pages, input, output and total tokens, cost, and the
  reported-pages/submitted-pages coverage of each field. Distinguish reported
  zeros from unavailable values and label incomplete sums as subtotals. Include
  known usage and spend from rejected transcriptions. Call OpenRouter cost a
  reported charge and DeepInfra cost an estimate. State any unresolved spend
  and show cost per submitted page only with complete cost coverage, at least
  one submission and no unresolved spend.
- Report `report_error` separately from document outcomes. Keep the existing
  transcription files and save captured JSON stdout to a fresh path if a
  report is needed. When document publication fails, check for saved recovery
  text even if `failed_ranges` is empty. Recover existing work locally first.
- Report the batch `warning` and per-document `warnings` separately from
  failure causes. If recovery publication fails, say which transcription
  remains unsaved. If cleanup leaves a stale partial, identify it as prior
  work and keep it outside ordinary ingestion.

## Discuss recovery and further OCR

When asked how to recover missing pages, identify the affected files and
physical pages. Include this warning in every recovery answer: repeating the
whole selection resubmits its previously successful physical pages and may
charge for those pages again. Name those pages when the report identifies
them. A targeted page or contiguous range produces a separate range output
and does not merge with the earlier partial.
Let the CLI handle its built-in transient retries. For any additional paid
work, preview the exact new batch and wait for fresh authorization before
passing `--yes` or allowing any upload.

## Review fidelity only on request

Routine reporting describes page coverage and ingestion limits. Completeness
alone cannot establish transcription accuracy. When asked to assess fidelity,
compare representative original scans locally with the corresponding
transcription. Check prose, numbers, table structure (including blank cells
and negative values where present), omissions, duplication and bleed-through.
Record each sampled physical page, the sample size, discrepancies and what the
sample cannot establish. Describe any separate recovery work and its approval
status. Local comparison gives no permission for further paid OCR.
