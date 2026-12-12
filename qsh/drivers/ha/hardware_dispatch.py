"""
Hardware Control Routing -- Phase 2

Multi-method heat source and TRV control.

Control methods:
  octopus_api  -- Direct GraphQL (Octopus Cosy HP)
  ha_service   -- HA service calls (Vaillant, Daikin, Samsung, OpenTherm, etc.)
  mqtt         -- Publish to MQTT topics via HA mqtt.publish service
  entity       -- Write to HA input_number/input_text (user automation drives hardware)
  trvs_only    -- No heat source control, TRV optimisation only
"""

import logging
import math
from typing import Optional
from .integration import WriteOutcome, fetch_ha_entity, fetch_ha_entity_full, ha_api_available, set_ha_service
from qsh.signal_bus import FLOW_BELOW_RETURN_MARGIN_C
# INSTRUCTION-669B — the event of a TRV setpoint clamp and its spec are those
# of qsh.valve_control, which the MQTT route of HardwareController also uses.
from ...heat_source_limits import active_source_flow_limits
from ...valve_control import TRV_SETPOINT_CLAMPED_EVENT
from ...valve_control import register_trv_clamp_event as _register_trv_clamp_event


# Lower bound on the readback mismatch alarm threshold. Preserves
# pre-INSTRUCTION-249 behaviour as a floor; the effective threshold is
# the larger of this constant and a write-budget-derived value.
READBACK_MISMATCH_FLOOR_CYCLES = 5

# Pipeline cycle interval in seconds. Source of truth: HADriver
# constructor at qsh/drivers/ha/driver.py:122
# (self._cycle_interval = config.get("cycle_interval", 30)). If the
# cycle interval is ever made per-install-tunable beyond the default,
# plumb the value through here from the driver rather than leaving the
# constant.
PIPELINE_CYCLE_SECONDS = 30.0

# Safety margin (cycles) added on top of the debounce-derived wait.
# Sized for typical R290 compressor cold-start response: 90-180 s from
# command receipt to observable power draw crossing the off-power threshold
# in hardware_dispatch's observed_mode classifier. 6 cycles = 180 s
# covers the upper end of normal response. Sized at 0.1 kW, the heat-pump
# type value; a higher threshold lengthens the crossing (INSTRUCTION-646A).
READBACK_SAFETY_MARGIN_CYCLES = 6

# The readback's off-power threshold when the caller gives none: the heat-pump
# registry value. Callers give the active source's resolved value
# (SourceCapabilities.off_power_threshold_kw, INSTRUCTION-646A).
DEFAULT_OFF_POWER_THRESHOLD_KW = 0.1

# Legacy alias retained for the modules that use it as a default for
# fields/initial state (qsh/pipeline/context.py, qsh/api/state.py) and as
# HardwareController's default monitoring time when no derivation is injected
# (qsh/pipeline/controllers/hardware_controller.py). The live monitoring time
# is derived per driver and injected into HardwareController (INSTRUCTION-563).
# Binding to the floor preserves their behaviour at the legacy value.
READBACK_MISMATCH_ALARM_THRESHOLD = READBACK_MISMATCH_FLOOR_CYCLES


def _derive_readback_threshold(
    mode_debounce_time_s: float,
    response_timeout_s: Optional[float] = None,
) -> int:
    """Compute the readback mismatch alarm threshold (in cycles).

    The single threshold (INSTRUCTION-339B B-1). The operator alarm must not
    fire before:
      - the debouncer has permitted the corresponding mode-write to land AND the
        HP has had time to respond observably:
        ceil(mode_debounce_time / cycle_time) + safety_margin; AND
      - the active source's configured command-to-fire latency has elapsed:
        ceil(response_timeout_s / cycle_time) (INSTRUCTION-339B).
    Floored at READBACK_MISMATCH_FLOOR_CYCLES. The floor/margin are a lower bound,
    so a configured response_timeout_s below the floor is clamped up and no HA
    install regresses. response_timeout_s=None (or 0) drops the timeout term,
    preserving the pre-339B value for any caller that does not supply it.

    `mode_debounce_time_s` stays the first positional argument for backward
    compatibility with the pre-339B single-arg callers; `response_timeout_s` is
    an optional keyword (HardwareController passes it to the monitoring-time function injected per driver; INSTRUCTION-563).
    """
    debounce_cycles = int(math.ceil(mode_debounce_time_s / PIPELINE_CYCLE_SECONDS))
    derived = debounce_cycles + READBACK_SAFETY_MARGIN_CYCLES
    timeout_cycles = (
        int(math.ceil(response_timeout_s / PIPELINE_CYCLE_SECONDS))
        if response_timeout_s
        else 0
    )
    return max(timeout_cycles, derived, READBACK_MISMATCH_FLOOR_CYCLES)


def readback_threshold_cycles(debouncer, response_timeout_s=None) -> int:
    """The readback-fault monitoring time, in cycles, for the HA driver.

    HardwareController owns the readback fault (INSTRUCTION-563); the
    composition root injects this function as its readback_threshold_fn. The
    debounce term is the debouncer's mode_debounce_time, because the HA path
    debounces mode writes.
    """
    return _derive_readback_threshold(
        debouncer.mode_debounce_time, response_timeout_s=response_timeout_s
    )


# ========================================================================
# FLOW TEMPERATURE CONTROL (per control method)
# ========================================================================

# Octopus API hard limits (KT-CT-4321: "not in range 30 to 70")
OCTOPUS_FLOW_MIN = 30.0
OCTOPUS_FLOW_MAX = 70.0

# Per-entity attribute cache for the HA-service flow dispatch path. Populated
# only on a successful read where all three of (min_temp, max_temp,
# target_temp_step) are present and numeric. A failed/incomplete read leaves
# the cache empty so the next dispatch retries — see INSTRUCTION-152 Task 4
# (M1: cache-on-success-only, L2: step ≤ 0 fallback).
_FLOW_ENTITY_ATTR_CACHE: dict = {}


def _is_positive_number(value) -> bool:
    """True iff value is a real number (not bool, not NaN) and > 0."""
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    if value != value:  # NaN check
        return False
    return value > 0


def _is_finite_number(value) -> bool:
    """True iff value is a real (finite) number, regardless of sign."""
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    if value != value:  # NaN check
        return False
    return value not in (float("inf"), float("-inf"))


