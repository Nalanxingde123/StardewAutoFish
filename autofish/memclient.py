"""Client for the ClrMD reader (memtool/sdvmem).

The reader streams one JSON object per frame on stdout. This class owns that
process, parses the newest line, and exposes it as a dict. If the process dies
or stalls, `healthy` goes False and the engine releases all input until fresh game data arrives.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path


def _app_root() -> Path:
    """Directory the app lives in, for both source runs and a frozen build."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _reader_command() -> list[str] | None:
    """argv for the ClrMD reader.

    Prefers a bundled self-contained `reader/sdvmem.exe`, so the recipient does
    not need a .NET runtime installed. Falls back to `dotnet <dll>` for a source
    checkout.
    """
    root = _app_root()
    exe = root / "reader" / "sdvmem.exe"
    if exe.exists():
        return [str(exe)]
    for dll in (
        root / "memtool" / "bin" / "Release" / "net9.0" / "sdvmem.dll",
        root / "memtool" / "bin" / "Debug" / "net9.0" / "sdvmem.dll",
    ):
        if dll.exists():
            return ["dotnet", str(dll)]
    return None


@dataclass
class Snapshot:
    t: int = 0
    menu: str = ""
    mini: dict | None = None
    rod: dict | None = None
    inv: dict | None = None
    player: dict | None = None
    mods: dict | None = None
    received_at: float = 0.0
    game_pid: int = 0

    # --- automation mods (currently only EideeEasyFishing) ---
    @property
    def one_click_fishing(self) -> bool:
        """The one-click fishing mod is installed and active."""
        return bool((self.mods or {}).get("oneclick"))

    @property
    def mod_auto_hook(self) -> bool:
        """The mod hooks the fish itself, so clicking would be redundant."""
        return bool((self.mods or {}).get("autoHook"))

    @property
    def mod_skip_minigame(self) -> bool:
        """The mod completes the minigame itself; hands off."""
        return bool((self.mods or {}).get("skipMinigame"))

    @property
    def mod_max_power(self) -> bool:
        """The mod forces max cast power, so a tap is a full cast."""
        return bool((self.mods or {}).get("maxPower"))

    @property
    def stamina(self) -> float | None:
        if not self.player:
            return None
        try:
            return float(self.player.get("stamina", -1))
        except (TypeError, ValueError):
            return None

    @property
    def fishing_level(self) -> int | None:
        if not self.player:
            return None
        try:
            return int(self.player.get("fishingLevel", -1))
        except (TypeError, ValueError):
            return None

    @property
    def cast_cost(self) -> float | None:
        """Stamina a single cast costs.

        FishingRod.DoFunction: `8 - 0.1 * FishingLevel`, but the whole block is
        skipped when the rod carries an Efficient enchantment, so that case is free.
        """
        rod = self.rod or {}
        if rod.get("efficient"):
            return 0.0
        level = self.fishing_level
        if level is None or level < 0:
            return None
        return max(1.0, 8.0 - 0.1 * level)

    @property
    def free_slots(self) -> int | None:
        """Free inventory slots, or None when the reader could not determine them."""
        if not self.inv:
            return None
        try:
            return int(self.inv.get("free", -1))
        except (TypeError, ValueError):
            return None

    @property
    def in_minigame(self) -> bool:
        return self.mini is not None

    @property
    def biting(self) -> bool:
        return bool(self.rod and self.rod.get("hit"))

    @property
    def rod_out(self) -> bool:
        """True when a line is cast and we are waiting for a bite."""
        if not self.rod:
            return False
        r = self.rod
        return bool(r.get("casting") or r.get("inAir") or r.get("reeling") or not r.get("done"))


DEFAULT_DLL = Path(__file__).resolve().parent.parent / "memtool" / "bin" / "Release" / "net9.0" / "sdvmem.dll"


