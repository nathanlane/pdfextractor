"""Propose word joins from frozen prose and retained embedded PDF lines."""

from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import groupby
import unicodedata

import pymupdf

from pdfextractor.pdf import COVERAGE_DICT_FLAGS, count_characters, page_text_blocks


_DISCRETIONARY = "\u00ad¬"
_VISIBLE = "-‐‑"
_HYPHEN_KEYS = str.maketrans("‐‑", "--")
_APOSTROPHES = "'’"
_CONNECTORS = _DISCRETIONARY + _VISIBLE + _APOSTROPHES
_WORD_BOUNDARIES = str.maketrans({char: " " for char in _VISIBLE + _APOSTROPHES})
JOIN_SEPARATORS = frozenset(marker + space for marker in _DISCRETIONARY for space in " \n")


@dataclass(frozen=True)
class Token:
    start: int
    end: int
    text: str

    @property
    def stem(self) -> str:
        """Ignore enclosing apostrophes and a possessive ending for lookup."""
        word = self.text.strip(_APOSTROPHES)
        if word[-2:] in {"'s", "’s", "'S", "’S"}:
            return word[:-2]
        return word


@dataclass(frozen=True)
class Split:
    start: int
    end: int
    page: int | None
    left: str
    right: str
    before: str
    after: str


@dataclass(frozen=True)
class PdfLine:
    block: int
    text: str
    left: float
    right: float
    baseline: float
    height: float
    horizontal: bool


@dataclass(frozen=True)
class PdfPage:
    lines: list[PdfLine]
    characters: int


def _token_char(char: str) -> bool:
    category = unicodedata.category(char)
    return (
        char.isalnum() or char in _CONNECTORS + "_\ufffd"
        or category.startswith("M") or category == "Cf"
    )


def _tokens(text: str) -> Iterator[Token]:
    for is_token, group in groupby(enumerate(text), key=lambda item: _token_char(item[1])):
        if is_token:
            start, first = next(group)
            word = first + "".join(char for _, char in group)
            yield Token(start, start + len(word), word)


def _letter_run(text: str, *, latin: bool = False) -> bool:
    """Recognize letters with any attached combining marks."""
    if not text or not text[0].isalpha():
        return False
    return all(
        char.isalpha() and (not latin or unicodedata.name(char, "").startswith("LATIN "))
        or unicodedata.category(char).startswith("M")
        for char in text
    )


def _neighbors(words: list[str]) -> Iterator[tuple[int | None, int | None]]:
    """Find the nearest intact word strictly before and after each token."""
    after = [None] * len(words)
    nearest = None
    for index in range(len(words) - 1, -1, -1):
        after[index] = nearest
        if words[index]:
            nearest = index
    nearest = None
    for index, word in enumerate(words):
        yield nearest, after[index]
        if word:
            nearest = index


def _spelling_evidence(
    text: str, spans: Iterator[tuple[int, int, int | None]],
) -> tuple[list[tuple[Split, str, str]], Counter, set[str]]:
    """Index intact words and collect splits from the same editable snapshot."""
    candidates = []
    counts = Counter()
    competitors = set()
    for start, end, page in spans:
        prose = text[start:end]
        tokens = list(_tokens(prose))
        intact = [_intact_word(token) for token in tokens]
        splits = []
        for index, (left, right) in enumerate(zip(tokens, tokens[1:])):
            marker = left.text[-1]
            gap = prose[left.end:right.start]
            if marker not in _DISCRETIONARY + _VISIBLE or not gap.isspace():
                continue
            intact[index:index + 2] = ["", ""]
            prefix, suffix = left.text[:-1].lstrip(_APOSTROPHES), right.stem
            if (
                marker + gap in JOIN_SEPARATORS
                and _letter_run(prefix, latin=True) and _letter_run(suffix, latin=True)
                and right.text[0].islower()
            ):
                splits.append((index, prefix, suffix))

        for token, intact_word in zip(tokens, intact):
            if not intact_word:
                continue
            word = token.stem
            if _letter_run(word, latin=True):
                counts[word.casefold()] += 1
            else:
                hyphenated = word.translate(_HYPHEN_KEYS)
                parts = hyphenated.split("-")
                if len(parts) == 2 and all(_letter_run(part, latin=True) for part in parts):
                    competitors.add(hyphenated.casefold())

        neighbors = list(_neighbors(intact))
        for index, lookup_prefix, lookup_suffix in splits:
            before = neighbors[index][0]
            after = neighbors[index + 1][1]
            split = Split(
                start + tokens[index].end - 1, start + tokens[index + 1].start,
                page, tokens[index].text[:-1], tokens[index + 1].text,
                intact[before] if before is not None else "",
                intact[after] if after is not None else "",
            )
            candidates.append((split, lookup_prefix, lookup_suffix))
    return candidates, counts, competitors


def _intact_word(token: Token) -> str:
    """Find whole words for context, including contractions and other scripts."""
    word = token.text.strip(_APOSTROPHES)
    parts = word.translate(_WORD_BOUNDARIES).split(" ")
    return token.text if all(_letter_run(part) for part in parts) else ""


