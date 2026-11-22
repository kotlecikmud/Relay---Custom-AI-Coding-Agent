from typing import Dict, Any, Optional, List
from sqlalchemy.orm import Session
from backend.database.models import ProviderAccount
from backend.security.manager import security_manager
from backend.config.settings import settings
from backend.providers.interface import BaseProvider
from backend.providers.mock_provider import MockProvider
from backend.providers.openai_provider import OpenAICompatibleProvider
from backend.providers.ollama_provider import OllamaProvider, is_ollama_endpoint
from backend.providers.anthropic_provider import AnthropicProvider
from backend.providers.gemini_provider import GeminiProvider, DEFAULT_GEMINI_MODEL
from backend.providers.groq_models import DEFAULT_GROQ_MODEL

DEFAULT_PRIORITY = ["mock", "anthropic", "gemini", "groq", "openai", "local_qwen"]

class ProviderRegistry:
    def __init__(self):
        self._providers: Dict[str, BaseProvider] = {}
        # Pre-register default mock provider
        self._providers["mock"] = MockProvider()

    def get_provider(
        self,
        name: str,
        db: Optional[Session] = None,
        simulate_error: Optional[str] = None,
    ) -> BaseProvider:
        if name == "mock":
            if simulate_error:
                return MockProvider(simulate_error=simulate_error)
            return self._providers["mock"]

        # Look up account strictly from Global Fallback Queue (ProviderAccount)
        api_key = None
        base_url = None
        default_model = None

        if db:
            account = db.query(ProviderAccount).filter(
                ProviderAccount.provider_name == name,
                ProviderAccount.enabled == True
            ).order_by(ProviderAccount.priority_order.asc()).first()

            if account and account.encrypted_api_key:
                try:
                    api_key = security_manager.decrypt_secret(account.encrypted_api_key)
                except Exception:
                    pass
            if account and account.base_url:
                base_url = account.base_url
            if account and account.default_model:
                default_model = account.default_model

        if name == "anthropic":
            key = api_key
            return AnthropicProvider(api_key=key, default_model=default_model or "claude-3-5-sonnet-20241022")
        elif name == "gemini":
            key = api_key
            return GeminiProvider(api_key=key, default_model=default_model or DEFAULT_GEMINI_MODEL)
        elif name == "openai":
            key = api_key
            return OpenAICompatibleProvider(
                provider_name="openai",
                api_key=key,
                base_url=base_url or "https://api.openai.com/v1",
                default_model=default_model or "gpt-4o",
            )
        elif name == "groq":
            return OpenAICompatibleProvider(
                provider_name="groq",
                api_key=api_key or settings.groq_api_key,
                base_url=base_url or settings.groq_base_url,
                default_model=default_model or DEFAULT_GROQ_MODEL,
            )
        elif name == "ollama":
            return OllamaProvider(
                provider_name="ollama",
                base_url=base_url or settings.ollama_base_url,
                default_model=default_model or "qwen2.5-coder:latest",
            )
        elif name == "vllm":
            return OpenAICompatibleProvider(
                provider_name="vllm",
                api_key=api_key or "vllm",
                base_url=base_url or settings.vllm_base_url,
                default_model=default_model or "Qwen/Qwen2.5-Coder-7B-Instruct",
            )
        elif name == "lmstudio":
            return OpenAICompatibleProvider(
                provider_name="lmstudio",
                api_key="lmstudio",
                base_url=base_url or settings.lmstudio_base_url,
                default_model=default_model or "qwen2.5-coder-7b-instruct",
            )
        elif name == "local_qwen":
            # Default to Ollama endpoint for local Qwen (native API); a custom non-Ollama URL stays OpenAI-compatible
            if is_ollama_endpoint(base_url):
                return OllamaProvider(provider_name="local_qwen", base_url=base_url or settings.ollama_base_url,
                                      default_model=default_model or "qwen2.5-coder:latest")
            return OpenAICompatibleProvider(
                provider_name="local_qwen",
                api_key="local",
                base_url=base_url or f"{settings.ollama_base_url}/v1",
                default_model=default_model or "qwen2.5-coder:latest",
            )

        # Unknown names must not silently turn into the mock provider
        raise ValueError(
            f"Unknown provider '{name}'. "
            "Known: mock, anthropic, gemini, groq, openai, ollama, vllm, lmstudio, local_qwen"
        )

provider_registry = ProviderRegistry()
