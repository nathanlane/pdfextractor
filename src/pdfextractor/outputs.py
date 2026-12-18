"""Destination planning and safe publication shared by extraction and OCR."""

import os
import shutil
import stat
import tempfile
import unicodedata
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from pdfextractor.cleanup import clean_text
from pdfextractor.paths import check_windows_destination, user_path
from pdfextractor.pdf import PageSelection, PdfInput


class OutputFormat(StrEnum):
    MARKDOWN = "md"
    TEXT = "txt"


@dataclass(frozen=True)
class OutputPlan:
    pdf: PdfInput
    destination: Path
    pages: range | None
    skipped: bool
    replacing: bool
    raw_destination: Path | None = None
    raw_replacing: bool = False

    @property
    def partial_destination(self) -> Path:
        return self.destination.with_name(self.destination.name + ".partial")

    @property
    def raw_partial_destination(self) -> Path:
        return self.destination.with_name(self.destination.name + ".raw.partial")

    def paths(self, *, include_partials: bool) -> tuple[Path, ...]:
        """List every destination that this plan needs to reserve."""
        paths = (self.destination,) if self.raw_destination is None else (self.destination, self.raw_destination)
        if include_partials:
            paths += (self.partial_destination, self.raw_partial_destination)
        return paths

    def result(self) -> dict:
        """Report the input, scope and destinations common to every outcome."""
        result = {
            "input": self.pdf.source_name or str(self.pdf.path),
            "destination": str(self.destination),
            "page_start": self.pages.start if self.pages else None,
            "page_end": self.pages.stop - 1 if self.pages else None,
            "page_count": len(self.pages) if self.pages is not None else None,
            "total_pages": self.pdf.total_pages,
            "replacing": self.replacing,
            "failed_ranges": [],
        }
        if self.raw_destination is not None:
            result.update(raw_destination=str(self.raw_destination), raw_replacing=self.raw_replacing)
        return result


def _path_key(path: Path) -> str:
    """Compare resolved paths across case and Unicode normalization conventions."""
    name = unicodedata.normalize("NFC", os.path.normcase(str(path.resolve())))
    return unicodedata.normalize("NFC", name.casefold())


def require_directory_ancestor(path: Path, label: str, *, writable: bool = False) -> None:
    """Check the nearest existing ancestor, optionally requiring write and traverse access."""
    for ancestor in (path, *path.parents):
        if ancestor.exists() or ancestor.is_symlink():
            if not ancestor.is_dir():
                raise ValueError(
                    f"{label} {ancestor} is not a directory. Choose a writable local folder."
                )
            if writable and not os.access(ancestor, os.W_OK | os.X_OK):
                raise ValueError(
                    f"{label} {ancestor} must allow writing and traversal. "
                    "Choose a writable local folder."
                )
            return


