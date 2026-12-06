"""Build the configured LLM provider from settings."""

from __future__ import annotations

from app.config import PROVIDER_DEFAULTS, Settings
from app.llm.base import LLMError, LLMProvider


def build_provider(
    settings: Settings, *, provider: str = "", model: str = "", api_key: str = ""
) -> LLMProvider:
    provider = (provider or settings.resolve_provider()).lower()
    if not provider:
        raise LLMError(
            "No LLM configured. Add an API key to .env (e.g. ANTHROPIC_API_KEY, OPENAI_API_KEY, "
            "GEMINI_API_KEY) or set LLM_PROVIDER + LLM_BASE_URL for a local model."
        )
    if provider not in PROVIDER_DEFAULTS:
        raise LLMError(f"Unknown LLM_PROVIDER '{provider}'. Options: {', '.join(PROVIDER_DEFAULTS)}")

    key = api_key or settings.resolve_api_key(provider)
    mdl = model or settings.resolve_model(provider)
    if not mdl:
        raise LLMError("LLM_MODEL must be set for openai_compatible providers.")
    if not key and provider not in ("ollama", "openai_compatible"):
        raise LLMError(f"No API key found for provider '{provider}'.")

    if provider == "anthropic":
        from app.llm.anthropic_provider import AnthropicProvider

        return AnthropicProvider(
            api_key=key,
            model=mdl,
            max_tokens=settings.llm_max_tokens,
            effort=settings.llm_effort,
            timeout=settings.llm_timeout_seconds,
        )

    from app.llm.openai_provider import OpenAICompatibleProvider

    return OpenAICompatibleProvider(
        name=provider,
        api_key=key,
        model=mdl,
        base_url=settings.resolve_base_url(provider),
        max_tokens=settings.llm_max_tokens,
        timeout=settings.llm_timeout_seconds,
    )


def build_judge(settings: Settings) -> LLMProvider:
    """Judge model for evals; defaults to the chat model when JUDGE_* is unset."""
    if settings.judge_provider or settings.judge_model or settings.judge_api_key:
        return build_provider(
            settings,
            provider=settings.judge_provider,
            model=settings.judge_model,
            api_key=settings.judge_api_key,
        )
    return build_provider(settings)
