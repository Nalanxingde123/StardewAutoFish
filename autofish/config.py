"""Persisted settings.

Config location must never be able to crash the app. A frozen build can land in a
read-only folder, `%LOCALAPPDATA%` can be redirected to OneDrive, and corporate
policy or antivirus can block directory creation outright -- all of which showed
up as a startup crash in the packaged build. So: probe several locations, and if
none is writable, run in memory with defaults.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


def _app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _candidates() -> list[Path]:
    out: list[Path] = []
    for env in ("LOCALAPPDATA", "APPDATA"):
        value = os.environ.get(env)
        if value:
            out.append(Path(value) / "StardewAutoFish")
    tmp = os.environ.get("TEMP") or os.environ.get("TMP")
    if tmp:
        out.append(Path(tmp) / "StardewAutoFish")
    out.append(_app_dir())
    return out


def _writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


def resolve_config_path() -> Path | None:
    for directory in _candidates():
        if _writable(directory):
            return directory / "config.json"
    return None


CONFIG_PATH: Path | None = resolve_config_path()

# Settings the user can actually change. Everything else is a tunable that must follow
# the code, never the file: once a tunable is written to config.json, changing its
# default has no effect -- which silently broke the perfect cast (a stale
# release_lead=0.025 kept overriding the tuned 0.008 and every cast released at 93%).
USER_FIELDS = (
    "hotkey", "loop_hotkey", "strength", "input_mode",
    "require_foreground", "language", "trace",
    "toast_seconds", "toast_scale", "journal",
)


@dataclass
class Config:
    language: str = "zh"
    hotkey: str = "ctrl+q"          # global toggle for the *feature*, not the app
    loop_hotkey: str = "ctrl+e"     # continuous fishing: recast until inventory full
    # Auto-cast timing, in seconds.
    recast_delay: float = 1.4       # let the catch animation finish first
    # Fast loop, used when the one-click fishing mod (EideeEasyFishing) is detected.
    # That mod forces max cast power, hooks and catches by itself, so a cast is just a
    # tap and the next one can start as soon as the catch display is dismissed.
    fast_cast_hold: float = 0.08    # tap length
    fast_recast_delay: float = 0.25 # seconds from catch to the next cast
    cast_hold: float = 3.0          # absolute max hold (dismissing the catch display happens while held)
    # Perfect cast, frame-targeted. castingPower steps once per game frame (~0.0167 at
    # 60 fps), so the release fires on the frame whose value is one step below the
    # perfect window: the next frame then reads >=0.99 and the key-up is processed
    # there. 0.97 fires one frame early: frame values step ~0.016, so 0.976 -> next
    # frame 0.992 (perfect), even if the key-up slips one more frame. Discrete-frame
    # sweep: 0.97 -> 100%, 0.98 -> 83%, 0.96 -> 0%.
    # A continuous "time to the top" model (release_lead in seconds) is invalid
    # at frame granularity -- that mistake made every cast release at ~0.96.
    release_power: float = 0.97
    # Write a per-tick CSV of every minigame to traces/ so latency and
    # controller behaviour can be measured on the real game.
    trace: bool = False
    # Write %LOCALAPPDATA%\StardewAutoFish\session.log for diagnostics. Tests turn this
    # off so a test run can never pollute a real session's log.
    journal: bool = True
    input_mode: str = "mouse"       # "mouse" or "space"
    # One knob for the minigame controller. The bar physics is FIXED in the game
    # (acceleration 0.25/frame, only the Lead Bobber changes it), so a single
    # 1..10 value is well defined; only the bar height varies with fishing level,
    # and that is read from memory. 5 reproduces the tuned lead=0.18 / deadzone=4.
    # Minigame policy: mpc (rolling-horizon search), brake (brake-distance
    # switching curve) or legacy (the old centre-alignment law).
    minigame_controller: str = "mpc"
    mpc_horizon: int = 36
    mpc_group: int = 6
    # Ticks to project the observation forward before planning. Measured
    # WORSE in the exact simulator (dart fish 94% -> 88% at 2 ticks), because
    # the prediction error outweighs the latency it compensates. Keep 0.
    mpc_ahead: int = 0
    # Measured end-to-end input delay. The controller rolls the plan
    # through the decisions already in flight instead of guessing.
    input_latency_ticks: int = 2
    strength: int = 5
    bias: float = 0.0               # px offset added to the target
    # Bite detection. The authoritative signal is FishingRod.isNibbling: the game
    # sets it exactly once, when the fish bites (verified in the decompiled code).
    # `hit` is the *result* of a successful hook, so it cannot be the trigger.
    toast_seconds: float = 1.2
    toast_scale: float = 1.0
    # Safety
    require_foreground: bool = True
    click_cooldown: float = 0.45

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        target = path if path is not None else CONFIG_PATH
        if target is None or not target.exists():
            return cls()
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            return cls()
        if not isinstance(data, dict):
            return cls()
        base = asdict(cls())
        # Only user-facing keys are honoured. Internal tunables (release_lead, cast_hold,
        # click_cooldown, ...) must always come from the code: once a value is written to
        # the config file, changing the default has no effect, which silently broke the
        # perfect cast (a stale release_lead=0.025 kept overriding a tuned 0.008).
        base.update({k: v for k, v in data.items() if k in USER_FIELDS})
        try:
            if base["language"] not in ("zh", "en"):
                base["language"]="zh"
            return cls(**base)
        except TypeError:
            return cls()

    def save(self, path: Path | None = None) -> bool:
        """Persist user settings only. Returns False when there is nowhere to write."""
        target = path if path is not None else CONFIG_PATH
        if target is None:
            return False
        try:
            data = {k: v for k, v in asdict(self).items() if k in USER_FIELDS}
            target.write_text(json.dumps(data, indent=2, ensure_ascii=False),
                              encoding="utf-8")
            return True
        except Exception:
            return False
