"""Global input injection.

Stardew's fishing reacts to *button state*, not to hit-testing: a left click is
registered wherever the cursor happens to be, and holding the button raises the
bar during the minigame. So nothing here moves the cursor -- we only inject
button/key events through SendInput. The user's pointer is never stolen.

Two input modes are supported because key bindings differ per install:
  "mouse" -> left button down/up
  "space" -> space bar down/up (some players rebind to the action key)
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time

user32 = ctypes.windll.user32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
KEYEVENTF_KEYUP = 0x0002
VK_SPACE = 0x20


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(wt.ULONG)),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
        ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(wt.ULONG)),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("union", _INPUTUNION)]


def _send(inp: INPUT) -> None:
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


class FishingInput:
    """Idempotent press/release with a guaranteed release path."""

    def __init__(self, mode: str = "mouse") -> None:
        self.mode = mode
        self._down = False

    def _make_down(self) -> INPUT:
        inp = INPUT()
        if self.mode == "space":
            inp.type = INPUT_KEYBOARD
            inp.union.ki.wVk = VK_SPACE
            inp.union.ki.dwFlags = 0
        else:
            inp.type = INPUT_MOUSE
            inp.union.mi.dwFlags = MOUSEEVENTF_LEFTDOWN
        return inp

    def _make_up(self) -> INPUT:
        inp = INPUT()
        if self.mode == "space":
            inp.type = INPUT_KEYBOARD
            inp.union.ki.wVk = VK_SPACE
            inp.union.ki.dwFlags = KEYEVENTF_KEYUP
        else:
            inp.type = INPUT_MOUSE
            inp.union.mi.dwFlags = MOUSEEVENTF_LEFTUP
        return inp

    @property
    def is_down(self) -> bool:
        return self._down

    def press(self) -> None:
        if not self._down:
            _send(self._make_down())
            self._down = True

    def release(self) -> None:
        if self._down:
            _send(self._make_up())
            self._down = False

    def click(self, hold_ms: int = 30) -> None:
        self.press()
        time.sleep(hold_ms / 1000.0)
        self.release()

    def release_all(self) -> None:
        self.release()
