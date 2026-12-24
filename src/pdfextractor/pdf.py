"""Shared local PDF processing."""

from collections.abc import Iterable
import re
from dataclasses import dataclass
from pathlib import Path
import unicodedata

import pymupdf


SPARSE_CHARACTER_LIMIT = 50
# MuPDF raises its own errors for some damaged pages. They are not RuntimeErrors.
# PyMuPDF raises IndexError when a page tree holds fewer pages than it claims.
PDF_READ_ERRORS = (OSError, RuntimeError, pymupdf.mupdf.FzErrorBase, IndexError)
TEXT_DICT_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
# Clear TEXT_CID_FOR_UNKNOWN_UNICODE for coverage so unmapped glyphs surface as U+FFFD
# with unchanged per-glyph counts, while extraction continues to use TEXT_DICT_FLAGS.
COVERAGE_DICT_FLAGS = TEXT_DICT_FLAGS & ~pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE
# Default starting thresholds for the four offline suspect-text quality signals.
_MIN_SUSPECT_TOKENS = 20
_MIN_CORRUPT_LINES = 2
_SUSPECT_CORRUPT_RATIO = 0.10
_SUSPECT_CLEAN_RATIO = 0.68
_SUSPECT_FRAGMENT_RATIO = 0.22
_SUSPECT_VERTICAL_RATIO = 0.15
_SUSPECT_VERTICAL_CLEAN_RATIO = 0.80
_SEPARATOR_TOKENS = frozenset({"•", "·", "–", "—", "-", "&"})
_OUTER_PUNCTUATION = ".,;:?!'\"’‘“”()[]{}-–—/*$£¥€%+"
_CURRENCY_WRAPPER_PUNCTUATION = ".,;:?!'\"’‘“”()[]{}/*"
_INTERNAL_WORD_PUNCT_RE = re.compile(r"[-'’]")
_NUMERIC_TOKEN_RE = re.compile(
    r"[+\-\u2212]?(?:[A-Z]{1,2})?[$£¥€]\d[\d,./:%–—-]*"
    r"|[+\-\u2212]?\d[\d,./:%–—-]*"
    r"|\d+(?:[sS]|[sS][tT]|[nN][dD]|[rR][dD]|[tT][hH])"
    r"|[A-Z]{1,2}[$£¥€]"
)
_SCRIPT_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x00AA, 0x00AA, "LATIN"),
    (0x00BA, 0x00BA, "LATIN"),
    (0x00C0, 0x02AF, "LATIN"),
    (0x1D00, 0x1DBF, "LATIN"),
    (0x1E00, 0x1EFF, "LATIN"),
    (0x2C60, 0x2C7F, "LATIN"),
    (0xA720, 0xA7FF, "LATIN"),
    (0xAB30, 0xAB6F, "LATIN"),
    (0xFB00, 0xFB06, "LATIN"),
    (0x0370, 0x03FF, "GREEK"),
    (0x1F00, 0x1FFF, "GREEK"),
    (0x0400, 0x052F, "CYRILLIC"),
    (0x1C80, 0x1C8F, "CYRILLIC"),
    (0x2DE0, 0x2DFF, "CYRILLIC"),
    (0xA640, 0xA69F, "CYRILLIC"),
    (0x0590, 0x05FF, "HEBREW"),
    (0xFB1D, 0xFB4F, "HEBREW"),
    (0x0600, 0x06FF, "ARABIC"),
    (0x0750, 0x077F, "ARABIC"),
    (0x08A0, 0x08FF, "ARABIC"),
    (0xFB50, 0xFDFF, "ARABIC"),
    (0xFE70, 0xFEFF, "ARABIC"),
    (0x0900, 0x097F, "DEVANAGARI"),
    (0xA8E0, 0xA8FF, "DEVANAGARI"),
    (0x0E00, 0x0E7F, "THAI"),
    (0x1100, 0x11FF, "CJK"),
    (0x2E80, 0x2FDF, "CJK"),
    (0x3005, 0x3007, "CJK"),
    (0x3040, 0x309F, "CJK"),
    (0x30A0, 0x30FF, "CJK"),
    (0x3100, 0x31BF, "CJK"),
    (0x31F0, 0x31FF, "CJK"),
    (0x3400, 0x4DBF, "CJK"),
    (0x4E00, 0x9FFF, "CJK"),
    (0xA960, 0xA97F, "CJK"),
    (0xAC00, 0xD7FF, "CJK"),
    (0xF900, 0xFAFF, "CJK"),
    (0xFF66, 0xFFDC, "CJK"),
    (0x1B000, 0x1B16F, "CJK"),
    (0x20000, 0x3FFFF, "CJK"),
)