def _clamp_and_round_flow(config, flow_svc, optimal_flow):
    """Clamp the dispatched LWT flow temperature and round to the dispatched
    step.

    INSTRUCTION-185: the entity-advertised ``min_temp``/``max_temp`` are LWT
    bounds ONLY when the dispatched HA service writes the entity's
    ``temperature`` attribute -- ``climate.set_temperature`` (Daikin /
    Vaillant / Samsung) and ``climate.set_control_setpoint`` (OpenTherm).
    For any other service the entity at ``flow_control.entity_id`` is a
    routing target rather than an LWT setpoint; reading its min/max is a
    category error.

    Concrete failure mode the gate prevents (Connor 6 May 2026): for Octopus
    Cosy via ``octopus_energy.set_heat_pump_flow_temp_config`` the climate
    entity is the **room-temperature setpoint** ("Heating Setpoint",
    min_temp=7, max_temp=30, step=0.5). Reading those bounds as LWT clamps
    silently pinned every flow demand >=30°C to 30°C, starving the HP of
    capacity on real cold days.

    When the gate evaluates False (non-LWT service), bounds come from the
    HOUSE_CONFIG runtime values: ``flow_min_internal`` /
    ``flow_max_internal`` (API-managed, defaults 25/50 per
    ``qsh/config.py:651-652``) with legacy ``flow_min`` / ``flow_max``
    (defaults 25/55 per ``qsh/config.py:1595-1596``) as a second-tier
    fallback. ``config`` IS HOUSE_CONFIG (top-level), not the
    ``flow_control`` sub-block -- the ``_internal`` keys live at the top
    level. The Octopus primary write path goes via
    ``_apply_flow_octopus_api`` and bypasses this function entirely once
    ``has_octopus`` resolves True; this function is the safety-net path for
    api-key-loss / runtime-fallback / future-vendor cases.
    """
    entity_id = flow_svc.get("entity_id")
    service = flow_svc.get("service", "")

    # Entity-advertised min/max are LWT-relevant ONLY when the dispatched
    # service writes the entity's temperature attribute. Custom services
    # (e.g. octopus_energy.set_heat_pump_flow_temp_config) treat the climate
    # entity as a routing target only -- their min/max are room-temp bounds.
    entity_is_lwt_setpoint = service in ("set_temperature", "set_control_setpoint")

    # Fallback priority: HOUSE_CONFIG _internal values (API-managed runtime
    # bounds, always present, defaults 25/50) > heat_source legacy keys
    # (defaults 25/55). config IS HOUSE_CONFIG (top-level), not flow_control.
    # INSTRUCTION-674 (674-R2) — the second tier is the active source's limits.
    _active_min, _active_max = active_source_flow_limits(config)
    fallback_min = float(config.get("flow_min_internal", _active_min))
    fallback_max = float(config.get("flow_max_internal", _active_max))
    fallback_step = 0.5

    min_temp = fallback_min
    max_temp = fallback_max
    step = fallback_step

    if entity_id and entity_is_lwt_setpoint:
        cached = _FLOW_ENTITY_ATTR_CACHE.get(entity_id)
        if cached is not None:
            min_temp, max_temp, step = cached
        else:
            full = fetch_ha_entity_full(entity_id, suppress_log=True)
            if full is not None:
                attrs = full.get("attributes", {}) or {}
                cand_min = attrs.get("min_temp")
                cand_max = attrs.get("max_temp")
                cand_step = attrs.get("target_temp_step")
                # Cache only if all three are present, numeric, and step > 0.
                if (
                    _is_finite_number(cand_min)
                    and _is_finite_number(cand_max)
                    and _is_positive_number(cand_step)
                ):
                    min_temp = float(cand_min)
                    max_temp = float(cand_max)
                    step = float(cand_step)
                    _FLOW_ENTITY_ATTR_CACHE[entity_id] = (min_temp, max_temp, step)
                # else: leave cache empty so next dispatch retries; use
                # fallbacks for THIS dispatch only.
    # else: entity_is_lwt_setpoint is False -- min_temp/max_temp/step retain
    # the config-derived fallback values above.

    # Per-vendor step override applies in BOTH branches: it lives outside the
    # entity-attr block so it overrides both the entity-advertised step
    # (LWT-setpoint path) and the 0.5 default (non-LWT path).
    # Daikin EDLA082 advertises 0.5 but only retains integers. The runtime
    # source is heat_source.flow_control.step_override from qsh.yaml, which
    # the config loader exposes as hp_flow_service[step_override] (the
    # flow_control dict is pass-through). config["flow_control"] is the
    # supported alternative for callers passing a YAML-shaped dict.
    override = flow_svc.get("step_override")
    if not _is_positive_number(override):
        flow_ctrl_cfg = config.get("flow_control", {}) or {}
        override = flow_ctrl_cfg.get("step_override")
    if _is_positive_number(override):
        step = float(override)

    # Clamp, then round to the nearest multiple of step.
    clamped = max(min_temp, min(max_temp, optimal_flow))
    if step <= 0:
        # Defensive — _is_positive_number already guards both code paths,
        # but make the divide unconditionally safe.
        step = 0.5
    rounded = round(clamped / step) * step
    rounded = round(rounded, 4)  # cleanup floating-point artefacts

    if rounded != optimal_flow:
        if entity_is_lwt_setpoint:
            logging.info(
                "HA service: clamped flow %.2f → %.2f (entity %s, range %.1f-%.1f, step %.2f)",
                optimal_flow, rounded, entity_id or "<none>", min_temp, max_temp, step,
            )
        else:
            logging.info(
                "HA service: clamped flow %.2f → %.2f (range %.1f-%.1f, config bounds, "
                "entity attrs not used for service '%s')",
                optimal_flow, rounded, min_temp, max_temp, service,
            )

    return rounded


def _apply_flow_octopus_api(optimal_flow, flow_min, flow_max) -> bool:
    """Clamp to user-configured flow_min/flow_max from HOUSE_CONFIG, then
    dispatch via Octopus GraphQL API (which has its own internal 30-70 °C
    protection). User config takes precedence — the API protection is a
    safety net, not the primary bound.

    INSTRUCTION-595 — returns True only when the Octopus API returned a
    transaction ID for the write; False when it returned none or the API is
    not available. The caller records the flow as sent only on True.
    """
    from . import octopus_hp_control as octopus_api

    # Enforce configured limits AND API hard limits at dispatch boundary.
    effective_min = max(OCTOPUS_FLOW_MIN, flow_min)
    effective_max = min(OCTOPUS_FLOW_MAX, flow_max)
    clamped = max(effective_min, min(effective_max, optimal_flow))
    if clamped != optimal_flow:
        logging.warning(
            "Octopus API: clamped flow %.1f → %.1f (config %.0f-%.0f, API 30-70)",
            optimal_flow, clamped, flow_min, flow_max,
        )

    if octopus_api.is_available():
        txid = octopus_api.set_flow_temperature(
            flow_temp=clamped, weather_comp=False, wc_min=flow_min, wc_max=flow_max
        )
        if txid is None:
            logging.error("Octopus API: flow temp update failed (no HA fallback)")
            return False
        return True
    logging.error("Octopus API: not available, cannot set flow temp")
    return False


# INSTRUCTION-595 — a flow write that the heat source did not confirm.
# INSTRUCTION-613 — the setpoint limits that a TRV climate entity
# advertises (min_temp, max_temp). Home Assistant refuses a
# climate.set_temperature outside them (HTTP 400), so the setpoint is held
# inside them before the write. A read that gives both as finite numbers with
# min_temp <= max_temp is cached for the entity; any other read is not
# cached, and the next write reads again (the INSTRUCTION-152 rule).
_TRV_LIMIT_CACHE: dict = {}



