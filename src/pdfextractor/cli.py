"""Installed PDFExtractor command line interface."""

from collections.abc import Callable
from contextlib import contextmanager, redirect_stdout
from dataclasses import asdict, dataclass
from functools import partial
from io import TextIOWrapper
import json
from pathlib import Path
import sys
from typing import Annotated

import pymupdf
import typer
from typer._click.exceptions import UsageError

from pdfextractor.agent_skill import Agent, SkillConflict, set_up_skill, skill_location
from pdfextractor.cleanup import clean_text, markdown_warnings
from pdfextractor.diagnostics import installation_checks, verify_local_extraction
from pdfextractor.extract import TableStrategy, extract_document
from pdfextractor.ocr import (
    build_ocr_report, describe_ocr_route, format_ocr_report, ocr_client, ocr_documents,
    read_prompt, save_ocr_report, transcribe_ocr_page,
)
from pdfextractor.outputs import (
    OutputFormat, plan_outputs, plan_report_destination, preview_outputs, publish_output,
)
from pdfextractor.paths import user_path
from pdfextractor.pdf import (
    PDF_READ_ERRORS, PageSelection, format_page_ranges, inspect_pdf, preflight_pdfs,
)
from pdfextractor.postprocess import CleanReport, clean_markdown
from pdfextractor.providers import discover_models
from pdfextractor.settings import (
    PROVIDERS, Settings, SettingsError, config_directory, read_credentials, resolve_settings,
    save_preferences,
)


app = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False)


@dataclass(frozen=True)
class MenuOptions:
    choose_ocr_settings: Callable[[], Settings] | None = None


@app.callback()
def commands() -> None:
    """Work with research PDFs."""


@app.command()
def inspect(
    pdfs: Annotated[list[str], typer.Argument(help="PDF files to inspect.")],
    pages: Annotated[
        str | None, typer.Option(help="One-based page N or inclusive range N-M.")
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON results.")] = False,
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Run without prompting.")
    ] = False,
) -> None:
    """Check embedded text coverage in local PDFs."""
    try:
        selection = PageSelection.parse(pages)
        inputs = preflight_pdfs([user_path(pdf) for pdf in pdfs], selection)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error

    results = []
    for pdf in inputs:
        typer.echo(f"Inspecting {pdf.path}", err=True)
        error = pdf.error
        if error is None:
            try:
                results.append(inspect_pdf(pdf.path, selection))
                continue
            except (*PDF_READ_ERRORS, ValueError) as exception:
                error = str(exception)
        typer.echo(f"{pdf.path}: {error}", err=True)
        results.append({"input": str(pdf.path), "status": "failed", "error": error})
    if json_output:
        typer.echo(json.dumps({"results": results}))
    else:
        for result in results:
            if result["status"] == "failed":
                continue
            typer.echo(
                f"{result['input']}: {result['page_count']} pages, "
                f"{result['character_count']} characters"
            )
            for warning in result["warnings"]:
                typer.echo(f"{result['input']}: {warning}", err=True)
    if any(result["status"] == "failed" for result in results):
        raise typer.Exit(1)


