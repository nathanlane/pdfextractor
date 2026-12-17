"""Keyboard interface for PDFExtractor commands."""

import os
from pathlib import Path
import shutil
import subprocess

import questionary
from questionary import Choice
import typer

from pdfextractor.cli import MenuOptions, run_command
from pdfextractor.paths import user_path
from pdfextractor.providers import discover_models
from pdfextractor.settings import (
    PDF_ENGINES, PROVIDERS, Settings, SettingsError, is_model_id, read_credentials, resolve_settings,
)


def _search_files(fzf: str, files: list[Path]) -> list[Path]:
    names = {os.fsencode(path.name): path for path in files}
    try:
        result = subprocess.run(
            [fzf, "--multi", "--read0", "--print0"],
            input=b"\0".join(names) + b"\0",
            stdout=subprocess.PIPE,
        )
    except OSError:
        typer.echo("Could not run fzf. Use the built-in file selector.", err=True)
        return []
    if result.returncode == 0:
        return [names[name] for name in result.stdout.split(b"\0") if name in names]
    if result.returncode not in {1, 130}:
        typer.echo("fzf failed. Use the built-in file selector.", err=True)
    return []


def _choose_files(suffix: str) -> list[Path]:
    directory = Path.cwd()
    selected: dict[Path, None] = {}
    fzf = shutil.which("fzf")
    kind = "PDFs" if suffix == ".pdf" else "Markdown files"
    while True:
        try:
            entries = sorted(directory.iterdir(), key=lambda path: path.name.casefold())
        except OSError as error:
            typer.echo(str(error), err=True)
            entries = []
        files = [
            entry for entry in entries if entry.suffix.lower() == suffix and entry.is_file()
        ]
        choices = [Choice(f"Continue with {len(selected)} selected files", value="continue")]
        if files:
            choices.append(Choice("Select files in this directory", value="select"))
            if fzf:
                choices.append(Choice("Search files with fzf", value="search"))
        choices.extend(
            Choice(f"{entry.name}/", value=entry) for entry in entries if entry.is_dir()
        )
        if directory.parent != directory:
            choices.append(Choice("Go to parent directory", value=directory.parent))
        choices.append(Choice("Enter a directory path", value="path"))

        action = questionary.select(f"Browse for {kind} in {directory}", choices).unsafe_ask()
        if action == "continue":
            if selected:
                return list(selected)
            typer.echo("Select at least one file.", err=True)
        elif action == "select":
            checked = questionary.checkbox(
                "Select files",
                [
                    Choice(path.name, value=path, checked=path in selected)
                    for path in files
                ],
            ).unsafe_ask()
            for path in files:
                selected.pop(path, None)
            selected.update(dict.fromkeys(checked))
        elif action == "search":
            selected.update(dict.fromkeys(_search_files(fzf, files)))
        elif action == "path":
            entered = questionary.text("Directory path", default=str(directory)).unsafe_ask()
            try:
                candidate = user_path(entered, relative_to=directory)
            except ValueError as error:
                typer.echo(str(error), err=True)
                continue
            if candidate.is_dir():
                directory = candidate.resolve()
            else:
                typer.echo(f"{candidate} is not a directory.", err=True)
        else:
            directory = action


def _output_options(*, ocr: bool) -> list[str]:
    format_value = questionary.select(
        "Output format", [Choice("Markdown", value="md"), Choice("Plain text", value="txt")],
    ).unsafe_ask()
    output_dir = questionary.text("Output directory (blank for beside each PDF)").unsafe_ask()
    args = ["--format", format_value]
    if output_dir:
        args.extend(["--output-dir", output_dir])
    choices = [
        Choice("Replace existing files", value="--overwrite"),
        Choice("Keep a raw copy", value="--keep-raw"),
        Choice("Omit page markers", value="--no-page-markers"),
        Choice("Disable cleanup", value="--no-clean"),
    ]
    if ocr:
        choices.append(Choice("Use a custom OCR prompt", value="prompt"))
    options = questionary.checkbox("Output options", choices).unsafe_ask()
    if "prompt" in options:
        options.remove("prompt")
        prompt_file = questionary.text("Prompt file").unsafe_ask()
        options.extend(["--prompt-file", prompt_file])
    return [*args, *options]