def _trv_entity_limits(entity_id):
    """(min_temp, max_temp) that one climate entity advertises, or None."""
    cached = _TRV_LIMIT_CACHE.get(entity_id)
    if cached is not None:
        return cached
    full = fetch_ha_entity_full(entity_id, suppress_log=True)
    if full is None:
        return None
    attrs = full.get("attributes", {}) or {}
    lo, hi = attrs.get("min_temp"), attrs.get("max_temp")
    if not (_is_finite_number(lo) and _is_finite_number(hi)) or lo > hi:
        return None
    _TRV_LIMIT_CACHE[entity_id] = (float(lo), float(hi))
    return _TRV_LIMIT_CACHE[entity_id]


def clamp_trv_setpoint(entity, temperature):
    """The setpoint held inside the limits of the climate entity, and the
    limits: (setpoint, (min_c, max_c)). ``entity`` is an entity id or a list
    of them; with a list the limits are the narrowest that every entity with
    limits accepts. (temperature, None) when the setpoint is not a finite
    number (no limit is then read), when no entity gives limits, or when the
    limits of the entities do not overlap."""
    if not _is_finite_number(temperature):
        return temperature, None
    ids = entity if isinstance(entity, (list, tuple)) else [entity]
    bounds = [b for b in (_trv_entity_limits(e) for e in ids if isinstance(e, str)) if b is not None]
    if not bounds:
        return temperature, None
    lo = max(b[0] for b in bounds)
    hi = min(b[1] for b in bounds)
    if lo > hi:
        return temperature, None
    return min(hi, max(lo, temperature)), (lo, hi)


FLOW_WRITE_UNCONFIRMED_EVENT = "HA.flow_write_unconfirmed"


def _register_flow_write_event() -> None:
    from ...events import EventKind, EventSpec, get_annunciator
    get_annunciator().register(EventSpec(
        name=FLOW_WRITE_UNCONFIRMED_EVENT,
        kind=EventKind.LATCHED,
        payload_fields=("commanded_c", "recorded_c", "method"),
        latch_key=(),
        default_level=logging.WARNING,
    ))


def _apply_flow_ha_service(config, optimal_flow):
    """Control flow temp via HA service call.

    Clamps to the climate entity's advertised min_temp/max_temp and rounds
    to its target_temp_step (or `flow_control.step_override` if set). The
    entity is the authoritative source for what the hardware will accept;
    HOUSE_CONFIG flow_min/flow_max are used only as fallback when the
    entity attributes cannot be read.
    """
    flow_svc = config.get("hp_flow_service", {})
    if not flow_svc:
        logging.error("ha_service control: no flow_service configured")
        return

    domain = flow_svc.get("domain", "")
    service = flow_svc.get("service", "")

    safe_flow = _clamp_and_round_flow(config, flow_svc, optimal_flow)

    # Build service data -- start with base_data if present
    data = dict(flow_svc.get("base_data", {}))

    # Standard climate.set_temperature pattern
    if service == "set_temperature":
        if flow_svc.get("entity_id"):
            data["entity_id"] = flow_svc["entity_id"]
        data["temperature"] = safe_flow
    # OpenTherm set_control_setpoint pattern
    elif service == "set_control_setpoint":
        if flow_svc.get("entity_id"):
            data["entity_id"] = flow_svc["entity_id"]
        data["temperature"] = safe_flow
    # Custom service (e.g. Octopus via HA -- includes base_data)
    else:
        if flow_svc.get("entity_id"):
            data["entity_id"] = flow_svc["entity_id"]
        if flow_svc.get("device_id"):
            data["device_id"] = flow_svc["device_id"]
        data["fixed_flow_temperature"] = safe_flow

    set_ha_service(domain, service, data)
    logging.info(f"HA service: {domain}.{service} flow={safe_flow:.1f}C")


def _apply_flow_mqtt(config, optimal_flow, optimal_mode):
    """Publish flow temp and mode to MQTT topics via HA. Returns the outcome
    of the mode publish (INSTRUCTION-656)."""
    flow_topic = config.get("mqtt_flow_topic", "qsh/heat_pump/flow_temp/set")
    mode_topic = config.get("mqtt_mode_topic", "qsh/heat_pump/mode/set")

    set_ha_service("mqtt", "publish", {"topic": flow_topic, "payload": str(optimal_flow), "retain": True})
    outcome = set_ha_service("mqtt", "publish", {"topic": mode_topic, "payload": optimal_mode, "retain": True})
    logging.info(f"MQTT: flow={optimal_flow:.1f}C mode={optimal_mode} ({flow_topic}, {mode_topic})")
    return outcome


def _apply_flow_entity(config, optimal_flow, optimal_mode):
    """Write flow temp and mode to HA entities for user automation."""
    flow_entity = config.get("entity_flow_target", "input_number.qsh_target_flow_temp")
    mode_entity = config.get("entity_mode_target", "input_text.qsh_target_mode")

    set_ha_service("input_number", "set_value", {"entity_id": flow_entity, "value": optimal_flow})
    outcome = set_ha_service("input_text", "set_value", {"entity_id": mode_entity, "value": optimal_mode})
    logging.debug(f"Entity output: flow={optimal_flow:.1f}C mode={optimal_mode}")
    # INSTRUCTION-656 — the outcome of the mode write.
    return outcome


# ========================================================================
# MODE CONTROL (per control method)
# ========================================================================


def _mode_write_not_delivered(outcome) -> bool:
    """INSTRUCTION-656 — True when the transport reports that a mode write
    did not reach Home Assistant: the breaker was open, the call failed, or
    there was no token. Any other value (sent, or no outcome) is not undone."""
    return outcome in (
        WriteOutcome.SUPPRESSED_BREAKER_OPEN,
        WriteOutcome.FAILED,
        WriteOutcome.NO_TOKEN,
    )


# INSTRUCTION-679 — a mode write that set_zone_mode did not send because the
# zone entity in Home Assistant already read the mode. LATCHED: entered on a
# skip, exited on the next mode write that is sent. A failed write leaves it.
MODE_WRITE_SKIPPED_EVENT = "HA.mode_write_skipped"


def _register_mode_write_skipped_event() -> None:
    from ...events import EventKind, EventSpec, get_annunciator
    get_annunciator().register(EventSpec(
        name=MODE_WRITE_SKIPPED_EVENT,
        kind=EventKind.LATCHED,
        payload_fields=("mode",),
        latch_key=(),
        default_level=logging.INFO,
    ))