@app.command()
def extract(
    ctx: typer.Context,
    pdfs: Annotated[list[str], typer.Argument(help="PDF files to extract.")],
    pages: Annotated[
        str | None, typer.Option(help="One-based page N or inclusive range N-M.")
    ] = None,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", help="Output format.")
    ] = OutputFormat.MARKDOWN,
    output_dir: Annotated[
        str | None, typer.Option(help="Write files to this directory.")
    ] = None,
    no_tables: Annotated[
        bool, typer.Option(help="Extract table cells as ordinary text.")
    ] = False,
    table_strategy: Annotated[
        TableStrategy | None, typer.Option(help="Use a line-based table detection strategy.")
    ] = None,
    ignore_graphics: Annotated[
        bool, typer.Option(help="Skip vector graphics, including line-based table detection.")
    ] = False,
    strip_headers_footers: Annotated[
        bool, typer.Option(help="Remove detected running headers and footers.")
    ] = False,
    no_page_markers: Annotated[
        bool, typer.Option(help="Omit physical PDF page markers.")
    ] = False,
    no_clean: Annotated[bool, typer.Option(help="Keep extracted text without cleanup.")] = False,
    keep_raw: Annotated[bool, typer.Option(help="Also write a copy with a final .raw suffix.")] = False,
    overwrite: Annotated[
        bool, typer.Option(help="Replace existing output files.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option(help="Preview destinations without writing files.")
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON results.")] = False,
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Run without prompting.")
    ] = False,
) -> None:
    """Extract embedded text locally with automatic OCR disabled."""
    try:
        selection = PageSelection.parse(pages)
        paths = [user_path(pdf) for pdf in pdfs]
        directory = user_path(output_dir) if output_dir is not None else None
        inputs = preflight_pdfs(paths, selection)
        plans = plan_outputs(
            inputs, selection, output_dir=directory, output_format=output_format,
            overwrite=overwrite, keep_raw=keep_raw,
        )
    except (OSError, RuntimeError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error

    if ctx.obj and not dry_run:
        previews = preview_outputs(plans)
        for result in previews:
            _echo_destination(result, err=False)
        if any(result["status"] == "planned" for result in previews) and not _menu_confirm(
            "Write these extractions?"
        ):
            return

    results = []
    with _progress_display(ctx, "Extracting PDFs") as progress:
        for plan in plans:
            if plan.pdf.error is None and not plan.skipped and not dry_run:
                progress(f"Extracting {plan.pdf.path}")
            with redirect_stdout(sys.stderr):
                result, _ = extract_document(
                    plan, selection, output_format=output_format, table_extraction=not no_tables,
                    table_strategy=table_strategy, ignore_graphics=ignore_graphics,
                    strip_headers_footers=strip_headers_footers, page_markers=not no_page_markers,
                    no_clean=no_clean, overwrite=overwrite, dry_run=dry_run,
                )
            results.append(result)
            if result["status"] == "failed":
                _echo_failure(result)
            for warning in result.get("warnings", ()):
                typer.echo(f"{plan.pdf.path}: {warning}", err=True)

    if json_output:
        typer.echo(json.dumps({"results": results}))
    else:
        for result in results:
            if result["status"] == "failed":
                continue
            _echo_destination(result, err=False)
    if any(result["status"] == "failed" for result in results):
        raise typer.Exit(1)


@app.command()
def lint(
    files: Annotated[list[str], typer.Argument(help="Markdown files to check.")],
    fix: Annotated[
        bool, typer.Option(help="Repair encoding, line endings and the Markdown final newline.")
    ] = False,
    dry_run: Annotated[bool, typer.Option(help="Preview fixes without writing files.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON results.")] = False,
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Run without prompting.")
    ] = False,
) -> None:
    """Check existing Markdown and report advisory style warnings."""
    try:
        paths = [user_path(file) for file in files]
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error

    apply_repairs = fix or dry_run
    results = []
    for path in paths:
        result = {"input": str(path)}
        results.append(result)
        try:
            original = path.read_bytes().decode("utf-8")
            text = clean_text(original, markdown=True) if apply_repairs else original
            changed = text != original
            warnings = markdown_warnings(text, path)
            if changed and not dry_run:
                publish_output(
                    path.resolve(), text, remedy="Make the file and its folder writable and try again.",
                )
        except (OSError, RuntimeError, UnicodeError) as error:
            result.update(status="failed", error=str(error))
            typer.echo(f"{path}: {error}", err=True)
            continue
        result.update(status="planned" if dry_run else "completed", warnings=warnings)
        if apply_repairs:
            result.update(destination=str(path), changed=changed)
        for warning in warnings:
            typer.echo(
                f"{path}:{warning['line']}:{warning['column']}: "
                f"{warning['rule']} {warning['message']}", err=True,
            )
        if not json_output:
            if dry_run:
                action = "would fix" if changed else "would leave unchanged"
            else:
                action = "fixed" if changed else "checked"
            typer.echo(f"{path}: {action}, {len(warnings)} warnings")
    if json_output:
        typer.echo(json.dumps({"results": results}))
    if any(result["status"] == "failed" for result in results):
        raise typer.Exit(1)


