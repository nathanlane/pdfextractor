"""Discover OCR models and verify declared route capabilities."""

from dataclasses import dataclass
from http.client import HTTPException
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from pdfextractor.settings import PDF_ENGINES, PROVIDERS, Settings, is_model_id


@dataclass(frozen=True)
class CatalogueModel:
    """Model identifier and modalities declared by the provider."""

    id: str
    name: str
    input_modalities: tuple[str, ...]
    output_modalities: tuple[str, ...]

    def supports(self, required_input: str) -> bool:
        """Check whether the model accepts this input and returns text."""
        return required_input in self.input_modalities and "text" in self.output_modalities


FALLBACKS = {
    "openrouter": (
        # Issue #49 defines the Hydrogen fallback modalities.
        CatalogueModel(PROVIDERS["openrouter"]["default_model"], "Gemini 4 Hydrogen",
                       ("file", "text"), ("text",)),
        CatalogueModel("google/gemini-4-neon", "Gemini 4 Neon", ("file", "text"), ("text",)),
    ),
    # DeepInfra's OCR catalogue documents image-to-text support for these models.
    "deepinfra": (
        CatalogueModel(PROVIDERS["deepinfra"]["default_model"], "Qwen3-VL-235B-A22B-Instruct",
                       ("image",), ("text",)),
        CatalogueModel("Qwen/Qwen3-VL-30B-A3B-Instruct", "Qwen3-VL-30B-A3B-Instruct",
                       ("image",), ("text",)),
    ),
}


def _string_values(value: object) -> tuple[str, ...]:
    if isinstance(value, list):
        return tuple(item for item in value if isinstance(item, str))
    return ()


def _fetch_catalogue(provider: str, api_key: str) -> dict[str, CatalogueModel]:
    request = Request(PROVIDERS[provider]["catalogue_url"])
    # A redirect must not carry the provider's authorization header.
    request.add_unredirected_header("Authorization", f"Bearer {api_key}")
    with urlopen(request, timeout=10) as response:
        payload = json.load(response)
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Unexpected catalogue response.")

    models = {}
    for item in payload["data"]:
        if not isinstance(item, dict):
            continue
        model_id = item.get("id")
        if not isinstance(model_id, str) or not is_model_id(model_id) or api_key in model_id:
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.isprintable() or api_key in name:
            name = model_id
        if provider == "openrouter":
            architecture = item.get("architecture")
            if not isinstance(architecture, dict):
                architecture = {}
            inputs = _string_values(architecture.get("input_modalities"))
            outputs = _string_values(architecture.get("output_modalities"))
        else:
            metadata = item.get("metadata")
            tags = _string_values(metadata.get("tags")) if isinstance(metadata, dict) else ()
            inputs = ("image",) if {"vision", "vlm"}.intersection(tags) else ()
            outputs = ("text",) if "chat" in tags else ()
        models[model_id] = CatalogueModel(model_id, name, inputs, outputs)
    return models


def _catalogue(provider: str, api_key: str) -> tuple[dict[str, CatalogueModel], str, str | None]:
    label = PROVIDERS[provider]["label"]
    if not api_key:
        status = "key_missing"
        warning = f"No {label} API key is configured."
    else:
        status = "unavailable"
        warning = f"{label}'s live catalogue is unavailable."
        try:
            return _fetch_catalogue(provider, api_key), "live", None
        except HTTPError as error:
            error.close()
            if error.code in {401, 403}:
                status = "authentication_failed"
                warning = f"{label} rejected authentication for live catalogue access."
        except (OSError, ValueError, HTTPException):
            pass
    return (
        {model.id: model for model in FALLBACKS[provider]},
        status,
        f"{warning} Showing documented fallback choices. A manual model ID is also accepted.",
    )


def discover_models(settings: Settings, api_key: str, *, search: str = "") -> dict:
    """List compatible choices and evaluate the specified model without uploading a file."""
    parser = settings.parser()
    model_choices, catalogue, warning = _catalogue(settings.provider, api_key)
    required_input = parser["required_input"] if parser is not None else "image"
    selected_model = model_choices.get(settings.model)
    selection_status = "unverified"
    if catalogue == "live":
        if selected_model is None:
            selection_status = "unlisted"
            warning = (
                "The selected model is absent from the live catalogue. "
                "Verify its availability and capabilities."
            )
        else:
            selection_status = (
                "compatible" if selected_model.supports(required_input) else "incompatible"
            )
    term = search.strip().casefold()
    source = "live" if catalogue == "live" else "fallback"
    choices = [
        {"id": model.id, "name": model.name, "source": source}
        for model in sorted(model_choices.values(), key=lambda model: model.name.casefold())
        if model.supports(required_input)
        and (term in model.id.casefold() or term in model.name.casefold())
    ]
    report = {
        "provider": settings.provider,
        "model": settings.model,
        "selection_status": selection_status,
        "catalogue": catalogue,
        "parser": parser,
        "parser_choices": [],
        "models": choices,
    }
    if parser is not None:
        report["parser_choices"] = [{"id": name, **details} for name, details in PDF_ENGINES.items()]
    if warning is not None:
        report["warning"] = warning
    if selection_status == "incompatible":
        remedy = (
            "Choose a compatible model or explicitly select another supported PDF engine."
            if parser is not None else "Choose a compatible model."
        )
        report["error"] = (
            f"The selected model does not declare {required_input} input and text output. {remedy}"
        )
    return report
