"""Fishing minigame controller: exact one-tick model, brake-distance baseline, MPC.

Everything here follows the decompiled 1.6 `BobberBar` update order (see the
engineering brief). The two mistakes the previous inline controller made:

1. It aligned the bar CENTRE with the fish position. The game compares the bar's
   top against `F + 44 - H <= B <= F + 16`, so the ideal bar top is `F + 30 - H/2`
   (30 px lower than centre-alignment). That is a constant systematic bias.
2. It estimated velocities from position differences. The game already stores
   `bobberBarSpeed`, `bobberSpeed`, `bobberTargetPosition` and
   `floaterSinkerAcceleration`; using them removes a tick of lag and most of the
   noise on fast, darting fish.

Units: logical pixels, downward positive, one tick = one game update (~1/60 s).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

TRACK = 568.0          # bobberBarPos range is [0, TRACK - H]
FISH_MAX = 532.0       # bobberPosition is clamped to [0, 532]
ACCEL = 0.25           # |g| per tick
IN_BAR_DAMPING = 0.6   # g is multiplied by this while the fish is inside the bar
BOUNCE = 2.0 / 3.0
GOAL_OFFSET = 30.0     # ideal bar top = F + 30 - H/2


# --------------------------------------------------------------------------- geometry
def in_bar(b: float, h: float, f: float) -> bool:
    """The game's own overlap test (endpoints inclusive).

    bobberInBar = F + 12 <= B - 32 + H and F - 16 >= B - 32
                 => F + 44 - H <= B <= F + 16
    plus the bottom special case.
    """
    if f + 44.0 - h <= b <= f + 16.0:
        return True
    return f >= 548.0 - h and b >= TRACK - h - 4.0


def bar_goal(fish_y: float, h: float) -> float:
    """Bar top that centres the fish in the bar."""
    return min(max(fish_y + GOAL_OFFSET - h * 0.5, 0.0), TRACK - h)


# ------------------------------------------------------------------------ bar physics
def step_bar(b: float, v: float, h: float, held: bool, covered: bool) -> tuple[float, float]:
    """One exact tick of the bar.

    Order matters and mirrors the game: edge zeroing, acceleration (damped while the
    fish is covered), half-implicit integration, then the bounce.
    """
    g = -ACCEL if held else ACCEL
    if covered:
        g *= IN_BAR_DAMPING

    if held and (b <= 0.0 or b >= TRACK - h):
        v = 0.0

    v += g
    b += v

    if b < 0.0:
        b = 0.0
        v = -v * BOUNCE
    elif b > TRACK - h:
        b = TRACK - h
        v = -v * BOUNCE
    return b, v


# ------------------------------------------------------------------------ fish model
def predict_fish(f: float, vf: float, target: float, sink: float, difficulty: float,
                 horizon: int, mode: int = 0) -> list[float]:
    """Predict the fish position for the next `horizon` ticks.

    Uses the game's recurrence with the mean `R` (19.5) instead of drawing randoms:
    the controller must not consume `Game1.random`, and the mean is the right choice
    for a short horizon. When the target is unset (-1) the speed simply persists --
    the game does not zero it in that branch.
    """
    out: list[float] = []
    divisor_const = 100.0 - min(100.0, max(0.0, difficulty))
    pos, vel = f, vf
    has_target = target >= 0.0
    for _ in range(horizon):
        if has_target and abs(target - pos) > 3.0:
            q = (target - pos) / (19.5 + divisor_const)
            vel += (q - vel) / 5.0
        pos += vel + sink
        if pos < 0.0:
            pos = 0.0
        elif pos > FISH_MAX:
            pos = FISH_MAX
        out.append(pos)
    return out


# ---------------------------------------------------------------------- controllers
@dataclass
class MiniState:
    """One consistent snapshot of the minigame, in the game's own units."""

    b: float                     # bobberBarPos
    v: float                     # bobberBarSpeed
    h: float                     # bobberBarHeight
    f: float                     # bobberPosition
    vf: float                    # bobberSpeed
    target: float                # bobberTargetPosition (-1 = none)
    sink: float                  # floaterSinkerAcceleration
    difficulty: float
    motion: int
    covered: bool                # bobberInBar from the game
    progress: float
    held: bool

    @classmethod
    def from_snapshot(cls, mini: dict, held: bool) -> "MiniState | None":
        # Without barSpeed the snapshot came from an older reader that does not export
        # the physics fields. Running the exact model on guessed defaults would be worse
        # than the legacy law, so refuse and let the caller fall back.
        if "barSpeed" not in mini:
            return None
        try:
            return cls(
                b=float(mini["barPos"]),
                v=float(mini.get("barSpeed", 0.0)),
                h=float(mini["barH"]),
                f=float(mini["fishPos"]),
                vf=float(mini.get("fishSpeed", 0.0)),
                target=float(mini.get("fishTarget", -1.0)),
                sink=float(mini.get("fishSink", 0.0)),
                difficulty=float(mini.get("difficulty", 0.0)),
                motion=int(mini.get("motion", -1)),
                covered=bool(mini.get("inBar", False)),
                progress=float(mini.get("progress", 0.0)),
                held=held,
            )
        except (KeyError, TypeError, ValueError):
            return None