@app.command()
def clean(
    file: Annotated[str, typer.Argument(help="One existing local UTF-8 Markdown file.")],
    out: Annotated[str | None, typer.Option(help="Save a verified copy to a fresh path.")] = None,
    dry_run: Annotated[bool, typer.Option(help="Preview and validate any intended destination.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON results.")] = False,
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Run without prompting.")
    ] = False,
    repair: Annotated[bool, typer.Option(help="Check word splits for source-backed repair.")] = False,
    source: Annotated[str | None, typer.Option(help="Local source PDF for --repair.")] = None,
) -> None:
    """Preview Markdown normalization and optional repair or save a verified copy."""
    try:
        report = clean_markdown(
            user_path(file), repair=repair, source=user_path(source) if source is not None else None,
            out=user_path(out) if out is not None else None, dry_run=dry_run,
        )
    except ValueError as error:
        typer.echo(str(error), err=True)
        if json_output:
            typer.echo(json.dumps({"results": [], "error": str(error)}))
        raise typer.Exit(2) from error

    if json_output:
        typer.echo(json.dumps({"results": [asdict(report)]}))
    else:
        _echo_clean_report(report, repair=repair)
    if report.error is not None:
        typer.echo(report.error, err=True)
        raise typer.Exit(1)


def _echo_clean_report(report: CleanReport, *, repair: bool) -> None:
    changed = "unknown" if report.changed is None else str(report.changed).lower()
    typer.echo(
        f"{report.input}: {report.status}, changed={changed}, "
        f"verified={str(report.verified).lower()}, published={str(report.published).lower()}",
    )
    if report.destination is not None:
        typer.echo(f"Destination: {report.destination}")
    if report.verified:
        if repair:
            typer.echo(f"Verified joins: {report.verified_joins}")
        typer.echo("Coverage: " + ", ".join(f"{rule}={count}" for rule, count in report.coverage.items()))
        if not report.coverage["pages_examined"]:
            typer.echo("No page markers. Locations use original lines.")
        if report.counts:
            typer.echo("Counts: " + ", ".join(f"{rule}={count}" for rule, count in report.counts.items()))
    for finding in report.findings:
        location = f"line {finding['line']}"
        if "page" in finding:
            location = f"page {finding['page']}, {location}"
        typer.echo(
            f"{location} ({finding['area']}, {finding['count']}): {finding['reason']}",
        )


