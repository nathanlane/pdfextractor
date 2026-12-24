"""Preview and save verified normalization of local Markdown."""

from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
import errno
from functools import cache
from itertools import accumulate, zip_longest
from pathlib import Path
import re
from string import punctuation
import unicodedata

from ftfy import TextFixerConfig, fix_encoding_and_explain
from ftfy.badness import is_bad

from pdfextractor import outputs, pdf, word_join


_PAGE = re.compile(r" {0,3}<!-- page: ([0-9]+) -->[ \t]*")
_EOL = re.compile(r"\r\n?")
_LINE = re.compile(r"([^\n\f]*)([\n\f]|$)")
# Eight repeated code units on either byte parity provide evidence of misdecoding.
_ALTERNATING_NULS = re.compile(rb"(?:(?<!\x00)\x00[^\x00]){8}|(?:[^\x00]\x00(?!\x00)){8}")
# A NUL at any fixed phase recurs across eight units, excluding all-NUL padding units.
_PERIOD_FOUR_NULS = re.compile(
    rb"(?:(?!\x00{4})\x00...){8}|(?:(?!\x00{4}).\x00..){8}|"
    rb"(?:(?!\x00{4})..\x00.){8}|(?:(?!\x00{4})...\x00){8}",
    re.DOTALL,
)
_UTF_SIGNATURES = (b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")
_FENCE = re.compile(r"`{3,}|~{3,}")
_HEADING = re.compile(r"#{1,6}(?:[ \t]|$)")
_LIST_OR_QUOTE = re.compile(r">|(?:[-+*]|[0-9]{1,9}[.)])(?:[ \t]|$)")
_SETEXT = re.compile(r"(?:=+|-+)[ \t]*$")
_THEMATIC = re.compile(r"(?:(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}|(?:-[ \t]*){3,})$")
_DEFINITION = re.compile(r"\[[^\]]+\]:")
_HTML_BLOCK = re.compile(
    r"</?(?:address|article|aside|blockquote|div|figure|h[1-6]|hr|ol|p|pre|"
    r"script|section|style|table|textarea|ul)(?=[\s/>]|$)", re.I,
)
_HTML_ATTRIBUTES = r"""(?:\s+(?:[^<>"']|"[^"]*"|'[^']*')*?)?"""
_HTML_OPEN = re.compile(rf"<([a-z][\w-]*){_HTML_ATTRIBUTES}>[ \t]*$", re.I)
_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
_INLINE = re.compile(
    r"(?<!`)(?P<ticks>`+)(?!`)[\s\S]*?(?<!`)(?P=ticks)(?!`)|"
    r"\\\([\s\S]*?\\\)|\\\[[\s\S]*?\\\]|"
    r"\\[^\w\s]|"  # Escaped punctuation includes pipes that cannot start a table.
    r"(?<!\$)(?P<dollars>[$]{1,2})(?![\s$])[\s\S]*?(?<![\s$])(?P=dollars)(?!\$)|"
    r"!?\[(?:[^\[\]]|\[[^\[\]]*\])*\]"
    r"(?:\((?:[^()]|\([^()]*\))*\)|\[[^\]]*\])?|"
    r"(?<!\w)@[\w][\w:./-]*|"
    r"\([A-Z][^()\n]*[, ]\s*[12][0-9]{3}[a-z]?(?:[^()\n]*)\)|"
    r"<!--[\s\S]*?-->|"
    rf"<(?P<tag>[a-zA-Z][\w:-]*){_HTML_ATTRIBUTES}>[\s\S]*?</(?P=tag)\s*>|"
    rf"</?[a-zA-Z][\w:-]*{_HTML_ATTRIBUTES}/?>|"
    r"<[^<>\n]+>|"
    r"(?<![\w+.-])(?:[a-zA-Z][\w+.-]*://|mailto:|www\.)[^\s<>]+|"
    r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]+);|"
    r"(?P<unclear>`+|\[|<(?:[a-zA-Z/!])|[$]{1,2}(?=[^\d\s$]))",
)
_TABLE_RULE = re.compile(r":?-+:?")
_NOTICE_START = "This content downloaded from"
_NOTICE_END = "All use subject to https://about.jstor.org/terms"
_NOTICE_PADDING = re.compile(r"(\0+)([^\0]+)(\0+)")
_NOTICE_PAYLOAD = re.compile(
    r"[ \t]*(?:[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+|[0-9A-Fa-f]*:[0-9A-Fa-f:]+)[ \t]+"
    r"(?:on[ \t]+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),[ \t]+(?:0?[1-9]|[12][0-9]|3[01])[ \t]+"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[ \t]+[0-9]{4}[ \t]+"
    r"|[0-9]{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])[T \t])"
    r"(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?[ \t]+UTC"
)
_ENCODING_CONFIG = TextFixerConfig(
    restore_byte_a0=False, replace_lossy_sequences=False,
    decode_inconsistent_utf8=False, fix_c1_controls=False,
)
_LATIN_LETTER_NAMES = ("LATIN CAPITAL LETTER ", "LATIN SMALL LETTER ", "LATIN LETTER ")
_LIGATURES = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"}
_DELIMITERS = re.compile(r"\*+|_+|~{2,}")
_HARD_BREAK = re.compile(r"(?: {2,}|\\+)\Z")
_SIGN = r"[+\-−]"
_CURRENCY = r"[$€£¥₹₩₽]"
_AMOUNT = (
    rf"(?:{_SIGN}[ \t]*{_CURRENCY}?|{_CURRENCY}[ \t]*{_SIGN}?)?[ \t]*"
    r"(?:\d+(?:[.,'’\u00a0\u202f]\d+)*|[.,]\d+)"
    rf"(?:[eE^]{_SIGN}?\d+)?(?: ?[%‰]| ?{_CURRENCY})?"
)
_NUMBER = re.compile(rf"{_AMOUNT}(?:[ \t]*[-−‐–—]{_AMOUNT})?")
_LINE_SPLIT = re.compile(r"[^\W\d_][-‐\u00ad¬]$")
_INLINE_SPLIT = re.compile(r"[^\W\d_][\u00ad¬] (?=[^\W\d_])")

