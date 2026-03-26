from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Dict, List, Optional


@dataclass
class MemoryConfig:
    memory_path: str
    short_term_max_turns: int = 6
    long_term_max_items: int = 60


class MemoryManager:
    """
    - Short-term: keep last N turns in memory (session-scoped).
    - Long-term: persistent JSON for `/remember ...`.
    """

    def __init__(self, config: Optional[MemoryConfig] = None) -> None:
        project_root = os.path.dirname(os.path.abspath(__file__))
        if config is None:
            config = MemoryConfig(memory_path=os.path.join(project_root, "memory.json"))

        self.config = config
        self._short_term: List[Dict[str, str]] = []  # chat messages (text-only)
        self._long_term_items: List[str] = []

        self._load()

    def _load(self) -> None:
        try:
            with open(self.config.memory_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                self._long_term_items = [str(x) for x in data["items"] if str(x).strip()]
        except FileNotFoundError:
            self._long_term_items = []
        except Exception:
            # If memory file is corrupted, don't block the app.
            self._long_term_items = []

    def _save(self) -> None:
        data = {"items": self._long_term_items}
        with open(self.config.memory_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def add_long_term(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self._long_term_items.append(text)
        if len(self._long_term_items) > self.config.long_term_max_items:
            self._long_term_items = self._long_term_items[-self.config.long_term_max_items :]
        self._save()

    def list_long_term(self, max_items: int = 10) -> List[str]:
        return self._long_term_items[-max_items:]

    def append_short_term_turn(self, user_text: str, assistant_text: str) -> None:
        self._short_term.append({"role": "user", "content": user_text})
        self._short_term.append({"role": "assistant", "content": assistant_text})

        # Keep last N turns -> 2*N messages.
        max_msgs = self.config.short_term_max_turns * 2
        if len(self._short_term) > max_msgs:
            self._short_term = self._short_term[-max_msgs:]

    def get_short_term_history(self) -> List[Dict[str, str]]:
        return list(self._short_term)

    def build_prompt_with_memory(self, prompt: str) -> str:
        """
        Inject long-term memory items into prompt (to avoid provider differences in 'system' support).
        """
        prompt = prompt.strip()
        items = self._long_term_items
        if not items:
            return prompt
        last = items[-10:]  # lightweight injection
        mem_text = "\n".join([f"- {x}" for x in last])
        prefix = "长期记忆（与我协同工作时可能相关）：\n" + mem_text + "\n\n"
        return prefix + prompt

