from __future__ import annotations

import ctypes
from typing import Optional, Tuple

import mss
import mss.tools


Rect = Tuple[int, int, int, int]  # left, top, width, height


def _clamp_int(v: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(v)))


def _get_foreground_window_rect() -> Optional[Rect]:
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None

    rect = ctypes.wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None

    left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
    w = right - left
    h = bottom - top
    if w <= 10 or h <= 10:
        return None
    return int(left), int(top), int(w), int(h)


def _iter_windows() -> list[tuple[int, str]]:
    user32 = ctypes.windll.user32
    result: list[tuple[int, str]] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def callback(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or ""
        if title.strip():
            result.append((int(hwnd), title))
        return True

    enum_proc = EnumWindowsProc(callback)
    user32.EnumWindows(enum_proc, 0)
    return result


def _find_cursor_window_rect() -> Optional[Rect]:
    # Heuristic: window title contains "Cursor"
    candidates = _iter_windows()
    best: Optional[Rect] = None
    best_area = 0

    user32 = ctypes.windll.user32
    for hwnd, title in candidates:
        if "Cursor" not in title:
            continue
        rect = ctypes.wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            continue
        left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
        w = right - left
        h = bottom - top
        area = w * h
        if w > 100 and h > 100 and area > best_area:
            best_area = area
            best = (int(left), int(top), int(w), int(h))

    return best


def _capture_rect_to_png(rect: Rect, output_file: str) -> None:
    left, top, w, h = rect
    if w <= 10 or h <= 10:
        raise RuntimeError("Selection rect too small.")

    with mss.mss() as sct:
        region = {"left": left, "top": top, "width": w, "height": h}
        screenshot = sct.grab(region)
        mss.tools.to_png(screenshot.rgb, screenshot.size, output=output_file)


def capture_main_monitor(output_file: str) -> None:
    with mss.mss() as sct:
        monitor = sct.monitors[1]  # primary monitor
        screenshot = sct.grab(monitor)
        mss.tools.to_png(screenshot.rgb, screenshot.size, output=output_file)


def capture_active_window(output_file: str) -> None:
    rect = _get_foreground_window_rect()
    if not rect:
        raise RuntimeError("无法获取当前活动窗口。")
    _capture_rect_to_png(rect, output_file)


def capture_cursor_window(output_file: str) -> None:
    rect = _find_cursor_window_rect()
    if not rect:
        raise RuntimeError("无法找到 Cursor 窗口（标题需包含 Cursor）。")
    _capture_rect_to_png(rect, output_file)


def capture_cursor_editor_region(output_file: str) -> None:
    """
    Cursor editor region heuristic:
    crop inside Cursor window rect (exclude title bar + left sidebar).
    This is approximate; can be tuned later.
    """
    rect = _find_cursor_window_rect()
    if not rect:
        raise RuntimeError("无法找到 Cursor 窗口（标题需包含 Cursor）。")
    left, top, w, h = rect

    # Heuristic crop factors (safe lower bounds).
    title_bar_h = max(32, int(h * 0.08))
    left_sidebar_w = max(120, int(w * 0.18))
    right_pad = max(20, int(w * 0.03))
    bottom_pad = max(16, int(h * 0.05))

    editor_left = left + left_sidebar_w
    editor_top = top + title_bar_h
    editor_w = w - left_sidebar_w - right_pad
    editor_h = h - title_bar_h - bottom_pad

    editor_left = _clamp_int(editor_left, left, left + w - 10)
    editor_top = _clamp_int(editor_top, top, top + h - 10)
    editor_w = max(10, int(editor_w))
    editor_h = max(10, int(editor_h))

    _capture_rect_to_png((editor_left, editor_top, editor_w, editor_h), output_file)


def capture_custom_rect(output_file: str, selection_rect: Rect) -> None:
    _capture_rect_to_png(selection_rect, output_file)


class CaptureService:
    def capture(
        self,
        *,
        source: str,
        output_file: str,
        selection_rect: Optional[Rect] = None,
    ) -> None:
        if source == "main_monitor":
            return capture_main_monitor(output_file)
        if source == "active_window":
            return capture_active_window(output_file)
        if source == "cursor_window":
            return capture_cursor_window(output_file)
        if source == "cursor_editor":
            return capture_cursor_editor_region(output_file)
        if source == "custom_rect":
            if not selection_rect:
                raise RuntimeError("尚未选择自定义截屏区域。")
            return capture_custom_rect(output_file, selection_rect)
        raise RuntimeError(f"Unknown capture source: {source}")

