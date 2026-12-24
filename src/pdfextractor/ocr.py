"""Transcribe selected PDF pages and publish OCR results."""

import base64
from collections.abc import Callable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import replace
import json
import logging
from pathlib import Path
import re
import tempfile
import time

from openai import (
    APIStatusError, BadRequestError, NotFoundError, OpenAI, OpenAIError, UnprocessableEntityError,
)
from openai.types.chat import ChatCompletion
import pymupdf

from pdfextractor.ocr_usage import (
    UsageHttpClient, format_page_usage, format_usage, page_attempts,
    summarize_page_usage, summarize_usage,
)
from pdfextractor.outputs import (
    OutputFormat, OutputPlan, format_pages, preview_outputs, publish_document, publish_output,
)
from pdfextractor.pdf import (
    PDF_READ_ERRORS, count_characters, format_page_ranges, open_pdf, page_ranges,
)
from pdfextractor.settings import PROVIDERS, Settings


DEFAULT_PROMPT = (
    "Transcribe only the supplied PDF page faithfully. Preserve the original wording, numbers, "
    "citations, footnotes, headings and tables. Keep the reading order. "
    "Do not summarize, correct or invent text. Mark illegible "
    "text as [illegible]. Return only the transcription, with no commentary or enclosing code "
    "fence. Return empty text for an entirely blank page."
)
# Stops runaway replies. The longest real page in testing used 20,033 tokens,
# including hidden reasoning, so a lower limit risks cutting off dense pages.
MAX_OUTPUT_TOKENS = 65_536
PAGE_OUTCOMES = ("transcribed", "verified_blank", "failed", "unattempted")
DIAGNOSTIC_ID = re.compile(
    r"(?:gen-|chatcmpl-|req[-_])([A-Za-z0-9][A-Za-z0-9_-]{0,95})"
    r"|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
)
DIAGNOSTIC_LABELS = (
    ("http_status", "HTTP"),
    ("finish_reason", "finish reason"),
    ("request_id", "request ID"),
    ("generation_id", "generation ID"),
)
FINISH_REASONS = ("stop", "length", "content_filter", "tool_calls", "function_call", "error")
CANCELLATION_MESSAGE = "OCR cancelled by user."

# The SDK can log unvalidated response headers when OPENAI_LOG=debug.
# Suppress that record only while the shared OCR client submits a page.
_OCR_REQUEST = ContextVar("ocr_request", default=False)
logging.getLogger("openai._base_client").addFilter(
    lambda record: not (_OCR_REQUEST.get() and record.msg == "request_id: %s"),
)


class OCRError(ValueError):
    """A page failure safe to display to users."""

    def __init__(self, description: str, category: str = "local_error", **metadata: str | int) -> None:
        """Carry the safe description, failure category and diagnostic fields."""
        super().__init__(description)
        self.category = category
        self.metadata = metadata


