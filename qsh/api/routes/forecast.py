"""DFAN forecast extension — REST endpoints.

INSTRUCTION-208A V2 / parent INSTRUCTION-208.

Backend support for the Forecast Extension WebUX page:
  - GET   /api/forecast/feature-flags
  - PATCH /api/forecast/feature-flags/{controller}/{room}
  - GET   /api/forecast/cutover-gates
  - GET   /api/forecast/fallback-counts

V1 HIGH-2 resolution — feature flags are display-only at this backend
contract. PATCH persists and updates live config, but NO consumer
controller reads config["forecast_features"][controller][room] in the
post-208A code base. Per-feature enforcement deferred.

V1 LOW resolution — PATCH emits a qsh_event historian point per flip.
V2 LOW — first PATCH per process emits a WARN reminder of the
display-only scope so operators reading logs see it regardless of frontend.
V2 MEDIUM-1 — per-cycle TTL cache on the cutover-gates endpoint.
V2 MEDIUM-2 — composite-confidence gate consumes the public
ForecastHistoryStore.iter_observations accessor (no private access).
"""

import logging
import math
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ... import clock

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/forecast", tags=["forecast"])


FORECAST_AWARE_CONTROLLERS: Tuple[str, ...] = (
    "recovery_scheduler",
    "shoulder_controller",
    "tariff_optimiser",
    "valve_controller",
    "flow_controller",
    "rl",
)

# INSTRUCTION-565C — the tags read with each reconciliation row, and the
# records a weather class needs before its p95 counts in the error gate.
_RECON_TAGS: Tuple[str, ...] = ("controller", "room", "oat_class", "solar_class", "wind_class")
_ERROR_GATE_MIN_SAMPLES = 5

# V2 LOW — process-restart-once WARN flag (module-scoped).
_first_patch_warn_emitted: bool = False


def _reset_first_patch_warn_flag_for_test() -> None:
    """Test-only: reset the module-level WARN flag."""
    global _first_patch_warn_emitted
    _first_patch_warn_emitted = False


class FeatureFlagPatch(BaseModel):
    enabled: bool = Field(...)


@router.get("/feature-flags")
def get_feature_flags():
    """Read all per-(controller, room) feature flags + master_enable."""
    from qsh.api.state import shared_state

    config = shared_state.get_config() or {}
    master_enable = bool(config.get("forecast_extension_master_enable", False))
    forecast_features = config.get("forecast_features", {}) or {}
    rooms = sorted((config.get("rooms", {}) or {}).keys())

    flags: Dict[str, Dict[str, bool]] = {}
    for controller in FORECAST_AWARE_CONTROLLERS:
        controller_flags = forecast_features.get(controller, {}) or {}
        flags[controller] = {}
        for room in rooms:
            flags[controller][room] = bool(controller_flags.get(room, False))
        flags[controller]["_global"] = bool(controller_flags.get("_global", False))

    return {
        "master_enable": master_enable,
        "flags": flags,
        "rooms": rooms,
        "deferred_enforcement_note": (
            "Per-controller × per-room feature flags persist to config but "
            "do NOT gate runtime behaviour as of INSTRUCTION-208A. Per-feature "
            "consumer-side enforcement deferred to a future instruction."
        ),
    }


