from __future__ import annotations

import ctypes
import time
import webbrowser
from typing import Any, Dict, List

import keyboard

from .base_provider import BaseProvider
from .window_focus import click_at_screen_point, focus_window_by_title_substrings, find_window_rect_by_title_substrings


def _set_clipboard_text(text: str) -> None:
    """
    Windows clipboard set using ctypes (no extra dependencies).
    """
    text = text or ""
    if not text:
        return

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32

    # Allocate global memory for wide char (UTF-16LE) text.
    size_in_wchars = len(text) + 1  # null-terminated
    h_global_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, size_in_wchars * 2)
    if not h_global_mem:
        return

    locked_mem = kernel32.GlobalLock(h_global_mem)
    if not locked_mem:
        kernel32.GlobalFree(h_global_mem)
        return

    ctypes.memmove(locked_mem, ctypes.c_wchar_p(text), size_in_wchars * 2)
    kernel32.GlobalUnlock(h_global_mem)

    user32.OpenClipboard(None)
    user32.EmptyClipboard()
    user32.SetClipboardData(CF_UNICODETEXT, h_global_mem)
    user32.CloseClipboard()


class GeminiWebProvider(BaseProvider):
    """
    Best-effort UI automation:
    - Focus an existing Gemini tab/window (title contains "Gemini"), if possible
    - Ctrl+V to paste image from clipboard
    - Type prompt
    - Enter to submit

    NOTE: Web page DOM differs; this is a heuristic. If Gemini input isn't focused,
    user may need to click the input once.
    """

    def __init__(self, url: str = "https://gemini.google.com/") -> None:
        self.url = url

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
        focused = focus_window_by_title_substrings(["gemini", "google gemini", "gemini.google"])
        if not focused:
            # If not found, open Gemini. This may require user login first time.
            webbrowser.open(self.url)
            time.sleep(2.0)

        # Click in the page to ensure input focus.
        rect = find_window_rect_by_title_substrings(["gemini", "gemini.google", "google gemini"])
        if rect:
            left, top, right, bottom = rect
            cx = (left + right) // 2
            cy = (top + bottom) // 2
            time.sleep(0.1)
            click_at_screen_point(cx, cy)
            time.sleep(0.2)
        else:
            time.sleep(0.2)

        # Paste image (clipboard image is prepared by step4_app).
        keyboard.send("ctrl+v")
        time.sleep(0.25)
        keyboard.send("ctrl+v")
        time.sleep(0.25)

        try:
            keyboard.write(prompt)
        except Exception:
            return "已尝试向 Gemini 输入框粘贴截图，但自动输入失败；请手动在网页输入问题。"

        keyboard.send("enter")
        return "已向 Gemini 网页粘贴截图并输入提问。请在网页中查看生成结果。"