def _apply_mode_octopus_api(optimal_mode, force=False):
    """Control HP mode via Octopus GraphQL API.

    Setpoint is handled internally by octopus_api.set_zone_mode() --
    it includes the stored zone setpoint on heat transitions automatically.

    INSTRUCTION-679 — with force, set_zone_mode does not read the zone
    entity before the write (skip_if_current=False). apply_hardware_control
    sets force while the mode readback fault is latched: the power draw and
    the decision disagree, so the zone entity is not taken as proof of the
    mode.
    """
    from . import octopus_hp_control as octopus_api
    from ...events import get_annunciator

    _register_mode_write_skipped_event()
    result = octopus_api.set_zone_mode(optimal_mode, skip_if_current=not force)
    if result == "skipped":
        logging.debug(f"HP already in '{optimal_mode}' mode - no API call needed")
        get_annunciator().entered(MODE_WRITE_SKIPPED_EVENT, mode=optimal_mode)
    elif result:
        logging.info(f"HP mode -> '{optimal_mode}'")
        get_annunciator().exited(MODE_WRITE_SKIPPED_EVENT, level=logging.INFO)
    else:
        logging.warning(f"HP mode change to '{optimal_mode}' failed")
    # INSTRUCTION-656 — True when the heat pump is in the mode (sent, or
    # already in it), False when the call failed.
    return bool(result)


def _apply_mode_ha_service(config, optimal_mode):
    """Control heat source mode via HA service call."""
    hvac_svc = config.get("hp_hvac_service", {})
    if not hvac_svc:
        logging.error("ha_service control: no hvac_service configured")
        return None

    domain = hvac_svc.get("domain", "climate")
    service = hvac_svc.get("service", "set_hvac_mode")

    data = {}
    if hvac_svc.get("entity_id"):
        data["entity_id"] = hvac_svc["entity_id"]
    if hvac_svc.get("device_id"):
        data["device_id"] = hvac_svc["device_id"]
    data["hvac_mode"] = optimal_mode

    outcome = set_ha_service(domain, service, data)
    logging.info(f"HA service: {domain}.{service} mode={optimal_mode}")
    # INSTRUCTION-656 — the outcome of the mode write.
    return outcome


# ========================================================================
# PUBLIC API
# ========================================================================


def compute_mode_readback(
    prev_mismatch_count: int,
    optimal_mode: Optional[str],
    prev_mode: Optional[str],
    hp_power_kw: Optional[float],
    optimal_flow: float,
    return_temp: Optional[float],
    has_live_return_temp: bool,
    should_update_mode: bool,
    off_power_threshold_kw: Optional[float] = None,
) -> tuple[Optional[str], int]:
    """Driver-agnostic mode readback. Returns (applied_mode, new_mismatch_count).

    Derives observed_mode from HP power draw (>= off_power_threshold_kw =>
    "heat", else "off"). The threshold is the active source's resolved value
    (INSTRUCTION-646A); None takes DEFAULT_OFF_POWER_THRESHOLD_KW. It
    counts consecutive cycles where observed_mode != optimal_mode, applies the
    demand-satisfied suppression (the count resets when the HP is legitimately
    idle because commanded flow <= return + margin), and returns
    (applied_mode, new_mismatch_count). It emits nothing at INFO or above: the
    readback fault, its monitoring time and its annunciation belong to
    HardwareController (INSTRUCTION-563).

    The mismatch counter is independent of should_update_mode — the count is
    intent-vs-reality, not debouncer state (INSTRUCTION-116 D1). should_update_mode
    selects only the fallback applied mode and the text of the DEBUG diagnostic.

    This is the single shared readback computation for every driver: the HA driver
    (apply_hardware_control below) and the MQTT injection slot
    (qsh/pipeline/__init__.py) both call it, so the readback math cannot drift
    between drivers (INSTRUCTION-339A). It is pure — no I/O beyond logging, and it
    references no apply_hardware_control local beyond its own parameters.

    Args mirror the readback inputs only; the dispatch/shadow-mode wrapper is the
    caller's responsibility (HA gates dispatch at the top of apply_hardware_control;
    the MQTT injection is readback-only and never dispatches).

    Returns:
        (applied_mode, new_mismatch_count)
          applied_mode -- observed_mode when readback is available; otherwise the
            pre-readback fallback (optimal_mode if should_update_mode else prev_mode).
          new_mismatch_count -- consecutive-cycle mismatch count after this cycle.
            Increments on observed_mode != optimal_mode, resets to zero when they
            match or when demand-satisfied suppression fires, and passes through
            unchanged when readback is unavailable (hp_power_kw is None or
            optimal_mode is None).
    """
    applied_mode = optimal_mode if should_update_mode else prev_mode
    new_mismatch_count = prev_mismatch_count
    if hp_power_kw is not None and optimal_mode is not None:
        threshold = (
            DEFAULT_OFF_POWER_THRESHOLD_KW
            if off_power_threshold_kw is None
            else off_power_threshold_kw
        )
        observed_mode = "heat" if hp_power_kw >= threshold else "off"
        if observed_mode != optimal_mode:
            flow_below_return = (
                has_live_return_temp
                and return_temp is not None
                and optimal_flow <= return_temp + FLOW_BELOW_RETURN_MARGIN_C
            )
            if optimal_mode == "heat" and flow_below_return:
                # QSH commanded flow at/below return — HP idle is demand-satisfied,
                # not an unresponsive HP. Do not escalate; reset the counter.
                new_mismatch_count = 0
                logging.debug(
                    "Readback: commanded heat but HP idle with flow %.1f°C <= return "
                    "%.1f°C (+%.1f margin) — demand-satisfied wind-down, suppressed",
                    optimal_flow, return_temp, FLOW_BELOW_RETURN_MARGIN_C,
                )
            else:
                new_mismatch_count = prev_mismatch_count + 1
                if should_update_mode:
                    logging.debug(
                        "Mode readback mismatch (%d consecutive): commanded %s but HP power=%.2fkW (observed %s)",
                        new_mismatch_count, optimal_mode, hp_power_kw, observed_mode,
                    )
                else:
                    logging.debug(
                        "Mode readback (%d consecutive): optimal=%s but HP power=%.2fkW (observed %s) — "
                        "will trigger re-command next cycle",
                        new_mismatch_count, optimal_mode, hp_power_kw, observed_mode,
                    )
        else:
            new_mismatch_count = 0
        applied_mode = observed_mode

    return applied_mode, new_mismatch_count


def off_hold_applies(optimal_mode, prev_mode, last_sent_mode) -> bool:
    """INSTRUCTION-584 — True when the flow sent this cycle is the off-hold flow.

    QSH sends the off-hold flow (the minimum flow temperature that the user
    set) when its mode decision is off, so that a heat source that starts by
    itself (for example a Daikin frost-protection run) heats to that minimum
    and not to the last weather-curve value. One case is excluded: the last
    mode QSH sent is heat and the heat source ran in heat on the last cycle.
    The off decision then waits for the mode debounce, and a low setpoint
    would stop the compressor before the mode write does. In that case the
    caller keeps the hold when the hold is already the flow last sent. On the
    methods that send the mode with every flow write, the caller makes no
    flow write that would send another mode before the mode debounce allows
    it (apply_hardware_control).

    Args:
        optimal_mode: this cycle's mode decision ("heat" / "off").
        prev_mode: the mode observed on the last cycle (from power draw).
        last_sent_mode: the last mode the debouncer let through, read after
            this cycle's should_update_mode call (None before the first send).
    """
    if optimal_mode != "off":
        return False
    return not (last_sent_mode == "heat" and prev_mode == "heat")