_REASONS = {
    "initial_bom": "Removed the initial UTF-8 BOM.",
    "line_ending": "Converted CRLF or lone CR to LF.",
    "encoding": "Recovered reversible encoding damage.",
    "nfc": "Normalized Latin letters and combining marks to NFC.",
    "padding": "Removed paired padding.",
    "ligature": "Expanded a Latin ligature.",
    "encoding_inconsistent": "Encoding skipped because the span has no consistent repair.",
    "encoding_inverse": "Encoding skipped because the proposal could not be reversed.",
    "encoding_operation": "Encoding skipped because the proposal uses an unsupported operation.",
    "encoding_control": "Encoding skipped because the proposal introduces a control or replacement character.",
    "encoding_punctuation": "Encoding skipped because the proposal changes ASCII punctuation.",
    "encoding_markup": "Encoding skipped because the proposal changes markup interpretation.",
    "nul": "NUL remains.",
    "control": "Unexpected control character remains.",
    "internal_bom": "Internal BOM remains.",
    "replacement_character": "Literal U+FFFD remains.",
    "zero_width": "Zero-width character remains.",
    "protected_ligature": "Ligature in protected text remains.",
    "suspicious_split": "Possible word split remains.",
    "visible_hyphen_split": "Visible-hyphen split remains.",
    "word_join": "Verified a word join against the source PDF.",
    "missing_markers": "Repair skipped because there are no physical page markers.",
    "uncertain_page": "Repair skipped because the physical page is uncertain.",
    "missing_source": "Repair skipped because there is no source PDF.",
    "hyphenated_spelling": "Repair skipped because an intact spelling has a hyphen at the same split.",
    "intact_count_0": "Repair skipped because there are no intact spellings.",
    "intact_count_1": "Repair skipped because there is only one intact spelling.",
    "intact_count_2": "Repair skipped because there are only two intact spellings.",
    "missing_context": "Repair skipped because an intact neighboring word is missing.",
    "pdf_page_unavailable": "Repair skipped because the marked PDF page is unavailable.",
    "pdf_no_text": "Repair skipped because the PDF page has no usable embedded text.",
    "pdf_disagreement": "Repair skipped because the PDF text does not match the required words.",
    "pdf_ambiguous_text": "Repair skipped because the PDF text has competing matches.",
    "pdf_visible_hyphen": "Repair skipped because the PDF shows a visible hyphen.",
    "pdf_ambiguous_layout": "Repair skipped because the PDF line layout is ambiguous.",
}


@dataclass(frozen=True)
class Edit:
    rule: str
    start: int
    expected: str
    replacement: str
    line: int
    page: int | None = None


@dataclass
class Line:
    text: str
    start: int
    number: int
    separator: str
    page: int | None = None
    kind: str = ""
    inline: list[tuple[int, int]] = field(default_factory=list)
    inline_starts: int = 0


@dataclass
class CleanReport:
    input: str
    destination: str | None
    status: str = "planned"
    changed: bool | None = None
    verified: bool = False
    published: bool = False
    counts: dict[str, int] = field(default_factory=dict)
    coverage: dict[str, int] = field(default_factory=dict)
    findings: list[dict] = field(default_factory=list)
    error: str | None = None
    verified_joins: int = 0


def _verification_error(reason: str, location: Line | Edit) -> ValueError:
    number = location.number if isinstance(location, Line) else location.line
    page = f", page {location.page}" if location.page is not None else ""
    return ValueError(f"Verification failed: {reason} at line {number}{page}.")


def _edit_location(text: str, edit: Edit) -> Line | Edit:
    # Transport edits may fail before their page provenance has been assigned.
    normalized = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    prefix = text[:edit.start].removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = _classify(normalized)
    index = bisect_right([line.start for line in lines], len(prefix)) - 1
    return lines[index] if index >= 0 else edit


def _decode(data: bytes) -> str:
    if data.startswith(_UTF_SIGNATURES):
        raise ValueError("Decoding failed: UTF-16 or UTF-32 signature.")
    if _ALTERNATING_NULS.search(data):
        raise ValueError("Decoding failed: sustained alternating NUL bytes.")
    if _PERIOD_FOUR_NULS.search(data):
        raise ValueError("Decoding failed: sustained period-4 NUL bytes.")
    try:
        return data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise ValueError(f"Decoding failed: invalid UTF-8 at byte {error.start + 1}.") from None


def _transport_edits(text: str) -> list[Edit]:
    edits = [Edit("initial_bom", 0, "\ufeff", "", 1)] if text.startswith("\ufeff") else []
    previous = 0
    line = 1
    for match in _EOL.finditer(text):
        line += text.count("\n", previous, match.start())
        edits.append(Edit("line_ending", match.start(), match[0], "\n", line))
        previous = match.end()
        line += 1
    return edits


def _apply(text: str, edits: list[Edit]) -> str:
    pieces = []
    cursor = 0
    for edit in sorted(edits, key=lambda edit: edit.start):
        if edit.start < cursor:
            raise _verification_error(f"overlapping edits ({edit.rule})", _edit_location(text, edit))
        end = edit.start + len(edit.expected)
        if not edit.expected or text[edit.start:end] != edit.expected:
            raise _verification_error(f"edit replay ({edit.rule})", _edit_location(text, edit))
        pieces.extend((text[cursor:edit.start], edit.replacement))
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _physical_lines(text: str) -> list[Line]:
    lines = []
    number = 1
    for match in _LINE.finditer(text):
        if not match[0]:
            break
        body, separator = match.groups()
        lines.append(Line(body, match.start(), number, separator))
        number += separator == "\n"
    return lines


def _literal_end(text: str) -> re.Pattern | None:
    if fence := _FENCE.match(text):
        return re.compile(rf"^ {{0,3}}{fence[0][0]}{{{len(fence[0])},}}[ \t]*$")
    for opening, closing in (
        ("<!--", "-->"), ("<?", "?>"), ("<![CDATA[", "]]>"),
        ("$$", "$$"), ("\\[", "\\]"),
    ):
        if text.startswith(opening) and closing not in text[len(opening):]:
            return re.compile(re.escape(closing))
    if (tag := _HTML_OPEN.fullmatch(text)) and tag[1].lower() not in _VOID_TAGS and not text.endswith("/>"):
        return re.compile(rf"</{re.escape(tag[1])}\s*>", re.I)
    if tag := re.match(r"<(pre|script|style|textarea)(?=[\s>])", text, re.I):
        closing = re.compile(rf"</{tag[1]}\s*>", re.I)
        if not closing.search(text):
            return closing
    return None


