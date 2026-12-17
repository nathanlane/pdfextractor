"""Plan notebook upload destinations without importing optional UI dependencies."""

from contextlib import suppress
from dataclasses import replace
from os.path import samestat
from pathlib import Path, PureWindowsPath

from pdfextractor.outputs import OutputFormat, OutputPlan, plan_outputs, require_directory_ancestor
from pdfextractor.paths import check_windows_destination, user_path
from pdfextractor.pdf import PageSelection, preflight_pdfs


DEFAULT_UPLOAD_OUTPUT = "pdfextractor_output"


def plan_uploaded_pdf(
    upload: dict[str, object] | None,
    selection: PageSelection,
    *,
    upload_cache: Path,
    output_dir: str | None,
    output_format: OutputFormat,
    overwrite: bool,
    keep_raw: bool = False,
) -> OutputPlan:
    """Plan the local conversion notebook's single upload."""
    [plan] = plan_uploaded_pdfs(
        [upload] if upload is not None else [], selection, upload_cache=upload_cache,
        output_dir=output_dir, output_format=output_format, overwrite=overwrite, keep_raw=keep_raw,
    )
    return plan


def plan_uploaded_pdfs(
    uploads: list[dict[str, object]] | None,
    selection: PageSelection,
    *,
    upload_cache: Path,
    output_dir: str | None,
    output_format: OutputFormat,
    overwrite: bool,
    keep_raw: bool = False,
    include_partials: bool = False,
) -> list[OutputPlan]:
    """Use original upload basenames and check the whole batch's destinations."""
    if uploads is None or uploads == []:
        raise ValueError("Upload a PDF to begin.")
    if not isinstance(uploads, list):
        raise ValueError("Expected a list of uploaded PDFs.")
    cache = upload_cache.resolve()
    paths, names = [], []
    for upload in uploads:
        path_value = upload.get("path") if isinstance(upload, dict) else None
        if not isinstance(path_value, str) or not path_value.strip() or "\0" in path_value:
            raise ValueError("The upload is missing a valid file path.")
        path = Path(path_value).resolve()
        if not path.is_relative_to(cache):
            raise ValueError("Choose a PDF uploaded through the file picker.")
        name = upload.get("orig_name")
        if name is None or name == "":
            name = path.name
        if (
            not isinstance(name, str) or "\0" in name
            or name != Path(name).name or name != PureWindowsPath(name).name
        ):
            raise ValueError("The upload name must be a PDF filename without a directory.")
        if Path(name).suffix.lower() != ".pdf":
            raise ValueError("Upload a file with a .pdf extension.")
        paths.append(path)
        names.append(name)
    if output_dir is not None and not isinstance(output_dir, str):
        raise ValueError("Enter an output folder path.")
    directory = user_path(output_dir if output_dir and output_dir.strip() else DEFAULT_UPLOAD_OUTPUT)
    check_windows_destination(directory)
    # Validate the entered path before resolve() can hide a dangling directory link.
    require_directory_ancestor(directory.absolute(), "Output directory")
    directory = directory.resolve()
    if _inside_cache(directory, cache):
        raise ValueError("Choose an output folder outside the upload cache.")
    pdfs = [
        replace(pdf, source_name=name)
        for pdf, name in zip(preflight_pdfs(paths, selection), names, strict=True)
    ]
    plans = plan_outputs(
        pdfs, selection, output_dir=directory, output_format=output_format,
        overwrite=overwrite, keep_raw=keep_raw, include_partials=include_partials,
    )
    if any(
        _inside_cache(path.resolve(), cache)
        for plan in plans for path in plan.paths(include_partials=include_partials)
    ):
        raise ValueError("Choose an output folder outside the upload cache.")
    return plans


def _inside_cache(path: Path, cache: Path) -> bool:
    """Check resolved spellings and filesystem aliases, including future children."""
    if path.is_relative_to(cache):
        return True
    try:
        cache_entry = cache.stat()
    except FileNotFoundError:
        return False
    for ancestor in (path, *path.parents):
        with suppress(FileNotFoundError, NotADirectoryError):
            if samestat(ancestor.stat(), cache_entry):
                return True
    return False