def trv_setpoint_route(room, config):
    """INSTRUCTION-608C — what apply_hardware_control sends as the TRV
    setpoint of ``room``. The one test of the TRV-setpoint branch:
    apply_hardware_control and valve_dispatch.ha_bypass_path both call it.

    "type2": a direct Type 2 room whose valve check passes gets
    TYPE2_TRV_SETPOINT_C, with no offset, so the TRV follows the degrees
    QSH writes (INSTRUCTION-599); apply_hardware_control holds it inside the
    limits that the TRV advertises (INSTRUCTION-669A), as it holds the
    target. "target": an indirect room, or a direct room whose
    generic valve entity reads None, gets its target, offset-compensated.
    None: a persistent zone (the user sets its TRV), a room with no
    "<room>_temp_set_hum" entity, a room of mode "none", or a direct room
    that QSH writes through its valve entity.

    The config reads, their order and the two HA reads are those of the
    branch before INSTRUCTION-608C, so each patch point stays where it was.
    """
    from . import valve_dispatch as _vd
    from qsh.valve_control import VALVE_HARDWARE_DIRECT_TYPE2

    if room in set(config.get("persistent_zones", [])):
        return None  # Don't override user-set TRV setpoints
    config_mode = config["room_control_mode"].get(room, "indirect")
    if room + "_temp_set_hum" not in config["entities"]:
        return None
    if (
        config_mode == "direct"
        and config.get("room_valve_hardware", {}).get(room) == VALVE_HARDWARE_DIRECT_TYPE2
        and _vd.check_direct_valve_available(room, config)[0]
    ):
        return "type2"
    if config_mode == "indirect" or (
        config_mode == "direct"
        and fetch_ha_entity(f"number.qsh_{room}_valve_target", default=None, suppress_log=True) is None
    ):
        return "target"
    return None


