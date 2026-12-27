"""The state machine that actually fishes.

Sensing is memory only (`memtool/sdvmem`): exact floats for the bar, the fish,
the catch progress and the bite flag. Reading the local player's own objects is
also what keeps co-op safe -- another player's rod can never trigger us.

Control is a rolling-horizon search over the exact one-tick bar model
(autofish/minigame.py).
"""

from __future__ import annotations

import ctypes
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .control import FishingInput


@dataclass
class Stats:
    bites: int = 0
    caught: int = 0
    missed: int = 0
    perfect: int = 0
    last_duration: float = 0.0


class Velocity:
    """Finite-difference velocity with light smoothing.

    The memory reader gives positions, not velocities, so this recovers them.
    Guarded against dropped frames: a long dt would otherwise produce a huge
    spike and a violent control decision.
    """

    def __init__(self, alpha: float = 0.5, max_dt: float = 0.1) -> None:
        self.alpha = alpha
        self.max_dt = max_dt
        self._prev: float | None = None
        self._prev_t: float | None = None
        self.value = 0.0

    def reset(self) -> None:
        self._prev = None
        self._prev_t = None
        self.value = 0.0

    def update(self, x: float, t: float) -> float:
        if self._prev is None or self._prev_t is None:
            self._prev, self._prev_t = x, t
            return 0.0
        dt = t - self._prev_t
        if dt <= 0:
            return self.value
        if dt > self.max_dt:
            self._prev, self._prev_t = x, t
            return self.value
        raw = (x - self._prev) / dt
        self.value += (raw - self.value) * self.alpha
        self._prev, self._prev_t = x, t
        return self.value


