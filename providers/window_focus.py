from __future__ import annotations

import ctypes
import time
from typing import Iterable, Optional, Tuple


def focus_window_by_title_substrings(substrings: Iterable[str]) -> bool:
    """
    Best-effort: focus the first visible window whose title contains any substring.
    """
    user32 = ctypes.windll.user32

    target_substrings = [s.lower() for s in substrings if s and s.strip()]
    if not target_substrings:
        return False

    found_hwnd: Optional[int] = None

    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def callback(hwnd, lparam) -> bool:
        nonlocal found_hwnd
        if not user32.IsWindowVisible(hwnd):
            return True

        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True

        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or ""
        title_lower = title.lower()

        for sub in target_substrings:
            if sub in title_lower:
                found_hwnd = int(hwnd)
                return False

        return True

    enum_proc = EnumWindowsProc(callback)
    user32.EnumWindows(enum_proc, 0)

    if not found_hwnd:
        return False

    # Try bring to foreground.
    user32.ShowWindow(found_hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(found_hwnd)
    return True


def find_window_rect_by_title_substrings(
    substrings: Iterable[str],
) -> Optional[Tuple[int, int, int, int]]:
    """
    Return window rect (left, top, right, bottom) for the first visible match.
    """
    user32 = ctypes.windll.user32

    target_substrings = [s.lower() for s in substrings if s and s.strip()]
    if not target_substrings:
        return None

    found_hwnd: Optional[int] = None

    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def callback(hwnd, lparam) -> bool:
        nonlocal found_hwnd
        if not user32.IsWindowVisible(hwnd):
            return True

        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True

        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or ""
        title_lower = title.lower()

        for sub in target_substrings:
            if sub in title_lower:
                found_hwnd = int(hwnd)
                return False

        return True

    enum_proc = EnumWindowsProc(callback)
    user32.EnumWindows(enum_proc, 0)

    if not found_hwnd:
        return None

    rect = ctypes.wintypes.RECT()
    if not user32.GetWindowRect(found_hwnd, ctypes.byref(rect)):
        return None

    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def click_at_screen_point(x: int, y: int) -> None:
    """
    Simulate a left mouse click at screen coordinates.
    """
    user32 = ctypes.windll.user32

    # Clamp to virtual screen bounds (multi-monitor + negative coords safe).
    # SM_XVIRTUALSCREEN=76, SM_YVIRTUALSCREEN=77, SM_CXVIRTUALSCREEN=78, SM_CYVIRTUALSCREEN=79
    xv = user32.GetSystemMetrics(76)
    yv = user32.GetSystemMetrics(77)
    xw = user32.GetSystemMetrics(78)
    yh = user32.GetSystemMetrics(79)
    x = int(x)
    y = int(y)
    if xw <= 0:
        xw = 1
    if yh <= 0:
        yh = 1
    x = max(xv, min(x, xv + xw - 1))
    y = max(yv, min(y, yv + yh - 1))

    user32.SetCursorPos(int(x), int(y))

    # MOUSEEVENTF_LEFTDOWN / LEFTUP
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    user32.mouse_event(0x0004, 0, 0, 0, 0)


def get_foreground_window_title() -> str:
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value or ""


def wait_for_foreground_title(
    substrings: Iterable[str],
    *,
    timeout_s: float = 1.5,
    poll_s: float = 0.1,
) -> bool:
    target = [s.lower() for s in substrings if s and s.strip()]
    if not target:
        return False

    start = time.time()
    while time.time() - start < timeout_s:
        title = get_foreground_window_title().lower()
        if any(sub in title for sub in target):
            return True
        time.sleep(poll_s)
    return False