def apply_hardware_control(
    config,
    optimal_mode,
    optimal_flow,
    room_targets,
    prev_mode,
    prev_flow,
    current_time,
    debouncer,
    flow_min,
    flow_max,
    urgent,
    action_counter,
    dfan_control,
    trv_offset_tracker=None,
    hp_power_kw=None,
    prev_mismatch_count=0,
    return_temp=None,
    has_live_return_temp=False,
    off_hold_flow=None,
    off_power_threshold_kw=None,
    readback_fault_active=False,
):
    """
    Apply hardware control to heat source and TRVs.

    Routes control commands based on config['control_method']:
      octopus_api  -- Octopus GraphQL
      ha_service   -- HA service calls
      mqtt         -- MQTT publish
      entity       -- HA entity output (user automation)
      trvs_only    -- TRV control only, no heat source control

    Returns:
        (applied_mode, new_mismatch_count)
          applied_mode -- the mode actually applied to the HP. If debounce
            prevented a mode change, this is prev_mode (what the HP is still
            doing). If a readback is available, this is the observed mode
            derived from hp_power_kw.
          new_mismatch_count -- the consecutive-cycle readback mismatch count
            after this cycle. Increments when observed_mode != optimal_mode
            regardless of should_update_mode (alarm semantics are about
            intent-vs-reality, not debouncer state). Resets to zero when they
            match. Unchanged when readback unavailable (hp_power_kw is None)
            or optimal_mode is None.
    """
    if not dfan_control:
        logging.debug("SHADOW MODE: No hardware control")
        return prev_mode, prev_mismatch_count

    # INSTRUCTION-656 — after QSH has sent heat, the write gate compares the
    # decision with that heat, not with the mode observed from power. A heat
    # source that stops its compressor by itself while it stays in heat
    # (thermo-off) draws less than its off-power threshold and reads off;
    # compared with that, a heat decision was sent again at each expiry of
    # the mode debounce. In every other state the observed mode is the
    # reference, as before: no mode recorded as sent (the first cycle, after
    # a shadow cycle, after the failsafe), an off sent (a run against the off
    # is sent off again after the mode debounce, INSTRUCTION-584 D-3), and
    # while the readback fault is latched (HardwareController,
    # INSTRUCTION-563). A debouncer double with no mode_sent reads as no mode
    # recorded as sent.
    if getattr(debouncer, "mode_sent", None) == "heat" and not readback_fault_active:
        gate_mode = "heat"
    else:
        gate_mode = prev_mode
    should_update_mode = debouncer.should_update_mode(optimal_mode, gate_mode, current_time, urgent=urgent)

    # The mode actually applied to the HP (observed readback or pre-readback
    # fallback) is computed by compute_mode_readback at the tail of this function.

    # INSTRUCTION-584 — the flow sent while QSH holds the heat source off is
    # the off-hold flow, and a flow leaves with each mode write (paired). An
    # off command always carries the hold (force), so a lost hold write is
    # sent again with the next off. The case that off_hold_applies excludes
    # does not apply once the hold is the flow last sent. optimal_flow is
    # unchanged: the readback below still reads it.
    # The mqtt and entity methods send the mode with every flow write. While
    # the mode debounce runs, no flow write is made on them that would send a
    # mode other than the last mode sent: an off decision after a heat command
    # (the heat source runs or is still idle), and a heat decision after an off
    # while the heat source is not running in heat. A heat decision with the
    # heat source running in heat, and a cycle without a hold, do not wait.
    # The debouncer is not called in the waiting cases: a call that returns
    # True records a flow as sent. After the mode call above, last_mode is
    # "off" with a heat decision and a heat source not in heat only while the
    # debounce still runs.
    flow_carries_mode = config.get("control_method") in ("mqtt", "entity")
    hold_applies = off_hold_flow is not None and (
        off_hold_applies(optimal_mode, prev_mode, debouncer.last_mode)
        or (optimal_mode == "off" and debouncer.last_flow == off_hold_flow)
    )
    # The debouncer state of the wait is read only when a hold exists, so a
    # cycle without a hold reads what it read before INSTRUCTION-584.
    mode_debounce_runs = (
        off_hold_flow is not None
        and current_time - debouncer.last_mode_change < debouncer.mode_debounce_time
    )
    off_waits_for_mode_debounce = (
        flow_carries_mode and optimal_mode == "off"
        and mode_debounce_runs and debouncer.last_mode == "heat"
    )
    heat_waits_for_mode_debounce = (
        flow_carries_mode and off_hold_flow is not None and optimal_mode == "heat"
        and prev_mode != "heat" and debouncer.last_mode == "off"
    )
    dispatch_flow = off_hold_flow if hold_applies else optimal_flow
    if off_waits_for_mode_debounce or heat_waits_for_mode_debounce:
        should_update_flow = False
    else:
        should_update_flow = debouncer.should_update_flow(
            dispatch_flow, prev_flow, current_time, urgent=urgent,
            paired=should_update_mode, force=hold_applies and should_update_mode,
        )
    should_update_trvs = debouncer.should_update_trvs(room_targets, current_time, urgent=urgent)

    # ====================================================================
    # TRV SETPOINTS (universal -- works with any heat source)
    # ====================================================================
    if should_update_trvs:
        rooms_set = []
        from qsh.valve_control import TYPE2_TRV_SETPOINT_C
        for room in config["rooms"]:
            # INSTRUCTION-608C — the branch test is trv_setpoint_route, which
            # ha_bypass_path also calls, so the bypass and the TRV setpoints
            # read the same decision.
            route = trv_setpoint_route(room, config)
            if route is None:
                continue

            entity_key = room + "_temp_set_hum"
            type2_degrees = route == "type2"

            if type2_degrees:
                temperature = TYPE2_TRV_SETPOINT_C
                offset = 0.0
            else:
                # Apply TRV sensor offset compensation
                # room_targets[room] is the REAL desired temperature
                # Compensated setpoint accounts for TRV reading hot
                real_target = room_targets[room]
                if trv_offset_tracker is not None:
                    temperature = trv_offset_tracker.get_compensated_setpoint(room, real_target)
                else:
                    temperature = real_target
                offset = trv_offset_tracker.get_offset(room) if trv_offset_tracker else 0.0
            # INSTRUCTION-613, INSTRUCTION-669A — inside the limits the TRV
            # advertises, on the comfort route and on the Type 2 route.
            requested = temperature
            temperature, limits = clamp_trv_setpoint(config["entities"][entity_key], temperature)
            from ...events import get_annunciator
            _register_trv_clamp_event()
            if limits is not None and temperature != requested:
                get_annunciator().entered(
                    TRV_SETPOINT_CLAMPED_EVENT, room=room, requested_c=round(requested, 1),
                    sent_c=round(temperature, 1), min_c=limits[0], max_c=limits[1],
                )
            else:
                get_annunciator().exited(TRV_SETPOINT_CLAMPED_EVENT, room=room, level=logging.INFO)

            data = {"entity_id": config["entities"][entity_key], "temperature": temperature}
            outcome = set_ha_service("climate", "set_temperature", data)
            # INSTRUCTION-575C — the write record HardwareController's
            # TRV setpoint readback check compares against. Only a
            # write Home Assistant accepted is recorded: a rejected or
            # breaker-suppressed write is not a device fault.
            if outcome is WriteOutcome.SENT:
                debouncer.last_trv_written[room] = temperature

            if type2_degrees:
                rooms_set.append(f"{room}:{temperature:.1f}(type2)")
            elif abs(offset) > 0.3:
                rooms_set.append(f"{room}:{temperature:.1f}(+{offset:.1f})")
            else:
                rooms_set.append(f"{room}:{temperature:.1f}")

        if rooms_set:
            logging.debug(
                f"TRV setpoints: {', '.join(rooms_set[:5])}"
                + (f" +{len(rooms_set) - 5} more" if len(rooms_set) > 5 else "")
            )

    # ====================================================================
    # HEAT SOURCE CONTROL (method-specific routing)
    # ====================================================================
    control_method = config.get("control_method", "trvs_only")

    if control_method == "octopus_api":
        if should_update_flow:
            flow_sent = _apply_flow_octopus_api(dispatch_flow, flow_min, flow_max)
            _register_flow_write_event()
            from ...events import get_annunciator
            if not flow_sent:
                debouncer.flow_send_unconfirmed()
                get_annunciator().entered(
                    FLOW_WRITE_UNCONFIRMED_EVENT,
                    commanded_c=round(dispatch_flow, 1),
                    recorded_c=(None if debouncer.last_flow is None
                                else round(debouncer.last_flow, 1)),
                    method="octopus_api",
                )
            else:
                get_annunciator().exited(FLOW_WRITE_UNCONFIRMED_EVENT, level=logging.INFO)
        # INSTRUCTION-679 — while the readback fault is latched, the zone
        # entity is not read before the write. On the night of 11 to 12
        # December 2026 it read heat while the heat pump was off, and each
        # resend of INSTRUCTION-656 was skipped for 12 h 42 min.
        if should_update_mode and not _apply_mode_octopus_api(
            optimal_mode, force=readback_fault_active,
        ):
            debouncer.mode_send_unconfirmed()

    elif control_method == "ha_service":
        if should_update_flow:
            _apply_flow_ha_service(config, dispatch_flow)
        if should_update_mode and _mode_write_not_delivered(_apply_mode_ha_service(config, optimal_mode)):
            debouncer.mode_send_unconfirmed()

    elif control_method == "mqtt":
        # MQTT publishes flow + mode together (cheap, retained)
        if should_update_flow or should_update_mode:
            outcome = _apply_flow_mqtt(config, dispatch_flow, optimal_mode)
            if should_update_mode and _mode_write_not_delivered(outcome):
                debouncer.mode_send_unconfirmed()

    elif control_method == "entity":
        # Entity output always writes (let user automation handle debouncing)
        if should_update_flow or should_update_mode:
            outcome = _apply_flow_entity(config, dispatch_flow, optimal_mode)
            if should_update_mode and _mode_write_not_delivered(outcome):
                debouncer.mode_send_unconfirmed()

    elif control_method == "trvs_only":
        logging.debug("TRVs-only mode: no heat source control")

    else:
        logging.error(f"Unknown control_method: {control_method}")

    if not should_update_mode and not should_update_flow and not should_update_trvs:
        logging.debug("Hardware update skipped (debounced)")

    # Readback: derive applied_mode from HP power draw, not from command.
    # Mismatch counter is degated from should_update_mode (see INSTRUCTION-116 D1):
    # a 600s debouncer window would otherwise make the alarm unreachable during
    # a real outage. The readback here returns the applied mode and the mismatch
    # count only; HardwareController owns the monitoring time and the readback
    # fault (INSTRUCTION-563).

    # Readback computation is the driver-agnostic shared helper (the same one
    # the MQTT injection calls), so HA and MQTT cannot drift. INSTRUCTION-339A.
    applied_mode, new_mismatch_count = compute_mode_readback(
        prev_mismatch_count=prev_mismatch_count,
        optimal_mode=optimal_mode,
        prev_mode=prev_mode,
        hp_power_kw=hp_power_kw,
        optimal_flow=optimal_flow,
        return_temp=return_temp,
        has_live_return_temp=has_live_return_temp,
        should_update_mode=should_update_mode,
        off_power_threshold_kw=off_power_threshold_kw,
    )
    # INSTRUCTION-598 — while the HA breaker is open the power reading is not
    # a measurement (an HA read that fails leaves its default) and, with an HA
    # control method, no command reaches the heat source. A mismatch is not
    # evidence of an unresponsive heat source: the count does not advance.
    # The applied mode is not changed, so a mode write the breaker blocked is
    # sent again.
    if not ha_api_available():
        new_mismatch_count = prev_mismatch_count
    return applied_mode, new_mismatch_count


