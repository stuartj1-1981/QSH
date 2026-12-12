"""HA sensor fetching — all Home Assistant entity reads for sensor data.

Moved from sensors.py to isolate HA dependencies.
Pure data containers (SensorData, TrvOffsetTracker) remain in sensors.py.
"""

import logging
import math
from typing import Any, Dict, Optional, Set, Tuple

from . import octopus_hp_control
from .integration import TransportHold, fetch_ha_entity, fetch_ha_entity_full
from ...utils import safe_float
from ...signal_bus import normalise_battery_power_kw
from ...sensors import SensorData, sensor_health
from ..resolve import deep_get, resolve_value
from ..hot_water_payloads import (
    classify_hot_water_payload,
    resolve_hot_water_active,
    HW_STALE_HOLD_DEFAULT_S,
)
from ...hw_enable import resolve_hw_entity_ids
from ...events import EventKind, EventSpec, get_annunciator
from ...heat_source_limits import active_source_flow_limits, water_temp_in_band
from ...valve_control import AVG_OPEN_FRAC_NO_SIGNAL, hydraulic_open_fraction
from ... import clock


# =========================================================================
# EVENT ANNUNCIATOR REGISTRATION (INSTRUCTION-221C)
# =========================================================================
# Per-call registration. The annunciator singleton can be reset between
# tests; capturing it once at module-import time would leave dangling
# refs. `register()` is idempotent for identical specs so the per-call
# cost is a small dict lookup.
def _register_events() -> None:
    ann = get_annunciator()
    ann.register(EventSpec(
        name="HA.sensor_stale_lastvalid",
        kind=EventKind.LATCHED,
        payload_fields=("key", "entity", "temp"),
        latch_key=("key",),
        default_level=logging.INFO,
    ))
    # INSTRUCTION-506 T2 — per-emitter valve stale-fallback latch. `perc` is
    # diagnostic payload only (excluded from latch_key), same reasoning as
    # HA.hot_water_stale_lastvalid's age_s (:79-81 above): a drifting
    # percentage must not re-fire the latch.
    ann.register(EventSpec(
        name="HA.valve_stale_lastvalid",
        kind=EventKind.LATCHED,
        payload_fields=("room", "stem", "entity", "perc"),
        latch_key=("room", "stem"),
        default_level=logging.INFO,
    ))
    ann.register(EventSpec(
        name="HA.sensor_stale_no_history",
        kind=EventKind.LATCHED,
        payload_fields=("key", "entity", "fallback"),
        latch_key=("key",),
        default_level=logging.WARNING,
    ))
    ann.register(EventSpec(
        name="HA.sensor_no_entity_configured",
        kind=EventKind.LATCHED,
        payload_fields=("sensor_key",),
        latch_key=("sensor_key",),
        default_level=logging.WARNING,
    ))
    ann.register(EventSpec(
        name="HA.trv_all_stale",
        kind=EventKind.LATCHED,
        payload_fields=("room", "avg_temp"),
        latch_key=("room",),
        default_level=logging.WARNING,
    ))
    ann.register(EventSpec(
        name="HA.outdoor_stale_lastvalid",
        kind=EventKind.LATCHED,
        payload_fields=("temp",),
        default_level=logging.INFO,
    ))
    # INSTRUCTION-629A — the outdoor entity is configured and stale, and no
    # reading has been valid in this process, so the cycle delivers the
    # synthetic 5.0 with has_outdoor=False. Singleton LATCHED WARNING, in
    # place of a plain WARNING on each cycle. Name, payload and level are
    # parity with MQTT.outdoor_stale_no_history (drivers/mqtt/driver.py).
    ann.register(EventSpec(
        name="HA.outdoor_stale_no_history",
        kind=EventKind.LATCHED,
        payload_fields=("fallback",),
        default_level=logging.WARNING,
    ))
    # INSTRUCTION-437 D4d — the last silent outdoor arm: no outdoor_temp entity
    # configured, so the driver holds last-valid or falls back to synthetic 5.0
    # with has_outdoor=False. WARNING because no outdoor sensor is wired. Name-
    # and payload-parity with MQTT.outdoor_no_mapping_fallback (driver.py:155-
    # 160). Singleton latch (no latch_key); payload diagnostic only (T-33).
    ann.register(EventSpec(
        name="HA.outdoor_no_entity_fallback",
        kind=EventKind.LATCHED,
        payload_fields=("value", "from_last_valid"),
        default_level=logging.WARNING,
    ))
    # INSTRUCTION-549 — the entity is present and graded fresh, but its state
    # does not parse to a finite number, so this cycle delivers the hardcoded
    # fall-back with the freshness flag raised. Singleton LATCHED WARNING, no
    # latch key: one condition per process, diagnostic payload only. Level and
    # shape are parity with the no-entity spec registered immediately above.
    ann.register(EventSpec(
        name="HA.outdoor_fresh_unparseable",
        kind=EventKind.LATCHED,
        payload_fields=("value", "entity"),
        default_level=logging.WARNING,
    ))
    # INSTRUCTION-611 — a heat-source flow or return reading outside
    # HP_WATER_TEMP_BAND_C is no reading. Latched per (slot, entity); value is
    # diagnostic payload only, so a placeholder that changes cannot re-fire it.
    ann.register(EventSpec(
        name="HA.hp_water_temp_out_of_band",
        kind=EventKind.LATCHED,
        payload_fields=("slot", "entity", "value"),
        latch_key=("slot", "entity"),
        default_level=logging.WARNING,
    ))
    # INSTRUCTION-649B — the warm-up entity gives a number outside 0 to 60
    # min. LATCHED per entity; raw is diagnostic payload.
    ann.register(EventSpec(
        name="HA.hp_warmup_entity_invalid",
        kind=EventKind.LATCHED,
        payload_fields=("entity", "raw"),
        latch_key=("entity",),
        default_level=logging.WARNING,
    ))
    # INSTRUCTION-301 — hot_water_active last-valid hold across HW-source comms
    # loss. LATCHED on held_value; age_s is diagnostic context only (latch_key
    # excludes it, so it cannot force per-cycle re-emission).
    ann.register(EventSpec(
        name="HA.hot_water_stale_lastvalid",
        kind=EventKind.LATCHED,
        payload_fields=("held_value", "age_s"),
        latch_key=("held_value",),
        default_level=logging.INFO,
    ))


# =========================================================================
# LAST-VALID-VALUE CACHES (PCS7 pattern)
# =========================================================================
_last_valid_outdoor_temp: Optional[float] = None
_last_valid_independent: Dict[str, float] = {}
# INSTRUCTION-590 — sensor keys that took the fresh branch this cycle, set by
# fetch_independent_sensors and cleared at the top of every call.
_fresh_independent_keys: Set[str] = set()
# INSTRUCTION-224B: per-emitter keying for stale-fallback memory. Outer key is
# (room, stem). For rooms with no derived stems (control_mode "none" or
# operator-declared legacy _heating entity), the synthetic stem "" is used so
# the legacy room-level path shares the same map structure.
_last_valid_heating_perc_per_emitter: Dict[Tuple[str, str], float] = {}
# INSTRUCTION-231A V2 — tracks the entity_id of the most recently fresh
# read for each list-form heating_entity room. Used in the all-stale-
# with-history branch of _legacy_room_level_read to keep
# heating_percs_per_emitter dict shape consistent across fresh / stale-
# with-history / no-history states (HIGH-1 + MEDIUM-1 reviewer findings).
# Without this, the all-stale fallback synthesizes a "" stem key, which
# would interleave a synthetic "" series alongside real per-entity
# series in 224D qsh_emitter historian writes.
# Empty for single-string-declared rooms (they use the synthetic ""
# legacy stem for both fresh and stale paths; shape is consistent
# without the tracker).
_last_winning_entity_per_room: Dict[str, str] = {}

# INSTRUCTION-301: last-valid hold for hot_water_active across DHW-source comms
# loss. When every configured HW source reports a non-live payload (a comms
# drop), the last live-resolved value is held for a bounded window rather than
# collapsing to False — preventing live DHW reheat from being mis-tagged
# hw_active='false' and polluting the CH SCOP bucket. Single HA driver instance
# per process — same convention as the _last_valid_* caches above.
_hw_last_valid_value: Optional[bool] = None
_hw_last_valid_ts: Optional[float] = None

# =========================================================================
# WARN-ONCE SETS (log once per entity, then suppress)
# =========================================================================
_warned_no_heating_entity: Set[str] = set()
# INSTRUCTION-224B: keyed by (room, stem) to match _last_valid_heating_perc_per_emitter.
_warned_valve_stale_no_history: Set[Tuple[str, str]] = set()

# =========================================================================
# AVG_OPEN_FRAC NO-SIGNAL VALUE (INSTRUCTION-575D, INSTRUCTION-616)
# =========================================================================
# avg_open_frac when no room has a fresh valve read this cycle, and when the
# rooms with one carry less than VALVE_SIGNAL_MIN_SHARE of the declared
# emitter output. AVG_OPEN_FRAC_NO_SIGNAL is imported from qsh.valve_control
# above: one value for both drivers and the InputBlock default.

# =========================================================================
# POWER UNIT AUTO-DETECTION
# =========================================================================
# Cache: entity_id → divisor (1.0 for kW, 1000.0 for W)
_power_unit_divisors: Dict[str, float] = {}


def _get_power_divisor(entity_id: str) -> float:
    """Auto-detect power unit from HA entity attributes.

    Reads unit_of_measurement once, caches the result (unit doesn't change
    at runtime).  Returns divisor to convert to kW (1.0 if already kW,
    1000.0 if W).

    If the entity is temporarily unavailable the divisor is NOT cached so
    that detection will be retried on the next call.
    """
    if entity_id in _power_unit_divisors:
        return _power_unit_divisors[entity_id]

    full = fetch_ha_entity_full(entity_id)
    if full is None:
        # Don't cache — HA may just be starting up.  Retry next cycle.
        logging.debug(
            "Power sensor %s: entity unavailable, assuming kW (will retry)",
            entity_id,
        )
        return 1.0

    uom = str(full.get("attributes", {}).get("unit_of_measurement", "kW")).strip()

    if uom in ("W", "Watt", "Watts"):
        divisor = 1000.0
        logging.info(
            "Power sensor %s: detected unit '%s' — dividing by 1000 to get kW",
            entity_id,
            uom,
        )
    elif uom in ("kW", "kilowatt", "kilowatts"):
        divisor = 1.0
        logging.info(
            "Power sensor %s: detected unit '%s' — using as-is (kW)",
            entity_id,
            uom,
        )
    else:
        divisor = 1.0
        logging.warning(
            "Power sensor %s: unknown unit '%s' — assuming kW. Expected 'W' or 'kW'",
            entity_id,
            uom,
        )

    _power_unit_divisors[entity_id] = divisor
    return divisor