def ocr_documents(
    plans: list[OutputPlan],
    transcribe_page: Callable[[pymupdf.Document, int], str],
    *,
    output_format: OutputFormat,
    page_markers: bool = True,
    no_clean: bool = False,
    overwrite: bool = False,
    progress: Callable[[str], None] | None = None,
) -> list[dict]:
    """Run an authorized set of OCR plans sequentially."""
    results = preview_outputs(plans)
    stop_reason = None
    for file_number, (plan, result) in enumerate(zip(plans, results, strict=True), 1):
        if result["status"] != "planned":
            continue
        pages = plan.pages
        assert pages is not None
        if stop_reason is not None:
            result.update(
                status="failed", error=f"OCR not attempted. {stop_reason}",
            )
            _record_page_outcomes(result, pages, {}, [], stop_reason)
            continue
        transcribed = {}
        failures = []
        usage_by_page = []
        first_error = None
        unattempted_reason = None
        started_at = None
        try:
            _report_progress(progress, f"Transcribing {file_number}/{len(plans)} {result['input']}")
            with open_pdf(plan.pdf.path) as document:
                for number in pages:
                    _report_progress(
                        progress, f"Transcribing {result['input']} page {number}/{document.page_count}",
                    )
                    if started_at is None:
                        started_at = time.monotonic_ns()
                    failure = _attempt_page(document, number, transcribe_page, transcribed, failures, usage_by_page)
                    if failure is None:
                        continue
                    description = failure["description"]
                    if failure["category"] == "authentication":
                        unattempted_reason = stop_reason = first_error = description
                        break
                    first_error = first_error or description
        except KeyboardInterrupt:
            unattempted_reason = stop_reason = first_error = CANCELLATION_MESSAGE
        except OCRError as error:
            unattempted_reason = str(error)
        except PDF_READ_ERRORS:
            unattempted_reason = "Could not read the PDF during OCR."
        first_error = first_error or unattempted_reason

        if first_error is not None:
            result.update(status="partial" if transcribed else "failed", error=first_error)
        else:
            result["status"] = "completed"
        _record_page_outcomes(result, pages, transcribed, failures, unattempted_reason)
        result["page_usage"] = usage_by_page
        result["character_count"] = sum(count_characters(text) for text in transcribed.values())
        result["word_count"] = sum(
            any(character.isalnum() for character in unit)
            for text in transcribed.values()
            for unit in text.split()
        )
        partial = result["status"] == "partial"
        if not transcribed or (partial and not result["character_count"]):
            result["elapsed_seconds"] = _elapsed_seconds(started_at)
            continue
        text = format_pages(transcribed, page_markers)
        saved_partial = None
        try:
            publish_document(
                plan, text, output_format=output_format, no_clean=no_clean,
                overwrite=overwrite, partial=partial,
            )
        except (KeyboardInterrupt, *PDF_READ_ERRORS, ValueError) as error:
            detail = str(error)
            if isinstance(error, KeyboardInterrupt):
                stop_reason = detail = CANCELLATION_MESSAGE
            result.update(status="failed", error=detail)
            if result["character_count"]:
                try:
                    saved_partial = _recover_publication(
                        plan, text, output_format=output_format, no_clean=no_clean,
                    )
                except (*PDF_READ_ERRORS, ValueError) as recovery_error:
                    result.setdefault("warnings", []).append(
                        f"Could not save a recovery copy: {recovery_error}"
                    )
                    stop_reason = stop_reason or (
                        f"OCR output for {result['input']} could not be saved or recovered."
                    )
        else:
            if partial:
                saved_partial = plan
            else:
                result["saved_destination"] = str(plan.destination)
                if plan.raw_destination is not None:
                    result["saved_raw_destination"] = str(plan.raw_destination)
                for stale in (plan.partial_destination, plan.raw_partial_destination):
                    try:
                        stale.unlink(missing_ok=True)
                    except OSError as error:
                        warning = f"Could not remove {stale}: {error.strerror}"
                        result.setdefault("warnings", []).append(warning)
        if saved_partial is not None:
            result["partial_destination"] = str(saved_partial.partial_destination)
            if saved_partial.raw_destination is not None:
                result["raw_partial_destination"] = str(saved_partial.raw_partial_destination)
        result["elapsed_seconds"] = _elapsed_seconds(started_at)
    return results


def _attempt_page(
    document: pymupdf.Document,
    number: int,
    transcribe_page: Callable[[pymupdf.Document, int], str],
    transcribed: dict[int, str],
    failures: list[dict],
    usage_by_page: list[dict],
) -> dict | None:
    """Record the page's text or failure and any provider usage, including on cancellation."""
    attempts = []
    usage_context = page_attempts.set(attempts)
    failure = None
    try:
        transcribed[number] = transcribe_page(document, number)
    except KeyboardInterrupt:
        if number not in transcribed:
            failure = {"page": number, "category": "cancellation", "description": CANCELLATION_MESSAGE}
        raise
    except (*PDF_READ_ERRORS, ValueError) as error:
        if not isinstance(error, OCRError):
            error = OCRError("Could not process the page locally.")
        failure = {"page": number, "category": error.category, "description": str(error), **error.metadata}
    finally:
        page_attempts.reset(usage_context)
        if failure is not None:
            failures.append(failure)
        if attempts:
            page_usage = summarize_page_usage(number, attempts)
            usage_by_page.append(page_usage)
            if failure is not None:
                failure["usage"] = page_usage["usage"]
    return failure


def _report_progress(progress: Callable[[str], None] | None, message: str) -> None:
    """Report progress and describe an output-stream failure safely."""
    if progress is not None:
        try:
            progress(message)
        except PDF_READ_ERRORS:
            raise OCRError("Could not report OCR progress.") from None


