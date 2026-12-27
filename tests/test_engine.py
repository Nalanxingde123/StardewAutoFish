"""Drive the engine with synthetic memory snapshots (no game needed).

This checks the state machine and the control direction: a bite must produce
exactly one click, the bar must be driven toward the fish, and the end of the
minigame must be scored.

Run: python tests/test_engine.py
"""

from __future__ import annotations

import pathlib
import queue
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import autofish.engine as engmod  # noqa: E402
from autofish.config import Config  # noqa: E402
from autofish.engine import Engine  # noqa: E402
from autofish.memclient import Snapshot  # noqa: E402
from autofish.winutil import WindowInfo  # noqa: E402

FAILS: list[str] = []
FRAME = 1.0 / 60.0


def check(name: str, cond: bool, detail: str = "") -> None:
    status = "PASS" if cond else "FAIL"
    print(f"  [{status}] {name}{('  ' + detail) if detail else ''}")
    if not cond:
        FAILS.append(name)


class FakeInput:
    def __init__(self) -> None:
        self.down = False
        self.clicks = 0
        self.presses = 0
        self.releases = 0

    @property
    def is_down(self) -> bool:
        return self.down

    def press(self) -> None:
        self.presses += 1
        self.down = True

    def release(self) -> None:
        self.releases += 1
        self.down = False

    def click(self, hold_ms: int = 30) -> None:
        self.clicks += 1

    def release_all(self) -> None:
        self.down = False


class FakeMem:
    def __init__(self) -> None:
        self.snap = Snapshot(menu="", mini=None, rod=None)
        self.healthy = True

    @property
    def snapshot(self) -> Snapshot:
        return self.snap


def make_engine() -> Engine:
    cfg = Config()
    cfg.require_foreground = False
    # Keep the unit tests hermetic: the journal would append test noise into the
    # user's real session log.
    cfg.journal = False
    e = Engine(cfg, queue.Queue(), queue.Queue())
    e.input = FakeInput()
    e._mem = FakeMem()
    e.enabled = True
    return e


def mini(bar_pos: float, bar_h: float, fish_pos: float, progress: float = 0.5) -> dict:
    return {"barPos": bar_pos, "barH": bar_h, "fishPos": fish_pos,
            "progress": progress, "inBar": False, "perfect": False,
            "treasure": False, "treasurePos": -1.0, "difficulty": 0.5}