@app.command()
def ocr(
    ctx: typer.Context,
    pdfs: Annotated[list[str], typer.Argument(help="PDF files to transcribe.")],
    pages: Annotated[
        str | None, typer.Option(help="One-based physical page N or inclusive range N-M.")
    ] = None,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", help="Output format.")
    ] = OutputFormat.MARKDOWN,
    output_dir: Annotated[
        str | None, typer.Option(help="Write to this directory.")
    ] = None,
    save_report: Annotated[
        str | None, typer.Option(help="Save the OCR result to a fresh .json file.")
    ] = None,
    provider: Annotated[str | None, typer.Option(help="OCR provider.")] = None,
    model: Annotated[str | None, typer.Option(help="Use a specific author/model ID.")] = None,
    pdf_engine: Annotated[
        str | None, typer.Option(help="OpenRouter PDF engine: native, mistral-ocr or cloudflare-ai.")
    ] = None,
    prompt_file: Annotated[
        str | None, typer.Option(help="Replace the transcription prompt with this UTF-8 file.")
    ] = None,
    no_clean: Annotated[
        bool, typer.Option(help="Preserve transcription without cleanup.")
    ] = False,
    keep_raw: Annotated[
        bool, typer.Option(help="Also save the transcription before cleanup.")
    ] = False,
    no_page_markers: Annotated[
        bool, typer.Option(help="Omit physical PDF page markers.")
    ] = False,
    overwrite: Annotated[
        bool, typer.Option(help="Replace existing output files.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option(help="Preview OCR without writing files or uploading pages.")
    ] = False,
    yes: Annotated[
        bool, typer.Option(help="Use the approval already given for this OCR request.")
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON results.")] = False,
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Run without prompting.")
    ] = False,
) -> None:
    """Transcribe PDFs sequentially using OpenRouter or DeepInfra."""
    settings = resolve_settings(provider=provider, model=model, pdf_engine=pdf_engine)
    try:
        selection = PageSelection.parse(pages)
        paths = [user_path(pdf) for pdf in pdfs]
        directory = user_path(output_dir) if output_dir is not None else None
        prompt_path = user_path(prompt_file) if prompt_file is not None else None
        inputs = preflight_pdfs(paths, selection)
        plans = plan_outputs(
            inputs, selection, output_dir=directory, output_format=output_format,
            overwrite=overwrite, keep_raw=keep_raw, include_partials=True,
        )
        report_path = plan_report_destination(save_report, plans)
        prompt = read_prompt(prompt_path, markdown=output_format == OutputFormat.MARKDOWN)
    except (OSError, RuntimeError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error

    results = preview_outputs(plans)
    planned = any(result["status"] == "planned" for result in results)
    executable = planned and not dry_run
    if executable and isinstance(ctx.obj, MenuOptions) and ctx.obj.choose_ocr_settings is not None:
        try:
            settings = ctx.obj.choose_ocr_settings()
        except (EOFError, KeyboardInterrupt):
            return

    provider_details = PROVIDERS[settings.provider]
    label = provider_details["label"]
    report = {
        "provider": settings.provider,
        "model": settings.model,
        "parser": settings.parser(),
        "results": results,
    }
    if dry_run and prompt_path is not None:
        report["prompt_file"] = str(prompt_path)
    if report_path is not None:
        report["report_destination"] = str(report_path)

    interactive = not json_output and not non_interactive and (
        ctx.obj or all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))
    )
    if executable and not yes and not interactive:
        raise typer.BadParameter("OCR needs approval. Pass --yes for an authorized upload.")

    api_key = read_credentials()[settings.provider] if planned else ""
    if executable and not api_key:
        report["error"] = f"Set {provider_details['key_variable']} for OCR."
    if planned and "error" not in report:
        report.update(discover_models(settings, api_key))
        if report["catalogue"] == "authentication_failed":
            report["error"] = f"{label} rejected the API credential."
    if not dry_run or not json_output:
        _echo_ocr_preview(report, prompt_path=prompt_path, err=not dry_run and not ctx.obj)
        if warning := report.get("warning"):
            typer.echo(warning, err=True)

    if executable and "error" not in report and not yes:
        try:
            message = f"Approve this {label} upload?"
            approved = _menu_confirm(message) if ctx.obj else typer.confirm(message, err=True)
        except typer.Abort:
            approved = False
        if not approved:
            report["error"] = "OCR approval declined. No page was uploaded."

    if executable and "error" not in report:
        with ocr_client(settings.provider, api_key) as client:
            transcribe_page = partial(
                transcribe_ocr_page, client, settings=settings, prompt=prompt,
            )
            with _progress_display(ctx, "Transcribing PDFs") as progress:
                report["results"] = ocr_documents(
                    plans, transcribe_page, output_format=output_format,
                    page_markers=not no_page_markers, no_clean=no_clean, overwrite=overwrite,
                    progress=progress,
                )

    if not dry_run and "error" not in report:
        report.update(build_ocr_report(settings, report["results"]))
        if report_path is not None:
            save_ocr_report(report, report_path)
        if not json_output:
            typer.echo(format_ocr_report(report))
    if json_output:
        typer.echo(json.dumps(report))
    if "error" in report:
        typer.echo(report["error"], err=True)
        raise typer.Exit(2)
    if json_output or dry_run:
        if error := report.get("report_error"):
            typer.echo(error, err=True)
        for result in report["results"]:
            if result["status"] in {"partial", "failed"}:
                _echo_failure(result)
            for warning in result.get("warnings", ()):
                typer.echo(f"{result['input']}: {warning}", err=True)
    if "report_error" in report or any(
        result["status"] in {"partial", "failed"} for result in report["results"]
    ):
        raise typer.Exit(1)


