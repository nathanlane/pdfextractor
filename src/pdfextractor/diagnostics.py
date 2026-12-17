"""Offline installation and native extraction checks."""

import os
import platform
import shutil
import sys
from contextlib import redirect_stderr, redirect_stdout
from importlib.metadata import version
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from pdfextractor.extract import extract_document
from pdfextractor.outputs import OutputFormat, plan_outputs
from pdfextractor.pdf import PageSelection, preflight_pdfs


def installation_checks() -> dict:
    """Describe this process and the command discoverable through PATH."""
    system = platform.system()
    executable = Path(sys.argv[0]).absolute()
    # Windows console launchers strip the .exe suffix before invoking main.
    if system == "Windows" and executable.name.lower() == "pdfextractor":
        executable = executable.with_suffix(".exe")
    if system == "Windows":
        discovered = _windows_path_command()
    else:
        discovered = shutil.which("pdfextractor")
    if discovered is None:
        path_status = "missing"
        path_location = "your user PATH environment variable" if system == "Windows" else "PATH in your shell profile"
        advice = (
            f"Add {executable.parent} to PATH, reopen your terminal or agent client, "
            "then rerun pdfextractor doctor. For a uv tool installation, "
            f"uv tool update-shell can update {path_location}."
        )
    else:
        try:
            matches = executable.samefile(discovered)
        except OSError:
            matches = False
        path_status = "matches" if matches else "different"
        advice = None if matches else (
            f"Put {executable.parent} first on PATH, "
            "reopen your terminal or agent client, then rerun pdfextractor doctor."
        )
    if advice:
        advice += " Get approval from the user before changing shell settings."
    return {
        "version": version("pdfextractor"),
        "python_version": platform.python_version(),
        "os": system,
        "architecture": platform.machine(),
        "executable": str(executable),
        "path_executable": str(Path(discovered).absolute()) if discovered else None,
        "path_status": path_status,
        "path_advice": advice,
        "dependencies": {
            name: find_spec(name) is not None
            for name in (
                "pymupdf", "typer", "ftfy", "dotenv", "openai", "httpx2",
                "rumdl", "questionary", "rich",
            )
        },
    }


def _windows_path_command() -> str | None:
    """Find the Windows launcher through PATH using PowerShell-style lookup."""
    # PowerShell requires a PATH entry for bare command names. A directory-qualified
    # lookup avoids shutil.which's implicit current-directory search and keeps PATHEXT.
    for directory in os.environ.get("PATH", "").split(";"):
        if directory and (command := shutil.which(os.path.join(directory, "pdfextractor"))):
            return command
    return None


def verify_local_extraction() -> bool:
    """Verify text and physical page numbering in the published sample Markdown."""
    expected_text = "This synthetic paper verifies native PDF text extraction."
    # PyMuPDF exposes stream setters without getters. Save the exact destinations,
    # including configured sinks, so diagnostics can run inside the menu process.
    message_stream = getattr(pymupdf, "_g_out_message", None)
    log_stream = getattr(pymupdf, "_g_out_log", None)
    try:
        # Suppress library progress and diagnostics. The CLI reports a safe remedy.
        with (
            TemporaryDirectory(prefix="pdfextractor-check-") as directory,
            redirect_stdout(StringIO()),
            redirect_stderr(StringIO()),
        ):
            try:
                # PyMuPDF stores its output streams independently of Python's redirects.
                if message_stream is not None:
                    pymupdf.set_messages(stream=sys.stderr)
                if log_stream is not None:
                    pymupdf.set_log(stream=sys.stdout)
                sample = Path(directory) / "sample.pdf"
                with pymupdf.open() as document:
                    document.new_page().insert_text((72, 72), expected_text)
                    document.save(sample)
                selection = PageSelection()
                [plan] = plan_outputs(
                    preflight_pdfs([sample], selection), selection,
                    output_dir=None, output_format=OutputFormat.MARKDOWN, overwrite=False,
                )
                # The sample is plain text. Skip layout analysis so its runtime
                # does not initialize a persistent per-user cache during diagnostics.
                result, _ = extract_document(plan, selection, table_extraction=False)
            except Exception:  # noqa: BLE001 - Third-party extraction errors can contain private details.
                return False
            if result.get("status") != "completed":
                return False
            markdown = plan.destination.read_text(encoding="utf-8")
            return expected_text in markdown and "<!-- page: 1 -->" in markdown.splitlines()
    except (OSError, UnicodeError):
        return False
    finally:
        if message_stream is not None:
            pymupdf.set_messages(stream=message_stream)
        if log_stream is not None:
            pymupdf.set_log(stream=log_stream)