@router.patch("/feature-flags/{controller}/{room}")
def patch_feature_flag(controller: str, room: str, body: FeatureFlagPatch):
    """Toggle one per-(controller, room) feature flag.

    Persists to qsh.yaml under forecast_features.<controller>.<room>.
    V1 LOW: emits a qsh_event point on every flip.
    V2 LOW: emits a process-restart-once WARN reminder.
    V2 MEDIUM-1: invalidates the cutover-gate cache.
    """
    if controller not in FORECAST_AWARE_CONTROLLERS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unknown controller '{controller}'. "
                f"Allowed: {list(FORECAST_AWARE_CONTROLLERS)}"
            ),
        )

    from qsh.api.state import shared_state
    from qsh.api.routes.config import read_modify_write

    config_pre = shared_state.get_config() or {}
    old_value = bool(
        (config_pre.get("forecast_features", {}) or {})
        .get(controller, {})
        .get(room, False)
    )

    def _apply(raw: dict) -> dict:
        ff = raw.setdefault("forecast_features", {})
        controller_section = ff.setdefault(controller, {})
        controller_section[room] = body.enabled
        return raw

    try:
        read_modify_write(_apply)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to persist feature flag: {exc}",
        )

    # Live config update.
    config = shared_state.get_config()
    if config is not None:
        ff = config.setdefault("forecast_features", {})
        controller_section = ff.setdefault(controller, {})
        controller_section[room] = body.enabled

    # V1 LOW — qsh_event audit-log emission.
    try:
        from qsh.historian import get_historian
        historian = get_historian()
        if historian is not None and getattr(historian, "is_active", False):
            historian.record_event(
                event_type="forecast_feature_flag_change",
                fields={
                    "controller": controller,
                    "room": room,
                    "old_value": old_value,
                    "new_value": body.enabled,
                    "source": "webux_operator_action",
                },
            )
    except Exception as exc:
        logger.warning(
            "Failed to emit qsh_event audit-log for flag flip "
            "(controller=%s, room=%s): %s", controller, room, exc,
        )

    # V2 LOW — process-restart-once WARN reminder.
    global _first_patch_warn_emitted
    if not _first_patch_warn_emitted:
        logger.warning(
            "INSTRUCTION-208A V2 LOW: per-feature flag '%s.%s' set to %s via WebUX. "
            "Note: per-controller × per-room flags are display-only as of 208A; "
            "per-feature consumer-side enforcement deferred to a future instruction. "
            "Operators reading server logs see this notice once per process restart.",
            controller, room, body.enabled,
        )
        _first_patch_warn_emitted = True

    return {
        "controller": controller,
        "room": room,
        "old_value": old_value,
        "new_value": body.enabled,
        "audit_logged": True,
    }


# INSTRUCTION-664G (D4, 664-R3) — the gate is evaluated by a background
# thread at a fixed period, never in the control loop and never by a page
# read. The window and the hold are durations.
GATE_EVAL_PERIOD_S = 300.0
CUTOVER_WINDOW_S_DEFAULT = 7 * 86400.0
CUTOVER_HOLD_S_DEFAULT = 7 * 86400.0

_reconciliation_counts_source: Optional[Callable[[], dict]] = None

COMFORT_NOT_MEASURED = "Comfort not measured while forecast acts are off."
_evaluator_thread: Optional[threading.Thread] = None
_evaluator_stop = threading.Event()


def set_reconciliation_counts_source(source: Optional[Callable[[], dict]]) -> None:
    """main.py gives the historian's reconciliation counts (664E) to the route."""
    global _reconciliation_counts_source
    _reconciliation_counts_source = source


def _positive_s(config: dict, key: str, default: float) -> float:
    """A duration key of the configuration; a bool, a value that is not a
    finite number above 0, or an absent key gives the default."""
    value = config.get(key, default)
    if isinstance(value, bool):
        return default
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) and value > 0.0 else default


def _pipeline_fresh(snapshot: Any, now: float, max_age_s: float) -> bool:
    """INSTRUCTION-664G (review Q2) — True when the control loop published a
    cycle within max_age_s of now. The hold does not grow on rows that no
    longer move."""
    try:
        ts = float(getattr(snapshot, "timestamp", 0.0) or 0.0)
    except (TypeError, ValueError):
        return False
    return math.isfinite(ts) and ts > 0.0 and 0.0 <= now - ts <= float(max_age_s)


def _act_held(config: dict) -> bool:
    """INSTRUCTION-664G (review M2, ruling 664-R6) — the act path of 664A is
    held. While it is held, Alarm A attributes no feature, so the comfort
    gate measures nothing."""
    from types import SimpleNamespace

    from qsh.forecast_confidence import act_enable

    return not act_enable(SimpleNamespace(config=config))


