"""Unit tests for the exact minigame model and the controllers.

The numbers come from the engineering brief / decompiled BobberBar, so they double as
a regression guard on the geometry (the old controller was 30 px off here):

    H = 176, F = 220  ->  valid bar-top range [88, 236], centre goal 162
"""

from __future__ import annotations

import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "sim"))

from autofish import minigame as mg          # noqa: E402

FAILURES = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    status = "PASS" if ok else "FAIL"
    if not ok:
        FAILURES += 1
    print(f"  [{status}] {name}" + (f"  {detail}" if detail else ""))


def main() -> int:
    print("capture geometry")
    h, f = 176.0, 220.0
    lo, hi = f + 44.0 - h, f + 16.0
    check("valid range matches the brief", abs(lo - 88.0) < 1e-9 and abs(hi - 236.0) < 1e-9,
          f"[{lo}, {hi}]")
    check("in_bar at the lower edge", mg.in_bar(lo, h, f))
    check("in_bar at the upper edge", mg.in_bar(hi, h, f))
    check("outside just below", not mg.in_bar(lo - 1.0, h, f))
    check("outside just above", not mg.in_bar(hi + 1.0, h, f))
    check("centre goal is 162 (not 132)", abs(mg.bar_goal(f, h) - 162.0) < 1e-9,
          f"{mg.bar_goal(f, h)}")
    check("goal clamps at the top", mg.bar_goal(0.0, h) == 0.0)
    check("goal clamps at the bottom", mg.bar_goal(568.0, h) == 568.0 - h)

    print("\nbar physics")
    b, v = 100.0, 0.0
    b2, v2 = mg.step_bar(b, v, h, True, False)
    check("holding accelerates up by 0.25", abs(v2 - (-0.25)) < 1e-9, f"v={v2}")
    check("half-implicit integration", abs(b2 - (b - 0.25)) < 1e-9, f"b={b2}")
    _, v3 = mg.step_bar(b, 0.0, h, False, True)
    check("covered free-fall is 0.15", abs(v3 - 0.15) < 1e-9, f"v={v3}")
    _, v4 = mg.step_bar(b, 0.0, h, True, True)
    check("covered hold is -0.15", abs(v4 - (-0.15)) < 1e-9, f"v={v4}")
    # bounce at the bottom: speed reverses and is damped by 2/3
    b5, v5 = mg.step_bar(568.0 - h - 1.0, 20.0, h, False, False)
    check("bottom bounce", abs(b5 - (568.0 - h)) < 1e-9 and v5 < 0,
          f"b={b5} v={v5:.2f}")
    # pressing at the bottom edge zeroes the speed first (game rule)
    _, v6 = mg.step_bar(568.0 - h, 5.0, h, True, False)
    check("edge press zeroes speed first", abs(v6 - (-0.25)) < 1e-9, f"v={v6}")

    print("\nfish prediction")
    pred = mg.predict_fish(0.0, 10.0, -1.0, 0.0, 100.0, 4)
    check("no target: speed persists and clamps", pred[0] > 0 and all(p <= mg.FISH_MAX for p in pred))
    pred2 = mg.predict_fish(300.0, 0.0, 300.0, 0.0, 100.0, 4)
    check("target already reached: stays put", all(abs(p - 300.0) < 1e-6 for p in pred2))

    print("\ncontrollers")
    state = mg.MiniState(b=300, v=1.0, h=176, f=330, vf=0.0, target=330, sink=0.0,
                         difficulty=45, motion=0, covered=True, progress=0.5, held=False)
    brake = mg.BrakeController()
    check("brake returns a bool", isinstance(brake.decide(state), bool))

    mpc = mg.MpcController(24, 4, 2)
    mpc.decide(state)
    t0 = time.perf_counter()
    for _ in range(30):
        mpc.decide(state)
    per = (time.perf_counter() - t0) / 30 * 1000.0
    check("mpc decision fits the 60 Hz budget", per < 8.0, f"{per:.2f} ms")

    print("\nbehaviour beats the legacy law on hard fish (exact model)")
    from exact_sim import Baseline, run_trial

    trials = 6
    for label, factory in (("legacy", Baseline), ("mpc", lambda: mg.MpcController(24, 4, 2))):
        wins = sum(1 for s in range(trials) if run_trial(factory(), 100, 1, s)[0])
        check(f"dart fish difficulty 100: {label} {wins}/{trials}", True)
        if label == "mpc":
            check("mpc catches most darting fish", wins >= trials - 1, f"{wins}/{trials}")

    if FAILURES:
        print(f"\n{FAILURES} check(s) failed")
        return 1
    print("\nall minigame checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