def _block_kind(text: str) -> str:
    if _HEADING.match(text) or _THEMATIC.fullmatch(text):
        return "heading"
    if _LIST_OR_QUOTE.match(text):
        return "container"
    if _DEFINITION.match(text):
        return "definition"
    if text.startswith(("<!--", "<!", "<?")) or _HTML_BLOCK.match(text):
        return "html"
    if text.startswith(("$$", "\\[")):
        return "math"
    return ""


def _classify_blocks(lines: list[Line]) -> None:
    page = None
    literal_end = None
    continuation = ""
    for index, line in enumerate(lines):
        text = line.text.lstrip(" ")
        if literal_end is not None:
            line.kind = "literal"
            if literal_end.search(line.text):
                literal_end = None
        elif marker := _PAGE.fullmatch(line.text):
            # Physical page numbers come only from an explicit marker.
            page = int(marker[1]) if len(marker[1]) < 100 else None
            line.kind = "marker"
        elif text.startswith("\t") or line.text.startswith("    "):
            line.kind = "code"
        elif literal_end := _literal_end(text):
            line.kind = "literal"
        elif _SETEXT.fullmatch(text):
            line.kind = "heading"
            for previous_index in range(index - 1, -1, -1):
                previous = lines[previous_index]
                if previous.kind or previous.separator != "\n" or not previous.text.strip():
                    break
                previous.kind = "heading"
        else:
            line.kind = _block_kind(text)
            if not line.kind and line.text.strip():
                line.kind = continuation
        line.page = page
        continuation = line.kind if line.kind in {"container", "definition", "html"} else ""
        if line.separator == "\f":
            continuation = ""


def _classify_notices(lines: list[Line]) -> None:
    for index, line in enumerate(lines):
        if line.kind or line.inline or line.text.rstrip(" \t") != _NOTICE_START:
            continue
        notice = lines[index:index + 3]
        if (
            len(notice) == 3 and not notice[1].kind
            and notice[0].separator == notice[1].separator == "\n"
            and notice[2].text.rstrip(" \t") == _NOTICE_END and not notice[2].kind
        ):
            for row in notice:
                row.kind = "notice"


def _inline_ranges(paragraph: list[Line]) -> None:
    text = "\n".join(line.text for line in paragraph)
    ranges = []
    for match in _INLINE.finditer(text):
        if match["unclear"]:
            for line in paragraph:
                line.kind = "ambiguous"
            return
        ranges.append((match.start(), match.end()))
    offset = 0
    span = 0
    for line in paragraph:
        end = offset + len(line.text)
        while span < len(ranges) and ranges[span][0] < end:
            start, stop = ranges[span]
            if stop > offset:
                line.inline.append((max(start, offset) - offset, min(stop, end) - offset))
                line.inline_starts += start >= offset
            if stop > end:
                break
            span += 1
        offset = end + 1


def _table_cells(line: Line) -> list[str]:
    # Ignore pipes hidden inside inline constructs, but keep the cell nonempty.
    body = line.text
    for start, end in reversed(line.inline):
        body = body[:start] + "x" + body[end:]
    if "|" not in body:
        return []
    return [cell.strip() for cell in body.strip().removeprefix("|").removesuffix("|").split("|")]


def _classify_region(lines: list[Line]) -> None:
    """Find inline spans and tables within a single marked or unmarked region."""
    uncertain_table = False
    paragraph = []
    for line in lines:
        if line.text.strip() and not line.kind:
            paragraph.append(line)
            if line.separator != "\f":
                continue
        if paragraph:
            uncertain_table |= _classify_paragraph(paragraph)
            paragraph = []
    if paragraph:
        uncertain_table |= _classify_paragraph(paragraph)
    if uncertain_table:
        for line in lines:
            if line.text.strip() and line.kind != "marker":
                line.kind = "uncertain_table"


def _classify_paragraph(lines: list[Line]) -> bool:
    _inline_ranges(lines)
    cells = [_table_cells(line) for line in lines]
    if not any(cells):
        return False
    # A definite table is a header, matching separator and contiguous rows.
    width = len(cells[0])
    if (
        len(cells) >= 2 and width and all(len(row) == width for row in cells)
        and all(_TABLE_RULE.fullmatch(cell) for cell in cells[1])
    ):
        for line in lines:
            line.kind = "table"
        return False
    return True


def _classify(text: str) -> list[Line]:
    lines = _physical_lines(text)
    _classify_blocks(lines)
    region = []
    for line in lines:
        if line.kind == "marker" or (region and region[-1].separator == "\f" and line.page is None):
            _classify_region(region)
            region = []
        region.append(line)
    _classify_region(region)
    _classify_notices(lines)
    return lines


def _editable_spans(line: Line) -> Iterator[tuple[int, int]]:
    """Yield character ranges between protected spans on an eligible line."""
    if line.kind:
        return
    start = 0
    for left, right in line.inline:
        if start < left:
            yield start, left
        start = right
    if start < len(line.text):
        yield start, len(line.text)


def _inverse_encoding(original: str, decoded: str, plan: list[tuple[str, str]]) -> bool:
    """Undo the codec steps in reverse order using strict conversions."""
    restored = decoded
    try:
        for operation, codec in reversed(plan):
            if operation == "decode" and isinstance(restored, str):
                restored = restored.encode(codec)
            elif operation == "encode" and isinstance(restored, bytes):
                restored = restored.decode(codec)
            else:
                return False
    except (UnicodeError, LookupError, TypeError):
        return False
    return restored == original


def _encoding_controls(text: str) -> Counter:
    """Count characters that an encoding proposal may not introduce."""
    return Counter(
        char for char in text
        if char in "\ufffd\u2028\u2029" or unicodedata.category(char) in {"Cc", "Cf", "Cs"}
    )


