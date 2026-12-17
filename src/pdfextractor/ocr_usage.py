"""Observe SDK attempts and summarize provider-reported OCR usage."""

from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation, localcontext

import httpx2
from openai import DefaultHttpxClient


_USAGE_FIELDS = {
    "input_tokens": "Input tokens",
    "output_tokens": "Output tokens",
    "total_tokens": "Total tokens",
    "cost": "Cost",
}
_TOKEN_FIELDS = {
    "input_tokens": "prompt_tokens",
    "output_tokens": "completion_tokens",
    "total_tokens": "total_tokens",
}
_COST_FIELDS = {
    "openrouter": ("cost", "charge"),
    "deepinfra": ("estimated_cost", "estimate"),
}

type UsageValues = dict[str, int | str | None]
type AttemptUsage = tuple[tuple[str, str] | None, dict[str, int | Decimal]]
page_attempts: ContextVar[list[AttemptUsage] | None] = ContextVar("ocr_page_attempts", default=None)


class UsageHttpClient(DefaultHttpxClient):
    """Observe actual attempts while leaving response handling to the SDK."""

    def __init__(self, provider: str, cancelled: Callable[[], bool] | None) -> None:
        """Select the provider's cost field and honor cancellation before sends."""
        super().__init__(follow_redirects=False)
        self.cost_field = _COST_FIELDS[provider][0]
        self.cancelled = cancelled

    def send(self, request: httpx2.Request, **kwargs) -> httpx2.Response:
        """Record reported usage and whether an attempt could have been billed."""
        if self.cancelled and self.cancelled():
            raise KeyboardInterrupt
        attempts = page_attempts.get()
        if attempts is None:
            return super().send(request, **kwargs)
        # Sending may incur a charge even if no response reaches the client.
        attempts.append((None, {}))
        try:
            response = super().send(request, **kwargs)
        except (
            httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout,
            httpx2.ProxyError, httpx2.UnsupportedProtocol,
        ):
            # These errors prevent submission. A read or write failure can follow it.
            attempts.pop()
            raise
        attempts[-1] = _response_usage(response, self.cost_field)
        return response


def _response_usage(response: httpx2.Response, cost_field: str) -> AttemptUsage:
    """Read allowlisted numeric fields from a buffered completion or error."""
    try:
        body = response.json(parse_float=Decimal)
    except (ValueError, InvalidOperation, RecursionError, httpx2.ResponseNotRead):
        return None, {}
    if not isinstance(body, dict):
        return None, {}
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return None, {}

    values: dict[str, int | Decimal] = {}
    for name, provider_name in _TOKEN_FIELDS.items():
        value = usage.get(provider_name)
        # An unsigned 64-bit count leaves room for every plausible provider count.
        if type(value) is int and 0 <= value < 2**64:
            values[name] = value
    cost = usage.get(cost_field)
    if type(cost) is int or isinstance(cost, Decimal):
        amount = Decimal(cost)
        # Bound malformed exponents before adding or formatting provider figures.
        if amount.is_finite() and amount.as_tuple().exponent >= -100 and amount.adjusted() <= 100:
            values["cost"] = amount
    generation = body.get("id")
    if isinstance(generation, str) and generation.strip():
        return ("generation", generation), values
    if request_id := response.headers.get("x-request-id", "").strip():
        return ("request", request_id), values
    return None, values


def summarize_page_usage(page: int, attempts: list[AttemptUsage]) -> dict:
    """Count matching identified usage once and keep uncertainty from every attempt."""
    distinct: list[AttemptUsage] = []
    for attempt in attempts:
        identifier, _ = attempt
        if identifier is None or attempt not in distinct:
            distinct.append(attempt)
    records = [values for _, values in distinct]
    return {
        "page": page,
        "usage": {name: _sum_usage(records, name)[0] for name in _USAGE_FIELDS},
        "uncertain_spend": any("cost" not in values for _, values in attempts),
    }


def _sum_usage(
    records: Iterable[Mapping[str, int | Decimal | str | None]], name: str,
) -> tuple[int | str | None, int]:
    """Sum reported values exactly and count the records contributing to the total."""
    values = [value for record in records if (value := record.get(name)) is not None]
    if not values:
        return None, 0
    if name != "cost":
        return sum(values), len(values)

    costs = [Decimal(value) for value in values]
    # Allow every reported digit and any carry from summing the records.
    highest_digit = max(cost.adjusted() for cost in costs)
    lowest_digit = min(cost.as_tuple().exponent for cost in costs)
    with localcontext() as context:
        context.prec = max(context.prec, highest_digit - lowest_digit + len(str(len(costs))) + 1)
        total = sum(costs[1:], costs[0])
    return str(total), len(values)


def summarize_usage(provider: str, pages: list[dict]) -> dict:
    """Use submitted physical pages as the coverage denominator."""
    submitted = len(pages)
    uncertain = any(page["uncertain_spend"] for page in pages)
    totals = {"submitted_pages": submitted, "uncertain_spend": uncertain}
    records = [page["usage"] for page in pages]
    for name in _USAGE_FIELDS:
        value, coverage = _sum_usage(records, name)
        totals[name] = {
            "value": value,
            "reported_pages": coverage,
            "subtotal": value is not None and (coverage < submitted or (name == "cost" and uncertain)),
        }
    cost = totals["cost"]
    cost["kind"] = _COST_FIELDS[provider][1]
    totals["cost_per_submitted_page"] = None
    if submitted and not cost["subtotal"] and cost["value"] is not None:
        amount = Decimal(cost["value"])
        with localcontext() as context:
            # The denominator's bit length bounds extra digits in a terminating quotient.
            context.prec = max(context.prec, 28, len(amount.as_tuple().digits) + submitted.bit_length())
            totals["cost_per_submitted_page"] = str(amount / submitted)
    return totals


def _format_cost(value: str) -> str:
    """Display a decimal dollar amount while keeping tiny charges visible."""
    amount = Decimal(value)
    if amount and abs(amount) < Decimal("0.000001"):
        return f"${amount:.6g}"
    displayed = f"{amount:.6f}".rstrip("0")
    whole, fraction = displayed.split(".")
    return f"${whole}.{fraction.ljust(2, '0')}"


def format_usage(totals: dict) -> list[str]:
    """Display the same reported values and coverage as structured output."""
    submitted = totals["submitted_pages"]
    lines = [f"Submitted pages: {submitted}."]
    for name, label in _USAGE_FIELDS.items():
        field = totals[name]
        value = field["value"]
        if name == "cost":
            label = f"Reported {field['kind']}"
        if field["subtotal"]:
            label += " subtotal"
        if value is None:
            shown = "unavailable"
        else:
            shown = _format_cost(value) if name == "cost" else value
        lines.append(f"{label}: {shown} ({field['reported_pages']}/{submitted} pages).")
    if totals["uncertain_spend"]:
        lines.append("Spend uncertain: a submitted attempt did not report cost.")
    if average := totals["cost_per_submitted_page"]:
        lines.append(f"Reported {totals['cost']['kind']} per submitted page: {_format_cost(average)}.")
    return lines


def format_page_usage(values: UsageValues, cost_kind: str) -> list[str]:
    """Format reported figures for a physical page's diagnostic line."""
    fields = []
    for name, value in values.items():
        if value is None:
            continue
        if name == "cost":
            fields.append(f"{cost_kind} {_format_cost(value)}")
        else:
            fields.append(f"{_USAGE_FIELDS[name].lower()} {value}")
    return fields