def _choose_model_settings() -> Settings:
    """Prompt for the provider, model and engine used by the menu's OCR run."""
    credentials = read_credentials()
    provider = questionary.select(
        "OCR provider",
        [
            Choice(f"{PROVIDERS[name]['label']} (key {'present' if key else 'absent'})", value=name)
            for name, key in credentials.items()
        ],
        default=resolve_settings().provider,
    ).unsafe_ask()
    settings = resolve_settings(provider=provider)
    if settings.pdf_engine is not None:
        engine = questionary.select(
            "PDF engine",
            [Choice(f"{name}. {details['fee']}", value=name) for name, details in PDF_ENGINES.items()],
            default=settings.pdf_engine,
        ).unsafe_ask()
        settings = resolve_settings(provider=provider, pdf_engine=engine)

    report = discover_models(settings, credentials[provider])
    for detail in ("warning", "error"):
        if message := report.get(detail):
            typer.echo(message)
    models = [Choice("Enter a manual model ID", value="manual")]
    for model in report["models"]:
        label = f"{model['name']} ({model['id']})"
        if model["source"] == "fallback":
            label += " [fallback]"
        models.append(Choice(label, value=model["id"]))
    model = questionary.select(
        "Compatible models", models, use_search_filter=True, use_jk_keys=False,
    ).unsafe_ask()
    if model == "manual":
        model = questionary.text(
            "Model ID", validate=lambda value: is_model_id(value) or "Enter an author/model ID.",
        ).unsafe_ask()
    return resolve_settings(provider=provider, model=model, pdf_engine=settings.pdf_engine)


def _run_menu() -> int:
    action = questionary.select("PDFExtractor actions", [
        Choice("Inspect PDFs", value="inspect"),
        Choice("Extract embedded text", value="extract"),
        Choice("Transcribe PDFs with OCR", value="ocr"),
        Choice("Check or fix Markdown", value="lint"),
        Choice("Choose and remember an OCR model", value="models"),
        Choice("List providers", value="providers"),
        Choice("Run diagnostics", value="doctor"),
        Choice("Exit", value="exit"),
    ]).unsafe_ask()
    if action == "exit":
        return 0
    menu = MenuOptions()
    if action == "models":
        settings = _choose_model_settings()
        if questionary.confirm("Remember these OCR preferences?", default=False).unsafe_ask():
            args = ["models", "--remember", "--provider", settings.provider, "--model", settings.model]
            if settings.pdf_engine is not None:
                args.extend(["--pdf-engine", settings.pdf_engine])
            return run_command(args, menu=menu)
        return 0
    if action in {"providers", "doctor"}:
        return run_command([action], menu=menu)
    files = _choose_files(".md" if action == "lint" else ".pdf")
    args = [action]
    if action == "lint":
        if questionary.confirm("Apply safe Markdown fixes in place?", default=False).unsafe_ask():
            args.append("--fix")
    else:
        pages = questionary.text("Pages (blank for all)").unsafe_ask().strip()
        if pages:
            args.extend(["--pages", pages])
        if action in {"extract", "ocr"}:
            args.extend(_output_options(ocr=action == "ocr"))
        if action == "ocr":
            override = questionary.select("OCR settings", [
                Choice("Use configured settings", value=False),
                Choice("Choose provider and model for this run", value=True),
            ]).unsafe_ask()
            if override:
                menu = MenuOptions(choose_ocr_settings=_choose_model_settings)
            report = questionary.text("Save OCR report (fresh .json path, blank to omit)").unsafe_ask()
            if report:
                args.extend(["--save-report", report])
    return run_command([*args, "--", *map(str, files)], menu=menu)


def run_menu() -> int:
    """Run one selected action and allow cancellation of every prompt."""
    try:
        return _run_menu()
    except (EOFError, KeyboardInterrupt):
        return 0
    except SettingsError as error:
        typer.echo(str(error), err=True)
        return 2
