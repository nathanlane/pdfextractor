# Make PDF extraction available through an agent-first CLI

PDFExtractor prepares PDFs for retrieval-augmented generation (RAG) by producing
faithful Markdown or plain text with traceable page references. We will move
processing out of the notebooks into shared Python functions so agents, terminal
users and Gradio users get the same results. Explicit OCR keeps users in control
of which documents leave their machine and when they incur charges.

**Agreed on 2026-12-14.** The independent design review informed the
product specification and implementation tickets. This record describes the
target design.

## One implementation across interfaces

Package `pdfextractor` with `uv` so it runs from any directory. Expose every
interactive operation as a non-interactive Typer command. Agents can discover
options with `--help`, preview work with `--dry-run` and request structured
results and errors with `--json`. Use stable exit codes and keep progress off
standard output in JSON mode.

| Command | Responsibility |
| --- | --- |
| `inspect` | Assess text coverage locally and flag pages that may need OCR. |
| `extract` | Read embedded text with PyMuPDF, explicitly disabling automatic OCR. |
| `ocr` | Send selected pages to the approved provider and model for transcription. |
| `lint` | Report Markdown issues. Apply fixes only with `--fix`. |
| `providers`, `models` | Show credential availability and discover compatible models. |
| `doctor` | Diagnose installation and configuration locally by default. |

In an interactive terminal, running `pdfextractor` opens Questionary menus with
Rich progress displays. Support file browsing and multiple selection, with
optional `fzf` search. Keep the conversion and OCR notebooks as thin Gradio
interfaces. This changes the former single-file notebook convention. Update
the notebook guidance during migration.

## OCR and authorization

One shared skill guides Claude Code and Codex through inspection, model choice,
batch approval, execution and verification. An agent may recommend OCR after
inspection. Only an explicit request authorizes it. One approval covers the
specified batch. An agent can pass `--yes` when the user has already authorized
that work. Unattended commands must never wait for input.

Default to OpenRouter and offer DeepInfra explicitly. Support live model
discovery, a saved preference, manual model IDs, advanced OpenRouter PDF
settings and an optional prompt file. If the selected model is unavailable,
show alternatives and let the user choose. Never silently switch models or
providers.

Keep optional preferences in `$XDG_CONFIG_HOME/pdfextractor/config.toml`
(normally `~/.config/pdfextractor/config.toml`). Command options take precedence
over environment settings, saved preferences and built-in defaults, in that
order. Resolve credentials separately from the environment, the user-level
`.env` beside the configuration file, then the repository `.env` for compatibility.
Never print keys or pass them as command arguments.

## Output and recovery

- Process one or more selected files sequentially. Support a single page or
  contiguous range and distinguish range outputs by filename. Preserve PDF
  page markers by default, with an option to strip them.
- Leave PDFs untouched. Write Markdown by default or plain text on request,
  alongside the source unless an output directory is specified. Skip existing
  results unless `--overwrite` is explicit. This deliberately leaves detection
  of changed source PDFs to the user.
- Apply conservative automatic cleanup with `ftfy` and selected `rumdl` rules.
  Verify fidelity on representative papers before enabling fixes. Preserve
  wording, numbers, tables, citations and page markers. Support `--no-clean`
  and optional raw output.
- Use the OpenAI Python SDK's bounded retries for transient failures in both
  providers. Report page counts, character counts, sparse pages and failed
  ranges. Publish complete results atomically. On partial failure, report
  failure and preserve successful chunks as `paper.md.partial` so a
  `*.md` ingestion pass skips them. Continue independent files in the batch.

## Scope and migration

Keep the toolkit focused on PDF inspection, extraction, OCR and cleanup.
Retire the standalone cleaner once its useful functions are covered.
Reuse existing extraction and recovery code where practical. Test each
migration against existing behavior and review it for unnecessary complexity.

Start with local inspection and extraction, then cleaning, OpenRouter and
DeepInfra. Add the interactive interface, skill and diagnostics before
completing notebook migration.

Agents compose commands. Keep RAG ingestion, editorial work and structured
data extraction downstream. Defer searchable PDFs, recursive indexing,
concurrency, persistent jobs, checksums, budgeting, plugins and an MCP server.
