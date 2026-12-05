"""Cutover-gate state tracker — per (controller, scope) hold by time.

INSTRUCTION-208A V2 / parent INSTRUCTION-208; INSTRUCTION-664G (owner ruling
664-R3, "7 days, by time").

The background evaluator of api/routes/forecast.py calls update_hold once per
(controller, scope) at each evaluation. The hold is the time that all four
gates have passed at consecutive evaluations: each step between two passing
evaluations adds its length, at most max_step_s, so a restart or a stall keeps
the hold but does not add the time that nothing evaluated. A failing
evaluation sets the hold to 0.

The hold survives a restart (state version 2). A state of version 1 held
counts of page reads (the defect D4 of INSTRUCTION-664) and is not restored.

The last evaluation's result is kept here for the read-only route.

State is owned by HistorianController via save_state / restore_state.
"""

import math
from threading import Lock
from typing import Dict, Optional, Tuple

TRACKER_STATE_VERSION = 2


class ForecastCutoverGateTracker:
    """Per (controller, scope) hold by time, with persistence."""

    def __init__(self) -> None:
        self._holds: Dict[Tuple[str, str], Dict[str, object]] = {}
        self._lock = Lock()
        self._last_result: Optional[dict] = None

    def update_hold(
        self, controller: str, scope: str, all_pass: bool,
        now_ts: float, max_step_s: float,
    ) -> float:
        """Records one evaluation; returns the hold in seconds."""
        with self._lock:
            key = (controller, scope)
            now = float(now_ts)
            entry = self._holds.get(key)
            if not all_pass:
                self._holds[key] = {"held_s": 0.0, "last_ts": now, "passing": False}
                return 0.0
            held = 0.0
            if entry is not None and entry.get("passing") is True:
                last = entry.get("last_ts")
                step = now - float(now if last is None else last)
                if not math.isfinite(step) or step < 0.0:
                    step = 0.0
                held = float(entry.get("held_s") or 0.0) + min(step, float(max_step_s))
            self._holds[key] = {"held_s": held, "last_ts": now, "passing": True}
            return held

    def get_hold_s(self, controller: str, scope: str) -> float:
        """Non-mutating read."""
        with self._lock:
            entry = self._holds.get((controller, scope))
            return float(entry.get("held_s") or 0.0) if entry else 0.0

    def set_last_result(self, result: dict) -> None:
        with self._lock:
            self._last_result = result

    def get_last_result(self) -> Optional[dict]:
        with self._lock:
            return self._last_result

    def to_dict(self) -> dict:
        with self._lock:
            return {
                "version": TRACKER_STATE_VERSION,
                "holds": {
                    f"{c}|{s}": dict(v) for (c, s), v in self._holds.items()
                },
            }

    def from_dict(self, data: dict) -> None:
        """Restores a state of version 2; any other state gives no hold."""
        with self._lock:
            self._holds = {}
            if not isinstance(data, dict) or data.get("version") != TRACKER_STATE_VERSION:
                return
            for key, v in (data.get("holds") or {}).items():
                if "|" not in str(key) or not isinstance(v, dict):
                    continue
                try:
                    held = float(v.get("held_s"))
                    last = float(v.get("last_ts"))
                except (TypeError, ValueError):
                    continue
                if not (math.isfinite(held) and math.isfinite(last)) or held < 0.0:
                    continue
                c, s = str(key).split("|", 1)
                self._holds[(c, s)] = {
                    "held_s": held, "last_ts": last,
                    "passing": v.get("passing") is True,
                }


_default_tracker: Optional[ForecastCutoverGateTracker] = None
_default_tracker_lock = Lock()


def get_cutover_gate_tracker() -> ForecastCutoverGateTracker:
    """Module-level singleton accessor."""
    global _default_tracker
    with _default_tracker_lock:
        if _default_tracker is None:
            _default_tracker = ForecastCutoverGateTracker()
        return _default_tracker


def _reset_cutover_gate_tracker() -> None:
    """Test-only: reset the module-level singleton."""
    global _default_tracker
    with _default_tracker_lock:
        _default_tracker = None