def read_pdf_page(
    page: pymupdf.Page, comparison_key: Callable[[str], str],
) -> PdfPage:
    """Read a physical page once and derive line geometry from retained spans."""
    lines = []
    characters = 0
    for block_number, block in enumerate(page_text_blocks(page, flags=COVERAGE_DICT_FLAGS)):
        for line in block["lines"]:
            spans = line["spans"]
            text = "".join(span["text"] for span in spans)
            characters += count_characters(text)
            text_spans = [span for span in spans if span["text"].strip()]
            geometry_spans = text_spans or spans
            bounds = [span["bbox"] for span in geometry_spans]
            height = max(box[3] - box[1] for box in bounds)
            horizontal = (
                bool(text_spans) and page.rotation == 0 and line["wmode"] == 0
                and abs(line["dir"][0] - 1) < 1e-5 and abs(line["dir"][1]) < 1e-5
                and all(right[0] - left[2] <= height for left, right in zip(bounds, bounds[1:]))
            )
            lines.append(PdfLine(
                block_number, comparison_key(text), min(box[0] for box in bounds),
                max(box[2] for box in bounds), geometry_spans[0]["origin"][1], height, horizontal,
            ))
    return PdfPage(lines, characters)


def _continuous(first: PdfLine, second: PdfLine) -> bool:
    """Require nearby baselines and margins as well as overlapping line extents."""
    height = max(first.height, second.height)
    return (
        first.block == second.block and first.horizontal and second.horizontal
        and max(first.left, second.left) < min(first.right, second.right)
        and 0 < second.baseline - first.baseline <= 2 * height
        and abs(first.left - second.left) <= height
    )


def _match(split: Split, page: PdfPage) -> str:
    """Return a safe reason code or an empty string for a unique local match."""
    if not page.characters:
        return "pdf_no_text"

    tokens = [(index, token) for index, line in enumerate(page.lines) for token in _tokens(line.text)]
    intact = [_intact_word(token) for _, token in tokens]
    for index, (_, token) in enumerate(tokens[:-1]):
        if token.text[-1] in _DISCRETIONARY:
            intact[index:index + 2] = ["", ""]
    neighbors = list(_neighbors(intact))
    match = None
    for index, ((left_line, left), (right_line, right)) in enumerate(zip(tokens, tokens[1:])):
        prefix = left.text
        if prefix and prefix[-1] in _DISCRETIONARY + _VISIBLE:
            prefix = prefix[:-1]
        before, after = neighbors[index][0], neighbors[index + 1][1]
        if (
            prefix != split.left or right.text != split.right or before is None or after is None
            or intact[before] != split.before or intact[after] != split.after
        ):
            continue
        if match is not None:
            return "pdf_ambiguous_text"
        match = left_line, left, right_line, right, tokens[before][0], tokens[after][0]

    if match is None:
        return "pdf_disagreement"
    left_line, left, right_line, right, before_line, after_line = match
    if left.text[-1] in _VISIBLE:
        return "pdf_visible_hyphen"
    first, second = page.lines[left_line], page.lines[right_line]
    if (
        right_line != left_line + 1 or first.text[left.end:].strip()
        or second.text[:right.start].strip()
        or any(
            not _continuous(page.lines[index], page.lines[index + 1])
            for index in range(before_line, after_line)
        )
        or any(
            line.block != first.block and first.baseline <= line.baseline <= second.baseline
            and line.left < max(first.right, second.right) and line.right > min(first.left, second.left)
            for line in page.lines
        )
    ):
        return "pdf_ambiguous_layout"
    return ""


def propose_joins(
    text: str,
    spans: Iterator[tuple[int, int, int | None]],
    read_page: Callable[[int], PdfPage | None] | None,
    marked: bool,
) -> tuple[list[tuple[Split, str]], dict[str, int]]:
    """Check each candidate and return its disposition and PDF coverage."""
    candidates, counts, competitors = _spelling_evidence(text, spans)
    examined = {}
    results = []
    for split, lookup_prefix, lookup_suffix in candidates:
        count = counts[(lookup_prefix + lookup_suffix).casefold()]
        if split.page is None:
            reason = "uncertain_page" if marked else "missing_markers"
        elif read_page is None:
            reason = "missing_source"
        elif f"{lookup_prefix}-{lookup_suffix}".casefold() in competitors:
            reason = "hyphenated_spelling"
        elif count < 3:
            reason = f"intact_count_{count}"
        elif not split.before or not split.after:
            reason = "missing_context"
        else:
            if split.page not in examined:
                examined[split.page] = read_page(split.page)
            page = examined[split.page]
            reason = "pdf_page_unavailable" if page is None else _match(split, page)
        results.append((split, reason))
    available = [page for page in examined.values() if page is not None]
    return results, {
        "pdf_pages_checked": len(available),
        "pdf_pages_with_text": sum(bool(page.characters) for page in available),
        "pdf_pages_without_text": sum(not page.characters for page in available),
        "pdf_pages_unavailable": len(examined) - len(available),
        "pdf_characters": sum(page.characters for page in available),
    }