@dataclass(frozen=True)
class PageSelection:
    """One-based inclusive page selection. No end means the whole PDF."""

    start: int = 1
    end: int | None = None

    @classmethod
    def parse(cls, value: str | None) -> "PageSelection":
        """Parse a one-based page number or inclusive range, defaulting to all pages."""
        if value is None:
            return cls()
        match = re.fullmatch(r"([0-9]+)(?:-([0-9]+))?", value)
        if match is None:
            raise ValueError("Use --pages N or N-M with one-based page numbers.")
        start = int(match[1])
        end = int(match[2] or match[1])
        if start < 1 or end < start:
            raise ValueError("Use --pages N or N-M with one-based page numbers in ascending order.")
        return cls(start, end)

    def page_numbers(self, total_pages: int) -> range:
        """Expand the selection and reject pages outside this document."""
        end = self.end if self.end is not None else total_pages
        if end > total_pages:
            raise ValueError(
                f"Requested pages {self.start}-{end}, but the PDF has only {total_pages} pages."
            )
        return range(self.start, end + 1)


@dataclass(frozen=True)
class PdfInput:
    path: Path
    total_pages: int | None = None
    error: str | None = None
    source_name: str | None = None


def count_characters(text: str) -> int:
    """Count non-whitespace characters in embedded text, before formatting."""
    return sum(not character.isspace() for character in text)


def page_ranges(numbers: Iterable[int]) -> list[list[int]]:
    """Merge ascending physical page numbers into inclusive ranges."""
    ranges = []
    for number in numbers:
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    return ranges


def format_page_ranges(ranges: list[list[int]]) -> str:
    """Format inclusive physical page ranges for display."""
    return ", ".join(str(start) if start == end else f"{start}-{end}" for start, end in ranges)


def _span_on_page(span: dict, page_rect: pymupdf.Rect) -> bool:
    """Return whether a span bounding box intersects or lies within page_rect."""
    box = pymupdf.Rect(span["bbox"])
    if box.intersects(page_rect):
        return True
    if not box.is_empty or box.x0 > box.x1 or box.y0 > box.y1:
        return False
    return (
        box.x1 >= page_rect.x0
        and box.x0 <= page_rect.x1
        and box.y1 >= page_rect.y0
        and box.y0 <= page_rect.y1
    )


def page_text_blocks(page: pymupdf.Page, *, flags: int = TEXT_DICT_FLAGS) -> list[dict]:
    """Read unclipped text blocks, keeping spans intersecting or inside page.rect.

    Any span touching page.rect is retained whole so overflowing on-page lines are
    not truncated; as a trade-off, an edge-overlapping bleed span that crosses into
    page.rect is also retained. Zero-area on-page spans are preserved while inverted
    or off-page spans are excluded.
    """
    page_rect = page.rect
    blocks = []
    for block in page.get_text("dict", flags=flags, clip=pymupdf.INFINITE_RECT())["blocks"]:
        lines = []
        for line in block.get("lines", ()):
            spans = [span for span in line["spans"] if _span_on_page(span, page_rect)]
            if spans:
                lines.append({**line, "spans": spans})
        if lines:
            blocks.append({**block, "lines": lines})
    return blocks


def _is_letter(char: str) -> bool:
    """Return whether char is a Unicode letter or ideographic zero (U+3007)."""
    return char == "\u3007" or unicodedata.category(char).startswith("L")


def _script_family(char: str) -> str:
    """Map an alphabetic or CJK-letter character to its Unicode script family."""
    code = ord(char)
    if 0x0041 <= code <= 0x005A or 0x0061 <= code <= 0x007A:
        return "LATIN"
    for start, end, family in _SCRIPT_RANGES:
        if start <= code <= end:
            return family
    return "OTHER"


