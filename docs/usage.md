# PDFExtractor usage guide

Start with the [CLI and agent Quickstarts](../README.md). Use this guide for
setup recovery, command options, OCR reports and notebooks. Run
`pdfextractor --help` or `pdfextractor <command> --help` to see the options
for your installed version.

## Make a synthetic sample

Create a two-page text document with a page break before the second sentence.
Put `This synthetic paper describes a local PDF extraction workflow.` on
physical page 1 and `Page two records the verified Markdown result for this sample.`
on physical page 2. Save or print the document to `paper.pdf` in your papers
folder, keeping the text selectable. Use it with either Quickstart.

## Repair and upgrade

[Install PDFExtractor](../README.md#install) from the source checkout.
Run installation and upgrade commands from the folder containing `pyproject.toml`.

For Windows x64, you can install uv with `winget install --id=astral-sh.uv -e`
in PowerShell. On Apple Silicon macOS 14 or later with Homebrew,
use `brew install uv`. Reopen your terminal after installing uv.

The `uv run --locked` trial uses `uv.lock`. To try the locked menu, run
`uv run --locked --python 3.12 pdfextractor` from the checkout.
Use `uv sync` to sync a project environment for the CLI. A standalone
`uv tool install` resolves the declared requirements in its own environment
and keeps working after you move the checkout.

### Find the intended executable

Run `Get-Command pdfextractor -All` in PowerShell or `type -a pdfextractor` in
Terminal to see what the shell will launch. Run `uv tool list` to check the
installation and `uv tool dir --bin` to locate its executable directory.
Try the uv installation directly from the papers folder. Use
`& "<tool-bin>\pdfextractor.exe" doctor` in PowerShell or
`"<tool-bin>/pdfextractor" doctor` in Terminal, substituting the actual directory.
Compare the running and PATH executables in the report. If the tool directory
is missing, add it to PATH or use `uv tool update-shell`. If an older command
takes precedence, put the intended tool directory first or use the direct path.
Agents need explicit approval before making PATH or shell changes. Reopen
the terminal or agent client and repeat the check. If the Windows launcher
or layout extraction reports a missing Microsoft runtime DLL, check the
[Microsoft Visual C++ x64 Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist/).

### Upgrading an existing checkout

From your PDFExtractor checkout, run `git remote -v` and `git branch -vv` to
confirm the source repository and the intended upstream branch. Check
`git status --short` for local changes.
If the checkout is clean and tracks the intended upstream, update it with
`git pull --ff-only`. If any check fails or Git cannot fast-forward, resolve
that with the checkout owner before proceeding.

From the updated checkout, use this command with explicit consent to replace
the intended uv installation, even if it still runs and the version is unchanged.

```sh
uv tool install --python 3.12 --reinstall-package pdfextractor .
```

If uv reports an invalid tool environment, use `uv tool list` and
`uv tool dir --bin` to confirm ownership before repairing it. With explicit
consent, run `uv tool uninstall pdfextractor`, then
`uv tool install --python 3.12 .` from the updated checkout. Get help if
ownership is unclear.

From the papers folder, run `doctor` and `setup --help` with the intended
executable. Check that help lists `--agent`. Older versions may have a working
`setup` command without that option. If the command still cannot start or
help lacks `--agent`, check the executable path and checkout before continuing.
Preview [agent setup](../README.md#agent-quickstart) if you use a skill.

### Migrate an older installation

After migrating from the old project name, use `import pdfextractor` in Python.
Find the current configuration directory in `checks.config_directory` from
`pdfextractor doctor --json`. Bring over any needed `config.toml` settings
without overwriting existing preferences. For OCR, copy only the provider keys
you use (`OPENROUTER_API_KEY` or `DEEPINFRA_API_KEY`) into the private `.env`
there. Leave old website credentials and cookies behind. Update route overrides
to `PDFEXTRACTOR_PROVIDER`, `PDFEXTRACTOR_MODEL` and `PDFEXTRACTOR_PDF_ENGINE`.

The notebooks now default to `pdfextractor_output/`. To reuse existing
transcriptions, select their folder before previewing OCR. Check the route,
skips and destinations before approving an upload.

## Verify local setup

From a terminal in your papers folder, run `pdfextractor setup`. Setup checks
native extraction on a disposable sample and then offers optional agent
integration and OCR guidance independently. Skip agent integration for
terminal-only use. Skip OCR guidance if your PDFs have embedded text. When
the check passes, run
`pdfextractor` for the keyboard menu or `pdfextractor inspect "paper.pdf"` to
check a named file. Use `pdfextractor setup --dry-run` to report readiness and
preview setup without changing user files.

`pdfextractor doctor` runs the same offline check without prompts. Both
commands report the running executable, the command found on PATH, host and
Python details, dependency status, configuration location and key presence.
A PATH warning can accompany a successful local check. See
[executable and PATH repair](#find-the-intended-executable) for the next steps.

Use `--non-interactive` or `--json` for unattended runs. Exit 0 confirms
local native text extraction and any requested setup action succeeded.
Exit 1 signals a failed sample check, setup conflict, installation failure
or cancellation. Exit 2 signals rejected arguments or invalid settings.
The JSON report includes `checks.local_extraction` after the sample check.
A passing check needs no provider keys and grants no permission for OCR.

## Agent setup troubleshooting

Use the [Agent Quickstart](../README.md#agent-quickstart) for the setup
commands and the prompt for delegating setup. If setup fails, check the
following from a session with access to this repository.

1. Check the client version with `codex --version` or `claude --version`.
   Check that Git, uv and repository access are available. Keep credentials
   in the normal sign-in flow.
2. [Find the intended executable](#find-the-intended-executable) and check
   that `setup --help` lists `--agent`. Older versions may have a `setup`
   command without it. Follow [Install](../README.md#install) for a first
   install, or [Upgrading an existing checkout](#upgrading-an-existing-checkout)
   to refresh one. For delegated setup, get explicit consent before replacing
   an installation or changing PATH or shell settings.
3. From a separate papers folder, run `pdfextractor doctor --json`. Check
   its exit status and `checks.executable`, `checks.path_executable` and
   `checks.local_extraction`. Read the executable and destination paths
   from the JSON to preserve Unicode in older terminals. Use the verified
   absolute executable path if PATH is missing the command or picks an
   older one.
4. In the setup preview, check `agent_setup.destination` for the intended
   `SKILL.md` and `agent_setup.status` for conflicts. After installation,
   report the file action (`installed` or `unchanged`) separately from
   discovery. Verify discovery by asking the fresh client to inspect a
   specific local PDF. Record discovery as unverified if you cannot start
   a fresh session.

[Claude Code skill locations](https://code.claude.com/docs/en/skills#where-skills-live) ·
[Codex skill locations](https://learn.chatgpt.com/docs/build-skills#where-codex-loads-local-skills)

<img src="images/codex-prompt.png" width="536" alt="Codex in the Papers folder with the $pdfextractor skill selected and the local extraction request ready to send.">

### Replacing a previous skill copy

Setup preserves any skill copy whose contents differ from the packaged skill,
including an unmodified copy from an earlier release. Review the existing copy
with the user and get explicit consent before moving it.
For a confirmed regular PDFExtractor copy, move the entire `pdfextractor`
directory containing the reported `SKILL.md` to a new, unused backup path
outside all client skill search paths, such as
`~/pdfextractor-backups/pdfextractor-before-upgrade`. Use a backup directory
outside discovery so the client loads only one copy. Preview again, then
retry the selected installation. For linked paths or unclear ownership,
review the reported conflict with the owner before taking action.

## Inspect PDFs locally

Start with a PDF you can open on disk. If you have a link, save the PDF
yourself first. PDFExtractor accepts file paths and does not sign in to
websites or download papers. Keep signed links and cookies out of commands
and agent chats.

```bash
pdfextractor inspect --help
pdfextractor inspect report.pdf article.pdf
pdfextractor inspect --pages 2-5 --non-interactive --json report.pdf
```

`inspect` reads embedded PDF text locally. It needs no API key or network access
and leaves your files untouched. By default it inspects the whole PDF. Use
`--pages 2` for one page or `--pages 2-5` for an inclusive range. Page numbers
refer to the physical pages in the PDF, starting at 1. A selection that exceeds
any readable PDF's page count rejects the whole batch.

Inspection reports the selected and total page counts and counts non-whitespace
characters in the embedded text. A page is **empty** at zero characters and
**sparse** at 1–49 (`empty_pages` and `sparse_pages`). Pages with 50 or more
characters that show signs of garbled OCR, rotated statistical tables, or broken
font mappings are flagged in `suspect_pages` and emit one collapsed-range
advisory warning recommending OCR (`suspect_pages` is disjoint from `empty_pages`
and `sparse_pages`, and is `[]` when no pages are flagged). These counts use the
embedded text before page markers or formatting. Extraction uses the same
coverage check to determine whether any usable text was found. Blank and
image-only pages can be inspected successfully. Sparse, empty, or suspect
results suggest reviewing those pages and running targeted `--pages` OCR
separately when you choose to authorize it.

Use `--non-interactive --json` for automation. Inspection JSON contains a
`results` array and a top-level `error` on rejected invocations. Progress and diagnostics
go to stderr. Exit 0 means success, exit 1 means at least one file failed, and
exit 2 means preflight rejected the invocation. Unreadable files are reported
individually and the remaining files continue.

## Extract embedded text

```bash
pdfextractor extract --help
pdfextractor extract report.pdf article.pdf
pdfextractor extract --pages 61-64 --format txt --output-dir ./samples report.pdf
pdfextractor extract --dry-run --non-interactive --json --overwrite report.pdf
```

Extraction runs locally with OCR disabled. It writes `report.md` beside the PDF
unless you use `--format txt` or choose an output directory with `--output-dir`.
It inserts physical page references such as `<!-- page: 61 -->` in both
formats. Use `--no-page-markers` to omit them. Explicit selections use names
such as `report.pages-61-64.txt.range` so ordinary Markdown and text globs
skip samples.

Preview paths, skips and replacements with `--dry-run`. Existing results are
skipped unless you pass `--overwrite`. A failed replacement preserves the
previous result. A selection with no usable embedded text fails and recommends
OCR. A mixed selection publishes available text and reports `sparse_pages`,
`empty_pages`, and `suspect_pages` alongside advisory warnings. Suspect-page
warnings are strictly advisory—extraction still publishes and exits `0` even
when every selected page is flagged—so you can review the output and run
targeted `--pages` OCR separately if you choose to authorize it. Conflicting
destinations or a selection outside any readable PDF reject the whole batch
before output writes.

Without `--overwrite`, publishing a new result requires a filesystem that
supports hard links. Use `--output-dir` to choose a folder on a compatible
filesystem. Native extraction leaves prior OCR `.partial` files in place.
A successful OCR retry removes its stale partials.

The default renderer uses PyMuPDF's layout analysis. For direct line-based
table detection, use `--table-strategy lines_strict` or `--table-strategy lines`.
The first ignores borderless rectangles, such as shaded cells. `lines_loose`
is an alias for `lines`. These strategies render detected tables as Markdown
tables or tab-separated text, with other text in page order.
`--no-tables` and `--ignore-graphics` keep embedded cell and figure text
and bypass structured table detection. `--strip-headers-footers` omits content
classified as a running header or footer in either format. Inspect samples
before applying that option to sparse or unusual layouts.

## Use the terminal menu

<img src="images/terminal-menu.png" width="536" alt="PDFExtractor terminal menu with Extract embedded text selected.">

Run `pdfextractor` without arguments in an interactive terminal. Choose **Extract embedded text**, then
**Select files in this directory**. Use the arrow keys and Enter to browse,
and Space to mark a PDF. Press Enter, then choose **Continue**. The selection
carries across directories. If `fzf` is installed, **Search files with fzf** lets you find and
select files in the current directory. The built-in file selector is always
available. Both browse one directory at a time.

Leave the page selection blank for the whole PDF or enter `N` or `N-M` for
one physical page or an inclusive range. Review the destinations, selected
pages, existing outputs and replacements before extraction or OCR. The OCR
preview also shows the provider, model and applicable parser fees. One
confirmation covers the displayed OCR batch. Ctrl+C cancels a prompt before
work begins.

For a first local save, keep Markdown, leave the output directory blank and
keep the default checkboxes. Verify the adjacent `.md` path in the preview,
then confirm extraction. Open the Markdown beside the PDF and look for
the embedded text and a marker such as `<!-- page: 1 -->`. Run the same
selection again to see the existing output skipped.

### First-run checklist

Use this checklist on Windows x64 and Apple Silicon macOS 14+. Keep provider
keys and live test gates unset. Use a disposable embedded-text PDF, such as a
local document printed to PDF, and a blank or image-only synthetic PDF.

1. Open the locked menu from the checkout. Install the standalone tool,
   reopen the terminal and check `pdfextractor doctor` in a different papers
   folder. On Windows, confirm the command with `Get-Command pdfextractor -All`.
2. Follow the menu walkthrough above with the default layout renderer.
   Doctor checks native text in temporary storage. The actual save also checks
   the layout runtime and publication in the intended working directory. On
   Windows, a real local save checks permissions and Controlled Folder Access
   that an access check can miss. If saving fails, choose a writable local
   folder on a filesystem that supports hard links and preview the new path.
3. Verify the adjacent text and page marker, then repeat and confirm a skip.
   Run `pdfextractor inspect "scan.pdf"` on the synthetic scan and check for
   sparse or empty pages. OCR needs separate approval for the selected batch.
   Leave it unrun during this checklist.
4. Record OS and architecture, results, any help needed and any untested
   steps. If trying agent setup, record skill copy and fresh-session discovery
   for each client separately.

Linux x86_64 standalone installation and local checks were exercised.
Locked dependency wheels were checked for Windows x64 and Apple Silicon macOS
14. Native installation, menu use and client discovery on those two platforms
remain unverified.

| Menu action | Non-interactive equivalent |
| --- | --- |
| Inspect PDFs | `pdfextractor inspect --non-interactive --json PDF...` |
| Extract embedded text | `pdfextractor extract --non-interactive --json PDF...` |
| Transcribe PDFs with OCR | `pdfextractor ocr --dry-run --non-interactive --json PDF...`, then repeat the authorized batch with `--yes` in place of `--dry-run` |
| Check or fix Markdown | `pdfextractor lint --non-interactive --json FILE...`, with `--fix` to repair in place |
| Choose a provider or model | `pdfextractor models --provider PROVIDER --search TERM`, then use `ocr --provider PROVIDER --model author/model` for one run |
| Remember an OCR model | `pdfextractor models --remember --provider PROVIDER --model author/model` |
| List providers | `pdfextractor providers --non-interactive --json` |
| Run diagnostics | `pdfextractor doctor --non-interactive --json` |

Use `--pages`, `--format`, `--output-dir`, `--overwrite`, `--keep-raw`,
`--no-clean` and `--no-page-markers` on the relevant commands to match the
menu choices. Use `--prompt-file` for a custom OCR prompt and `--pdf-engine`
for an explicit OpenRouter parser. A no-command invocation with piped input,
redirected output, `--json` or `--non-interactive` returns a usage error with
exit 2.

## Check and clean Markdown

```bash
pdfextractor lint --help
pdfextractor lint existing.md
pdfextractor lint --fix --dry-run --non-interactive --json existing.md
pdfextractor lint --fix existing.md
```

Extraction repairs encoding errors and normalizes line endings to LF. Markdown
also ends with a single newline (rumdl MD047). These fixes preserve the text,
including citations, numbers, line breaks within the document and typography.
Use `extract --no-clean` to bypass them, or `extract --keep-raw` to save the
text before cleanup alongside the regular result. Raw copies use a final `.raw`
suffix and stay outside ordinary ingestion globs. Dry runs list raw destinations
and replacements. If a raw destination exists without a complete result,
`--overwrite` is required before replacing it.

`lint` checks existing UTF-8 Markdown without editing it. `--fix` applies the
same allowed repairs in place, and `--dry-run` previews whether the file would
change. All modes ignore formatter configuration files. Style findings are
advisory and do not change the exit status. Input and tool failures exit 1.

### Preview or save a verified copy

Use `clean` on one local UTF-8 Markdown file. UTF-16 and UTF-32 signatures are
rejected, as are sustained alternating NUL bytes suggesting misdecoded UTF-16
and sustained fixed-period NUL patterns suggesting UTF-32. A file without a
signature or either NUL pattern is treated as UTF-8 if its bytes happen to be
valid UTF-8.

The transport pass removes one initial UTF-8 BOM and converts CRLF and lone
CR line endings to LF. The prose
passes correct reversible encoding damage one editable line span at a time,
compose Latin letters and their combining marks to NFC, and expand ﬁ, ﬂ, ﬀ,
ﬃ and ﬄ. They preserve other scripts, character width, intentional invisible
characters and markup, along with remaining whitespace, page markers and hard
breaks. Tables, headings, lists, quotations, code, math, HTML, citations,
footnotes, links, URLs and entities are protected. Ambiguous table
boundaries protect the entire affected page or unmarked region.
After transport normalization, protected bytes are preserved except for the
JSTOR padding described below. A verified copy preserves ordered numeric
expressions.

At the end of a marked page or an unmarked document, the exact three-line
JSTOR notice can lose its equal, nonempty runs of NUL padding around the
download address and UTC timestamp. The notice itself is preserved. The
audit reports coverage (eligible prose spans, protected blocks and protected
inline spans), counts and original locations for changes, encoding skips and
residual findings such as other NULs and possible word
splits. Reports omit source text and notice details. An edit that would
require another correction on a fresh run fails verification. Default cleaning
preserves split words and requires no network or PDF.

```bash
pdfextractor clean paper.md
pdfextractor clean paper.md --out paper.cleaned.md --dry-run --json --non-interactive
pdfextractor clean paper.md --out paper.cleaned.md
```

The first two commands preview without creating files or directories.
The last saves a separate copy to a fresh path after verification, even when
the content is unchanged. Saves require a writable local folder that supports
hard links for atomic publication without replacement. The report shows
content changes, verification and publication separately. Exit 0 means a
verified preview or completed save, exit 1 indicates cancellation or a file,
decoding, verification or publication failure, and exit 2 indicates rejected
arguments or an invalid destination. A cancellation reports `Cancelled.`
(with an empty `results` array in JSON). If interrupted just after the new
hard link is made, the writer can recognize the completed save. Publication
errors retain the audit with `status=failed`, `verified=true` and
`published=false`. The error identifies a competing writer or the OS error
category, with its symbolic error code when available.

If recovering mojibake would change a numeric expression such as a page range,
`clean` refuses the whole candidate with exit 1 and saves nothing. The error
includes `encoding: ordered numeric expressions changed`, the original line
number and the physical page when known. Fix or split the passage before
trying again.

Use `--repair --source paper.pdf` to check discretionary word splits against
embedded text on explicitly marked physical pages. A join requires at least
three intact instances of the spelling in eligible prose, counted without
regard to case, enclosing apostrophes or possessive endings. An intact
spelling with a hyphen at that split vetoes the join. The PDF must uniquely
match both fragments and the nearest intact word on each side after Latin
NFC and ligature normalization, including case, possessives and enclosing
apostrophes. Tokenization ignores non-connector punctuation on both sides.
The PDF may omit the discretionary split marker, but a visible hyphen at
the split vetoes repair. The line layout must also agree. A verified join
removes only the split marker and one space or soft line break. Keep the
original PDF and Markdown and choose a fresh destination separate from both.

```bash
pdfextractor clean paper.md --repair --source paper.pdf --out paper.cleaned.md --dry-run --json --non-interactive
pdfextractor clean paper.md --repair --source paper.pdf --out paper.cleaned.md --json --non-interactive
```

Check the planned destination, verification status, join count, PDF coverage
and findings before explicitly saving by removing `--dry-run`. After saving,
check the reported destination and publication status, and open the copy to
confirm the saved text and physical page markers. Report unresolved damage
with its reasons and original locations. PDF coverage and the plain-text
`Verified joins` line are reported only for verified repair runs, including
zero joins. Each JSON result object includes `verified_joins`, which is
meaningful only when repair ran and `verified` is true. With `--repair` but
no `--source`, each detected candidate with a known physical page receives a
`missing_source` finding. Candidates without usable page locations receive
`missing_markers` or `uncertain_page` findings. An unreadable supplied PDF
or duplicate or decreasing repair markers exit 1. Using `--source` by itself
or choosing an input alias as the destination exits 2, including during a
preview. Cleaning runs offline. Leave unresolved passages as they are.
This workflow never starts OCR.

Try this in a folder with fresh example paths.

```bash
printf '%s\n' 'A cafÃ©.' 'In code: `ﬁ`.' > example.md
pdfextractor clean example.md --out example.cleaned.md
```

The copy has `A café.` on its first line and preserves the inline code and
its ligature on the second.

## Store provider keys privately

Set `OPENROUTER_API_KEY` or `DEEPINFRA_API_KEY` in your environment or store
the key in a private user-level `.env` file beside `config.toml`. Find the
active directory in `checks.config_directory` from
`pdfextractor doctor --json`. It is `$XDG_CONFIG_HOME/pdfextractor` when
`XDG_CONFIG_HOME` is absolute, or `~/.config/pdfextractor` otherwise.

PDFExtractor checks the environment first, then the user-level `.env`. An
editable installation also checks the checkout’s `.env` if the key is still
missing. Keep keys out of chat, commands, saved preferences and Git.

## Check providers and choose a model

```bash
pdfextractor doctor --non-interactive --json
pdfextractor providers --non-interactive --json
pdfextractor models --search gemini
pdfextractor models --model google/gemini-3.1-flash-lite --non-interactive --json
pdfextractor models --provider deepinfra --search qwen --non-interactive --json
```

`providers` reports whether OpenRouter and DeepInfra keys are present.
`providers`, `doctor` and `setup` report connection status as `not_checked`.
They make no catalogue or provider requests.

`models` queries the selected provider's catalogue when its key is available.
This request includes the catalogue filter and the provider's bearer credential.
Choices come from declared input and output capabilities. A catalogue outage or missing key
shows labelled fallback choices. A manual ID remains available with selection
status `unverified`. A model absent from the live catalogue has status
`unlisted`. Verify its capabilities before authorizing OCR. A model listed
without the required capabilities exits 2 and returns compatible alternatives.

The default in the CLI, terminal menu and OCR notebook is OpenRouter with
Gemini 4 Hydrogen (`google/gemini-4-hydrogen`) and the `native` PDF engine.
After upgrading, Hydrogen replaces Gemini 3.1 Flash Lite as the built-in
OpenRouter model. Explicit options take precedence over
`PDFEXTRACTOR_PROVIDER`, `PDFEXTRACTOR_MODEL` and `PDFEXTRACTOR_PDF_ENGINE`.
Environment settings take precedence over saved preferences, which take
precedence over the built-in defaults.

To keep using Gemini 3.1 Flash Lite, select or enter its model ID in
**Choose and remember an OCR model** in the menu, or run this command.

```bash
pdfextractor models --remember --provider openrouter --model google/gemini-3.1-flash-lite --pdf-engine native
```

Add `--dry-run` to preview the preferences and destination before saving.

Select a different engine explicitly with `--pdf-engine`. Native PDF input
requires a model declaring file input and incurs model token charges.
`cloudflare-ai` has no separate parser fee. `mistral-ocr` costs $2 per 1,000
pages ($2.20 for US-pinned requests) in addition to model token charges.
[OpenRouter PDF input and pricing documentation](https://openrouter.ai/docs/guides/overview/multimodal/pdfs).

Select DeepInfra with `--provider deepinfra`. Its default model is
`Qwen/Qwen3-VL-235B-A22B-Instruct`. The live catalogue lists models that declare
vision and chat capabilities. DeepInfra sends each page as a rendered PNG and
charges model token rates. The JSON report uses `parser: null` and
`parser_choices: []` for this route. [DeepInfra vision and OCR documentation](https://docs.deepinfra.com/chat/vision).

You can also edit `config.toml` in the effective directory reported by
`pdfextractor doctor --json` (`checks.config_directory`). This is
`$XDG_CONFIG_HOME/pdfextractor` when `XDG_CONFIG_HOME` is absolute and
`~/.config/pdfextractor` otherwise.

```toml
provider = "openrouter"
model = "google/gemini-3.1-flash-lite"
pdf_engine = "native"
```

Use `--model author/model` for a one-run override. Saved and environment
models apply to their configured provider. A different provider uses its own
default unless you select a model for that provider.
`PDFEXTRACTOR_PDF_ENGINE`, the `pdf_engine` preference and `--pdf-engine`
apply to OpenRouter. Leave `--pdf-engine` out of DeepInfra commands.

## Transcribe PDFs with OCR

[Store your provider key privately](#store-provider-keys-privately) before running OCR.
Use `pdfextractor ocr --help` for the complete option list.

Omit `--pages` to transcribe each whole PDF, or select one physical page or an
inclusive range in every file. A selection outside any readable PDF rejects the
batch before uploads or writes. The preview shows files, pages, destinations,
skips, replacements, provider, model and any PDF engine and parser fees.
A dry run may query the model catalogue. Interactive OCR previews the
batch and asks for confirmation by default.
Declining sends no PDF pages and writes no files. For uploads, `--yes`
conveys prior approval and skips the prompt. The CLI does not enforce a
separate earlier dry run. Agents must run `--dry-run`, show the exact
files, pages, destinations, provider, model and applicable parser fees,
and ask for explicit batch approval before any upload. Repeat the preview
and approval for scope changes and additional paid retries.

For the configured route, use the first command to preview, then choose the
interactive run or the already approved non-interactive run.

```bash
pdfextractor ocr --pages 2-5 --dry-run --non-interactive --json report.pdf article.pdf
pdfextractor ocr --pages 2-5 report.pdf article.pdf
pdfextractor ocr --pages 2-5 --yes --non-interactive --json report.pdf article.pdf
```

To select DeepInfra explicitly, use the same provider in the preview and the
approved run.

```bash
pdfextractor ocr --provider deepinfra --pages 2-5 --dry-run --non-interactive --json report.pdf article.pdf
pdfextractor ocr --provider deepinfra --pages 2-5 --yes --non-interactive --json report.pdf article.pdf
```

The default prompt asks the provider to preserve wording, numbers, citations,
footnotes, headings and tables. Supply a UTF-8 replacement with
`--prompt-file PATH`. The default PDF engine is `native` for compatible models.
Choose a supported alternative explicitly with `--pdf-engine`. For an image-only
scan, choose an engine that can read images. `cloudflare-ai` extracts embedded
text. See [model selection and fees](#check-providers-and-choose-a-model).

OCR shares extraction destinations, physical page markers, conservative cleanup
and atomic publication. For publication without `--overwrite`, choose an output
folder on a filesystem that supports hard links. New output files are private
to the owner by default. Replacements preserve the existing file's access
mode. Use `--format txt`, `--output-dir`, `--no-page-markers`, `--no-clean` and
`--keep-raw` as needed. Existing results are skipped unless you
pass `--overwrite`. The CLI sends one selected page per request as a standalone
PDF to OpenRouter or as a PNG to DeepInfra, and reports sequential file and
page progress on stderr. Both providers must return a normal, usable
completion. An empty response is accepted only for an independently verified
blank page.

Each page is first requested with temperature 0 and at most 65,536 output
tokens, which include any hidden reasoning. The limit stops runaway replies and
sits well above the longest page seen in testing, about 20,000 tokens.
Temperature 0 does not guarantee identical transcriptions. If the provider
answers with HTTP 400, 404 or 422, the page is requested again without either
setting, and only the model's own limit applies. The SDK can retry either
request after a temporary failure, so the limit does not cap the cost of a page.

### Read the OCR report

After OCR, the CLI, terminal menu and notebook report each PDF and the batch.
Completed, partial, failed and skipped document counts include every input.
Page totals exclude skips. For each readable selection, the report counts
transcribed pages with accepted text, independently verified blank pages,
failed pages that started processing and unattempted pages that never started.
Unreadable PDFs count as failed documents with unavailable page counts. A batch
with unreadable PDFs labels its page totals as a known subtotal. In JSON, each
result has `page_counts`, which is `null` when counts are unavailable or the
PDF was skipped. The `batch` object contains `document_counts`, `page_count`,
`page_counts` and `page_counts_complete`. The last field is false when some
non-skipped page counts are unavailable. The per-document `failed_ranges`
merges failed and unattempted physical pages. The `failures` list contains
one entry per failed physical page with its `page`, `category` and safe
`description`. When available and safe to share, an entry also includes
`http_status`, `finish_reason`, `request_id` or `generation_id`. The
text report groups matching categories and descriptions into physical page
ranges and lists available provider metadata under the matching physical page. The `unattempted_ranges` list records pages that never started and
why processing stopped.

| Failure category | Meaning |
| --- | --- |
| `empty_response` | The provider returned no usable text and the independent blank check could not verify a blank page. |
| `incomplete_response` | The reply reached the output limit of the request or the model. |
| `refusal` | The provider filtered the response or returned an explicit refusal. |
| `authentication` | HTTP 401 rejected the credential and stopped further page processing. |
| `rate_limit` | The request still returned HTTP 429 after SDK retries. |
| `provider_error` | Another HTTP failure, a timeout, a connection failure or an invalid completion. |
| `local_error` | PDFExtractor could not prepare or check the page locally. |
| `cancellation` | The user interrupted processing after the page started. |

Document and batch text counts measure accepted text before cleanup and page
markers. `character_count` counts non-whitespace characters. `word_count`
counts whitespace-separated units with at least one Unicode letter or number.
Headers, footers and table numbers count. Standalone formatting symbols add
characters but no words.

`elapsed_seconds` uses a monotonic clock from the start of the first attempted
page through publication or recovery. It excludes browsing, credentials,
approval, catalogue discovery and upload preparation before page processing.
Batch elapsed time sums the document intervals. `seconds_per_attempted_page`
divides elapsed seconds by transcribed, verified blank and failed pages
combined. The batch rate uses batch totals. With no attempted pages, the rate
is unavailable (`null` in JSON). An all-skipped batch reports zero elapsed
seconds and an unavailable rate.

An incomplete replacement preserves the previous complete file. Accepted text
from an unfinished run goes to a file such as `report.md.partial`, outside
`*.md` and `*.txt` matches. With `--keep-raw`, the optional raw copy also ends
in `.partial`. A partial result consisting solely of verified blanks has no
saved artifact. Check `saved_destination` for the completed output and
`partial_destination` for any partial or recovery output. The `destination`
field records the planned path.

Successful publication removes stale partials at the planned destination. If
publication fails, PDFExtractor tries to save available text in a private
recovery folder and reports the recovery path when successful. A failed save
can have an empty `failed_ranges` when all selected pages were accepted. If
both publication and recovery fail, or a user cancels or the provider rejects
the shared credential, further uploads stop and queued selections are reported
as unattempted. Other document failures allow independent PDFs to continue.

### Interpret token and cost coverage

The OCR report shows submitted physical pages, input, output and total tokens,
and reported cost for each PDF and the batch. A page counts once after
submission, including when the SDK retries it or the transcription is rejected.
Each field has its own coverage, measured as pages reporting that field over
pages submitted. A response reporting only total tokens contributes only to
total-token coverage. A reported zero counts as covered. A field with no
reported values is unavailable, and a known sum with incomplete coverage is
a subtotal.

OpenRouter cost is a provider-reported charge. DeepInfra estimated cost is an
estimate when returned. The totals use only the returned cost field, including
charges for rejected transcriptions and for earlier attempts. A submitted
attempt with unknown billing makes spend uncertain even when a later reply
brings cost coverage to 100%. An HTTP status alone does not establish that an
attempt was free. With uncertain spend, any known cost is a subtotal. The
report shows cost per submitted page only when there is at least one submitted
page, all submitted pages report cost, and no attempt leaves spend uncertain.

In JSON, the document and batch `usage` objects show `submitted_pages`,
`uncertain_spend` and each field's `value`, `reported_pages` and `subtotal`.
The `usage.cost.kind` field gives `charge` for OpenRouter and `estimate` for
DeepInfra. Cost values use decimal strings. Missing or unusable values are
`null`. `cost_per_submitted_page` preserves exact terminating values and uses
at least 28 significant digits for repeating values. `page_usage` lists each
submitted physical page's usage and `uncertain_spend`. Submitted failures
include their available usage in `failures`.

Check the exit code and `results` before ingestion. Exit 0 means every file
completed or was skipped. Exit 1 indicates a partial or failed file, even if
later files completed, or a failed report save. Exit 2 indicates a preflight
or approval rejection.

### Save an OCR report

Add `--save-report PATH` to the preview and execution commands to save one
structured report of the batch. The terminal menu and OCR notebook offer the
same option. Choose a fresh path ending in lowercase `.json`. The report uses
the same data as `--json` and never replaces an existing entry. Preview and
decline leave the path untouched. Run an all-skipped batch to save its report
without a credential or upload approval. In the notebook, select **Save skipped
report** after previewing the skipped files. If a batch includes unreadable
files and has no pages to upload, **Save report** records those failures locally.

If the report cannot be saved after OCR, the existing completed and partial
transcriptions remain available, and `--json` includes a separate `report_error`.
Keep those transcriptions and, if you captured JSON stdout, save it to a fresh
JSON path. Recovering the report from stdout requires no further OCR.

### Interpret results and recover missing pages

Summarize actual saved paths, per-document and batch completeness, missing
physical ranges and their causes, usage and cost coverage, unknowns, and next
steps. Keep partials, range samples, raw copies and JSON reports outside
ordinary whole-document ingestion. When a save fails, check any recovery path
before considering another OCR run. A whole-selection retry can resubmit and
charge for pages already transcribed. OCR of a narrower range saves a separate
range output. Preview the new scope and get fresh approval before any upload.

Review transcription fidelity only when requested. Compare representative
original scans with the corresponding text locally for prose, numbers, table
structure, omissions, duplication and bleed-through. Record the sampled
physical pages, sample size, discrepancies, limitations and any separate
recovery work. Page completeness alone cannot establish accuracy.
[Shared Claude Code and Codex workflow](../src/pdfextractor/skill/SKILL.md).

### Live provider smoke tests

The regular tests simulate both providers offline, even if keys are configured.
The ordinary suite skips both live provider checks with their gates unset.
Each live smoke test uploads one page from a synthetic PDF and may incur charges.
To consent to an OpenRouter test upload, set `OPENROUTER_API_KEY` in the
environment and run the OpenRouter test.

```bash
PDFEXTRACTOR_LIVE_OPENROUTER=1 uv run --locked python -m unittest discover -s tests -p test_ocr.py -k LiveOpenRouterTests -v
```

To consent to a DeepInfra test upload, set `DEEPINFRA_API_KEY` in the environment
and run the DeepInfra test.

```bash
PDFEXTRACTOR_LIVE_DEEPINFRA=1 uv run --locked python -m unittest discover -s tests -p test_ocr.py -k LiveDeepInfraTests -v
```

## Notebook tools

Start from the checkout. Use `uv sync --extra notebooks` and
`uv run --extra notebooks jupyter notebook notebooks/` to browse both notebooks.

### PDF OCR ([pdf_ocr.ipynb](../notebooks/pdf_ocr.ipynb))

From the checkout, install the optional dependencies and start Jupyter.

```bash
uv sync --extra notebooks
uv run --extra notebooks jupyter notebook notebooks/pdf_ocr.ipynb
```

Run all cells and upload one or more PDFs. Leave **Pages** blank for whole
documents, or enter one physical page or an inclusive range in each file.
Choose OpenRouter or DeepInfra and use **List compatible models** to retrieve
catalogue choices for that route. You can enter a model ID directly.
The built-in route is OpenRouter Gemini 4 Hydrogen
(`google/gemini-4-hydrogen`) with the `native` PDF engine. Notebook choices
override environment settings, saved preferences and built-in defaults, in
that order.
[Provider preferences and parser fees](#check-providers-and-choose-a-model)

Follow the [private key storage instructions](#store-provider-keys-privately). The notebook shows whether
a key is configured and keeps its value on the server. You can also type an
optional masked key for the current browser session. The field clears when
you finish or decline the run.

Use **Preview** to check the exact uploads, page scope, provider, model, prompt,
fees, destinations and replacements. Preview and decline make no provider
requests and write no document outputs. **Approve and transcribe** uses the
shown options once. Choose **Preview** again after making changes.

Both notebooks save uploads under their original names in `pdfextractor_output`
under the notebook working directory by default. An empty or whitespace-only
**Output folder** selects that default. On filesystems that support a directory
named with a single space, enter `./ ` to select it explicitly.
Native extraction and OCR use the same output names and skip
an existing result unless **Replace existing output** is selected. Both use
the same physical page markers, conservative cleanup and optional `.raw`
copies as their CLI counterparts.

During OCR the notebook shows sequential file and page progress. **Cancel OCR**
lets an in-flight request finish and stops the remaining batch. A partial
contains transcribed pages of an unfinished PDF and ends in `.partial`.
Missing pages are reported separately and earlier complete files are
preserved. Enter an optional fresh `.json` path before preview to keep the
finished batch report. Start with a [small OCR pilot](#run-a-small-ocr-pilot)
if you need to assess transcription fidelity.

### Local PDF extraction ([pdf_to_markdown.ipynb](../notebooks/pdf_to_markdown.ipynb))

From a fresh checkout, install the optional dependencies and launch Jupyter.

```bash
uv sync --extra notebooks
uv run --extra notebooks jupyter notebook notebooks/pdf_to_markdown.ipynb
```

Run all cells and upload a PDF. Choose Markdown or plain text and leave **Pages**
blank for the whole document, or enter a physical page number or inclusive range.
Use **Preview** to see the resolved destination and selected pages before writing.
Uploads are saved as the original filename stem in `pdfextractor_output` under the
notebook working directory unless you enter another folder. Existing results are
skipped unless you select **Replace existing output**.

The notebook uses the same offline processing as `pdfextractor extract`. Physical
page markers and conservative cleanup are on by default. You can disable either,
keep a `.raw` copy, and adjust table extraction, table strategy, graphics and
running header and footer handling. Mixed PDFs show page-level warnings. If the
selection has no usable embedded text, choose another range or use explicit OCR.

For unusual digital layouts, first try the default renderer. Disable table
extraction to keep cell text when a detected table looks wrong. Enable running
header and footer stripping only if you want to exclude those regions. Use the
[Markdown cleanup commands](#check-and-clean-markdown) to check existing output.

### Run a small OCR pilot

Use a PDF you can share with the chosen provider, starting with one small
physical page range. Include pages representative of the problems you need
to check, such as bleed-through, tables, blank cells or negative numbers. Pick
an output folder and, if needed, a fresh report path. Preview the exact
selection, destinations and route, and approve that batch before transcribing.

Compare the original scans with the matching transcription locally. Record
the sampled physical pages, discrepancies and limits of the comparison.
Review [reported usage and cost coverage](#interpret-token-and-cost-coverage)
and [recover any missing pages](#interpret-results-and-recover-missing-pages)
separately. Get fresh approval before further uploads. You can skip the pilot
and verify the offline workflow with synthetic inputs.

## Licensing status

The [GNU Affero General Public License, version 3 only](../LICENSE)
(`AGPL-3.0-only`) covers all original material in the PDFExtractor public
release, including code, tests, notebooks, the agent skill, documentation and
demonstrations. Third-party material and dependencies retain their own terms.
See [Artifex licensing](https://artifex.com/licensing/) for PyMuPDF.

Commercial use is permitted. When sharing copies, retain the required notices
and include the licence. Follow sections 4–6 for redistribution and source
requirements. If you modify PDFExtractor and users interact with your version
remotely over a network, section 13 requires you to prominently offer those
users access to the corresponding source at no charge.

PDFExtractor comes without warranty to the extent permitted by law.
See the [full terms](../LICENSE) for details.
