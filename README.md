# PDFExtractor

Inspect local PDFs and extract embedded text to Markdown or plain text from the CLI or a Codex or Claude Code agent. Installed PDFExtractor inspects and extracts files offline, without a website login or API key, and offers explicit, separately approved OCR for scanned pages.
The standalone [`clean` command](docs/usage.md#preview-or-save-a-verified-copy)
processes existing Markdown offline, with optional PDF-backed word repair
and verified copies at fresh paths.

[Install](#install) · [CLI Quickstart](#cli-quickstart) · [Agent Quickstart](#agent-quickstart)

Simulated CLI workflow using the synthetic `paper.pdf`.

![Terminal animation showing inspection of paper.pdf, extraction to paper.md, and the saved text with physical page markers.](docs/images/quickstart/workflow.gif)

## Install

You need Git and [uv](https://docs.astral.sh/uv/getting-started/installation/). uv can supply Python 3.12. On Windows x64 use PowerShell. The locked macOS install requires Apple Silicon and macOS 14 or later. On macOS and Linux use a terminal.

From a folder where you keep source checkouts, clone the repository and try the locked install:

```sh
git clone https://github.com/nathanlane/pdfextractor.git
cd pdfextractor
uv run --locked --python 3.12 pdfextractor doctor
```

For a first standalone install, run this from the checkout:

```sh
uv tool install --python 3.12 .
```

From your papers folder run `pdfextractor doctor`. A passing check confirms native extraction on a disposable sample. It checks key presence locally without connecting to providers or authorizing OCR. Setup, agent clients and provider discovery can use the network.

For an existing install, a missing command or a Windows runtime error, see [upgrade and repair](docs/usage.md#repair-and-upgrade). Keep any OCR keys in [private credential storage](docs/usage.md#store-provider-keys-privately).

Continue to the [CLI Quickstart](#cli-quickstart) or [Agent Quickstart](#agent-quickstart).

## CLI Quickstart

[Install PDFExtractor](#install), then open a terminal in your papers folder. Use the [synthetic two-page `paper.pdf`](docs/usage.md#make-a-synthetic-sample) or replace `"paper.pdf"` with the quoted path to a digital PDF you have saved locally.

```sh
pdfextractor inspect "paper.pdf"
pdfextractor extract "paper.pdf"
```

Open the reported `paper.md` beside `paper.pdf` in a text editor or Markdown source view. Check that it contains the expected text and a physical page marker such as `<!-- page: 1 -->`. A rendered Markdown view can hide the marker.

Simulated CLI output for the synthetic sample.

![Terminal showing two pages of embedded text, a completed extraction to paper.md, and the saved text under each physical page marker.](docs/images/quickstart/cli.png)

To try only physical page 2, run `pdfextractor extract --pages 2 "paper.pdf"`. It writes `paper.pages-2-2.md.range` with `<!-- page: 2 -->`. Repeating either command skips existing output. Add `--overwrite` when you intend to replace it.

Run `pdfextractor` with no arguments in an interactive terminal to open the keyboard menu. If inspection finds sparse or empty text, check the source pages and follow the [explicit OCR procedure](docs/usage.md#transcribe-pdfs-with-ocr).

<a id="use-pdfextractor-in-claude-code-or-codex"></a>

## Agent Quickstart

[Install PDFExtractor](#install). From your papers folder, preview the skill installation for your client and check the destination before running the second command.

For Codex:

```sh
pdfextractor setup --agent codex --dry-run --json
pdfextractor setup --agent codex --json
```

For Claude Code:

```sh
pdfextractor setup --agent claude --dry-run --json
pdfextractor setup --agent claude --json
```

Codex installs under `~/.agents/skills/pdfextractor`. Claude Code installs under `~/.claude/skills/pdfextractor` or under `skills/pdfextractor` in `CLAUDE_CONFIG_DIR`. For a conflict, follow the [skill replacement procedure](docs/usage.md#replacing-a-previous-skill-copy).

To delegate setup, copy this prompt:

> Set up PDFExtractor for this agent from https://github.com/nathanlane/pdfextractor. Follow the README’s Agent Quickstart and check local extraction from my papers folder. Report the installed skill location and whether you verified discovery in a fresh session.

Start a fresh client session in your papers folder. Select `$pdfextractor` in Codex or invoke `/pdfextractor` in Claude Code. Use the [same synthetic `paper.pdf`](docs/usage.md#make-a-synthetic-sample) or substitute the path to your own digital PDF:

> Inspect paper.pdf and convert it to Markdown locally. Keep physical page markers and skip existing output. Open the saved file, check the text and page marker, and report its path.

The agent previews local extraction, runs it and checks the saved result. Open the reported `paper.md` in a text editor or source view to see the text and marker yourself. Asking for only physical page 2 gives `paper.pages-2-2.md.range` with `<!-- page: 2 -->`. Request overwrite explicitly if you want to replace an earlier result.

Simulated agent exchange using the PDFExtractor skill.

![The user requests local extraction. The agent previews both pages, saves and opens paper.md, and confirms the extracted text and page marker.](docs/images/quickstart/agent.png)

Local inspection and extraction upload nothing. For sparse or empty pages, follow the [explicit OCR procedure](docs/usage.md#transcribe-pdfs-with-ocr). Before any upload, the agent runs `ocr --dry-run`, shows the files, pages, destinations, provider, model and applicable parser fees, and asks for explicit approval of that batch. Scope changes require a fresh preview and approval.

## How it works

```mermaid
flowchart TD
    Agent[Agent skill] --> CLI[CLI commands]
    Menu[Terminal menu] -->|Extract / OCR| CLI
    CLI --> Convert[Local extraction or explicit OCR]
    Notebooks[Notebooks] --> Convert
    Convert -->|Cleanup by default| Publish[Atomic publication]
    CLI -->|Markdown, optional source PDF| Clean[Standalone cleaning]
    Clean --> Preview[Verified preview]
    Clean -->|Save verified Markdown copy| Publish
    Publish --> File[Markdown or plain text]
```

Local extraction reads embedded text. OCR uses a provider after batch approval. Standalone cleaning is available from the CLI and agent skill. See the [architecture decision](docs/adr/0001-agent-first-pdf-extraction.md).

## Guides and help

- [Usage guide](docs/usage.md) for command options, outputs and recovery.
- [Markdown cleanup](docs/usage.md#check-and-clean-markdown) and the [keyboard menu](docs/usage.md#use-the-terminal-menu).
- [Optional Jupyter notebooks](docs/usage.md#notebook-tools) for local extraction and approved OCR.
- [Troubleshooting and upgrades](docs/usage.md#repair-and-upgrade).

## Licence

© 2025–2026 Nathan Lane. PDFExtractor is licensed under the [GNU Affero General Public License, version 3 only](LICENSE) (`AGPL-3.0-only`). See [licence scope and reuse](docs/usage.md#licensing-status).