def plan_outputs(
    inputs: list[PdfInput],
    selection: PageSelection,
    *,
    output_dir: Path | None,
    output_format: OutputFormat,
    overwrite: bool,
    keep_raw: bool = False,
    include_partials: bool = False,
) -> list[OutputPlan]:
    """Resolve and check all destinations before processing.

    OCR callers use include_partials to reserve recovery paths and check write access.
    """
    if output_dir is not None:
        check_windows_destination(output_dir)
        require_directory_ancestor(output_dir, "Output directory")
    plans = []
    destinations = {}
    sources = {_path_key(pdf.path) for pdf in inputs}
    for pdf in inputs:
        dirname = output_dir if output_dir is not None else pdf.path.parent
        if output_dir is None:
            check_windows_destination(dirname)
        stem = Path(pdf.source_name).stem if pdf.source_name else pdf.path.stem
        if selection.end is None:
            name = f"{stem}.{output_format}"
        else:
            name = f"{stem}.pages-{selection.start}-{selection.end}.{output_format}.range"
        destination = dirname / name
        raw = destination.with_name(destination.name + ".raw") if keep_raw else None
        exists = destination.is_file()
        skipped = exists and not overwrite
        raw_exists = raw is not None and (raw.exists() or raw.is_symlink())
        # Check OCR publication before submitting pages to a provider.
        if include_partials and not skipped and pdf.error is None:
            require_directory_ancestor(destination.parent, "Output directory", writable=True)
        pages = selection.page_numbers(pdf.total_pages) if pdf.total_pages is not None else None
        plan = OutputPlan(
            pdf, destination, pages, skipped, exists and overwrite,
            raw_destination=raw, raw_replacing=raw_exists and overwrite,
        )
        for proposed in plan.paths(include_partials=include_partials):
            if not skipped and proposed.is_dir():
                raise ValueError(
                    f"Destination {proposed} is a directory. Choose a different writable local folder."
                )
            resolved = _path_key(proposed)
            if resolved in sources:
                raise ValueError(f"Destination {proposed} would replace an input PDF.")
            if resolved in destinations:
                raise ValueError(
                    f"Destination {proposed} collides for {destinations[resolved]} and {pdf.path}."
                )
            destinations[resolved] = pdf.path
        if raw_exists and not skipped and not overwrite:
            raise ValueError(f"Raw destination {raw} exists. Use --overwrite to replace it.")
        plans.append(plan)
    return plans


def preview_outputs(plans: list[OutputPlan]) -> list[dict]:
    """Report the scope and status of each plan before any writes or uploads."""
    results = []
    for plan in plans:
        result = plan.result()
        if plan.pdf.error:
            result.update(status="failed", error=plan.pdf.error)
        else:
            result["status"] = "skipped" if plan.skipped else "planned"
        results.append(result)
    return results


def plan_report_destination(
    path: str | None, plans: list[OutputPlan], *, upload_cache: Path | None = None,
) -> Path | None:
    """Require a fresh JSON path outside the inputs, outputs and upload cache."""
    if path is None:
        return None
    path = user_path(path)
    check_windows_destination(path)
    if path.suffix != ".json":
        raise ValueError("The OCR report needs a filename ending in lowercase .json.")
    destination = _fresh_destination(path, "OCR report", "Choose a fresh .json path.")
    key = Path(_path_key(destination))
    if upload_cache is None:
        # Match Gradio's default without requiring it for CLI and terminal use.
        upload_cache = Path(os.environ.get("GRADIO_TEMP_DIR") or Path(tempfile.gettempdir()) / "gradio")
    if key.is_relative_to(Path(_path_key(upload_cache))):
        raise ValueError("Choose an OCR report path outside the upload cache.")
    for plan in plans:
        protected_paths = (plan.pdf.path, *plan.paths(include_partials=True))
        for protected in protected_paths:
            if _paths_collide(key, protected):
                raise ValueError(f"OCR report destination {destination} collides with {protected}.")
    return destination


def plan_clean_destination(path: Path, source: Path) -> Path:
    """Require a fresh destination separate from the original Markdown."""
    if path.name in {"", ".."}:
        raise ValueError("Choose a destination with a filename.")
    check_windows_destination(path)
    destination = _fresh_destination(path, "Clean", "Choose a fresh copy path.")
    if _paths_collide(Path(_path_key(destination)), source):
        raise ValueError(f"Clean destination {destination} collides with the input.")
    return destination


def _paths_collide(key: Path, protected: Path) -> bool:
    protected_key = Path(_path_key(protected))
    return key.is_relative_to(protected_key) or protected_key.is_relative_to(key)


def _fresh_destination(path: Path, label: str, remedy: str) -> Path:
    destination = path.parent.resolve() / path.name
    check_windows_destination(destination)
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"{label} destination {destination} already exists. {remedy}")
    # A dangling parent link can resolve to a directory we would otherwise create.
    for parent in dict.fromkeys((path.parent.absolute(), destination.parent)):
        require_directory_ancestor(parent, f"{label} parent", writable=True)
    return destination