def _encoding_proposal(span: str) -> tuple[str, str]:
    """Give a reversible proposal or a content-free reason to skip it."""
    decoded, plan = fix_encoding_and_explain(span, _ENCODING_CONFIG)
    if decoded == span:
        return span, "encoding_inconsistent" if is_bad(span) else ""
    if any(operation not in {"encode", "decode"} for operation, _ in plan or ()):
        return span, "encoding_operation"
    if not plan or not _inverse_encoding(span, decoded, plan):
        return span, "encoding_inverse"
    if _encoding_controls(decoded) - _encoding_controls(span):
        return span, "encoding_control"
    if [char for char in span if char in punctuation] != [char for char in decoded if char in punctuation]:
        return span, "encoding_punctuation"
    return decoded, ""


def _encoding_edits(text: str, lines: list[Line]) -> tuple[list[Edit], list[dict]]:
    """Propose at most one encoding edit for each contiguous editable line span."""
    edits = []
    skips = []
    for line in lines:
        for start, end in _editable_spans(line):
            span = line.text[start:end]
            if span.isascii():
                continue
            decoded, reason = _encoding_proposal(span)
            if reason:
                skips.append(_finding(reason, line.number, line.page, "prose", 1))
            elif decoded != span:
                edits.append(Edit("encoding", line.start + start, span, decoded, line.number, line.page))

    if not edits or not _encoding_changes_markup(text, lines, edits):
        return edits, skips

    # A conflicting proposal does not invalidate safe spans elsewhere.
    safe = []
    for edit in edits:
        trial = [*safe, edit]
        if _encoding_changes_markup(text, lines, trial):
            skips.append(_finding("encoding_markup", edit.line, edit.page, "prose", 1))
        else:
            safe.append(edit)
    return safe, skips


def _latin_nfc_changes(text: str) -> Iterator[tuple[int, int, str]]:
    """Yield NFC replacements for Latin letter clusters, keeping source offsets."""
    index = 0
    while index < len(text):
        char = text[index]
        start = index
        index += 1
        if not (
            unicodedata.category(char).startswith("L")
            and unicodedata.name(char, "").startswith(_LATIN_LETTER_NAMES)
            and not unicodedata.decomposition(char).startswith("<")
        ):
            continue
        while index < len(text) and unicodedata.category(text[index]).startswith("M"):
            index += 1
        cluster = text[start:index]
        normalized = unicodedata.normalize("NFC", cluster)
        if normalized != cluster:
            yield start, index, normalized


def _ligature_changes(text: str) -> Iterator[tuple[int, int, str]]:
    """Yield replacements for the five supported ligatures with their offsets."""
    for index, char in enumerate(text):
        if char in _LIGATURES:
            yield index, index + 1, _LIGATURES[char]


def _prose_edits(
    lines: list[Line], rule: str, changes: Callable[[str], Iterator[tuple[int, int, str]]],
) -> list[Edit]:
    """Map replacements inside editable prose to the current pass input."""
    edits = []
    for line in lines:
        for start, end in _editable_spans(line):
            span = line.text[start:end]
            if span.isascii():
                continue
            for left, right, replacement in changes(span):
                edits.append(Edit(
                    rule, line.start + start + left, span[left:right], replacement, line.number, line.page,
                ))
    return edits


def _padding_edits(lines: list[Line]) -> list[Edit]:
    """Find equal NUL runs around the payload of a terminal JSTOR notice."""
    edits = []
    marked = any(line.kind == "marker" for line in lines)
    for index, line in enumerate(lines):
        if line.kind != "notice" or line.text.rstrip(" \t") != _NOTICE_END:
            continue
        middle = lines[index - 1]
        padded = _NOTICE_PADDING.fullmatch(middle.text)
        if not padded or len(padded[1]) != len(padded[3]) or not _NOTICE_PAYLOAD.fullmatch(padded[2]):
            continue
        end = line
        following = index + 1
        while following < len(lines) and end.separator != "\f" and not lines[following].text.strip(" \t"):
            end = lines[following]
            following += 1
        if line.page is None:
            terminal = not marked and following == len(lines)
        else:
            terminal = following == len(lines) or end.separator == "\f" or lines[following].kind == "marker"
        if terminal:
            edits.append(Edit("padding", middle.start, middle.text, padded[2], middle.number, middle.page))
    return edits


def _apply_normalization(text: str, lines: list[Line], edits: list[Edit]) -> tuple[str, list[Line]]:
    """Apply a pass and carry N1 protection and locations to the new offsets."""
    if not edits:
        return text, lines
    changed = _apply(text, edits)
    updated = _physical_lines(changed)
    if len(updated) != len(lines):
        boundary_edit = next((
            edit for edit in sorted(edits, key=lambda edit: edit.start)
            if re.findall(r"[\n\f]", edit.expected) != re.findall(r"[\n\f]", edit.replacement)
        ), None)
        location = _edit_location(text, boundary_edit) if boundary_edit else _text_difference(lines, updated)
        raise _verification_error(f"{edits[0].rule} changed line boundaries", location)
    ordered = sorted(edits, key=lambda edit: edit.start)
    ends = [edit.start + len(edit.expected) for edit in ordered]
    shifts = list(accumulate((len(edit.replacement) - len(edit.expected) for edit in ordered), initial=0))
    for before, after in zip(lines, updated):
        after.number, after.page, after.kind = before.number, before.page, before.kind
        if before.kind:
            continue
        after.inline_starts = before.inline_starts
        for left, right in before.inline:
            start, end = before.start + left, before.start + right
            after.inline.append((
                start + shifts[bisect_right(ends, start)] - after.start,
                end + shifts[bisect_right(ends, end)] - after.start,
            ))
    return changed, updated