def apply_source_command(config, commands, dfan_control=True, write_flow=True):
    """Dispatch per-source on/off commands (228A).

    For each source in `commands`, look up its `control_method` from
    `config['heat_sources'][]` by name. Route to the existing per-method
    apply functions (_apply_mode_octopus_api, _apply_mode_ha_service,
    _apply_flow_mqtt, _apply_mode_entity) on a per-source basis, passing
    each that source's config slice (the heat_source dict) as the dispatch
    context.

    Sources whose `control_method` is `trvs_only` are silently skipped —
    there is no heat-source actuator to command, only TRVs.

    Sources whose name appears in `commands` but is absent from
    `config['heat_sources']` are logged as a warning and skipped.

    Shadow mode (`dfan_control=False`) suppresses every dispatch and logs
    SHADOW MODE for each suppressed source.

    Args:
        config: HOUSE_CONFIG dict
        commands: {source_name: 'heat'|'off'}
        dfan_control: If False (shadow mode), logs but doesn't act.
        write_flow: If False, a source of control method ``mqtt`` gets its
            mode only, with no flow (INSTRUCTION-669E: the dormancy release,
            owner ruling 669-R7). The other methods write a mode only.

    Returns:
        {source_name: applied_mode} for telemetry/state tracking.
    """
    applied: dict = {}
    sources_by_name = {s.get("name", ""): s for s in config.get("heat_sources", [])}

    for source_name, mode in commands.items():
        if source_name not in sources_by_name:
            logging.warning(
                "apply_source_command: unknown source '%s' — skipping", source_name,
            )
            continue
        src_cfg = sources_by_name[source_name]
        control_method = src_cfg.get("control_method", "trvs_only")

        if not dfan_control:
            logging.debug(
                "SHADOW MODE: suppressed source command %s -> %s (method=%s)",
                source_name, mode, control_method,
            )
            continue

        if control_method == "octopus_api":
            _apply_mode_octopus_api(mode)
        elif control_method == "ha_service":
            # ha_service: read hvac_service slice from this source's config.
            # The per-source slice may carry its own hp_hvac_service shape
            # (preferred) or fall back to top-level config for back-compat.
            slice_cfg = dict(config)
            if "hp_hvac_service" in src_cfg:
                slice_cfg["hp_hvac_service"] = src_cfg["hp_hvac_service"]
            _apply_mode_ha_service(slice_cfg, mode)
        elif control_method == "mqtt":
            # MQTT mode dispatch through the existing flow_mqtt path with a
            # safe flow default. Per-source MQTT topic templating belongs to
            # the MQTT driver (see qsh/drivers/mqtt/driver.write_outputs).
            safe_flow = (
                src_cfg.get("mqtt_safe_flow", config.get("mqtt_safe_flow", 35.0))
                if mode == "heat"
                else src_cfg.get("flow_min", config.get("flow_min", 25.0))
            )
            slice_cfg = dict(config)
            if "mqtt_flow_topic" in src_cfg:
                slice_cfg["mqtt_flow_topic"] = src_cfg["mqtt_flow_topic"]
            if "mqtt_mode_topic" in src_cfg:
                slice_cfg["mqtt_mode_topic"] = src_cfg["mqtt_mode_topic"]
            if write_flow:
                _apply_flow_mqtt(slice_cfg, safe_flow, mode)
            else:
                # INSTRUCTION-669E — the mode publish of _apply_flow_mqtt alone.
                mode_topic = slice_cfg.get("mqtt_mode_topic", "qsh/heat_pump/mode/set")
                set_ha_service("mqtt", "publish", {"topic": mode_topic, "payload": mode, "retain": True})
        elif control_method == "entity":
            mode_entity = src_cfg.get(
                "entity_mode_target",
                config.get("entity_mode_target", "input_text.qsh_target_mode"),
            )
            set_ha_service(
                "input_text", "set_value",
                {"entity_id": mode_entity, "value": mode},
            )
            logging.info("Entity output (%s): mode=%s", source_name, mode)
        elif control_method == "trvs_only":
            logging.debug(
                "trvs_only source '%s': no heat source actuator to command",
                source_name,
            )
        else:
            logging.error(
                "apply_source_command: unknown control_method '%s' for source '%s'",
                control_method, source_name,
            )
            continue

        applied[source_name] = mode

    return applied


def set_auxiliary_output(config, entity: str, state: bool) -> bool:
    """Dispatch switch.turn_on / turn_off (or input_boolean.turn_on / turn_off)
    for an auxiliary boolean output entity.

    Returns True on successful dispatch, False on failure. Caller must surface
    failures to OutputBlock.auxiliary_dispatch_failures so the controller can
    revert state on the next cycle (per INSTRUCTION-131B Task 1).
    """
    domain = entity.split(".", 1)[0]
    service = "turn_on" if state else "turn_off"
    if domain not in ("switch", "input_boolean"):
        logging.warning(
            "set_auxiliary_output: unsupported domain '%s' for %s", domain, entity
        )
        return False
    try:
        set_ha_service(domain, service, {"entity_id": entity})
        return True
    except Exception as e:
        logging.warning("set_auxiliary_output: dispatch failed for %s: %s", entity, e)
        return False


def _release_source_mode(config) -> bool:
    """INSTRUCTION-669E — the mode write of apply_hardware_control alone, with
    the mode 'heat' and no flow, by ``config["control_method"]`` (an effective
    dispatch config). Returns True when a write was made. The outcome of each
    write is not read: the release has no debouncer to mark.
    """
    control_method = config.get("control_method", "trvs_only")
    if control_method == "octopus_api":
        _apply_mode_octopus_api("heat")
    elif control_method == "ha_service":
        _apply_mode_ha_service(config, "heat")
    elif control_method == "mqtt":
        # The mode publish of _apply_flow_mqtt.
        mode_topic = config.get("mqtt_mode_topic", "qsh/heat_pump/mode/set")
        set_ha_service("mqtt", "publish", {"topic": mode_topic, "payload": "heat", "retain": True})
    elif control_method == "entity":
        # The mode write of _apply_flow_entity.
        mode_entity = config.get("entity_mode_target", "input_text.qsh_target_mode")
        set_ha_service("input_text", "set_value", {"entity_id": mode_entity, "value": "heat"})
    else:
        return False
    return True


