"""Tkinter control panel.

Design rules after user feedback:
* fonts are ~2x the previous size -- it is read at a glance from a game window;
* only what the user actually changes or needs to see is on the main panel;
  everything diagnostic moved to a separate self.t("高级设置", "Advanced settings") window;
* hotkeys are captured by pressing the key, not typed as a string.
"""

from __future__ import annotations

import queue
import time
import tkinter as tk
from tkinter import ttk

from .config import Config, CONFIG_PATH
from .engine import Engine
from .hotkey import Hotkey, parse_combo
from .overlay import Toast

POLL_MS = 100

# One place for the type scale, so "make it bigger" is a single number.
F_STATUS = ("Microsoft YaHei UI", 28, "bold")
F_BUTTON = ("Microsoft YaHei UI", 15, "bold")
F_BODY = ("Microsoft YaHei UI", 12)
F_SMALL = ("Microsoft YaHei UI", 11)
F_LOG = ("Microsoft YaHei UI", 10)

STATE_TEXT = {
    "idle": "待命",
    "armed": "等咬钩",
    "hooked": "已拉杆",
    "minigame": "小游戏中",
    "wait-cast": "准备抛竿",
    "charging": "蓄力中",
    "cast-check": "确认抛竿",
    "not-foreground": "游戏未聚焦",
    "no-game": "没找到游戏",
    "minimized": "游戏已最小化",
    "read-failed": "读取失败",
    "reconnecting": "读取重连中",
    "menu-open": "菜单已打开（已暂停）",
}

# Tk modifier state bits on Windows
_MOD_CTRL, _MOD_SHIFT, _MOD_ALT = 0x0004, 0x0001, 0x0008
_NAMED = {
    "space": "space", "Return": "enter", "Tab": "tab", "BackSpace": "backspace",
    "Escape": "esc", "Up": "up", "Down": "down", "Left": "left", "Right": "right",
    "Home": "home", "End": "end", "Prior": "pageup", "Next": "pagedown",
    "Insert": "insert", "Delete": "delete",
}
_PURE_MODIFIERS = {"Control_L", "Control_R", "Alt_L", "Alt_R", "Shift_L", "Shift_R",
                   "Win_L", "Win_R", "Super_L", "Super_R"}


def combo_from_event(event) -> str | None:
    """Turn a Tk key event into the app's combo syntax, e.g. 'ctrl+q'."""
    keysym = event.keysym
    if keysym in _PURE_MODIFIERS:
        return None
    parts = []
    if event.state & _MOD_CTRL:
        parts.append("ctrl")
    if event.state & _MOD_ALT:
        parts.append("alt")
    if event.state & _MOD_SHIFT:
        parts.append("shift")

    if keysym in _NAMED:
        key = _NAMED[keysym]
    elif len(keysym) == 1:
        key = keysym.lower()
    elif keysym.upper().startswith("F") and keysym[1:].isdigit():
        key = keysym.lower()
    else:
        key = keysym.lower()

    parts.append(key)
    return "+".join(parts)


EN_STATES = {
    "idle":"Ready", "armed":"Waiting for a bite", "hooked":"Hook set",
    "minigame":"Reeling in", "wait-cast":"Preparing cast", "charging":"Charging",
    "cast-check":"Checking cast", "not-foreground":"Game out of focus",
    "no-game":"Waiting for game", "minimized":"Game minimized",
    "read-failed":"Reader unavailable", "reconnecting":"Reconnecting",
    "menu-open":"Paused in menu",
}