def _transform(text: str) -> tuple[str, list[list[Edit]], list[Line], list[dict]]:
    """Apply ordered passes, journaling each edit against that pass's input."""
    transport = _transport_edits(text)
    candidate = _apply(text, transport)
    lines = _classify(candidate)
    offsets = [line.start for line in lines]
    removed = 0
    for index, edit in enumerate(transport):
        location = bisect_right(offsets, edit.start - removed) - 1
        transport[index] = replace(edit, page=lines[location].page if location >= 0 else None)
        removed += len(edit.expected) - len(edit.replacement)

    encoding, skips = _encoding_edits(candidate, lines)
    candidate, lines = _apply_normalization(candidate, lines, encoding)
    nfc = _prose_edits(lines, "nfc", _latin_nfc_changes)
    candidate, lines = _apply_normalization(candidate, lines, nfc)
    padding = _padding_edits(lines)
    candidate, lines = _apply_normalization(candidate, lines, padding)
    ligatures = _prose_edits(lines, "ligature", _ligature_changes)
    candidate, lines = _apply_normalization(candidate, lines, ligatures)
    return candidate, [transport, encoding, nfc, padding, ligatures], lines, skips


def _repair_markers(lines: list[Line]) -> bool:
    """Validate the explicit physical page sequence for repair."""
    previous = 0
    for line in lines:
        if line.kind != "marker":
            continue
        if line.page is None or line.page == 0:
            raise ValueError(f"Invalid physical page marker at line {line.number}.")
        if line.page <= previous:
            raise ValueError(f"Duplicate or decreasing physical page marker at line {line.number}.")
        previous = line.page
    return previous > 0


def _repair_spans(text: str, lines: list[Line]) -> Iterator[tuple[int, int, int | None]]:
    """Provide editable runs within a paragraph and an explicitly marked page."""
    pending = None
    page = None
    previous = None
    for line in lines:
        if line.kind == "marker":
            page = line.page
        for left, right in _editable_spans(line):
            start, end = line.start + left, line.start + right
            if (
                pending is not None and previous is not None and pending[2] == page
                and left == 0 and not line.text[0].isspace()
                and start == pending[1] + 1 and text[pending[1]] == "\n"
                and not _HARD_BREAK.search(previous.text)
            ):
                pending = (pending[0], end, page)
            else:
                if pending is not None:
                    yield pending
                pending = (start, end, page)
        if line.separator == "\f":
            page = None
        previous = line
    if pending is not None:
        yield pending


def _comparison_key(text: str) -> str:
    """Use the same Latin NFC and ligature transformations for PDF text."""
    for start, end, replacement in reversed(list(_latin_nfc_changes(text))):
        text = text[:start] + replacement + text[end:]
    return text.translate(str.maketrans(_LIGATURES))


def _repair(
    text: str, lines: list[Line], read_page: Callable[[int], word_join.PdfPage | None] | None,
) -> tuple[list[Edit], list[dict], dict[str, int]]:
    marked = _repair_markers(lines)
    results, coverage = word_join.propose_joins(text, _repair_spans(text, lines), read_page, marked)
    offsets = [line.start for line in lines]
    edits = []
    skips = []
    for split, reason in results:
        line = lines[bisect_right(offsets, split.start) - 1]
        if reason:
            skips.append(_finding(reason, line.number, split.page, "prose", 1))
        else:
            separator = text[split.start:split.end]
            edits.append(Edit("word_join", split.start, separator, "", line.number, split.page))
    return edits, skips, coverage


def _repair_projection(text: str, lines: list[Line], edits: list[Edit]) -> list[Line]:
    """Keep each original line's audit location even when a join removes its LF."""
    if not edits:
        return lines
    fused = {edit.start + len(edit.expected) - 1 for edit in edits if edit.expected.endswith("\n")}
    marker_edits = [replace(edit, expected=edit.expected.removesuffix("\n")) for edit in edits]
    _, projected = _apply_normalization(text, lines, marker_edits)
    for before, after in zip(lines, projected):
        if before.start + len(before.text) in fused:
            after.separator = ""
    return projected


def _merge_repaired_lines(lines: list[Line]) -> list[Line]:
    """Project protected ranges for comparison with the reparsed candidate."""
    merged = []
    for line in lines:
        if merged and merged[-1].separator == "":
            previous = merged[-1]
            offset = len(previous.text)
            inline = [(start + offset, end + offset) for start, end in line.inline]
            merged[-1] = replace(
                previous, text=previous.text + line.text, separator=line.separator,
                inline=previous.inline + inline,
            )
        else:
            merged.append(line)
    return merged


def _verify_repairs(text: str, lines: list[Line], changed: str, edits: list[Edit]) -> list[Line]:
    """Check R1 deletion permissions and reparse with the surviving provenance."""
    if not edits:
        return lines
    spans = list(_repair_spans(text, lines))
    offsets = [start for start, _, _ in spans]
    line_offsets = [line.start for line in lines]
    for edit in sorted(edits, key=lambda edit: edit.start):
        position = bisect_right(offsets, edit.start) - 1
        line = lines[bisect_right(line_offsets, edit.start) - 1]
        if (
            position < 0 or edit.page is None or edit.page != spans[position][2]
            or edit.start + len(edit.expected) > spans[position][1]
            or edit.rule != "word_join" or edit.line != line.number
            or edit.expected not in word_join.JOIN_SEPARATORS or edit.replacement
        ):
            raise _verification_error("invalid word_join deletion", line)
    projected = _repair_projection(text, lines, edits)
    merged = _merge_repaired_lines(projected)
    observed = _classify(changed)
    if len(merged) != len(observed):
        raise _verification_error(
            "word_join changed unexpected line boundaries", _text_difference(merged, observed),
        )
    for expected, actual in zip(merged, observed):
        actual.number = expected.number
    _verify_structure(merged, observed, "word_join")
    if location := _first_difference(_breaks(lines), _breaks(projected)):
        raise _verification_error("word_join changed hard breaks", location)
    if location := _first_difference(_numbers(lines), _numbers(observed)):
        raise _verification_error("word_join changed ordered numeric expressions", location)
    if location := _inline_moved(merged, observed):
        raise _verification_error("word_join changed markup interpretation", location)
    return merged


def _protected(lines: list[Line], padding: dict[int, str] | None = None) -> list[tuple[Line, tuple]]:
    protected = []
    for line in lines:
        if line.kind:
            body = padding.get(line.start, line.text) if padding else line.text
            protected.append((line, (line.number, line.kind, body)))
        else:
            protected.extend((line, (line.number, "inline", line.text[start:end])) for start, end in line.inline)
    return protected


