"""Entry point.

Wrapped so a failure during import or startup leaves a log file, instead of only a
traceback dialog that a friend cannot act on.
"""

import datetime
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _write_crash_log(text: str) -> str:
    bases = [
        os.environ.get("LOCALAPPDATA"),
        os.environ.get("TEMP"),
        os.path.dirname(os.path.abspath(sys.argv[0] if sys.argv else ".")),
    ]
    for base in bases:
        if not base:
            continue
        try:
            folder = os.path.join(base, "StardewAutoFish")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, "startup-error.log")
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(f"\n=== {datetime.datetime.now().isoformat()} ===\n{text}\n")
            return path
        except Exception:
            continue
    return "(no writable location for a log)"


def _single_instance() -> bool:
    """True when we are the only instance.

    Two copies fight over the same global hotkeys (RegisterHotKey is system-wide), so
    the visible panel can end up with hotkeys owned by a hidden second instance and
    look completely unresponsive. Refuse to start twice.
    """
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, "Local\\StardewAutoFish_SingleInstance")
        # 183 = ERROR_ALREADY_EXISTS
        if kernel32.GetLastError() == 183:
            return False
        globals()["_INSTANCE_MUTEX"] = handle      # keep it alive for the process
        return True
    except Exception:
        return True                                 # never block startup on this


def _focus_existing_window() -> bool:
    """Bring the already-running panel to the front. Returns True if one was found."""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32

        found: list[int] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum(hwnd, _lparam):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if buf.value in ("星露谷自动钓鱼", "Stardew Auto Fish"):
                    found.append(hwnd)
            return True

        user32.EnumWindows(_enum, 0)
        if not found:
            return False
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)          # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def main() -> None:
    from autofish.winutil import enable_dpi_awareness

    # Before creating a window: otherwise a 2560x1600 screen at 150% reports
    # 1707x1067 and every coordinate is off by 1.5x.
    enable_dpi_awareness()

    if sys.argv[1:] == ["--self-check"]:
        from autofish.gui import App
        from autofish.memclient import _reader_command
        panel = App(offline=True)
        panel.root.update_idletasks()
        ok = bool(_reader_command()) and bool(panel.status_var.get())
        panel.root.destroy()
        raise SystemExit(0 if ok else 2)

    if not _single_instance():
        # Two copies fight over the same system-wide hotkeys, and the loser looks
        # "unresponsive" because its hotkeys never fire. Instead of a dialog that may
        # be missed, just bring the running panel to the front.
        if not _focus_existing_window():
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showwarning("已经在运行 / Already running", "星露谷自动钓鱼已经在运行了。\nStardew Auto Fish is already running.")
            root.destroy()
        return

    from autofish.gui import main as run_app

    run_app()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        details = traceback.format_exc()
        log_path = _write_crash_log(details)
        try:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(
                "启动失败 / Startup failed",
                f"{details[-1500:]}\n\n日志 / Log\n{log_path}\n\n分享前请隐藏个人信息。Remove private details before sharing.",
            )
            root.destroy()
        except Exception:
            pass
        raise