def _tokenize_line(text: str) -> list[str]:
    """Split line text on whitespace and CJK/full-width punctuation, dropping separators."""
    cleaned = "".join(
        " "
        if char.isspace() or (ord(char) >= 0x3000 and unicodedata.category(char).startswith("P"))
        else char
        for char in text
    )
    return [token for token in cleaned.split() if token not in _SEPARATOR_TOKENS]


def _strip_trailing_footnote_digits(core: str) -> tuple[str, int]:
    """Strip up to two trailing ASCII footnote digits from a word token."""
    stripped = 0
    end = len(core)
    while end > 0 and "0" <= core[end - 1] <= "9" and stripped < 2:
        end -= 1
        stripped += 1
    return core[:end], stripped


def _is_clean_word(core: str) -> bool:
    """Return whether core is a clean single-script non-CJK alphabetic word."""
    stem, trailing_digits = _strip_trailing_footnote_digits(core)
    parts = _INTERNAL_WORD_PUNCT_RE.split(stem)
    if not all(parts):
        return False
    scripts: set[str] = set()
    letter_count = 0
    for char in "".join(parts):
        if unicodedata.category(char).startswith("M"):
            continue
        if not _is_letter(char):
            return False
        scripts.add(_script_family(char))
        letter_count += 1
    if len(scripts) != 1 or "CJK" in scripts:
        return False
    if letter_count == 1:
        return trailing_digits == 0 and stem.lower() in {"a", "i"}
    return letter_count >= 2


def _is_clean_cjk_token(core: str) -> bool:
    """Return whether core is a clean CJK-family token with optional numeric notation."""
    has_cjk = False
    for char in core:
        if _is_letter(char):
            if _script_family(char) != "CJK":
                return False
            has_cjk = True
        elif not (
            unicodedata.category(char).startswith("M")
            or char.isdigit()
            or char in {".", ",", "%", "％"}
        ):
            return False
    return has_cjk


def _is_clean_token(token: str) -> bool:
    """Return whether an evaluated token looks like clean text or numerical data."""
    currency_core = token.strip(_CURRENCY_WRAPPER_PUNCTUATION)
    if currency_core and _NUMERIC_TOKEN_RE.fullmatch(currency_core):
        return True
    core = token.strip(_OUTER_PUNCTUATION)
    if not core:
        return False
    if _NUMERIC_TOKEN_RE.fullmatch(core):
        return True
    return _is_clean_word(core) or _is_clean_cjk_token(core)


def _is_corrupt_char(char: str) -> bool:
    """Return whether char is U+FFFD, Private Use (Co), or non-whitespace control (Cc)."""
    if char == "\ufffd":
        return True
    if char.isspace():
        return False
    return unicodedata.category(char) in {"Co", "Cc"}


def _is_fragment_token(token: str) -> bool:
    """Return whether token is an isolated single-character fragment."""
    if len(token) != 1:
        return False
    if token.isdigit() or token.lower() in {"a", "i"}:
        return False
    return not (_is_letter(token) and _script_family(token) == "CJK")


def _collect_page_metrics(blocks: list[dict]) -> dict[str, int]:
    """Collect line-level character and token metrics from on-page text blocks."""
    metrics = {
        "corrupt_chars": 0,
        "corrupt_lines": 0,
        "vertical_chars": 0,
        "evaluated_tokens": 0,
        "clean_tokens": 0,
        "fragment_tokens": 0,
    }
    lines = (line for block in blocks for line in block["lines"])
    for line in lines:
        line_text = "".join(span["text"] for span in line["spans"])
        line_corrupt = sum(_is_corrupt_char(char) for char in line_text)
        if line_corrupt:
            metrics["corrupt_chars"] += line_corrupt
            metrics["corrupt_lines"] += 1
        dx, dy = line.get("dir", (1.0, 0.0))
        if abs(dy) > abs(dx):
            metrics["vertical_chars"] += count_characters(line_text)
        tokens = _tokenize_line(line_text)
        metrics["evaluated_tokens"] += len(tokens)
        metrics["clean_tokens"] += sum(_is_clean_token(token) for token in tokens)
        metrics["fragment_tokens"] += sum(_is_fragment_token(token) for token in tokens)
    return metrics