class Engine(threading.Thread):
    def __init__(self, cfg: Config, events: "queue.Queue", log: "queue.Queue") -> None:
        super().__init__(daemon=True, name="engine")
        self.cfg = cfg
        self.events = events
        self.log = log
        self.input = FishingInput(cfg.input_mode)

        self.enabled = False
        # continuous fishing: after each catch, cast again unless the inventory is full
        self.loop_mode = False
        self.state = "idle"
        self.stats = Stats()
        self.source = "none"
        self.fps = 0.0
        self.last_error = ""
        self.live: dict = {}
        self._stopping = threading.Event()
        # -inf, not 0: the cooldown is measured against an arbitrary clock, so a
        # zero start would swallow the first bite whenever the clock starts small.
        self._last_click = -1e9
        self._mini_started = 0.0
        # co-op safety: hook only on a rising edge of the LOCAL player's bite flag.
        # `hit` stays true across a whole bite, so a level-triggered check would
        # click repeatedly and could fire on a partner's fish.
        self._hit_prev = False
        self._nibbling_prev = False
        self._last_mem_warn = -1e9
        self._mem_down_since = 0.0
        self._last_sample = 0.0
        self._last_abort_log = -1e9
        self._last_rod_sig = ""
        self._hooked_at = 0.0
        self._hook_retries = 0
        self._mods: dict = {}
        self._mini_ctrl: object | None = None
        # Inputs we have already sent; the last `latency` of them are the ones the
        # game will apply next. Rolled through them, the plan starts from a real
        # state instead of one that has moved on (measured +3/43 in replay).
        self._mini_hist: list[bool] = []
        from .telemetry import MinigameTrace
        self._trace = MinigameTrace(enabled=getattr(self.cfg, "trace", False))
        self._cast_at = 0.0
        self._cast_press_at = 0.0
        self._cast_released_at = 0.0
        self._cast_tries = 0
        self._charge_seen = 0.0
        self._charge_rising = False
        self._charge_started_at = 0.0
        self._release_at = None
        self._last_release_remaining = None
        self._next_cast_at = 0.0
        # diagnostics: a plain file is the only thing a user can send back when
        # "it does nothing" happens on a machine I cannot see.
        self.journal_path = self._init_journal()
        self._last_progress = 0.0
        self._bar_v = Velocity()
        self._fish_v = Velocity()


        self._mem = None

    # --------------------------------------------------------------- lifecycle
    def _frame_interval(self) -> float:
        """Control rate: 60 Hz only while it actually matters.

        The tool spends most of its life idle (menus, walking, switched off) and the
        old code still spun the full loop at 60 Hz. 60 Hz is only needed for the
        minigame controller and for the cast/charge sequence; catching a bite edge is
        fine at 30 Hz because the bite window is ~0.8 s.
        """
        if not self.enabled and not self.loop_mode:
            return 1.0 / 8.0
        if self.state == "charging":
            # The perfect-cast window is ~10 ms; 60 Hz cannot resolve it reliably.
            return 1.0 / 125.0
        if self.state in ("minigame", "wait-cast", "cast-check", "hooked"):
            return 1.0 / 60.0
        # A line is in the water: 60 Hz halves the delay between the bite and our click
        # (33 ms -> 16 ms), which is the difference between hooking and losing the fish.
        # Only while a line is out -- idle stays at 30 Hz.
        if getattr(self, "_line_out_prev", False):
            return 1.0 / 60.0
        return 1.0 / 30.0

    def _log_profile(self) -> None:
        """Re-read everything that can change with level or equipment, and record it.

        Triggered when fishing is switched on (not at app start): by then the player
        has the rod in hand, so the rod, its enchantments and the level are the ones
        actually in use. Positions/bar height are read every frame regardless; this is
        the slower-moving equipment profile.
        """
        mem = self._mem
        if mem is None:
            return
        snap = mem.snapshot
        rod = snap.rod or {}
        player = snap.player or {}
        inv = snap.inv or {}
        self._journal(
            "profile: fishingLevel={} rodLevel={} efficient={} enchant={} "
            "stamina={} maxStamina={} items={}/{} castCost={} mods={}".format(
                snap.fishing_level, rod.get("rodLevel"), rod.get("efficient"),
                rod.get("enchantments") or [], snap.stamina, player.get("maxStamina"),
                inv.get("used"), inv.get("cap"), snap.cast_cost, snap.mods))

    def t(self, zh, en):
        return en if self.cfg.language == "en" else zh

    def toggle(self) -> bool:
        self.enabled = not self.enabled
        if not self.enabled:
            self.input.release_all()
            self.state = "idle"
        if self.enabled:
            self._log_profile()
        text = self.t("自动钓鱼：开", "Auto fishing on") if self.enabled else self.t("自动钓鱼：关", "Auto fishing off")
        self.events.put(("toast", text, self.enabled))
        self.events.put(("enabled", self.enabled))
        self.log.put(text)
        return self.enabled

    def toggle_loop(self) -> bool:
        """Continuous fishing: recast after every catch until the inventory is full."""
        self.loop_mode = not self.loop_mode
        if self.loop_mode and not self.enabled:
            # Asking for continuous fishing implies wanting the bot on.
            self.enabled = True
            self.events.put(("enabled", True))
        if not self.loop_mode and self.state in ("wait-cast", "charging", "cast-check"):
            self.input.release_all()
            self.state = "armed"
        if self.loop_mode:
            # Cast as soon as the line is free; the tick handler checks isFishing.
            self._next_cast_at = 0.0
        if self.loop_mode:
            self._log_profile()
        text = self.t("连续钓鱼：开", "Auto cast on") if self.loop_mode else self.t("连续钓鱼：关", "Auto cast off")
        self.events.put(("toast", text, self.loop_mode))
        self.events.put(("loop", self.loop_mode))
        self.log.put(text)
        self._journal(f"loop_mode={self.loop_mode}")
        return self.loop_mode

    def stop(self) -> None:
        self._stopping.set()
        self.input.release_all()
        if self._mem is not None:
            self._mem.stop()

    # ------------------------------------------------------------------ helpers
    @property
    def _strength(self) -> int:
        try:
            return max(1, min(10, int(getattr(self.cfg, "strength", 5))))
        except (TypeError, ValueError):
            return 5

    @property
    def _strength_t(self) -> float:
        return (self._strength - 1) / 9.0

    @property
    def lead_fish(self) -> float:
        """How far ahead to aim at the FISH, in seconds.

        Kept separate from the bar term on purpose: aiming far ahead of a
        fast-darting fish overshoots, so this one stays modest.
        """
        return 0.20 + 0.12 * self._strength_t

    @property
    def lead_bar(self) -> float:
        """How much of the bar's OWN velocity to compensate, in seconds.

        This is the damping term. Without it the bar cannot brake and every fish
        escapes: in the faithful simulator lead_bar=0 scores 0% on every difficulty.
        It must be LARGER than the fish term, and larger still for the legendary fish,
        which is why one shared constant could not work for both.
        """
        return 0.28 + 0.20 * self._strength_t

    @property
    def deadzone_frac(self) -> float:
        """Tolerated error as a FRACTION of the bar height, not an absolute value.

        bobberBarHeight is `96 + FishingLevel * 8` (plus a beginner-rod bonus), so it
        ranges roughly 96..176. A fixed pixel deadzone would be twice as strict at
        level 1 as at level 10 and would chatter on a fresh character. Scaling by the
        height keeps the feel identical as the player levels up or swaps rods.
        """
        return 0.030 - 0.016 * self._strength_t

    def _init_journal(self):
        from .config import CONFIG_PATH

        if not getattr(self.cfg, "journal", True):
            return None

        candidates = []
        if CONFIG_PATH is not None:
            candidates.append(CONFIG_PATH.parent / "session.log")
        import os

        tmp = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP")
        if tmp:
            candidates.append(Path(tmp) / "StardewAutoFish" / "session.log")
        for path in candidates:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                # Append, never truncate: wiping the previous run destroys the evidence
                # exactly when it is most needed.
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(f"\n=== session {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
                return path
            except Exception:
                continue
        return None

    def _journal(self, text: str) -> None:
        if self.journal_path is None:
            return
        try:
            with open(self.journal_path, "a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%H:%M:%S')} {text}\n")
        except Exception:
            self.journal_path = None

    def _set_state(self, state: str) -> None:
        # Kept for callers that want an explicit transition; the run loop also
        # records transitions it observes on its own.
        self.state = state

    def _ensure_memory(self):
        if self._mem is None:
            from .memclient import MemClient

            self._mem = MemClient()
            self._mem.start()
            self.log.put(self.t("内存读取器已启动（ClrMD）", "Memory reader started"))
        return self._mem

    # --------------------------------------------------------------------- loop
    def run(self) -> None:
        # Windows' default timer granularity is 15.6 ms, so sleeping the remainder
        # of a 16.7 ms frame actually sleeps ~31 ms and the control loop halves to
        # 32 Hz. Raising it to 1 ms makes 60 Hz reachable.
        timer_raised = False
        deadline = time.perf_counter()
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
            timer_raised = True
        except Exception:
            pass

        self.log.put(self.t("引擎已启动", "Engine started"))
        # Connect eagerly, not on first activation: the panel should be able to
        # tell you "memory OK / memory broken" before you press the hotkey, and
        # a broken reader is the one failure you must not discover mid-fight.
        self._ensure_memory()
        frame_count = 0
        fps_mark = time.perf_counter()
        last = time.perf_counter()

        while not self._stopping.is_set():
            now = time.perf_counter()
            # FPS is a display detail: count frames and divide once per half second,
            # instead of summing a rolling window on every tick.
            frame_count += 1
            elapsed = now - fps_mark
            if elapsed >= 0.5:
                self.fps = frame_count / elapsed
                frame_count = 0
                fps_mark = now
            last = now

            try:
                prev_state = self.state
                self._tick(now)
                if self.state != prev_state:
                    self._journal(f"state {prev_state} -> {self.state}")
                # Once a second while waiting: enough to see whether the bite flag
                # ever moves, without flooding the file at 60 Hz.
                if self.state == "armed" and now - self._last_sample > 1.0:
                    self._last_sample = now
                    self._journal(f"armed sample {self.source} {self.live}")
            except Exception as e:  # noqa: BLE001 - never let the loop die
                self.last_error = f"{type(e).__name__}: {e}"
                self.log.put(self.t("错误：","Error: ") + self.last_error)
                self._journal(f"ERROR {self.last_error}")
                self.input.release_all()
                time.sleep(0.2)

            # Absolute deadline: sleeping the *remaining* time every tick lets the
            # ~1 ms sleep overshoot accumulate, which measured 56.2 Hz instead of 60.
            target = self._frame_interval()
            deadline += target
            slack = deadline - time.perf_counter()
            if slack > 0:
                time.sleep(slack)
            elif slack < -0.05:            # fell far behind: resync instead of spinning
                deadline = time.perf_counter()

        self.input.release_all()
        if timer_raised:
            try:
                ctypes.windll.winmm.timeEndPeriod(1)
            except Exception:
                pass

    def _tick(self, now: float) -> None:
        if not self.enabled:
            if self.input.is_down:
                self.input.release_all()
            self.state = "idle"
            self.live = {}
            return

        # Cached for a second: an EnumWindows sweep on every frame was pointless
        # work in the 60 Hz path.
        win = find_game_window_cached()
        if win is None:
            self.state = "no-game"
            self.input.release_all()
            return

        if win.w < 100 or win.h < 100:
            # Minimised: nothing to read and nothing to click. IsIconic is the
            # authoritative check; the size test is the fallback for windows that
            # report a 0x0 client rect for other reasons.
            from .winutil import is_minimized

            if is_minimized(win.hwnd) or win.w == 0:
                self.state = "minimized"
                self.input.release_all()
                return

        if self.cfg.require_foreground:
            from .winutil import is_foreground

            if not is_foreground(win.hwnd):
                # Never fight the user for the mouse when the game is not focused.
                self.input.release_all()
                self.state = "not-foreground"
                return

        mem = self._ensure_memory()
        if mem is not None and mem.healthy:
            self._mem_down_since = 0.0
            snap = mem.snapshot
            if getattr(snap, "game_pid", 0):
                from .winutil import window_pid
                if window_pid(win.hwnd) != snap.game_pid:
                    self.input.release_all()
                    self.state = "no-game"
                    return
            self.last_error = ""
            self.source = "memory"
            self.live = {"menu": snap.menu, "mini": snap.mini, "rod": snap.rod,
                         "inv": snap.inv}
            self._line_out_prev = self._line_out(snap)
            self._mods = snap.mods or {}
            sig = self._rod_signature(snap)
            if sig != self._last_rod_sig:
                self._last_rod_sig = sig
                self._journal(f"rod {sig}")
            if snap.in_minigame and snap.mini:
                if snap.mod_skip_minigame:
                    # EideeEasyFishing's SkipMinigame: the mod completes it alone.
                    # Pressing here would fight it (and can cancel the catch).
                    if self.state != "minigame":
                        self.state = "minigame"
                        self._mini_started = now
                        self._journal("minigame start (mod handles it; hands off)")
                    self._last_progress = float(snap.mini.get("progress", 0.0) or 0.0)
                    return
                self._play_minigame(now, snap.mini)
                self._hit_prev = False
                return

            # Any OTHER menu (treasure chest, shop, inventory, a letter...) means the
            # player is interacting with the game, not fishing. Pressing buttons there
            # is how you buy a stack of seeds by accident, and it is also what made the
            # rare "caught a chest" case look like a hang: the menu stayed open and the
            # loop kept trying to cast underneath it. Wait it out instead.
            menu = snap.menu or ""
            if menu and "BobberBar" not in menu:
                if self.state != "menu-open":
                    self.input.release_all()
                    self.state = "menu-open"
                    self._journal(f"paused: menu open ({menu.rsplit('.', 1)[-1]})")
                return
            if self.state == "menu-open":
                self._journal("resumed: menu closed")
                self.state = "armed"

            if self.state == "minigame":
                self._finish_minigame(now)

            # Auto-cast sequence (continuous fishing). Runs before bite detection so a
            # pending cast is not mistaken for a waiting line.
            if self.state in ("wait-cast", "charging", "cast-check"):
                self._cast_tick(now, snap)
                return

            hit = snap.biting
            nibbling = bool(snap.rod and snap.rod.get("nibbling"))

            # ---- bite detection ----
            # Verified against the decompiled game code, not guessed:
            #   if (fishingBiteAccumulator > timeUntilFishingBite) {
            #       isNibbling = true;            <-- the fish bit, click now
            #       who.PlayFishBiteChime();
            #   }
            #   ... else if (!hit && who.IsLocalPlayer) { hit = true; ... }  <-- hook succeeded
            # `isNibbling = true` appears exactly once in FishingRod, so it cannot be
            # a cosmetic nibble. `hit` only becomes true AFTER a successful click,
            # which is why waiting on it deadlocked.
            if nibbling and not self._nibbling_prev:
                self._nibbling_prev = True
                if snap.mod_auto_hook:
                    # HitAutomatically: the mod clicks for us. A second click can skip
                    # or cancel the catch animation, so stay out of it.
                    if now - getattr(self, "_last_autohook_log", -1e9) > 10.0:
                        self._last_autohook_log = now
                        self._journal("BITE(nibbling): mod auto-hooks, not clicking")
                    return
                self._journal("BITE(nibbling) -> click")
                self._hook(now)
                return
            self._nibbling_prev = nibbling

            # Secondary: a successful-hook flag flipping on its own (other builds).
            # Skipped while we already own the hook: a second click ~0.5s later can
            # interrupt the hook animation.
            if hit and not self._hit_prev and self.state != "hooked":
                self._hit_prev = True
                self._journal("BITE(hit) -> click")
                self._hook(now)
                return
            self._hit_prev = hit

            # Stay in "hooked" until the minigame shows up or the bite ends. This must
            # come BEFORE the armed fallback: an unconditional `state = "armed"` here
            # would reset the state on the very next frame and make this branch dead.
            if self.state == "hooked":
                # Retry only while the hook has NOT taken. The old condition was
                # `if hit`, i.e. it clicked again after the hook had already succeeded
                # (useless: the minigame is simply still animating) and never retried
                # when the click had actually failed. That inversion is why ~13% of
                # bites ended with nothing.
                if (not hit and self._hook_retries < 2
                        and (now - self._hooked_at) > 0.25):
                    self._hook_retries += 1
                    self._journal(f"retry hook click #{self._hook_retries} (no hook yet)")
                    self.input.click(60)
                elif not hit and (now - self._hooked_at) > 1.5:
                    # No minigame and no hook. Junk is pulled out by the game itself
                    # with no click and no minigame, so "caught nothing" is the honest
                    # wording; the bag count tells the two cases apart.
                    self._journal("bite ended with no hook (junk has no minigame; otherwise the fish escaped)")
                    self.state = "armed"
                return

            # Not holding a rod (switched to a pickaxe, tool upgrade, etc.): do nothing
            # and say so once in a while, instead of silently sitting there.
            if self.loop_mode and snap.rod is None:
                if now - getattr(self, "_last_norod_log", -1e9) > 5.0:
                    self._last_norod_log = now
                    self._journal("loop: no fishing rod in hand")
                self.state = "armed"
                return

            # Continuous fishing drives itself from the rod state: no line out and no
            # minigame means it is time to cast. This is also what covers junk catches,
            # which never open a minigame at all. The busy check is here (not only in
            # _cast_tick) so the state does not churn armed<->wait-cast every frame
            # while the cast is still in the air.
            if (self.loop_mode and snap.rod is not None
                    and not self._line_out(snap) and not self._busy(snap)
                    and now >= self._next_cast_at):
                # Checked again here, right before casting: the inventory reader is
                # cached for 300 ms, so the check at minigame-end can be stale by one
                # catch. This one is as fresh as the cache allows and is the one that
                # actually decides whether to spend a cast.
                free = snap.free_slots
                if free is not None and free <= 0:
                    self.loop_mode = False
                    self.events.put(("toast", self.t("背包已满，连续钓鱼已停止", "Inventory full. Auto cast stopped."), False))
                    self.events.put(("loop", False))
                    self._journal("loop stopped: inventory full (pre-cast check)")
                    self.state = "armed"
                    return

                # A cast costs 8 - 0.1 * FishingLevel stamina. Do not spend the last
                # of it (you cannot fish at 0), and do not silently stall either.
                cost = snap.cast_cost
                stamina = snap.stamina
                if cost is not None and stamina is not None and stamina < cost:
                    self.loop_mode = False
                    self.events.put(("toast", self.t("体力不足，连续钓鱼已停止", "Low energy. Auto cast stopped."), False))
                    self.events.put(("loop", False))
                    self._journal(f"loop stopped: stamina {stamina:.0f} < cost {cost:.0f}")
                    self.state = "armed"
                    return
                self.state = "wait-cast"
                self._cast_at = now
                return

            self.state = "armed"
            return

        # Memory is the only sensor. If the reader is unavailable we stop and say
        # so: there is nothing else to fall back on.
        if self._mem_down_since == 0.0:
            self._mem_down_since = now
        self.input.release_all()
        self.source = "unavailable"
        self.state = "read-failed"
        self._warn_memory_unavailable(mem)

    def _warn_memory_unavailable(self, mem) -> None:
        """Fail loudly, but don't flood the log at 60 Hz."""
        now = time.perf_counter()
        if now - self._last_mem_warn < 10.0:
            return
        self._last_mem_warn = now
        reason = getattr(mem, "last_error", "")
        if "reader missing" in reason:
            self.log.put(self.t("缺少 reader/sdvmem.exe，请完整解压。", "Missing reader/sdvmem.exe. Extract the entire ZIP."))
        elif "not running" in reason:
            self.log.put(self.t("等待游戏启动。", "Waiting for the game."))
        else:
            self.log.put(self.t("无法读取游戏，已暂停操作。请检查游戏和读取器。",
                                "Game data unavailable. Input paused. Check the game and reader."))
        self._journal(f"reader unavailable {reason}")

    # ------------------------------------------------------------------ actions
    def _hook(self, now: float) -> None:
        if now - self._last_click < self.cfg.click_cooldown:
            return
        # 60 ms, not 30: the game polls input once per frame (~16.7 ms), so a 30 ms
        # press spans under two frames and can straddle a poll. Three frames is safer.
        self.input.click(60)
        self._last_click = now
        self.stats.bites += 1
        self.state = "hooked"
        self._hooked_at = now
        self._hook_retries = 0
        self._journal("BITE -> click")
        self.log.put(self.t("咬钩 → 拉杆", "Bite detected. Hook set."))

    def _play_minigame(self, now: float, mini: dict) -> None:
        """Drive the minigame with the exact model from autofish.minigame.

        The old implementation aligned the bar CENTRE with the fish, which is off by
        30 logical pixels, and estimated velocities from position differences. Both are
        fixed here: the game's own speed/target fields are used, the capture geometry is
        F + 44 - H <= B <= F + 16, and the policy is a rolling-horizon search over the
        exact one-tick bar model.
        """
        from .minigame import MiniState, make_controller

        bar_top = float(mini.get("barPos", 0.0))
        bar_h = float(mini.get("barH", 0.0) or 0.0)
        fish_y = float(mini.get("fishPos", 0.0))
        progress = float(mini.get("progress", 0.0) or 0.0)

        if self.state != "minigame":
            self.state = "minigame"
            self._mini_started = now
            self._bar_v.reset()
            self._fish_v.reset()
            kind = getattr(self.cfg, "minigame_controller", "mpc")
            if str(kind).lower() == "mpc":
                from .minigame import MpcController
                self._mini_ctrl = MpcController(
                    horizon=getattr(self.cfg, "mpc_horizon", 24),
                    group=getattr(self.cfg, "mpc_group", 4),
                    ahead=getattr(self.cfg, "mpc_ahead", 0))
            else:
                self._mini_ctrl = make_controller(kind)
            self._journal(
                f"minigame start bar={bar_top:.1f} h={bar_h} fish={fish_y:.1f} "
                f"difficulty={mini.get('difficulty')} motion={mini.get('motion')} "
                f"controller={getattr(self.cfg, 'minigame_controller', 'mpc')}")
            self._trace.enabled = bool(self.cfg.trace)
            self._trace.start({
                "difficulty": mini.get("difficulty"), "motion": mini.get("motion"),
                "bar_h": bar_h, "strength": self._strength,
                "controller": getattr(self.cfg, "minigame_controller", "mpc"),
            })

        decision = None
        latency = max(0, int(getattr(self.cfg, "input_latency_ticks", 2)))
        # held must be what the game sampled, not what we commanded: they differ by
        # the whole input latency, and every projection starts from this value.
        applied_held = bool(mini.get("held", self.input.is_down))
        state = MiniState.from_snapshot(mini, applied_held)
        if state is not None and self._mini_ctrl is not None:
            pending = self._mini_hist[-latency:] if latency else []
            decision = self._mini_ctrl.decide(state, pending=list(pending))

        if decision is None:
            # Legacy fallback: older reader without the physics fields.
            bar_center = bar_top + bar_h * 0.5
            bar_v = self._bar_v.update(bar_center, now)
            fish_v = self._fish_v.update(fish_y, now)
            target = fish_y + fish_v * self.lead_fish + self.cfg.bias
            err = (bar_center + bar_v * self.lead_bar) - target
            deadzone = max(1.0, bar_h * self.deadzone_frac)
            if err > deadzone:
                decision = True
            elif err < -deadzone:
                decision = False
            else:
                decision = self.input.is_down

        # Hard safety: never let the bar build more speed than it can brake away
        # from within the remaining distance to the goal. This is what stops the
        # long "coasting past the fish" excursions the traces showed.
        if state is not None and decision is not None:
            import math
            gap = abs(state.b - __import__('autofish.minigame', fromlist=['x']).bar_goal(state.f, state.h))
            v_safe = math.sqrt(2.0 * 0.25 * max(0.0, gap - 0.5)) + 1.5
            if abs(state.v) > v_safe:
                decision = state.v > 0.0      # brake: press while moving down

        if decision and not self.input.is_down:
            self.input.press()
        elif not decision and self.input.is_down:
            self.input.release()
        self._mini_hist.append(bool(self.input.is_down))
        if len(self._mini_hist) > 16:
            del self._mini_hist[:-8]

        self._last_progress = progress
        if self._trace.enabled:
            age_ms = max(0.0, (now - float(getattr(getattr(self._mem, "snapshot", None), "received_at", now))) * 1000.0)
            self._trace.write(
                t=round(now, 4), age_ms=round(age_ms, 1), bar=round(bar_top, 3),
                v=round(float(mini.get("barSpeed", 0.0)), 4), h=bar_h,
                fish=round(fish_y, 3), vf=round(float(mini.get("fishSpeed", 0.0)), 4),
                target=mini.get("fishTarget", -1), sink=mini.get("fishSink", 0),
                motion=mini.get("motion", -1), difficulty=mini.get("difficulty", -1),
                covered=bool(mini.get("inBar", False)),
                # The game's own sampled input. Recording our send state instead
                # makes the trace blind to the latency it is supposed to measure.
                held=bool(mini.get("held", self.input.is_down)),
                want=decision, progress=round(progress, 5))

        self.live.update({
            "bar_top": round(bar_top, 2),
            "bar_h": bar_h,
            "fish_y": round(fish_y, 2),
            "bar_v": round(float(mini.get("barSpeed", 0.0)), 2),
            "fish_v": round(float(mini.get("fishSpeed", 0.0)), 2),
            "progress": round(progress, 3),
            "holding": self.input.is_down,
        })

    @staticmethod
    def _line_out(snap) -> bool:
        """True when a line is actually in the water waiting for a bite."""
        rod = getattr(snap, "rod", None) or {}
        # While the fish is being pulled up the line is finished, even if isFishing
        # has not been cleared yet.
        return bool(rod.get("fishing")) and not bool(rod.get("pulling"))

    @staticmethod
    def _busy(snap) -> bool:
        """True when pressing would cancel an in-progress cast or reel-in.

        Only states that genuinely own the mouse count. Two exclusions matter:
        * pullingOutOfWater: during the caught-fish display a press is the ONLY way to
          dismiss it (the game dismisses on click/held button), so it must not block.
        * isNibbling: the game leaves it true after a failed hook, and treating it as
          busy locked the loop in "aborted: rod is busy" forever. A real line in the
          water is already covered by isFishing.
        """
        rod = getattr(snap, "rod", None) or {}
        if rod.get("pulling"):
            return False
        return bool(rod.get("fishing") or rod.get("casting")
                    or rod.get("inAir") or rod.get("reeling"))

    @staticmethod
    def _power(snap) -> float:
        rod = getattr(snap, "rod", None) or {}
        try:
            return float(rod.get("power", 0.0))
        except (TypeError, ValueError):
            return 0.0

    def _rod_signature(self, snap) -> str:
        """Compact fingerprint of the rod flags, for the journal.

        Logging only changes turns an opaque "it got stuck" into an exact sequence.
        """
        rod = getattr(snap, "rod", None) or {}
        keys = ("fishing", "pulling", "nibbling", "casting", "inAir", "reeling",
                "hit", "caught", "done")
        bits = "".join("1" if rod.get(k) else "0" for k in keys)
        try:
            power = float(rod.get("power", 0.0))
        except (TypeError, ValueError):
            power = 0.0
        return f"{bits} p={power:.2f}"

    def _cast_tick(self, now: float, snap) -> None:
        """Press, charge to full, release.

        The charge is read from the game (FishingRod.castingPower, 0..1) instead of
        timed: the bar fills at 0.001/ms and *bounces back* once it hits 1.0, so a
        fixed delay either casts short or casts while the bar is falling. The game
        checks `castingPower > 0.99` when the button is released, so the release has to
        be aimed slightly early to account for read-out and input latency.
        """
        if self.state == "wait-cast":
            if self._busy(snap):
                # Do not spin: re-check later instead of retrying every frame.
                if now - self._last_abort_log > 2.0:
                    self._last_abort_log = now
                    self._journal("auto cast aborted: rod is busy")
                self._next_cast_at = now + 0.4
                self.state = "armed"
                return
            if now >= self._cast_at:
                self.input.press()
                self._cast_press_at = now
                self._charge_seen = self._power(snap)
                self._charge_rising = False
                self._charge_started_at = 0.0
                self._release_at = None
                self.state = "charging"
                self._journal("auto cast: press")
            return

        if self.state == "charging":
            held = now - self._cast_press_at
            power = self._power(snap)

            # One-click fishing mod with AlwaysMaxCastPower: the mod forces full power,
            # so the cast is a tap. Waiting for castingPower to climb would just waste a
            # second per cast.
            if self._mods.get("maxPower") and held >= self.cfg.fast_cast_hold:
                self.input.release()
                self._cast_released_at = now
                self.state = "cast-check"
                self._journal(f"fast cast: tap released after {held * 1000:.0f}ms")
                return

            # A DROP means the game reset the bar (beginUsingTool sets castingPower
            # back to 0), i.e. a real charge just started. Without this, the stale
            # value from the previous cast (often ~0.99) became the baseline, the
            # whole ramp-up was judged "not rising", and the hold timeout fired
            # mid-charge -- which is exactly the "charges for ages then casts at half
            # power" symptom after a catch.
            if power < self._charge_seen - 0.01:
                self._charge_seen = power
                self._charge_rising = True
                self._charge_started_at = now
            elif power > self._charge_seen + 0.004:
                self._charge_seen = power
                self._charge_rising = True
                if not self._charge_started_at:
                    self._charge_started_at = now

            charge = (now - self._charge_started_at) if self._charge_started_at else 0.0

            age = 0.0
            recv = getattr(snap, "received_at", 0.0)
            if recv:
                age = now - recv
                if not 0.0 <= age <= 0.2:
                    age = 0.0         # mismatched clock / stalled reader: assume fresh

            # Frame-targeted release. castingPower changes only once per game frame
            # (16.7 ms -> steps of ~0.0167), so a continuous "time to the top" model is
            # simply wrong at this granularity -- an Astra review caught that. Instead:
            # when we observe this frame's value one step below the perfect window, the
            # NEXT frame will read >=0.99, and a key-up sent now is processed there.
            # Releasing on the frame that already reads >=0.99 would be one frame late
            # (the bar bounces to 0.983 on the following frame).
            if self._charge_rising and power >= self.cfg.release_power:
                self.input.release()
                self._cast_released_at = now
                self.state = "cast-check"
                self._journal(f"auto cast: release at {power:.3f} "
                              f"(age {age * 1000:.0f}ms, charge {charge:.2f}s)")
                return
            if not self._charge_rising and held > 2.5:
                # The press never turned into a charge: the caught-fish display was
                # still playing. Let go and let cast-check retry, instead of holding
                # blindly for the full timeout.
                self.input.release()
                self._cast_released_at = now
                self.state = "cast-check"
                self._journal(f"auto cast: no charge after {held:.1f}s (display up) -> retry")
            elif self._charge_started_at and charge > self.cfg.cast_hold:
                self.input.release()
                self._cast_released_at = now
                self.state = "cast-check"
                self._journal(f"auto cast: release at timeout ({power:.2f})")
            return

        # cast-check
        if self._busy(snap) or getattr(snap, "in_minigame", False):
            self._journal("auto cast: line is out")
            self._cast_tries = 0
            self.state = "armed"
            return
        # The hook animation takes about a second before the minigame bar appears, so
        # retrying too early fires a stray click into that animation. The log showed a
        # retry at 0.6 s landing right next to a minigame that was already on its way.
        if now - self._cast_released_at > 1.1:
            self._cast_tries += 1
            if self._cast_tries <= 2:
                self._journal(f"auto cast: retry {self._cast_tries} (no line after release)")
                self.state = "wait-cast"
                self._cast_at = now + 0.2
            else:
                self._journal("auto cast: gave up after 3 attempts")
                self._cast_tries = 0
                self._next_cast_at = now + 2.0
                self.state = "armed"

    def _free_slots(self) -> int | None:
        mem = self._mem
        if mem is None:
            return None
        return mem.snapshot.free_slots

    def _finish_minigame(self, now: float) -> None:
        trace_path = self._trace.path
        trace_rows = self._trace.rows
        self._trace.close()
        self.input.release_all()
        duration = now - self._mini_started
        self.stats.last_duration = duration
        if self._last_progress >= 0.9:
            self.stats.caught += 1
            msg = self.t("钓上来了", "Caught")
        else:
            self.stats.missed += 1
            msg = self.t("跑了", "Escaped")
        self.log.put(f"{msg}  ·  {self._last_progress:.0%}  ·  {duration:.1f}s")
        self._journal(f"minigame end {msg} progress={self._last_progress:.2f} dur={duration:.1f}s")
        if trace_rows:
            self._journal(f"trace: {trace_rows} rows -> {trace_path}")
        self.state = "armed"
        self._last_progress = 0.0
        self._bar_v.reset()
        self._fish_v.reset()

        if self.loop_mode:
            free = self._free_slots()
            if free is None:
                self.loop_mode = False
                self.events.put(("toast", self.t("读不到背包，连续钓鱼已停止", "Inventory unavailable. Auto cast stopped."), False))
                self.events.put(("loop", False))
                self._journal("loop stopped: inventory unknown")
            elif free <= 0:
                self.loop_mode = False
                self.events.put(("toast", self.t("背包已满，连续钓鱼已停止", "Inventory full. Auto cast stopped."), False))
                self.events.put(("loop", False))
                self._journal("loop stopped: inventory full")
            else:
                # Let the main loop start the cast once the catch display is gone.
                # With the one-click mod the whole cycle is a tap + auto-catch, so the
                # next cast should follow almost immediately.
                delay = (self.cfg.fast_recast_delay if self._mods.get("oneclick")
                         else self.cfg.recast_delay)
                self._next_cast_at = now + delay
                self._journal(f"loop: cast again in {delay:.2f}s (free={free})")

# A tiny cache: looking the window up 60 times a second is unnecessary.
_cached_win = None
_cached_at = 0.0


def find_game_window_cached():
    global _cached_win, _cached_at
    now = time.perf_counter()
    if _cached_win is None or now - _cached_at > 1.0:
        from .winutil import find_game_window

        _cached_win = find_game_window()
        _cached_at = now
    return _cached_win