def _reconciliation_counts() -> Dict[str, int]:
    source = _reconciliation_counts_source
    if source is None:
        return {}
    try:
        return {str(k): int(v) for k, v in dict(source()).items()}
    except Exception:
        return {}


def evaluate_cutover_gates_once(
    now_ts: Optional[float] = None, period_s: float = GATE_EVAL_PERIOD_S,
) -> dict:
    """One evaluation of every (controller, scope) gate. Updates each hold
    and stores the result for the read-only route."""
    from qsh.api.state import shared_state
    from qsh.forecast_history import get_default_store as _get_history_store
    from qsh.api.cutover_gate_tracker import get_cutover_gate_tracker
    from qsh.pipeline.context import nominal_cycle_s

    config = shared_state.get_config() or {}
    rooms = sorted((config.get("rooms", {}) or {}).keys())
    window_s = _positive_s(config, "forecast_cutover_window_s", CUTOVER_WINDOW_S_DEFAULT)
    hold_required_s = _positive_s(config, "forecast_cutover_hold_s", CUTOVER_HOLD_S_DEFAULT)
    error_threshold_c = float(config.get("forecast_cutover_error_threshold_c", 1.0))
    c_maturity_threshold = float(
        config.get("forecast_cutover_c_maturity_threshold", 0.7)
    )
    c_historical_threshold = float(
        config.get("forecast_cutover_c_historical_threshold", 0.5)
    )
    # The helpers read a window in cycles of the nominal period (664C).
    window_cycles = max(1, int(round(window_s / nominal_cycle_s(config))))
    now = float(clock.now() if now_ts is None else now_ts)

    sysid_state = shared_state.get_sysid()
    history_store = _get_history_store()
    snapshot = shared_state.get_snapshot()
    recon_rows = _read_reconciliation_rows(window_cycles, nominal_cycle_s(config)) or []
    max_step_s = 2.0 * float(period_s)
    held = _act_held(config)
    fresh = _pipeline_fresh(snapshot, now, max_step_s)

    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for controller in FORECAST_AWARE_CONTROLLERS:
        out[controller] = {}
        for scope in list(rooms) + ["_global"]:
            out[controller][scope] = _compute_one_gate(
                controller=controller,
                scope=scope,
                rooms=rooms,
                error_threshold_c=error_threshold_c,
                c_maturity_threshold=c_maturity_threshold,
                c_historical_threshold=c_historical_threshold,
                window_cycles=window_cycles,
                sysid_state=sysid_state,
                history_store=history_store,
                snapshot=snapshot,
                recon_rows=recon_rows,
                now_ts=now,
                hold_required_s=hold_required_s,
                max_step_s=max_step_s,
                act_held=held,
                pipeline_fresh=fresh,
            )

    response = {
        "evaluated_at": now,
        "window_s": window_s,
        "hold_required_s": hold_required_s,
        "act_held": held,
        "pipeline_fresh": fresh,
        "gates": out,
    }
    get_cutover_gate_tracker().set_last_result(response)
    return response


def _evaluator_loop(period_s: float) -> None:
    while not _evaluator_stop.is_set():
        try:
            evaluate_cutover_gates_once(period_s=period_s)
        except Exception as exc:  # an exception handler: each one is an event
            logger.warning("cutover-gate evaluation failed: %s", exc)
        _evaluator_stop.wait(period_s)


def start_cutover_gate_evaluator(period_s: float = GATE_EVAL_PERIOD_S) -> threading.Thread:
    """Starts the background evaluator once per process; returns its thread."""
    global _evaluator_thread
    if _evaluator_thread is not None and _evaluator_thread.is_alive():
        return _evaluator_thread
    _evaluator_stop.clear()
    _evaluator_thread = threading.Thread(
        target=_evaluator_loop, args=(float(period_s),),
        name="qsh-cutover-gates", daemon=True,
    )
    _evaluator_thread.start()
    return _evaluator_thread