def _record_page_outcomes(
    result: dict, pages: range, transcribed: dict[int, str], failures: list[dict],
    stop_reason: str | None,
) -> None:
    """Summarize the attempted prefix and any unattempted suffix of a selection."""
    text_pages = sum(bool(text) for text in transcribed.values())
    next_page = pages.start + len(transcribed) + len(failures)
    result["page_counts"] = {
        "transcribed": text_pages,
        "verified_blank": len(transcribed) - text_pages,
        "failed": len(failures),
        "unattempted": pages.stop - next_page,
    }
    result["failures"] = failures
    result["failed_ranges"] = page_ranges(number for number in pages if number not in transcribed)
    result["unattempted_ranges"] = []
    if next_page < pages.stop:
        assert stop_reason is not None
        result["unattempted_ranges"].append({
            "start": next_page, "end": pages.stop - 1, "reason": stop_reason,
        })


def _elapsed_seconds(started_at: int | None) -> float:
    """Measure time since the first page attempt, if processing reached one."""
    return (time.monotonic_ns() - started_at) / 1_000_000_000 if started_at is not None else 0.0


def _seconds_per_attempted_page(elapsed: float, counts: dict | None) -> float | None:
    """Divide by processing attempts, including blank and failed pages."""
    if counts is None:
        return None
    attempted = counts["transcribed"] + counts["verified_blank"] + counts["failed"]
    return elapsed / attempted if attempted else None


def build_ocr_report(settings: Settings, results: list[dict]) -> dict:
    """Build the final execution report, excluding skipped files from page totals."""
    document_counts = dict.fromkeys(("completed", "partial", "failed", "skipped"), 0)
    page_counts = dict.fromkeys(PAGE_OUTCOMES, 0)
    page_counts_complete = True
    character_count = word_count = 0
    elapsed_seconds = 0.0
    batch_usage = []
    for result in results:
        status = result["status"]
        document_counts[status] += 1
        pages = result.setdefault("page_usage", [])
        result["usage"] = summarize_usage(settings.provider, pages)
        batch_usage.extend(pages)
        counts = result.setdefault("page_counts", None)
        result.setdefault("failures", [])
        result.setdefault("unattempted_ranges", [])
        if status == "skipped":
            result["seconds_per_attempted_page"] = None
            continue
        character_count += result.setdefault("character_count", 0)
        word_count += result.setdefault("word_count", 0)
        elapsed = result.setdefault("elapsed_seconds", 0.0)
        elapsed_seconds += elapsed
        result["seconds_per_attempted_page"] = _seconds_per_attempted_page(elapsed, counts)
        if counts is not None:
            for name in PAGE_OUTCOMES:
                page_counts[name] += counts[name]
        else:
            page_counts_complete = False
    return {
        "provider": settings.provider,
        "model": settings.model,
        "parser": settings.parser(),
        "results": results,
        "batch": {
            "document_counts": document_counts,
            "page_counts": page_counts,
            "page_count": sum(page_counts.values()),
            "page_counts_complete": page_counts_complete,
            "character_count": character_count,
            "word_count": word_count,
            "elapsed_seconds": elapsed_seconds,
            "seconds_per_attempted_page": _seconds_per_attempted_page(elapsed_seconds, page_counts),
            "usage": summarize_usage(settings.provider, batch_usage),
        },
    }


def save_ocr_report(report: dict, destination: Path) -> None:
    """Publish the final result once, recording publication errors separately."""
    report["report_destination"] = str(destination)
    try:
        publish_output(destination, json.dumps(report) + "\n", overwrite=False, best_effort_cleanup=True)
    except (OSError, UnicodeError) as error:
        report["report_error"] = f"Could not save OCR report to {destination}. {error}"
    except KeyboardInterrupt:
        report["report_error"] = f"Saving OCR report to {destination} was cancelled."


def _recover_publication(
    plan: OutputPlan, text: str, *, output_format: OutputFormat, no_clean: bool,
) -> OutputPlan:
    """Save transcribed text in a newly reserved folder away from competing files."""
    directory = Path(tempfile.mkdtemp(prefix=".pdfextractor-recovery-", dir=plan.destination.parent))
    recovery = replace(
        plan, destination=directory / plan.destination.name,
        raw_destination=directory / plan.raw_destination.name if plan.raw_destination else None,
    )
    try:
        publish_document(recovery, text, output_format=output_format, no_clean=no_clean, partial=True)
    except BaseException:
        with suppress(OSError):
            directory.rmdir()
        raise
    return recovery


