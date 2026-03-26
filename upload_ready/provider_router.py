from __future__ import annotations

from typing import Any, Dict, List

from providers.base_provider import BaseProvider
from providers.kimi_provider import KimiProvider
from providers.openai_compatible_provider import OpenAICompatibleProvider
from providers.gemini_web_provider import GeminiWebProvider
from providers.cursor_ui_provider import CursorUIPasteProvider


class ProviderRouter:
    def __init__(self) -> None:
        self._providers: Dict[str, BaseProvider] = {
            "kimi": KimiProvider(),
            "openai_compatible": OpenAICompatibleProvider(),
            # DeepSeek provides an OpenAI-compatible chat/completions API.
            "deepseek": OpenAICompatibleProvider(),
            "gemini_web": GeminiWebProvider(),
            "cursor_ui": CursorUIPasteProvider(),
        }

    def list_providers(self) -> List[str]:
        return list(self._providers.keys())

    def generate(
        self,
        *,
        provider: str,
        image_path: str,
        prompt: str,
        history: List[Dict[str, str]],
        model: str,
        **kwargs: Any,
    ) -> str:
        if provider not in self._providers:
            raise RuntimeError(f"Unknown provider: {provider}")
        return self._providers[provider].generate(
            image_path=image_path,
            prompt=prompt,
            history=history,
            model=model,
            **kwargs,
        )