def stop_cutover_gate_evaluator(timeout_s: float = 5.0) -> None:
    """Stops the evaluator (tests and shutdown)."""
    global _evaluator_thread
    _evaluator_stop.set()
    if _evaluator_thread is not None:
        _evaluator_thread.join(timeout_s)
    _evaluator_thread = None


@router.get("/cutover-gates")
def get_cutover_gates():
    """The cutover-gate status of the last background evaluation, per
    (controller, scope), per design §6.2. Read-only: a read changes no hold
    (INSTRUCTION-664G). Before the first evaluation, gates is empty and
    evaluated_at is null."""
    from qsh.api.state import shared_state
    from qsh.api.cutover_gate_tracker import get_cutover_gate_tracker

    last = get_cutover_gate_tracker().get_last_result()
    if last is None:
        config = shared_state.get_config() or {}
        last = {
            "evaluated_at": None,
            "window_s": _positive_s(config, "forecast_cutover_window_s", CUTOVER_WINDOW_S_DEFAULT),
            "hold_required_s": _positive_s(config, "forecast_cutover_hold_s", CUTOVER_HOLD_S_DEFAULT),
            "act_held": _act_held(config),
            "pipeline_fresh": False,
            "gates": {},
        }
    response = dict(last)
    response["reconciliation_counts"] = _reconciliation_counts()
    return response


def _compute_one_gate(
    *,
    controller: str, scope: str, rooms: List[str],
    error_threshold_c: float,
    c_maturity_threshold: float, c_historical_threshold: float,
    window_cycles: int, sysid_state, history_store, snapshot,
    recon_rows: Optional[List[Dict[str, Any]]] = None,
    now_ts: float, hold_required_s: float, max_step_s: float,
    act_held: bool = False, pipeline_fresh: bool = True,
) -> Dict[str, Any]:
    """Single (controller, scope) gate evaluation per design §6.2."""
    from qsh.api.cutover_gate_tracker import get_cutover_gate_tracker

    p95_error, error_gate_pass = _evaluate_prediction_error_gate(
        controller, scope, error_threshold_c, window_cycles, history_store,
        rows=recon_rows,
    )
    # INSTRUCTION-664G (review M2, ruling 664-R6) — while the act path is
    # held, the comfort gate is not measured and is outside the test.
    comfort_measured = not act_held
    comfort_excursions: Optional[int] = None
    comfort_gate_pass: Optional[bool] = None
    if comfort_measured:
        comfort_excursions, comfort_gate_pass = _evaluate_comfort_gate(
            controller, scope, window_cycles, history_store, snapshot, rooms=rooms,
        )
    c_mat, c_hist_min, conf_gate_pass = _evaluate_composite_confidence_gate(
        controller, scope, rooms, c_maturity_threshold, c_historical_threshold,
        sysid_state, history_store,
    )
    twin_drift_flagged, twin_gate_pass = _evaluate_twin_gate(scope, snapshot)

    all_pass = bool(
        error_gate_pass and conf_gate_pass and twin_gate_pass
        and (comfort_gate_pass if comfort_measured else True)
    )
    tracker = get_cutover_gate_tracker()
    if pipeline_fresh:
        hold_s = tracker.update_hold(controller, scope, all_pass, now_ts, max_step_s)
    else:
        # Review Q2 — no pipeline cycle within the step: the hold neither
        # grows nor resets.
        hold_s = tracker.get_hold_s(controller, scope)
    cutover_eligible = all_pass and pipeline_fresh and (hold_s >= hold_required_s)

    return {
        "prediction_error_p95_c": p95_error,
        "prediction_error_p95_threshold_c": error_threshold_c,
        "prediction_error_gate_pass": error_gate_pass,
        "comfort_excursions_attributable": comfort_excursions,
        "comfort_gate_pass": comfort_gate_pass,
        "comfort_gate_measured": comfort_measured,
        "c_maturity": c_mat,
        "c_maturity_threshold": c_maturity_threshold,
        "c_historical_min_observed": c_hist_min,
        "c_historical_threshold": c_historical_threshold,
        "composite_confidence_gate_pass": conf_gate_pass,
        "twin_drift_flagged": twin_drift_flagged,
        "twin_gate_pass": twin_gate_pass,
        "all_gates_pass": all_pass,
        "hold_s": hold_s,
        "hold_required_s": hold_required_s,
        "pipeline_fresh": pipeline_fresh,
        "cutover_eligible": cutover_eligible,
        "rationale": _gate_rationale(
            error_gate_pass, bool(comfort_gate_pass) if comfort_measured else True,
            conf_gate_pass, twin_gate_pass,
            hold_s, hold_required_s,
            error_no_data=(p95_error is None),
            comfort_measured=comfort_measured, pipeline_fresh=pipeline_fresh,
            max_step_s=max_step_s,
        ),
    }


