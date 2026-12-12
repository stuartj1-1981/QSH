"""MQTTDriver — direct MQTT broker I/O for QSH.

Implements the IODriver protocol. No Home Assistant dependency.
Reads InputBlock from MQTT topic cache, writes OutputBlock to MQTT topics.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from datetime import timezone
from typing import Any, Dict, List, Optional, Tuple

from ... import clock
from ...forecast.compute import derive_daily_lows
from ...signal_bus import InputBlock, OutputBlock, derive_cooling_active_for_source, normalise_battery_power_kw
from ...api.state import shared_state
from ...events import EventKind, EventSpec, get_annunciator
from ...heat_source_limits import water_temp_in_band
from ...valve_control import (
    get_all_type1_rooms,
    get_all_type2_rooms,
    hydraulic_open_fraction,
    type2_external_readings,
    type2_external_temperature_values,
)
from ...utils import MISSING, note_control_source, resolve_control_enabled
from ...occupancy.comfort_schedule import get_comfort_schedule_store
from .client import MQTTClient, MQTTClientConfig
from ..resolve import ResolvedValue, deep_get, _validate_range
from ..hot_water_payloads import (
    classify_hot_water_payload,
    resolve_hot_water_active,
    HW_STALE_HOLD_DEFAULT_S,
)
from .topic_map import (
    CAPABILITY_FIELDS,
    SYSTEM_INPUT_FIELDS,
    SYSTEM_STRING_INPUT_FIELDS,
    TRV_SETPOINT_READBACK_FIELD,
    TRV_TEMPERATURE_FIELD,
    TopicMap,
    TopicMapping,
    build_topic_map,
    command_topic_for_source,
    configured_control_json_path,
    configured_control_topic,
    control_topic_is_configured,
    evaluate_availability_match,
    extract_json_value,
    get_control_topics,
    parse_payload,
    parse_payload_string,
    parse_timestamp,
    room_temperature_sources,
    _prefixed,
)

logger = logging.getLogger(__name__)

# INSTRUCTION-322B Task 7 — sentinel distinguishing "never published" from a
# legitimate None/absent banner, so the first cycle always publishes.
_UNSET = object()

# INSTRUCTION-427 D3 — a retained-message sensor resurrection sustained across
# this many consecutive IN-PROCESS cycles annunciates (log-only). At the ~30 s
# cycle period this sits above a legitimate reconnect storm and below the
# multi-hour resurrection-harm horizon. The cross-restart nightly-recurrence
# pattern is out of scope (427 F4). Field-tuned (AC5).
RETAINED_RESURRECTION_ALARM_CYCLES = 20

# INSTRUCTION-427 D7 — the PINNED occupancy shadow category (observe-only). An
# on-change occupancy publisher legitimately falls silent for hours; the live
# `default` 90/300 category false-stales it. The shadow ages it as
# valid-until-contradicted: fresh for an hour, unavailable only after a day.
# This is the SHADOW rule only — the live category and grade are unchanged; F1
# owns any live recategorisation.
_OCCUPANCY_SHADOW_FRESH_S = 3600
_OCCUPANCY_SHADOW_UNAVAILABLE_S = 86400


def _is_water_temp_field(field: str) -> bool:
    """INSTRUCTION-611 — the legacy flow and return fields and the per-source
    flow_temp and return_temp slots (heat_source__<name>__<slot>)."""
    if field in ("hp_flow_temp", "hp_return_temp"):
        return True
    return field.startswith("heat_source__") and field.endswith(("__flow_temp", "__return_temp"))


def _admit_mqtt_water_temp(field: str, topic: str, value: float) -> Optional[float]:
    """INSTRUCTION-611 — value when inside HP_WATER_TEMP_BAND_C, else None;
    out of band enters MQTT.hp_water_temp_out_of_band, in band exits it."""
    _register_mqtt_events()
    ann = get_annunciator()
    if water_temp_in_band(value):
        ann.exited("MQTT.hp_water_temp_out_of_band", field=field, topic=topic)
        return value
    ann.entered("MQTT.hp_water_temp_out_of_band", field=field, topic=topic, value=value)
    return None


# INSTRUCTION-221C — register MQTT events. Idempotent for identical specs;
# singleton lookup at use site so test fixtures resetting the annunciator
# do not strand the references.
def _register_mqtt_events() -> None:
    ann = get_annunciator()
    # INSTRUCTION-611 — parity with HA.hp_water_temp_out_of_band: a heat-source
    # flow or return payload outside HP_WATER_TEMP_BAND_C is no reading.
    # Latched per (field, topic); value is diagnostic payload only.
    ann.register(EventSpec(
        name="MQTT.hp_water_temp_out_of_band",
        kind=EventKind.LATCHED,
        payload_fields=("field", "topic", "value"),
        latch_key=("field", "topic"),
        default_level=logging.WARNING,
    ))
    # INSTRUCTION-407 — split the former single control-fault annunciation into
    # two conformance annunciations. A control key that does not resolve to a
    # usable value (omitted from the payload, or present but null) is a cyclic-
    # publish contract violation, reported separately from a present, non-null
    # value that fails to parse. Latched per (topic, json_path); json_path is
    # None for plain-scalar control topics (unique per topic — key still unique).
    ann.register(EventSpec(
        name="MQTT.control_field_absent",
        kind=EventKind.LATCHED,
        payload_fields=("topic", "json_path"),
        latch_key=("topic", "json_path"),
        default_level=logging.WARNING,
    ))
    ann.register(EventSpec(
        name="MQTT.control_payload_invalid",
        kind=EventKind.LATCHED,
        payload_fields=("topic", "json_path", "payload_excerpt"),
        latch_key=("topic", "json_path"),
        default_level=logging.WARNING,
    ))
    # INSTRUCTION-453 — the former per-driver control-enable annunciation is
    # retired. The condition is cross-layer, not MQTT-specific, and is now
    # carried by CONTROL.enable_unresolved, registered at qsh.utils import time
    # with latch_key=("layer",).
    # INSTRUCTION-268 — comfort-temp writeback round-trip verification events.
    ann.register(EventSpec(
        name="COMFORT.writeback_unverified",
        kind=EventKind.LATCHED,
        payload_fields=("wrote", "read", "source", "topic", "elapsed_s", "client_unavailable"),
        latch_key=("topic",),
        default_level=logging.WARNING,
    ))
    ann.register(EventSpec(
        name="COMFORT.writeback_internal_fallback",
        kind=EventKind.OCCURRED,
        payload_fields=("wrote", "read", "elapsed_s", "internal_key"),
        default_level=logging.INFO,
    ))
    # INSTRUCTION-301 — hot_water_active last-valid hold across DHW-source comms
    # loss. LATCHED on held_value; age_s is diagnostic context only.
    ann.register(EventSpec(
        name="MQTT.hot_water_stale_lastvalid",
        kind=EventKind.LATCHED,
        payload_fields=("held_value", "age_s"),
        latch_key=("held_value",),
        default_level=logging.INFO,
    ))
    # INSTRUCTION-332 — outdoor last-valid hold across staleness / parse /
    # comms loss. Mirrors HA.outdoor_stale_lastvalid (sensor_fetcher.py:61-66)
    # with added diagnostics (age_s, reason). Singleton latch (no latch_key);
    # the payload is diagnostic context only (T-33).
    ann.register(EventSpec(
        name="MQTT.outdoor_stale_lastvalid",
        kind=EventKind.LATCHED,
        payload_fields=("temp", "age_s", "reason"),
        default_level=logging.INFO,
    ))
    # Cold-start fallback to 5.0 with no last-valid history available. WARNING
    # because 5.0 is a synthetic value, not a real measurement.
    ann.register(EventSpec(
        name="MQTT.outdoor_stale_no_history",
        kind=EventKind.LATCHED,
        payload_fields=("fallback",),
        default_level=logging.WARNING,
    ))
    # INSTRUCTION-337 — annunciate the two previously-silent outdoor arms.
    # Stale-passthrough: an aged (still parseable, not yet unavailable) reading
    # drives control with has_outdoor=False. INFO — the value is real (if aged),
    # and has_outdoor=False already makes antifrost conservative. Singleton
    # latch; temp is diagnostic context only (T-33).
    ann.register(EventSpec(
        name="MQTT.outdoor_stale_passthrough",
        kind=EventKind.LATCHED,
        payload_fields=("temp",),
        default_level=logging.INFO,
    ))
    # No outdoor_temp mapping declared — the driver holds last-valid or falls
    # back to a synthetic 5.0. WARNING — no outdoor sensor is wired (the
    # condition that pinned OAT at 5.0 below the antifrost threshold, silently,
    # on the MQTT dual-source install). Singleton latch; payload diagnostic only.
    ann.register(EventSpec(
        name="MQTT.outdoor_no_mapping_fallback",
        kind=EventKind.LATCHED,
        payload_fields=("value", "from_last_valid"),
        default_level=logging.WARNING,
    ))
    # INSTRUCTION-460 — the four operator-log calls on the write_outputs
    # per-cycle path become registered, edge-gated annunciations. Each was
    # guarded by a condition rather than an edge, so while the condition held
    # the line repeated every 30 s cycle.
    #
    # A heat-source command names a source absent from config["heat_sources"].
    # Configuration fault: it persists until the config changes, which restarts
    # the add-on, so announce-once-per-process per source and no exit.
    ann.register(EventSpec(
        name="MQTT.dispatch_unknown_source",
        kind=EventKind.LATCHED,
        payload_fields=("source",),
        latch_key=("source",),
        default_level=logging.WARNING,
    ))
    # A manual_state entry is MANUAL with position_pct=None — barred by
    # set_manual's validation (225A Task 1), so this is a contract violation
    # and a code fault. Same lifetime reasoning: fixing it is a code change,
    # which restarts the process. Announce-once-per-process per room, no exit.
    ann.register(EventSpec(
        name="MQTT.manual_state_contract_violation",
        kind=EventKind.LATCHED,
        payload_fields=("room",),
        latch_key=("room",),
        default_level=logging.WARNING,
    ))
    # Membership snapshot of the rooms held in Manual. ON_CHANGE, not LATCHED:
    # the intent is change-detection, and a LATCHED set-valued key goes silent
    # on A -> A+B -> A because the first tuple is still latched. changed()
    # emits on first observation and on every membership transition including
    # the transition to empty. The published counts are deliberately NOT in the
    # payload — continuous variables in an ON_CHANGE payload force re-emission
    # on cycle jitter (CLAUDE.md §"The three event kinds").
    ann.register(EventSpec(
        name="MQTT.manual_override_membership",
        kind=EventKind.ON_CHANGE,
        payload_fields=("rooms",),
        default_level=logging.INFO,
    ))
    # The driver's own alarm on the INSTRUCTION-225A carve-out: an AUTO room's
    # setpoint was published while control_enabled was False — a shadow-mode
    # write. Singleton latch (latch_key=()) gives episode semantics: entered on
    # the first cycle the condition holds, exited on the first cycle it does
    # not, so a later episode alarms again. rooms and count ride as diagnostic
    # payload outside the latch key, so a changing count does not re-emit.
    ann.register(EventSpec(
        name="MQTT.manual_gate_inconsistency",
        kind=EventKind.LATCHED,
        payload_fields=("rooms", "count"),
        default_level=logging.WARNING,
    ))
    # INSTRUCTION-487 — a cache entry for a _resolve_mqtt_control call armed
    # with max_age_s has aged past the TTL and no longer governs; resolution
    # falls back to the internal (config) value. Latched per topic.
    ann.register(EventSpec(
        name="MQTT.control_topic_expired",
        kind=EventKind.LATCHED,
        payload_fields=("topic",),
        latch_key=("topic",),
        default_level=logging.WARNING,
    ))


# INSTRUCTION-268 — writeback round-trip verification tolerance.
# Duplicated from qsh.api.routes.control to avoid a cross-layer import
# (driver should not import from API routes).
WRITEBACK_TOLERANCE_C: float = 0.05

# Tracks availability topics whose payloads have been warned about, to avoid
# log-spam when an upstream publisher keeps sending ambiguous values.
_AVAILABILITY_WARN_ONCE: set[str] = set()


# Signal-quality rank used for best-of resolution when multiple topics map to
# the same sq_key. Lower is better — "good" beats "stale" beats "unavailable".
_SQ_RANK: Dict[str, int] = {"good": 0, "stale": 1, "unavailable": 2}


# Per-room field → signal_quality dict prefix. Keeps room_temp / valve_position /
# occupancy_sensor mappings in distinct sq_key namespaces so a live occupancy
# sensor cannot mask a dead temp sensor (or vice versa).
_ROOM_FIELD_SQ_PREFIX: Dict[str, str] = {
    "room_temp": "room_temps",
    "valve_position": "valve_positions",
    "occupancy_sensor": "occupancy_sensors",
    "window_sensor": "window_sensors",
    "trv_setpoint_readback": "trv_setpoints",  # INSTRUCTION-627B
    "trv_temperature": "trv_temps",  # INSTRUCTION-668B
}


def _sq_key_for(mapping: "TopicMapping") -> str:
    """Derive the signal_quality dict key for a mapping.

    Per-room: "<field_group>.<room>" so occupancy and valve do not pollute
    room_temps. System-level: the field name, matching prior behaviour.
    Unknown per-room fields fall back to a generic "per_room.<field>.<room>"
    so they are still tracked and never collide with the room_temps key.
    """
    if mapping.room:
        prefix = _ROOM_FIELD_SQ_PREFIX.get(mapping.field)
        if prefix:
            return f"{prefix}.{mapping.room}"
        return f"per_room.{mapping.field}.{mapping.room}"
    return mapping.field


def _resolve_signal_quality(
    mapping: TopicMapping,
    cache: Dict[str, Tuple[str, float]],
    staleness_defaults: Dict[str, Dict[str, int]],
    now: float,
    field_last_present_ts: Optional[float] = None,
) -> Tuple[str, Optional[str], Optional[float]]:
    """Resolve (signal_quality, payload_str, timestamp) for a mapping.

    Bridge-agnostic four-step resolution. The first step that returns is
    the answer.

      1. Availability check — if declared and a message has been received.
         Online → "good" (trumps any staleness timer; value payload passed
         through unchanged). Offline → "unavailable" (value payload
         discarded). Ambiguous → fall through.
      2. Last-seen age — if declared and the current value payload contains
         a parseable timestamp at the declared path.
      3. Arrival age — fallback to cached-message arrival age.
      4. Never received — no value entry and no authoritative availability.

    signal_quality is one of "good", "stale", "unavailable".
    payload_str and timestamp are None when no payload is usable this cycle.
    """
    value_entry = cache.get(mapping.topic)
    avail_entry = (
        cache.get(mapping.availability.topic) if mapping.availability else None
    )

    # ── Step 1: availability ───────────────────────────────────────────
    if mapping.availability is not None and avail_entry is not None:
        avail_payload = avail_entry[0]
        result = evaluate_availability_match(
            avail_payload, mapping.availability.online_match
        )
        if result is False:
            # Publisher asserts offline — discard any cached value payload.
            return ("unavailable", None, None)
        if result is True:
            # Publisher asserts online — trust over staleness timers.
            if value_entry is not None:
                return ("good", value_entry[0], value_entry[1])
            return ("good", None, None)
        # result is None → ambiguous: warn once, fall through.
        key = mapping.availability.topic
        if key not in _AVAILABILITY_WARN_ONCE:
            _AVAILABILITY_WARN_ONCE.add(key)
            logger.warning(
                "MQTT availability payload on %s could not be evaluated "
                "against match expression %r: %r",
                mapping.availability.topic,
                mapping.availability.online_match,
                avail_payload,
            )

    # Category threshold lookup — "default" is guaranteed by build_topic_map.
    thresholds = staleness_defaults.get(
        mapping.category, staleness_defaults["default"]
    )
    fresh = thresholds["fresh"]
    unavail = thresholds["unavailable"]

    # ── Step 2: last_seen age ──────────────────────────────────────────
    if mapping.last_seen is not None and value_entry is not None:
        ts_raw = extract_json_value(value_entry[0], mapping.last_seen.json_path)
        ts_last_seen = parse_timestamp(ts_raw, mapping.last_seen.format)
        if ts_last_seen is not None:
            age = now - ts_last_seen
            if age > unavail:
                return ("unavailable", None, None)
            if age > fresh:
                return ("stale", value_entry[0], value_entry[1])
            return ("good", value_entry[0], value_entry[1])
        # fall through to arrival age

    # ── Step 3: arrival age ────────────────────────────────────────────
    if value_entry is not None:
        # INSTRUCTION-359 — clock b when supplied (per-field last-present ts),
        # else clock a (topic arrival). field_last_present_ts <= value_entry[1]
        # by construction, so it only ever ages a field toward staleness — it
        # cannot make a field look fresher than the topic's last message.
        stamp_ts = (
            field_last_present_ts
            if field_last_present_ts is not None
            else value_entry[1]
        )
        age = now - stamp_ts
        if age > unavail:
            return ("unavailable", None, None)
        if age > fresh:
            return ("stale", value_entry[0], value_entry[1])
        return ("good", value_entry[0], value_entry[1])

    # ── Step 4: never received ─────────────────────────────────────────
    return ("unavailable", None, None)


def _shadow_base(topic_prefix: str) -> str:
    """INSTRUCTION-494 — the single falsy-prefix-fallback derivation shared by
    the shadow-topic publishers (write_outputs) and the HA MQTT Discovery
    config publisher (setup). Identical to client.py:103's status-topic
    fallback, so config topic strings and publisher topic strings cannot
    diverge (Task 5's governing invariant)."""
    return topic_prefix if topic_prefix else "qsh"


def _parse_bool_payload(s: str):
    """Parse MQTT boolean payload.  Returns True/False or None on invalid input.

    Accepts: true/false, 1/0, on/off (case-insensitive).
    Contract: never raises.
    """
    lo = s.lower()
    if lo in ("true", "1", "on"):
        return True
    if lo in ("false", "0", "off"):
        return False
    return None


def _validate_mode_string(s: str):
    """INSTRUCTION-487 — heat-source mode payload: 'auto' (case-folded) or an
    exact source name (validated downstream by the controller's invalid_mode
    latch — the driver transports, the controller judges). Never raises."""
    try:
        stripped = str(s).strip()
    except Exception:
        return None
    if not stripped or len(stripped) > 64:
        return None
    return "auto" if stripped.lower() == "auto" else stripped


class MQTTDriver:
    """MQTT implementation of the IODriver protocol."""

    is_realtime = True

    def __init__(self, config: Dict[str, Any]):
        self._config = config
        self._mqtt: Optional[MQTTClient] = None
        self._window_epoch_ts: Optional[float] = None  # INSTRUCTION-604A
        self._topic_map: Optional[TopicMap] = None
        self._cycle_interval = config.get("cycle_interval", 30)
        self._shadow: Dict[str, Any] = {}  # Shadow values (hp_heat_output, hp_mode_state)
        self._prefix: str = config.get("mqtt", {}).get("topic_prefix", "")
        self._last_resolved: Dict[str, Any] = {}  # ResolvedValue per control key, for 36C
        # INSTRUCTION-652 — the live value that read_inputs resolved this
        # cycle; MISSING until the first read.
        self._resolved_control_enabled = MISSING

        # Per-sq_key last observed signal_quality. Seeded on first observation
        # (no log emitted for the seed); transitions thereafter log exactly once.
        self._previous_signal_quality: Dict[str, str] = {}

        # Per-sq_key last-logged multi-source conflict signature.  Keyed by
        # f"_conflict_{sq_key}"; value is the sorted (topic, quality) tuple.
        # Prevents repeating the same conflict log every cycle — logs once
        # on change, clears on agreement so a future disagreement re-fires.
        self._prev_sq_conflicts: Dict[str, tuple] = {}

        # One-shot latch for the comfort_temp startup audit log.  See
        # INSTRUCTION-105 — makes it trivially auditable on restart whether
        # the resolved comfort temp came from the MQTT cache or the internal
        # fallback (pid_target_internal).
        self._comfort_startup_logged: bool = False

        # INSTRUCTION-268 — set True when writeback deadline expires without
        # broker-sourced confirmation. Surfaced on CycleSnapshot via
        # state.py's getattr chain.
        self.comfort_temp_writeback_unverified: bool = False

        # INSTRUCTION-231B V2 — tracks the emitter stem of the most-recent
        # fresh-winning candidate per room for multi-emitter valve_position
        # resolution. Used in read_inputs' all-stale recovery branch to
        # mirror HA driver 231A's _last_winning_entity_per_room semantic.
        # Without this, the all-stale branch could walk backward in time
        # when the winning emitter changed between fresh cycles (V1 HIGH-1).
        # Instance-scoped because MQTTDriver is an instantiated class;
        # natural per-test isolation via fresh MQTTDriver(cfg) construction.
        self._last_winning_emitter_per_room: Dict[str, str] = {}

        # INSTRUCTION-301 — last-valid hold for hot_water_active across DHW-
        # source comms loss. Holds the last live-resolved value for a bounded
        # window when every source goes non-live, rather than collapsing to
        # False mid-DHW. Instance-scoped (per MQTTDriver); naturally isolated
        # per test via fresh MQTTDriver(cfg) construction.
        self._hw_last_valid_value: Optional[bool] = None
        self._hw_last_valid_ts: Optional[float] = None

        # INSTRUCTION-332 — last-valid hold for outdoor_temp across staleness /
        # parse / comms loss. Unbounded hold, exact HA-path parity (owner
        # decision 11 June 2026). Without it a no-candidate cycle collapses to a
        # synthetic 5.0 indistinguishable downstream from a real reading.
        # Instance-scoped (per MQTTDriver); naturally isolated per test.
        self._outdoor_last_valid: Optional[float] = None
        self._outdoor_last_valid_ts: Optional[float] = None

        # INSTRUCTION-359 — clock b: per-field "last present" timestamp for shared
        # on-change topics. Keyed by (topic, json_path) — NOT sq_key — so a fresh
        # source never masks a stale sibling on a multi-source field. Maps to the
        # arrival ts of the most recent payload in which the field's key was present
        # (incl. present-but-non-numeric; "present" means key-exists). Drives the
        # GENERAL signal_quality (Task 3). The outdoor reason gate does NOT use it
        # (Task 5 runs on clocks a + c). Cycle-sampled; <= one-cycle lag, immaterial
        # vs minute-scale thresholds. Instance-scoped; naturally isolated per test.
        self._field_last_present_ts: Dict[Tuple[str, Optional[str]], float] = {}

        # INSTRUCTION-427 D3 — retained-resurrection observability (process-scope,
        # in-process; ING-1). Per-sq_key run of consecutive cycles where the live
        # grade is "good" while the retained-aware shadow grade is stale/unavail;
        # the annunciation latch fires once per sustained run. Last freshness
        # record per sq_key is the process-scope observable.
        self._retained_bypass_run: Dict[str, int] = {}
        self._retained_resurrection_annunciated: set = set()
        self._last_retained_freshness: Dict[str, dict] = {}
        # INSTRUCTION-427 D4/D7/D6 — sibling observe-only streams (process-scope).
        # availability-age shadow (D4), occupancy arrival-age shadow (D7), and the
        # per-cycle capability-stale count (D6, MQTT-only). None changes a returned
        # grade, occupancy mode, or has_live_* flag.
        self._last_availability_freshness: Dict[str, dict] = {}
        self._last_occupancy_freshness: Dict[str, dict] = {}
        self._last_capability_stale_basis: dict = {}

        # INSTRUCTION-329 D1 — last-published value for the retained
        # status/active_source annunciation topic. None → first cycle always
        # publishes; subsequent cycles publish only on change. Instance-scoped
        # (per MQTTDriver), naturally isolated per test.
        self._last_published_active_source: Optional[str] = None

        # INSTRUCTION-322B Task 7 — last-published greenfield swarm-state topics
        # (qsh/swarm/state/quarantine_banner + dormancy_countdown). Sentinel
        # objects (not None) so the first cycle publishes even a None/absent
        # banner, and the retained countdown is cleared (L-3) on the first
        # dormancy-active cycle. Instance-scoped, naturally isolated per test.
        self._last_published_swarm_banner: Any = _UNSET
        self._last_published_dormancy_countdown: Any = _UNSET

        rooms = config.get("rooms", {})
        if not rooms:
            raise ValueError("MQTTDriver: config['rooms'] is empty — need at least one room")
        self._rooms = list(rooms.keys())

    # ── IODriver protocol ──────────────────────────────────────────────

    def setup(self, config: Dict) -> Dict[str, Any]:
        """Connect to MQTT broker, subscribe to all input topics."""
        mqtt_cfg = config.get("mqtt", {})

        client_config = MQTTClientConfig(
            broker=mqtt_cfg.get("broker", "localhost"),
            port=mqtt_cfg.get("port", 1883),
            username=mqtt_cfg.get("username", ""),
            password=mqtt_cfg.get("password", ""),
            tls=mqtt_cfg.get("tls", False),
            client_id=mqtt_cfg.get("client_id", "qsh"),
            keepalive=mqtt_cfg.get("keepalive", 60),
            topic_prefix=mqtt_cfg.get("topic_prefix", ""),
        )

        self._prefix = mqtt_cfg.get("topic_prefix", "")
        self._topic_map = build_topic_map(config)
        self._log_multi_source_advisory()
        self._window_epoch_ts = clock.now()  # INSTRUCTION-604A — the age basis with no live message
        self._mqtt = MQTTClient(client_config)
        self._mqtt.connect()

        # Subscribe to sensor input topics + away topic (from topic_map)
        # plus all control topics (from get_control_topics).  Prefix is
        # applied here so the broker receives fully-qualified topic strings.
        control_topics = [
            _prefixed(self._prefix, t) for t in get_control_topics(config)
        ]
        all_topics = list(dict.fromkeys(self._topic_map.subscribe_topics + control_topics))

        # INSTRUCTION-220C — include forecast topic in subscription set.
        # Inline extension of all_topics rather than topic_map registration:
        # topic_map services InputBlock-bound topics only (per topic_map module
        # docstring scope clarification); forecast is subscribe-only (not
        # InputBlock-bound — consumed via ctx.forecast_state by
        # ForecastController after 220D wires the Protocol).
        forecast_topic = (
            config.get("entities", {}).get("forecast_mqtt_topic", "").strip()
        )
        if forecast_topic:
            full_forecast_topic = (
                _prefixed(self._prefix, forecast_topic) if self._prefix else forecast_topic
            )
            if full_forecast_topic not in all_topics:
                all_topics.append(full_forecast_topic)
            logger.info(
                "MQTT forecast: subscribing to %s (configured via mqtt.inputs.forecast.topic)",
                full_forecast_topic,
            )

            # INSTRUCTION-474 Task 3 — sibling optional daily-summary topic,
            # same base name + "_daily" suffix, mirroring
            # MQTTForecastProvider._full_daily_topic construction.
            daily_forecast_topic = f"{forecast_topic}_daily"
            full_daily_forecast_topic = (
                _prefixed(self._prefix, daily_forecast_topic)
                if self._prefix else daily_forecast_topic
            )
            if full_daily_forecast_topic not in all_topics:
                all_topics.append(full_daily_forecast_topic)

        # INSTRUCTION-374A — register mapped (topic, json_path) for message-time
        # presence/value tracking. Must precede subscribe so the ledger is armed
        # before the first message arrives. json_path None for plain mappings.
        _field_paths: Dict[str, List[Optional[str]]] = {}
        for _m in self._topic_map.input_mappings:
            _jp = _m.json_path if _m.payload_format == "json" else None
            _field_paths.setdefault(_m.topic, [])
            if _jp not in _field_paths[_m.topic]:
                _field_paths[_m.topic].append(_jp)
        self._mqtt.register_field_paths(_field_paths)

        self._mqtt.subscribe(all_topics)

        logger.info(
            "MQTTDriver: connected, subscribed to %d topics (%d control)",
            len(all_topics),
            len(control_topics),
        )

        # Dual-publish deprecation warning (36C Task 8)
        if config.get("mqtt_legacy_shadow_topics", True) and config.get("publish_mqtt_shadow", True):
            logger.warning(
                "Publishing MQTT shadow topics in both legacy (input_number.qsh_total_demand) "
                "and clean (total_demand) formats. Set mqtt_legacy_shadow_topics: false in "
                "qsh.yaml to disable legacy topics. Legacy topics will be removed in the "
                "next major version."
            )

        # INSTRUCTION-494 Task 5(b)/(c) — HA MQTT Discovery configs for the
        # two telemetry entities. Retained, published once at setup (not a
        # per-cycle publish).
        self._publish_ha_discovery(config)

        # INSTRUCTION-225B — boot-time AUTO-on-restart contract log.
        from qsh import manual_state
        manual_state.init(config)
        _direct_count = len(manual_state.configured_direct_rooms(config))
        if _direct_count > 0:
            logger.info(
                "manual_state (mqtt): %d direct TRVs configured; all start in AUTO on restart "
                "(transient state, INSTRUCTION-225 V2)",
                _direct_count,
            )

        return {"prev_mode": "heat"}

    def _publish_ha_discovery(self, config: Dict) -> None:
        """INSTRUCTION-494 Task 5(b)/(c) — retained HA MQTT Discovery configs
        for sensor.qsh_operating_state / sensor.qsh_heat_demand, published
        over the already-retained shadow topics.

        `mqtt_discovery` and `publish_mqtt_shadow` (both default True) gate
        entity presence: when either resolves false — no data would back the
        entities without publish_mqtt_shadow — empty retained payloads are
        published to both config topics instead, removing the entities from
        HA (assessment R3).

        The node/object-id segment is sanitised to HA's discovery-topic
        charset `[a-zA-Z0-9_-]+`; any other character (`/`, `.`, space — all
        MQTT-legal in topic_prefix) is dropped silently by HA's matcher and
        the entity never appears otherwise (the F-i2 failure mode).
        Substitution can in principle collide two exotic prefixes on one
        broker (`a/b` and `a_b` both sanitise to `a_b`); accepted as a
        residual — co-broker QSH installs are prefix-distinct in practice,
        and refusing discovery instead would break the zero-configuration
        promise. The sanitised form is used for the discovery topic path,
        `unique_id` and `device.identifiers` only; `state_topic`,
        `availability_topic` and `json_attributes_topic` are payload
        *values* and keep the raw `base` — derived via the same
        `_shadow_base` the shadow-topic publishers use, so config topic
        strings and publisher topic strings cannot diverge.
        """
        discovery_prefix = config.get("mqtt_discovery_prefix", "homeassistant")
        base = _shadow_base(self._prefix)
        node_id = re.sub(r"[^a-zA-Z0-9_-]", "_", "qsh_" + base)

        operating_state_topic = f"{discovery_prefix}/sensor/{node_id}/operating_state/config"
        heat_demand_topic = f"{discovery_prefix}/sensor/{node_id}/heat_demand/config"

        discovery_enabled = config.get("publish_mqtt_shadow", True) and config.get(
            "mqtt_discovery", True
        )

        if not discovery_enabled:
            self._mqtt.publish(operating_state_topic, "", retain=True)
            self._mqtt.publish(heat_demand_topic, "", retain=True)
            return

        device = {
            "identifiers": [node_id],
            "name": "QSH",
            "manufacturer": "Quantum Swarm Heating",
        }
        availability_topic = f"{base}/status"

        operating_state_config = {
            "name": "QSH Operating State",
            "unique_id": f"{node_id}_operating_state",
            "object_id": "qsh_operating_state",
            "state_topic": f"{base}/shadow/operating_state_code",
            "availability_topic": availability_topic,
            "icon": "mdi:heat-pump-outline",
            "device": device,
            "json_attributes_topic": f"{base}/shadow/operating_state_attributes",
        }
        heat_demand_config = {
            "name": "QSH Heat Demand",
            "unique_id": f"{node_id}_heat_demand",
            "object_id": "qsh_heat_demand",
            "state_topic": f"{base}/shadow/total_demand",
            "availability_topic": availability_topic,
            "icon": "mdi:radiator",
            "device": device,
            "unit_of_measurement": "kW",
            "state_class": "measurement",
        }
        self._mqtt.publish(
            operating_state_topic, json.dumps(operating_state_config), retain=True
        )
        self._mqtt.publish(
            heat_demand_topic, json.dumps(heat_demand_config), retain=True
        )

    def teardown(self, controllers: List) -> None:
        """Graceful shutdown — save state, publish safe mode, disconnect."""
        try:
            from ...pipeline import save_pipeline_state
            save_pipeline_state(controllers)
        except Exception as e:
            logger.error("MQTTDriver: failed to save state on shutdown: %s", e)

        if self._mqtt and self._topic_map:
            # Publish mode "off" to the shared mode topic (existing safe state).
            for om in self._topic_map.output_mappings:
                if om.field == "applied_mode":
                    self._mqtt.publish(om.topic, "off")
                    break

            # 329 Task 5 — all-off is unambiguous and safe at shutdown: publish
            # "off" to every configured per-source flow_control.mode_topic and
            # every source's command topic, so no per-source topic retains a
            # stale "heat" after the process exits.
            _config = getattr(self, "_config", {}) or {}
            _prefix = _config.get("mqtt", {}).get("topic_prefix", "")
            _cmd_default_prefix = (
                f"{_prefix}/heat_source" if _prefix else "qsh/heat_source"
            )
            for _src in _config.get("heat_sources", []) or []:
                _src_mode = (_src.get("flow_control") or {}).get("mode_topic")
                if _src_mode:
                    self._mqtt.publish(_src_mode, "off")
                self._mqtt.publish(
                    command_topic_for_source(
                        _src, default_prefix=_cmd_default_prefix,
                    ),
                    "off",
                )

        if self._mqtt:
            self._mqtt.disconnect()

    def _resolve_mqtt_control(
        self,
        cache: Dict,
        topic_suffix: str,
        internal_key: str,
        default: Any,
        validate=None,
        *,
        json_path: Optional[str] = None,
        max_age_s: Optional[float] = None,
        topic_is_operator_configured: bool = False,
    ) -> ResolvedValue:
        """Read from auto-subscribed MQTT control topic cache, fall back to internal value.

        Args:
            cache:        Snapshot from get_cache_snapshot() — taken once per cycle.
            topic_suffix: Control topic without prefix, e.g. "control/flow_min".
            internal_key: Dot-notation key in config for the internal fallback
                          (uses deep_get so nested keys work).
            default:      Value when both MQTT cache and internal key are absent.
            validate:     Optional callable(raw_str) -> typed_value or None.
                          Contract: MUST never raise.  Returns None on invalid input.
            json_path:    Optional dot-path (INSTRUCTION-353A). When set, the
                          cached payload is decoded via extract_json_value before
                          validation; a parse failure or path miss yields a None
                          candidate, which takes the invalid-payload branch
                          identically to a failed scalar validation. Blank/None ⇒
                          plain-scalar behaviour (byte-identical to pre-353A).
            max_age_s:    INSTRUCTION-487 — optional TTL, in seconds, on the
                          cache entry's age. None (default) disables the check
                          and this parameter has zero effect on any existing
                          call site (OB-06). When set and a cache entry is
                          present but older than max_age_s, the entry is
                          treated as absent (falls through to the internal
                          fallback) and MQTT.control_topic_expired is latched
                          for this topic; a present, within-age entry exits
                          the latch. The annunciator is untouched when
                          max_age_s is None.
            topic_is_operator_configured: INSTRUCTION-550 T3(b) — True when
                          the operator has configured this topic explicitly
                          (control_topic_is_configured). On a cold cache
                          (entry is None), an operator-configured topic is
                          still reported in external_id, rather than being
                          collapsed to None as though nothing were bound.
                          Defaults to False, which preserves pre-550 byte-
                          for-byte behaviour at every call site that does not
                          pass it (OB-03).

        Returns:
            ResolvedValue with source="external" when MQTT cache hit+valid,
            source="internal" otherwise.
        """
        _register_mqtt_events()
        ann = get_annunciator()
        full_topic = _prefixed(self._prefix, topic_suffix)
        entry = cache.get(full_topic)
        if max_age_s is not None and entry is not None and (clock.now() - entry[1]) > max_age_s:
            ann.entered("MQTT.control_topic_expired", topic=full_topic)
            entry = None
        elif max_age_s is not None and entry is not None:
            ann.exited("MQTT.control_topic_expired", topic=full_topic)
        if entry is not None:
            raw_str = entry[0]  # (payload_str, timestamp)
            if json_path:
                leaf = extract_json_value(raw_str, json_path)
                candidate = None if leaf is None else str(leaf)
            else:
                candidate = raw_str
            if candidate is None:
                # Control key does not resolve to a usable value: omitted from an
                # otherwise-present payload, OR present but null (extract_json_value
                # returns None for both — INSTRUCTION-407 classes both as ABSENT).
                # Distinct from a present, non-null value that fails to parse. The
                # value still falls back to internal below (behaviour unchanged).
                typed = None
                _absent = True
            else:
                typed = validate(candidate) if validate is not None else candidate
                _absent = False
            if typed is not None:
                # Resolved — clear both fault latches for this (topic, json_path).
                # Per H5: only a positive validator-success exits the latch;
                # cache-absent (handled below by the `entry is not None` gate)
                # does NOT.
                ann.exited("MQTT.control_field_absent", topic=full_topic, json_path=json_path)
                ann.exited("MQTT.control_payload_invalid", topic=full_topic, json_path=json_path)
                return ResolvedValue(
                    value=typed,
                    source="external",
                    external_id=full_topic,
                    external_raw=raw_str,
                )
            elif _absent:
                ann.entered("MQTT.control_field_absent", topic=full_topic, json_path=json_path)
                ann.exited("MQTT.control_payload_invalid", topic=full_topic, json_path=json_path)
            else:
                payload_excerpt = raw_str[:64] if raw_str else ""
                ann.entered(
                    "MQTT.control_payload_invalid",
                    topic=full_topic, json_path=json_path, payload_excerpt=payload_excerpt,
                )
                ann.exited("MQTT.control_field_absent", topic=full_topic, json_path=json_path)
        # Cache-absent, or key absent/invalid — fall through to internal fallback
        # via deep_get (value resolution UNCHANGED; only annunciation split above).
        # NB: cache-absent intentionally does NOT exit any latch (H5):
        # "no information available" is not "known resolved".
        internal = deep_get(self._config, internal_key, default)
        return ResolvedValue(
            value=internal,
            source="internal",
            external_id=full_topic if (entry is not None or topic_is_operator_configured) else None,
            external_raw=None,
        )

    def _verify_pending_writeback(self, comfort_temp_rv, now: float) -> None:
        """INSTRUCTION-268 — write-and-readback verification for comfort_temp.

        Three-outcome decision tree:
          1. Matched + external source   -> clear pending, exit latch.
          2. Matched + internal source    -> clear pending, log fallback.
          3. Deadline expired, no match   -> enter latch, set unverified flag.

        If no pending writeback exists, this is a no-op.
        """
        pw = shared_state.get_pending_writeback("comfort_temp")
        if pw is None:
            return

        _register_mqtt_events()
        ann = get_annunciator()

        matched = abs(comfort_temp_rv.value - pw.value) <= WRITEBACK_TOLERANCE_C
        is_external = comfort_temp_rv.source == "external"
        expired = now >= pw.deadline

        if matched and is_external:
            # Outcome 1: broker echoed the write back. Round-trip confirmed.
            shared_state.clear_pending_writeback("comfort_temp")
            ann.exited("COMFORT.writeback_unverified", topic=pw.key)
            self.comfort_temp_writeback_unverified = False
        elif matched and not is_external:
            # Outcome 2: value matches but came from internal fallback, not
            # the broker. Clear pending (the value is correct) but log that
            # the broker path was not the source.
            shared_state.clear_pending_writeback("comfort_temp")
            ann.occurred(
                "COMFORT.writeback_internal_fallback",
                wrote=round(float(pw.value), 1),
                read=round(float(comfort_temp_rv.value), 1),
                elapsed_s=round(now - pw.written_at, 1),
                internal_key="pid_target_internal",
            )
        elif expired:
            # Outcome 3: deadline expired without a broker-sourced match.
            # Terminal hard-failure transition.
            ann.entered(
                "COMFORT.writeback_unverified",
                wrote=round(float(pw.value), 1),
                read=round(float(comfort_temp_rv.value), 1),
                source=comfort_temp_rv.source,
                topic=pw.key,
                elapsed_s=round(now - pw.written_at, 1),
                client_unavailable=pw.client_unavailable,
            )
            self.comfort_temp_writeback_unverified = True
            shared_state.clear_pending_writeback("comfort_temp")
        # else: no match yet, within deadline — do nothing, check next cycle.

    def _log_multi_source_advisory(self) -> None:
        """Log once at setup when multiple topics map to the same sq_key.

        Bounded by the number of configured rooms/system fields, so a
        single INFO line per multi-source key is an acceptable startup
        cost. See INSTRUCTION-107.
        """
        tm = self._topic_map
        if not tm:
            return
        key_topics: Dict[str, List[str]] = {}
        for mapping in tm.input_mappings:
            sq_key = _sq_key_for(mapping)
            key_topics.setdefault(sq_key, []).append(mapping.topic)
        multi = {k: v for k, v in key_topics.items() if len(v) > 1}
        for sq_key, topics in multi.items():
            logger.info(
                "MQTT multi-source: %s has %d topics (%s) — "
                "will use best-of signal quality resolution",
                sq_key, len(topics), ", ".join(topics),
            )

    def _log_signal_quality_transition(
        self,
        sq_key: str,
        mapping: TopicMapping,
        new_quality: str,
        cache: Dict[str, Tuple[str, float]],
        staleness_defaults: Dict[str, Dict[str, int]],
        now: float,
    ) -> None:
        """Emit exactly one log line on a signal_quality transition.

        Seeding (first observation) does not log. Repeat readings do not log.
        Good transitions are INFO; stale/unavailable transitions are WARNING.
        """
        previous = self._previous_signal_quality.get(sq_key)
        if previous is None:
            self._previous_signal_quality[sq_key] = new_quality
            return
        if previous == new_quality:
            return

        thresholds = staleness_defaults.get(
            mapping.category, staleness_defaults["default"]
        )
        # INSTRUCTION-374A (closes 360 symptom 2) — report the clock-b age the
        # decision actually used, not the clock-a topic-arrival age. Falls back
        # to clock a, then "never", when clock b is unavailable.
        _cb = self._field_last_present_ts.get((mapping.topic, mapping.json_path))
        value_entry = cache.get(mapping.topic)
        if _cb is not None:
            age_s: Optional[float] = now - _cb
        elif value_entry is not None:
            age_s = now - value_entry[1]
        else:
            age_s = None
        age_str = f"{age_s:.0f}s" if age_s is not None else "never"

        level = logging.INFO if new_quality == "good" else logging.WARNING
        logger.log(
            level,
            "MQTT signal_quality %s: %s → %s "
            # INSTRUCTION-627B — %s for the two thresholds: the category
            # `setpoint` has math.inf, which %d cannot format.
            "(topic=%s category=%s age=%s fresh=%ss unavailable=%ss)",
            sq_key,
            previous,
            new_quality,
            mapping.topic,
            mapping.category,
            age_str,
            thresholds["fresh"],
            thresholds["unavailable"],
        )
        self._previous_signal_quality[sq_key] = new_quality

    def _window_age_basis(
        self,
        topic: str,
        cache: Dict[str, Tuple[str, float]],
        field_ts: Optional[float],
    ) -> Optional[float]:
        """INSTRUCTION-604A — the age basis of a window contact.

        A broker replay of a retained message re-stamps the cache
        (client.py _on_message), so a contact aged on that stamp never ages
        (the INSTRUCTION-427 D3 class). A window contact ages on its last
        live (retain False) message in this process or, with none, on the
        time this driver connected. The basis is never later than the stamp
        of the pin, so it only ages a contact. Other fields are not passed
        here; 427 F1 owns their cutover.
        """
        entry = cache.get(topic)
        if entry is None:
            return field_ts
        stamp = field_ts if field_ts is not None else entry[1]
        genuine = self._mqtt.last_genuine_ts(topic) if self._mqtt else None
        basis = genuine if isinstance(genuine, (int, float)) else self._window_epoch_ts
        if not isinstance(basis, (int, float)):
            return stamp
        return min(stamp, float(basis))

    def _observe_retained_shadow(
        self, mapping, sq_key, live_grade, staleness_defaults, now,
    ) -> None:
        """INSTRUCTION-427 D3 — compute the retained-aware shadow grade and
        maintain the in-process resurrection run + annunciation. Observe-only:
        NEVER changes the returned signal-quality grade. Ages on the last
        GENUINE (retain==False) publish rather than the retained-replay arrival.
        """
        try:
            genuine_ts = (
                self._mqtt.last_genuine_ts(mapping.topic) if self._mqtt else None
            )
            retained_origin = (
                self._mqtt.last_delivery_retained(mapping.topic)
                if self._mqtt else False
            )
            thresholds = staleness_defaults.get(
                mapping.category, staleness_defaults["default"]
            )
            if genuine_ts is None:
                # No age basis in-process → shadow follows the live grade.
                shadow_grade = live_grade
                genuine_age = None
            else:
                genuine_age = now - genuine_ts
                if genuine_age > thresholds["unavailable"]:
                    shadow_grade = "unavailable"
                elif genuine_age > thresholds["fresh"]:
                    shadow_grade = "stale"
                else:
                    shadow_grade = "good"
            self._last_retained_freshness[sq_key] = {
                "live_grade": live_grade,
                "shadow_grade": shadow_grade,
                "age_basis_s": genuine_age,
                "retained_origin": retained_origin,
            }
            if live_grade == "good" and shadow_grade in ("stale", "unavailable"):
                run = self._retained_bypass_run.get(sq_key, 0) + 1
                self._retained_bypass_run[sq_key] = run
                if (run > RETAINED_RESURRECTION_ALARM_CYCLES
                        and sq_key not in self._retained_resurrection_annunciated):
                    logger.warning(
                        "MQTT INSTRUCTION-427: '%s' reads 'good' via a RETAINED "
                        "replay while its last genuine publish is %.0fs old "
                        "(in-process reconnect resurrection) — the grade is "
                        "masking a dead sensor (observe-only)",
                        sq_key, genuine_age or 0.0,
                    )
                    self._retained_resurrection_annunciated.add(sq_key)
            else:
                # A genuine/fresh reading resets the run and the annunciation latch.
                self._retained_bypass_run[sq_key] = 0
                self._retained_resurrection_annunciated.discard(sq_key)
        except Exception:  # noqa: BLE001 — observe-only, never fail ingestion
            pass

    def _observe_availability_age_shadow(
        self, mapping, sq_key, live_grade, staleness_defaults, now, cache,
    ) -> None:
        """INSTRUCTION-427 D4 — availability-age shadow (observe-only). When the
        publisher asserts online (Step 1 short-circuits to 'good' with NO age
        check), compute what the grade WOULD be if the availability assertion
        itself were aged against the category unavailable threshold. Emits
        availability_freshness unconditionally for every mapping carrying an
        availability topic. NEVER changes the returned Step-1 grade. Reuses the
        pre-existing category threshold (no new constant)."""
        try:
            avail = getattr(mapping, "availability", None)
            if avail is None:
                return
            avail_entry = cache.get(avail.topic)
            thresholds = staleness_defaults.get(
                mapping.category, staleness_defaults["default"]
            )
            if avail_entry is None:
                assertion_age = None
                shadow_grade = live_grade
            else:
                assertion_age = now - avail_entry[1]
                if assertion_age > thresholds["unavailable"]:
                    shadow_grade = "unavailable"
                elif assertion_age > thresholds["fresh"]:
                    shadow_grade = "stale"
                else:
                    shadow_grade = live_grade
            self._last_availability_freshness[sq_key] = {
                "live_grade": live_grade,
                "shadow_grade": shadow_grade,
                "age_basis_s": assertion_age,
                "assertion_age_s": assertion_age,
            }
        except Exception:  # noqa: BLE001 — observe-only, never fail ingestion
            pass

    def _observe_occupancy_arrival_age_shadow(
        self, mapping, sq_key, live_grade, now, cache,
    ) -> None:
        """INSTRUCTION-427 D7 — occupancy arrival-age shadow (observe-only). An
        on-change occupancy publisher false-stales under the live `default`
        90/300 category after any quiet spell. Under a PINNED observe-only shadow
        category (fresh 3600 / unavailable 86400, valid-until-contradicted) the
        last-known boolean is still fresh. Emits occupancy_freshness with
        quiet_time_s and the grade pair. NEVER changes the live category,
        occupancy_sensor_states, or _room_fallback."""
        try:
            if mapping.field != "occupancy_sensor":
                return
            entry = cache.get(mapping.topic)
            if entry is None:
                quiet_time = None
                shadow_grade = live_grade
            else:
                quiet_time = now - entry[1]
                # Pinned shadow category — valid-until-contradicted.
                if quiet_time > _OCCUPANCY_SHADOW_UNAVAILABLE_S:
                    shadow_grade = "unavailable"
                else:
                    shadow_grade = "good"
            self._last_occupancy_freshness[sq_key] = {
                "live_grade": live_grade,
                "shadow_grade": shadow_grade,
                "age_basis_s": quiet_time,
                "quiet_time_s": quiet_time,
            }
        except Exception:  # noqa: BLE001 — observe-only, never fail ingestion
            pass

    def read_inputs(self, config: Dict) -> InputBlock:
        """Build InputBlock from MQTT topic cache."""
        now = clock.now()
        cache = self._mqtt.get_cache_snapshot() if self._mqtt else {}
        tm = self._topic_map
        # Keep _config in sync with the config passed in (may differ on first call)
        self._config = config

        # ── Map cached values → InputBlock fields ──
        room_temps: Dict[str, float] = {}
        independent_sensors: Dict[str, float] = {}
        # INSTRUCTION-591 — the subset of independent_sensors whose best-ranked
        # candidate is graded "good" and finite. Declared here (not inside the
        # `if tm:` block below) so a topic map of None still gives a (empty)
        # dict rather than a NameError at the InputBlock build.
        fresh_room_temps: Dict[str, float] = {}
        valve_positions: Dict[str, float] = {}
        # INSTRUCTION-224C — per-emitter valve readings. Outer key: room.
        # Inner key: emitter stem from _mqtt_emitter_stem(topic). Aggregate
        # in valve_positions is recomputed as mean after the message loop.
        valve_positions_per_emitter: Dict[str, Dict[str, float]] = {}
        occupancy_sensor_states: Dict[str, str] = {}
        window_sensor_states: Dict[str, str] = {}  # INSTRUCTION-604A
        # INSTRUCTION-627B — the TRV setpoint readbacks of each room, in
        # declaration order; the room value is their mean after the loop.
        trv_setpoint_readbacks: Dict[str, List[float]] = {}
        # INSTRUCTION-668B — the temperatures that the TRVs of each room read
        # at their heads; the room value is their mean after the loop.
        trv_temperatures: Dict[str, List[float]] = {}
        signal_quality: Dict[str, str] = {}
        # INSTRUCTION-427 D1/D6 — per-key freshness provenance carried onto the
        # InputBlock this cycle (live_grade/shadow_grade/age_basis_s/
        # retained_origin). Populated in the mapping loop from the D3 retained
        # shadow; read at the estimator boundary by ThermalController (D6).
        signal_freshness: Dict[str, dict] = {}
        # INSTRUCTION-427 D6 — per-cycle set of capability flags held True on a
        # shadow-stale contributor (MQTT-only). Finalised into
        # self._last_capability_stale_basis after the mapping loop.
        _capability_stale_flags: set = set()
        capabilities: Dict[str, bool] = {}

        # Normalise boolean-ish MQTT payloads to "on"/"off"
        _ON_PAYLOADS = {"true", "1", "on"}
        _OFF_PAYLOADS = {"false", "0", "off"}
        # INSTRUCTION-604A — window contact payloads: the boolean words plus
        # "open" and "closed". mapping.invert swaps the two results.
        _WINDOW_OPEN_PAYLOADS = _ON_PAYLOADS | {"open"}
        _WINDOW_CLOSED_PAYLOADS = _OFF_PAYLOADS | {"closed"}

        # System-level fields with defaults from InputBlock
        system_values: Dict[str, float] = {}
        system_value_quality: Dict[str, str] = {}  # INSTRUCTION-653B — the grade of each value
        hot_water_active: bool = False  # overridden below if the topic is configured and has a live payload
        hw_active_value: Optional[bool] = None
        hw_active_live: bool = False
        hw_boolean_value: Optional[bool] = None
        hw_boolean_live: bool = False
        # INSTRUCTION-364 — optional cooling-status topic, classified on/off.
        cooling_active_value: Optional[bool] = None
        # INSTRUCTION-631B — the raw declared defrost state; None with no
        # reading this cycle.
        defrost_declared_value: Optional[str] = None

        if tm:
            staleness_defaults = tm.staleness_defaults

            # INSTRUCTION-374A — clock b from the message-time ledger (replaces
            # the 359 cycle-sampled pre-pass, which lost fields overwritten by a
            # partial before the cycle sampled them). Projected wholesale into
            # _field_last_present_ts (consumed unchanged at Step 3 / the logger).
            # The ledger is monotonic (entries are never deleted; ts only moves
            # forward), so a wholesale rebuild each cycle is correct. A non-dict
            # snapshot — driver without a live client, or a test double that does
            # not stub get_field_ledger_snapshot — normalises to {}, leaving each
            # field's clock b absent so Step 3 falls back per-field to clock a
            # (value_entry[1]); for any field present in the cached payload that
            # equals clock b, so cache-only unit mocks are unaffected. Mirrors the
            # isinstance(dict) guard 374B uses (A-D1b: single, aligned treatment).
            _ledger_snap = (
                self._mqtt.get_field_ledger_snapshot() if self._mqtt else {}
            )
            if not isinstance(_ledger_snap, dict):
                _ledger_snap = {}
            self._field_last_present_ts = {
                k: ts for k, (_leaf, ts) in _ledger_snap.items()
            }

            # Pass 1 — accumulate candidates per sq_key / per destination.
            # Multiple topics may map to the same sq_key (e.g. a primary and
            # backup room sensor). We gather every contributing topic here
            # and resolve best-of below.
            _sq_candidates: Dict[
                str, List[Tuple[str, Optional[str], TopicMapping]]
            ] = {}
            _room_temp_candidates: Dict[
                str, List[Tuple[float, str, TopicMapping]]
            ] = {}
            _system_value_candidates: Dict[
                str, List[Tuple[float, str, TopicMapping]]
            ] = {}
            # INSTRUCTION-231B — valve_position candidates per room, in
            # declaration order, with quality so the post-loop resolution
            # step can apply the first-fresh-in-declaration-order rule
            # (parent INSTRUCTION-231 §"Driver-Parity Principle" — mirrors
            # the HA driver's 231A heating_entity list-form semantic).
            # Replaces 224C's mean-aggregation rule.
            _valve_position_candidates: Dict[
                str, List[Tuple[float, str, TopicMapping]]
            ] = {}

            # INSTRUCTION-359 — set True when the outdoor key is present in the
            # latest topic payload but does not parse to a number (genuine parse
            # failure, distinct from the key being absent). Consumed by Task 5.
            _outdoor_present_malformed = False

            for mapping in tm.input_mappings:
                sq_key = _sq_key_for(mapping)

                _field_ts = self._field_last_present_ts.get(
                    (mapping.topic, mapping.json_path)
                )
                if mapping.field == "window_sensor":
                    _field_ts = self._window_age_basis(mapping.topic, cache, _field_ts)
                quality, payload_str, ts = _resolve_signal_quality(
                    mapping, cache, staleness_defaults, now,
                    field_last_present_ts=_field_ts,
                )

                # INSTRUCTION-427 D3 — retained-aware shadow grade + resurrection
                # observability. The returned `quality` is byte-identical; this
                # only ages on the last GENUINE publish and counts/annunciates a
                # sustained in-process retained resurrection (ING-1).
                self._observe_retained_shadow(
                    mapping, sq_key, quality, staleness_defaults, now,
                )
                # INSTRUCTION-427 D4/D7 — availability-age + occupancy arrival-age
                # shadows (observe-only; returned grade byte-identical).
                self._observe_availability_age_shadow(
                    mapping, sq_key, quality, staleness_defaults, now, cache,
                )
                self._observe_occupancy_arrival_age_shadow(
                    mapping, sq_key, quality, now, cache,
                )
                # INSTRUCTION-427 D1 — carry this mapping's freshness record onto
                # the InputBlock (the D3 retained shadow is the categorical
                # source; availability supersedes when it is the stale one).
                # Wrapped so observe can never fail ingestion.
                try:
                    _fresh_rec = self._last_retained_freshness.get(sq_key)
                    _avail_rec = self._last_availability_freshness.get(sq_key)
                    if _avail_rec and _avail_rec.get("shadow_grade") in ("stale", "unavailable"):
                        _fresh_rec = _avail_rec
                    if _fresh_rec is not None:
                        signal_freshness[sq_key] = {
                            "live_grade": _fresh_rec.get("live_grade", quality),
                            "shadow_grade": _fresh_rec.get("shadow_grade", quality),
                            "age_basis_s": _fresh_rec.get("age_basis_s"),
                            "retained_origin": _fresh_rec.get("retained_origin", False),
                        }
                except Exception:  # noqa: BLE001 — observe-only, never fail ingestion
                    pass

                # Only accumulate sq for fields tracked before (room or system).
                tracked = (
                    bool(mapping.room)
                    or mapping.field in SYSTEM_INPUT_FIELDS.values()
                    or mapping.field in SYSTEM_STRING_INPUT_FIELDS.values()
                    or mapping.field.startswith("_shadow_")
                )
                if tracked:
                    _sq_candidates.setdefault(sq_key, []).append(
                        (quality, payload_str, mapping)
                    )

                # Availability-online with no value payload yet → no parsing.
                if payload_str is None:
                    continue

                # Parse value
                value = parse_payload(payload_str, mapping.payload_format, mapping.json_path)

                # INSTRUCTION-629B — a power topic that declares watts is
                # converted to kW here, at the one numeric parse site, before
                # any reader of the value.
                if value is not None and mapping.unit_divisor != 1.0:
                    value = value / mapping.unit_divisor

                # INSTRUCTION-611 — a flow or return reading outside the band is
                # no reading: no candidate, no capability flag, no delta-T.
                if value is not None and _is_water_temp_field(mapping.field):
                    value = _admit_mqtt_water_temp(mapping.field, mapping.topic, value)

                # INSTRUCTION-359 — latest-payload property (NOT a clock):
                # outdoor key present but non-numeric => genuine parse failure
                # (stays loud). Absent key is handled by Task 5's c-banding.
                if (
                    mapping.field == "outdoor_temp"
                    and quality != "unavailable"
                    and payload_str is not None
                    and value is None
                ):
                    if mapping.payload_format == "json" and mapping.json_path:
                        _present = extract_json_value(payload_str, mapping.json_path) is not None
                    else:
                        _present = True  # plain payload exists but did not parse → malformed
                    if _present:
                        _outdoor_present_malformed = True

                if mapping.room:
                    if mapping.field == "room_temp" and value is not None:
                        _room_temp_candidates.setdefault(mapping.room, []).append(
                            (value, quality, mapping)
                        )
                    elif (
                        mapping.field == "valve_position"
                        and value is not None
                        and quality != "unavailable"
                    ):
                        # INSTRUCTION-231B — accumulate per-room candidates
                        # in declaration order (input_mappings preserves the
                        # topic_map list ordering from YAML). V2 LOW-2 fix:
                        # quality=="unavailable" candidates are presumed-
                        # untrustworthy (LWT offline / never-published /
                        # past the 7200s valve-unavailable threshold) and
                        # excluded at the routing site, NOT silently
                        # accumulated and skipped at resolution time. Post-
                        # loop resolution step picks first quality=="good"
                        # (first-fresh-in-declaration-order); supersedes
                        # 224C's mean-aggregation rule per parent §"Driver-
                        # Parity Principle". 224C's invariant (every
                        # valve_position mapping carries a non-None emitter)
                        # is preserved.
                        assert mapping.emitter is not None, (
                            f"valve_position mapping missing emitter for room "
                            f"{mapping.room}; topic_map.py Task 3 invariant violated"
                        )
                        _valve_position_candidates.setdefault(mapping.room, []).append(
                            (value, quality, mapping)
                        )
                    elif (
                        mapping.field == TRV_SETPOINT_READBACK_FIELD
                        and value is not None
                        and quality != "unavailable"
                    ):
                        # INSTRUCTION-627B — one TRV's setpoint as the device
                        # reports it. An unavailable reading is no reading.
                        trv_setpoint_readbacks.setdefault(mapping.room, []).append(float(value))
                    elif (
                        mapping.field == TRV_TEMPERATURE_FIELD
                        and value is not None
                        and quality != "unavailable"
                    ):
                        # INSTRUCTION-668B — one TRV's own temperature. An
                        # unavailable reading is no reading.
                        trv_temperatures.setdefault(mapping.room, []).append(float(value))
                    elif mapping.field == "occupancy_sensor":
                        extracted = parse_payload_string(
                            payload_str, mapping.payload_format, mapping.json_path
                        )
                        if extracted is None:
                            occupancy_sensor_states[mapping.room] = "unavailable"
                        else:
                            payload_normalised = extracted.strip().lower()
                            if payload_normalised in _ON_PAYLOADS:
                                occupancy_sensor_states[mapping.room] = "on"
                            elif payload_normalised in _OFF_PAYLOADS:
                                occupancy_sensor_states[mapping.room] = "off"
                            else:
                                occupancy_sensor_states[mapping.room] = "unavailable"
                    elif mapping.field == "window_sensor":
                        # INSTRUCTION-604A — raw contact state, not debounced;
                        # the contact stage debounces (window_detection.py).
                        extracted = parse_payload_string(
                            payload_str, mapping.payload_format, mapping.json_path
                        )
                        norm = extracted.strip().lower() if extracted is not None else None
                        if norm in _WINDOW_OPEN_PAYLOADS:
                            win_state = "on"
                        elif norm in _WINDOW_CLOSED_PAYLOADS:
                            win_state = "off"
                        else:
                            win_state = "unavailable"
                        if mapping.invert and win_state != "unavailable":
                            win_state = "off" if win_state == "on" else "on"
                        window_sensor_states[mapping.room] = win_state
                elif mapping.field.startswith("_shadow_"):
                    # Store in shadow dict, not InputBlock. JSON-extraction failure
                    # leaves the prior shadow value untouched (mirrors parse_payload's
                    # numeric semantics: None means "no usable reading this cycle").
                    extracted = parse_payload_string(
                        payload_str, mapping.payload_format, mapping.json_path
                    )
                    if extracted is not None:
                        self._shadow[mapping.field] = extracted
                elif mapping.field in SYSTEM_STRING_INPUT_FIELDS.values():
                    # Boolean/enum payload — parse via the shared three-valued
                    # classifier. Capability flag is written once post-loop.
                    extracted = parse_payload_string(
                        payload_str, mapping.payload_format, mapping.json_path
                    )
                    # Adding a new SYSTEM_STRING_INPUT_FIELDS entry requires a
                    # corresponding elif here — silent extraction without a handler
                    # would drop the field on the floor.
                    if mapping.field == "hot_water_active":
                        val, live = classify_hot_water_payload(extracted)
                        if val is not None:
                            hw_active_value = val
                        if live:
                            hw_active_live = True
                    elif mapping.field == "hot_water_boolean":
                        val, live = classify_hot_water_payload(extracted)
                        if val is not None:
                            hw_boolean_value = val
                        if live:
                            hw_boolean_live = True
                    elif mapping.field == "cooling_active":
                        # INSTRUCTION-364/374B — on/off classification (same
                        # payload vocabulary as the other boolean topics) from
                        # THIS cycle's latest cached payload. Absent / unrecognised
                        # here leaves cooling_active_value None; the 374B post-loop
                        # ON-only hold then recovers the last explicit ON reading
                        # from the message-time ledger within its fresh window.
                        if extracted is not None:
                            norm = extracted.strip().lower()
                            if norm in _ON_PAYLOADS:
                                cooling_active_value = True
                            elif norm in _OFF_PAYLOADS:
                                cooling_active_value = False
                    elif mapping.field == "defrost_declared_raw":
                        # INSTRUCTION-631B — the payload as it is; the
                        # defrost detector decodes it (decode_declared).
                        if extracted is not None:
                            defrost_declared_value = extracted
                elif value is not None:
                    _system_value_candidates.setdefault(mapping.field, []).append(
                        (value, quality, mapping)
                    )

                # Track capabilities
                for config_key, cap_flag in CAPABILITY_FIELDS.items():
                    ib_field = SYSTEM_INPUT_FIELDS.get(config_key)
                    if mapping.field == ib_field and value is not None:
                        capabilities[cap_flag] = True
                        # INSTRUCTION-427 D6 — capability_stale_basis (observe-only,
                        # MQTT-only). The cap above is set True from any non-None
                        # value REGARDLESS of quality; count when the contributing
                        # mapping's retained-aware shadow_grade is stale. The cap
                        # VALUE is unchanged — this only records the leak.
                        _rec = self._last_retained_freshness.get(sq_key)
                        if _rec and _rec.get("shadow_grade") in ("stale", "unavailable"):
                            _capability_stale_flags.add(cap_flag)

            # Pass 2 — resolve best-of per sq_key / room / system field.
            # Tie-breaker on equal quality: first candidate in
            # input_mappings order wins (Python's min() is stable).

            for sq_key, candidates in _sq_candidates.items():
                best_quality, _best_payload, best_mapping = min(
                    candidates, key=lambda c: _SQ_RANK.get(c[0], 99)
                )
                signal_quality[sq_key] = best_quality

                # Transition log uses the winning mapping's details. The
                # transition logger is keyed by sq_key (see __init__), so
                # logging the resolved quality matches its design.
                self._log_signal_quality_transition(
                    sq_key, best_mapping, best_quality, cache, staleness_defaults, now
                )

                # Multi-source conflict log — once per signature change.
                if len(candidates) > 1:
                    qualities = {c[2].topic: c[0] for c in candidates}
                    conflict_key = f"_conflict_{sq_key}"
                    if len(set(qualities.values())) > 1:
                        conflict_sig = tuple(sorted(qualities.items()))
                        if self._prev_sq_conflicts.get(conflict_key) != conflict_sig:
                            self._prev_sq_conflicts[conflict_key] = conflict_sig
                            topics_str = ", ".join(
                                f"{t}={q}" for t, q in sorted(qualities.items())
                            )
                            logger.info(
                                "MQTT signal_quality %s: multi-source conflict "
                                "resolved to '%s' (best-of: %s)",
                                sq_key, best_quality, topics_str,
                            )
                    else:
                        # All sources agree — clear so a future disagreement
                        # logs again.
                        self._prev_sq_conflicts.pop(conflict_key, None)

            for room, candidates in _room_temp_candidates.items():
                best_value, _best_q, _best_m = min(
                    candidates, key=lambda c: _SQ_RANK.get(c[1], 99)
                )
                room_temps[room] = best_value
                independent_sensors[room] = best_value
                # INSTRUCTION-591 — the fresh subset: best-ranked candidate
                # among those graded "good" and finite. A room whose only
                # candidates are "stale" (or non-finite) is absent here, even
                # though it is present in independent_sensors above.
                _fresh_candidates = [
                    c for c in candidates if c[1] == "good" and math.isfinite(c[0])
                ]
                if _fresh_candidates:
                    _fresh_value, _, _ = min(
                        _fresh_candidates, key=lambda c: _SQ_RANK.get(c[1], 99)
                    )
                    fresh_room_temps[room] = _fresh_value
                # INSTRUCTION-427 D1/D6 — align the carried freshness record for
                # this room to the WINNING candidate's mapping, so the estimator-
                # boundary shadow (D6) reads the grade of the value actually used.
                # Wrapped so observe can never fail ingestion.
                try:
                    _win_key = _sq_key_for(_best_m)
                    _win_rec = self._last_retained_freshness.get(_win_key)
                    if _win_rec is not None:
                        signal_freshness[f"room_temps.{room}"] = {
                            "live_grade": _win_rec.get("live_grade", _best_q),
                            "shadow_grade": _win_rec.get("shadow_grade", _best_q),
                            "age_basis_s": _win_rec.get("age_basis_s"),
                            "retained_origin": _win_rec.get("retained_origin", False),
                        }
                except Exception:  # noqa: BLE001 — observe-only, never fail ingestion
                    pass

            for field_name, candidates in _system_value_candidates.items():
                best_value, _best_q, _best_m = min(
                    candidates, key=lambda c: _SQ_RANK.get(c[1], 99)
                )
                system_values[field_name] = best_value
                system_value_quality[field_name] = _best_q  # INSTRUCTION-653B

            # INSTRUCTION-374B — cooling_active ON-only hold. When air_con_on was
            # absent from THIS cycle's latest cached payload (cooling_active_value
            # is still None), recover the last explicit ON reading from the
            # message-time ledger (374A) and trust it within its fresh window.
            # On-change semantics: an unchanged "true" is not re-sent, so the held
            # ON is current. ONLY ON is held: under the unchanged :1548 build
            # `bool(value) or derive(...)`, a held False is indistinguishable from
            # None (both → derive), so an OFF arm would be inert (B-D1). Leaving
            # OFF / absent / stale as None defers to derive_cooling_active —
            # preserving 364's OR (B-D1 owner disposition: preserve 364 OR).
            # Gate-on-None means an explicit reading parsed this cycle still wins.
            if cooling_active_value is None:
                _cooling_m = next(
                    (m for m in tm.input_mappings if m.field == "cooling_active"),
                    None,
                )
                if _cooling_m is not None and self._mqtt is not None:
                    _led = self._mqtt.get_field_ledger_snapshot()
                    if isinstance(_led, dict):
                        _entry = _led.get((_cooling_m.topic, _cooling_m.json_path))
                        if _entry is not None and _entry[0] is not None:
                            _leaf, _ts = _entry
                            _thr = staleness_defaults.get(
                                _cooling_m.category, staleness_defaults["default"]
                            )
                            if (now - _ts) <= _thr["fresh"] and \
                                    _leaf.strip().lower() in _ON_PAYLOADS:
                                cooling_active_value = True

        else:
            pass  # away/control resolved below via _resolve_mqtt_control

        # ── OR resolution for DHW demand (INSTRUCTION-126, amended by -301) ──
        # hot_water_active = OR across LIVE sources only; has_live_hot_water is
        # asserted iff at least one source produced an ON or LIVE-OFF reading —
        # UNAVAILABLE and UNRECOGNISED do not count. Single-sited write.
        # INSTRUCTION-301 — resolve from LIVE contributions only; hold last-
        # valid across non-live (comms-drop) periods within a bounded window
        # rather than voting False. A non-live UNAVAILABLE no longer forces
        # hot_water_active=False mid-DHW; a live OFF is respected immediately.
        _register_mqtt_events()
        _hw_ann = get_annunciator()
        _hw_sources = [
            (hw_active_value, hw_active_live),
            (hw_boolean_value, hw_boolean_live),
        ]
        _hw_now = clock.now()
        _hw_hold_timeout = config.get("hot_water_stale_hold_s", HW_STALE_HOLD_DEFAULT_S)
        (
            hot_water_active,
            self._hw_last_valid_value,
            self._hw_last_valid_ts,
            _hw_used_hold,
        ) = resolve_hot_water_active(
            _hw_sources,
            self._hw_last_valid_value,
            self._hw_last_valid_ts,
            _hw_now,
            _hw_hold_timeout,
        )
        if _hw_used_hold:
            _hw_age_s = (
                _hw_now - self._hw_last_valid_ts
                if self._hw_last_valid_ts is not None else 0.0
            )
            _hw_ann.entered(
                "MQTT.hot_water_stale_lastvalid",
                held_value=hot_water_active,
                age_s=round(_hw_age_s, 1),
            )
        else:
            # Falling edge — live reading returned OR hold timed out. Clear
            # whichever held-value latch is set (at most one); the other is a
            # silent no-op.
            _hw_ann.exited("MQTT.hot_water_stale_lastvalid", held_value=True)
            _hw_ann.exited("MQTT.hot_water_stale_lastvalid", held_value=False)
        if hw_active_live or hw_boolean_live:
            capabilities["has_live_hot_water"] = True

        # ── Check delta_t capability (derived from return temp + flow temp) ──
        has_live_flow = capabilities.get("has_live_flow", False)
        has_live_return = capabilities.get("has_live_return_temp", False)
        has_live_flow_rate = capabilities.get("has_live_flow_rate", False)
        has_live_hot_water = capabilities.get("has_live_hot_water", False)

        # INSTRUCTION-231B V2 — replace 224C's mean aggregation with first-
        # fresh-in-declaration-order resolution with last-winner recovery.
        # Parent INSTRUCTION-231 §"Driver-Parity Principle" — same rule the
        # HA driver uses for operator-declared heating_entity list-form
        # (231A V2). Three-tier resolution:
        #
        #   Tier 1 (first-fresh):  iterate candidates in declaration order;
        #                          first quality=="good" wins. Update
        #                          self._last_winning_emitter_per_room.
        #
        #   Tier 2 (last-winner):  if no candidate is "good", look up the
        #                          most recent winning emitter for this
        #                          room and use its cached value if its
        #                          mapping is in this cycle's candidate list.
        #                          Mirrors HA V2's _last_winning_entity_per_room
        #                          recovery — prevents walking backward in
        #                          time when the winning emitter changed
        #                          between fresh cycles (V1 reviewer HIGH-1).
        #
        #   Tier 3 (cold-start):   if no winner has ever been recorded for
        #                          this room (genuinely fresh install,
        #                          first cycle), fall back to first
        #                          quality=="stale" in declaration order.
        #                          Defensive default for the never-fresh
        #                          edge case.
        #
        # Tier 1 candidates are guaranteed to have quality "good"; Tier 2
        # and 3 candidates have quality "stale" (V2 LOW-2 gate at Task 1c
        # excludes "unavailable" at the routing site).
        for _room, _candidates in _valve_position_candidates.items():
            # Tier 1 — first fresh wins.
            fresh = next(
                ((v, q, m) for (v, q, m) in _candidates if q == "good"),
                None,
            )
            if fresh is not None:
                v, _q, m = fresh
                valve_positions[_room] = round(float(v), 1)
                valve_positions_per_emitter[_room] = {m.emitter: float(v)}
                self._last_winning_emitter_per_room[_room] = m.emitter
                continue

            # Tier 2 — last-winner recovery.
            last_winner = self._last_winning_emitter_per_room.get(_room)
            if last_winner is not None:
                last_winner_entry = next(
                    (
                        (v, q, m)
                        for (v, q, m) in _candidates
                        if m.emitter == last_winner
                    ),
                    None,
                )
                if last_winner_entry is not None:
                    v, _q, m = last_winner_entry
                    valve_positions[_room] = round(float(v), 1)
                    valve_positions_per_emitter[_room] = {m.emitter: float(v)}
                    continue

            # Tier 3 — cold-start defensive: first stale-with-value.
            # Only reached when no winner has ever been recorded for this
            # room (fresh install, first-cycle-all-stale) OR when the
            # recorded winner's mapping is no longer present (operator
            # removed the topic from YAML between cycles).
            stale = next(
                ((v, q, m) for (v, q, m) in _candidates if q == "stale"),
                None,
            )
            if stale is not None:
                v, _q, m = stale
                valve_positions[_room] = round(float(v), 1)
                valve_positions_per_emitter[_room] = {m.emitter: float(v)}
                # Cold-start path: record this cycle's winner so the next
                # all-stale cycle has a Tier 2 anchor.
                self._last_winning_emitter_per_room[_room] = m.emitter
                continue

            # No candidates at all (all were "unavailable" and filtered at
            # the Pass 1 routing site, or the room has no valve_position
            # topics declared). Omit room entirely — matches the pre-224C
            # behaviour for rooms with no valve_position publisher.
            # per_emitter stays absent / empty for this room.

        # Derive avg_open_frac from valve_positions if any zones are configured.
        # Valve positions are stored 0–100 by convention (matches heating_percs);
        # avg_open_frac is the mean divided by 100.0, clamped to 0 to 1. With
        # no valve reporting it is AVG_OPEN_FRAC_NO_SIGNAL (0.75), and so it is
        # when the rooms reporting carry less than VALVE_SIGNAL_MIN_SHARE of
        # the declared emitter output (INSTRUCTION-616; the HA driver reads
        # the same function).
        avg_open_frac, _valve_share = hydraulic_open_fraction(
            {_room: max(0.0, min(1.0, _pos / 100.0)) for _room, _pos in valve_positions.items()}, config
        )

        # Derive delta_t from flow − return when both are live.
        # Fall back to the signal_bus default (3.0) only when we genuinely
        # cannot compute — prevents InputBlock shipping a constant 3.0
        # regardless of live telemetry (observed on Alun's install).
        hp_flow_live_val = system_values.get("hp_flow_temp")
        hp_return_live_val = system_values.get("hp_return_temp")
        if (
            has_live_flow
            and has_live_return
            and hp_flow_live_val is not None
            and hp_return_live_val is not None
        ):
            computed_delta_t = hp_flow_live_val - hp_return_live_val
            has_live_delta_t = True
        else:
            computed_delta_t = 3.0
            has_live_delta_t = False

        # ── Energy rates from config ──
        fallback_rates = config.get("fallback_rates", {})
        fixed_rates = config.get("fixed_rates") or {}
        if fixed_rates:
            current_rate = fixed_rates.get("import_rate", 0.245)
        else:
            current_rate = fallback_rates.get("standard", 0.245)

        # INSTRUCTION-561 — one resolver for the operator-static export rate
        # (qsh/tariff/static_export.py); the ladder is stated there, once.
        from ...tariff.static_export import resolve_static_export_rate
        export_rate = resolve_static_export_rate(config, source="mqtt_driver")

        # ── Control topics via _resolve_mqtt_control (cache-first with internal fallback) ──
        away_rv = self._resolve_mqtt_control(
            cache,
            "control/away",
            "away_active_internal",
            default=False,
            validate=_parse_bool_payload,
        )
        self._last_resolved["away_mode"] = away_rv

        away_days_rv = self._resolve_mqtt_control(
            cache,
            "control/away_days",
            "away_days_internal",
            default=1.0,
            validate=lambda s: _validate_range(s, 0.0, 365.0),
        )
        self._last_resolved["away_days"] = away_days_rv

        dfan_rv = self._resolve_mqtt_control(
            cache,
            configured_control_topic(config, "dfan"),
            "control_enabled",
            default=False,
            validate=_parse_bool_payload,
            json_path=configured_control_json_path(config, "dfan"),
            topic_is_operator_configured=control_topic_is_configured(config, "dfan"),
        )
        self._last_resolved["dfan_control"] = dfan_rv
        # INSTRUCTION-652 — the live value is admitted as on the Home Assistant
        # driver; write_outputs reads it, and a disagreement is reported.
        self._resolved_control_enabled = resolve_control_enabled(dfan_rv.value, layer="mqtt_read")
        note_control_source("mqtt", dfan_rv, config)

        flow_min_rv = self._resolve_mqtt_control(
            cache,
            "control/flow_min",
            "flow_min_internal",
            default=25.0,
            validate=lambda s: _validate_range(s, 20.0, 45.0),
        )
        self._last_resolved["flow_min"] = flow_min_rv

        flow_max_rv = self._resolve_mqtt_control(
            cache,
            "control/flow_max",
            "flow_max_internal",
            default=50.0,
            validate=lambda s: _validate_range(s, 30.0, 60.0),
        )
        self._last_resolved["flow_max"] = flow_max_rv

        comfort_temp_rv = self._resolve_mqtt_control(
            cache,
            configured_control_topic(config, "pid_target"),
            "pid_target_internal",
            default=20.0,
            validate=lambda s: _validate_range(s, 10.0, 30.0),
            json_path=configured_control_json_path(config, "pid_target"),
            topic_is_operator_configured=control_topic_is_configured(config, "pid_target"),
        )
        # INSTRUCTION-550 — the key is the HA driver's spec-table vocabulary
        # (P4), which the frontend selects (P3); "pid_target_internal" is
        # also the internal-fallback key this same call already reads, so
        # the label now agrees with the key it falls back to.
        self._last_resolved["pid_target_internal"] = comfort_temp_rv

        # INSTRUCTION-550 T2 — antifrost, shoulder shutdown and overtemp are
        # internal-only on MQTT: the HA driver's per-cycle external-setpoint
        # resolver is HA-only (P6) and configured_control_topic admits only
        # "dfan" and "pid_target" (P7), so on MQTT these three controls are
        # internal by construction.
        # Stating that is the point of these rows — after T4 an unreported
        # control renders as unknown, so a driver that resolves a control
        # internally must say so rather than stay silent. No MQTT topic is
        # invented for any of the three (out of scope, §7).
        self._last_resolved["antifrost_oat_threshold_internal"] = ResolvedValue(
            value=deep_get(self._config, "antifrost_oat_threshold_internal", 7.0),
            source="internal",
            external_id=None,
            external_raw=None,
        )
        self._last_resolved["hp_min_output_kw_internal"] = ResolvedValue(
            value=deep_get(self._config, "hp_min_output_kw_internal", 2.0),
            source="internal",
            external_id=None,
            external_raw=None,
        )
        self._last_resolved["overtemp_protection_internal"] = ResolvedValue(
            value=deep_get(self._config, "overtemp_protection_internal", 23.0),
            source="internal",
            external_id=None,
            external_raw=None,
        )

        # INSTRUCTION-487 — DFS/session automation heat-source mode command.
        ttl_min = (config.get("source_selection") or {}).get("mode_command_ttl_minutes", 240.0)
        mode_rv = self._resolve_mqtt_control(
            cache,
            "control/heat_source_mode",
            "source_selection.mode",
            default="auto",
            validate=_validate_mode_string,
            max_age_s=(ttl_min * 60.0) if ttl_min and ttl_min > 0 else None,
        )
        self._last_resolved["heat_source_mode"] = mode_rv

        # INSTRUCTION-649B — the heat-pump warm-up time from an automation.
        # No expiry (owner ruling of 27 November 2026), as flow_min/flow_max:
        # the last valid value holds. An invalid payload annunciates through
        # MQTT.control_payload_invalid and falls back to the Settings values.
        from ...pipeline.source_capabilities import parse_hp_warmup_external

        warmup_rv = self._resolve_mqtt_control(
            cache,
            "control/hp_warmup_minutes",
            "hp_warmup_minutes_internal",
            default=None,
            validate=parse_hp_warmup_external,
        )

        # INSTRUCTION-268 — write-and-readback verification.
        self._verify_pending_writeback(comfort_temp_rv, now)

        # One-time startup audit (INSTRUCTION-105).  If source="internal" and
        # value is 20.0 when the user set something else, the persistence bug
        # is still present.
        if not self._comfort_startup_logged:
            logger.info(
                "MQTT comfort_temp startup: %.1f°C (source=%s, internal_key=pid_target_internal)",
                comfort_temp_rv.value, comfort_temp_rv.source,
            )
            self._comfort_startup_logged = True

        # INSTRUCTION-257 — Comfort-schedule-aware active comfort baseline.
        # The per-room override gate below must compare each room's resolved
        # comfort against the value the system is ACTIVELY targeting this
        # cycle, not the base configured comfort. When the global comfort
        # schedule is active, its resolved value is what the pipeline will
        # set ctx.target_temp to in sensor_controller._setup_room_targets.
        # Comparing against the base would emit overrides for every room
        # whose persisted pid_target_internal happens to differ from base —
        # silently masking the schedule for those rooms.
        #
        # External MQTT writes (room_comfort_rv.source == "external") still
        # win unconditionally below. This baseline change only affects the
        # implicit "internal value differs from base" branch.
        #
        # Coherence: ComfortScheduleStore.resolve is deterministic on its
        # timestamp argument. Passing `now` (which is also InputBlock.timestamp)
        # pins this resolve to the same instant the orchestrator-emitted
        # ctx.timestamp drives the sensor_controller resolve, eliminating
        # schedule-boundary races between the two callers within a cycle.
        _cs_temp = get_comfort_schedule_store().resolve(timestamp=now)
        active_comfort = _cs_temp if _cs_temp is not None else comfort_temp_rv.value

        # ── Per-room away and comfort_temp from control topics ──
        per_zone_away: Dict[str, float] = {}
        per_room_comfort: Dict[str, float] = {}
        for room_slug in config.get("rooms", {}):
            room_away_rv = self._resolve_mqtt_control(
                cache,
                f"control/{room_slug}/away",
                f"room_internals.{room_slug}.away_active_internal",
                default=False,
                validate=_parse_bool_payload,
            )
            if room_away_rv.value:
                room_days_rv = self._resolve_mqtt_control(
                    cache,
                    f"control/{room_slug}/away_days",
                    f"room_internals.{room_slug}.away_days_internal",
                    default=1.0,
                    validate=lambda s: _validate_range(s, 0.0, 365.0),
                )
                per_zone_away[room_slug] = room_days_rv.value

            # Per-room comfort override: MQTT cache → room's pid_target_internal
            # → schedule-active comfort (as default). Emitted into the overrides
            # map only when the resolved value is external OR differs from
            # the schedule-active comfort; otherwise the base target is already
            # correct. INSTRUCTION-257 — baseline is `active_comfort`, NOT
            # `comfort_temp_rv.value`, so persisted per-room values matching
            # the base do not silently override an active schedule.
            room_comfort_rv = self._resolve_mqtt_control(
                cache,
                f"control/{room_slug}/comfort_temp",
                f"room_internals.{room_slug}.pid_target_internal",
                default=active_comfort,
                validate=lambda s: _validate_range(s, 10.0, 30.0),
            )
            if (
                room_comfort_rv.source == "external"
                or room_comfort_rv.value != active_comfort
            ):
                per_room_comfort[room_slug] = room_comfort_rv.value

        # ── Per-source heat-source assembly (INSTRUCTION-241A Task 4) ──
        # Walk system_values for fields named "heat_source__<name>__<slot>"
        # and assemble into inputs.heat_sources[name] = HeatSourceReading(...).
        # Each source's HeatSourceReading defaults to the legacy flat-slot
        # values; only fields present in system_values are overwritten.
        from ...sensors import HeatSourceReading

        heat_sources_block: Dict[str, HeatSourceReading] = {}
        sources_cfg = config.get("heat_sources", []) or []
        for source_cfg in sources_cfg:
            name = source_cfg.get("name") or "heat_source"
            heat_sources_block.setdefault(name, HeatSourceReading(
                flow_temp=system_values.get("hp_flow_temp", 35.0),
                power=system_values.get("hp_power", 0.0),
                output=0.0,
                cop=system_values.get("hp_cop", 3.5),
                delta_t=computed_delta_t,
                return_temp=system_values.get("hp_return_temp", config.get("default_return_temp", 30.0)),
                flow_rate=system_values.get("flow_rate", 0.0),
                has_live_power=capabilities.get("has_live_power", False),
                has_live_cop=capabilities.get("has_live_cop", False),
                has_live_return_temp=has_live_return,
                has_live_flow_rate=has_live_flow_rate,
                has_live_delta_t=has_live_delta_t,
            ))

        for fkey, fval in list(system_values.items()):
            if not fkey.startswith("heat_source__"):
                continue
            # Format: heat_source__<name>__<slot> — split on the slot delimiter.
            # Source names cannot contain "__" by config validation (per config.py
            # name handling); slot vocabulary is fixed.
            try:
                _, name_slot = fkey.split("__", 1)
                name, slot = name_slot.rsplit("__", 1)
            except ValueError:
                continue
            reading = heat_sources_block.get(name)
            if reading is None:
                reading = HeatSourceReading()
                heat_sources_block[name] = reading
            if slot == "flow_temp":
                reading.flow_temp = fval
            elif slot == "power_input":
                reading.power = fval
                reading.has_live_power = True
            elif slot == "heat_output":
                reading.output = fval
                # INSTRUCTION-653B — live only when the value is fresh ("good").
                reading.has_live_output = system_value_quality.get(fkey) == "good"
            elif slot == "cop":
                reading.cop = fval
                reading.has_live_cop = True
            elif slot == "delta_t":
                reading.delta_t = fval
                reading.has_live_delta_t = True
            elif slot == "return_temp":
                reading.return_temp = fval
                reading.has_live_return_temp = True
            elif slot == "flow_rate":
                reading.flow_rate = fval
                reading.has_live_flow_rate = True
            elif slot == "total_energy":
                reading.total_energy = fval
            elif slot == "pump_power":
                reading.pump_power = fval

        # ── INSTRUCTION-354A — per-source cost/carbon → source_states ──
        # Walk system_values for "source_cost__<name>__<slot>" fields (registered
        # by build_topic_map for dict-form fuel_cost_entity / carbon_factor_entity)
        # and route into InputBlock.source_states[name][slot]. Nothing else writes
        # source_states, so there is no merge concern. The float() coercion keeps
        # the stored slot numeric so SourceSelectionController Path 1 returns a
        # number into the cost_thermal = fuel_cost / efficiency scoring.
        source_states_block: Dict[str, Dict[str, Any]] = {}
        for fkey, fval in list(system_values.items()):
            if not fkey.startswith("source_cost__"):
                continue
            try:
                _, name_slot = fkey.split("__", 1)
                name, slot = name_slot.rsplit("__", 1)
            except ValueError:
                continue
            if fval is None:
                continue
            try:
                source_states_block.setdefault(name, {})[slot] = float(fval)
            except (TypeError, ValueError):
                continue  # non-numeric cost payload — leave Path 1 to fall through

        # ── INSTRUCTION-332 — outdoor_temp last-valid hold + has_outdoor ──
        # Driver parity with the HA path (sensor_fetcher.py:1162-1186). A
        # cycle with no parsed outdoor candidate — quality "unavailable" (LWT
        # offline / age > threshold) OR a fresh-but-unparseable payload — must
        # ride the last live reading rather than collapsing to a synthetic 5.0
        # that is indistinguishable downstream and thrashes active_demand_kw.
        _register_mqtt_events()
        _oat_ann = get_annunciator()
        outdoor_declared = (
            any(m.field == "outdoor_temp" for m in tm.input_mappings)
            if tm else False
        )
        _oat_val = system_values.get("outdoor_temp")
        _oat_q = signal_quality.get("outdoor_temp")
        if _oat_val is not None and _oat_q == "good":
            # Fresh, parsed reading — use it, refresh the hold, flag measured.
            outdoor_temp = _oat_val
            self._outdoor_last_valid = _oat_val
            self._outdoor_last_valid_ts = now
            has_outdoor = True
            _oat_ann.exited("MQTT.outdoor_stale_lastvalid")
            _oat_ann.exited("MQTT.outdoor_stale_no_history")
            _oat_ann.exited("MQTT.outdoor_stale_passthrough")
            _oat_ann.exited("MQTT.outdoor_no_mapping_fallback")
        elif _oat_val is not None:
            # quality == "stale": the aged payload passes through (current
            # behaviour, not a substitution). has_outdoor=False so the
            # antifrost gate treats it as conservatively as the HA path; the
            # hold is NOT updated (refreshed on fresh readings only).
            outdoor_temp = _oat_val
            has_outdoor = False
            _oat_ann.exited("MQTT.outdoor_stale_lastvalid")
            _oat_ann.exited("MQTT.outdoor_stale_no_history")
            _oat_ann.exited("MQTT.outdoor_no_mapping_fallback")
            # INSTRUCTION-337 — an aged reading driving control is no longer
            # silent (the prior arm only exited prior latches, never entered).
            _oat_ann.entered(
                "MQTT.outdoor_stale_passthrough",
                temp=round(outdoor_temp, 1),
            )
        elif outdoor_declared:
            has_outdoor = False
            # INSTRUCTION-359 — the absent-key case. No parsed outdoor value this
            # cycle, but a mapping IS declared. Judge by clock a (topic liveness)
            # + clock c (held-value age), NOT clock b / _oat_q.
            #
            # Invariant: this branch's guard `outdoor_declared` is exactly
            # `any(m.field == "outdoor_temp" for m in tm.input_mappings)` (set at
            # :1364-1367, same read-only tm), so >= 1 outdoor mapping exists here
            # and tm is truthy. Compute the set ONCE and assert it: _om[0] is
            # safe (no `else "default"` category guard needed) AND the
            # _topic_alive any() below is over a non-empty set, so it can never
            # be a vacuous False mis-read as comms-loss.
            _outdoor_mappings = [m for m in tm.input_mappings if m.field == "outdoor_temp"]
            assert _outdoor_mappings, "outdoor_declared ⇒ ≥1 outdoor mapping"
            _om = _outdoor_mappings[0]
            _thr = staleness_defaults.get(_om.category, staleness_defaults["default"])
            _fresh, _unavail = _thr["fresh"], _thr["unavailable"]

            # Clock a — topic liveness, independent of clock b. Default-clock
            # resolve inherits Step-1 LWT availability + Step-3 arrival age, so
            # an empty cache, an aged topic, or an offline LWT all read as down.
            # Over the non-empty _outdoor_mappings per the invariant above.
            _topic_alive = any(
                _resolve_signal_quality(m, cache, staleness_defaults, now)[0] != "unavailable"
                for m in _outdoor_mappings
            )

            if self._outdoor_last_valid is None:
                # No history to hold — synthetic 5.0, loud (unchanged semantics).
                outdoor_temp = 5.0
                _oat_ann.entered("MQTT.outdoor_stale_no_history", fallback=5.0)
                _oat_ann.exited("MQTT.outdoor_stale_passthrough")
                _oat_ann.exited("MQTT.outdoor_no_mapping_fallback")
                _oat_ann.exited("MQTT.outdoor_stale_lastvalid")
            else:
                outdoor_temp = self._outdoor_last_valid
                _value_age = (
                    now - self._outdoor_last_valid_ts
                    if self._outdoor_last_valid_ts is not None else 0.0
                )
                if not _topic_alive:
                    # Clock a says the source is down — genuine comms loss.
                    _oat_ann.entered(
                        "MQTT.outdoor_stale_lastvalid",
                        temp=round(outdoor_temp, 1), age_s=int(_value_age),
                        reason="unavailable",
                    )
                    _oat_ann.exited("MQTT.outdoor_stale_passthrough")
                    _oat_ann.exited("MQTT.outdoor_no_mapping_fallback")
                    _oat_ann.exited("MQTT.outdoor_stale_no_history")
                elif _outdoor_present_malformed:
                    # Topic alive, key present but non-numeric.
                    _oat_ann.entered(
                        "MQTT.outdoor_stale_lastvalid",
                        temp=round(outdoor_temp, 1), age_s=int(_value_age),
                        reason="parse_failed",
                    )
                    _oat_ann.exited("MQTT.outdoor_stale_passthrough")
                    _oat_ann.exited("MQTT.outdoor_no_mapping_fallback")
                    _oat_ann.exited("MQTT.outdoor_stale_no_history")
                elif _value_age <= _fresh:
                    # Topic alive, key absent this publish, held value still
                    # fresh. On-change semantics: an unchanged field is simply
                    # not re-sent, so the held value IS current. Silent,
                    # measurement-grade.
                    has_outdoor = True
                    _oat_ann.exited("MQTT.outdoor_stale_lastvalid")
                    _oat_ann.exited("MQTT.outdoor_stale_no_history")
                    _oat_ann.exited("MQTT.outdoor_stale_passthrough")
                    _oat_ann.exited("MQTT.outdoor_no_mapping_fallback")
                elif _value_age <= _unavail:
                    # Held value aging (fresh..unavailable band). It is still
                    # emitted as outdoor_temp and continues to drive control;
                    # has_outdoor=False marks it as not a fresh measurement —
                    # exactly the value-present stale passthrough (branch 2).
                    _oat_ann.entered(
                        "MQTT.outdoor_stale_passthrough", temp=round(outdoor_temp, 1)
                    )
                    _oat_ann.exited("MQTT.outdoor_stale_lastvalid")
                    _oat_ann.exited("MQTT.outdoor_stale_no_history")
                    _oat_ann.exited("MQTT.outdoor_no_mapping_fallback")
                else:
                    # Held value older than the unavailable threshold while the
                    # topic is still alive. Per owner taxonomy disposition this
                    # collapses to "unavailable" (no separate field_stale reason).
                    _oat_ann.entered(
                        "MQTT.outdoor_stale_lastvalid",
                        temp=round(outdoor_temp, 1), age_s=int(_value_age),
                        reason="unavailable",
                    )
                    _oat_ann.exited("MQTT.outdoor_stale_passthrough")
                    _oat_ann.exited("MQTT.outdoor_no_mapping_fallback")
                    _oat_ann.exited("MQTT.outdoor_stale_no_history")
        else:
            # No outdoor mapping configured — hold-or-5.0 arm, mirroring the HA
            # no-entity branch (sensor_fetcher.py:1184-1186). INSTRUCTION-337 —
            # no longer silent: WARNING because no outdoor sensor is wired and
            # the value is synthetic/held. Deliberately louder than the HA
            # equivalent; HA-side parity is a named follow-up (INSTRUCTION-338).
            outdoor_temp = (
                self._outdoor_last_valid
                if self._outdoor_last_valid is not None else 5.0
            )
            has_outdoor = False
            _oat_ann.entered(
                "MQTT.outdoor_no_mapping_fallback",
                value=round(outdoor_temp, 1),
                from_last_valid=self._outdoor_last_valid is not None,
            )
            _oat_ann.exited("MQTT.outdoor_stale_passthrough")

        # INSTRUCTION-427 D6 — finalise the per-cycle capability-stale count.
        self._last_capability_stale_basis = {
            "capability_stale_held": len(_capability_stale_flags),
            "flags": sorted(_capability_stale_flags),
        }

        # ── Weather forecast for recovery COP estimation ──
        # INSTRUCTION-474 Task 5 — leg (a): forecast_temps was HA-only.
        # Identical away-gated population, mirroring ha/driver.py's gate
        # (away_active or per_zone_away) exactly.
        forecast_temps = None
        if away_rv.value or per_zone_away:
            provider = self.get_forecast_provider()
            if provider.is_available:
                forecast_temps = derive_daily_lows(provider.fetch_bundle(now), now)

        _boiler_power_live = "boiler_power_input" in system_values

        # INSTRUCTION-631B — the refrigerant and defrost inputs, as the Home
        # Assistant driver delivers them. The valve gives the defrost flag
        # (above 0 is a defrost). The three refrigerant inputs and the
        # declared state are delivered only while the defrost function is
        # enabled, as the Home Assistant driver reads them only then.
        _defrost_valve = system_values.get("defrost_valve_pct")
        _defrost_active = (_defrost_valve or 0) > 0
        _defrost_section = config.get("defrost")
        _defrost_on = (
            isinstance(_defrost_section, dict) and _defrost_section.get("enabled") is True
        )

        return InputBlock(
            room_temps=room_temps,
            # INSTRUCTION-579 — the source class per room, from the topic map
            # alone, as the Home Assistant driver reports it from its config.
            room_temperature_source=room_temperature_sources(tm, config),
            independent_sensors=independent_sensors,
            # INSTRUCTION-591 — the good-and-finite subset, for the direct
            # valve law's fresh/no-reading distinction.
            fresh_independent_sensors=fresh_room_temps,
            valve_positions=valve_positions,
            valve_positions_per_emitter={
                _r: dict(_em) for _r, _em in valve_positions_per_emitter.items()
            },
            avg_open_frac=avg_open_frac,
            outdoor_temp=outdoor_temp,
            has_outdoor=has_outdoor,
            target_temp=comfort_temp_rv.value,
            hp_flow_temp=system_values.get("hp_flow_temp", 35.0),
            hp_return_temp=system_values.get("hp_return_temp", config.get("default_return_temp", 30.0)),
            hp_power=system_values.get("hp_power", 0.0),
            hp_cop=system_values.get("hp_cop", 3.5),
            # INSTRUCTION-363/364 — operator-mapped cooling topic (truthy) OR
            # 363's hydraulic detector. INSTRUCTION-631B — the detector takes
            # the defrost flag of a mapped `defrost_valve_pct`, as on the Home
            # Assistant driver; with no mapped valve the flag is False, and an
            # MQTT HP in defrost may briefly read flow-below-return and be
            # classed cool. bool(None) is False, so an unmapped topic →
            # exactly 363.
            # INSTRUCTION-602 — the hydraulic detector is masked while hot water
            # is active; the mapped sensor is not.
            # INSTRUCTION-674 (FI-174) — on the active source's reading.
            cooling_active=bool(cooling_active_value) or derive_cooling_active_for_source(
                heat_sources_block,
                config,
                system_values.get("hp_power", 0.0),
                system_values.get("hp_flow_temp", 35.0),
                system_values.get("hp_return_temp", config.get("default_return_temp", 30.0)),
                _defrost_active,
                has_live_return,
                hot_water_active=hot_water_active,
            ),
            delta_t=computed_delta_t,
            flow_rate=system_values.get("flow_rate", 0.0),
            solar_production=system_values.get("solar_production", 0.0),
            grid_power=system_values.get("grid_power", 0.0),
            battery_soc=system_values.get("battery_soc", config.get("default_battery_soc", 50.0)),
            # INSTRUCTION-606A — battery power, kW as published, in the QSH sign
            # convention; live only with a value and signal quality "good".
            battery_power=normalise_battery_power_kw(
                system_values.get("battery_power", 0.0),
                (config.get("battery") or {}).get("power_invert") is True,
            ),
            has_live_battery_power=(
                "battery_power" in system_values
                and signal_quality.get("battery_power") == "good"
            ),
            # INSTRUCTION-629E — the boiler fuel-input power, kW, as the Home
            # Assistant driver delivers it: live while the driver has a value,
            # with no test of its own (the rule of has_live_power). With no
            # value, None and False, and the boiler resolver takes its next tier.
            boiler_power_input=(
                system_values.get("boiler_power_input") if _boiler_power_live else None
            ),
            has_live_boiler_power=_boiler_power_live,
            current_rate=current_rate,
            export_rate=export_rate,
            control_enabled=self._resolved_control_enabled,
            hot_water_active=hot_water_active,
            flow_min=flow_min_rv.value,
            flow_max=flow_max_rv.value,
            signal_quality=signal_quality,
            signal_freshness=signal_freshness,
            has_live_cop=capabilities.get("has_live_cop", False),
            has_live_power=capabilities.get("has_live_power", False),
            has_live_flow=has_live_flow,
            has_live_return_temp=has_live_return,
            has_live_flow_rate=has_live_flow_rate,
            has_live_delta_t=has_live_delta_t,
            has_live_hot_water=has_live_hot_water,
            has_solar=capabilities.get("has_solar", False),
            has_battery=capabilities.get("has_battery", False),
            # INSTRUCTION-631B — None with no reading, as on the Home
            # Assistant driver.
            evaporator_temp=system_values.get("evaporator_temp"),
            suction_pressure_kpa=system_values.get("suction_pressure_kpa"),
            compressor_freq_hz=system_values.get("compressor_freq_hz"),
            defrost_active=_defrost_active,
            defrost_valve_pct=_defrost_valve,
            defrost_te_raw_c=(
                system_values.get("defrost_te_raw_c") if _defrost_on else None
            ),
            defrost_suction_bar_g=(
                system_values.get("defrost_suction_bar_g") if _defrost_on else None
            ),
            defrost_te_threshold_raw_c=(
                system_values.get("defrost_te_threshold_raw_c") if _defrost_on else None
            ),
            # INSTRUCTION-628C — the reference of the Te off check, delivered
            # as the three refrigerant inputs are: only while the defrost
            # function is enabled, and None with no reading.
            defrost_unit_air_raw_c=(
                system_values.get("defrost_unit_air_raw_c") if _defrost_on else None
            ),
            defrost_declared_raw=(defrost_declared_value if _defrost_on else None),
            away_mode_active=away_rv.value,
            away_days=away_days_rv.value,
            heat_source_mode_command=(mode_rv.value if mode_rv.source == "external" else ""),
            hp_warmup_minutes_command=(warmup_rv.value if warmup_rv.source == "external" else None),
            forecast_temps=forecast_temps,
            per_zone_away=per_zone_away,
            per_room_comfort_overrides=per_room_comfort,
            occupancy_sensor_states=occupancy_sensor_states,
            window_sensor_states=window_sensor_states,
            # INSTRUCTION-627B — the mean of the room's readbacks, as the Home
            # Assistant driver gives the mean of the room's TRV entities.
            trv_setpoints={
                _r: sum(_vals) / len(_vals)
                for _r, _vals in trv_setpoint_readbacks.items()
            },
            # INSTRUCTION-668B — the mean of the room's TRV temperatures, as
            # the Home Assistant driver gives the mean of the current
            # temperatures of the room's TRV entities.
            trv_temps={
                _r: sum(_vals) / len(_vals)
                for _r, _vals in trv_temperatures.items()
            },
            heat_sources=heat_sources_block,
            source_states=source_states_block,
            timestamp=now,
        )

    def write_outputs(self, outputs: OutputBlock, config: Dict) -> None:
        """Publish OutputBlock to MQTT topics."""
        if not self._mqtt or not self._topic_map:
            return

        # INSTRUCTION-125 / INSTRUCTION-453: fail-safe admission as defence-in-
        # depth. Strict boolean True or shadow; every other value is annunciated
        # as CONTROL.enable_unresolved at layer "mqtt_write". The former
        # per-driver control-enable annunciation is retired — the condition is
        # cross-layer, not MQTT-specific, and one condition carries one name.
        _register_mqtt_events()
        # INSTRUCTION-652 — the value that read_inputs resolved this cycle (the
        # topic, else the config key), so that the pipeline and this gate read
        # one source. Before the first read, the config key.
        _live = getattr(self, "_resolved_control_enabled", MISSING)
        control_enabled = resolve_control_enabled(
            config.get("control_enabled", MISSING) if _live is MISSING else _live,
            layer="mqtt_write",
        )

        prefix = config.get("mqtt", {}).get("topic_prefix", "")

        # ── Hardware commands (HP flow/mode) — active-source routed (279C) ──
        # Resolve active source from the single identity channel (parent
        # Decision 1); write_outputs has no ctx, but config["active_source_name"]
        # is written live every cycle by SSC.
        active_name = config.get("active_source_name")
        sources_by_name = {
            s.get("name", ""): s for s in config.get("heat_sources", [])
        }
        active_src = sources_by_name.get(active_name)

        from qsh.drivers.source_routing import resolve_source_routing
        routing = resolve_source_routing(config, active_src)

        # ── 329 D1: retained active-source annunciation ──────────────────
        # Publish the SSC-selected source to a retained status topic so back
        # ends can disambiguate transition traces (beta report). Edge-gated
        # on the last-published value; retain=True makes it survive both the
        # subscriber's reconnects and QSH restarts. NOT gated on
        # control_enabled — this is observability, not actuation (precedent:
        # the shadow/telemetry block below, "not gated on control_enabled").
        # The unprefixed shape is qsh/status/active_source (Task-3-style
        # empty-prefix default; _prefixed alone returns the bare suffix).
        # DEBUG-only log — no per-cycle operator-log line (T-33).
        if active_name:
            _active_topic = (
                f"{prefix}/status/active_source" if prefix
                else "qsh/status/active_source"
            )
            if active_name != getattr(self, "_last_published_active_source", None):
                self._mqtt.publish(
                    _active_topic, str(active_name), qos=1, retain=True,
                )
                self._last_published_active_source = active_name
                logger.debug("329 D1: published active_source=%s", active_name)

        # ── INSTRUCTION-322B Task 7 — greenfield swarm-state topics ──────
        # Retained banner + 24 h dormancy countdown for standalone (MQTT) installs.
        # Observability, not actuation — NOT gated on control_enabled (precedent:
        # the active_source annunciation above). Edge-gated on the last-published
        # value; the retained countdown is cleared (→ "0") on dormancy-active /
        # recommissioning (banner no longer "pre_shutdown" → countdown None, L-3).
        # Gated on the swarm subsystem being active — a non-swarm install never
        # publishes these (the arbiter, which writes the OutputBlock fields, only
        # runs with a SwarmRuntime).
        if shared_state.get_swarm() is not None:
            self._publish_swarm_state(
                prefix,
                getattr(outputs, "swarm_banner_state", None),
                getattr(outputs, "swarm_dormancy_countdown_hours", None),
            )

        # INSTRUCTION-584 — while the command is off, the flow sent is the
        # off-hold flow (the minimum flow temperature that the user set), not
        # the computed flow.
        _hp_flow = outputs.applied_flow
        if outputs.optimal_mode == "off" and outputs.off_hold_flow is not None:
            _hp_flow = outputs.off_hold_flow

        if outputs.hardware_changed:
            if control_enabled:
                if not routing.dispatch_flow_mode:
                    # Suppress: non-primary active source with no actuator — do NOT
                    # fall through to the shared (primary) topics (parent §1 defect).
                    logger.debug(
                        "Active source '%s' unaddressable — suppressing continuous flow/mode publish",
                        active_name,
                    )
                elif (
                    routing.routed
                    and routing.control_method == "mqtt"
                    and routing.mqtt_flow_topic
                    and routing.mqtt_mode_topic
                ):
                    # Per-source addressing — publish verbatim to this source's topics.
                    # mqtt_mode_topic is the actuation-mode topic selector; the published
                    # value is intentionally the command (optimal_mode), not the observed
                    # readback (applied_mode).  On MQTT installs applied_mode == observed
                    # mode (compute_mode_readback), so publishing it would be self-
                    # fulfilling stuck-off while the HP is idle.
                    self._mqtt.publish(routing.mqtt_flow_topic, str(_hp_flow))
                    self._mqtt.publish(routing.mqtt_mode_topic, outputs.optimal_mode)
                else:
                    # Fall-back: existing shared output_mappings (prefixed) — unchanged path.
                    # field=="applied_mode" is the actuation-mode topic selector; the
                    # published value is intentionally the command (optimal_mode).
                    for om in self._topic_map.output_mappings:
                        if om.field == "applied_flow":
                            self._mqtt.publish(om.topic, str(_hp_flow))
                        elif om.field == "applied_mode":
                            self._mqtt.publish(om.topic, outputs.optimal_mode)
            else:
                logger.debug(
                    "SHADOW MODE: suppressed HP command flow=%.1f mode=%s",
                    outputs.applied_flow, outputs.applied_mode,
                )

        # ── 228A: per-source heat source commands ────────────────────────
        # No legacy fallback to heat_source_command. Single-source installs
        # receive a single-key dict synthesised by HardwareController.
        if outputs.source_changed and outputs.source_command:
            sources_by_name = {
                s.get("name", ""): s for s in config.get("heat_sources", [])
            }
            # 329 D4: default per-source command topic honours mqtt.topic_prefix.
            # Explicit source.mqtt.command_topic overrides remain verbatim
            # (command_topic_for_source handles that). Unprefixed installs:
            # byte-identical legacy default (qsh/heat_source/<slug>/command).
            _cmd_default_prefix = (
                f"{prefix}/heat_source" if prefix else "qsh/heat_source"
            )
            for source_name, cmd in outputs.source_command.items():
                src_cfg = sources_by_name.get(source_name)
                if src_cfg is None:
                    # INSTRUCTION-460 — edge-gated; announce-once-per-process
                    # per source. Was an unconditional per-cycle warning.
                    get_annunciator().entered(
                        "MQTT.dispatch_unknown_source", source=source_name,
                    )
                    continue
                topic = command_topic_for_source(
                    src_cfg, default_prefix=_cmd_default_prefix,
                )
                # 329 D2: on retirement (cmd == "off"), also publish "off" to
                # the source's per-source mode topic verbatim — the continuous
                # flow/mode channel writes that topic while active, so without
                # this the MODE topic retains a stale "heat" after a mid-heat
                # switch (the tester's back end watches the MODE topic). The
                # mode_topic is consumed verbatim by resolve_source_routing
                # (source_routing.py:84-94, no prefixing), so the retirement
                # publish must match it exactly. The incoming source's "heat"
                # mode is NOT published here — the continuous channel owns it
                # (avoids a mode write racing ahead of its paired flow write).
                _mode_topic = (src_cfg.get("flow_control") or {}).get("mode_topic")
                if control_enabled:
                    self._mqtt.publish(topic, cmd, qos=1, retain=False)
                    if cmd == "off" and _mode_topic:
                        self._mqtt.publish(_mode_topic, "off")
                else:
                    logger.debug(
                        "SHADOW MODE: would publish %s -> %s", topic, cmd,
                    )
                    if cmd == "off" and _mode_topic:
                        logger.debug(
                            "SHADOW MODE: would publish %s -> off", _mode_topic,
                        )

        # ── Valve commands (MANUAL-aware per INSTRUCTION-225B) ──
        from qsh import manual_state

        # Build effective setpoints: pipeline output as base, MANUAL substitutions on top.
        # Also inject MANUAL rooms that the pipeline omitted from this cycle's dict, so
        # the override is re-asserted every cycle regardless of pipeline coverage.
        effective_setpoints: Dict[str, float] = dict(outputs.valve_setpoints)
        manual_rooms_active: set = set()
        # INSTRUCTION-591 (T6) — one predicate, shared with the MQTT compute
        # (compute_direct_targets): the manual_state helper below.
        for room, position_pct in manual_state.manual_rooms_and_positions(config).items():
            # Defensive: position_pct cannot be None for a MANUAL entry per
            # set_manual's validation (225A Task 1), but the type is Optional[int]
            # at the dataclass level, so guard explicitly. Skip the room and log
            # rather than crash the publish loop on contract violation.
            if position_pct is None:
                # INSTRUCTION-460 — edge-gated; announce-once-per-process
                # per room. Was an unconditional per-cycle warning.
                get_annunciator().entered(
                    "MQTT.manual_state_contract_violation", room=room,
                )
                continue
            effective_setpoints[room] = float(position_pct)
            manual_rooms_active.add(room)

        # INSTRUCTION-460 — Manual-override membership, annunciated ON_CHANGE
        # and called unconditionally every cycle, outside and above the publish
        # guards. Steady membership emits nothing; any transition emits once,
        # including the release to empty (rooms=()). changed() emits on first
        # observation, so the first cycle of every process writes one INFO line
        # — accepted deliberately, and bound by the steady-state test case:
        # suppressing it would cost the per-instance driver state this design
        # exists to avoid.
        get_annunciator().changed(
            "MQTT.manual_override_membership",
            rooms=tuple(sorted(manual_rooms_active)),
        )

        # INSTRUCTION-460 — hoisted out of the nested guard below so the
        # gate-inconsistency decision after the valve block can evaluate
        # published_auto on cycles where the publish block did not run. That
        # is the clearing cycle of an episode, very often.
        published_auto = 0
        published_manual = 0

        # Decide whether the publish loop runs at all.
        # Any MANUAL active forces the loop on (MANUAL bypasses shadow mode per parent §2.4).
        if outputs.valves_changed or manual_rooms_active:
            if control_enabled or manual_rooms_active:
                for om in self._topic_map.output_mappings:
                    # INSTRUCTION-669C — a Type 2 room's closing degree takes
                    # the position too, as on Home Assistant, where QSH writes
                    # the opening and the closing degree of a Type 2 TRV.
                    if om.field not in ("valve_setpoint", "valve_closing_degree") or not om.room:
                        continue
                    if om.room not in effective_setpoints:
                        continue
                    room_in_manual = om.room in manual_rooms_active
                    if not control_enabled and not room_in_manual:
                        # Shadow mode active AND this room is AUTO — suppress this publish only.
                        continue
                    self._mqtt.publish(om.topic, str(effective_setpoints[om.room]))
                    if room_in_manual:
                        published_manual += 1
                    else:
                        published_auto += 1
            else:
                # Pure AUTO + shadow mode — original V1 behaviour.
                logger.debug(
                    "SHADOW MODE: suppressed %d valve setpoint(s)",
                    len(outputs.valve_setpoints),
                )

        # INSTRUCTION-460 — the gate-inconsistency alarm, entered and exited at
        # one decision point outside both guards.
        #
        # Defence-in-depth: the rising branch should be unreachable, because
        # control_enabled=False AND room not in manual_rooms_active is
        # suppressed in the publish loop above. If it fires, a shadow-mode write
        # happened — the one thing the suppression architecture exists to
        # prevent — so it alarms loud and continues.
        #
        # Episode semantics (OB-01): one annunciation per episode, and every
        # episode. The exit must be evaluated outside the guards because the
        # clearing cycle is very often a cycle on which the publish block did
        # not run. exited() against an unset latch returns before _emit, so the
        # else branch is silent on every healthy cycle.
        if published_auto and not control_enabled:
            get_annunciator().entered(
                "MQTT.manual_gate_inconsistency",
                rooms=tuple(sorted(manual_rooms_active)),
                count=published_auto,
            )
        else:
            get_annunciator().exited("MQTT.manual_gate_inconsistency")

        # ── Type 2 external temperatures (INSTRUCTION-669C) ──
        # The reading of each direct Type 2 room, with its forecast offset,
        # to the external-temperature input of its TRV: the values of the
        # Home Assistant push (valve_control.type2_external_temperature_values),
        # under the same write rule (valves_changed) and the shadow gate.
        if outputs.valves_changed and outputs.type2_external_temps:
            ext_values = type2_external_temperature_values(
                config,
                type2_external_readings(
                    config,
                    outputs.type2_external_temps,
                    getattr(outputs, "type2_external_temps_forecast_offset", None) or {},
                ),
            )
            if control_enabled:
                for om in self._topic_map.output_mappings:
                    if om.field == "trv_external_temperature" and om.room in ext_values:
                        self._mqtt.publish(om.topic, str(ext_values[om.room]))
            else:
                logger.debug(
                    "SHADOW MODE: suppressed %d Type 2 external temperature(s)",
                    len(ext_values),
                )

        # ── Auxiliary boolean outputs (per-room aux actuators, INSTRUCTION-131B) ──
        if outputs.auxiliary_outputs_changed and outputs.auxiliary_outputs:
            aux_cfg = config.get("auxiliary_outputs", {})
            for room, state in outputs.auxiliary_outputs.items():
                room_aux = aux_cfg.get(room, {})
                if not room_aux.get("enabled"):
                    continue
                topic = room_aux.get("mqtt_topic")
                if not topic:
                    outputs.auxiliary_dispatch_failures.add(room)
                    continue
                if control_enabled:
                    payload = "ON" if state else "OFF"
                    try:
                        # retain=True: aux output is desired-state semantics, not
                        # event semantics. Reconnecting subscribers (or restarted
                        # brokers) must receive last commanded state immediately,
                        # otherwise relay state is blacked out until next demand
                        # transition (could be hours). Edge-triggered publish +
                        # retain=True is the standard HA-aware MQTT pattern for
                        # commanded states.
                        self._mqtt.publish(topic, payload, qos=1, retain=True)
                    except Exception as e:
                        logger.warning("MQTT aux dispatch failed for %s: %s", topic, e)
                        outputs.auxiliary_dispatch_failures.add(room)
                else:
                    logger.debug(
                        "SHADOW MODE: suppressed aux %s=%s → %s", room, state, topic
                    )

        # ── Apoptosis dormancy supervisory release (INSTRUCTION-669E) ──
        # The hand-back of INSTRUCTION-322A, as HADriver.write_outputs does it:
        # each surface of the manifest is handed back to native control, in
        # live mode only. In shadow mode nothing is published. Each record gets
        # the unit-local audit fields `dispatched` and `released_at`.
        if outputs.supervisory_release_requested and outputs.supervisory_release:
            released_iso = clock.now_dt(timezone.utc).isoformat()
            for record in outputs.supervisory_release:
                surface = record.get("surface")
                if control_enabled:
                    try:
                        self._release_supervisory_surface(config, surface)
                    except Exception as e:
                        logger.warning(
                            "MQTTDriver: supervisory release failed for %s: %s",
                            surface, e,
                        )
                else:
                    logger.debug(
                        "SHADOW MODE: suppressed supervisory release → %s", surface
                    )
                record["dispatched"] = control_enabled
                record["released_at"] = released_iso

        # ── TRV setpoints ──
        # Gated on control_enabled. Shadow mode suppresses actuation but still
        # allows shadow-entity publishes below for operator visibility.
        if outputs.trv_setpoints:
            if control_enabled:
                for om in self._topic_map.output_mappings:
                    if om.field == "trv_setpoint" and om.room and om.room in outputs.trv_setpoints:
                        self._mqtt.publish(om.topic, str(outputs.trv_setpoints[om.room]))
            else:
                logger.debug(
                    "SHADOW MODE: suppressed %d TRV setpoint(s)",
                    len(outputs.trv_setpoints),
                )

        # Telemetry — not gated on control_enabled (shadow mode still publishes observable state)
        # ── Shadow entities (dual-publish transition — 36C Task 8) ──
        if outputs.shadow_changed and config.get("publish_mqtt_shadow", True):
            base = _shadow_base(prefix)
            legacy_enabled = config.get("mqtt_legacy_shadow_topics", True)

            for key, value in outputs.shadow_entities.items():
                val_str = str(value)
                # Clean topic: strip entity type prefix and qsh_ prefix
                # e.g. "input_number.qsh_total_demand" → "total_demand"
                clean_key = key.split(".")[-1].replace("qsh_", "")
                self._mqtt.publish(f"{base}/shadow/{clean_key}", val_str)

                # Legacy topic (deprecated — removed in next major version)
                if legacy_enabled:
                    self._mqtt.publish(f"{base}/shadow/{key}", val_str)

            # Operating state (always clean form)
            self._mqtt.publish(f"{base}/shadow/operating_state", outputs.operating_state)

            # INSTRUCTION-494 — machine-enum + attributes topics backing the
            # HA MQTT Discovery entities (Task 5b). Same base/not-gated-on-
            # control_enabled telemetry precedent as operating_state above.
            self._mqtt.publish(
                f"{base}/shadow/operating_state_code",
                outputs.operating_state_code or "unknown",
            )
            self._mqtt.publish(
                f"{base}/shadow/operating_state_attributes",
                json.dumps(
                    {
                        "display_state": outputs.operating_state,
                        "control_mode": "live" if control_enabled else "shadow",
                    }
                ),
            )

        # ── Notifications ──
        if outputs.notifications:
            notif_topic = f"{prefix}/notifications" if prefix else "qsh/notifications"
            for notif in outputs.notifications:
                self._mqtt.publish(notif_topic, json.dumps(notif))

    def _publish_swarm_state(
        self, prefix: str, banner: Optional[str], countdown_hours: Optional[int]
    ) -> None:
        """Publish the greenfield swarm-state topics retained, edge-gated on the
        last-published value (INSTRUCTION-322B Task 7). The countdown is published
        as an integer string of hours; outside the pre-shutdown window
        (countdown_hours is None) it is cleared to "0" so a late subscriber does
        not see a frozen stale countdown (L-3)."""
        if not self._mqtt:
            return
        banner_topic = (
            f"{prefix}/swarm/state/quarantine_banner" if prefix
            else "qsh/swarm/state/quarantine_banner"
        )
        countdown_topic = (
            f"{prefix}/swarm/state/dormancy_countdown" if prefix
            else "qsh/swarm/state/dormancy_countdown"
        )
        if banner != self._last_published_swarm_banner:
            self._mqtt.publish(banner_topic, banner or "", qos=1, retain=True)
            self._last_published_swarm_banner = banner
        # None → cleared retained countdown ("0") so late subscribers see no stale
        # value once dormancy is active / recommissioned (L-3).
        countdown_payload = str(int(countdown_hours)) if countdown_hours is not None else "0"
        if countdown_payload != self._last_published_dormancy_countdown:
            self._mqtt.publish(countdown_topic, countdown_payload, qos=1, retain=True)
            self._last_published_dormancy_countdown = countdown_payload

    def apply_failsafe(self, config: Dict, safe_flow: float = 40.0, safe_mode: str = "heat") -> None:
        """Publish safe-state commands to MQTT with retry.

        Retry policy: 3 attempts, 2-second intervals, 5-second timeout per
        publish. If all retries fail, log at CRITICAL — the HP's native
        firmware continues on its own safety logic (antifreeze, overheat,
        flow/pressure limits). QSH's failsafe is an optimisation-layer
        courtesy, not a safety-critical interlock.
        """
        if not self._mqtt or not self._topic_map:
            logger.critical(
                "FAILSAFE: MQTT client or topic map not available — "
                "HP running on native controls"
            )
            return

        # 329 Task 5 — resolve the active source's routing once, and the
        # per-source command-topic default prefix, for the per-source publishes
        # added below. Active source from the single identity channel, falling
        # back to heat_sources[0] (cold-start / unset).
        from qsh.drivers.source_routing import resolve_source_routing

        _prefix = config.get("mqtt", {}).get("topic_prefix", "")
        _cmd_default_prefix = (
            f"{_prefix}/heat_source" if _prefix else "qsh/heat_source"
        )
        _heat_sources = config.get("heat_sources", []) or []
        _active_name = config.get("active_source_name")
        _by_name = {s.get("name", ""): s for s in _heat_sources}
        _active_src = _by_name.get(_active_name) or (
            _heat_sources[0] if _heat_sources else None
        )
        _active_resolved_name = (
            (_active_src or {}).get("name") if _active_src else None
        )
        _failsafe_routing = resolve_source_routing(config, _active_src)

        max_retries = 3
        retry_interval = 2  # seconds

        for attempt in range(1, max_retries + 1):
            try:
                logger.warning(
                    "FAILSAFE (attempt %d/%d): publishing flow=%.1f mode=%s",
                    attempt, max_retries, safe_flow, safe_mode,
                )
                # Shared output mappings — kept for maximal legacy reach.
                for om in self._topic_map.output_mappings:
                    if om.field == "applied_flow":
                        self._mqtt.publish(om.topic, str(safe_flow))
                    elif om.field == "applied_mode":
                        self._mqtt.publish(om.topic, safe_mode)

                # 329 Task 5 — the active source's per-source topics receive the
                # safe state when it is routed-mqtt (otherwise the shared topics
                # above ARE its actuator). Every NON-active source receives an
                # explicit "off" on its command topic and (when configured) its
                # mode topic — owner disposition 11 June 2026: mirror teardown's
                # all-off rationale and close the boot→first-edge and
                # crash-restart stale-retained-"heat" windows (recorded as
                # reviewer 328-V1 LOW-2, acknowledged at INSTRUCTION-328 V2 §1)
                # during the one event designed to drive safe state. "heat" is
                # NEVER published to a non-active source — a dual-source failsafe
                # must not light both burners.
                if (
                    _failsafe_routing.routed
                    and _failsafe_routing.control_method == "mqtt"
                    and _failsafe_routing.mqtt_flow_topic
                    and _failsafe_routing.mqtt_mode_topic
                ):
                    self._mqtt.publish(
                        _failsafe_routing.mqtt_flow_topic, str(safe_flow),
                    )
                    self._mqtt.publish(
                        _failsafe_routing.mqtt_mode_topic, safe_mode,
                    )
                for _src in _heat_sources:
                    if _src.get("name") == _active_resolved_name:
                        continue
                    self._mqtt.publish(
                        command_topic_for_source(
                            _src, default_prefix=_cmd_default_prefix,
                        ),
                        "off",
                        qos=1,
                        retain=False,
                    )
                    _src_mode = (_src.get("flow_control") or {}).get("mode_topic")
                    if _src_mode:
                        self._mqtt.publish(_src_mode, "off")

                logger.warning("FAILSAFE: safe state published successfully")
                return
            except Exception as e:
                logger.error(
                    "FAILSAFE (attempt %d/%d) failed: %s",
                    attempt, max_retries, e,
                )
                if attempt < max_retries:
                    time.sleep(retry_interval)

        logger.critical(
            "FAILSAFE: all %d publish attempts failed — "
            "HP running on native firmware controls (antifreeze, overheat, "
            "flow/pressure limits). This is equivalent to QSH-not-installed state.",
            max_retries,
        )

    def get_resolved_controls(self) -> List[Dict[str, Any]]:
        """INSTRUCTION-438 D8 (36C Task 4) — ControlSource-shaped provenance
        for each resolved control key.

        Read-only conversion of self._last_resolved (written every
        read_inputs, so same-cycle fresh when called after the pipeline run).
        None → "" is the declared wire encoding of absence (D8a): the
        three-state truth table (internal / external-connected /
        external-configured-but-unavailable) is preserved exactly under the
        coercion. Empty dict ⇒ [] — absence is reportable, fabrication
        forbidden.
        """
        out: List[Dict[str, Any]] = []
        for key, rv in self._last_resolved.items():
            out.append({
                "key": key,
                "value": rv.value,
                "source": rv.source,
                "external_id": rv.external_id if rv.external_id is not None else "",
                "external_raw": rv.external_raw if rv.external_raw is not None else "",
            })
        return out

    def get_forecast_provider(self):
        """Return MQTTForecastProvider when mqtt.inputs.forecast.topic is
        configured (surfaced via config_entities["forecast_mqtt_topic"] by
        config.py per INSTRUCTION-220C Task 2); else NullForecastProvider.

        INSTRUCTION-220C activation of 220A's stub. Provider instance cached
        on self._forecast_provider after first construction. Per parent §2.6:
        this method is not invoked by main.py in production until 220D
        clearance — during the 220C->220D window the method exists and is
        callable from test code only.

        Loud-guard on pre-setup invocation (parent §2.6 + 220B V2 H-1
        disposition pattern): if get_forecast_provider() is called before
        self._mqtt is set (i.e., before setup()), raise RuntimeError —
        Protocol contract violation. Returning a stale NullForecastProvider
        would poison the cache permanently.
        """
        if hasattr(self, "_forecast_provider"):
            return self._forecast_provider
        # V2 M-1 fold: defensive hasattr pattern aligned with 220B V2's loud-guard.
        # MQTTDriver.__init__ does initialise self._mqtt = None (driver.py:203),
        # so `is None` check would work — but hasattr is robust to any future
        # __init__ refactor that defers initialisation.
        if not hasattr(self, "_mqtt") or self._mqtt is None:
            raise RuntimeError(
                "MQTTDriver.get_forecast_provider() called before setup() — "
                "Protocol contract violation. setup() must complete (establishing "
                "self._mqtt as a connected MQTTClient) before forecast provider "
                "construction."
            )
        forecast_topic = (
            self._config.get("entities", {}).get("forecast_mqtt_topic", "").strip()
        )
        if not forecast_topic:
            from ...forecast.providers.null import NullForecastProvider
            self._forecast_provider = NullForecastProvider()
        else:
            from ...forecast.providers.mqtt import MQTTForecastProvider
            self._forecast_provider = MQTTForecastProvider(
                mqtt_client=self._mqtt,
                topic=forecast_topic,
                topic_prefix=self._prefix,
            )
        return self._forecast_provider

    def wait(self) -> None:
        """Block for one cycle interval."""
        time.sleep(self._cycle_interval)

    def _release_supervisory_surface(self, config: Dict, surface: Any) -> bool:
        """INSTRUCTION-669E — hand one supervisory surface back to native
        control on apoptosis dormancy, as hardware_dispatch.
        release_supervisory_surface does on Home Assistant (INSTRUCTION-322A):

        - ``hp_mode``, ``shoulder_command``: ``heat`` for the active source on
          the mode topic of the continuous flow/mode channel (its per-source
          mode topic when it is routed by MQTT, else each shared
          ``applied_mode`` mapping, else nothing), with no flow (owner rulings
          669-R7, 669-R9); then the commands of
          ``source_routing.release_source_commands`` (``heat`` to the active
          source, ``off`` to each other source) on the command topics, and
          ``off`` on the ``flow_control.mode_topic`` of each other source, in
          the forms of the per-source command publish (228A, 329 D2, 329 D4);
        - ``hp_flow_setpoint``: nothing; the flow writes stop;
        - ``trv_position``, ``type2_external_temp``: each direct Type 1 room
          to 100 on its ``valve_setpoint`` topics; each direct Type 2 room to
          100 on its ``valve_setpoint`` topics and 0 on its
          ``valve_closing_degree`` topics;
        - ``auxiliary_output``: ``OFF``, retained, on the topic of each
          enabled auxiliary output.

        Returns True when a publish was made. The caller gates on
        control_enabled; the 225A manual carve-out is not used.
        """
        if self._mqtt is None or self._topic_map is None:
            return False
        published = False
        if surface in ("hp_mode", "shoulder_command"):
            from qsh.drivers.source_routing import (
                release_active_source,
                release_source_commands,
                resolve_source_routing,
            )

            # The active source's mode, by the topic rule of the continuous
            # flow/mode publish of write_outputs, with no flow.
            routing = resolve_source_routing(config, release_active_source(config))
            if (
                routing.dispatch_flow_mode
                and routing.routed
                and routing.control_method == "mqtt"
                and routing.mqtt_flow_topic
                and routing.mqtt_mode_topic
            ):
                self._mqtt.publish(routing.mqtt_mode_topic, "heat")
                published = True
            elif routing.dispatch_flow_mode:
                for om in self._topic_map.output_mappings:
                    if om.field == "applied_mode":
                        self._mqtt.publish(om.topic, "heat")
                        published = True
            # The per-source commands, by the topic rule and the publish forms
            # of the per-source command publish of write_outputs.
            prefix = config.get("mqtt", {}).get("topic_prefix", "")
            _cmd_default_prefix = (
                f"{prefix}/heat_source" if prefix else "qsh/heat_source"
            )
            sources_by_name = {
                s.get("name", ""): s for s in config.get("heat_sources", []) or []
            }
            for source_name, cmd in release_source_commands(config).items():
                src_cfg = sources_by_name[source_name]
                self._mqtt.publish(
                    command_topic_for_source(src_cfg, default_prefix=_cmd_default_prefix),
                    cmd, qos=1, retain=False,
                )
                _mode_topic = (src_cfg.get("flow_control") or {}).get("mode_topic")
                if cmd == "off" and _mode_topic:
                    self._mqtt.publish(_mode_topic, "off")
                published = True
            return published
        if surface == "hp_flow_setpoint":
            return False
        if surface in ("trv_position", "type2_external_temp"):
            release = {room: {"valve_setpoint": 100.0} for room in get_all_type1_rooms(config)}
            for room in get_all_type2_rooms(config):
                release[room] = {"valve_setpoint": 100.0, "valve_closing_degree": 0.0}
            for om in self._topic_map.output_mappings:
                value = release.get(om.room, {}).get(om.field)
                if value is not None:
                    self._mqtt.publish(om.topic, str(value))
                    published = True
            return published
        if surface == "auxiliary_output":
            for _room, room_aux in (config.get("auxiliary_outputs", {}) or {}).items():
                if not isinstance(room_aux, dict) or not room_aux.get("enabled"):
                    continue
                topic = room_aux.get("mqtt_topic")
                if topic:
                    self._mqtt.publish(topic, "OFF", qos=1, retain=True)
                    published = True
            return published
        logger.warning(
            "MQTTDriver: supervisory release of unknown surface '%s' — skipped", surface
        )
        return False

    # ── Manual override (INSTRUCTION-225B) ─────────────────────────────

    def apply_manual_position(self, room: str, position_pct: int, config: Dict) -> bool:
        """Publish an immediate MANUAL valve_setpoint for one room to MQTT.

        Fan-out over multi-topic rooms matches the AUTO write loop — every
        topic mapped to this room with field == 'valve_setpoint' receives the
        published value. Returns True if at least one topic was published,
        False on disconnected MQTT / indirect room / no matching mapping.
        Does not raise.
        """
        if not self._mqtt or not self._topic_map:
            logger.debug("MQTT not connected — MANUAL publish dropped for %s", room)
            return False

        try:
            from qsh import manual_state
            direct_rooms = set(manual_state.configured_direct_rooms(config))
        except Exception as e:  # noqa: BLE001 — defensive; never crash the hot path
            logger.warning("manual_state.configured_direct_rooms() failed: %s", e)
            return False

        if room not in direct_rooms:
            logger.info("Room %r is not a configured direct TRV; MANUAL publish skipped", room)
            return False

        pct = max(0, min(100, int(position_pct)))
        published = 0
        for om in self._topic_map.output_mappings:
            # INSTRUCTION-669C — a Type 2 room's closing degree takes the position too.
            if om.field in ("valve_setpoint", "valve_closing_degree") and om.room == room:
                try:
                    self._mqtt.publish(om.topic, str(float(pct)))
                    published += 1
                except Exception as e:  # noqa: BLE001
                    logger.warning("MQTT publish failed for %s -> %s: %s", room, om.topic, e)

        if published:
            logger.info("MANUAL: published %d topic(s) for %s at %d%%", published, room, pct)
        return published > 0

    def manual_state_snapshot(self, config: Dict) -> Dict[str, Any]:
        """Return MANUAL/AUTO state for every configured direct TRV."""
        from qsh import manual_state
        rooms = manual_state.configured_direct_rooms(config)
        return {r: manual_state.get(r) for r in rooms}