class MemClient(threading.Thread):
    def __init__(self, cmd: list[str] | None = None, dotnet: str = "dotnet") -> None:
        super().__init__(daemon=True, name="memclient")
        self.cmd = cmd or _reader_command()
        self.dotnet = dotnet
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._snapshot = Snapshot()
        self._stopping = threading.Event()
        self.last_error: str = ""
        self.start_count = 0
        self._spawned_at = 0.0
        # Watchdog: a reader whose ClrMD session died (game relaunched under it)
        # keeps producing snapshots whose fields are all null. Counting those
        # lets us recycle the process instead of looking broken forever.
        self._null_streak = 0

    # ------------------------------------------------------------------ process
    def _spawn(self) -> bool:
        if not self.cmd:
            self.last_error = "reader missing: expected reader/sdvmem.exe next to the app"
            return False
        try:
            # CREATE_NO_WINDOW is required, not cosmetic: the parent process is
            # pythonw (a GUI process with no console), while the reader is a
            # console-subsystem app. Without this flag Windows gives the child its own
            # console window -- an unstoppable-looking cmd window, because closing it
            # kills the reader and this loop immediately respawns another one.
            creationflags = 0
            startupinfo = None
            if os.name == "nt":
                creationflags = subprocess.CREATE_NO_WINDOW
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = subprocess.SW_HIDE
            with self._lock:
                self._snapshot = Snapshot()
            self._proc = subprocess.Popen(
                self.cmd,
                stdout=subprocess.PIPE,
                # stderr must be captured: the reader explains itself there ("Stardew
                # Valley is not running"), and swallowing it left the UI unable to say
                # anything more useful than "unavailable".
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
                startupinfo=startupinfo,
            )
            self.start_count += 1
            self._spawned_at = time.monotonic()
            return True
        except Exception as e:  # noqa: BLE001 - surfaced through last_error
            self.last_error = f"spawn failed: {e}"
            self._proc = None
            return False

    def _harvest_stderr(self) -> None:
        """Take the reader's last stderr line as the failure reason."""
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            data = proc.stderr.read()
        except Exception:
            return
        if data and data.strip():
            self.last_error = data.strip().splitlines()[-1][:200]

    def run(self) -> None:
        backoff = 0.5
        while not self._stopping.is_set():
            if self._proc is None or self._proc.poll() is not None:
                if self._proc is not None:
                    self._harvest_stderr()
                    self._proc = None
                    self._stopping.wait(min(backoff,5.0))
                    backoff = min(2*backoff,5.0)
                    continue
                if not self._spawn():
                    self._stopping.wait(min(backoff, 5.0))
                    backoff = min(backoff * 2, 5.0)
                    continue
                continue

            assert self._proc and self._proc.stdout
            line = self._proc.stdout.readline()
            if not line:
                # The reader exited. Respawn, but with exponential backoff: without it,
                # a closed game meant ~4 dotnet launches per second, forever.
                self._harvest_stderr()
                self._proc = None
                self._stopping.wait(min(backoff, 5.0))
                backoff = min(backoff * 2, 5.0)
                continue
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "error" in data:
                self.last_error = str(data["error"])
                continue
            inv = data.get("inv") or {}
            looks_dead = (
                not data.get("rod")
                and int(inv.get("used", 0)) < 0
                and not data.get("menu")
            )
            self._null_streak = self._null_streak + 1 if looks_dead else 0
            if self._null_streak > 120 and self._proc is not None:
                # ~2 s of empty reads: the session is stale, recycle the reader.
                self.last_error = "reader returned empty snapshots; restarting it"
                try:
                    self._proc.kill()
                except Exception:
                    pass
                self._proc = None
                self._null_streak = 0
                continue

            snap = Snapshot(
                game_pid=int(data.get("pid", 0)),
                t=int(data.get("t", 0)),
                menu=str(data.get("menu", "")),
                mini=data.get("mini"),
                rod=data.get("rod"),
                inv=data.get("inv"),
                player=data.get("player"),
                mods=data.get("mods"),
                # Same clock as the engine loop (perf_counter). Using monotonic() here
                # mixed two different time sources: on Windows they differ by hundreds
                # of milliseconds, which made the cast predictor think every snapshot
                # was 0.05 s old and release far too early (never a perfect cast).
                received_at=time.perf_counter(),
            )
            with self._lock:
                self._snapshot = snap
            backoff = 0.5
            self.last_error = ""

    # --------------------------------------------------------------------- api
    @property
    def snapshot(self) -> Snapshot:
        with self._lock:
            return self._snapshot

    @property
    def healthy(self) -> bool:
        s = self.snapshot
        return (self._proc is not None and self._proc.poll() is None
                and not self.last_error and s.received_at > 0 and (time.perf_counter() - s.received_at) < 0.5)

    def stop(self) -> None:
        self._stopping.set()
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