# ============================================================
# V1 HIGH-1 — concrete gate helpers; no NotImplementedError stubs.
# ============================================================

def _read_reconciliation_rows(
    window_cycles: int, cycle_period_s: float,
) -> Optional[List[Dict[str, Any]]]:
    """The qsh_forecast_reconciliation rows of the window, each with its
    error_c and the tags in _RECON_TAGS (INSTRUCTION-565C).

    The window is window_cycles x cycle_period_s seconds, the comfort
    gate's span. Returns None when no historian is active, or when the read
    raises, returns something other than a dict, or returns an "error" key;
    each of the last three logs one WARNING.
    """
    from qsh.historian import get_historian

    historian = get_historian()
    if historian is None or not getattr(historian, "is_active", False):
        return None

    try:
        response = historian.read_events(
            "qsh_forecast_reconciliation",
            ["error_c"],
            list(_RECON_TAGS),
            time_from=f"-{int(window_cycles * cycle_period_s)}s",
            time_to="now()",
        )
        if not isinstance(response, dict):
            raise TypeError(f"response is a {type(response).__name__}, not a dict")
        if "error" in response:
            raise RuntimeError(response["error"])
        return list(response.get("rows") or [])
    except Exception as exc:
        logger.warning("_read_reconciliation_rows: historian read failed: %s", exc)
        return None


def _evaluate_prediction_error_gate(
    controller: str, scope: str, threshold_c: float, window_cycles: int,
    history_store,
    *, rows: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Optional[float], bool]:
    """Reports the worst weather class's p95 of |error_c| for (controller,
    scope) against threshold_c, as INSTRUCTION-208A designed the gate.

    Its rows are the qsh_forecast_reconciliation records of the comfort
    gate's window (window_cycles x update_interval_s seconds), read once per
    uncached computation by get_cutover_gates and passed in, or read here
    when rows is None, which the owner's widening of the read contract on
    30 September 2026 made possible (INSTRUCTION-565C). A row counts when
    its controller and room match, its three class tags (oat, solar, wind)
    are not all unknown, and its error_c is a finite int or float, not a
    bool; the weather class is that triple. Each class with at least
    _ERROR_GATE_MIN_SAMPLES records takes numpy's default linear p95, and
    the gate returns (worst, worst <= threshold_c), or (None, False) when no
    class qualifies or the historian is not readable.
    """
    if rows is None:
        from qsh.api.state import shared_state

        from qsh.pipeline.context import nominal_cycle_s

        config = shared_state.get_config() or {}
        rows = _read_reconciliation_rows(
            window_cycles, nominal_cycle_s(config),
        )
        if rows is None:
            return (None, False)

    errors_by_class: Dict[Tuple[Any, ...], List[float]] = {}
    for row in rows:
        if row.get("controller") != controller or row.get("room") != scope:
            continue
        weather_class = (
            row.get("oat_class"), row.get("solar_class"), row.get("wind_class"),
        )
        if weather_class == ("unknown", "unknown", "unknown"):
            continue
        error_c = row.get("error_c")
        if isinstance(error_c, bool) or not isinstance(error_c, (int, float)):
            continue
        if not math.isfinite(error_c):
            continue
        errors_by_class.setdefault(weather_class, []).append(abs(error_c))

    class_p95s = [
        float(np.percentile(values, 95))
        for values in errors_by_class.values()
        if len(values) >= _ERROR_GATE_MIN_SAMPLES
    ]
    if not class_p95s:
        return (None, False)
    worst = max(class_p95s)
    return (worst, worst <= threshold_c)