def format_pages(pages: dict[int, str], page_markers: bool) -> str:
    """Join page text in physical order, optionally prefixing each page with its number."""
    return "\n\n".join(
        f"<!-- page: {number} -->\n\n{text}" if page_markers else text
        for number, text in sorted(pages.items())
    )


def _stage_output(staged: Path, destination: Path, text: str, *, preserve_mode: bool) -> None:
    """Write a private staged file, retaining an existing regular file's access mode."""
    descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
        stream.write(text)
    if preserve_mode:
        try:
            mode = destination.lstat().st_mode
        except FileNotFoundError:
            return
        if stat.S_ISREG(mode):
            staged.chmod(mode & 0o777)


def _publish_staged(staged: Path, destination: Path, *, overwrite: bool) -> None:
    if overwrite:
        os.replace(staged, destination)
    else:
        os.link(staged, destination)


def publish_output(
    destination: Path,
    text: str,
    *,
    overwrite: bool = True,
    preserve_mode: bool = True,
    raw_copy: tuple[Path, str] | None = None,
    best_effort_cleanup: bool = False,
    remedy: str | None = None,
) -> None:
    """Publish UTF-8 output atomically and suggest how to retry a failed write."""
    directory = None
    staged = None
    preserve_backup = False
    published = False
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(dir=destination.parent, suffix=".tmp"))
        staged = directory / "result.tmp"
        _stage_output(staged, destination, text, preserve_mode=preserve_mode and overwrite)
        if raw_copy is None:
            _publish_staged(staged, destination, overwrite=overwrite)
            published = True
            return

        raw, raw_text = raw_copy
        staged_raw = directory / "raw.tmp"
        _stage_output(staged_raw, raw, raw_text, preserve_mode=preserve_mode and overwrite)
        backup = directory / "prior-raw.tmp"
        backed_up = False
        if overwrite:
            try:
                shutil.copy2(raw, backup, follow_symlinks=False)
                backed_up = True
            except FileNotFoundError:
                pass
        _publish_staged(staged_raw, raw, overwrite=overwrite)
        try:
            _publish_staged(staged, destination, overwrite=overwrite)
        except BaseException:
            try:
                if backed_up:
                    os.replace(backup, raw)
                else:
                    raw.unlink(missing_ok=True)
            except OSError as error:
                preserve_backup = backed_up
                detail = f". The previous raw copy is at {backup}" if backed_up else ""
                raise OSError(f"Could not restore {raw} after publication failed{detail}") from error
            raise
        published = True
    except KeyboardInterrupt:
        if staged is None or not best_effort_cleanup or overwrite or raw_copy is not None:
            raise
        # The link may have completed just before SIGINT. Check its identity before cleanup.
        with suppress(OSError):
            published = os.path.samestat(staged.lstat(), destination.lstat())
        if not published:
            raise
    except FileExistsError as error:
        advice = remedy or "Choose a fresh destination in a writable local folder."
        raise FileExistsError(f"{error}. {advice}") from error
    except OSError as error:
        support = "" if overwrite else " that supports hard links"
        advice = remedy or f"Choose a writable local folder{support}."
        raise OSError(f"{error}. {advice}") from error
    finally:
        if directory is not None and not preserve_backup:
            try:
                shutil.rmtree(directory)
            except (OSError, KeyboardInterrupt):
                if not (published and best_effort_cleanup):
                    raise


def publish_document(
    plan: OutputPlan,
    text: str,
    *,
    output_format: OutputFormat,
    no_clean: bool = False,
    overwrite: bool = False,
    partial: bool = False,
) -> str:
    """Publish the document and any raw copy and return the final main text."""
    content = text if no_clean else clean_text(text, markdown=output_format == OutputFormat.MARKDOWN)
    destination = plan.partial_destination if partial else plan.destination
    raw = plan.raw_destination
    if partial and raw is not None:
        raw = plan.raw_partial_destination
    publish_output(
        destination, content, overwrite=partial or overwrite,
        raw_copy=(raw, text) if raw is not None else None,
    )
    return content
