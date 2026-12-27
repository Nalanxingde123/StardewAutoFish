"""Global hotkey via Win32 RegisterHotKey.

pynput's GlobalHotKeys was tried first and did not fire for injected F8 presses on
this machine, even though its raw listener saw the key. RegisterHotKey has no
matching heuristics: Windows tells us when the exact combination is pressed.

Consequence: while the app runs, the combination is reserved system-wide and other
applications do not see it. That is the intent for a toggle key.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
HOTKEY_ID = 1

MODIFIERS = {
    "ctrl": MOD_CONTROL, "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN, "super": MOD_WIN, "cmd": MOD_WIN,
}

_NAMED_VK = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "tab": 0x09, "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "printscreen": 0x2C, "pause": 0x13,
}


def parse_combo(combo: str) -> tuple[int, int]:
    """Return (modifiers, virtual-key). Raises ValueError on an unknown key."""
    mods = 0
    key_vk = None
    for part in [p.strip().lower() for p in combo.replace(" ", "").split("+") if p.strip()]:
        if part in MODIFIERS:
            mods |= MODIFIERS[part]
            continue
        if part in _NAMED_VK:
            key_vk = _NAMED_VK[part]
        elif len(part) == 1 and (part.isalnum()):
            key_vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            key_vk = 0x70 + int(part[1:]) - 1
        else:
            raise ValueError(f"不认识的按键：{part}")
    if key_vk is None:
        raise ValueError("快捷键缺少主键，例如 f8 或 ctrl+alt+f")
    return mods, key_vk


class Hotkey:
    def __init__(self, combo: str, callback) -> None:
        self.combo = combo
        self.callback = callback
        self.error: str = ""
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._ok = False
        self._thread_id: int | None = None

    def start(self) -> bool:
        self._ready.clear()
        self._ok = False
        self._thread = threading.Thread(target=self._run, daemon=True, name="hotkey")
        self._thread.start()
        if not self._ready.wait(timeout=3.0):
            self.error = "快捷键线程启动超时"
            return False
        return self._ok

    def _run(self) -> None:
        try:
            mods, vk = parse_combo(self.combo)
        except ValueError as e:
            self.error = str(e)
            self._ready.set()
            return

        self._thread_id = kernel32.GetCurrentThreadId()
        if not user32.RegisterHotKey(None, HOTKEY_ID, mods, vk):
            err = kernel32.GetLastError()
            self.error = (f"RegisterHotKey 失败 (code {err})：{self.combo} "
                          f"可能已被其他程序占用")
            self._ready.set()
            return

        self._ok = True
        self._ready.set()

        msg = wt.MSG()
        try:
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret == 0 or ret == -1:
                    break
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    try:
                        self.callback()
                    except Exception:
                        pass
        finally:
            user32.UnregisterHotKey(None, HOTKEY_ID)

    def stop(self) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self._thread_id = None

    def restart(self, combo: str) -> bool:
        self.stop()
        self.combo = combo
        return self.start()
