"""Local OCR preferences and credential lookup."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import tomllib

from dotenv import dotenv_values

from pdfextractor.outputs import publish_output
from pdfextractor.paths import home_directory


PROVIDERS = {
    "openrouter": {
        "label": "OpenRouter",
        "key_variable": "OPENROUTER_API_KEY",
        "default_model": "google/gemini-4-hydrogen",
        "ocr_url": "https://openrouter.ai/api/v1",
        "catalogue_url": "https://openrouter.ai/api/v1/models?output_modalities=all",
    },
    "deepinfra": {
        "label": "DeepInfra",
        "key_variable": "DEEPINFRA_API_KEY",
        "default_model": "Qwen/Qwen3-VL-235B-A22B-Instruct",
        "ocr_url": "https://api.deepinfra.com/v1/openai",
        "catalogue_url": "https://api.deepinfra.com/v1/models?filter=with_meta",
    },
}

PDF_ENGINES = {
    "native": {
        "fee": "No separate parser fee. Model input and output token charges apply.",
        "required_input": "file",
    },
    "mistral-ocr": {
        "fee": "$2 per 1,000 pages ($2.20 for US-pinned requests), plus model token charges.",
        "required_input": "text",
    },
    "cloudflare-ai": {
        "fee": "No separate parser fee. Model token charges apply.",
        "required_input": "text",
    },
}


class SettingsError(ValueError):
    """A configuration error safe to display to users."""


@dataclass(frozen=True)
class Settings:
    """Resolved OCR options, excluding credentials."""

    provider: str
    model: str
    pdf_engine: str | None
    config_present: bool

    def parser(self) -> dict | None:
        """Describe the selected PDF parser, when the route uses one."""
        if self.pdf_engine is None:
            return None
        return {"id": self.pdf_engine, **PDF_ENGINES[self.pdf_engine]}


def resolve_settings(
    *,
    provider: str | None = None,
    model: str | None = None,
    pdf_engine: str | None = None,
) -> Settings:
    """Apply command options, environment variables, TOML preferences and defaults."""
    config_file = config_directory() / "config.toml"
    try:
        with config_file.open("rb") as stream:
            preferences = tomllib.load(stream)
        config_present = True
    except FileNotFoundError:
        preferences = {}
        config_present = False
    except (OSError, ValueError):
        raise SettingsError(f"Check that {config_file} is readable and contains valid TOML.") from None
    if preferences.keys() - {"provider", "model", "pdf_engine"}:
        raise SettingsError(f"{config_file} accepts only provider, model and pdf_engine.")

    saved_provider = preferences.get("provider", "openrouter")
    provider_override = os.environ.get("PDFEXTRACTOR_PROVIDER")
    environment_provider = provider_override or saved_provider
    provider_source = "--provider"
    if provider is None:
        provider = environment_provider
        provider_source = "PDFEXTRACTOR_PROVIDER" if provider_override else f"provider in {config_file}"
    if not isinstance(provider, str):
        raise SettingsError(f"Set {provider_source} to a string.")
    if provider not in PROVIDERS:
        raise SettingsError(f"Set {provider_source} to openrouter or deepinfra.")

    model_source = "--model"
    if model is None and provider == environment_provider:
        model = os.environ.get("PDFEXTRACTOR_MODEL") or None
        model_source = "PDFEXTRACTOR_MODEL"
    if model is None:
        default_model = PROVIDERS[provider]["default_model"]
        model = preferences.get("model", default_model) if provider == saved_provider else default_model
        model_source = f"model in {config_file}"
    if not isinstance(model, str):
        raise SettingsError(f"Set {model_source} to a string.")
    if not is_model_id(model):
        raise SettingsError(f"Set {model_source} to a specific model ID in author/model form.")
    if provider == "openrouter":
        engine_source = "--pdf-engine"
        if pdf_engine is None:
            engine_override = os.environ.get("PDFEXTRACTOR_PDF_ENGINE")
            pdf_engine = engine_override or preferences.get("pdf_engine", "native")
            engine_source = "PDFEXTRACTOR_PDF_ENGINE" if engine_override else f"pdf_engine in {config_file}"
        if not isinstance(pdf_engine, str):
            raise SettingsError(f"Set {engine_source} to a string.")
        if pdf_engine not in PDF_ENGINES:
            raise SettingsError(f"Set {engine_source} to native, mistral-ocr or cloudflare-ai.")
    elif pdf_engine is not None:
        raise SettingsError("--pdf-engine applies only to OpenRouter.")
    return Settings(provider, model, pdf_engine, config_present)


def save_preferences(settings: Settings, *, dry_run: bool = False) -> Path:
    """Return the preferences path, saving the resolved options unless previewing."""
    config = config_directory() / "config.toml"
    if dry_run:
        return config
    values = {
        "provider": settings.provider, "model": settings.model, "pdf_engine": settings.pdf_engine,
    }
    content = "".join(
        f"{name} = {json.dumps(value)}\n" for name, value in values.items() if value is not None
    )
    try:
        publish_output(config, content, preserve_mode=False)
    except OSError:
        raise SettingsError("Could not save PDFExtractor's config.toml.") from None
    return config


def is_model_id(value: str) -> bool:
    """Recognize specific provider/model IDs rather than dynamic model routes."""
    return bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.:/-]+", value)) and value not in {
        "openrouter/auto", "openrouter/free",
    }


def config_directory() -> Path:
    """Return the absolute per-user configuration directory."""
    directory = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not directory.is_absolute():
        try:
            directory = home_directory() / ".config"
        except ValueError as error:
            raise SettingsError(str(error)) from error
    return directory / "pdfextractor"


def _checkout_dotenv() -> Path | None:
    package = Path(__file__).resolve().parent
    checkout = package.parent.parent
    if package != checkout / "src" / "pdfextractor" or not (checkout / ".git").exists():
        return None
    try:
        with (checkout / "pyproject.toml").open("rb") as stream:
            project = tomllib.load(stream).get("project", {})
    except (OSError, ValueError):
        return None
    if isinstance(project, dict) and project.get("name") == "pdfextractor":
        return checkout / ".env"
    return None


def read_credentials() -> dict[str, str]:
    """Resolve keys by provider from the environment and the two explicit dotenv paths."""
    keys = {
        provider: os.environ.get(details["key_variable"], "").strip()
        for provider, details in PROVIDERS.items()
    }
    for path in (config_directory() / ".env", _checkout_dotenv()):
        if all(keys.values()):
            break
        if path is None or not path.is_file():
            continue
        try:
            values = dotenv_values(path, interpolate=False)
        except (OSError, UnicodeError):
            raise SettingsError(f"Check that the private credential file {path} is readable UTF-8.") from None
        for provider, details in PROVIDERS.items():
            if not keys[provider]:
                keys[provider] = (values.get(details["key_variable"]) or "").strip()
    return keys