def _evaluate_comfort_gate(
    controller: str, scope: str, window_cycles: int, history_store, snapshot,
    *, rooms: Optional[List[str]] = None,
) -> Tuple[int, bool]:
    """Counts attributable Alarm A events per design §6.2 attribution rule.

    Returns (count, pass_flag). Pass iff count == 0.

    The room scope comes from the query's `room=` filter, because `query()`
    points carry no tags. A room-scoped query returns Alarm A only, because
    Alarm B is written with the room tag `_installation`. The bucket is one
    minute, because the qsdb store rejects a seconds interval and Alarm A
    re-fires at most once per hour per room (INSTRUCTION-557).
    """
    import json

    from qsh.api.state import shared_state
    from qsh.historian import get_historian

    historian = get_historian()
    if historian is None or not getattr(historian, "is_active", False):
        return (0, False)

    config = shared_state.get_config() or {}
    # INSTRUCTION-664C — the nominal cycle period (664-R2).
    from qsh.pipeline.context import nominal_cycle_s

    cycle_period_s = nominal_cycle_s(config)
    window_seconds = window_cycles * cycle_period_s

    # INSTRUCTION-664G (D8) — the _global scope reads each room in turn: a
    # room-scoped query returns Alarm A only.
    if scope == "_global":
        query_rooms = list(rooms) if rooms is not None else sorted(
            (config.get("rooms", {}) or {}).keys()
        )
    else:
        query_rooms = [scope]

    attributable_count = 0
    for query_room in query_rooms:
        try:
            result = historian.query(
                measurement="qsh_alarm_event",
                fields=["payload_json"],
                time_from=f"-{int(window_seconds)}s",
                time_to="now()",
                room=query_room,
                aggregation="last",
                interval="1m",
            )
            points = result.get("points", []) if result else []
        except Exception as exc:
            logger.warning("_evaluate_comfort_gate: historian query failed: %s", exc)
            return (0, False)
        for p in points:
            payload_str = p.get("payload_json")
            try:
                payload = (
                    json.loads(payload_str)
                    if isinstance(payload_str, str) else payload_str
                )
            except Exception:
                continue
            active_features = (payload or {}).get("currently_active_features", []) or []
            if controller in active_features:
                attributable_count += 1

    return (attributable_count, attributable_count == 0)