def _is_suspect_metrics(metrics: dict[str, int], non_whitespace_chars: int) -> bool:
    """Apply the four suspect-text thresholds to one page's collected metrics."""
    evaluated_tokens = metrics["evaluated_tokens"]
    if evaluated_tokens < _MIN_SUSPECT_TOKENS:
        return False
    corrupt = (
        metrics["corrupt_lines"] >= _MIN_CORRUPT_LINES
        and metrics["corrupt_chars"] / non_whitespace_chars >= _SUSPECT_CORRUPT_RATIO
    )
    clean_ratio = metrics["clean_tokens"] / evaluated_tokens
    fragmented = metrics["fragment_tokens"] / evaluated_tokens > _SUSPECT_FRAGMENT_RATIO
    degraded_vertical = (
        metrics["vertical_chars"] / non_whitespace_chars > _SUSPECT_VERTICAL_RATIO
        and clean_ratio < _SUSPECT_VERTICAL_CLEAN_RATIO
    )
    return corrupt or clean_ratio < _SUSPECT_CLEAN_RATIO or fragmented or degraded_vertical


def page_coverage(document: pymupdf.Document, pages: range) -> tuple[dict[int, int], dict]:
    """Measure selected-page character counts and suspect pages in one dict pass."""
    counts: dict[int, int] = {}
    suspect_pages: list[int] = []
    for number in pages:
        blocks = page_text_blocks(document[number - 1], flags=COVERAGE_DICT_FLAGS)
        count = sum(
            count_characters(span["text"])
            for block in blocks
            for line in block["lines"]
            for span in line["spans"]
        )
        counts[number] = count
        if count >= SPARSE_CHARACTER_LIMIT and _is_suspect_metrics(
            _collect_page_metrics(blocks), count
        ):
            suspect_pages.append(number)
    return counts, text_coverage(counts, suspect_pages)


def text_coverage(
    character_counts: dict[int, int],
    suspect_pages: Iterable[int] = (),
) -> dict:
    """Summarize text coverage and flag empty, sparse, or suspect embedded-text pages."""
    sparse_pages = []
    empty_pages = []
    warnings = []
    for number, count in sorted(character_counts.items()):
        if count == 0:
            empty_pages.append(number)
            warnings.append(f"Page {number} has no embedded text. Consider OCR.")
        elif count < SPARSE_CHARACTER_LIMIT:
            sparse_pages.append(number)
            warnings.append(
                f"Page {number} has sparse embedded text ({count} characters). Consider OCR."
            )
    excluded = set(empty_pages) | set(sparse_pages)
    suspect = sorted({
        number
        for number in suspect_pages
        if number in character_counts and number not in excluded
    })
    if suspect:
        formatted = format_page_ranges(page_ranges(suspect))
        label = "Page" if len(suspect) == 1 else "Pages"
        verb = "has" if len(suspect) == 1 else "have"
        warnings.append(
            f"{label} {formatted} {verb} suspect embedded text "
            "(possible rotated table or degraded OCR). Consider OCR."
        )
    return {
        "character_count": sum(character_counts.values()),
        "sparse_pages": sparse_pages,
        "empty_pages": empty_pages,
        "suspect_pages": suspect,
        "warnings": warnings,
    }


def open_pdf(path: Path) -> pymupdf.Document:
    """Open a readable PDF and return it to the caller to close."""
    document = pymupdf.open(path)
    if document.is_pdf and not document.needs_pass:
        return document
    error = "PDF is password protected." if document.is_pdf else "Input is not a PDF."
    document.close()
    raise RuntimeError(error)


def preflight_pdfs(paths: list[Path], selection: PageSelection) -> list[PdfInput]:
    """Check the selection against each readable PDF before document processing."""
    inputs = []
    for path in paths:
        try:
            with open_pdf(path) as document:
                total_pages = len(document)
        except PDF_READ_ERRORS as error:
            inputs.append(PdfInput(path, error=str(error)))
            continue
        try:
            selection.page_numbers(total_pages)
        except ValueError as error:
            raise ValueError(f"{path}: {error}") from error
        inputs.append(PdfInput(path, total_pages=total_pages))
    return inputs


def inspect_pdf(path: Path, selection: PageSelection) -> dict:
    """Report selected-page text coverage without writing files or using OCR."""
    with open_pdf(path) as document:
        pages = selection.page_numbers(len(document))
        _, coverage = page_coverage(document, pages)
        return {
            "input": str(path),
            "status": "completed",
            "page_count": len(pages),
            "total_pages": len(document),
            **coverage,
        }