def _delimiter_flanking(line: Line) -> list[tuple[str, bool, bool]]:
    """Track the emphasis delimiters and whether they can open or close."""
    flanking = []
    for start, end in _editable_spans(line):
        for match in _DELIMITERS.finditer(line.text, start, end):
            before = line.text[match.start() - 1] if match.start() else " "
            after = line.text[match.end():match.end() + 1] or " "
            before_punct = before in punctuation or unicodedata.category(before).startswith("P")
            after_punct = after in punctuation or unicodedata.category(after).startswith("P")
            opens = not after.isspace() and (not after_punct or before.isspace() or before_punct)
            closes = not before.isspace() and (not before_punct or after.isspace() or after_punct)
            if match[0].startswith("_"):
                opens, closes = opens and (not closes or before_punct), closes and (not opens or after_punct)
            flanking.append((match[0], opens, closes))
    return flanking


def _first_difference(before: list[tuple[Line, tuple]], after: list[tuple[Line, tuple]]) -> Line | None:
    """Compare the same ordered values, retaining locations for diagnostics."""
    earlier = None
    for left, right in zip_longest(before, after):
        if left is None:
            return earlier or right[0]
        if right is None:
            return earlier or left[0]
        # A repeated value can hide an insertion or deletion on an earlier line.
        # Location differences help attribute a failure but do not cause one.
        if earlier is None and left[0].number != right[0].number:
            earlier = min(left[0], right[0], key=lambda line: line.number)
        if left[1] != right[1]:
            return earlier or min(left[0], right[0], key=lambda line: line.number)
    return None


def _text_difference(before: list[Line], after: list[Line]) -> Line:
    for left, right in zip_longest(before, after):
        if left is None:
            return before[-1] if before else right
        if right is None or (left.text, left.separator) != (right.text, right.separator):
            return left
    return Line("", 0, 1, "")


def _original_location(location: Line, before: list[Line], after: list[Line]) -> Line:
    # New protected spans, markers, or numbers may exist only in the candidate.
    return next((original for original, observed in zip(before, after) if location is observed), location)


def _markup_violation(
    before: list[Line], after: list[Line], padding: dict[int, str] | None = None,
) -> tuple[str, Line] | None:
    """Give a safe reason when the surrounding markup changes."""
    markers = [(line, (line.number, line.text)) for line in after if line.kind == "marker"]
    original_markers = [(line, (line.number, line.text)) for line in before if line.kind == "marker"]
    if location := _first_difference(original_markers, markers):
        return "page markers changed", location
    if location := _first_difference(_breaks(before), _breaks(after)):
        return "hard breaks changed", location
    if location := _first_difference(_protected(before, padding), _protected(after)):
        return "protected bytes changed", location
    if len(before) != len(after):
        return "markup interpretation changed", _text_difference(before, after)
    for left, right in zip(before, after):
        if (
            left.separator != right.separator
            or bool(left.text.strip()) != bool(right.text.strip())
            or _delimiter_flanking(left) != _delimiter_flanking(right)
        ):
            return "markup interpretation changed", left
    return None


def _inline_moved(projected: list[Line], observed: list[Line]) -> Line | None:
    """Compare ranges even when identical protected strings repeat on a line."""
    return next((
        expected for expected, actual in zip(projected, observed)
        if not expected.kind and expected.inline != actual.inline
    ), None)


def _encoding_changes_markup(text: str, lines: list[Line], edits: list[Edit]) -> bool:
    """Check the proposal in context while retaining the original permissions."""
    changed, projected = _apply_normalization(text, lines, edits)
    observed = _classify(changed)
    return bool(_markup_violation(lines, observed)) or _inline_moved(projected, observed) is not None


def _numbers(lines: list[Line]) -> list[tuple[Line, tuple]]:
    return [
        (line, (line.page, match[0].strip()))
        for line in lines
        for match in _NUMBER.finditer(line.text)
    ]


def _verify(
    text: str, candidate: str, journal: list[list[Edit]], *, repair: bool,
    read_page: Callable[[int], word_join.PdfPage | None] | None,
) -> None:
    # The journal and the permissions check must be independent of each other.
    # Encoding edits are not re-derived here: proposal-time inversion proves
    # reversibility, and the single fresh transform below checks rerun stability.
    baseline = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    baseline_lines = _classify(baseline)
    replayed = _apply(text, journal[0])
    if replayed != baseline:
        replayed_lines = _classify(replayed)
        _verify_structure(baseline_lines, replayed_lines, "N1 transport")
        raise _verification_error(
            "edit exceeds N1 transport changes", _text_difference(baseline_lines, replayed_lines),
        )

    for edit in sorted(journal[0], key=lambda edit: edit.start):
        if not _permitted_transport_edit(edit):
            raise _verification_error("edit exceeds N1 transport", _edit_location(text, edit))

    lines = classified = baseline_lines
    normalization = journal[1:-1] if repair else journal[1:]
    for rule, edits in zip(("encoding", "nfc", "padding", "ligature"), normalization, strict=True):
        if not edits:
            continue
        changed, projected = _apply_normalization(replayed, lines, edits)
        changed_lines = _classify(changed)
        compared = changed_lines
        padding = {}
        if rule == "padding":
            compared = changed_lines.copy()
            offsets = [line.start for line in lines]
            for edit in edits:
                index = bisect_right(offsets, edit.start) - 1
                if not _permitted_padding_edit(edit, lines, index):
                    continue
                padding[edit.start] = edit.replacement
                # Removing NULs can expose indented code. Compare the exact
                # surviving notice rows with their frozen N1 protection.
                for row in range(index - 1, index + 2):
                    before, after = classified[row], changed_lines[row]
                    if before.kind == "notice" and after.text == padding.get(before.start, before.text):
                        compared[row] = replace(after, kind="notice")
        _verify_structure(classified, compared, rule, padding)
        if rule == "padding":
            if len(padding) != len(edits):
                edit = min((edit for edit in edits if edit.start not in padding), key=lambda edit: edit.start)
                location = lines[bisect_right(offsets, edit.start) - 1]
                raise _verification_error("edit exceeds verified padding", location)
        else:
            _verify_prose_edits(lines, rule, edits)
        if location := _inline_moved(projected, changed_lines):
            raise _verification_error(f"{rule} changed markup interpretation", location)
        replayed, lines, classified = changed, projected, changed_lines

    if repair:
        changed = _apply(replayed, journal[-1])
        lines = _verify_repairs(replayed, lines, changed, journal[-1])
        replayed = changed
    if replayed != candidate:
        raise _verification_error(
            "edit replay disagrees with the candidate", _text_difference(lines, _classify(candidate)),
        )
    repeated, repeated_journal, repeated_lines, _ = _transform(candidate)
    if repair:
        edits, _, _ = _repair(repeated, repeated_lines, read_page)
        repeated_journal.append(edits)
        repeated = _apply(repeated, edits)
    if repeated != candidate:
        positions = {}
        for index, line in enumerate(repeated_lines):
            positions.setdefault((line.number, line.page), index)
        edit = min(
            (edit for edits in repeated_journal for edit in edits),
            key=lambda edit: (edit.line, positions.get((edit.line, edit.page), len(lines))),
            default=None,
        )
        if edit is None:
            raise _verification_error(
                "fresh rerun edit replay disagrees with the candidate", _text_difference(lines, _classify(repeated)),
            )
        index = positions.get((edit.line, edit.page), len(lines))
        location = lines[index] if index < len(lines) else edit
        # Removing an additional leading BOM can reveal the physical page marker.
        if location.page is None and edit.page is not None:
            location = replace(location, page=edit.page)
        raise _verification_error(f"a fresh rerun changes {edit.rule}", location)