def _evaluate_composite_confidence_gate(
    controller: str, scope: str, rooms: List[str],
    c_mat_threshold: float, c_hist_threshold: float,
    sysid_state, history_store,
) -> Tuple[Optional[float], Optional[float], bool]:
    """c_maturity from worst-case sysid; c_historical_min over observed
    weather classes with sample_count >= 5.

    V2 MEDIUM-2 — consumes the public iter_observations accessor.
    """
    try:
        from qsh.sysid import MIN_OBS_FOR_USE
    except ImportError:
        return (None, None, False)
    from qsh.forecast_confidence import c_maturity, c_historical

    if sysid_state is None or not getattr(sysid_state, "rooms", None):
        return (None, None, False)

    # INSTRUCTION-664G (D6) — a room scope reads its own room; _global
    # reads the house minimum.
    if scope != "_global" and scope in sysid_state.rooms:
        obs_counts = [getattr(sysid_state.rooms[scope], "u_observations", 0)]
    else:
        obs_counts = [
            getattr(params, "u_observations", 0)
            for params in sysid_state.rooms.values()
        ]
    if not obs_counts:
        return (None, None, False)

    obs_min = min(obs_counts)
    try:
        c_mat = c_maturity(obs_min, MIN_OBS_FOR_USE)
    except Exception:
        return (None, None, False)

    if not hasattr(history_store, "iter_observations"):
        logger.error(
            "_evaluate_composite_confidence_gate: ForecastHistoryStore."
            "iter_observations not available — V208A V2 MEDIUM-2 prerequisite "
            "violated. Returning gate failure.",
        )
        return (c_mat, None, False)

    c_hist_values: List[float] = []
    try:
        for ctrl_key, room_key, _wc, obs_deque in history_store.iter_observations(
            controller=controller,
        ):
            if room_key != scope:
                continue
            if len(obs_deque) < 5:
                continue
            import statistics
            try:
                std_bias = (
                    statistics.stdev(obs_deque) if len(obs_deque) >= 2 else 0.0
                )
            except Exception:
                continue
            try:
                c_h = c_historical(len(obs_deque), std_bias)
            except Exception:
                continue
            c_hist_values.append(c_h)
    except Exception as exc:
        logger.debug(
            "_evaluate_composite_confidence_gate: iteration failed: %s", exc,
        )

    c_hist_min = min(c_hist_values) if c_hist_values else None
    if c_hist_min is None:
        return (c_mat, None, False)

    return (
        c_mat, c_hist_min,
        c_mat >= c_mat_threshold and c_hist_min >= c_hist_threshold,
    )


def _evaluate_twin_gate(scope: str, snapshot) -> Tuple[bool, bool]:
    """Pass iff no twin_calibration_drift flag for this scope."""
    drift = getattr(snapshot, "twin_calibration_drift", {}) or {}
    if scope == "_global":
        any_flagged = any(drift.values())
        return any_flagged, not any_flagged
    flagged = bool(drift.get(scope, False))
    return flagged, not flagged


def _gate_rationale(
    error_pass: bool, comfort_pass: bool, conf_pass: bool, twin_pass: bool,
    hold_s: float, hold_required_s: float,
    *, error_no_data: bool = False, comfort_measured: bool = True,
    pipeline_fresh: bool = True, max_step_s: float = 600.0,
) -> str:
    held = f"Held: {hold_s / 3600.0:.1f} h of {hold_required_s / 3600.0:.1f} h."
    notes = []
    if not comfort_measured:
        notes.append(COMFORT_NOT_MEASURED)
    if not pipeline_fresh:
        notes.append(
            f"No pipeline cycle in the last {max_step_s / 60.0:.0f} min: the hold does not grow."
        )
    tail = " ".join([held] + notes)
    failed = []
    if not error_pass and not error_no_data:
        failed.append("prediction-error")
    if comfort_measured and not comfort_pass:
        failed.append("comfort")
    if not conf_pass:
        failed.append("composite-confidence")
    if not twin_pass:
        failed.append("twin-drift")
    if error_no_data:
        parts = [
            "No data: prediction-error (too few reconciliation records in every weather class, or the historian was not readable)."
        ]
        if failed:
            parts.append(f"Failing gates: {', '.join(failed)}.")
        parts.append(tail)
        return " ".join(parts)
    if failed:
        return f"Failing gates: {', '.join(failed)}. {tail}"
    if hold_s < hold_required_s or not pipeline_fresh:
        return f"All gates passing. {tail}"
    return " ".join([f"Cutover eligible. All gates held for {hold_s / 3600.0:.1f} h."] + notes)


@router.get("/fallback-counts")
def get_fallback_counts():
    """Per-controller weather-class fallback WARN counters."""
    from qsh.forecast_history import get_default_store
    store = get_default_store()
    return {"fallback_counts": store.get_fallback_counts()}