def apply_actions(s: MiniState, actions: list[bool]) -> MiniState:
    """Roll the state forward through known (already sent) inputs."""
    if not actions:
        return s
    fish = predict_fish(s.f, s.vf, s.target, s.sink, s.difficulty,
                        len(actions), s.motion)
    b, v = s.b, s.v
    for action, fish_y in zip(actions, fish):
        covered = in_bar(b, s.h, fish_y)
        b, v = step_bar(b, v, s.h, action, covered)
    return MiniState(b=b, v=v, h=s.h, f=fish[-1], vf=s.vf, target=s.target,
                     sink=s.sink, difficulty=s.difficulty, motion=s.motion,
                     covered=in_bar(b, s.h, fish[-1]), progress=s.progress,
                     held=actions[-1])


def project_state(s: MiniState, ticks: int) -> MiniState:
    """Roll the state forward `ticks`, assuming the current input is held.

    Cheap approximation of the latency chain: by the time our next key event is
    processed, this is roughly where the bar and the fish will be.
    """
    if ticks <= 0:
        return s
    fish = predict_fish(s.f, s.vf, s.target, s.sink, s.difficulty, ticks, s.motion)
    b, v = s.b, s.v
    for fish_y in fish:
        covered = in_bar(b, s.h, fish_y)
        b, v = step_bar(b, v, s.h, s.held, covered)
    return MiniState(b=b, v=v, h=s.h, f=fish[-1], vf=s.vf, target=s.target,
                     sink=s.sink, difficulty=s.difficulty, motion=s.motion,
                     covered=in_bar(b, s.h, fish[-1]), progress=s.progress,
                     held=s.held)


class BrakeController:
    """Brake-distance switching curve (the brief's baseline, section 7.1).

    `B_stop = B + V|V| / (2a)` is where the bar would come to rest if we braked now.
    Press when that rest point is below the goal, release when it is above.
    """

    def __init__(self, lookahead: int = 6, hysteresis: float = 2.0):
        self.lookahead = lookahead
        self.hysteresis = hysteresis

    def decide(self, s: MiniState) -> bool:
        predicted = predict_fish(s.f, s.vf, s.target, s.sink, s.difficulty,
                                 max(1, self.lookahead), s.motion)
        goal = bar_goal(predicted[-1], s.h)

        a = ACCEL * (IN_BAR_DAMPING if s.covered else 1.0)
        stop = s.b + s.v * abs(s.v) / (2.0 * a)

        if stop > goal + self.hysteresis:
            return True          # hold -> bar rises towards the goal
        if stop < goal - self.hysteresis:
            return False
        return s.held            # inside the hysteresis band: keep the current input


