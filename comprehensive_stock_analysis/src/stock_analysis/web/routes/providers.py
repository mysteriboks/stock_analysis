"""Provider health/configuration status and LLM selection metadata."""

from typing import Any, Dict

from fastapi import APIRouter

router = APIRouter(prefix="/api", tags=["providers"])


@router.get("/providers/status")
def providers_status() -> Dict[str, Any]:
    from ...tools.providers import ROUTER

    return ROUTER.status()


@router.get("/llm/options")
def llm_options() -> Dict[str, Any]:
    """Return selectable LLM providers and useful model suggestions."""
    from ...config.loader import config_loader
    from ...config.settings import settings

    llm_config = config_loader.load_llm_config()
    default_provider = settings.llm_provider or llm_config.global_defaults.provider
    default_model = settings.llm_model or llm_config.global_defaults.model
    suggestions = {
        "openai": [
            "gpt-6-luna",
            "gpt-6.1-terra",
            "gpt-6.2-sol",
            "gpt-6.2-astra",
        ],
        "anthropic": [
            "claude-sonnet-5-5",
            "claude-haiku-5-5",
            "claude-opus-5-5",
            "claude-fable-5-2",
        ],
        "ollama": ["llama3.1", "qwen2.5", "deepseek-r1"],
        "gemini": [
            "gemini-4-neon",
            "gemini-4-hydrogen",
            "gemini-4-carbon",
            "gemini-3.8-flash",
        ],
        "groq": ["llama-3.3-70b-versatile", "openai/gpt-oss-120b"],
        "openrouter": [
            "openai/gpt-6-luna",
            "openai/gpt-6.2-sol",
            "anthropic/claude-sonnet-5-5",
            "anthropic/claude-haiku-5-5",
            "google/gemini-4-neon",
            "google/gemini-4-hydrogen",
            "z-ai/glm-4.5-air:free",
        ],
        "zai": ["glm-4.5-flash", "glm-4.7"],
    }
    providers = []
    for provider in sorted(llm_config.provider_prefixes):
        models = list(suggestions.get(provider, []))
        if provider == default_provider and default_model not in models:
            models.insert(0, default_model)
        providers.append({"id": provider, "label": provider.title(), "models": models})
    category_meta = [
        ("extraction", "Extraction", "Data collection & structuring"),
        (
            "quantitative",
            "Quantitative",
            "Technical, fundamental & risk analysis",
        ),
        (
            "narrative",
            "Narrative",
            "Sentiment, market, industry, competitor & macro",
        ),
        ("synthesis", "Synthesis", "Investment advisor & report generation"),
    ]
    categories = []
    for cat_id, label, desc in category_meta:
        cat_cfg = llm_config.categories.get(cat_id) or {}
        categories.append(
            {
                "id": cat_id,
                "label": label,
                "description": desc,
                "default_provider": cat_cfg.get("provider") or default_provider,
                "default_model": cat_cfg.get("model") or default_model,
            }
        )
    return {
        "default_provider": default_provider,
        "default_model": default_model,
        "providers": providers,
        "categories": categories,
    }