def _verify_structure(
    before: list[Line], after: list[Line], rule: str, padding: dict[int, str] | None = None,
) -> None:
    if violation := _markup_violation(before, after, padding):
        reason, location = violation
        raise _verification_error(f"{rule}: {reason}", _original_location(location, before, after))
    if location := _first_difference(_numbers(before), _numbers(after)):
        raise _verification_error(
            f"{rule}: ordered numeric expressions changed", _original_location(location, before, after),
        )


def _verify_prose_edits(lines: list[Line], rule: str, edits: list[Edit]) -> None:
    """Check pass-relative ranges and their recorded original locations."""
    offsets = [line.start for line in lines]
    for edit in sorted(edits, key=lambda edit: edit.start):
        line = lines[bisect_right(offsets, edit.start) - 1]
        start = edit.start - line.start
        end = start + len(edit.expected)
        span_end = next(
            (right for left, right in _editable_spans(line) if left <= start < end <= right), None,
        )
        if span_end is None:
            raise _verification_error(f"{rule} edit touches protected bytes", line)
        if edit.rule != rule or edit.line != line.number or edit.page != line.page:
            raise _verification_error(f"invalid {rule} provenance", line)
        if rule == "nfc":
            following = line.text[end:end + 1] if end < span_end else ""
            if not _permitted_nfc_edit(edit, following):
                raise _verification_error("invalid nfc replacement", line)
        if rule == "ligature" and not _permitted_ligature_edit(edit):
            raise _verification_error("invalid ligature replacement", line)


def _permitted_transport_edit(edit: Edit) -> bool:
    if edit.rule == "initial_bom":
        return edit.start == 0 and edit.expected == "\ufeff" and not edit.replacement
    return edit.rule == "line_ending" and edit.expected in {"\r", "\r\n"} and edit.replacement == "\n"


def _permitted_nfc_edit(edit: Edit, following: str) -> bool:
    """Require NFC of one complete Latin-led cluster within the editable span."""
    first, *marks = edit.expected
    return (
        unicodedata.category(first).startswith("L")
        and unicodedata.name(first, "").startswith(_LATIN_LETTER_NAMES)
        and not unicodedata.decomposition(first).startswith("<")
        and all(unicodedata.category(mark).startswith("M") for mark in marks)
        and not (following and unicodedata.category(following[0]).startswith("M"))
        and edit.replacement == unicodedata.normalize("NFC", edit.expected)
        and edit.replacement != edit.expected
    )


def _permitted_ligature_edit(edit: Edit) -> bool:
    """Require the specified expansion of a single supported ligature."""
    return _LIGATURES.get(edit.expected) == edit.replacement


def _permitted_padding_edit(edit: Edit, lines: list[Line], index: int) -> bool:
    """Certify an exact, paired NUL removal on a terminal classified notice."""
    if not 0 < index < len(lines) - 1:
        return False
    first, middle, last = lines[index - 1:index + 2]
    if (
        edit.rule != "padding" or edit.start != middle.start or edit.expected != middle.text
        or edit.line != middle.number or edit.page != middle.page
        or any(line.kind != "notice" for line in (first, middle, last))
        or first.text.rstrip(" \t") != _NOTICE_START or last.text.rstrip(" \t") != _NOTICE_END
    ):
        return False
    padded = _NOTICE_PADDING.fullmatch(middle.text)
    if (
        not padded or len(padded[1]) != len(padded[3])
        or padded[2] != edit.replacement or not _NOTICE_PAYLOAD.fullmatch(padded[2])
    ):
        return False
    for following_index in range(index + 2, len(lines)):
        following = lines[following_index]
        if last.separator == "\f" or following.text.strip(" \t"):
            return middle.page is not None and (last.separator == "\f" or following.kind == "marker")
        last = following
    return middle.page is not None or not any(line.kind == "marker" for line in lines)


def _breaks(lines: list[Line]) -> list[tuple[Line, tuple]]:
    return [
        (line, (line.number, match[0])) for line in lines
        if line.separator == "\n" and (match := _HARD_BREAK.search(line.text))
    ]


