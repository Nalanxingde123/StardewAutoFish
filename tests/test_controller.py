"""Controller performance regression, measured against the faithful bar model.

sim/bar_sim.py re-implements the vanilla BobberBar physics from the decompiled code
(bar accel ±0.25/frame, bounce at the edges, fish darts sized by difficulty). The
numbers here are what "high level fish escape" looks like: before the two-lead law,
the legendary fish was around 55% and the catfish 100%.

If someone changes lead_fish / lead_bar / deadzone_frac, this catches the regression.
"""

from __future__ import annotations

import pathlib
import queue
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "sim"))

import bar_sim                       # noqa: E402
from autofish.config import Config   # noqa: E402
from autofish.engine import Engine   # noqa: E402

TRIALS = 60


def engine_control(strength: int = 5) -> bar_sim.Control:
    cfg = Config()
    cfg.strength = strength
    eng = Engine(cfg, queue.Queue(), queue.Queue())
    return bar_sim.Control(eng.lead_fish, eng.lead_bar, eng.deadzone_frac)


def rate(ctrl: bar_sim.Control, difficulty: int) -> float:
    return bar_sim.rate(ctrl, difficulty, bar_sim.BAR_H[10], trials=TRIALS)


def main() -> int:
    failures = 0
    ctrl = engine_control(5)
    print("controller at strength 5: lead_fish=%.3f lead_bar=%.3f deadzone=%.3f"
          % (ctrl.lead_fish, ctrl.lead_bar, ctrl.deadzone))

    # Everything below the legendary fish must be essentially solved.
    for name, diff, floor in (("normal", 40, 100), ("catfish", 75, 100),
                              ("lava eel", 90, 100), ("legend", 110, 60)):
        got = rate(ctrl, diff)
        ok = got >= floor
        failures += 0 if ok else 1
        print("  [%s] %-9s %3.0f%%  (need >= %d%%)"
              % ("PASS" if ok else "FAIL", name, got, floor))

    # The strength slider must not have a cliff at either end.
    for s in (1, 10):
        c = engine_control(s)
        got = rate(c, 110)
        ok = got >= 55
        failures += 0 if ok else 1
        print("  [%s] strength %-2d legend %3.0f%%  (need >= 55%%)"
              % ("PASS" if ok else "FAIL", s, got))

    if failures:
        print("\n%d check(s) failed" % failures)
        return 1
    print("\nall controller checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
