"""On-screen toast, visible over a borderless-windowed game.

Two properties matter and both are easy to get wrong:

* click-through: without WS_EX_TRANSPARENT the toast eats the click that the
  fishing minigame needs, and the bot sabotages itself.
* non-activating: a normal topmost window steals focus, the game stops being the
  foreground window, and the "only act when the game is focused" guard disables
  the feature. So the window is shown without being activated.
"""

from __future__ import annotations

import ctypes
import tkinter as tk

user32 = ctypes.windll.user32

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010


class Toast:
    def __init__(self, root: tk.Tk, seconds: float = 1.2, scale: float = 1.0) -> None:
        self.root = root
        self.seconds = seconds
        self.scale = scale
        self._win: tk.Toplevel | None = None
        self._after_id: str | None = None

    def show(self, text: str, on: bool) -> None:
        self._destroy()
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-alpha", 0.94)
        except tk.TclError:
            pass

        bg = "#1f7a3d" if on else "#7a1f28"
        fg = "#eafbe9" if on else "#fdeaea"
        size = max(12, int(22 * self.scale))
        label = tk.Label(win, text=text, bg=bg, fg=fg,
                         font=("Microsoft YaHei UI", size, "bold"),
                         padx=int(28 * self.scale), pady=int(14 * self.scale))
        label.pack()

        win.update_idletasks()
        w = win.winfo_reqwidth()
        h = win.winfo_reqheight()
        sw = user32.GetSystemMetrics(0)
        x = (sw - w) // 2
        y = int(sw * 0) + 96
        win.geometry(f"{w}x{h}+{x}+{y}")

        self._make_passive(win)
        self._win = win
        self._after_id = self.root.after(int(self.seconds * 1000), self._destroy)

    def _make_passive(self, win: tk.Toplevel) -> None:
        win.update_idletasks()
        hwnd = win.winfo_id()
        # winfo_id can be a child HWND; walk up to the real top-level window.
        root_hwnd = user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT = 2
        style = user32.GetWindowLongW(root_hwnd, GWL_EXSTYLE)
        new_style = style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        user32.SetWindowLongW(root_hwnd, GWL_EXSTYLE, new_style)
        user32.SetWindowPos(root_hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        user32.ShowWindow(root_hwnd, SW_SHOWNOACTIVATE)

    def _destroy(self) -> None:
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
