from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List


class BaseProvider(ABC):
    """
    Unified provider interface.

    history: list of chat turns, each item like:
      {"role": "user"|"assistant"|"system", "content": "text..."}
    """

    @abstractmethod
    def generate(
        self,
        *,
        image_path: str,
        prompt: str,
        history: List[Dict[str, str]],
        model: str,
        **kwargs: Any,
    ) -> str:
        raise NotImplementedError