class MpcController:
    """Rolling-horizon search over hold/release sequences.

    The bar is a one-dimensional double integrator, so 2^(horizon/group) candidate
    sequences is cheap enough at 60 Hz if kept small (default 6 decisions = 64 paths
    over 24 ticks). Each candidate is rolled through the exact discrete model, with
    the capture progress simulated too, and scored lexicographically: never fail,
    then maximise progress, then stay near the middle of the bar.
    """

    def __init__(self, horizon: int = 24, group: int = 4, scenarios: int = 2,
                 switch_penalty: float = 0.02, budget_ms: float = 6.0,
                 ahead: int = 0, v_weight: float = 0.0, excess_weight: float = 0.0,
                 v_cap: float = 0.0):
        self.horizon = max(group, int(horizon))
        self.group = max(1, int(group))
        self.scenarios = max(1, int(scenarios))
        self.switch_penalty = switch_penalty
        self.budget_ms = budget_ms
        # Ticks to project the observation forward before planning. This covers the
        # sensor age plus the input latency; without it the plan always chases a state
        # that has already moved on, which is exactly "the bar cannot keep up".
        self.ahead = max(0, int(ahead))
        # Per-tick speed cost. Small values make the bar settle sooner (less coasting
        # when the fish reverses), which is what "too much inertia" actually is.
        self.v_weight = float(v_weight)
        self.excess_weight = float(excess_weight)
        # Hard cap: never plan to exceed this speed (0 = off).
        self.v_cap = float(v_cap)
        self._decisions = max(2, self.horizon // self.group)
        self._last_plan: list[bool] = []

    # -- public ---------------------------------------------------------------
    def decide(self, s: MiniState, pending: list[bool] | None = None) -> bool:
        import time

        deadline = time.perf_counter() + self.budget_ms / 1000.0

        # Latency compensation: `pending` are decisions already sent but not yet
        # applied by the game. Rolling the exact model through them is not a guess --
        # those ticks are already determined, so the plan starts from a real state
        # instead of one that has moved on.
        if pending:
            s = apply_actions(s, list(pending))
        s = project_state(s, self.ahead)
        goals = self._scenario_goals(s)
        best_score = None
        best_first = s.held

        # Depth-first over decisions; cheap enough at 2^6 = 64 paths.
        for bits in range(1 << self._decisions):
            plan = [(bits >> k) & 1 == 1 for k in range(self._decisions)]
            score = self._score(s, goals, plan, deadline)
            if score is None:
                break                      # out of budget
            if best_score is None or score > best_score:
                best_score = score
                best_first = plan[0]

        if self.v_cap > 0.0 and abs(s.v) > self.v_cap:
            # Too fast to be safe: brake regardless of what the plan prefers.
            best_first = s.v > 0.0
        self._last_plan = [best_first]
        return best_first

    # -- internals ------------------------------------------------------------
    def _scenario_goals(self, s: MiniState) -> list[list[float]]:
        """Predicted fish position per tick, one list per scenario.

        Scenario 0 assumes the current target holds; scenario 1 assumes the target is
        dropped (speed persists). Fast darting fish switch targets often, so having
        both keeps the plan from betting everything on one hypothesis.
        """
        per_tick: list[list[float]] = []
        for idx in range(self.scenarios):
            target = s.target if idx == 0 else -1.0
            per_tick.append(predict_fish(s.f, s.vf, target, s.sink, s.difficulty,
                                         self.horizon, s.motion))
        return per_tick

    def _score(self, s: MiniState, goals: list[list[float]], plan: list[bool],
               deadline: float) -> float | None:
        import time

        # Worst case across scenarios: optimise for the scenario that ends worst.
        worst = None
        for pred in goals:
            if time.perf_counter() > deadline:
                return None
            value = self._rollout(s, pred, plan, self.v_weight, self.excess_weight)
            worst = value if worst is None else min(worst, value)
        return worst

    @staticmethod
    def _rollout(s: MiniState, pred: list[float], plan: list[bool],
                 v_weight: float = 0.0, excess_weight: float = 4.0) -> float:
        b, v, h = s.b, s.v, s.h
        progress = s.progress
        min_progress = progress
        held = s.held
        switches = 0
        covered_ticks = 0
        # Over-speeding is what makes the bar coast for 20+ ticks after a release:
        # at 0.25 px/tick^2 a speed of 7 px/tick needs 28 ticks and 95 px to stop.
        # Penalise any speed above the braking envelope sqrt(2*a*distance).
        excess = 0.0

        group = max(1, len(pred) // max(1, len(plan)))
        for idx, fish_y in enumerate(pred):
            action = plan[min(len(plan) - 1, idx // group)]
            if action != held:
                switches += 1
                held = action
            # The game tests coverage with the NEW fish position and the OLD bar.
            covered = in_bar(b, h, fish_y)
            b, v = step_bar(b, v, h, held, covered)
            gap = abs(bar_goal(fish_y, h) - b)
            v_safe = math.sqrt(2.0 * ACCEL * max(0.0, gap - 0.5)) + 1.5
            if abs(v) > v_safe:
                excess += (abs(v) - v_safe) ** 2
            if v_weight:
                excess += v_weight * 0.0  # placeholder, replaced below
            progress += 0.002 if covered else -0.003
            speed_cost = v_weight * v * v
            if covered:
                covered_ticks += 1
            if progress <= 0.0:
                return -1e6 - (1.0 - progress)
            if progress >= 1.0:
                # Already caught: reward finishing early.
                return 1e5 + (len(pred) - idx)
            min_progress = min(min_progress, progress)

        goal = bar_goal(pred[-1], h)
        centre = b + h * 0.5
        # Distance from the ideal position, normalised by half the bar.
        miss = abs(centre - (goal + h * 0.5)) / max(1.0, h * 0.5)
        return (progress * 1000.0
                + min_progress * 300.0
                + covered_ticks * 0.5
                - miss * 2.0
                - abs(v) * 0.5
                - excess * excess_weight
                - speed_cost * len(pred)
                - switches * 0.02)


def make_controller(kind: str):
    kind = (kind or "mpc").lower()
    if kind == "brake":
        return BrakeController()
    if kind == "off":
        return None
    return MpcController()