def _echo_failure(result: dict) -> None:
    artifact = f" {result['partial_destination']}" if "partial_destination" in result else ""
    missing = format_page_ranges(result["failed_ranges"])
    scope = f" Missing pages {missing}." if missing else ""
    typer.echo(f"{result['input']}: {result['status']}{artifact}. {result['error']}{scope}", err=True)


def _echo_ocr_preview(report: dict, *, prompt_path: Path | None, err: bool) -> None:
    typer.echo(describe_ocr_route(report["provider"], report["model"], report["parser"]), err=err)
    if status := report.get("selection_status"):
        typer.echo(f"Model selection: {status}.", err=err)
    for result in report["results"]:
        _echo_destination(result, err=err)
    if prompt_path is not None:
        typer.echo(f"OCR prompt file: {prompt_path}", err=err)
    if destination := report.get("report_destination"):
        typer.echo(f"OCR report destination: {destination}", err=err)


def _echo_destination(result: dict, *, err: bool) -> None:
    status = result["status"]
    action = "replace" if status == "planned" and result["replacing"] else status
    scope = (
        f"pages {result['page_start']}-{result['page_end']}"
        if result["page_start"] is not None else "unreadable PDF"
    )
    typer.echo(f"{result['input']} ({scope}): {action} {result['destination']}", err=err)
    if raw := result.get("raw_destination"):
        raw_action = "replace" if status == "planned" and result["raw_replacing"] else status
        typer.echo(f"{raw_action} raw copy {raw}", err=err)


def _menu_confirm(message: str) -> bool:
    import questionary

    try:
        return questionary.confirm(message, default=False).unsafe_ask()
    except (EOFError, KeyboardInterrupt):
        return False


@contextmanager
def _progress_display(ctx: typer.Context, description: str):
    if not ctx.obj:
        yield partial(typer.echo, err=True)
        return

    from rich.console import Console

    console = Console(stderr=True, markup=False, highlight=False)
    with console.status(description):
        yield console.print


def _provider_statuses() -> list[dict[str, str | bool]]:
    return [
        {"id": provider, "key_present": bool(key)}
        for provider, key in read_credentials().items()
    ]


def _echo_provider_statuses(results: list[dict[str, str | bool]]) -> None:
    for result in results:
        typer.echo(f"{result['id']}: key {'present' if result['key_present'] else 'absent'}")
    typer.echo("Live connection not checked.")


@app.command()
def providers(
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON results.")] = False,
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Run without prompting.")
    ] = False,
) -> None:
    """List available OCR providers and local API key presence."""
    results = _provider_statuses()
    if json_output:
        typer.echo(json.dumps({"results": results, "connection": "not_checked"}))
    else:
        _echo_provider_statuses(results)


@app.command()
def doctor(
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON results.")] = False,
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Run without prompting.")
    ] = False,
) -> None:
    """Verify local PDF extraction and check installation and settings."""
    report = _readiness_report(resolve_settings())
    _echo_readiness(report, json_output=json_output)
    if "error" in report:
        raise typer.Exit(1)


def _readiness_report(settings: Settings) -> dict:
    """Build the shared offline report before any setup guidance."""
    options = asdict(settings)
    config_present = options.pop("config_present")
    results = _provider_statuses()
    checks = installation_checks()
    verified = verify_local_extraction()
    checks.update(
        configuration="loaded" if config_present else "absent",
        config_directory=str(config_directory()),
        local_extraction="verified" if verified else "failed",
    )
    report = {"checks": checks, "settings": options, "results": results, "connection": "not_checked"}
    if not verified:
        report["error"] = (
            "Local extraction failed. Check that the system temporary directory is writable "
            "and supports hard links, then repair or reinstall PDFExtractor and rerun doctor."
        )
    return report


