"""Faithful re-implementation of the vanilla BobberBar physics, for controller tuning.

Constants come from the decompiled game (StardewValley.Menus.BobberBar):

    float num4 = (buttonPressed ? -0.25f : 0.25f);
    bobberBarSpeed += num4;
    bobberBarPos   += bobberBarSpeed;
    // edges: bobberBarPos = 0 / 568 - barHeight, speed = -speed * 2f / 3f

    bobberAcceleration = (bobberTargetPosition - bobberPosition)
                         / ((float)Game1.random.Next(10, 30) + (100f - Math.Min(100f, difficulty)));
    bobberSpeed += (bobberAcceleration - bobberSpeed) / 5f;
    bobberPosition += bobberSpeed + floaterSinkerAcceleration;

The bar is in *units per frame*, the track is 568 units tall. A frame is 1/60 s.

Run:  python sim/bar_sim.py            (compares controller variants)
"""

from __future__ import annotations

import math
import random
import statistics

TRACK = 568.0
ACCEL = 0.25          # units per frame, per frame (sign flips with the button)
BOUNCE = 2.0 / 3.0
BAR_H = {             # bobberBarHeight = 96 + FishingLevel * 8
    0: 96.0, 5: 136.0, 10: 176.0,
}


def fish_profiles() -> list[tuple[str, int]]:
    """(name, difficulty) pairs. Vanilla difficulty for the notorious ones."""
    return [
        ("normal", 40),
        ("catfish", 75),
        ("lava eel", 90),
        ("legend", 110),
    ]


class Control:
    """Bang-bang policy. Subclasses/variants override decide()."""

    def __init__(self, lead_fish: float, lead_bar: float, deadzone: float):
        self.lead_fish = lead_fish
        self.lead_bar = lead_bar
        self.deadzone = deadzone

    def decide(self, bar_c: float, bar_v: float, fish_y: float, fish_v: float,
               holding: bool, bar_h: float) -> bool:
        target = fish_y + fish_v * self.lead_fish
        drift = bar_v * self.lead_bar
        err = (bar_c + drift) - target
        dz = max(1.0, bar_h * self.deadzone)
        if err > dz:
            return True        # hold -> bar rises (pos decreases)
        if err < -dz:
            return False
        return holding


def run(ctrl: Control, difficulty: int, bar_h: float, seed: int,
        latency: int = 1, seconds: float = 30.0) -> tuple[bool, float]:
    """One minigame. Returns (caught, elapsed)."""
    rng = random.Random(seed)
    bar_top = TRACK * 0.5 - bar_h * 0.5
    bar_v = 0.0
    fish_y = rng.uniform(0.0, TRACK)
    fish_v = 0.0
    fish_target = rng.uniform(0.0, TRACK)

    progress = 0.3                       # distanceFromCatching starts low
    holding = False
    pending: list[bool] = []
    frames = int(seconds * 60)

    for _ in range(frames):
        # The controller works in units per SECOND (that is what the engine measures
        # from timestamps); the physics here is per frame, so convert on the way in.
        decision = ctrl.decide(bar_top + bar_h * 0.5, bar_v * 60.0, fish_y,
                               fish_v * 60.0, holding, bar_h)
        pending.append(decision)
        if len(pending) > latency:
            holding = pending.pop(0)

        bar_v += -ACCEL if holding else ACCEL
        bar_top += bar_v
        if bar_top < 0.0:
            bar_top, bar_v = 0.0, -bar_v * BOUNCE
        elif bar_top > TRACK - bar_h:
            bar_top, bar_v = TRACK - bar_h, -bar_v * BOUNCE

        # Faithful dart model (BobberBar): with probability difficulty/4000 per frame
        # the fish picks a NEW target inside the remaining room, scaled by
        # num3 = min(99, difficulty + rand(10,45))/100 -- not a uniform jump across the
        # whole track. That distinction is what makes low-difficulty fish tame.
        if rng.random() < difficulty / 4000.0:
            down = 548.0 - fish_y
            up = fish_y
            lo = min(-up, down)
            num3 = min(99.0, difficulty + rng.randrange(10, 45)) / 100.0
            fish_target = fish_y + rng.uniform(lo, down) * num3
            fish_target = max(-1.0, min(fish_target, 548.0))

        div = rng.randrange(10, 30) + (100 - min(100, difficulty))
        accel = (fish_target - fish_y) / div
        fish_v += (accel - fish_v) / 5.0
        fish_y += fish_v
        fish_y = max(0.0, min(TRACK, fish_y))

        in_bar = bar_top <= fish_y <= bar_top + bar_h
        if in_bar:
            progress += 0.0012 * (1.0 if in_bar else 0.0)
        else:
            progress -= 0.0018
        if progress >= 1.0:
            return True, (frames / 60.0)
        if progress <= 0.0:
            return False, (frames / 60.0)
    return False, seconds


def rate(ctrl: Control, difficulty: int, bar_h: float, trials: int = 40) -> float:
    wins = sum(1 for s in range(trials) if run(ctrl, difficulty, bar_h, seed=1000 + s)[0])
    return 100.0 * wins / trials


def main() -> None:
    bar_h = BAR_H[10]
    variants = {
        "current (fish+bar lead)": Control(0.18, 0.18, 0.026),
        "fish lead only":          Control(0.18, 0.00, 0.026),
        "bar lead only":           Control(0.00, 0.18, 0.026),
        "no lead":                 Control(0.00, 0.00, 0.026),
        "short fish lead":         Control(0.08, 0.12, 0.026),
        "tiny deadzone":           Control(0.08, 0.12, 0.012),
        "zero fish lead, bar 0.1": Control(0.00, 0.10, 0.020),
    }
    print(f"bar height {bar_h:.0f} (level 10), 40 trials each, 1 frame latency\n")
    header = f"{'variant':26}" + "".join(f"{n:>12}" for n, _ in fish_profiles())
    print(header)
    for name, ctrl in variants.items():
        row = f"{name:26}"
        for _, diff in fish_profiles():
            row += f"{rate(ctrl, diff, bar_h):11.0f}%"
        print(row)


if __name__ == "__main__":
    main()