def main() -> None:
    engmod.find_game_window_cached = lambda: WindowInfo(1, "Stardew Valley", 0, 0, 1600, 1000)

    print("arming")
    e = make_engine()
    e._tick(0.0)
    check("idle rod -> armed", e.state == "armed", f"state={e.state}")
    check("nothing pressed while waiting", e.input.presses == 0 and e.input.clicks == 0)

    print("bite")
    e._mem.snap = Snapshot(menu="", mini=None,
                           rod={"hit": True, "casting": False, "inAir": False,
                                "reeling": False, "done": False, "caught": False})
    e._tick(0.05)
    check("bite triggers exactly one click", e.input.clicks == 1, f"clicks={e.input.clicks}")
    check("state becomes hooked", e.state == "hooked", f"state={e.state}")
    check("bite counted", e.stats.bites == 1)

    # A second tick during the cooldown must not click again.
    e._tick(0.06)
    check("cooldown prevents a double click", e.input.clicks == 1, f"clicks={e.input.clicks}")

    print("edge gating (co-op safety)")
    e = make_engine()
    t = 0.0
    e._tick(t)
    bite = {"hit": True, "casting": False, "inAir": False,
            "reeling": False, "done": False, "caught": False}
    e._mem.snap = Snapshot(menu="", mini=None, rod=dict(bite))
    for _ in range(10):
        t += FRAME
        e._tick(t)
    check("a held hit flag yields exactly one click", e.input.clicks == 1,
          f"clicks={e.input.clicks}")

    # Flag drops, then a genuinely new bite -> one more click (after the cooldown).
    e._mem.snap = Snapshot(menu="", mini=None, rod=dict(bite, hit=False))
    t += 0.6
    e._tick(t)
    e._mem.snap = Snapshot(menu="", mini=None, rod=dict(bite))
    t += FRAME
    e._tick(t)
    check("a second bite clicks again", e.input.clicks == 2, f"clicks={e.input.clicks}")

    print("minigame control")
    e = make_engine()
    e._tick(0.0)
    # fish well above the bar -> the bar must rise -> press
    e._mem.snap = Snapshot(menu="BobberBar", mini=mini(bar_pos=200.0, bar_h=80.0, fish_pos=60.0))
    t = 0.1
    for _ in range(4):
        e._tick(t)
        t += FRAME
    check("state becomes minigame", e.state == "minigame", f"state={e.state}")
    check("bar rises toward a fish above it", e.input.down is True, f"down={e.input.down}")

    # fish well below -> release
    e._mem.snap = Snapshot(menu="BobberBar", mini=mini(bar_pos=20.0, bar_h=80.0, fish_pos=290.0))
    for _ in range(6):
        e._tick(t)
        t += FRAME
    check("bar falls toward a fish below it", e.input.down is False, f"down={e.input.down}")

    print("scoring")
    e._mem.snap = Snapshot(menu="BobberBar",
                           mini=mini(bar_pos=100.0, bar_h=80.0, fish_pos=140.0, progress=1.0))
    e._tick(t)
    t += FRAME
    e._mem.snap = Snapshot(menu="", mini=None, rod=None)
    e._tick(t)
    check("minigame end returns to armed", e.state == "armed", f"state={e.state}")
    check("success is counted", e.stats.caught == 1, f"caught={e.stats.caught}")
    check("button released at the end", e.input.down is False)

    print("disabled means hands off")
    e = make_engine()
    e.enabled = False
    e._mem.snap = Snapshot(menu="BobberBar", mini=mini(100.0, 80.0, 100.0),
                           rod={"hit": True})
    for _ in range(5):
        e._tick(t)
        t += FRAME
    check("no clicks while disabled", e.input.clicks == 0, f"clicks={e.input.clicks}")
    check("no presses while disabled", e.input.presses == 0, f"presses={e.input.presses}")

    print("memory unavailable")
    e = make_engine()
    e._mem.healthy = False
    e._mem.last_error = "attach failed"
    t = 0.0
    for _ in range(5):
        t += FRAME
        e._tick(t)
    check("stops when memory is unavailable", e.state == "read-failed",
          f"state={e.state}")
    check("no action while blind", e.input.clicks == 0 and e.input.presses == 0)
    check("reports no data source", e.source == "unavailable", f"source={e.source}")

    print("bite = isNibbling rising edge (verified against game code)")
    rod_idle = {"hit": False, "nibbling": False, "casting": False, "inAir": False,
                "reeling": False, "done": True, "caught": False}
    rod_bite = dict(rod_idle, nibbling=True)
    rod_hooked = dict(rod_idle, hit=True, nibbling=True)

    e = make_engine()
    t = 0.0
    e._tick(t)
    e._mem.snap = Snapshot(menu="", mini=None, rod=dict(rod_idle))
    for _ in range(5):
        t += FRAME
        e._tick(t)
    check("no click before the bite", e.input.clicks == 0, f"clicks={e.input.clicks}")

    e._mem.snap = Snapshot(menu="", mini=None, rod=dict(rod_bite))
    t += FRAME
    e._tick(t)
    check("nibbling rising edge clicks", e.input.clicks == 1, f"clicks={e.input.clicks}")

    # The hook did not take (hit stays false): retry, but a bounded number of times,
    # not once per frame. (The old code only retried when the hook had ALREADY
    # succeeded, which is exactly backwards -- see the 13% lost-bite analysis.)
    for _ in range(60):
        t += FRAME
        e._tick(t)
    check("failed hook is retried, capped at 2 extra clicks", e.input.clicks == 3,
          f"clicks={e.input.clicks}")

    print("continuous fishing (recast until the bag is full)")
    rod_in = {"fishing": True, "nibbling": False, "hit": False}
    rod_out = {"fishing": False, "nibbling": False, "hit": False}

    e = make_engine()
    e.loop_mode = True
    e._mem.snap = Snapshot(menu="BobberBar", mini=mini(100.0, 80.0, 140.0, progress=1.0),
                           inv={"used": 10, "cap": 36, "free": 26}, rod=dict(rod_in))
    t = 0.0
    e._tick(t)                                   # in the minigame
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 11, "cap": 36, "free": 25},
                           rod=dict(rod_out))
    t += FRAME
    e._tick(t)                                   # minigame ends, schedule a cast
    check("catch schedules the next cast", e._next_cast_at > t, f"next={e._next_cast_at}")

    e._tick(t)
    check("no cast before the delay elapses", e.input.presses == 0,
          f"presses={e.input.presses}")

    t = e._next_cast_at + 0.02
    e._tick(t)                                   # enter wait-cast
    t += FRAME
    e._tick(t)                                   # press
    check("auto cast presses", e.state == "charging" and e.input.down,
          f"state={e.state} down={e.input.down}")

    # Charge is read from the game: release only at full power.
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 11, "cap": 36, "free": 25},
                           rod=dict(rod_out, power=0.42))
    t += 0.5
    e._tick(t)
    check("holds while the bar is not full", e.state == "charging" and e.input.down,
          f"state={e.state} down={e.input.down}")

    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 11, "cap": 36, "free": 25},
                           rod=dict(rod_out, power=0.995))
    t += FRAME
    e._tick(t)                                   # prediction armed
    t += FRAME
    e._tick(t)                                   # release at the predicted top
    check("releases near the top (perfect-cast lead)", e.state == "cast-check"
          and not e.input.down, f"state={e.state} down={e.input.down}")

    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 11, "cap": 36, "free": 25},
                           rod=dict(rod_in))
    t += FRAME
    e._tick(t)
    check("a line in the water returns to armed", e.state == "armed", f"state={e.state}")

    print("catch display must be clicked away")
    e = make_engine()
    e.loop_mode = True
    # pullingOutOfWater: the fish is held up, waiting for a click.
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 5, "cap": 36, "free": 31},
                           rod={"fishing": True, "pulling": True, "power": 0.9})
    t = 0.0
    for _ in range(6):
        t += FRAME
        e._tick(t)
    check("presses to dismiss the caught-fish display", e.input.presses >= 1,
          f"presses={e.input.presses} state={e.state}")

    print("one-click fishing mod: tap cast, auto hook, hands off the minigame")
    mods = {"oneclick": True, "autoHook": True, "skipMinigame": True, "maxPower": True}

    e = make_engine()
    e.loop_mode = True
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 11, "cap": 36, "free": 25},
                           rod=dict(rod_out), mods=mods)
    t = 0.0
    e._tick(t)                                   # armed -> wait-cast
    t += FRAME
    e._tick(t)                                   # press
    check("mod mode still presses to cast", e.state == "charging", f"state={e.state}")
    started = t
    while e.state == "charging" and (t - started) < 1.0:
        t += FRAME
        e._tick(t)
    check("tap release with max-power mod (<0.2s)",
          e.state == "cast-check" and (t - started) < 0.2,
          f"state={e.state} after {t - started:.2f}s")

    # The mod hooks by itself: clicking would be a second click on the same bite.
    e.state = "armed"
    e._nibbling_prev = False
    e.input.clicks = 0
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 11, "cap": 36, "free": 25},
                           rod={"fishing": True, "nibbling": True, "hit": False}, mods=mods)
    t += FRAME
    e._tick(t)
    check("mod auto-hook: no click on the bite", e.input.clicks == 0,
          f"clicks={e.input.clicks}")

    # SkipMinigame: stay out of the minigame entirely.
    e.input.down = False
    presses_before = e.input.presses
    e._mem.snap = Snapshot(menu="BobberBar", mini=mini(100.0, 80.0, 140.0, progress=0.5),
                           inv={"used": 11, "cap": 36, "free": 25}, rod=dict(rod_in),
                           mods=mods)
    for _ in range(40):
        t += FRAME
        e._tick(t)
    check("mod skips the minigame: no input sent",
          e.input.presses == presses_before and e.state == "minigame",
          f"presses={e.input.presses} state={e.state}")

    print("caught a treasure chest: a menu opens instead of the minigame")
    e = make_engine()
    e.loop_mode = True
    # The chest shows an ItemGrabMenu; pressing LMB in there would interact with it.
    e._mem.snap = Snapshot(menu="StardewValley.Menus.ItemGrabMenu", mini=None,
                           inv={"used": 30, "cap": 36, "free": 6}, rod=dict(rod_out))
    t = 0.0
    for _ in range(12):
        t += FRAME
        e._tick(t)
    check("no input while a menu is open", e.state == "menu-open"
          and e.input.presses == 0 and e.input.clicks == 0,
          f"state={e.state} presses={e.input.presses} clicks={e.input.clicks}")
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 30, "cap": 36, "free": 6},
                           rod=dict(rod_out))
    for _ in range(12):
        t += FRAME
        e._tick(t)
    check("resumes once the menu closes", e.input.presses >= 1, f"presses={e.input.presses}")
    print("stale castingPower from the previous cast (the real timeout-at-0.64 bug)")
    e = make_engine()
    e.loop_mode = True
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 11, "cap": 36, "free": 25},
                           rod=dict(rod_out, power=0.995))       # stale from last cast
    t = 0.0
    e._tick(t)                                   # armed -> wait-cast
    t += FRAME
    e._tick(t)                                   # press while the field still reads 0.99
    started = t
    check("press while the field still holds the old value",
          e.state == "charging", f"state={e.state}")
    for p in (0.0, 0.0, 0.2, 0.5, 0.8, 0.995):
        e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 11, "cap": 36, "free": 25},
                               rod=dict(rod_out, power=p))
        t += FRAME
        e._tick(t)
    for _ in range(3):
        t += FRAME
        e._tick(t)
    check("releases near the top instead of timing out at half power",
          e.state == "cast-check" and (t - started) < 1.5,
          f"state={e.state} took={t - started:.2f}s")

    print("perfect cast: discrete 60 fps power steps, uniform input lag")
    import random as _rnd

    FPS_FRAME = 1.0 / 60.0
    STEP = 0.016                      # castingPower per game frame

    def frame_power(n):
        """Power at game frame n: +0.016 per frame, bounces at 1.0."""
        x = n * STEP
        if x <= 1.0:
            return x
        return max(0.0, 1.0 - ((x - 1.0) % 0.98))

    # The value only changes once per game frame, so the controller must release on the
    # frame one step below the perfect window; a continuous "time to the top" model is
    # invalid at this granularity. Input lag is uniform in [0, 16.7 ms).
    _rnd.seed(3)
    worst = 1.0
    total = hits = 0
    for phase in (0.0, 0.0028, 0.0056, 0.0084, 0.0112, 0.0140):
        for _ in range(15):
            e = make_engine()
            e.loop_mode = True
            tick = 1.0 / 125.0
            e._mem.snap = Snapshot(menu="", mini=None,
                                   inv={"used": 11, "cap": 36, "free": 25},
                                   rod=dict(rod_out, power=0.0))
            t = 0.0
            e._tick(t)
            t += tick
            e._tick(t)
            start = t
            released = None
            for _ in range(500):
                n = max(0, int((t + phase - 0.008 - start) / FPS_FRAME))
                sn = Snapshot(menu="", mini=None,
                              inv={"used": 11, "cap": 36, "free": 25},
                              rod=dict(rod_out, power=frame_power(n)))
                sn.received_at = t - 0.008
                e._mem.snap = sn
                t += tick
                e._tick(t)
                if e.state != "charging":
                    released = t
                    break
            total += 1
            if released is None:
                worst = 0.0
                continue
            n_rel = int((released - start) / FPS_FRAME) + max(
                1, round(_rnd.uniform(0.0, FPS_FRAME) / FPS_FRAME))
            landed = frame_power(n_rel)
            hits += 1 if landed > 0.99 else 0
            worst = min(worst, landed)
    check(">=99% of casts land above 0.99", hits / max(1, total) >= 0.99,
          f"{hits}/{total} perfect, worst {worst:.3f}")

    print("stale nibbling must not block casting (observed deadlock)")
    e = make_engine()
    e.loop_mode = True
    # Exactly what the session log showed after a missed hook: nibbling and caught
    # stay true with no line in the water.
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 22, "cap": 36, "free": 14},
                           rod={"fishing": False, "pulling": False, "nibbling": True,
                                "caught": True, "power": 0.86})
    # The bite edge was already consumed; nibbling simply never clears afterwards.
    e._nibbling_prev = True
    t = 0.0
    for _ in range(6):
        t += FRAME
        e._tick(t)
    check("nibbling alone does not block the next cast", e.input.presses >= 1,
          f"presses={e.input.presses} state={e.state}")

    print("cast retried when the display swallowed it")
    e = make_engine()
    e.loop_mode = True
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 5, "cap": 36, "free": 31},
                           rod=dict(rod_out))
    t = 0.0
    e._tick(t)                                   # wait-cast
    t += FRAME
    e._tick(t)                                   # press
    t += 0.5
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 5, "cap": 36, "free": 31},
                           rod=dict(rod_out, power=0.995))
    e._tick(t)                                   # release at full charge
    t += 1.3
    e._tick(t)                                   # no line appeared -> retry
    check("a swallowed cast is retried", e.state == "wait-cast" and e._cast_tries == 1,
          f"state={e.state} tries={e._cast_tries}")

    print("no press while the rod is busy (prevents instant reel-back)")
    e = make_engine()
    e.loop_mode = True
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 5, "cap": 36, "free": 31},
                           rod=dict(rod_out, inAir=True))
    t = 0.0
    for _ in range(6):
        t += FRAME
        e._tick(t)
    check("does not press while the bobber is in the air", e.input.presses == 0,
          f"presses={e.input.presses}")

    e = make_engine()
    e.loop_mode = True
    e._mem.snap = Snapshot(menu="BobberBar", mini=mini(100.0, 80.0, 140.0, progress=1.0),
                           inv={"used": 36, "cap": 36, "free": 0}, rod=dict(rod_in))
    e._tick(0.0)
    e._mem.snap = Snapshot(menu="", mini=None, inv={"used": 36, "cap": 36, "free": 0},
                           rod=dict(rod_out))
    e._tick(FRAME)
    check("full bag stops the loop", e.loop_mode is False, f"loop={e.loop_mode}")
    check("no recast when full", e.state == "armed", f"state={e.state}")

    print()
    if FAILS:
        print(f"{len(FAILS)} check(s) failed: {', '.join(FAILS)}")
        sys.exit(1)
    print("all engine checks passed")


if __name__ == "__main__":
    main()
