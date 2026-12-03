"""Official model directory: `GET /models` proxy, short cache and offline fallback.

The model ID is not hard-coded in the UI: the panel reads from the official list, and DeepSeek does not need to change the code when adding/renaming a model.
When there is no API Key or the network fails, it returns to the built-in list. It only ensures that "the two currently configured models" must be in the options.
"""

from __future__ import annotations

import hashlib
import time

from ..config import Settings
from ..pipeline import ApiError, TranslationClient

CACHE_TTL_SECONDS = 300.0
_CACHE: dict[str, tuple[float, list[dict[str, object]]]] = {}

# Only used as a back-up when "the official catalog is not available"; the display name and capabilities are subject to the official `/models`.
BUILTIN_MODELS: tuple[dict[str, object], ...] = (
    {
        "id": "deepseek-flash",
        "name": "DeepSeek-V4.1-Flash",
        "context_window": 1048576,
        "max_output_tokens": 393216,
        "input_modalities": ["text", "image"],
    },
    {
        "id": "deepseek-v4-pro",
        "name": "DeepSeek-V4-Pro",
        "context_window": 1048576,
        "max_output_tokens": 393216,
        "input_modalities": ["text"],
    },
)


def _cache_key(settings: Settings) -> str:
    return hashlib.sha256(
        f"{settings.base_url}|{settings.api_key}".encode("utf-8")
    ).hexdigest()


def _with_configured(models: list[dict[str, object]], settings: Settings) -> list[dict[str, object]]:
    """When the official list does not return the ID of the current configuration (old configuration/private deployment), at least add the selected model to the option."""
    known = {str(model.get("id")) for model in models}
    for model_id in (settings.chat_model, settings.reasoner_model):
        if model_id and model_id not in known:
            models.append(
                {
                    "id": model_id,
                    "name": model_id,
                    "context_window": None,
                    "max_output_tokens": None,
                    "input_modalities": [],
                }
            )
            known.add(model_id)
    return models


def fallback_catalog(settings: Settings, reason: str = "") -> dict[str, object]:
    return {
        "source": "builtin",
        "models": _with_configured([dict(model) for model in BUILTIN_MODELS], settings),
        "configured": {
            "chat_model": settings.chat_model,
            "reasoner_model": settings.reasoner_model,
        },
        "error": reason,
    }


async def model_catalog(
    client: TranslationClient, settings: Settings
) -> dict[str, object]:
    key = _cache_key(settings)
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached and now - cached[0] < CACHE_TTL_SECONDS:
        return {
            "source": "cache",
            "models": _with_configured([dict(model) for model in cached[1]], settings),
            "configured": {
                "chat_model": settings.chat_model,
                "reasoner_model": settings.reasoner_model,
            },
            "error": "",
        }
    try:
        models = await client.list_models()
    except ApiError as exc:
        return fallback_catalog(settings, str(exc))
    _CACHE[key] = (now, models)
    return {
        "source": "api",
        "models": _with_configured([dict(model) for model in models], settings),
        "configured": {
            "chat_model": settings.chat_model,
            "reasoner_model": settings.reasoner_model,
        },
        "error": "",
    }