def _echo_readiness(report: dict, *, json_output: bool) -> None:
    """Report readiness without performing setup actions."""
    checks = report["checks"]
    if json_output:
        typer.echo(json.dumps(report))
    else:
        typer.echo(
            f"PDFExtractor {checks['version']} on {checks['os']} {checks['architecture']}. "
            f"Python {checks['python_version']}."
        )
        typer.echo(f"Running executable: {checks['executable']}")
        discovered = checks["path_executable"]
        path_description = f"{discovered} ({checks['path_status']})" if discovered else "missing"
        typer.echo(f"Command on PATH: {path_description}")
        if checks["path_advice"]:
            typer.echo(checks["path_advice"], err=True)
        typer.echo(f"Configuration {checks['configuration']} at {checks['config_directory']}.")
        for name, present in checks["dependencies"].items():
            typer.echo(f"{name}: {'installed' if present else 'missing'}")
        for option, value in report["settings"].items():
            if value is not None:
                typer.echo(f"{option}: {value}")
        _echo_provider_statuses(report["results"])
        if report.get("planned_changes") == []:
            typer.echo("No changes are planned.")
        if checks["local_extraction"] == "verified":
            typer.echo("Local native text extraction verified.")
        else:
            typer.echo(report["error"], err=True)


@app.command()
def setup(
    agent: Annotated[Agent | None, typer.Option(help="Set up Codex or Claude Code.")] = None,
    dry_run: Annotated[
        bool, typer.Option(help="Preview setup without changing user files.")
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON results.")] = False,
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Run without prompting.")
    ] = False,
) -> None:
    """Verify local extraction and optionally set up an agent skill or get OCR guidance."""
    try:
        settings = resolve_settings()
        report = _readiness_report(settings)
    except SettingsError as error:
        if agent is None:
            raise
        report = {"results": [], "error": str(error)}
        _skill_action(report, agent, dry_run=dry_run)
        report["next_steps"] = [report["error"]]
        _echo_setup(report, json_output=json_output, show_readiness=False)
        raise typer.Exit(2) from error

    report["next_steps"] = [
        "Open a papers folder in your terminal and run pdfextractor to open the menu.",
        'Run pdfextractor inspect "paper.pdf" to check a PDF for embedded text.',
    ]
    if "error" not in report and report["checks"]["path_status"] != "matches":
        report["next_steps"].insert(
            0, "Use the running executable path or correct PATH before using these commands."
        )

    guided = agent is None and "error" not in report and not (
        dry_run or json_output or non_interactive or not (sys.stdin.isatty() and sys.stdout.isatty())
    )
    if guided:
        _echo_readiness(report, json_output=False)
        agent = _choose_setup_agent()
        _offer_ocr_guidance(settings, report["checks"]["config_directory"])
    exit_code = int("error" in report)
    if agent is not None:
        exit_code = _skill_action(report, agent, dry_run=dry_run, confirm=guided)
    elif dry_run:
        report["planned_changes"] = []
    if "error" in report:
        report["next_steps"] = [report["error"]]
    _echo_setup(report, json_output=json_output, show_readiness=not guided)
    if exit_code:
        raise typer.Exit(exit_code)