def describe_ocr_route(provider: str, model: str, parser: dict | None) -> str:
    """Describe the selected model, parser and applicable charges."""
    route = f"{provider} model {model}"
    if parser is not None:
        return f"{route}, PDF engine {parser['id']}. {parser['fee']}"
    return f"{route}. Model input and output token charges apply."


def format_ocr_report(report: dict) -> str:
    """Render the final OCR report for CLI, terminal menu and notebook users."""
    provider = PROVIDERS[report["provider"]]["label"]
    lines = [describe_ocr_route(provider, report["model"], report["parser"])]
    if selection_status := report.get("selection_status"):
        lines.append(f"Model selection: {selection_status}.")
    if warning := report.get("warning"):
        lines.append(warning)
    for result in report["results"]:
        lines.append("")
        lines.extend(_format_ocr_document(result))
    batch = report["batch"]
    documents = ", ".join(f"{count} {status}" for status, count in batch["document_counts"].items())
    coverage = "Selected pages" if batch["page_counts_complete"] else "Known selected pages (subtotal)"
    lines.extend([
        "",
        f"Batch documents: {documents}.",
        f"{coverage}: {batch['page_count']}. {_format_page_counts(batch['page_counts'])}",
        *_format_ocr_statistics(batch),
        *format_usage(batch["usage"]),
    ])
    if error := report.get("report_error"):
        lines.append(error)
    elif destination := report.get("report_destination"):
        lines.append(f"Saved OCR report: {destination}")
    return "\n".join(lines)


def _format_ocr_document(result: dict) -> list[str]:
    """Display the document's selected pages, saved paths, diagnostics and usage."""
    status = result["status"]
    heading = f"{result['input']}: {status}"
    if status == "skipped":
        heading += f" (existing output {result['destination']})"
    elif path := result.get("saved_destination"):
        heading += f" {path}"
    lines = [heading]
    if result["page_start"] is not None:
        selected = format_page_ranges([[result["page_start"], result["page_end"]]])
        lines.append(f"Physical pages {selected} of {result['total_pages']}.")
    if status == "skipped":
        return lines + format_usage(result["usage"])
    counts = result["page_counts"]
    lines.append("Page counts unavailable." if counts is None else _format_page_counts(counts))
    lines.extend(_format_ocr_statistics(result))
    partial_kind = "Recovery" if status == "failed" else "Partial"
    for key, label in (
        ("saved_raw_destination", "Raw output"),
        ("partial_destination", f"{partial_kind} output"),
        ("raw_partial_destination", f"Raw {partial_kind.lower()} output"),
    ):
        if path := result.get(key):
            lines.append(f"{label}: {path}")
    if missing := format_page_ranges(result["failed_ranges"]):
        lines.append(f"Missing pages {missing}.")
    lines.extend(_format_ocr_failures(result))
    lines.extend(result.get("warnings", ()))
    lines.extend(format_usage(result["usage"]))
    return lines


def _format_ocr_failures(result: dict) -> list[str]:
    """Group page failures and show any separate document or stop error once."""
    lines = []
    error = result.get("error")
    cost_kind = result["usage"]["cost"]["kind"]
    failure_groups: dict[tuple[str, str], list[dict]] = {}
    for failure in result["failures"]:
        key = (failure["category"], failure["description"])
        failure_groups.setdefault(key, []).append(failure)
    for (category, description), failures in failure_groups.items():
        pages = format_page_ranges(page_ranges(failure["page"] for failure in failures))
        label = "Page" if len(failures) == 1 else "Pages"
        lines.append(f"{label} {pages} ({category.replace('_', ' ')}): {description}")
        for failure in failures:
            details = [
                f"{name} {failure[field]}" for field, name in DIAGNOSTIC_LABELS if field in failure
            ]
            details.extend(format_page_usage(failure.get("usage", {}), cost_kind))
            if details:
                lines.append(f"  Page {failure['page']} ({', '.join(details)}).")
        if error == description:
            error = None
    for scope in result["unattempted_ranges"]:
        pages = format_page_ranges([[scope["start"], scope["end"]]])
        reason = scope["reason"]
        lines.append(f"Unattempted pages {pages}: {reason}")
        if error in (reason, f"OCR not attempted. {reason}"):
            error = None
    if error:
        lines.append(error)
    return lines


def _format_page_counts(counts: dict) -> str:
    """Read the four outcomes in the same order for documents and the batch."""
    return ", ".join(f"{counts[name]} {name.replace('_', ' ')}" for name in PAGE_OUTCOMES) + "."


