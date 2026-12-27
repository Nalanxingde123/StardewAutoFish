"""Full-session telemetry for the fishing minigame.

Why this exists: the controller's real-world behaviour can only be tuned with data
from the real game. The simulator says things that do not always survive contact with
input latency, sensor age and modded fish. So every minigame tick is written to a CSV
and analysed offline by `tools/analyze_trace.py`.

What is recorded per tick (logical pixels, one row = one engine tick):

    t            engine monotonic time
    age_ms       how old the snapshot was when we acted on it
    bar, v       bobberBarPos, bobberBarSpeed
    h            bobberBarHeight
    fish, vf     bobberPosition, bobberSpeed
    target       bobberTargetPosition (-1 = none)
    sink, motion, difficulty
    covered      bobberInBar as reported by the game
    held         the input we have down after this tick's decision
    want         the decision this tick
    progress     distanceFromCatching

The trace is written with a buffered handle and flushed at minigame end, so the cost
at 60 Hz stays negligible.
"""

from __future__ import annotations

import csv
import os
import time
from pathlib import Path

COLUMNS = ["t", "age_ms", "bar", "v", "h", "fish", "vf", "target", "sink",
           "motion", "difficulty", "covered", "held", "want", "progress"]


def trace_dir() -> Path:
    for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("TEMP")):
        if not base:
            continue
        try:
            d = Path(base) / "StardewAutoFish" / "traces"
            d.mkdir(parents=True, exist_ok=True)
            return d
        except Exception:
            continue
    return Path(".")


class MinigameTrace:
    """Per-minigame CSV writer. One file per minigame keeps them easy to share."""

    def __init__(self, enabled: bool = True, max_bytes: int = 40 * 1024 * 1024):
        self.enabled = enabled
        self.max_bytes = max_bytes
        self._fh = None
        self._writer = None
        self.path: Path | None = None
        self.rows = 0

    def start(self, header: dict | None = None) -> None:
        if not self.enabled:
            return
        self.close()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        try:
            folder = trace_dir()
            # One file per minigame: keep it bounded so long sessions cannot fill
            # the disk with thousands of CSVs.
            try:
                olds = sorted(folder.glob("minigame-*.csv"))
                for stale in olds[:-300]:
                    stale.unlink(missing_ok=True)
            except Exception:
                pass
            self.path = folder / f"minigame-{stamp}.csv"
            self._fh = open(self.path, "w", newline="", encoding="utf-8")
            self._writer = csv.writer(self._fh)
            self._writer.writerow(COLUMNS)
            if header:
                self._writer.writerow(["#"] + [f"{k}={v}" for k, v in header.items()])
            self.rows = 0
        except Exception:
            self._fh = None
            self._writer = None

    def write(self, **fields) -> None:
        if self._writer is None:
            return
        try:
            self._writer.writerow([fields.get(c, "") for c in COLUMNS])
            self.rows += 1
            if self.rows % 120 == 0 and self._fh is not None:
                self._fh.flush()
                if self._fh.tell() > self.max_bytes:
                    self.enabled = False      # stop rather than fill the disk
        except Exception:
            pass

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.flush()
                self._fh.close()
            except Exception:
                pass
        self._fh = None
        self._writer = None


def summarize_trace(path: Path) -> dict:
    """Cheap summary used by the panel / log line after a minigame."""
    try:
        import csv as _csv
        with open(path, newline="", encoding="utf-8") as fh:
            rows = [r for r in _csv.DictReader(fh) if r.get("t") not in (None, "#")]
        if not rows:
            return {}
        prog = [float(r["progress"]) for r in rows]
        covered = [r["covered"] == "True" for r in rows]
        return {
            "rows": len(rows),
            "min_progress": min(prog),
            "coverage": sum(covered) / len(covered),
            "seconds": (float(rows[-1]["t"]) - float(rows[0]["t"])),
        }
    except Exception:
        return {}