def _coverage(lines: list[Line]) -> dict[str, int]:
    counts = dict(blocks_examined=0, eligible_spans=0, protected_blocks=0, protected_inline_spans=0)
    prior = None
    for line in lines:
        block = (line.page, line.kind) if line.text.strip() else None
        if block is not None and block != prior:
            counts["blocks_examined"] += 1
            counts["protected_blocks"] += bool(line.kind)
        prior = block if line.separator == "\n" else None
        if line.kind:
            continue
        counts["protected_inline_spans"] += line.inline_starts
        counts["eligible_spans"] += sum(
            bool(line.text[start:end].strip()) for start, end in _editable_spans(line)
        )
    counts["pages_examined"] = len({line.page for line in lines if line.page is not None})
    counts["pages_protected"] = len({
        line.page for line in lines
        if line.page is not None and (line.inline or line.kind not in {"", "marker"})
    })
    return counts


def _character_rule(char: str, protected: bool) -> str:
    if char in "\u00ad\u00ac":
        return ""
    if char == "\0":
        return "nul"
    if char == "\ufeff":
        return "internal_bom"
    if char == "\ufffd":
        return "replacement_character"
    category = unicodedata.category(char)
    if category == "Cc" and char != "\t":
        return "control"
    if (
        category == "Cf" or char in "\u034f\u180b\u180c\u180d\u180f"
        or "\ufe00" <= char <= "\ufe0f" or "\U000e0100" <= char <= "\U000e01ef"
    ):
        return "zero_width"
    if protected and char in _LIGATURES:
        return "protected_ligature"
    return ""


def _remaining(line: Line, repair: bool) -> Counter:
    counts = Counter()
    protected_area = "notice" if line.kind == "notice" else "protected"
    spans = iter(line.inline)
    start, end = next(spans, (0, 0))
    for index, char in enumerate(line.text):
        while end and index >= end:
            start, end = next(spans, (0, 0))
        protected = bool(line.kind) or start <= index < end
        if rule := _character_rule(char, protected):
            area = protected_area if protected else "prose"
            counts[rule, area] += 1

    splits = [(match.start(), "suspicious_split") for match in _INLINE_SPLIT.finditer(line.text)]
    if line.separator == "\n" and (match := _LINE_SPLIT.search(line.text)):
        rule = "visible_hyphen_split" if repair and match[0][-1] in "-‐" else "suspicious_split"
        splits.append((match.start(), rule))
    for position, rule in splits:
        protected = line.kind or any(start <= position < end for start, end in line.inline)
        area = protected_area if protected else "prose"
        counts[rule, area] += 1
    return counts


def _finding(rule: str, line: int, page: int | None, area: str, count: int) -> dict:
    entry = {"rule": rule, "line": line, "area": area, "count": count, "reason": _REASONS[rule]}
    if page is not None:
        entry["page"] = page
    return entry


def _audit(
    journal: list[list[Edit]], lines: list[Line], skips: list[dict], *, repair: bool,
) -> tuple[dict[str, int], list[dict]]:
    findings = [
        _finding(edit.rule, edit.line, edit.page, "transport", 1) for edit in journal[0]
    ]
    findings.extend(
        _finding(edit.rule, edit.line, edit.page, "notice" if edit.rule == "padding" else "prose", 1)
        for edits in journal[1:] for edit in edits
    )
    findings.extend(skips)
    for line in lines:
        for (rule, area), count in _remaining(line, repair).items():
            findings.append(_finding(rule, line.number, line.page, area, count))
    totals = Counter()
    for finding in findings:
        totals[finding["rule"]] += finding["count"]
    return dict(totals), findings


def clean_markdown(
    path: Path, *, repair: bool = False, source: Path | None = None,
    out: Path | None = None, dry_run: bool = False,
) -> CleanReport:
    """Normalize, optionally repair, and audit Markdown before publishing a fresh copy."""
    if source is not None and not repair:
        raise ValueError("--source requires --repair.")
    try:
        destination = outputs.plan_clean_destination(out, path) if out is not None else None
        if destination is not None and source is not None:
            outputs.plan_clean_destination(destination, source)
    except (OSError, RuntimeError) as error:
        raise ValueError("Could not check the intended destination. Choose a fresh local path.") from error
    report = CleanReport(str(path), str(destination) if destination is not None else None)
    try:
        if not path.is_file():
            raise OSError
        data = path.read_bytes()
    except OSError:
        report.status = "failed"
        report.error = "Could not read the input file."
        return report
    pdf_coverage = {}
    try:
        original = _decode(data)
        try:
            document = pdf.open_pdf(source) if source is not None else None
        except pdf.PDF_READ_ERRORS:
            raise ValueError("Could not open the source PDF for repair.") from None

        @cache
        def read_page(number: int) -> word_join.PdfPage | None:
            try:
                if not 1 <= number <= len(document):
                    return None
                return word_join.read_pdf_page(document[number - 1], _comparison_key)
            except pdf.PDF_READ_ERRORS:
                raise ValueError(f"Could not read source PDF page {number}.") from None

        with document if document is not None else nullcontext():
            source_page = read_page if document is not None else None
            normalized, journal, lines, skips = _transform(original)
            candidate = normalized
            if repair:
                joins, repair_skips, pdf_coverage = _repair(normalized, lines, source_page)
                journal.append(joins)
                skips.extend(repair_skips)
                candidate = _apply(normalized, joins)
            _verify(original, candidate, journal, repair=repair, read_page=source_page)
    except ValueError as error:
        report.status = "failed"
        report.error = str(error)
        return report

    report.verified = True
    report.changed = candidate != original
    report.coverage = {**_coverage(lines), **pdf_coverage}
    if repair:
        lines = _repair_projection(normalized, lines, joins)
        report.verified_joins = len(joins)
    report.counts, report.findings = _audit(journal, lines, skips, repair=repair)
    if destination is not None and not dry_run:
        try:
            outputs.publish_output(destination, candidate, overwrite=False, best_effort_cleanup=True)
        except FileExistsError:
            report.status = "failed"
            report.error = "Publication failed: a competing writer created the destination."
        except OSError as error:
            report.status = "failed"
            cause = error.__cause__ if isinstance(error.__cause__, OSError) else error
            category = type(cause).__name__
            if code := errno.errorcode.get(cause.errno):
                category += f" {code}"
            report.error = (
                f"Publication failed ({category}). "
                "Choose a writable local folder that supports hard links."
            )
        else:
            report.status = "completed"
            report.published = True
    return report
