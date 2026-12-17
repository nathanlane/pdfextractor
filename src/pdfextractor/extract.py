"""Offline native extraction, shared by the CLI and notebooks."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import pymupdf

from pdfextractor.outputs import OutputFormat, OutputPlan, format_pages, publish_document
from pdfextractor.pdf import (
    PDF_READ_ERRORS, PageSelection, count_characters, format_page_ranges,
    open_pdf, page_coverage, page_ranges, page_text_blocks,
)


VISIBLE_CHAR_FLAGS = pymupdf.mupdf.FZ_STEXT_STROKED | pymupdf.mupdf.FZ_STEXT_FILLED
VISIBLE_DIRECTION_ALIGNMENT = 0.99
MIN_FALLBACK_EXPECTED_CHARS = 50
MIN_FALLBACK_DROP_CHARS = 50
MIN_LAYER1_INVISIBLE_CHARS = 50
MIN_LAYOUT_RETENTION = 0.80


class TableStrategy(StrEnum):
    LINES_STRICT = "lines_strict"
    LINES_LOOSE = "lines_loose"
    LINES = "lines"


@dataclass(frozen=True)
class NativeExtraction:
    pages: dict[int, str]
    coverage: dict


def _is_visible_span(span: dict) -> bool:
    """Return whether a text span is stroked or filled rather than invisible."""
    return bool(span["char_flags"] & VISIBLE_CHAR_FLAGS)


def _span_center(span: dict) -> pymupdf.Point:
    """Return the center point of a span bounding box."""
    box = pymupdf.Rect(span["bbox"])
    return (box.tl + box.br) / 2


def _iter_line_spans(blocks: list[dict]) -> Iterator[tuple[tuple[float, float], dict]]:
    """Yield (line_direction, span) pairs from text blocks in reading order."""
    for block in blocks:
        for line in block["lines"]:
            direction = line["dir"]
            for span in line["spans"]:
                yield direction, span


def _visible_span_regions(
    blocks: list[dict], excluded: list[pymupdf.Rect],
) -> list[tuple[pymupdf.Rect, tuple[float, float]]]:
    """Collect boxes and line directions of non-whitespace visible spans outside excluded areas."""
    return [
        (pymupdf.Rect(span["bbox"]), direction)
        for direction, span in _iter_line_spans(blocks)
        if _is_visible_span(span)
        and span["text"].strip()
        and not any(rectangle.contains(_span_center(span)) for rectangle in excluded)
    ]


def _is_duplicate_invisible(
    span: dict,
    direction: tuple[float, float],
    visible_regions: list[tuple[pymupdf.Rect, tuple[float, float]]],
) -> bool:
    """Return whether an invisible span lies inside an aligned visible span box."""
    if _is_visible_span(span):
        return False
    center = _span_center(span)
    dx, dy = direction
    return any(
        dx * vdx + dy * vdy >= VISIBLE_DIRECTION_ALIGNMENT and box.contains(center)
        for box, (vdx, vdy) in visible_regions
    )


def _page_span_counts(page: pymupdf.Page, excluded: list[pymupdf.Rect]) -> tuple[int, int]:
    """Count visible and non-overlapping invisible characters outside excluded rectangles."""
    blocks = page_text_blocks(page)
    visible_regions = _visible_span_regions(blocks, excluded)
    visible_chars = 0
    unique_invisible_chars = 0
    for direction, span in _iter_line_spans(blocks):
        if any(rectangle.contains(_span_center(span)) for rectangle in excluded):
            continue
        chars = count_characters(span["text"])
        if not chars:
            continue
        if _is_visible_span(span):
            visible_chars += chars
        elif not _is_duplicate_invisible(span, direction, visible_regions):
            unique_invisible_chars += chars
    return visible_chars, unique_invisible_chars


def _excluded_boxes(chunk: dict) -> list[pymupdf.Rect]:
    """Collect detected header and footer bounding boxes from a layout chunk."""
    return [
        pymupdf.Rect(box["bbox"])
        for box in chunk["page_boxes"]
        if box["class"] in {"page-header", "page-footer"}
    ]


def _should_fallback(expected_chars: int, emitted_chars: int) -> bool:
    """Return whether layout output dropped enough embedded text to trigger fallback."""
    if expected_chars <= 0:
        return False
    if emitted_chars == 0:
        return True
    if expected_chars < MIN_FALLBACK_EXPECTED_CHARS:
        return False
    dropped = expected_chars - emitted_chars
    return (
        dropped >= MIN_FALLBACK_DROP_CHARS
        and emitted_chars < expected_chars * MIN_LAYOUT_RETENTION
    )


def _layout_converter(
    document: pymupdf.Document, output_format: OutputFormat,
) -> Callable[..., list[dict]]:
    """Return the PyMuPDF layout conversion method for the requested output format."""
    return document.to_markdown if output_format == OutputFormat.MARKDOWN else document.to_text


def _fallback_warning(fallback_pages: list[int]) -> str:
    """Format the advisory warning for pages that fell back to direct text extraction."""
    formatted = format_page_ranges(page_ranges(fallback_pages))
    label = "Page" if len(fallback_pages) == 1 else "Pages"
    return (
        f"{label} {formatted} fell back to direct text extraction "
        "because layout extraction omitted embedded text."
    )


def _extract_with_table_controls(
    page: pymupdf.Page,
    output_format: OutputFormat,
    strategy: str | None,
    excluded: list[pymupdf.Rect],
    *,
    deduplicate_invisible: bool = False,
) -> str:
    """Extract a page directly via unclipped text blocks and optional line-based tables.

    Used both for explicit table/graphics control runs and as the direct-text
    fallback target when layout extraction drops embedded text.
    """
    # Page.find_tables can run the line detector directly, without changing layout mode.
    detected_tables = []
    if strategy is not None:
        detector = "lines" if strategy == TableStrategy.LINES_LOOSE else strategy
        tables = page.find_tables(strategy=detector, use_layout=False)
        for table in tables:
            location = pymupdf.Rect(table.bbox)
            if table.header.external:
                location |= pymupdf.Rect(table.header.bbox)
            if any(location.intersects(rectangle) for rectangle in excluded):
                # A table whose header overlaps a running header falls back to
                # embedded text so body cells remain available.
                continue
            if output_format == OutputFormat.MARKDOWN:
                text = table.to_markdown()
            else:
                rows = table.extract()
                if table.header.external:
                    rows.insert(0, table.header.names)
                text = "\n".join("\t".join(cell or "" for cell in row) for row in rows)
            text = text.strip("\n")
            detected_tables.append((location, f"\n{text}\n"))

    omitted = excluded + [location for location, _ in detected_tables]
    page_blocks = page_text_blocks(page)
    visible_regions = _visible_span_regions(page_blocks, excluded) if deduplicate_invisible else []
    blocks = []
    for block in page_blocks:
        lines = []
        for line in block["lines"]:
            direction = line["dir"]
            text = "".join(
                span["text"]
                for span in line["spans"]
                if not any(rectangle.contains(_span_center(span)) for rectangle in omitted)
                and not (
                    deduplicate_invisible
                    and _is_duplicate_invisible(span, direction, visible_regions)
                )
            )
            if text:
                lines.append(text)
        if lines:
            blocks.append((pymupdf.Rect(block["bbox"]), "\n".join(lines)))

    # Preserve block order and attach each table at a nearby block boundary.
    positions = {}
    for location, table_text in sorted(detected_tables, key=lambda item: (item[0].y0, item[0].x0)):
        column = [
            (index, box) for index, (box, _) in enumerate(blocks)
            if location.x0 < box.x1 and box.x0 < location.x1
        ]
        candidates = column or [(index, box) for index, (box, _) in enumerate(blocks)]
        after_last = candidates[-1][0] + 1 if candidates else 0
        position = next((index for index, box in candidates if location.y1 <= box.y0), after_last)
        positions.setdefault(position, []).append(table_text)
    items = []
    for index, (_, text) in enumerate(blocks):
        items.extend(positions.get(index, ()))
        items.append(text)
    items.extend(positions.get(len(blocks), ()))
    return "\n".join(items).strip("\n")


def _direct_fallback(
    page: pymupdf.Page, output_format: OutputFormat, excluded: list[pymupdf.Rect],
) -> str:
    """Extract a fallback page directly with strict line tables and invisible deduplication."""
    return _extract_with_table_controls(
        page, output_format, TableStrategy.LINES_STRICT, excluded, deduplicate_invisible=True,
    )


def _prescan_layout_pages(
    document: pymupdf.Document,
    text_pages: list[int],
    output_format: OutputFormat,
) -> tuple[list[int], dict[int, str], list[int], dict[int, int]]:
    """Bypass layout for pages combining visible text with substantial invisible OCR.

    Pure invisible-only OCR pages (visible_chars == 0) stay on the layout path because
    PyMuPDF layout retains their text and produces headings, tables, and reflow. Once
    any visible character is present, PyMuPDF layout discards all invisible spans.
    """
    layout_pages: list[int] = []
    chunks_by_page: dict[int, str] = {}
    fallback_pages: list[int] = []
    expected_by_page: dict[int, int] = {}
    for index in text_pages:
        visible_chars, unique_invisible_chars = _page_span_counts(document[index], [])
        page_number = index + 1
        if visible_chars > 0 and unique_invisible_chars >= MIN_LAYER1_INVISIBLE_CHARS:
            chunks_by_page[page_number] = _direct_fallback(document[index], output_format, [])
            fallback_pages.append(page_number)
        else:
            expected_by_page[page_number] = visible_chars + unique_invisible_chars
            layout_pages.append(index)
    return layout_pages, chunks_by_page, fallback_pages, expected_by_page


def _extract_layout_with_fallback(
    document: pymupdf.Document,
    text_pages: list[int],
    output_format: OutputFormat,
    strip_headers_footers: bool,
) -> tuple[dict[int, str], list[int]]:
    """Run default layout extraction with two per-page fallback layers.

    Layer 1 (pre-scan): when header/footer stripping is off, bypass layout for pages
    mixing visible text with substantial unique invisible OCR text. When stripping is
    enabled, pre-scan is deferred because header/footer boxes only exist after layout.
    Layer 2 (post-layout retention check): compare layout output against non-excluded
    embedded characters and replace the page only if direct fallback recovers strictly
    more characters.
    """
    if strip_headers_footers:
        layout_pages = text_pages
        chunks_by_page: dict[int, str] = {}
        fallback_pages: list[int] = []
        expected_by_page: dict[int, int] = {}
    else:
        layout_pages, chunks_by_page, fallback_pages, expected_by_page = _prescan_layout_pages(
            document, text_pages, output_format,
        )

    if not layout_pages:
        return chunks_by_page, sorted(fallback_pages)

    chunks = _layout_converter(document, output_format)(
        pages=layout_pages, page_chunks=True, use_ocr=False,
        header=not strip_headers_footers, footer=not strip_headers_footers,
    )
    for chunk in chunks:
        page_number = chunk["metadata"]["page_number"]
        layout_text = chunk["text"].strip("\n")
        excluded = _excluded_boxes(chunk) if strip_headers_footers else []
        expected_chars = (
            sum(_page_span_counts(document[page_number - 1], excluded))
            if strip_headers_footers
            else expected_by_page[page_number]
        )
        emitted_chars = count_characters(layout_text)
        if _should_fallback(expected_chars, emitted_chars):
            fallback_text = _direct_fallback(document[page_number - 1], output_format, excluded)
            if count_characters(fallback_text) > emitted_chars:
                chunks_by_page[page_number] = fallback_text
                fallback_pages.append(page_number)
                continue
        chunks_by_page[page_number] = layout_text
    return chunks_by_page, sorted(fallback_pages)


def extract_pdf(
    path: Path,
    selection: PageSelection,
    *,
    output_format: OutputFormat = OutputFormat.MARKDOWN,
    table_extraction: bool = True,
    table_strategy: str | None = None,
    ignore_graphics: bool = False,
    strip_headers_footers: bool = False,
) -> NativeExtraction:
    """Extract selected physical pages and report coverage before adding markup."""
    with open_pdf(path) as document:
        numbers = selection.page_numbers(len(document))
        counts, coverage = page_coverage(document, numbers)
        if not coverage["character_count"]:
            return NativeExtraction({}, coverage)
        text_pages = [number - 1 for number in numbers if counts[number]]
        table_controls = not table_extraction or ignore_graphics or table_strategy is not None
        fallback_pages: list[int] = []
        if table_controls:
            excluded: dict[int, list[pymupdf.Rect]] = {}
            if strip_headers_footers:
                chunks = _layout_converter(document, output_format)(
                    pages=text_pages, page_chunks=True, use_ocr=False, header=False, footer=False,
                )
                excluded = {
                    chunk["metadata"]["page_number"]: _excluded_boxes(chunk) for chunk in chunks
                }
            strategy = None
            if table_extraction and not ignore_graphics:
                strategy = table_strategy or TableStrategy.LINES_STRICT
            chunks_by_page = {
                index + 1: _extract_with_table_controls(
                    document[index], output_format, strategy, excluded.get(index + 1, [])
                )
                for index in text_pages
            }
        else:
            chunks_by_page, fallback_pages = _extract_layout_with_fallback(
                document, text_pages, output_format, strip_headers_footers,
            )
        if not any(count_characters(text) for text in chunks_by_page.values()):
            return NativeExtraction({}, coverage)
        coverage["fallback_pages"] = fallback_pages
        if fallback_pages:
            coverage["warnings"].append(_fallback_warning(fallback_pages))
        pages = {number: chunks_by_page.get(number, "") for number in numbers}
    return NativeExtraction(pages, coverage)


def extract_document(
    plan: OutputPlan,
    selection: PageSelection,
    *,
    output_format: OutputFormat = OutputFormat.MARKDOWN,
    table_extraction: bool = True,
    table_strategy: TableStrategy | None = None,
    ignore_graphics: bool = False,
    strip_headers_footers: bool = False,
    page_markers: bool = True,
    no_clean: bool = False,
    overwrite: bool = False,
    dry_run: bool = False,
) -> tuple[dict, str]:
    """Run or preview a planned native extraction and return its result and published text."""
    result = plan.result()
    error = plan.pdf.error
    if error is None and plan.skipped:
        return dict(result, status="skipped"), ""
    if error is None and dry_run:
        return dict(result, status="planned"), ""
    if error is None:
        try:
            extracted = extract_pdf(
                plan.pdf.path, selection, output_format=output_format,
                table_extraction=table_extraction, table_strategy=table_strategy,
                ignore_graphics=ignore_graphics, strip_headers_footers=strip_headers_footers,
            )
            result.update(extracted.coverage)
            if extracted.pages:
                content = publish_document(
                    plan, format_pages(extracted.pages, page_markers),
                    output_format=output_format, no_clean=no_clean, overwrite=overwrite,
                )
                return dict(result, status="completed"), content
            error = "No usable embedded text in the selected pages. Consider OCR."
        except (*PDF_READ_ERRORS, ValueError) as exception:
            error = str(exception)
    result.update(status="failed", error=error)
    if plan.pages:
        result["failed_ranges"] = [[plan.pages.start, plan.pages.stop - 1]]
    return result, ""