def _format_ocr_statistics(result: dict) -> list[str]:
    """Display shared text and timing statistics."""
    rate = result["seconds_per_attempted_page"]
    speed = (
        "seconds per attempted page unavailable" if rate is None
        else f"{rate:.2f} seconds per attempted page"
    )
    return [
        f"Transcribed words: {result['word_count']}. Transcribed characters: {result['character_count']}.",
        f"{result['elapsed_seconds']:.2f} seconds elapsed, {speed}.",
    ]


def read_prompt(path: Path | None, *, markdown: bool) -> str:
    """Read a custom UTF-8 prompt or supply the default for the requested format."""
    if path is None:
        formatting = (
            " Use Markdown for headings and tables where possible."
            if markdown else " Use plain text with tab-separated table cells."
        )
        return DEFAULT_PROMPT + formatting
    try:
        prompt = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        raise ValueError("Could not read the UTF-8 OCR prompt file.") from None
    if not prompt.strip():
        raise ValueError("The OCR prompt file is empty.")
    return prompt


def ocr_client(
    provider: str,
    api_key: str,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> OpenAI:
    """Create the SDK client for the authorized provider's OCR requests."""
    return OpenAI(
        api_key=api_key, base_url=PROVIDERS[provider]["ocr_url"], timeout=120, max_retries=2,
        http_client=UsageHttpClient(provider, cancelled),
    )


def transcribe_ocr_page(
    client: OpenAI,
    document: pymupdf.Document,
    page_number: int,
    *,
    settings: Settings,
    prompt: str,
) -> str:
    """Send one physical page and validate the returned transcription."""
    index = page_number - 1
    page = document[index]
    label = PROVIDERS[settings.provider]["label"]
    render = None
    extra_body = None
    if settings.pdf_engine is not None:
        with pymupdf.open() as selected:
            selected.insert_pdf(document, from_page=index, to_page=index, links=False)
            # PDF pages can share resources with unselected pages. Drop unused
            # resources, then discard their unreferenced objects before upload.
            encoded = base64.b64encode(selected.tobytes(clean=True, garbage=4)).decode("ascii")
        attachment = {"type": "file", "file": {
            "filename": "page.pdf", "file_data": f"data:application/pdf;base64,{encoded}",
        }}
        extra_body = {
            "plugins": [{"id": "file-parser", "pdf": {"engine": settings.pdf_engine}}],
            "provider": {"allow_fallbacks": False},
        }
    else:
        try:
            render = _render_page(page)
            encoded = base64.b64encode(render.tobytes("png")).decode("ascii")
        except (*PDF_READ_ERRORS, ValueError):
            raise OCRError(f"Could not render the page as a PNG for {label}.") from None
        attachment = {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}}
    private = (client.api_key, prompt, encoded)
    request = {
        "model": settings.model,
        "messages": [{
            "role": "user",
            "content": [{"type": "text", "text": prompt}, attachment],
        }],
        "extra_body": extra_body,
    }
    request_context = _OCR_REQUEST.set(True)
    try:
        try:
            response = client.chat.completions.create(
                **request, temperature=0, max_tokens=MAX_OUTPUT_TOKENS,
            )
        except (BadRequestError, NotFoundError, UnprocessableEntityError):
            # Some models reject a limit above their own. Without it, theirs still applies.
            response = client.chat.completions.create(**request)
    except APIStatusError as error:
        metadata = _status_error_ids(error, private)
        status = error.status_code
        if status == 401:
            category, description = "authentication", f"{label} rejected the API credential."
        elif status == 429:
            category, description = "rate_limit", f"{label} rate-limited the OCR request."
        elif status == 403:
            category = "provider_error"
            description = (
                f"{label} denied the OCR request. The API key may have reached its limit or "
                "lack permission, or the content may have been blocked."
            )
        else:
            category, description = "provider_error", f"{label} could not complete the OCR request."
        raise OCRError(description, category, http_status=status, **metadata) from None
    except (OpenAIError, ValueError):
        raise OCRError(f"{label} could not complete the OCR request.", "provider_error") from None
    finally:
        _OCR_REQUEST.reset(request_context)

    content, metadata = _completion_text(response, label, private)
    if content and any(char.isprintable() and not char.isspace() for char in content):
        return content
    try:
        if not page.get_text().strip():
            if render is None:
                render = _render_page(page)
            if render.color_topusage() == (1.0, b"\xff\xff\xff"):
                return ""
    except (*PDF_READ_ERRORS, ValueError):
        raise OCRError("Could not verify whether the page is blank.", **metadata) from None
    raise OCRError(
        f"{label} returned empty text for a page that is not verified blank.",
        "empty_response", **metadata,
    )


