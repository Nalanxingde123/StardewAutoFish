"""Windows plumbing: DPI awareness, window lookup, client rect, focus checks."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from dataclasses import dataclass

user32 = ctypes.windll.user32

GAME_TITLES = ("Stardew Valley", "星露谷物语")


def enable_dpi_awareness() -> None:
    """Use native DPI for the panel and notifications."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_AWARE
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    x: int
    y: int
    w: int
    h: int


def _client_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wt.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y, rect.right - rect.left, rect.bottom - rect.top


def iter_windows():
    """Yield (hwnd, title) for visible top-level windows."""
    results: list[tuple[int, str]] = []
    callback_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        results.append((hwnd, buf.value))
        return True

    user32.EnumWindows(callback_type(_cb), 0)
    return results


def _title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _is_game_title(title: str) -> bool:
    return any(t.lower() in title.lower() for t in GAME_TITLES)


def find_game_window() -> WindowInfo | None:
    """Find the game window, preferring whatever is in the foreground.

    Preferring the foreground window removes a whole class of bug: when titles are
    duplicated (splash or child windows) a plain search can return a different hwnd
    than the one Windows reports as foreground, so the focus check says "not
    focused" forever and the bot never acts.

    A minimised window reports a 0x0 client rect; that means "minimised", not "gone".
    """
    fg = user32.GetForegroundWindow()
    if fg and _is_game_title(_title(fg)):
        x, y, w, h = _client_rect(fg)
        return WindowInfo(fg, _title(fg), x, y, w, h)

    for hwnd, title in iter_windows():
        if _is_game_title(title):
            x, y, w, h = _client_rect(hwnd)
            return WindowInfo(hwnd, title, x, y, w, h)
    return None


def is_minimized(hwnd: int) -> bool:
    return bool(user32.IsIconic(hwnd))


def is_foreground(hwnd: int) -> bool:
    return user32.GetForegroundWindow() == hwnd


def foreground_title() -> str:
    hwnd = user32.GetForegroundWindow()
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def window_pid(hwnd: int) -> int:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)