def _skill_action(report: dict, agent: Agent, *, dry_run: bool, confirm: bool = False) -> int:
    """Record the skill outcome and return the exit code, giving readiness errors priority."""
    action = report["agent_setup"] = {
        "client": agent.value, "destination": None, "status": "not_run", "discovery": "not_checked",
    }
    try:
        root, destination = skill_location(agent)
    except ValueError as error:
        if "error" in report:
            return 1
        report["error"] = str(error)
        return 2
    action["destination"] = str(destination)
    if "error" in report:
        return 1

    def confirm_installation() -> bool:
        """Ask permission immediately before writing any client files."""
        import questionary

        return questionary.confirm(
            f"Install the {agent.value} skill at {destination}?", default=False,
        ).unsafe_ask()

    try:
        action["status"] = set_up_skill(
            root, destination, dry_run=dry_run, confirm=confirm_installation if confirm else None,
        )
        if action["status"] == "not_run":
            report["error"] = "Setup cancelled."
    except SkillConflict as error:
        action["status"] = "conflict"
        report["error"] = f"{error} Review the reported path before making changes."
    except OSError:
        action["status"] = "failed"
        report["error"] = (
            "Could not install the skill. Check that the client directory is writable and "
            "supports hard links, then retry."
        )
    except (EOFError, KeyboardInterrupt):
        report["error"] = "Setup cancelled. Rerun setup to check the skill."
    return int("error" in report)


def _echo_setup(report: dict, *, json_output: bool, show_readiness: bool) -> None:
    """Show readiness and the skill action without claiming client discovery."""
    if json_output:
        typer.echo(json.dumps(report))
        return
    if show_readiness and "checks" in report:
        _echo_readiness(report, json_output=False)
    if action := report.get("agent_setup"):
        label = f"{action['client']} skill"
        if action["destination"]:
            label += f" at {action['destination']}"
        status = action["status"].replace("_", " ")
        typer.echo(f"{label} ({status}). Client discovery not checked.")
        if status in {"installed", "unchanged"}:
            invocation = "$pdfextractor" if action["client"] == "codex" else "/pdfextractor"
            typer.echo(f"Start a fresh session in your papers folder and use {invocation}.")
    if error := report.get("error"):
        if report.get("checks", {}).get("local_extraction") != "failed":
            typer.echo(error, err=True)
        return
    for step in report["next_steps"]:
        typer.echo(step)


def _setup_choice(message: str, choices: list[str]) -> str | None:
    """Treat the Cancel choice or an interrupted prompt as setup cancellation."""
    import questionary

    try:
        choice = questionary.select(message, [*choices, "Cancel"]).unsafe_ask()
    except (EOFError, KeyboardInterrupt):
        choice = "Cancel"
    if choice == "Cancel":
        typer.echo("Setup cancelled.")
        raise typer.Exit(1)
    return choice


def _choose_setup_agent() -> Agent | None:
    """Ask whether to set up one agent in the current guided session."""
    action = _setup_choice("Optional agent integration", ["Skip", "Codex", "Claude Code"])
    return {"Codex": Agent.CODEX, "Claude Code": Agent.CLAUDE}.get(action)


def _offer_ocr_guidance(settings: Settings, config_dir: str) -> None:
    """Offer optional guidance without requesting credentials or model metadata."""
    choice = _setup_choice("OCR setup guidance", ["Skip", "Show OCR guidance"])
    if choice == "Show OCR guidance":
        typer.echo("OCR is optional for scanned pages. Approve each batch before uploading.")
        provider = PROVIDERS[settings.provider]["label"]
        typer.echo(f"Current OCR route: {describe_ocr_route(provider, settings.model, settings.parser())}")
        typer.echo(
            "Keep OPENROUTER_API_KEY or DEEPINFRA_API_KEY in your environment "
            f"or the private file {Path(config_dir) / '.env'}. "
            "Keep keys out of chats and command arguments."
        )
        typer.echo(
            "See pdfextractor models --help for provider, model and engine options. "
            "To look up compatible models, run pdfextractor models separately "
            "with --provider openrouter or --provider deepinfra. "
            "Use pdfextractor models --remember with your chosen options to save preferences."
        )