# INSTRUCTION-427 D5(b) — process-scope HA last_updated age-shadow sink, keyed
# by entity_id: {live_is_fresh, shadow_stale, ha_age_s, last_updated}. Populated
# by _observe_ha_age_shadow on every _fetch_with_staleness call; read by the
# ha_age_freshness observability stream. Non-cumulative (overwritten per fetch).
HA_AGE_SHADOWS: Dict[str, dict] = {}

# Per-category "unavailable" age threshold (s) for the shadow grade. HA's
# state-only freshness never ages on time; these mirror the intent of the MQTT
# BUILTIN_STALENESS_DEFAULTS. Observe-only — the live grade is unchanged.
_HA_AGE_SHADOW_THRESHOLDS_S: Dict[str, int] = {
    "temperature": 14400,
    "heat_source": 3600,
    "outdoor": 3600,
    "power": 600,
    "energy": 900,
    "default": 3600,
}


def _parse_ha_ts(raw: Optional[str]) -> Optional[float]:
    """Parse an HA ISO-8601 last_updated string to an epoch float, or None."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def _observe_ha_age_shadow(entity_id: str, category: str, full: dict) -> None:
    """INSTRUCTION-427 D5(b) — record the last_updated age shadow (observe-only).
    Never raises; never changes the caller's return. shadow_stale is True when
    the entity's last_updated is older than its category unavailable threshold
    even though its state is available ('good')."""
    try:
        last_updated_raw = full.get("last_updated")
        ts = _parse_ha_ts(last_updated_raw)
        threshold = _HA_AGE_SHADOW_THRESHOLDS_S.get(
            category, _HA_AGE_SHADOW_THRESHOLDS_S["default"]
        )
        if ts is None:
            # No age basis → shadow follows the live grade (age_basis None).
            HA_AGE_SHADOWS[entity_id] = {
                "ha_age_s": None,
                "shadow_stale": False,
                "last_updated": last_updated_raw,
            }
            return
        age = clock.now() - ts
        HA_AGE_SHADOWS[entity_id] = {
            "ha_age_s": age,
            "shadow_stale": age > threshold,
            "last_updated": last_updated_raw,
        }
    except Exception:  # noqa: BLE001 — observe-only, never fail ingestion
        pass


def _fetch_with_staleness(entity_id: str, category: str, default=None, attr: str = None):
    """
    Fetch a HA entity with staleness tracking.

    Returns:
        (value, is_fresh) - value is the entity state/attribute, is_fresh
        is True if the sensor is available (not unavailable/unknown)
    """
    full = fetch_ha_entity_full(entity_id)
    if full is None:
        return default, False

    # INSTRUCTION-427 D5(b) — last_updated age shadow (observe-only; ING-10).
    # sensor_health.check below grades on STATE ONLY (not-unavailable) and never
    # ages on time — a HA cloud-integration freeze reads 'good' indefinitely.
    # Record what the grade WOULD be if aged on last_updated vs the category
    # threshold. This NEVER changes the returned (value, is_fresh); the
    # correction is 427 F1.
    _observe_ha_age_shadow(entity_id, category, full)

    is_fresh = sensor_health.check(entity_id, full.get("state"), category)

    if not is_fresh:
        return default, False

    if attr:
        value = full.get("attributes", {}).get(attr, default)
    else:
        value = full.get("state", default)

    return value, is_fresh


def fetch_independent_sensors(config: Dict) -> Dict[str, float]:
    """Fetch all independent temperature sensors dynamically from config."""
    global _last_valid_independent
    _register_events()
    ann = get_annunciator()
    sensors = {}
    # INSTRUCTION-590 — cleared at the top of every call; a key is added back
    # only on this cycle's fresh branch, below.
    _fresh_independent_keys.clear()

    sensor_keys = {key for key in config["entities"] if key.startswith("independent_sensor")}

    for room, sensor_key in config.get("zone_sensor_map", {}).items():
        if sensor_key.startswith("independent_sensor"):
            sensor_keys.add(sensor_key)

    if not sensor_keys:
        logging.warning("No independent sensors found in config")
        return sensors

    logging.debug(f"Fetching {len(sensor_keys)} independent sensors")
    # INSTRUCTION-622A — the substituted reading is the comfort setpoint (parent §2.1 D-1).
    fallback_temp = config.get("comfort_temp", 20.0)

    for sensor_key in sorted(sensor_keys):
        entity_id = config["entities"].get(sensor_key)
        if entity_id:
            # Entity is now configured — clear any "no entity configured" latch.
            ann.exited("HA.sensor_no_entity_configured", sensor_key=sensor_key)
            temp_raw, is_fresh = _fetch_with_staleness(entity_id, "temperature", default=fallback_temp)

            if is_fresh:
                temp = safe_float(temp_raw, fallback_temp)
                sensors[sensor_key] = temp
                _last_valid_independent[sensor_key] = temp
                # INSTRUCTION-590 — every key taking this branch is fresh,
                # including an unparseable or missing state (O-7b, current
                # code): safe_float substitutes the fallback and it is still
                # a fresh read, not a no-reading case.
                _fresh_independent_keys.add(sensor_key)
                # Fresh recovery: clear any stale latches for this sensor.
                ann.exited("HA.sensor_stale_lastvalid", key=sensor_key)
                ann.exited("HA.sensor_stale_no_history", key=sensor_key)
            else:
                if sensor_key in _last_valid_independent:
                    sensors[sensor_key] = _last_valid_independent[sensor_key]
                    ann.entered(
                        "HA.sensor_stale_lastvalid",
                        key=sensor_key,
                        entity=entity_id,
                        temp=round(_last_valid_independent[sensor_key], 1),
                    )
                else:
                    sensors[sensor_key] = fallback_temp
                    ann.entered(
                        "HA.sensor_stale_no_history",
                        key=sensor_key,
                        entity=entity_id,
                        fallback=round(fallback_temp, 1),
                    )
        else:
            ann.entered("HA.sensor_no_entity_configured", sensor_key=sensor_key)
            sensors[sensor_key] = _last_valid_independent.get(sensor_key, config.get("comfort_temp", 20.0))

    return sensors


def fresh_independent_sensors(values: Dict[str, float]) -> Dict[str, float]:
    """The subset of ``values`` (an ``independent_sensors`` dict) whose key
    took the fresh branch on the most recent ``fetch_independent_sensors``
    call (INSTRUCTION-590)."""
    return {k: v for k, v in values.items() if k in _fresh_independent_keys}


def fetch_trv_temperatures(config: Dict) -> Dict[str, float]:
    """Fetch TRV built-in sensor temperatures for all rooms."""
    trv_temps = {}

    for room in config["rooms"]:
        climate_key = f"{room}_temp_set_hum"
        climate_entity = config["entities"].get(climate_key)

        if not climate_entity:
            continue

        entities = climate_entity if isinstance(climate_entity, list) else [climate_entity]
        temps = []

        for entity in entities:
            temp_raw, is_fresh = _fetch_with_staleness(entity, "trv", default=None, attr="current_temperature")
            if temp_raw not in (None, "unavailable", "unknown", ""):
                temp = safe_float(temp_raw, None)
                if temp is not None:
                    temps.append(temp)

        if temps:
            trv_temps[room] = sum(temps) / len(temps)

    return trv_temps


def fetch_trv_setpoints(config: Dict) -> Dict[str, float]:
    """Fetch current TRV setpoints (target temperature) for all rooms.

    Reads the 'temperature' attribute from climate entities, which is
    the setpoint the TRV is currently working towards.
    """
    trv_setpoints = {}

    for room in config["rooms"]:
        climate_key = f"{room}_temp_set_hum"
        climate_entity = config["entities"].get(climate_key)

        if not climate_entity:
            continue

        entities = climate_entity if isinstance(climate_entity, list) else [climate_entity]
        setpoints = []

        for entity in entities:
            sp_raw, is_fresh = _fetch_with_staleness(entity, "trv_sp", default=None, attr="temperature")
            if sp_raw not in (None, "unavailable", "unknown", ""):
                sp = safe_float(sp_raw, None)
                if sp is not None:
                    setpoints.append(sp)

        if setpoints:
            trv_setpoints[room] = sum(setpoints) / len(setpoints)

    return trv_setpoints


def classify_temperature_source(room: str, config: Dict) -> str:
    """Classify a room's configured temperature source from static config alone.

    Returns one of:
      - "independent" — zone_sensor_map[room] resolves to an entities[] entry
      - "trv"         — entities["{room}_temp_set_hum"] is configured (sensor or list)
      - "none_configured" — neither of the above

    Pure function. Does not touch HA. Re-evaluated each cycle (cheap). Runtime
    states ("trv_stale", "unavailable") are layered on top by get_room_temperature.

    M1 re-evaluation guarantee: this function is called every cycle. If config
    changes, classification flips on the next cycle automatically. No cache.
    """
    sensor_key = config.get("zone_sensor_map", {}).get(room)
    if sensor_key and config.get("entities", {}).get(sensor_key):
        return "independent"
    climate_entity = config.get("entities", {}).get(f"{room}_temp_set_hum")
    if climate_entity:
        return "trv"
    return "none_configured"


# Per-room rising-edge tracker for unavailable-state logging (D1).
# Pattern lifted from _last_valid_outdoor_temp at module top.
# True = last cycle this room was in the "unavailable" state and we have
# already logged the rising edge. False / absent = last cycle was healthy
# (or this is the first cycle).
_unavailable_state: Dict[str, bool] = {}


def _mark_temperature_recovered(room: str) -> None:
    """Reset the unavailable-state tracker; log INFO if recovering."""
    if _unavailable_state.get(room, False):
        logging.info(f"{room}: temperature source recovered")
        _unavailable_state[room] = False


def get_room_temperature(
    room: str, config: Dict, sensor_temps: Optional[Dict] = None
) -> Optional[float]:
    """Get room temperature with priority: independent sensor > climate entity > None.

    Returns None when the room has no configured source (none_configured, silent)
    OR when all configured sources returned no usable value this cycle (unavailable,
    rising-edge WARNING). Callers MUST handle None — the previous overtemp_protection
    fallback is gone.
    """
    classification = classify_temperature_source(room, config)

    if classification == "none_configured":
        # Static config fact, not a runtime fault. No log, no transition tracking.
        # V2.1 (L1): clear any stale unavailable-state entry from a prior
        # classification — prevents a masked rising edge if config later flips
        # back to "independent" while the underlying sensor is still unhealthy.
        _unavailable_state.pop(room, None)
        return None

    target_temp = config.get("comfort_temp", 20.0)

    sensor_key = config["zone_sensor_map"].get(room)
    if sensor_key:
        entity_id = config["entities"].get(sensor_key)
        is_stale = entity_id and sensor_health.is_stale(entity_id)

        if not is_stale and sensor_temps and sensor_key in sensor_temps:
            temp = sensor_temps[sensor_key]
            if temp is not None and temp != target_temp:
                _mark_temperature_recovered(room)
                return temp
        elif is_stale:
            logging.debug(f"{room}: independent sensor {entity_id} is stale, falling back to TRV reading")

        sensor_entity = config["entities"].get(sensor_key)
        if sensor_entity:
            temp_raw = fetch_ha_entity(sensor_entity, default=None)
            if temp_raw not in (None, "unavailable", "unknown", ""):
                temp = safe_float(temp_raw, None)
                if temp is not None:
                    logging.debug(f"{room} temp from independent sensor {sensor_key}: {temp:.1f}C")
                    _mark_temperature_recovered(room)
                    return temp

    climate_key = f"{room}_temp_set_hum"
    climate_entity = config["entities"].get(climate_key)

    if climate_entity:
        entities_to_check = climate_entity if isinstance(climate_entity, list) else [climate_entity]

        temps = []
        all_stale = True
        for entity in entities_to_check:
            if not sensor_health.is_stale(entity):
                all_stale = False
            temp_raw = fetch_ha_entity(entity, attr="current_temperature", default=None)
            if temp_raw not in (None, "unavailable", "unknown", ""):
                temp = safe_float(temp_raw, None)
                if temp is not None:
                    temps.append(temp)

        if temps:
            avg_temp = sum(temps) / len(temps)
            _register_events()
            ann = get_annunciator()
            if all_stale:
                ann.entered(
                    "HA.trv_all_stale", room=room, avg_temp=round(avg_temp, 1),
                )
            else:
                ann.exited("HA.trv_all_stale", room=room)
                logging.debug(f"{room} temp from climate entity (avg of {len(temps)} TRVs): {avg_temp:.1f}C")
            _mark_temperature_recovered(room)
            return avg_temp

    # Configured source went unavailable — rising-edge WARNING only.
    was_unavailable = _unavailable_state.get(room, False)
    if not was_unavailable:
        logging.warning(
            f"{room}: configured temperature source went unavailable "
            f"(classification={classification})"
        )
        _unavailable_state[room] = True
    return None


def fetch_room_temperatures(config: Dict, sensor_temps: Dict[str, float]) -> Dict[str, float]:
    """Fetch temperatures for all rooms with a usable reading this cycle.

    Rooms with no configured source OR whose configured source returned no value
    this cycle are OMITTED from the output dict. Callers MUST tolerate missing
    keys. This matches the MQTT driver's existing behaviour (see
    test_mqtt_driver.py:211).
    """
    room_temps: Dict[str, float] = {}
    for room in config["rooms"]:
        temp = get_room_temperature(room, config, sensor_temps)
        if temp is not None:
            room_temps[room] = temp

    target = config.get("comfort_temp", 20.0)
    cold_rooms = []
    for room, temp in room_temps.items():
        delta = target - temp
        if delta > 0.5:
            cold_rooms.append(f"{room}:{temp:.1f}C({delta:+.1f})")

    if cold_rooms:
        logging.debug(
            f"Rooms below target: {', '.join(cold_rooms[:5])}"
            + (f" +{len(cold_rooms) - 5} more" if len(cold_rooms) > 5 else "")
        )

    return room_temps


def fetch_room_temperature_sources(config: Dict) -> Dict[str, str]:
    """Per-room classification dict for every room in config['rooms']. Always
    contains every configured room. Pure config-derived; no HA fetch.
    """
    return {room: classify_temperature_source(room, config) for room in config["rooms"]}


def _enumerate_emitter_stems(room: str, config: Dict) -> "list[str]":
    """Return the list of TRV stems for a room (INSTRUCTION-224B).

    Pulls from ``config["room_trv_names"]`` which is populated at config-load
    time from ``trv_name`` (explicit override) or derived from ``trv_entity``
    (canonical case). Returns an empty list for rooms without any TRV
    declaration — caller falls through to the legacy room-level read path.
    """
    return list(config.get("room_trv_names", {}).get(room, []))


def _read_one_valve_position(
    entity: str, room: str, stem: str, scale: int
) -> Optional[float]:
    """Read one valve_position entity with scale conversion and stale-fallback
    keyed per (room, stem). INSTRUCTION-224B.

    Returns:
        Fresh scaled value (0-100) on success.
        Last-valid value if HA is unavailable but history exists.
        ``None`` if unavailable AND no history (caller falls back to room-level).
    """
    value, _fresh = _read_one_valve_position_ex(entity, room, stem, scale)
    return value


def _read_one_valve_position_ex(
    entity: str, room: str, stem: str, scale: int
) -> Tuple[Optional[float], bool]:
    """``_read_one_valve_position`` with the freshness of this cycle's read.

    INSTRUCTION-575D. Returns ``(value, fresh)``: ``value`` is exactly what
    ``_read_one_valve_position`` returns; ``fresh`` is True only when the
    entity read this cycle was fresh (not the last-valid fallback).
    """
    global _last_valid_heating_perc_per_emitter
    _register_events()
    ann = get_annunciator()
    key = (room, stem)
    perc_raw, is_fresh = _fetch_with_staleness(entity, "valve", default=0.0)

    if is_fresh:
        perc = safe_float(perc_raw, 0.0)
        if scale != 100:
            perc = round(perc / float(scale) * 100.0, 1)
        _last_valid_heating_perc_per_emitter[key] = perc
        ann.exited("HA.valve_stale_lastvalid", room=room, stem=stem)
        return perc, True

    if key in _last_valid_heating_perc_per_emitter:
        last = _last_valid_heating_perc_per_emitter[key]
        logging.debug(
            "Valve %s/%s (%s) stale - using last valid: %.1f%%",
            room, stem, entity, last,
        )
        ann.entered(
            "HA.valve_stale_lastvalid",
            room=room, stem=stem, entity=entity, perc=last,
        )
        return last, False

    if key not in _warned_valve_stale_no_history:
        logging.info(
            "Valve %s/%s (%s) stale — no history, using 0%% fallback",
            room, stem, entity,
        )
        _warned_valve_stale_no_history.add(key)
    return None, False


def _legacy_room_level_read(
    room: str, config: Dict, scale: int
) -> Tuple[float, Dict[str, float]]:
    """INSTRUCTION-575D wrapper: ``_legacy_room_level_read_ex`` without the
    freshness flag. Signature and return values are unchanged; the contract
    is documented on ``_legacy_room_level_read_ex``.
    """
    perc, per_emitter, _fresh = _legacy_room_level_read_ex(room, config, scale)
    return perc, per_emitter


def _legacy_room_level_read_ex(
    room: str, config: Dict, scale: int
) -> Tuple[float, Dict[str, float], bool]:
    """Operator-declared ``<room>_heating`` entity read (INSTRUCTION-224B
    legacy path, fallback semantics restored by INSTRUCTION-229,
    list-form support added by INSTRUCTION-231A V2).

    Exercised by ``fetch_heating_percentages`` whenever a room has
    ``heating_entity`` declared in YAML. Bypasses the 224B per-emitter
    auto-derive entirely; the declared entity (or list of entities) is
    the authoritative feedback source.

    Single-string ``heating_entity``: read the entity, apply scale
    rescale, return aggregate + ``{"": value}`` per-emitter dict.

    List-form ``heating_entity`` (length >= 2 — list-of-1 was collapsed
    to scalar by ``config.py:967`` flattener): iterate in declaration
    order, return the first fresh value, populate per-emitter dict with
    ``{winning_entity_id: value}``. Mirror the value to the room's
    legacy_key memory so the all-stale-with-history branch can recover
    (V2 HIGH-1 fix). Track the winning entity in
    ``_last_winning_entity_per_room`` so the all-stale-with-history
    branch produces a consistent dict shape keyed by the last-winning
    entity rather than synthesizing a ``""`` stem (V2 MEDIUM-1 fix).

    If all entities are stale and ``legacy_key`` memory exists, return
    the last-valid aggregate with the per-emitter dict keyed by the
    last winning entity (list-form) or ``""`` (single-string). If no
    history exists either, return 0.0 (preserving the 229 "no path
    configured → 0%" contract).

    Returns:
        ``(aggregate_pct, per_emitter_dict)`` where aggregate is 0–100
        and per_emitter_dict is keyed:
        - ``{"": value}`` for single-string fresh or stale-with-history.
        - ``{winning_entity_id: value}`` for list-form fresh.
        - ``{last_winning_entity_id: last}`` for list-form
          stale-with-history.
        - ``{}`` for no path configured / no history available.

        INSTRUCTION-575D: a third element ``fresh`` is True only when a
        declared entity was read fresh this cycle (the first-fresh-wins
        loop returned). No heating entity, stale-with-history and
        stale-without-history all return ``fresh`` False.
    """
    global _last_valid_heating_perc_per_emitter
    global _last_winning_entity_per_room
    heating_entity = config["entities"].get(room + "_heating")
    legacy_key = (room, "")

    if not heating_entity:
        if room not in _warned_no_heating_entity:
            logging.info(
                "Room '%s' has no heating entity configured — using "
                "fallback valve position.",
                room,
            )
            _warned_no_heating_entity.add(room)
        last = _last_valid_heating_perc_per_emitter.get(legacy_key, 0.0)
        per_emitter = (
            {"": last}
            if legacy_key in _last_valid_heating_perc_per_emitter
            else {}
        )
        return last, per_emitter, False

    # Normalise to a list for unified iteration. Single-string is treated
    # as a length-1 list internally; the synthetic legacy stem "" is used
    # for last-valid keying to preserve pre-231A memory continuity.
    if isinstance(heating_entity, list):
        entity_list = heating_entity
        single_string = False
    else:
        entity_list = [heating_entity]
        single_string = True

    # Iterate in declaration order; first fresh read wins.
    for entity_id in entity_list:
        # Per-entity last-valid key. Single-string uses the synthetic ""
        # stem to preserve pre-231A last-valid memory continuity. List-
        # form uses the entity_id as the stem so each entity has its own
        # stale-fallback history under (room, entity_id).
        key = legacy_key if single_string else (room, entity_id)
        perc_raw, is_fresh = _fetch_with_staleness(
            entity_id, "valve", default=0.0
        )
        if is_fresh:
            perc = safe_float(perc_raw, 0.0)
            if scale != 100:
                perc = round(perc / float(scale) * 100.0, 1)
            _last_valid_heating_perc_per_emitter[key] = perc
            if not single_string:
                # V2 HIGH-1 fix: mirror the fresh value to legacy_key so
                # the all-stale-with-history branch can recover the
                # aggregate from room-level memory. Without this, list-
                # form rooms whose entities all go stale on the same
                # cycle would drop to 0.0 (no-history contract) until at
                # least one entity returned fresh again.
                _last_valid_heating_perc_per_emitter[legacy_key] = perc
                # V2 MEDIUM-1 fix: track the winning entity so the all-
                # stale-with-history branch keys its per-emitter dict
                # consistently by the last winning entity_id.
                _last_winning_entity_per_room[room] = entity_id
            return perc, {("" if single_string else entity_id): perc}, True

    # All entities stale. Fall back to room-level last-valid memory under
    # the synthetic legacy stem (V2: list-form fresh branch mirrors to
    # legacy_key, so this branch is reachable for both shapes).
    if legacy_key in _last_valid_heating_perc_per_emitter:
        last = _last_valid_heating_perc_per_emitter[legacy_key]
        if single_string:
            return last, {"": last}, False
        # V2 MEDIUM-1 fix: list-form — key the per-emitter dict by the
        # last-winning entity rather than synthesizing "". Fallback to
        # the first entity in declaration order if no winner has ever
        # been recorded (edge case: legacy_key populated without a
        # winner — shouldn't happen post-V2 fresh-branch mirror, but
        # defensive).
        last_winner = _last_winning_entity_per_room.get(
            room, entity_list[0]
        )
        return last, {last_winner: last}, False

    # All stale AND no history. Emit a single info log naming the first
    # entity and return 0.0. Subsequent cycles in the same condition are
    # suppressed via the existing warn-once set.
    if legacy_key not in _warned_valve_stale_no_history:
        first_entity = entity_list[0]
        logging.info(
            "Valve %s (%s%s) stale — no history, using 0%% fallback",
            room,
            first_entity,
            f" and {len(entity_list) - 1} others" if not single_string else "",
        )
        _warned_valve_stale_no_history.add(legacy_key)
    return 0.0, {}, False


def fetch_heating_percentages(
    config: Dict,
) -> Tuple[Dict[str, float], Dict[str, Dict[str, float]], float]:
    """INSTRUCTION-575D wrapper: ``fetch_heating_percentages_ex`` without the
    valve signal of each room. Signature and return values are unchanged;
    the contract is documented on ``fetch_heating_percentages_ex``.
    """
    percs, per_emitter, avg_open_frac, _signal = fetch_heating_percentages_ex(config)
    return percs, per_emitter, avg_open_frac


def fetch_heating_percentages_ex(
    config: Dict,
) -> Tuple[Dict[str, float], Dict[str, Dict[str, float]], float, Dict[str, str]]:
    """Fetch TRV valve positions per room with per-emitter detail.

    Post-INSTRUCTION-231A: operator-declared ``heating_entity`` is the
    authoritative feedback path for every room. The 224B per-emitter
    auto-derive (``number.<stem>_valve_position`` for each derived TRV
    stem) is preserved as the fallback for installations that never
    declared explicit ``heating_entity`` — typically Sonoff-only
    installations using the auto-naming convention.

    For rooms with ``heating_entity`` declared:
    - Single string: pre-224B single-entity read (no auto-derive, no
      spurious 404s for non-Sonoff hardware).
    - List of strings: iterate in declaration order, return the first
      fresh value; last-valid fallback follows the single-entity
      staleness pattern.

    Per-emitter dict ``heating_percs_per_emitter[room]`` is populated
    with stable shape across cycles (V2 MEDIUM-1 contract):
    - For single-string ``heating_entity``: ``{"": value}`` for fresh
      and stale-with-history; ``{}`` for no-history.
    - For list-form ``heating_entity``: ``{current_winner: value}`` for
      fresh, ``{last_winner: last}`` for stale-with-history (the same
      stem key is used across consecutive cycles so 224D qsh_emitter
      historian writes maintain a continuous per-room time-series);
      ``{}`` for no-history.
    - For 224B auto-derive (no ``heating_entity`` declared):
      ``{stem: value}`` per fresh per-emitter read.

    Returns:
        Tuple of:
        - heating_percs: room → aggregate valve position 0-100.
        - heating_percs_per_emitter: room → entity_or_stem → value.
        - avg_open_frac: mean of room aggregates / 100 across the rooms
          with a fresh valve read this cycle (INSTRUCTION-575D);
          ``AVG_OPEN_FRAC_NO_SIGNAL`` when no room has one, and when the
          rooms with one carry less than ``VALVE_SIGNAL_MIN_SHARE`` of the
          declared emitter output (INSTRUCTION-616,
          ``valve_control.hydraulic_open_fraction``); 0.0 when no rooms
          are configured.
        - valve_signal: room → ``"good"`` when the room had a fresh valve
          read this cycle, ``"stale"`` when it did not. A room has no key
          when its declared ``heating_entity`` is empty, or when it has no
          declared ``heating_entity`` and no TRV stem (INSTRUCTION-575D).
    """
    heating_percs: Dict[str, float] = {}
    heating_percs_per_emitter: Dict[str, Dict[str, float]] = {}
    fresh_fractions: Dict[str, float] = {}
    valve_signal: Dict[str, str] = {}
    num_rooms = len(config["rooms"])

    if num_rooms == 0:
        logging.warning("No rooms defined in HOUSE_CONFIG - skipping heating perc fetch.")
        return {}, {}, 0.0, {}

    valve_scales = config.get("room_valve_scale", {})
    type1_rooms = {
        r for r, hw in config.get("room_valve_hardware", {}).items()
        if hw == "direct_type1"
    }

    for room in config["rooms"]:
        scale = valve_scales.get(room, 255 if room in type1_rooms else 100)
        declared_heating_entity = config["entities"].get(room + "_heating")

        if declared_heating_entity is not None:
            # INSTRUCTION-231A — operator declared heating_entity for this
            # room (str or list[str]); take it as authoritative and skip the
            # 224B per-emitter auto-derive. This restores pre-224B
            # single-read behaviour for single-emitter rooms (no spurious
            # 404s for non-Sonoff hardware) and enables list-form iteration
            # for multi-emitter zones with operator-declared per-emitter
            # feedback entities. _legacy_room_level_read handles both shapes
            # and populates heating_percs_per_emitter[room] with one entry
            # keyed by the synthetic legacy stem (single-string case) or
            # the winning / last-winning entity id (list-form case per V2
            # MEDIUM-1 fix).
            room_perc, per_emitter, room_fresh = _legacy_room_level_read_ex(
                room, config, scale
            )
            has_valve_source = bool(declared_heating_entity)
            heating_percs[room] = room_perc
            heating_percs_per_emitter[room] = per_emitter
        else:
            # No declared heating_entity. Fall back to the 224B auto-derive
            # path (Sonoff-only convenience shortcut for installations that
            # never declared explicit feedback entities).
            stems = _enumerate_emitter_stems(room, config)
            has_valve_source = bool(stems)
            per_emitter: Dict[str, float] = {}
            room_fresh = False
            for stem in stems:
                entity = f"number.{stem}_valve_position"
                perc, stem_fresh = _read_one_valve_position_ex(
                    entity, room, stem, scale
                )
                room_fresh = room_fresh or stem_fresh
                if perc is not None:
                    per_emitter[stem] = perc

            heating_percs_per_emitter[room] = per_emitter

            if per_emitter:
                aggregate = round(
                    sum(per_emitter.values()) / len(per_emitter), 1
                )
                heating_percs[room] = aggregate
            else:
                # No fresh per-emitter reads AND no declared heating_entity.
                # V2 LOW-2 fix: properly handle the per_emitter dict from
                # the legacy path. If _legacy_room_level_read returns a
                # non-empty dict (room-level last-valid memory exists from
                # a prior cycle's successful auto-derive read), use it;
                # else preserve the failed-auto-derive empty dict shape.
                room_perc, per_emitter_legacy, legacy_fresh = (
                    _legacy_room_level_read_ex(room, config, scale)
                )
                room_fresh = room_fresh or legacy_fresh
                heating_percs[room] = room_perc
                if per_emitter_legacy:
                    heating_percs_per_emitter[room] = per_emitter_legacy

        # INSTRUCTION-575D: only a room with a fresh valve read this cycle
        # enters the mean. heating_percs[room] is unchanged.
        if room_fresh:
            fresh_fractions[room] = heating_percs[room] / 100.0
        if has_valve_source:
            valve_signal[room] = "good" if room_fresh else "stale"

    # INSTRUCTION-616: the mean is the hydraulic signal only when the fresh
    # rooms carry VALVE_SIGNAL_MIN_SHARE of the declared emitter output.
    avg_open_frac, _valve_share = hydraulic_open_fraction(fresh_fractions, config)

    return heating_percs, heating_percs_per_emitter, avg_open_frac, valve_signal


# INSTRUCTION-241A Task 2a — per-source sensor key map. Mirrors the legacy
# sensor_map at qsh/config.py:1536-1547 but indexed by the per-source yaml key
# (which appears under heat_sources[i].sensors.<key>).
_PER_SOURCE_SENSOR_KEYS = (
    "flow_temp",
    "power_input",
    "heat_output",
    "cop",
    "delta_t",
    "return_temp",
    "flow_rate",
    "total_energy",
    "pump_power",
)


def _admit_water_temp(slot: str, entity_id: str, value: Optional[float]) -> Optional[float]:
    """INSTRUCTION-611 — value when it is inside HP_WATER_TEMP_BAND_C, else None.

    None in gives None out with no annunciation. Out of band enters
    HA.hp_water_temp_out_of_band for (slot, entity); in band exits it.
    """
    if value is None:
        return None
    _register_events()
    ann = get_annunciator()
    if water_temp_in_band(value):
        ann.exited("HA.hp_water_temp_out_of_band", slot=slot, entity=entity_id)
        return value
    ann.entered("HA.hp_water_temp_out_of_band", slot=slot, entity=entity_id, value=value)
    return None


def _fetch_heat_source_status_for(
    sensors_block: Dict,
    default_efficiency: float,
    default_flow_temp: float,
    default_return_temp: float,
) -> Dict:
    """Per-source heat-source fetch.

    Reads each entry of `sensors_block` as a HA entity_id and returns the
    same result-dict shape as the legacy `fetch_heat_source_status`, with
    additional keys `total_energy` and `pump_power` for non-HP sources.

    sensors_block: the per-source `sensors:` mapping from
        config['heat_sources'][i]['sensors']. Entries may be missing —
        the function defaults each unfilled slot.
    """
    result = {
        "flow_temp": default_flow_temp,
        "power": 0.0,
        "output": 0.0,
        "cop": default_efficiency,
        "delta_t": 3.0,
        "return_temp": default_return_temp,
        "flow_rate": 0.0,
        "total_energy": 0.0,
        "pump_power": 0.0,
        "has_live_cop": False,
        "has_live_output": False,  # INSTRUCTION-653B
        "has_live_delta_t": False,
        "has_live_power": False,
        "has_live_return_temp": False,
        "has_live_flow_rate": False,
        # INSTRUCTION-430 D8 — flow-temperature liveness (False ⇒ fabricated
        # default). Set True only when a live flow entity reads fresh below.
        "has_live_flow": False,
    }

    flow_out_of_band = False  # INSTRUCTION-611
    flow_entity = sensors_block.get("flow_temp")
    if flow_entity:
        val_raw, is_fresh = _fetch_with_staleness(flow_entity, "heat_source", default=default_flow_temp)
        result["flow_temp"] = safe_float(val_raw, default_flow_temp)
        # INSTRUCTION-430 D8 — a present flow entity reading fresh is live flow.
        result["has_live_flow"] = bool(is_fresh)
        # INSTRUCTION-611 — a fresh flow number outside the band is no reading.
        flow_parsed = safe_float(val_raw, None) if is_fresh else None
        if flow_parsed is not None and _admit_water_temp("flow_temp", flow_entity, flow_parsed) is None:
            result["flow_temp"] = default_flow_temp
            result["has_live_flow"] = False
            flow_out_of_band = True
        if not is_fresh:
            logging.debug(f"Flow temp sensor stale  -  using last known {result['flow_temp']:.1f}C")

    power_entity = sensors_block.get("power_input")
    if power_entity:
        val_raw, is_fresh = _fetch_with_staleness(power_entity, "heat_source", default=None)
        val = safe_float(val_raw, None)
        if val is not None:
            val = val / _get_power_divisor(power_entity)
        if val is not None and is_fresh:
            result["power"] = val
            result["has_live_power"] = True
        elif val is not None and not is_fresh:
            result["power"] = val
            result["has_live_power"] = False
            logging.debug(f"Power sensor stale  -  value {val:.2f}kW not trusted for reward")

    output_entity = sensors_block.get("heat_output")
    if output_entity:
        val_raw, is_fresh = _fetch_with_staleness(output_entity, "heat_source", default=0.0)
        result["output"] = safe_float(val_raw, 0.0) / _get_power_divisor(output_entity)
        result["has_live_output"] = bool(is_fresh) and math.isfinite(result["output"])  # INSTRUCTION-653B

    cop_entity = sensors_block.get("cop")
    if cop_entity:
        cop_raw, is_fresh = _fetch_with_staleness(cop_entity, "heat_source", default=None)
        cop_val = safe_float(cop_raw, None)
        if cop_val is not None and 0.5 <= cop_val <= 10.0 and is_fresh:
            result["cop"] = cop_val
            result["has_live_cop"] = True
        elif cop_val is not None and not is_fresh:
            logging.debug(f"COP sensor stale  -  using default {default_efficiency}")

    dt_entity = sensors_block.get("delta_t")
    if dt_entity:
        dt_raw, is_fresh = _fetch_with_staleness(dt_entity, "heat_source", default=None)
        dt_val = safe_float(dt_raw, None)
        if dt_val is not None and is_fresh:
            result["delta_t"] = dt_val
            result["has_live_delta_t"] = True
        elif dt_val is not None and not is_fresh:
            result["delta_t"] = dt_val
            result["has_live_delta_t"] = False

    return_entity = sensors_block.get("return_temp")
    if return_entity:
        rt_raw, is_fresh = _fetch_with_staleness(return_entity, "heat_source", default=None)
        rt_val = safe_float(rt_raw, None)
        # INSTRUCTION-611 — a return reading outside the band is no reading.
        rt_val = _admit_water_temp("return_temp", return_entity, rt_val)
        if rt_val is not None and is_fresh:
            result["return_temp"] = rt_val
            result["has_live_return_temp"] = True
            if not result["has_live_delta_t"] and result["flow_temp"] > 0 and not flow_out_of_band:
                calculated_dt = result["flow_temp"] - rt_val
                result["delta_t"] = calculated_dt
                result["has_live_delta_t"] = True
                logging.debug(
                    f"Delta-T calculated from flow/return: "
                    f"{result['flow_temp']:.1f} - {rt_val:.1f} = {calculated_dt:.1f}°C"
                )
        elif rt_val is not None and not is_fresh:
            result["return_temp"] = rt_val
            result["has_live_return_temp"] = False

    fr_entity = sensors_block.get("flow_rate")
    if fr_entity:
        fr_raw, is_fresh = _fetch_with_staleness(fr_entity, "heat_source", default=None)
        fr_val = safe_float(fr_raw, None)
        if fr_val is not None and is_fresh:
            result["flow_rate"] = fr_val
            result["has_live_flow_rate"] = True
        elif fr_val is not None and not is_fresh:
            result["flow_rate"] = fr_val
            result["has_live_flow_rate"] = False
            logging.debug(f"Flow rate sensor stale  -  value {fr_val:.2f} L/min not trusted")

    te_entity = sensors_block.get("total_energy")
    if te_entity:
        te_raw, _ = _fetch_with_staleness(te_entity, "heat_source", default=0.0)
        result["total_energy"] = safe_float(te_raw, 0.0)

    pp_entity = sensors_block.get("pump_power")
    if pp_entity:
        pp_raw, _ = _fetch_with_staleness(pp_entity, "heat_source", default=0.0)
        result["pump_power"] = safe_float(pp_raw, 0.0) / _get_power_divisor(pp_entity)

    return result


def fetch_heat_source_status(config: Dict) -> Dict:
    """Fetch heat source operating status with graceful degradation.

    Legacy path — reads from config['entities'] using the singular-source
    entity keys (hp_flow_temp, hp_energy_rate, etc.). Kept for backward
    compatibility with single-source code paths. INSTRUCTION-241A retains
    this function unchanged in semantics; the per-source acquisition layer
    is provided by `fetch_all_heat_source_statuses` and consumed via
    `HeatSourceSensorSelector`.
    """
    entities = config["entities"]
    default_efficiency = config.get("heat_source_efficiency", 3.5)

    result = {
        "flow_temp": config.get("default_flow_temp", 35.0),
        "power": 0.0,
        "output": 0.0,
        "cop": default_efficiency,
        "delta_t": 3.0,
        "return_temp": config.get("default_return_temp", 30.0),
        "flow_rate": 0.0,
        "has_live_cop": False,
        "has_live_output": False,  # INSTRUCTION-653B
        "has_live_delta_t": False,
        "has_live_power": False,
        "has_live_return_temp": False,
        "has_live_flow_rate": False,
        # INSTRUCTION-430 D8 — flow-temperature liveness (False ⇒ fabricated
        # default). Set True only when a live flow entity reads fresh below.
        "has_live_flow": False,
    }

    flow_out_of_band = False  # INSTRUCTION-611
    flow_entity = entities.get("hp_flow_temp")
    if flow_entity:
        val_raw, is_fresh = _fetch_with_staleness(flow_entity, "heat_source", default=35.0)
        result["flow_temp"] = safe_float(val_raw, 35.0)
        # INSTRUCTION-430 D8 — a present flow entity reading fresh is live flow.
        result["has_live_flow"] = bool(is_fresh)
        # INSTRUCTION-611 — a fresh flow number outside the band is no reading.
        flow_parsed = safe_float(val_raw, None) if is_fresh else None
        if flow_parsed is not None and _admit_water_temp("flow_temp", flow_entity, flow_parsed) is None:
            result["flow_temp"] = 35.0
            result["has_live_flow"] = False
            flow_out_of_band = True
        if not is_fresh:
            logging.debug(f"Flow temp sensor stale  -  using last known {result['flow_temp']:.1f}C")

    power_entity = entities.get("hp_energy_rate")
    if power_entity:
        val_raw, is_fresh = _fetch_with_staleness(power_entity, "heat_source", default=None)
        val = safe_float(val_raw, None)
        if val is not None:
            val = val / _get_power_divisor(power_entity)
        if val is not None and is_fresh:
            result["power"] = val
            result["has_live_power"] = True
        elif val is not None and not is_fresh:
            result["power"] = val
            result["has_live_power"] = False
            logging.debug(f"Power sensor stale  -  value {val:.2f}kW not trusted for reward")

    output_entity = entities.get("hp_output")
    if output_entity:
        val_raw, is_fresh = _fetch_with_staleness(output_entity, "heat_source", default=0.0)
        result["output"] = safe_float(val_raw, 0.0) / _get_power_divisor(output_entity)
        result["has_live_output"] = bool(is_fresh) and math.isfinite(result["output"])  # INSTRUCTION-653B

    if config.get("has_cop_sensor"):
        cop_entity = entities.get("hp_cop")
        if cop_entity:
            cop_raw, is_fresh = _fetch_with_staleness(cop_entity, "heat_source", default=None)
            cop_val = safe_float(cop_raw, None)
            if cop_val is not None and 0.5 <= cop_val <= 10.0 and is_fresh:
                result["cop"] = cop_val
                result["has_live_cop"] = True
            elif cop_val is not None and not is_fresh:
                logging.debug(f"COP sensor stale  -  using default {default_efficiency}")

    dt_entity = entities.get("primary_diff")
    if dt_entity:
        dt_raw, is_fresh = _fetch_with_staleness(dt_entity, "heat_source", default=None)
        dt_val = safe_float(dt_raw, None)
        if dt_val is not None and is_fresh:
            result["delta_t"] = dt_val
            result["has_live_delta_t"] = True
        elif dt_val is not None and not is_fresh:
            result["delta_t"] = dt_val
            result["has_live_delta_t"] = False

    return_entity = entities.get("hp_return_temp")
    if return_entity:
        rt_raw, is_fresh = _fetch_with_staleness(return_entity, "heat_source", default=None)
        rt_val = safe_float(rt_raw, None)
        # INSTRUCTION-611 — a return reading outside the band is no reading.
        rt_val = _admit_water_temp("return_temp", return_entity, rt_val)
        if rt_val is not None and is_fresh:
            result["return_temp"] = rt_val
            result["has_live_return_temp"] = True
            if not result["has_live_delta_t"] and result["flow_temp"] > 0 and not flow_out_of_band:
                calculated_dt = result["flow_temp"] - rt_val
                result["delta_t"] = calculated_dt
                result["has_live_delta_t"] = True
                logging.debug(
                    f"Delta-T calculated from flow/return: "
                    f"{result['flow_temp']:.1f} - {rt_val:.1f} = {calculated_dt:.1f}°C"
                )
        elif rt_val is not None and not is_fresh:
            result["return_temp"] = rt_val
            result["has_live_return_temp"] = False

    fr_entity = entities.get("hp_flow_rate")
    if fr_entity:
        fr_raw, is_fresh = _fetch_with_staleness(fr_entity, "heat_source", default=None)
        fr_val = safe_float(fr_raw, None)
        if fr_val is not None and is_fresh:
            result["flow_rate"] = fr_val
            result["has_live_flow_rate"] = True
        elif fr_val is not None and not is_fresh:
            result["flow_rate"] = fr_val
            result["has_live_flow_rate"] = False
            logging.debug(f"Flow rate sensor stale  -  value {fr_val:.2f} L/min not trusted")

    return result


def fetch_all_heat_source_statuses(config: Dict) -> Dict[str, Dict]:
    """Per-source HA acquisition (INSTRUCTION-241A Task 2b).

    Iterates `config['heat_sources']` and returns a dict keyed by source name,
    each value being the same shape as `fetch_heat_source_status`'s result
    plus `total_energy` and `pump_power`. Legacy singular config (empty
    `heat_sources`) falls back to a one-entry dict keyed by the resolved
    singular source's name.
    """
    sources = config.get("heat_sources", []) or []
    default_efficiency = config.get("heat_source_efficiency", 3.5)
    default_flow_temp = config.get("default_flow_temp", 35.0)
    default_return_temp = config.get("default_return_temp", 30.0)

    out: Dict[str, Dict] = {}

    if sources:
        for source in sources:
            name = source.get("name") or "heat_source"
            sensors_block = source.get("sensors") or {}
            result = _fetch_heat_source_status_for(
                sensors_block, default_efficiency, default_flow_temp, default_return_temp,
            )
            result["name"] = name
            out[name] = result
        return out

    # Legacy singular config — synthesise one entry keyed by the singular
    # source's name. Reads from the old config['entities'] map for backward
    # compatibility (matches the legacy fetch_heat_source_status semantics).
    legacy = fetch_heat_source_status(config)
    legacy.setdefault("total_energy", 0.0)
    legacy.setdefault("pump_power", 0.0)
    legacy_name = config.get("active_source_name") or "heat_source"
    legacy["name"] = legacy_name
    out[legacy_name] = legacy
    return out


def fetch_energy_data(config: Dict) -> Dict[str, float]:
    """Fetch battery, solar, and grid data."""
    entities = config["entities"]

    _default_soc = config.get("default_battery_soc", 50.0)
    result = {
        "battery_soc": _default_soc,
        "solar_production": 0.0,
        "grid_power": 0.0,
        "has_live_grid_power": False,
        "excess_solar": 0.0,
        "export_kw": 0.0,
        "has_solar": False,
        "has_battery": False,
        "battery_power": 0.0,
        "has_live_battery_power": False,
    }

    solar_entity = entities.get("solar_production")
    if solar_entity:
        val_raw, is_fresh = _fetch_with_staleness(solar_entity, "energy", default=0.0)
        val = safe_float(val_raw, 0.0)
        if is_fresh:
            val_kw = val / _get_power_divisor(solar_entity)
            result["solar_production"] = val_kw
            result["excess_solar"] = max(0, val_kw)
            result["has_solar"] = True
        else:
            result["solar_production"] = 0.0
            result["has_solar"] = False

    grid_entity = entities.get("grid_power")
    if grid_entity:
        grid_raw, is_fresh = _fetch_with_staleness(grid_entity, "energy", default=0.0)
        grid_val = safe_float(grid_raw, 0.0)
        if is_fresh:
            grid_kw = grid_val / _get_power_divisor(grid_entity)
            result["grid_power"] = grid_kw
            result["export_kw"] = max(0, -grid_kw) if grid_kw < 0 else 0.0
            result["has_live_grid_power"] = True

    battery_entity = entities.get("battery_soc")
    if battery_entity:
        soc_raw, is_fresh = _fetch_with_staleness(battery_entity, "energy", default=_default_soc)
        if is_fresh:
            result["battery_soc"] = safe_float(soc_raw, _default_soc)
            result["has_battery"] = True
        else:
            result["battery_soc"] = _default_soc
            result["has_battery"] = False

    # INSTRUCTION-606A — home battery power, kW by the entity's unit (as the
    # grid read), in the QSH sign convention. Kept only when fresh.
    power_entity = entities.get("battery_power")
    if power_entity:
        bp_raw, is_fresh = _fetch_with_staleness(power_entity, "energy", default=None)
        bp_val = safe_float(bp_raw, None)
        if is_fresh and bp_val is not None and math.isfinite(bp_val):
            result["battery_power"] = normalise_battery_power_kw(
                bp_val / _get_power_divisor(power_entity),
                (config.get("battery") or {}).get("power_invert") is True,
            )
            result["has_live_battery_power"] = True

    return result


def fetch_device_battery_soc(config: Dict) -> Tuple[Dict[str, float], Dict[str, str]]:
    """INSTRUCTION-371A — read per-device battery state-of-charge.

    Iterates the per-device map (``config["battery_devices"]`` — device →
    {battery_entity, room}) and returns ``(device_battery_soc, device_room)``,
    populated TOGETHER so a device present in the SoC dict always has a room.
    A missing / ``unavailable`` reading is treated as ABSENT for both (not
    coerced to 0). Absent config ⇒ empty dicts (feature dormant).
    """
    device_map = config.get("battery_devices", {}) or {}
    soc: Dict[str, float] = {}
    room: Dict[str, str] = {}
    for device, meta in device_map.items():
        entity = meta.get("battery_entity")
        if not entity:
            continue
        raw, is_fresh = _fetch_with_staleness(entity, "energy", default=None)
        if not is_fresh or raw is None:
            continue
        val = safe_float(raw, None)
        if val is None:
            continue
        soc[device] = float(val)
        room[device] = meta.get("room", "")
    return soc, room


def fetch_source_raw_values(config: Dict) -> Dict[str, Any]:
    """Fetch raw source-power sensor values for the SourceResolver.

    INSTRUCTION-117A Task 4. Returns a dict with the six optional slots
    consumed by `qsh.pipeline.source_resolver.SourceResolver.resolve()`:
      * hp_energy_rate    — HP electrical input (kW) — existing HP slot
      * hp_thermal_output — HP heat output (kW) — new optional slot
      * hp_cop            — HP pre-computed COP — existing HP slot
      * boiler_power_input   — boiler fuel-input (kW) — new optional slot
      * boiler_thermal_output — boiler heat output (kW) — new optional slot

    Contract (NEW-H1): values may be any HA-native type (str, "unknown",
    "unavailable", None, float, int). The fetcher is a thin passthrough;
    `SourceResolver` handles coercion via `safe_float`. No entity staleness
    handling or unit auto-detection here — those belong to
    `fetch_heat_source_status()` for the HP-specific legacy pipeline.
    """
    from typing import Any as _Any  # local to keep module imports tidy

    entities = config.get("entities", {}) or {}
    slot_map = {
        "hp_energy_rate": "hp_energy_rate",
        "hp_thermal_output": "hp_thermal_output",
        "hp_cop": "hp_cop",
        "boiler_power_input": "boiler_power_input",
        "boiler_thermal_output": "boiler_thermal_output",
    }
    out: Dict[str, _Any] = {}
    for slot, key in slot_map.items():
        entity_id = entities.get(key)
        if not entity_id:
            out[slot] = None
            continue
        out[slot] = fetch_ha_entity(entity_id, default=None)
    return out


def fetch_source_cost_values(config: Dict) -> Dict[str, Dict[str, float]]:
    """Per-source fuel-cost / carbon-factor HA-entity reads → source_states.

    For each heat source, when fuel_cost_entity / carbon_factor_entity is a
    STRING (HA entity id), read its state and coerce to float. Dict-form values
    are MQTT topics (handled by the MQTT driver, INSTRUCTION-354A) and are
    skipped here. A slot is written only when a numeric value resolves; absent /
    'unavailable' / non-numeric entities are omitted. A written slot — including a
    legitimately <=0 electricity rate or a 0 carbon factor — is honoured by
    SourceSelectionController Path 1's presence gate (354A Task 5); an omitted slot
    falls through to the static / tariff / fallback rate.
    """
    out: Dict[str, Dict[str, float]] = {}
    for source in config.get("heat_sources", []) or []:
        name = source.get("name") or "heat_source"
        slots: Dict[str, float] = {}
        for cfg_key, slot in (
            ("fuel_cost_entity", "fuel_cost"),
            ("carbon_factor_entity", "carbon_factor"),
        ):
            entity = source.get(cfg_key)
            if not isinstance(entity, str) or not entity:
                continue  # dict = MQTT topic (354A) or unset
            val = safe_float(fetch_ha_entity(entity, default=None), None)
            if val is not None:
                slots[slot] = val
        if slots:
            out[name] = slots
    return out


def fetch_all_sensor_data(config: Dict, target_temp: float) -> SensorData:
    """Fetch all sensor data in one go with capability-aware degradation."""
    global _last_valid_outdoor_temp, _hw_last_valid_value, _hw_last_valid_ts
    data = SensorData()
    data.target_temp = target_temp

    data.independent_sensors = fetch_independent_sensors(config)
    data.trv_temps = fetch_trv_temperatures(config)
    data.trv_setpoints = fetch_trv_setpoints(config)
    data.room_temps = fetch_room_temperatures(config, data.independent_sensors)
    data.room_temperature_source = fetch_room_temperature_sources(config)

    outdoor_entity = config["entities"].get("outdoor_temp")
    if outdoor_entity:
        _register_events()
        ann = get_annunciator()
        temp_raw, is_fresh = _fetch_with_staleness(outdoor_entity, "outdoor", default=5.0)
        if is_fresh:
            # INSTRUCTION-549 — parse ONCE with a None default, so the branch
            # below learns whether the default was taken without re-parsing
            # and without doubling the WARNING the parser emits on a non-empty
            # unparseable state. A value test cannot serve here: a genuine
            # five-degree reading is indistinguishable by value from the
            # fall-back, which is the defect one layer down.
            parsed_outdoor = safe_float(temp_raw, None)
            if parsed_outdoor is not None and math.isfinite(parsed_outdoor):
                data.outdoor_temp = parsed_outdoor
                # The ONLY write to the store. A value that did not parse to a
                # finite number never enters the history the hold limbs replay.
                _last_valid_outdoor_temp = parsed_outdoor
                ann.exited("HA.outdoor_fresh_unparseable")
            else:
                data.outdoor_temp = 5.0
                ann.entered(
                    "HA.outdoor_fresh_unparseable",
                    value=data.outdoor_temp,
                    entity=outdoor_entity,
                )
            data.has_outdoor = True
            ann.exited("HA.outdoor_stale_lastvalid")
            ann.exited("HA.outdoor_stale_no_history")
        else:
            if _last_valid_outdoor_temp is not None:
                data.outdoor_temp = _last_valid_outdoor_temp
                data.has_outdoor = False
                ann.entered(
                    "HA.outdoor_stale_lastvalid",
                    temp=round(_last_valid_outdoor_temp, 1),
                )
            else:
                data.outdoor_temp = 5.0
                data.has_outdoor = False
                ann.entered("HA.outdoor_stale_no_history", fallback=5.0)
    else:
        data.outdoor_temp = _last_valid_outdoor_temp if _last_valid_outdoor_temp is not None else 5.0
        data.has_outdoor = False
        # INSTRUCTION-437 D4d — annunciate the previously-silent no-entity arm
        # (control unchanged; the antifrost has_outdoor consumer is untouched).
        # Singleton LATCHED WARNING → emits once per process on the rising edge.
        _register_events()
        get_annunciator().entered(
            "HA.outdoor_no_entity_fallback",
            value=round(data.outdoor_temp, 1),
            from_last_valid=_last_valid_outdoor_temp is not None,
        )

    (
        data.heating_percs,
        data.heating_percs_per_emitter,
        data.avg_open_frac,
        data.valve_signal_quality,
    ) = fetch_heating_percentages_ex(config)

    hs_status = fetch_heat_source_status(config)
    data.hp_flow_temp = hs_status["flow_temp"]
    data.hp_power = hs_status["power"]
    data.hp_output = hs_status["output"]
    data.hp_cop = hs_status["cop"]
    data.delta_t = hs_status["delta_t"]
    data.has_live_cop = hs_status["has_live_cop"]
    data.has_live_delta_t = hs_status["has_live_delta_t"]
    data.has_live_power = hs_status["has_live_power"]
    data.hp_return_temp = hs_status.get("return_temp", config.get("default_return_temp", 30.0))
    data.flow_rate = hs_status.get("flow_rate", 0.0)
    data.has_live_return_temp = hs_status.get("has_live_return_temp", False)
    data.has_live_flow_rate = hs_status.get("has_live_flow_rate", False)
    data.has_live_flow = hs_status.get("has_live_flow", True)  # INSTRUCTION-430 D8

    # INSTRUCTION-241A Task 3 — populate per-source dict alongside the legacy
    # flat slots. Selector reads sd.heat_sources[active] and overwrites the
    # flat slots from there in the same cycle. Empty heat_sources config →
    # legacy singular path returns one entry; selector treats as no-op.
    from ...sensors import HeatSourceReading

    data.heat_sources = {
        name: HeatSourceReading(
            flow_temp=result["flow_temp"],
            power=result["power"],
            output=result["output"],
            cop=result["cop"],
            delta_t=result["delta_t"],
            return_temp=result["return_temp"],
            flow_rate=result["flow_rate"],
            total_energy=result.get("total_energy", 0.0),
            pump_power=result.get("pump_power", 0.0),
            has_live_power=result["has_live_power"],
            has_live_cop=result["has_live_cop"],
            has_live_output=result.get("has_live_output", False),  # INSTRUCTION-653B
            has_live_return_temp=result["has_live_return_temp"],
            has_live_flow_rate=result["has_live_flow_rate"],
            has_live_delta_t=result["has_live_delta_t"],
            has_live_flow=result.get("has_live_flow", True),  # INSTRUCTION-430 D8
        )
        for name, result in fetch_all_heat_source_statuses(config).items()
    }

    # INSTRUCTION-246 Task 6 — read the boiler input-power slot via the
    # existing fetch_source_raw_values() helper (lines 1089–1123). The helper
    # already declares the boiler_power_input slot and returns None for any
    # entity that is absent / unavailable / non-numeric.
    source_raw = fetch_source_raw_values(config)
    boiler_raw = source_raw.get("boiler_power_input")
    if boiler_raw is None:
        data.boiler_power = None
        data.has_live_boiler_power = False
    else:
        boiler_kw = safe_float(boiler_raw, None)
        if boiler_kw is None:
            data.boiler_power = None
            data.has_live_boiler_power = False
        else:
            data.boiler_power = float(boiler_kw)
            data.has_live_boiler_power = True

    # INSTRUCTION-354C — per-source fuel-cost / carbon-factor HA-entity reads.
    # Co-located with the 246 boiler-power acquisition above. Populates
    # source_states for SourceSelectionController Path 1 on HA installs.
    data.source_states = fetch_source_cost_values(config)

    energy_data = fetch_energy_data(config)
    data.battery_soc = energy_data["battery_soc"]
    data.solar_production = energy_data["solar_production"]
    data.grid_power = energy_data["grid_power"]
    data.has_live_grid_power = energy_data.get("has_live_grid_power", False)  # INSTRUCTION-606B
    data.has_solar = energy_data["has_solar"]
    data.has_battery = energy_data["has_battery"]
    data.battery_power = energy_data.get("battery_power", 0.0)
    data.has_live_battery_power = energy_data.get("has_live_battery_power", False)

    # INSTRUCTION-371A — per-device battery SoC (additive alongside the
    # system-level battery_soc above; does not alter it).
    data.device_battery_soc, data.device_room = fetch_device_battery_soc(config)

    _hw_ids = resolve_hw_entity_ids(config)
    water_heater_entity = _hw_ids["water_heater"]
    hw_boolean_entity = _hw_ids["hot_water_boolean"]

    wh_value: Optional[bool] = None
    wh_live: bool = False
    bool_value: Optional[bool] = None
    bool_live: bool = False

    if water_heater_entity:
        wh_raw = fetch_ha_entity(water_heater_entity, default=None)
        wh_value, wh_live = classify_hot_water_payload(wh_raw)

    if hw_boolean_entity:
        bool_raw = fetch_ha_entity(hw_boolean_entity, default=None)
        bool_value, bool_live = classify_hot_water_payload(bool_raw)

    # INSTRUCTION-301 — resolve hot_water_active from LIVE contributions only.
    # When every configured source is non-live (comms drop / unrecognised),
    # hold the last live-resolved value for a bounded window instead of voting
    # False. A non-live UNAVAILABLE no longer forces hot_water_active=False
    # mid-DHW-reheat. A live OFF is respected immediately (turns HW off).
    _register_events()
    _hw_ann = get_annunciator()
    hw_sources = []
    # INSTRUCTION-351A — auto-prefer the Octopus WATER-zone heatDemand/
    # relaySwitchedOn signal over the water_heater mode string, but ONLY when the
    # API can actually return a reading (dhw_activity_available() — NOT merely
    # is_available()). The water_heater entity reports an operation MODE that sits
    # at 'heat_pump' (classified OFF) under a scheduled DHW cycle, so it never
    # surfaces scheduled DHW; the per-zone telemetry is the real run-status. On a
    # non-Octopus install, or an Octopus HP without an account number, the legacy
    # water_heater classification source is used unchanged — no regression, no
    # DHW-detection hole. hot_water_boolean (if configured) is an OR-partner in
    # both branches (and the documented immersion escape hatch).
    _dhw_prefer_octopus = octopus_hp_control.dhw_activity_available()
    if _dhw_prefer_octopus:
        octo_value, octo_live = octopus_hp_control.get_water_zone_activity()
        hw_sources.append((octo_value, octo_live))
        _primary_live = octo_live
    elif water_heater_entity:
        hw_sources.append((wh_value, wh_live))
        _primary_live = wh_live
    else:
        _primary_live = False
    if hw_boolean_entity:
        hw_sources.append((bool_value, bool_live))

    _hw_now = clock.now()
    _hw_hold_timeout = config.get("hot_water_stale_hold_s", HW_STALE_HOLD_DEFAULT_S)
    (
        data.hot_water_active,
        _hw_last_valid_value,
        _hw_last_valid_ts,
        _hw_used_hold,
    ) = resolve_hot_water_active(
        hw_sources, _hw_last_valid_value, _hw_last_valid_ts, _hw_now, _hw_hold_timeout
    )

    if _hw_used_hold:
        _hw_age_s = _hw_now - _hw_last_valid_ts if _hw_last_valid_ts is not None else 0.0
        _hw_ann.entered(
            "HA.hot_water_stale_lastvalid",
            held_value=data.hot_water_active,
            age_s=round(_hw_age_s, 1),
        )
    else:
        # Falling edge — a live reading returned OR the hold timed out. Clear
        # whichever held-value latch is set (at most one can be); the unset
        # one is a silent no-op.
        _hw_ann.exited("HA.hot_water_stale_lastvalid", held_value=True)
        _hw_ann.exited("HA.hot_water_stale_lastvalid", held_value=False)

    if _dhw_prefer_octopus or water_heater_entity or hw_boolean_entity:
        # Liveness of the CHOSEN primary source (Octopus telemetry when preferred,
        # else the water_heater classification) OR the boolean partner.
        data.has_live_hot_water = _primary_live or bool_live

    data.stale_sensors = sensor_health.get_stale_sensors()
    data.stale_rooms = sensor_health.get_stale_rooms(config)
    data.sensor_health_summary = sensor_health.get_health_summary()

    return data


def _ha_get_state(config: Dict, entity_id: str):
    """read_fn adapter: wraps fetch_ha_entity for use with resolve_value()."""
    raw = fetch_ha_entity(entity_id, default=None)
    return _ha_state_number(raw)


def _ha_state_number(raw):
    """The number of a Home Assistant state, or None for a state that is not
    one (None, 'unavailable', 'unknown', the empty text, or other text)."""
    if raw in (None, "unavailable", "unknown", ""):
        return None
    return safe_float(raw, None)


# INSTRUCTION-598 — the external setpoints and flow limits hold their last
# valid reading while the HA channel is down. An entity fault (HA reports the
# entity 'unavailable', or does not hold it) keeps the internal fallback.
_SETPOINT_HOLD = TransportHold("setpoint")


def _ha_get_state_held(config: Dict, entity_id: str):
    """read_fn adapter: _ha_get_state, with the transport hold of INSTRUCTION-598."""
    value = _ha_get_state(config, entity_id)
    if value is not None:
        _SETPOINT_HOLD.fresh(entity_id, entity_id, value)
        return value
    return _SETPOINT_HOLD.held(entity_id, entity_id)


# INSTRUCTION-649B — the entity whose invalid value is latched, so that the
# latch exits on any later outcome that is not that invalid value.
_HP_WARMUP_INVALID_LATCHED: Optional[str] = None


def _ha_get_warmup_state(config: Dict, entity_id: str) -> Tuple[Optional[float], Optional[str]]:
    """INSTRUCTION-655 — one read of the warm-up entity: (its number or None,
    its state text or None), with the transport hold of INSTRUCTION-598 as in
    _ha_get_state_held. The state text is None only when no state was read: a
    transport fault with no value held, or an entity that Home Assistant does
    not hold."""
    raw = fetch_ha_entity(entity_id, default=None)
    value = _ha_state_number(raw)
    if value is not None:
        _SETPOINT_HOLD.fresh(entity_id, entity_id, value)
        return value, str(raw)
    held = _SETPOINT_HOLD.held(entity_id, entity_id)
    if held is not None:
        return held, str(held)
    return None, (None if raw is None else str(raw))


def resolve_hp_warmup_command(config: Dict) -> Optional[float]:
    """INSTRUCTION-649B — the heat-pump warm-up time (minutes) from the entity
    at entities.hp_warmup_minutes (external_setpoints.hp_warmup_minutes in the
    YAML), with the transport hold of INSTRUCTION-598. None when no entity is
    configured, when it gives no number, or when its value is outside 0 to 60;
    the last case enters the LATCHED HA.hp_warmup_entity_invalid, which exits
    on the next cycle that is not that case (a valid value, no number, or no
    entity). INSTRUCTION-655: a state that is not a number ('unavailable',
    'unknown', the empty text, other text) enters it too; a read that gives
    no state (a transport fault with no value held, or an entity that Home
    Assistant does not hold) does not, and exits it. The rule of the value
    is source_capabilities.parse_hp_warmup_external, the rule the MQTT
    driver applies to
    control/hp_warmup_minutes. No time limit (owner ruling of 27 November
    2026)."""
    global _HP_WARMUP_INVALID_LATCHED
    from ...pipeline.source_capabilities import parse_hp_warmup_external

    _register_events()
    ann = get_annunciator()
    entity_id = deep_get(config, "entities.hp_warmup_minutes")
    number, state = (_ha_get_warmup_state(config, entity_id) if entity_id
                     else (None, None))
    value = parse_hp_warmup_external(number) if number is not None else None
    if state is not None and value is None:
        ann.entered("HA.hp_warmup_entity_invalid", entity=entity_id, raw=state)
        _HP_WARMUP_INVALID_LATCHED = entity_id
        return None
    if _HP_WARMUP_INVALID_LATCHED is not None:
        ann.exited("HA.hp_warmup_entity_invalid", entity=_HP_WARMUP_INVALID_LATCHED, raw="")
        _HP_WARMUP_INVALID_LATCHED = None
    return value


# =========================================================================
# EXTERNAL SETPOINT RESOLUTION (INSTRUCTION-42A)
# =========================================================================

def resolve_external_setpoints(config: Dict) -> None:
    """Resolve external entity overrides for setpoints that controllers
    read via config.get(). Writes resolved values back into config dict
    so downstream code is unchanged.

    Called once per cycle from HADriver.read_inputs().
    """

    # --- Comfort temperature ---
    # Each of the four setpoints has its own operator key that no per-cycle
    # path writes — pid_target_internal, antifrost_oat_threshold_internal,
    # hp_min_output_kw_internal, overtemp_protection_internal. The resolver
    # reads the operator key live as its internal fallback, the same pattern
    # get_flow_temp_limits() below already uses for the flow limits.
    #
    # INSTRUCTION-356 — driver parity: control.pid_target_entity
    # (entities.pid_target_temperature) is the HA counterpart to the MQTT
    # pid_target_topic. Prefer it when configured; fall back to the legacy
    # external_setpoints.comfort_temp entity (entities.comfort_temp) so installs
    # predating the PID-target field keep working byte-for-byte. The comfort
    # SCHEDULE still overrides this in sensor_controller when a period is active
    # (INSTRUCTION-257) — unchanged, and symmetric with MQTT.
    _pid_target_entity = (config.get("entities", {}) or {}).get("pid_target_temperature", "")
    _comfort_entity_key = (
        "entities.pid_target_temperature" if _pid_target_entity else "entities.comfort_temp"
    )
    comfort_rv = resolve_value(
        config,
        entity_key=_comfort_entity_key,
        internal_key="pid_target_internal",
        default=20.0,
        read_fn=_ha_get_state_held,
    )
    config["comfort_temp"] = safe_float(
        comfort_rv.value,
        20.0,
    )

    # --- Antifrost OAT threshold ---
    antifrost_rv = resolve_value(
        config,
        entity_key="entities.antifrost_oat_threshold",
        internal_key="antifrost_oat_threshold_internal",
        default=7.0,
        read_fn=_ha_get_state_held,
    )
    config.setdefault("antifrost", {})["oat_threshold"] = safe_float(
        antifrost_rv.value,
        7.0,
    )

    # --- Shoulder shutdown threshold (hp_min_output_kw) ---
    # INSTRUCTION-330 precedence: on multi-source installs SSC
    # (_update_backwards_compat) re-stamps hp_min_output_kw from the ACTIVE
    # source each cycle, AFTER this function runs — UNLESS
    # entities.shoulder_threshold is configured, in which case SSC's stamp is
    # gated off and the entity value resolved here owns the floor fleet-wide
    # across source switches (operator-explicit > program). The
    # entity-unavailable case falls back to the operator key below —
    # that remains the operator channel's own fallback, NOT an SSC
    # stamping opportunity (the gate stays closed whenever the entity exists).
    shoulder_rv = resolve_value(
        config,
        entity_key="entities.shoulder_threshold",
        internal_key="hp_min_output_kw_internal",
        default=2.0,
        read_fn=_ha_get_state_held,
    )
    config["hp_min_output_kw"] = safe_float(
        shoulder_rv.value,
        2.0,
    )

    # --- Overtemp protection ---
    overtemp_rv = resolve_value(
        config,
        entity_key="entities.overtemp_protection",
        internal_key="overtemp_protection_internal",
        default=23.0,
        read_fn=_ha_get_state_held,
    )
    config["overtemp_protection"] = safe_float(
        overtemp_rv.value,
        23.0,
    )


def get_flow_temp_limits(config: Dict) -> Tuple[float, float]:
    """Get flow temperature min/max limits from HA entities or internal config."""
    flow_min_rv = resolve_value(
        config,
        entity_key="entities.flow_min_temp",
        internal_key="flow_min_internal",
        default=25.0,
        read_fn=_ha_get_state_held,
    )
    # INSTRUCTION-674 (674-R2) — the last tier is the active source's limits.
    _active_min, _active_max = active_source_flow_limits(config)
    flow_min = safe_float(flow_min_rv.value, config.get("flow_min_internal", _active_min))

    flow_max_rv = resolve_value(
        config,
        entity_key="entities.flow_max_temp",
        internal_key="flow_max_internal",
        default=50.0,
        read_fn=_ha_get_state_held,
    )
    flow_max = safe_float(flow_max_rv.value, config.get("flow_max_internal", _active_max))

    return flow_min, flow_max