def release_supervisory_surface(config, surface, record=None) -> bool:
    """Hand one supervisory surface back to native control on apoptosis dormancy
    (INSTRUCTION-322A).

    The hand-back is "stop overriding", not a new control action — the manufacturer
    / native controller resumes ownership. Best-effort and defensive: never raises;
    a surface with no actuatable hand-back is a logged no-op. Returns True when a
    native hand-back dispatch was attempted, False otherwise.

    Shadow-mode gating is the CALLER's responsibility — write_outputs only calls
    this when control_enabled is True. The 225A manual-TRV carve-out is NOT used.
    """
    try:
        if surface in ("hp_mode", "shoulder_command"):
            # Release heat-source mode (INSTRUCTION-669E): native 'heat' to the
            # active source on the mode path that drives it every cycle (the
            # effective dispatch config of HardwareController; owner ruling
            # 669-R9), so the manufacturer controller (incl. native antifrost)
            # resumes ownership; then the per-source commands, 'heat' to the
            # active source and 'off' to every other source (669-R6). No flow
            # is written (669-R7). The rules are shared with the MQTT driver.
            from ..source_routing import (
                effective_dispatch_config,
                release_active_source,
                release_source_commands,
                resolve_source_routing,
            )

            routing = resolve_source_routing(config, release_active_source(config))
            acted = _release_source_mode(effective_dispatch_config(config, routing))
            commands = release_source_commands(config)
            if commands:
                apply_source_command(config, commands, dfan_control=True, write_flow=False)
                acted = True
            return acted
        if surface == "hp_flow_setpoint":
            # Nothing to actively write — native weather compensation resumes once
            # QSH ceases flow writes. The override simply stops.
            return False
        if surface in ("trv_position", "type2_external_temp"):
            # Reset every direct-control valve (Type1/Type2) to native thermostat
            # operation; this also drops any Type-2 external-temperature push.
            from .valve_dispatch import reset_all_direct_valves_to_normal

            count = reset_all_direct_valves_to_normal(config)
            return count > 0
        if surface == "auxiliary_output":
            # Release every configured aux actuator to its native (off) state.
            aux_cfg = config.get("auxiliary_outputs", {}) or {}
            dispatched = False
            for _room, room_aux in aux_cfg.items():
                if not isinstance(room_aux, dict) or not room_aux.get("enabled"):
                    continue
                entity = room_aux.get("ha_entity")
                if entity and set_auxiliary_output(config, entity, False):
                    dispatched = True
            return dispatched
        logging.warning(
            "release_supervisory_surface: unknown surface '%s' — skipped", surface
        )
        return False
    except Exception as e:
        logging.warning(
            "release_supervisory_surface: %s hand-back failed: %s", surface, e
        )
        return False


def get_current_heat_source_mode(config):
    """
    Read current heat source mode at startup.

    Returns the current operating mode if readable, None otherwise.
    Used by main.py to initialise prev_mode correctly.
    """
    control_method = config.get("control_method", "trvs_only")

    if control_method == "octopus_api":
        from . import octopus_hp_control as octopus_api

        return octopus_api.get_current_hp_mode()

    elif control_method == "ha_service":
        hvac_svc = config.get("hp_hvac_service", {})
        entity_id = hvac_svc.get("entity_id")
        if entity_id:
            state = fetch_ha_entity(entity_id, default=None)
            if state in ("heat", "off", "cool", "auto"):
                return state
        return None

    elif control_method == "entity":
        mode_entity = config.get("entity_mode_target", "input_text.qsh_target_mode")
        state = fetch_ha_entity(mode_entity, default=None)
        if state in ("heat", "off"):
            return state
        return None

    # MQTT and trvs_only -- can't read current mode
    return None


def apply_failsafe(config, safe_flow=40.0, safe_mode="heat"):
    """
    Apply safe defaults when the main control loop crashes.

    Routes through the correct control method. If even this fails,
    logs the error but doesn't raise (we're already in error handling).
    """
    control_method = config.get("control_method", "trvs_only")
    logging.warning(f"FAILSAFE: Setting flow={safe_flow}C mode={safe_mode} via {control_method}")

    try:
        if control_method == "octopus_api":
            from . import octopus_hp_control as octopus_api

            if octopus_api.is_available():
                octopus_api.set_flow_temperature(safe_flow)
                # INSTRUCTION-679 — the failsafe states the safe mode; it does
                # not trust the zone entity, which can be stale (11 December
                # 2026). Owner ruling of 12 December 2026.
                octopus_api.set_zone_mode(safe_mode, skip_if_current=False)
            else:
                logging.error("FAILSAFE: Octopus API not available")

        elif control_method == "ha_service":
            _apply_flow_ha_service(config, safe_flow)
            _apply_mode_ha_service(config, safe_mode)

        elif control_method == "mqtt":
            _apply_flow_mqtt(config, safe_flow, safe_mode)

        elif control_method == "entity":
            _apply_flow_entity(config, safe_flow, safe_mode)

        elif control_method == "trvs_only":
            logging.warning("FAILSAFE: No heat source control available (TRVs-only)")

        else:
            logging.error(f"FAILSAFE: Unknown control method '{control_method}'")

    except Exception as e:
        logging.error(f"FAILSAFE: Failed to apply safe defaults: {e}")

    # ── INSTRUCTION-346: per-source all-off backstop (dual-fire parity) ──────
    # The top-level dispatch above commands the active actuator to safe state.
    # On a multi-source install every NON-active source must additionally be
    # driven off, or HA relies solely on the edge-gated per-source command loop
    # (apply_source_command on source_changed) to retire a de-selected source —
    # no backstop against a stale-retained 'heat' (the INSTRUCTION-328 dual-fire
    # mechanism) at the one event designed to force safe state. Mirrors the MQTT
    # failsafe (qsh/drivers/mqtt/driver.py:1768-1781). Dispatched AFTER the
    # top-level block so an 'off' lands last and wins if the top-level actuator
    # coincides with a non-active source. 'heat' is NEVER sent to a non-active
    # source. Own try/except: a backstop failure must not abort failsafe.
    #
    # dfan_control=True is deliberate: failsafe runs whenever driver.is_realtime
    # (main.py:854) — INCLUDING shadow mode — and the top-level block above
    # writes unconditionally. Passing the shadow flag here would suppress only
    # the offs while the active source's write proceeds, re-opening dual-fire on
    # a shadow-mode crash. Unconditional dispatch is the safe parity.
    heat_sources = config.get("heat_sources", []) or []
    if heat_sources:
        try:
            active_name = config.get("active_source_name")
            by_name = {s.get("name", ""): s for s in heat_sources}
            active_src = by_name.get(active_name) or heat_sources[0]
            active_resolved = active_src.get("name") if active_src else None
            off_commands = {}
            for s in heat_sources:
                name = s.get("name", "")
                if name and name != active_resolved:
                    off_commands[name] = "off"
            if off_commands:
                logging.warning(
                    "FAILSAFE: driving %d non-active source(s) off: %s",
                    len(off_commands), sorted(off_commands),
                )
                apply_source_command(config, off_commands, dfan_control=True)
        except Exception as e:  # noqa: BLE001 — failsafe must never raise
            logging.error(
                "FAILSAFE: per-source all-off backstop failed: %s", e,
            )