@app.command()
def models(
    provider: Annotated[str | None, typer.Option(help="OCR provider.")] = None,
    model: Annotated[str | None, typer.Option(help="Evaluate a specific author/model ID.")] = None,
    pdf_engine: Annotated[
        str | None, typer.Option(help="OpenRouter PDF engine: native, mistral-ocr or cloudflare-ai.")
    ] = None,
    search: Annotated[str, typer.Option(help="Filter model IDs and names.")] = "",
    remember: Annotated[
        bool, typer.Option(help="Save the resolved OCR options as user preferences.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option(help="Preview the resolved preferences without saving them.")
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON results.")] = False,
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Run without prompting.")
    ] = False,
) -> None:
    """Discover compatible models using the selected provider's catalogue."""
    settings = resolve_settings(provider=provider, model=model, pdf_engine=pdf_engine)
    report = discover_models(settings, read_credentials()[settings.provider], search=search)
    if remember and not report.get("error"):
        report["preferences_file"] = str(save_preferences(settings, dry_run=dry_run))
        report["preferences_status"] = "planned" if dry_run else "saved"
    if json_output:
        typer.echo(json.dumps(report))
    else:
        if parser := report["parser"]:
            typer.echo(f"OpenRouter PDF engine {parser['id']}. {parser['fee']}")
            for option in report["parser_choices"]:
                if option["id"] != parser["id"]:
                    typer.echo(f"Alternative PDF engine {option['id']}. {option['fee']}")
        typer.echo(f"Selected model {report['model']} ({report['selection_status']}).")
        for detail in ("error", "warning"):
            if message := report.get(detail):
                typer.echo(message, err=True)
        for item in report["models"]:
            suffix = " (fallback)" if item["source"] == "fallback" else ""
            typer.echo(f"{item['id']}  {item['name']}{suffix}")
        if preferences_file := report.get("preferences_file"):
            action = "Would save" if dry_run else "Saved"
            typer.echo(f"{action} OCR preferences in {preferences_file}.")
    if report.get("error"):
        raise typer.Exit(2)


def run_command(args: list[str], *, menu: MenuOptions | None = None) -> int:
    """Run an explicit command with the same validation and results in either interface."""
    # The root delimiter does not end parsing of subcommand options.
    command_args = args[1:] if args[:1] == ["--"] else args
    readiness_command = command_args and command_args[0] in {"doctor", "setup"}
    clean_command = command_args[:1] == ["clean"]
    # Typer can reject arguments before the command receives its --json option.
    options = command_args[:command_args.index("--")] if "--" in command_args else command_args
    json_output = "--json" in options
    try:
        exit_code = app(args=args, obj=menu, standalone_mode=False) or 0
    except (UsageError, SettingsError) as error:
        if isinstance(error, SettingsError):
            error = UsageError(str(error))
        elif readiness_command or clean_command:
            # Parser errors may contain rejected arguments, including pasted credentials.
            command = command_args[0]
            error = UsageError(f"Invalid arguments. Run pdfextractor {command} --help for supported options.")
        if json_output:
            typer.echo(json.dumps({"results": [], "error": error.format_message()}))
            if clean_command:
                typer.echo(error.format_message(), err=True)
        else:
            error.show()
        return 2
    # Typer returns 130 after a KeyboardInterrupt in non-standalone mode.
    if exit_code == 130 and (json_output or readiness_command or clean_command):
        if json_output:
            typer.echo(json.dumps({"results": [], "error": "Cancelled."}))
        else:
            typer.echo("Cancelled.", err=True)
        return 1
    return exit_code


def main() -> int:
    """Dispatch the installed command or launch the interactive terminal menu."""
    # Redirected stdout can use a legacy code page that cannot represent every path.
    if isinstance(sys.stdout, TextIOWrapper) and sys.stdout.errors in {"strict", "surrogateescape"}:
        sys.stdout.reconfigure(errors="backslashreplace")
    pymupdf.set_messages(stream=sys.stderr)
    args = sys.argv[1:]
    if set(args) <= {"--json", "--non-interactive"}:
        if not args and sys.stdin.isatty() and sys.stdout.isatty():
            from pdfextractor.terminal import run_menu
            return run_menu()
        message = "Specify a command. Run pdfextractor --help for available commands."
        if "--json" in args:
            typer.echo(json.dumps({"results": [], "error": message}))
        else:
            typer.echo(f"Usage: pdfextractor COMMAND [OPTIONS]\n{message}", err=True)
        return 2
    return run_command(args)
