"""Offline comparison of minigame controllers on the decompiled fish model.

The fish recurrence, the bar physics and the capture progress all follow the
engineering brief / BobberBar. Used to pick a controller and to regression-test it
without needing the game running.

    python sim/exact_sim.py            # compare baseline / brake / mpc
"""

from __future__ import annotations

import math
import pathlib
import random
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from autofish import minigame as mg          # noqa: E402

ACCEL = mg.ACCEL
TRACK = mg.TRACK
FISH_MAX = mg.FISH_MAX


# --------------------------------------------------------------------------- fish
class Fish:
    """Vanilla fish motion (mixed / dart / smooth), per the decompiled update."""

    def __init__(self, difficulty: float, motion: int, rng: random.Random):
        self.d = float(difficulty)
        self.motion = motion
        self.rng = rng
        self.pos = rng.uniform(0.0, FISH_MAX)
        self.vel = 0.0
        self.target = -1.0
        self.sink = 0.0

    def _new_target(self) -> None:
        r = self.rng
        down = 548.0 - self.pos
        up = self.pos
        lo = min(-up, down)
        num3 = min(99.0, self.d + r.randrange(10, 45)) / 100.0
        value = self.pos + r.uniform(lo, down) * num3
        self.target = max(-1.0, min(value, 548.0))

    def step(self) -> None:
        r = self.rng
        d = self.d
        # Target changes: normal dart-free roll, plus the dedicated dart roll.
        if self.motion != 2 and r.random() < d / 4000.0:
            self._new_target()
        if self.motion == 1 and r.random() < d / 1000.0:
            # Dart: offset 50..100 scaled up with difficulty.
            span = 100 + int(d * 2)
            off = r.randint(50, span) * (1 if r.random() < 0.5 else -1)
            self.target = max(-1.0, min(self.pos + off, 548.0))
        elif self.motion != 2 and r.random() < d / 2000.0:
            self.target = self.pos + (r.randint(-100, -51) if r.random() < 0.5
                                      else r.randint(50, 100))
        elif self.motion != 2:
            self.target = -1.0

        if 3 <= self.motion <= 4:
            self.sink += -0.01 if self.motion == 4 else 0.01
            self.sink = max(-1.5, min(1.5, self.sink))

        if self.target >= 0.0 and abs(self.target - self.pos) > 3.0:
            div = self.rng.randrange(10, 30) + (100.0 - min(100.0, d))
            q = (self.target - self.pos) / div
            self.vel += (q - self.vel) / 5.0

        self.pos += self.vel + self.sink
        self.pos = max(0.0, min(FISH_MAX, self.pos))


# --------------------------------------------------------------------- controllers
class Baseline:
    """The old inline law: centre alignment plus position-difference velocities."""

    def __init__(self):
        self.prev_f = None
        self.prev_b = None

    def decide(self, s: mg.MiniState) -> bool:
        centre = s.b + s.h * 0.5
        bv = 0.0 if self.prev_b is None else centre - self.prev_b
        fv = 0.0 if self.prev_f is None else s.f - self.prev_f
        self.prev_b, self.prev_f = centre, s.f
        target = s.f + fv * 0.25 + bv * 0.37
        err = centre - target
        dz = max(1.0, s.h * 0.023)
        if err > dz:
            return True
        if err < -dz:
            return False
        return s.held


def run_trial(ctrl, difficulty: float, motion: int, seed: int,
              latency: int = 1, max_ticks: int = 3600) -> tuple[bool, float, float]:
    rng = random.Random(seed)
    fish = Fish(difficulty, motion, rng)
    h = 176.0
    b = TRACK - h                      # start at the bottom, like the game
    v = 0.0
    progress = 0.3
    held = False
    pending: list[bool] = []
    min_progress = progress

    for tick in range(max_ticks):
        fish.step()
        covered = mg.in_bar(b, h, fish.pos)
        state = mg.MiniState(b=b, v=v, h=h, f=fish.pos, vf=fish.vel,
                             target=fish.target, sink=fish.sink,
                             difficulty=difficulty, motion=motion,
                             covered=covered, progress=progress, held=held)
        decision = ctrl.decide(state)
        pending.append(decision)
        if len(pending) > latency:
            held = pending.pop(0)

        b, v = mg.step_bar(b, v, h, held, covered)
        progress += 0.002 if covered else -0.003
        min_progress = min(min_progress, progress)
        if progress >= 1.0:
            return True, tick / 60.0, min_progress
        if progress <= 0.0:
            return False, tick / 60.0, min_progress
    return False, max_ticks / 60.0, min_progress


PROFILES = [
    ("普通 (45)", 45, 0),
    ("鲶鱼 (75)", 75, 0),
    ("岩浆鳗 (90)", 90, 0),
    ("小狗鱼/高难 (100, dart)", 100, 1),
    ("传说鱼 (110)", 110, 0),
]


def main() -> int:
    trials = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    print(f"每个配置 {trials} 局，1 tick 输入延迟，H=176\n")
    print(f"{'鱼':26} {'算法':9} {'成功率':>8} {'平均耗时':>9} {'最低进度':>9}")
    print("-" * 68)
    for name, diff, motion in PROFILES:
        for label, factory in (("baseline", Baseline), ("brake", lambda: mg.BrakeController()),
                               ("mpc", lambda: mg.MpcController())):
            wins, times, mins = 0, [], []
            for seed in range(trials):
                ok, dur, mp = run_trial(factory(), diff, motion, seed)
                wins += 1 if ok else 0
                times.append(dur)
                mins.append(mp)
            print(f"{name:26} {label:9} {100.0 * wins / trials:7.0f}% "
                  f"{statistics.mean(times):8.1f}s {min(mins):8.2f}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
