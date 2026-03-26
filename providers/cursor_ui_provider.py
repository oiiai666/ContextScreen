from __future__ import annotations

import time
from typing import Any, Dict, List

import keyboard

from .base_provider import BaseProvider
from .window_focus import (
    click_at_screen_point,
    focus_window_by_title_substrings,
    find_window_rect_by_title_substrings,
    get_foreground_window_title,
    wait_for_foreground_title,
)


class CursorUIPasteProvider(BaseProvider):
    """
    Best-effort UI automation:
    - Focus Cursor window (title contains "Cursor")
    - Ctrl+V to paste image from clipboard
    - Type prompt
    - Enter to submit

    NOTE: Cursor focus/input field location is app-dependent; this is a heuristic.
    """

    def generate(
        self,
        *,
        image_path: str,
        prompt: str,
        history: List[Dict[str, str]],
        model: str,
        timeout_s: int = 30,
        **kwargs: Any,
    ) -> str:
        # Goal: ensure the clipboard image lands in Cursor AI Chat composer, not editor/file tree.
        print("[CursorUI] focusing Cursor window...", flush=True)
        focused = focus_window_by_title_substrings(["cursor"])
        if not focused:
            return "未能找到 Cursor 窗口（标题包含 Cursor）。请先打开 Cursor 并确保窗口存在。"

        time.sleep(0.4)

        # Strategy:
        # 1) Ctrl+L opens AI chat sidebar
        # 2) Ctrl+N creates a new chat (and tends to focus the input)
        # 3) Ctrl+V pastes image into the active composer
        # Also try Tab as a fallback to move focus into the input.

        def attempt(label: str, seq: List[str]) -> None:
            print(f"[CursorUI] {label}: " + " -> ".join(seq), flush=True)
            for k in seq:
                keyboard.send(k)
                time.sleep(0.25)

        # attempt A: Ctrl+L -> Ctrl+N -> Ctrl+V
        try:
            attempt("A", ["ctrl+l", "ctrl+n", "ctrl+v"])
            time.sleep(0.6)
        except Exception:
            pass

        # attempt B: Ctrl+L -> Tab -> Ctrl+V
        try:
            attempt("B", ["ctrl+l", "tab", "ctrl+v"])
            time.sleep(0.6)
        except Exception:
            pass

        return "已尝试将截图粘贴到 Cursor AI Chat 区域（不自动输入文字）。请观察图片是否进入聊天输入框。若仍在文件区，把这次 [CursorUI] 日志发我。"