class App:
    def t(self, zh, en):
        return en if self.cfg.language == "en" else zh

    def switch_language(self):
        self.cfg.language = self.t("en", "zh")
        history = self.log_text.get("1.0", "end-1c")
        for widget in self.root.winfo_children():
            if not isinstance(widget, tk.Toplevel):
                widget.destroy()
        self._last.clear()
        self._build()
        self.log_text.configure(state="normal")
        self.log_text.insert("end", history)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
        self._sync_buttons()
        self.refresh_panel()
        if not self.cfg.save():
            self._log(self.t("语言已切换，但无法写入设置。", "Language changed for this session only."))

    def __init__(self, offline=False) -> None:
        self.cfg = Config.load()
        self.events: queue.Queue = queue.Queue()
        self.logq: queue.Queue = queue.Queue()

        self.root = tk.Tk()
        # Tk scales point fonts by DPI/72 (2.0 here), which would double them on top of
        # the sizes below. Rebase to the 96 DPI design baseline.
        try:
            self.root.tk.call("tk", "scaling", 96.0 / 72.0)
        except tk.TclError:
            pass
        self.root.option_add("*Font", ("Microsoft YaHei UI", 11))
        self.root.geometry("850x690")
        self.root.minsize(760, 640)

        self.engine = Engine(self.cfg, self.events, self.logq)
        self.toast = Toast(self.root, self.cfg.toast_seconds, self.cfg.toast_scale)
        self.hotkey = Hotkey(self.cfg.hotkey, lambda: self.events.put(("toggle",)))
        self.loop_hotkey = Hotkey(self.cfg.loop_hotkey, lambda: self.events.put(("loop-toggle",)))
        self._last: dict = {}          # last rendered values, to avoid redundant redraws

        self._build()
        if offline:
            self.root.withdraw()
            self.refresh_panel()
            return
        self.engine.start()
        self._start_hotkeys()

        self.root.after(POLL_MS, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.after(900, lambda: self.toast.show(
            self.t(f"已就绪，按 {self.cfg.hotkey.upper()} 开始", f"Press {self.cfg.hotkey.upper()} to start"), False))

    # ------------------------------------------------------------------- build
    def _build(self) -> None:
        self.root.title(self.t("星露谷自动钓鱼", "Stardew Auto Fish"))
        pad = {"padx": 18, "pady": 5}
        head = ttk.Frame(self.root)
        head.pack(fill="x", **pad)
        ttk.Label(head, text=self.root.title(), font=("Microsoft YaHei UI",14,"bold")).pack(side="left")
        self.lang_button = ttk.Button(head, text=self.t("English","中文"),command=self.switch_language)
        self.lang_button.pack(side="right")

        status = ttk.Frame(self.root)
        status.pack(fill="x", **pad)
        self.status_var = tk.StringVar(value=self.t("待命", "Ready"))
        self.status_label = tk.Label(status, textvariable=self.status_var, font=F_STATUS,
                                     fg="#2e7d32")
        self.status_label.pack(anchor="center", pady=(0, 0))
        self.detail_var = tk.StringVar(value=self.t("数据源：启动中", "Connecting to the reader"))
        ttk.Label(status, textvariable=self.detail_var, font=F_BODY, wraplength=725).pack()

        buttons = ttk.Frame(self.root)
        buttons.pack(fill="x", **pad)
        self.toggle_btn = tk.Button(buttons, text=self._toggle_text(False),
                                    font=F_BUTTON, height=2, width=16,
                                    command=self._on_toggle)
        self.toggle_btn.pack(side="left", expand=True, fill="x", padx=(0, 8))
        self.loop_btn = tk.Button(buttons, text=self._loop_text(False),
                                  font=F_BUTTON, height=2, width=16,
                                  command=self._on_loop)
        self.loop_btn.pack(side="left", expand=True, fill="x")

        stats = ttk.LabelFrame(self.root, text=self.t(" 统计 ", " Statistics "))
        stats.pack(fill="x", **pad)
        self.stats_var = tk.StringVar(value=self.t("咬钩 0 · 钓上 0 · 跑掉 0 · 最近 —", "Bites 0 · Caught 0 · Escaped 0 · Last —"))
        ttk.Label(stats, textvariable=self.stats_var, font=F_BODY).pack(
            anchor="w", padx=12, pady=8)

        settings = ttk.LabelFrame(self.root, text=self.t(" 设置 ", " Settings "))
        settings.pack(fill="x", **pad)

        ttk.Label(settings, text=self.t("开关快捷键", "Toggle fishing"), font=F_BODY).grid(
            row=0, column=0, sticky="w", padx=12, pady=6)
        self.hotkey_btn = tk.Button(settings, text=self.cfg.hotkey.upper(), font=F_BODY,
                                    width=18, command=lambda: self._capture("main"))
        self.hotkey_btn.grid(row=0, column=1, sticky="w")

        ttk.Label(settings, text=self.t("连续钓鱼键", "Toggle auto cast"), font=F_BODY).grid(
            row=1, column=0, sticky="w", padx=12, pady=6)
        self.loop_btn_key = tk.Button(settings, text=self.cfg.loop_hotkey.upper(),
                                      font=F_BODY, width=18,
                                      command=lambda: self._capture("loop"))
        self.loop_btn_key.grid(row=1, column=1, sticky="w")

        ttk.Label(settings, text=self.t("跟随强度", "Tracking strength"), font=F_BODY).grid(
            row=2, column=0, sticky="w", padx=12, pady=6)
        self.strength_var = tk.DoubleVar(value=self.cfg.strength)
        tk.Scale(settings, from_=1, to=10, orient="horizontal", variable=self.strength_var,
                 resolution=1, length=260, font=F_SMALL, showvalue=0, sliderlength=28,
                 width=18, command=self._on_strength).grid(row=2, column=1, sticky="w")
        self.strength_value = tk.Label(settings, text=str(self.cfg.strength),
                                       font=F_BODY, width=3)
        self.strength_value.grid(row=2, column=2, sticky="w")
        self.strength_hint = tk.Label(settings, text="", font=F_SMALL, fg="#616161")
        self.strength_hint.grid(row=3, column=0, columnspan=3, sticky="w", padx=12, pady=(0, 8))
        self._update_strength_hint()

        # Pin the bottom bar BEFORE the log, otherwise the expanding log pushes it
        # out of the window at these font sizes.
        bottom = ttk.Frame(self.root)
        bottom.pack(side="bottom", fill="x", **pad)
        ttk.Button(bottom, text=self.t("高级设置…", "Advanced…"), command=self._open_advanced).pack(side="right")
        self.hotkey_error = tk.Label(bottom, text="", font=F_SMALL, fg="#c62828")
        self.hotkey_error.pack(side="left")

        logf = ttk.LabelFrame(self.root, text=self.t(" 日志 ", " Activity "))
        logf.pack(fill="both", expand=True, **pad)
        self.log_text = tk.Text(logf, height=7, font=F_LOG, wrap="word")
        self.log_text.pack(fill="both", expand=True, padx=8, pady=8)
        self.log_text.configure(state="disabled")

    # ------------------------------------------------------------------ hotkeys
    def _start_hotkeys(self) -> None:
        for hk, label in ((self.hotkey, self.t("开关", "Fishing")), (self.loop_hotkey, self.t("连续钓鱼", "Auto cast"))):
            if hk.start():
                self._log(self.t(f"{label}键 {hk.combo.upper()} 已就绪", f"{label} shortcut ready · {hk.combo.upper()}"))
            else:
                msg=self.t(f"{label}键注册失败：{hk.error}", f"Cannot register {hk.combo.upper()}. Choose a different key.")
                self._log(msg)
                self.hotkey_error.configure(text=msg)

    def _capture(self, which: str) -> None:
        """Modal: press the key combination you want."""
        top = tk.Toplevel(self.root)
        top.title(self.t("按下新的快捷键", "Set shortcut"))
        top.transient(self.root)
        top.geometry("520x220")
        top.grab_set()
        ttk.Label(top, text=self.t("请按下要绑定的按键或组合\n（例如 Ctrl+Q、F8）\n按 Esc 取消", "Press a new shortcut, such as Ctrl+Q or F8.\nPress Esc to cancel."),
                  font=F_BODY, justify="center").pack(expand=True)

        def on_key(event):
            if event.keysym == "Escape":
                top.destroy()
                return
            combo = combo_from_event(event)
            if not combo:
                return                      # modifier alone: wait for a real key
            try:
                parse_combo(combo)          # validate before touching the running hotkey
            except ValueError as exc:
                self.hotkey_error.configure(text=self.t(str(exc), "Unsupported shortcut"))
                return
            self._apply_hotkey(which, combo)
            top.destroy()

        top.bind("<KeyPress>", on_key)
        top.focus_force()

    def _apply_hotkey(self, which: str, combo: str) -> None:
        if which == "main":
            target, button, label = self.hotkey, self.hotkey_btn, self.t("开关", "Fishing")
            old = self.cfg.hotkey
            self.cfg.hotkey = combo
        else:
            target, button, label = self.loop_hotkey, self.loop_btn_key, self.t("连续钓鱼", "Auto cast")
            old = self.cfg.loop_hotkey
            self.cfg.loop_hotkey = combo

        button.configure(text=combo.upper())
        if target.restart(combo):
            self.cfg.save()
            self._log(self.t(f"{label}键改为 {combo.upper()}", f"{label} shortcut changed to {combo.upper()}"))
            self.hotkey_error.configure(text="")
            self.toggle_btn.configure(text=self._toggle_text(self.engine.enabled))
            self.loop_btn.configure(text=self._loop_text(self.engine.loop_mode))
        else:
            # Registration failed (taken by another app): put everything back.
            if which == "main":
                self.cfg.hotkey = old
            else:
                self.cfg.loop_hotkey = old
            button.configure(text=old.upper())
            target.restart(old)
            self.hotkey_error.configure(text=self.t(f"{combo.upper()} 被占用，已恢复 {old.upper()}",f"{combo.upper()} unavailable. Restored {old.upper()}."))
            self._log(self.hotkey_error.cget("text"))

    # ------------------------------------------------------------------ actions
    def _toggle_text(self, on: bool) -> str:
        return (self.t("关闭自动钓鱼","Stop fishing") if on else self.t("开启自动钓鱼","Start fishing"))+"\n"+self.cfg.hotkey.upper()

    def _loop_text(self, on: bool) -> str:
        return (self.t("连续钓鱼：开","Auto cast on") if on else self.t("连续钓鱼：关","Auto cast off"))+"\n"+self.cfg.loop_hotkey.upper()

    def _on_toggle(self) -> None:
        on = self.engine.toggle()
        self.toggle_btn.configure(text=self._toggle_text(on),
                                  bg=("#ffcdd2" if on else "#e8f5e9"))

    def _on_loop(self) -> None:
        on = self.engine.toggle_loop()
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        on = self.engine.enabled
        self.toggle_btn.configure(text=self._toggle_text(on),
                                  bg=("#ffcdd2" if on else "#e8f5e9"))
        self.loop_btn.configure(text=self._loop_text(self.engine.loop_mode),
                                bg=("#bbdefb" if self.engine.loop_mode else "#f5f5f5"))

    def _on_strength(self, _value=None) -> None:
        self.cfg.strength = int(self.strength_var.get())
        self._update_strength_hint()
        self.cfg.save()

    def _update_strength_hint(self) -> None:
        s = int(self.strength_var.get())
        desc = (self.t("偏稳（绿条反应慢，适合手残鱼）", "Steady · smoother bar movement") if s <= 3 else
                self.t("均衡", "Balanced") if s <= 7 else
                self.t("偏激进（跟得紧，鱼乱窜时可能抖）", "Responsive · follows closely, may overshoot"))
        self.strength_hint.configure(text=f"{s} / 10 —— {desc}")
        if getattr(self, "strength_value", None) is not None:
            self.strength_value.configure(text=str(s))

    def _log(self, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp}] {msg}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # --------------------------------------------------------------------- poll
    def _poll(self) -> None:
        try:
            while True:
                item = self.events.get_nowait()
                if item[0] == "toggle":
                    self._on_toggle()
                elif item[0] == "loop-toggle":
                    self._on_loop()
                elif item[0] == "toast":
                    self.toast.show(item[1], bool(item[2]) if len(item) > 2 else False)
        except queue.Empty:
            pass

        try:
            while True:
                self._log(self.logq.get_nowait())
        except queue.Empty:
            pass

        self.refresh_panel()
        self.root.after(POLL_MS, self._poll)

    def refresh_panel(self):
        # Only touch widgets when the displayed value actually changed. Reconfiguring
        # two buttons and three labels on every 100 ms poll was costing more CPU than
        # the control loop itself.
        last = self._last
        state = self.engine.state
        text = self.t(STATE_TEXT, EN_STATES).get(state, state)
        if last.get("state") != (state, text):
            last["state"] = (state, text)
            self.status_var.set(text)
            self.status_label.configure(
                fg="#c62828" if self.engine.last_error else
                {"minigame": "#1565c0", "armed": "#2e7d32", "wait-cast": "#1565c0",
                 "charging": "#1565c0", "cast-check": "#1565c0",
                 "hooked": "#ef6c00"}.get(state, "#616161"))

        mem = self.engine._mem
        mem_state = self.t("连接中", "Connecting")
        if mem is not None:
            if mem.healthy:
                mem_state = self.t("已连接", "Connected")
            elif "not running" in mem.last_error:
                mem_state = self.t("等待游戏启动", "Waiting for game")
            elif "reader missing" in mem.last_error:
                mem_state = self.t("缺少读取器，请完整解压", "Reader missing. Extract the entire ZIP.")
            elif mem.last_error:
                mem_state = self.t("读取失败，正在重试", "Read failed. Retrying")
        snap = mem.snapshot if mem and mem.healthy else None
        extra = []
        if snap is not None:
            if snap.inv:
                extra.append(self.t("背包 ","Bag ")+f"{snap.inv.get('used')}/{snap.inv.get('cap')}")
            if snap.stamina is not None:
                extra.append(self.t("体力 ","Energy ")+f"{snap.stamina:.0f}")
            if snap.one_click_fishing:
                # Worth showing: it changes what the bot does (tap cast, no clicking).
                extra.append(self.t("一键钓鱼","One-click fishing"))
        detail = (self.t("内存读取 · ", "Memory reader · ")+f"{mem_state} · {self.engine.fps:.0f} Hz"
                  + ("  ·  " + "  ·  ".join(extra) if extra else ""))
        if last.get("detail") != detail:
            last["detail"] = detail
            self.detail_var.set(detail)

        s = self.engine.stats
        stats = self.t(
            f"咬钩 {s.bites} · 钓上 {s.caught} · 跑掉 {s.missed} · 最近 {s.last_duration:.1f}s",
            f"Bites {s.bites} · Caught {s.caught} · Escaped {s.missed} · Last {s.last_duration:.1f}s")
        if last.get("stats") != stats:
            last["stats"] = stats
            self.stats_var.set(stats)

        flags = (self.engine.enabled, self.engine.loop_mode)
        if last.get("flags") != flags:
            last["flags"] = flags
            self._sync_buttons()

    # ----------------------------------------------------------------- advanced
    def _open_advanced(self) -> None:
        win = tk.Toplevel(self.root)
        win.title(self.t("高级设置", "Advanced settings"))
        win.geometry("590x365")
        win.transient(self.root)
        win.grab_set()

        body = ttk.Frame(win)
        body.pack(fill="both", expand=True, padx=16, pady=12)

        fg_var = tk.BooleanVar(value=self.cfg.require_foreground)
        mode_var = tk.StringVar(value=self.cfg.input_mode)

        ttk.Checkbutton(body, text=self.t("仅游戏在前台时动作", "Only act while the game is in focus"), variable=fg_var).pack(anchor="w", pady=4)

        trace_var = tk.BooleanVar(value=self.cfg.trace)
        ttk.Checkbutton(body, text=self.t("记录每帧数据（下次钓鱼生效）", "Record frame data from the next catch"),
                        variable=trace_var).pack(anchor="w", pady=4)
        log = str(self.engine.journal_path or self.t("未启用", "Off"))
        ttk.Label(body, text=self.t("日志文件  ", "Session log  ")+log, wraplength=545).pack(anchor="w",pady=6)

        row = ttk.Frame(body)
        row.pack(anchor="w", pady=6)
        ttk.Label(row, text=self.t("输入方式：", "Input   ")).pack(side="left")
        ttk.Radiobutton(row, text=self.t("左键", "Mouse button"), value="mouse", variable=mode_var).pack(side="left")
        ttk.Radiobutton(row, text=self.t("空格", "Space"), value="space", variable=mode_var).pack(side="left")

        def save_close():
            self.cfg.require_foreground = bool(fg_var.get())
            self.cfg.input_mode = mode_var.get()
            self.cfg.trace = bool(trace_var.get())
            self.cfg.save()
            self.engine.cfg = self.cfg
            self.engine.input.release_all()
            self.engine.input.mode = self.cfg.input_mode
            self._log(self.t("高级设置已保存", "Advanced settings saved"))
            win.destroy()

        ttk.Button(body, text=self.t("保存并关闭", "Save and close"), command=save_close).pack(anchor="e", pady=12)
        ttk.Label(body, text=self.t("跟随强度在主面板上，5 = 原调参。", "Adjust strength on the main panel. Default is 5."), font=F_SMALL).pack(anchor="w")

    def _close(self) -> None:
        self.engine.stop()
        self.hotkey.stop()
        self.loop_hotkey.stop()
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    App().run()