def _status_error_ids(error: APIStatusError, private: tuple[str, ...]) -> dict[str, str]:
    """Read recognized ID fields and screen them against the full error payload."""
    # The SDK's error.body can omit outer fields from a structured error response.
    try:
        body = error.response.json()
    except ValueError:
        body = error.response.text
    return _response_ids(body, error.request_id, private)


def _response_ids(body: object, header: str | None, private: tuple[object, ...]) -> dict[str, str]:
    """Keep recognized identifiers separate from the payload used to screen them."""
    ids = {
        "request_id": header if header and DIAGNOSTIC_ID.fullmatch(header) else None,
        "generation_id": None,
    }
    if isinstance(body, dict):
        for fields in (body, body.get("error")):
            if not isinstance(fields, dict):
                continue
            for field, name in (("request_id", "request_id"), ("id", "generation_id")):
                candidate = fields.get(field)
                if not isinstance(candidate, str) or not DIAGNOSTIC_ID.fullmatch(candidate):
                    continue
                if ids[name] is None or ids[name] == candidate:
                    ids[name] = fields.pop(field)
    return _diagnostic_ids(**ids, private=(*private, str(body)))


def _diagnostic_ids(
    request_id: object, generation_id: object, *, private: tuple[object, ...],
) -> dict[str, str]:
    """Keep compact provider identifiers while excluding echoed request material."""
    private_text = [text.strip() for text in private if isinstance(text, str) and text.strip()]
    metadata = {}
    for name, value in (("request_id", request_id), ("generation_id", generation_id)):
        if not isinstance(value, str) or not (match := DIAGNOSTIC_ID.fullmatch(value)):
            continue
        token = match[1] or value
        if any(text in value or token in text for text in private_text):
            continue
        metadata[name] = value
    return metadata


def _completion_text(
    response: ChatCompletion, label: str, private: tuple[str, ...],
) -> tuple[str | None, dict[str, str]]:
    """Accept text only from a normal, unrefused completion."""
    choices = getattr(response, "choices", None)
    if choices is None and isinstance(getattr(response, "error", None), dict):
        metadata = _response_ids(
            response.model_dump(warnings=False), getattr(response, "_request_id", None), private,
        )
        raise OCRError(f"{label} could not complete the OCR request.", "provider_error", **metadata)
    if not isinstance(choices, list) or len(choices) != 1:
        raise OCRError(f"{label} returned an invalid set of completion choices.", "provider_error")
    choice = choices[0]
    message = getattr(choice, "message", None)
    role = getattr(message, "role", None)
    content = getattr(message, "content", None)
    refusal = getattr(message, "refusal", None)
    valid_content = content is None or isinstance(content, str)
    valid_refusal = refusal is None or isinstance(refusal, str)

    metadata = {}
    finish_reason = getattr(choice, "finish_reason", None)
    if finish_reason in FINISH_REASONS:
        metadata["finish_reason"] = finish_reason
        if role == "assistant" and valid_content and valid_refusal:
            metadata.update(_response_ids(
                response.model_dump(warnings=False), getattr(response, "_request_id", None),
                (*private, content, refusal),
            ))
    if not valid_refusal:
        raise OCRError(f"{label} returned an invalid completion message.", "provider_error", **metadata)
    if finish_reason == "content_filter" or refusal:
        raise OCRError(f"{label} refused to transcribe the page.", "refusal", **metadata)
    if finish_reason != "stop":
        category = "incomplete_response" if finish_reason == "length" else "provider_error"
        raise OCRError(f"{label} did not finish transcription normally.", category, **metadata)
    if role != "assistant":
        raise OCRError(f"{label} returned an invalid completion message.", "provider_error", **metadata)
    if not valid_content:
        raise OCRError(f"{label} returned an invalid transcription.", "provider_error", **metadata)
    return content, metadata


def _render_page(page: pymupdf.Page) -> pymupdf.Pixmap:
    return page.get_pixmap(dpi=144, colorspace=pymupdf.csRGB, alpha=False)
