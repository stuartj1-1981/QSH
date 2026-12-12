"""Home Assistant I/O driver — wraps existing fetch/write functions.

Implements the IODriver protocol by delegating to the existing sensor,
hardware, and utility modules.  No new HA logic lives here; this is
strictly a mapping layer between InputBlock/OutputBlock and the legacy
function signatures.
"""

from __future__ import annotations

import logging
import time
from datetime import timezone
from typing import Any, Callable, Dict, List, Optional

from ...forecast.compute import derive_daily_lows
from ...signal_bus import InputBlock, OutputBlock, derive_cooling_active_for_source
from ...utils import MISSING, note_control_source, resolve_control_enabled
from ... import clock


def _read_dfan_control_state(_config: Dict, entity_id: str) -> Optional[bool]:
    """Read the dfan control HA entity as a tri-state.

    Returns:
        True  — entity exists and state is 'on'
        False — entity exists and state is 'off' (or any non-'on' state
                that is NOT a sentinel below)
        None  — entity is missing, HA returned no state, or the state is a
                transient sentinel ('unavailable' / 'unknown'). The resolver
                interprets None as "fall back to internal key
                control_enabled". Critical for installs that do not
                configure the entity at all and for transient HA outages.
    """
    from .integration import fetch_ha_entity
    raw = fetch_ha_entity(entity_id, default=None)
    if raw is None or raw in ("unavailable", "unknown"):
        return None
    return raw == "on"


# INSTRUCTION-598 — one TransportHold per input kind, made on first use.
_HOLDS: Dict[str, Any] = {}


def _transport_hold(kind: str):
    from .integration import TransportHold
    hold = _HOLDS.get(kind)
    if hold is None:
        hold = _HOLDS[kind] = TransportHold(kind)
    return hold


def _read_dfan_control_state_held(config: Dict, entity_id: str) -> Optional[bool]:
    """INSTRUCTION-598 — _read_dfan_control_state, with the transport hold of
    the shadow state only. A valid 'off' (False) that this process read not
    more than TRANSPORT_HOLD_LIMIT_S before is held while the HA channel is
    down. With no such reading, or after that time, the resolver falls back to
    control_enabled, as at the pin (OI-8, owner ruling R5). A valid 'on'
    (True) is not held: on a transport fault the resolver falls back to
    control_enabled, as at the pin (OI-8, owner ruling R4)."""
    state = _read_dfan_control_state(config, entity_id)
    hold = _transport_hold("control_enabled")
    if state is False:
        hold.fresh(entity_id, entity_id, False)
        return False
    if state is True:
        hold.drop(entity_id, entity_id)
        return True
    return hold.held(entity_id, entity_id)


def _occupancy_reading(room: str, entity_id: str, raw: Any) -> "tuple[str, str]":
    """INSTRUCTION-598 — (state, signal quality) of a room occupancy sensor.
    'on' or 'off' is good. On a transport fault the last valid reading is held
    and reported 'stale'. Anything else is 'unavailable', and SensorController
    applies the room's occupancy_fallback."""
    hold = _transport_hold("occupancy")
    if raw in ("on", "off"):
        hold.fresh(room, entity_id, raw)
        return raw, "good"
    held = hold.held(room, entity_id)
    if held is not None:
        return held, "stale"
    return "unavailable", "unavailable"


def _resolve_cooling_sensor_entity(config: Dict) -> Optional[str]:
    """Entity id mapped to the active heat source's optional cooling-status
    sensor (heat_sources[i].sensors.cooling_active), absent-tolerant.

    INSTRUCTION-364 — prefers the entry whose name matches active_source_name;
    falls back to the first source, then the singular legacy heat_source block.
    Returns None when nothing is mapped (⇒ pure 363 hydraulic detection).
    """
    active = config.get("active_source_name")
    chosen: Optional[Dict] = None
    for src in config.get("heat_sources", []) or []:
        if not isinstance(src, dict):
            continue
        if active is not None and src.get("name") == active:
            chosen = src
            break
        if chosen is None:
            chosen = src
    if chosen is not None:
        ent = (chosen.get("sensors") or {}).get("cooling_active")
        if ent:
            return ent
    return (config.get("heat_source", {}).get("sensors", {}) or {}).get("cooling_active")


class HADriver:
    """Home Assistant implementation of the IODriver protocol."""

    def __init__(self):
        self._cycle_interval = 30  # seconds between cycles
        # INSTRUCTION-652 — the live value that read_inputs resolved this
        # cycle; MISSING until the first read.
        self._resolved_control_enabled = MISSING
        # 158B V2 (Finding 2): tariff-rate consumer callback. Registered
        # exclusively from qsh/main.py via set_tariff_rate_consumer() and
        # called each cycle after rates parse. Driver does not know what
        # consumes the rates and does not import the consumer's class.
        self._tariff_rate_consumer: Optional[Callable[[List], None]] = None
        # INSTRUCTION-427 D5 — HA absent-room observable (process-scope,
        # observe-only). Rooms configured but absent from room_temps post-fetch
        # (dead sensor). The live signal_quality/stale_rooms are unchanged.
        self._last_ha_room_absent: dict = {}

    def set_tariff_rate_consumer(
        self, consumer: Optional[Callable[[List], None]]
    ) -> None:
        """Register a callable invoked each cycle with the parsed tariff
        rate slots. None unregisters. Called by qsh/main.py during
        startup binding; not intended for runtime rebinding.

        Contract: the callable MUST NOT raise. If it does, the exception
        propagates and breaks the input read — the registration site is
        responsible for choosing a non-raising callable (e.g. methods
        that themselves catch and log internally). This is deliberate;
        the driver does not silently swallow registration-site bugs.
        """
        self._tariff_rate_consumer = consumer

    # ── IODriver protocol ──────────────────────────────────────────────

    def setup(self, config: Dict) -> Dict[str, Any]:
        """One-time startup: init octopus."""
        from .hardware_dispatch import get_current_heat_source_mode
        from . import octopus_hp_control as octopus_api

        # INSTRUCTION-220B — cache config for get_forecast_provider() consumption.
        # Protocol contract requires the method to be callable after setup() returns.
        self._config_cache = config

        # dfan_control_toggle is now read each cycle via resolve_value (INSTRUCTION-36A).
        # Changes in HA propagate within one cycle; Web UX changes sync back to HA.
        dfan_entity = config.get("entities", {}).get("dfan_control_toggle")
        if dfan_entity:
            logging.info(
                "dfan_control: live read from %s (bidirectional sync active)",
                dfan_entity,
            )

        # Init Octopus direct API only when control routing actually uses it.
        # INSTRUCTION-234: has_octopus alone is not sufficient -- it signals an
        # Octopus *tariff* API key is present, which says nothing about whether
        # the heat pump is Octopus-managed. The routing decision (made in
        # qsh/config.py and qsh/validate_yaml.py against the same predicate)
        # is the single source of truth for whether the direct API is in play.
        if config.get("has_octopus") and config.get("control_method") == "octopus_api":
            octopus_cfg = config.get("octopus_config", {})
            init_ok = octopus_api.init(
                api_key=octopus_cfg.get("api_key", ""),
                hp_euid=octopus_cfg.get("hp_euid", ""),
                account_number=octopus_cfg.get("account_number", ""),
                zone_entity_id=octopus_cfg.get("zone_entity_id", ""),
            )
            if init_ok:
                logging.info("Octopus Energy API initialized")
            else:
                # has_octopus=True but credentials missing -- config broke
                # between validator and runtime. Most common cause:
                # hp_euid/zone_entity_id auto-derive from
                # heat_source.flow_control.entity_id failed (e.g. multi-zone
                # Cosy entity with `_zone_N` suffix on a build predating
                # INSTRUCTION-190, or non-Octopus climate entity). See
                # INSTRUCTION-190 background section for the full diagnosis
                # path.
                logging.warning(
                    "Octopus Energy API NOT initialised despite has_octopus=True. "
                    "Control method 'octopus_api' will fail every cycle. "
                    "Check energy.octopus.hp_euid and energy.octopus.zone_entity_id "
                    "in qsh.yaml -- set explicitly if auto-derive from "
                    "heat_source.flow_control.entity_id failed."
                )

        prev_mode = get_current_heat_source_mode(config)
        self._cycle_interval = config.get("cycle_interval", 30)

        # INSTRUCTION-225A — manual-state foundation. V2 in-memory contract:
        # init() resets the in-process map; restart returns every direct TRV
        # to AUTO. Operator MANUAL settings do NOT survive a process restart.
        from ... import manual_state
        manual_state.init(config)
        _direct_count = len(manual_state.configured_direct_rooms(config))
        if _direct_count > 0:
            logging.info(
                "manual_state: %d direct TRVs configured; all start in AUTO on restart "
                "(transient state, INSTRUCTION-225A V2)",
                _direct_count,
            )

        return {"prev_mode": prev_mode}

    def teardown(self, controllers: List) -> None:
        """Graceful shutdown — persist controller state."""
        try:
            from ...pipeline import save_pipeline_state

            save_pipeline_state(controllers)
        except Exception as e:
            logging.error(f"HADriver: failed to save state on shutdown: {e}")

    def wait(self) -> None:
        """Block for one cycle interval."""
        time.sleep(self._cycle_interval)

    def apply_failsafe(self, config: Dict, safe_flow: float = 40.0, safe_mode: str = "heat") -> None:
        """Apply safe defaults via HA Supervisor API."""
        from .hardware_dispatch import apply_failsafe as _ha_failsafe

        _ha_failsafe(config, safe_flow=safe_flow, safe_mode=safe_mode)

    def get_forecast_provider(self):
        """Return HAForecastProvider when entities.forecast_weather is configured,
        else NullForecastProvider.

        INSTRUCTION-220B activation. Loud-guard on pre-setup invocation per
        V1 reviewer H-1 disposition: get_forecast_provider() called before
        setup() (i.e., before self._config_cache is set) raises RuntimeError.
        The Protocol contract states 'called once during pipeline build';
        pre-setup invocation is a contract violation, not a recoverable state.

        Per parent §2.6: this method is not invoked by main.py in production
        until 220D wiring lands. During the 220B->220D window the method
        exists and is exercised by test code only.
        """
        if hasattr(self, "_forecast_provider"):
            return self._forecast_provider
        if not hasattr(self, "_config_cache"):
            raise RuntimeError(
                "HADriver.get_forecast_provider() called before setup() — "
                "Protocol contract violation. setup(config) must complete "
                "(establishing self._config_cache) before forecast provider "
                "construction."
            )
        forecast_entity = (
            self._config_cache.get("entities", {}).get("forecast_weather", "").strip()
        )
        if not forecast_entity:
            from ...forecast.providers.null import NullForecastProvider
            self._forecast_provider = NullForecastProvider()
        else:
            from ...forecast.providers.ha import HAForecastProvider
            self._forecast_provider = HAForecastProvider(forecast_entity)
        return self._forecast_provider

    def get_resolved_controls(self) -> List[Dict[str, Any]]:
        """INSTRUCTION-544A (INSTRUCTION-438 D8 pattern) — ControlSource-shaped
        provenance for the four setpoints and the two flow limits.

        Resolves each control fresh against self._config_cache — set at
        setup() and mutated in place every cycle by resolve_external_setpoints
        / get_flow_temp_limits (same dict object), so this reads the current
        operator-key/entity-derived values. Absent config_cache (called
        before setup()) ⇒ [] — absence is reportable, fabrication forbidden.

        The `key` vocabulary is fixed by an existing consumer:
        HeatSourceSettings.tsx selects rows by cs.key === 'flow_min' /
        'flow_max'; the four setpoint rows take the operator key names
        resolve_external_setpoints reads as its internal_key (T1).
        """
        from .integration import fetch_ha_entity
        from ...utils import safe_float
        from ..resolve import resolve_value

        config = getattr(self, "_config_cache", None)
        if config is None:
            return []

        def _read_fn(_config: Dict, entity_id: str):
            raw = fetch_ha_entity(entity_id, default=None)
            if raw in (None, "unavailable", "unknown", ""):
                return None
            return safe_float(raw, None)

        _pid_target_entity = (config.get("entities", {}) or {}).get("pid_target_temperature", "")
        _comfort_entity_key = (
            "entities.pid_target_temperature" if _pid_target_entity else "entities.comfort_temp"
        )

        specs = [
            ("pid_target_internal", _comfort_entity_key, "pid_target_internal", 20.0),
            (
                "antifrost_oat_threshold_internal", "entities.antifrost_oat_threshold",
                "antifrost_oat_threshold_internal", 7.0,
            ),
            (
                "hp_min_output_kw_internal", "entities.shoulder_threshold",
                "hp_min_output_kw_internal", 2.0,
            ),
            (
                "overtemp_protection_internal", "entities.overtemp_protection",
                "overtemp_protection_internal", 23.0,
            ),
            ("flow_min", "entities.flow_min_temp", "flow_min_internal", 25.0),
            ("flow_max", "entities.flow_max_temp", "flow_max_internal", 50.0),
        ]

        out: List[Dict[str, Any]] = []
        for key, entity_key, internal_key, default in specs:
            rv = resolve_value(
                config,
                entity_key=entity_key,
                internal_key=internal_key,
                default=default,
                read_fn=_read_fn,
            )
            out.append({
                "key": key,
                "value": rv.value,
                "source": rv.source,
                "external_id": rv.external_id if rv.external_id is not None else "",
                "external_raw": rv.external_raw if rv.external_raw is not None else "",
            })
        return out

    @property
    def is_realtime(self) -> bool:
        return True

    # ── Read ───────────────────────────────────────────────────────────

    @staticmethod
    def _compute_room_absent(config: Dict, room_temps) -> dict:
        """INSTRUCTION-427 D5(a) — configured rooms absent from room_temps
        post-fetch (dead sensor produced no value; the grade loop never grades
        it, so it defaults 'good' downstream — ING-3). The sole ungraded stream:
        a room-cardinality in lieu of a grade pair. Observe-only — never fails
        ingestion; the live signal_quality/stale_rooms are unchanged (F1 owns
        any correction)."""
        try:
            configured = set((config or {}).get("rooms", {}) or {})
            present = set(room_temps or {})
            absent = sorted(configured - present)
            return {"rooms": absent, "absent_count": len(absent)}
        except Exception:  # noqa: BLE001 — observe-only, never fail ingestion
            return {"rooms": [], "absent_count": 0}

    def read_inputs(self, config: Dict) -> InputBlock:
        """Fetch all external signals from Home Assistant."""
        from .integration import fetch_ha_entity
        from .sensor_fetcher import (
            fetch_all_sensor_data,
            fresh_independent_sensors,
            get_flow_temp_limits,
            resolve_external_setpoints,
            resolve_hp_warmup_command,
        )
        from ...tariff.octopus_electricity import parse_octopus_rate_array, pick_octopus_rate
        from ...tariff.static_export import resolve_static_export_rate

        # Resolve external setpoint overrides into config dict (INSTRUCTION-42A)
        resolve_external_setpoints(config)

        # Comfort target from config (now holds resolved value — INSTRUCTION-24/42A)
        target_temp = config.get("comfort_temp", 20.0)

        # Fetch all sensor data via existing aggregator
        sensor_data = fetch_all_sensor_data(config, target_temp)

        # dfan_control: read from HA entity if configured, else fall back to
        # config["control_enabled"]. INSTRUCTION-125: collapsed from
        # dfan_control_internal.
        #
        # INSTRUCTION-453: the internal fallback is admitted, not trusted.
        # default=MISSING (not False) because resolve_value returns `default`
        # only when BOTH the external read and the internal key are absent —
        # exactly the case the payload should name. An entity reporting
        # 'unavailable'/'unknown' does NOT arrive here as None: resolve_value
        # falls through to the config value, so availability transients
        # annunciate nothing (§1.3).
        from ..resolve import resolve_value as _resolve_value
        _dfan_rv = _resolve_value(
            config,
            entity_key="entities.dfan_control_toggle",
            internal_key="control_enabled",
            default=MISSING,
            read_fn=_read_dfan_control_state_held,
        )
        control_enabled = resolve_control_enabled(_dfan_rv.value, layer="ha_read")
        # INSTRUCTION-652 — write_outputs reads this value, and a toggle that
        # disagrees with the config key is reported.
        self._resolved_control_enabled = control_enabled
        note_control_source("ha", _dfan_rv, config)

        # INSTRUCTION-159B Task 5 V2: dual-source HA tariff fetch.
        #
        # Current-day: 3 retries on empty (existing critical-path behaviour).
        # Next-day: 1 attempt only — planning-grade enhancement; missed cycle is
        #           recovered on the next 30s tick. Asymmetric retry budget
        #           caps per-cycle HA fetch attempts under outage at 4
        #           (vs 6 if both ran 3 retries), limiting circuit-breaker trip
        #           rate to ~+33% of the pre-159B baseline rather than +100%.
        #
        # Warning suppression: hour<16 applied symmetrically. parse_octopus_rate_array
        # warns on empty by default; next-day is structurally empty every cycle
        # 00:00-~16:00 daily on HACS-brokered installs. Internal-entry malformed
        # warnings (octopus_electricity.py:105) are not gated and surface
        # independently for genuinely-bad payloads.
        from datetime import timezone

        elec_section = config.get("energy", {}).get("electricity", {}) if isinstance(config.get("energy"), dict) else {}
        if not isinstance(elec_section, dict):
            elec_section = {}
        rates_entity = elec_section.get("rates_entity")
        rates_entity_next = elec_section.get("rates_entity_next")
        if not rates_entity:
            # DEPRECATED-159B: legacy entities.current_day_rates fallback.
            # Retained because the factory at qsh/tariff/__init__.py no longer
            # populates this key — the only remaining consumer is this driver
            # branch, and only on installs whose YAML still carries the legacy
            # entities-map shape because no per-fuel ha_entity save has triggered
            # the 150C migration yet.
            #
            # Removal trigger: when fleet telemetry confirms zero installs are
            # reading tariff rates via this branch — re-evaluate at the next
            # fleet sweep. Until then this branch is the only path that keeps
            # legacy-shape installs working post-159B.
            #
            # Surfaced in tests as test_legacy_entities_path_fallback_until_
            # deprecation_clearance (Task 6) so removal candidacy is visible
            # in the test log on every CI run.
            rates_entity = config.get("entities", {}).get("current_day_rates")
            rates_entity_next = None

        suppress_empty = clock.now_dt(timezone.utc).hour < 16

        def _fetch_and_parse(entity_id, label, max_retries):
            """Fetch a rate entity and parse, retrying on empty up to
            (max_retries - 1) additional times. Returns the parsed list (or
            empty)."""
            rates_raw = fetch_ha_entity(entity_id, "rates", default=[])
            parsed = parse_octopus_rate_array(rates_raw, suppress_warning=suppress_empty)
            attempts = 1
            while not parsed and attempts < max_retries:
                attempts += 1
                logging.warning(
                    "HADriver: %s rates retry %d/%d...", label, attempts, max_retries
                )
                rates_raw = fetch_ha_entity(entity_id, "rates", default=[])
                parsed = parse_octopus_rate_array(rates_raw, suppress_warning=suppress_empty)
            return parsed

        current_array = []
        next_array = []
        if rates_entity:
            current_array = _fetch_and_parse(rates_entity, "current_day", max_retries=3)
        if rates_entity_next:
            next_array = _fetch_and_parse(rates_entity_next, "next_day", max_retries=1)

        # Current-day slots come first — they cover earlier UTC times. The
        # provider's pick_octopus_rate() is chronological-array agnostic; it
        # selects the slot covering "now" from any chronological array.
        tariff_rates = current_array + next_array

        # 158B V2 Task 5b: invoke the registered tariff-rate consumer. No
        # isinstance, no pipeline reach-around. The consumer is bound
        # exactly once at startup by qsh/main.py.
        if tariff_rates and self._tariff_rate_consumer is not None:
            self._tariff_rate_consumer(tariff_rates)

        # Pre-calculate current rate and export rate
        fallback_rate = config.get("fallback_rates", {}).get("standard", 0.245)
        current_rate = (
            pick_octopus_rate(tariff_rates, fallback=fallback_rate) if tariff_rates else fallback_rate
        )
        # INSTRUCTION-561 — one resolver for the operator-static export rate
        # (qsh/tariff/static_export.py); the ladder is stated there, once.
        export_rate = resolve_static_export_rate(config, source="ha_driver")

        # Flow limits from HA entities
        flow_min, flow_max = get_flow_temp_limits(config)

        # INSTRUCTION-220B — HADriver no longer fetches forecast in read_inputs.
        # Pipeline consumes forecast via ForecastController's ForecastProvider DI
        # (wired in 220D). InputBlock.forecast_state slot stays as a dead None;
        # field removal is a follow-up cleanup tranche post-220E.
        forecast_state = None

        # HW state (if HW-aware controller is available)
        hw_state = self._fetch_hw_state(config, sensor_data)

        # Build signal quality from stale sensor tracking
        signal_quality: Dict[str, str] = {}
        stale_rooms = sensor_data.stale_rooms if hasattr(sensor_data, "stale_rooms") else set()
        for room in sensor_data.room_temps:
            if room in stale_rooms:
                signal_quality[f"room_temps.{room}"] = "stale"
            else:
                signal_quality[f"room_temps.{room}"] = "good"

        stale_sensors = sensor_data.stale_sensors if hasattr(sensor_data, "stale_sensors") else {}
        for sensor_name in stale_sensors:
            signal_quality[sensor_name] = "stale"

        # INSTRUCTION-575D — the valve signal of each room with a configured
        # valve source: "good" with a fresh valve read this cycle, else
        # "stale". The key space is the MQTT driver's (valve_positions.<room>).
        for room, quality in getattr(sensor_data, "valve_signal_quality", {}).items():
            signal_quality[f"valve_positions.{room}"] = quality

        # INSTRUCTION-606B — the grid reading's quality, as the MQTT driver
        # publishes it, so that a stale or unavailable grid entity is not read
        # as a live 0.0 by the effective price (_grid_power_or_none).
        if (config.get("entities") or {}).get("grid_power"):
            signal_quality["grid_power"] = (
                "good" if getattr(sensor_data, "has_live_grid_power", False) is True else "stale"
            )

        # INSTRUCTION-427 D5(a) — absent-room observable (observe-only). A
        # configured room absent from room_temps post-fetch produced no value
        # (dead sensor); the loop above never grades it, so it defaults 'good'
        # downstream (ING-3). Record it as a cardinality — the sole ungraded
        # stream (absent rooms have no live/shadow grade). The live
        # signal_quality/stale_rooms are UNCHANGED; correction is 427 F1.
        self._last_ha_room_absent = self._compute_room_absent(
            config, sensor_data.room_temps
        )

        # ── Fetch away mode state ─────────────────────────────────────────
        away_active = config.get("away_active_internal", False)
        away_days = config.get("away_days_internal", 1.0)

        per_zone_away = {}
        occupancy_sensor_states: Dict[str, str] = {}
        window_sensor_states: Dict[str, str] = {}

        for room in config.get("rooms", {}):
            # Per-zone away toggle + duration
            room_internals = config.get("room_internals", {})
            room_cfg = room_internals.get(room, {})
            zone_away = room_cfg.get("away_active_internal", False)
            if zone_away:
                zone_days = room_cfg.get("away_days_internal", 1.0)
                per_zone_away[room] = zone_days

            # Per-zone occupancy sensor (optional — raw binary state)
            occ_sensor_cfg = config.get("room_occupancy_sensors", {}).get(room)
            if occ_sensor_cfg:
                occ_sensor_entity = occ_sensor_cfg["entity"]
                raw = fetch_ha_entity(occ_sensor_entity, default="unavailable")
                (
                    occupancy_sensor_states[room],
                    signal_quality[f"occupancy_sensor.{room}"],
                ) = _occupancy_reading(room, occ_sensor_entity, raw)

            # Per-zone window contact (optional — raw binary state, 569A)
            win_sensor_cfg = config.get("room_window_sensors", {}).get(room)
            if win_sensor_cfg:
                # suppress_log: an entity that Home Assistant does not hold
                # (HTTP 404) is not a transport failure. It must not count on
                # the circuit breaker; the contact stage annunciates it.
                raw = fetch_ha_entity(
                    win_sensor_cfg["entity"], default="unavailable", suppress_log=True
                )
                window_sensor_states[room] = raw if raw in ("on", "off") else "unavailable"

        # ── Weather forecast for recovery COP estimation ──
        # INSTRUCTION-474 Task 5 — seam-derived; the legacy hardcoded-entity
        # fetch helper is deleted. Population goes through the injected
        # ForecastProvider (get_forecast_provider() / derive_daily_lows()).
        forecast_temps = None
        if away_active or per_zone_away:
            provider = self.get_forecast_provider()
            if provider.is_available:
                now = clock.now()
                forecast_temps = derive_daily_lows(provider.fetch_bundle(now), now)

        # ── Refrigerant / Modbus sensors (hp_modbus config section) ──
        hp_modbus = config.get("sensors", {}).get("hp_modbus", {})

        def _read_modbus_entity(key: str) -> Optional[float]:
            entity_id = hp_modbus.get(key)
            if not entity_id:
                return None
            raw = fetch_ha_entity(entity_id, default=None)
            if raw is None:
                return None
            try:
                return float(raw)
            except (TypeError, ValueError):
                return None

        _evaporator_temp = _read_modbus_entity("evaporator_outlet_c")
        _suction_pressure = _read_modbus_entity("suction_pressure_kpa")
        _compressor_freq = _read_modbus_entity("compressor_freq_hz")
        _defrost_valve = _read_modbus_entity("defrost_valve_pct")

        # INSTRUCTION-623E — the refrigerant margin inputs (defrost.refrigerant),
        # read only when the defrost function is enabled.
        _defrost_section = config.get("defrost")
        _refrig_cfg: Dict[str, Any] = {}
        if isinstance(_defrost_section, dict) and _defrost_section.get("enabled") is True:
            _candidate = _defrost_section.get("refrigerant")
            if isinstance(_candidate, dict):
                _refrig_cfg = _candidate

        def _read_refrigerant_entity(key: str) -> Optional[float]:
            entity_id = _refrig_cfg.get(key)
            if not entity_id:
                return None
            raw = fetch_ha_entity(entity_id, default=None)
            try:
                value = float(raw)
            except (TypeError, ValueError):
                return None
            if value != value or value in (float("inf"), float("-inf")):
                return None
            return value

        _defrost_te_raw = _read_refrigerant_entity("te_entity")
        _defrost_suction = _read_refrigerant_entity("suction_pressure_entity")
        _defrost_threshold_raw = _read_refrigerant_entity("threshold_entity")
        # INSTRUCTION-628A — the reference of the Te off check.
        _defrost_unit_air = _read_refrigerant_entity("air_entity")

        # INSTRUCTION-623B — the declared defrost source (D2), read only when
        # the defrost detector is enabled and an entity is declared.
        _defrost_section = config.get("defrost")
        _defrost_declared_raw: Optional[str] = None
        if isinstance(_defrost_section, dict) and _defrost_section.get("enabled") is True:
            _declared_cfg = _defrost_section.get("declared")
            _declared_entity = (
                _declared_cfg.get("entity") if isinstance(_declared_cfg, dict) else None
            )
            if isinstance(_declared_entity, str) and _declared_entity.strip():
                _declared_state = fetch_ha_entity(_declared_entity.strip(), default=None)
                if _declared_state is not None:
                    _defrost_declared_raw = str(_declared_state)

        # INSTRUCTION-364 — optional operator-mapped cooling-status sensor.
        # Read the mapped entity to a tri-state bool (on→True / off→False /
        # missing→None); OR-composed with 363's hydraulic detector below so a
        # mapped sensor only ever ADDS detection, and an unmapped install is
        # byte-identical to 363.
        _cooling_entity = _resolve_cooling_sensor_entity(config)
        _cooling_sensor = (
            _read_dfan_control_state(config, _cooling_entity)
            if _cooling_entity else None
        )

        return InputBlock(
            # Temperatures
            room_temps=dict(sensor_data.room_temps),
            room_temperature_source=dict(getattr(sensor_data, "room_temperature_source", {})),
            independent_sensors=dict(sensor_data.independent_sensors),
            fresh_independent_sensors=fresh_independent_sensors(sensor_data.independent_sensors),
            trv_temps=dict(sensor_data.trv_temps),
            trv_setpoints=dict(sensor_data.trv_setpoints),
            outdoor_temp=sensor_data.outdoor_temp,
            has_outdoor=sensor_data.has_outdoor,
            target_temp=target_temp,
            # Heat source
            hp_flow_temp=sensor_data.hp_flow_temp,
            hp_return_temp=sensor_data.hp_return_temp,
            hp_power=sensor_data.hp_power,
            hp_cop=sensor_data.hp_cop,
            delta_t=sensor_data.delta_t,
            flow_rate=sensor_data.flow_rate,
            # INSTRUCTION-246 — boiler input power, defaults to None /
            # has_live_boiler_power=False on installs that don't have the
            # entity configured.
            boiler_power_input=sensor_data.boiler_power,
            # Refrigerant / Modbus
            evaporator_temp=_evaporator_temp,
            suction_pressure_kpa=_suction_pressure,
            compressor_freq_hz=_compressor_freq,
            defrost_active=(_defrost_valve or 0) > 0,
            defrost_valve_pct=_defrost_valve,
            defrost_te_raw_c=_defrost_te_raw,
            defrost_suction_bar_g=_defrost_suction,
            defrost_te_threshold_raw_c=_defrost_threshold_raw,
            defrost_unit_air_raw_c=_defrost_unit_air,
            defrost_declared_raw=_defrost_declared_raw,
            # INSTRUCTION-363/364 — operator-mapped cooling sensor (truthy) OR
            # 363's hydraulic detector from values already resolved for the
            # sibling heat-source fields (same defrost predicate as
            # defrost_active, same has_live_return_temp as below). bool(None) is
            # False, so an unmapped sensor → exactly 363.
            # INSTRUCTION-602 — the hydraulic detector is masked while hot water
            # is active; the mapped sensor is not.
            # INSTRUCTION-674 (FI-174) — on the active source's reading.
            cooling_active=bool(_cooling_sensor) or derive_cooling_active_for_source(
                getattr(sensor_data, "heat_sources", {}),
                config,
                sensor_data.hp_power,
                sensor_data.hp_flow_temp,
                sensor_data.hp_return_temp,
                (_defrost_valve or 0) > 0,
                sensor_data.has_live_return_temp,
                hot_water_active=sensor_data.hot_water_active,
            ),
            # Valve positions
            valve_positions=dict(sensor_data.heating_percs),
            valve_positions_per_emitter={
                room: dict(emitters)
                for room, emitters in sensor_data.heating_percs_per_emitter.items()
            },
            avg_open_frac=sensor_data.avg_open_frac,
            # Energy
            solar_production=sensor_data.solar_production,
            grid_power=sensor_data.grid_power,
            battery_soc=sensor_data.battery_soc,
            battery_power=getattr(sensor_data, "battery_power", 0.0),
            has_live_battery_power=getattr(sensor_data, "has_live_battery_power", False),
            # INSTRUCTION-371A — per-device battery SoC + room attribution.
            device_battery_soc=dict(getattr(sensor_data, "device_battery_soc", {})),
            device_room=dict(getattr(sensor_data, "device_room", {})),
            # Energy (expanded)
            current_rate=current_rate,
            export_rate=export_rate,
            # System state
            control_enabled=control_enabled,
            hot_water_active=sensor_data.hot_water_active,
            # Flow limits
            flow_min=flow_min,
            flow_max=flow_max,
            # Forecast + HW
            forecast_state=forecast_state,
            hw_state=hw_state,
            # Signal quality
            signal_quality=signal_quality,
            # Capability flags
            has_live_cop=sensor_data.has_live_cop,
            has_live_flow=getattr(sensor_data, "has_live_flow", True),
            has_live_delta_t=sensor_data.has_live_delta_t,
            has_live_power=sensor_data.has_live_power,
            has_live_return_temp=sensor_data.has_live_return_temp,
            has_live_flow_rate=sensor_data.has_live_flow_rate,
            has_live_boiler_power=sensor_data.has_live_boiler_power,
            has_live_hot_water=getattr(sensor_data, "has_live_hot_water", True),
            has_solar=getattr(sensor_data, "has_solar", False),
            has_battery=getattr(sensor_data, "has_battery", False),
            # Away mode
            away_mode_active=away_active,
            away_days=away_days,
            per_zone_away=per_zone_away,
            forecast_temps=forecast_temps,
            # Occupancy
            occupancy_sensor_states=occupancy_sensor_states,
            window_sensor_states=window_sensor_states,
            # Per-source readings (INSTRUCTION-241A) — copied from
            # sensor_fetcher's fetch_all_sensor_data → SensorData.heat_sources.
            heat_sources=dict(getattr(sensor_data, "heat_sources", {})),
            # INSTRUCTION-649B — the heat-pump warm-up time from its entity,
            # the counterpart of the MQTT control/hp_warmup_minutes.
            hp_warmup_minutes_command=resolve_hp_warmup_command(config),
            # Per-source fuel-cost / carbon-factor (INSTRUCTION-354C) — copied
            # from SensorData.source_states; drives _get_fuel_cost Path 1.
            source_states=dict(getattr(sensor_data, "source_states", {})),
        )

    # ── Write ──────────────────────────────────────────────────────────

    def write_outputs(self, outputs: OutputBlock, config: Dict) -> None:
        """Dispatch control outputs to Home Assistant."""
        # INSTRUCTION-125 / INSTRUCTION-453: fail-safe admission as defence-in-
        # depth. The primary path is the config.py YAML load, which since
        # INSTRUCTION-453 admits at layer "config_yaml" and stores a strict
        # bool. A non-boolean therefore reaches this line only through
        # in-memory corruption, or through a config dict built by a path that
        # bypasses qsh/config.py — tests, the wizard, an API restore. Both are
        # real, and both are annunciated here rather than resolved silently.
        # INSTRUCTION-652 — the value that read_inputs resolved this cycle (the
        # toggle, else the config key), so that the pipeline and this gate
        # read one source. Before the first read, the config key.
        _live = getattr(self, "_resolved_control_enabled", MISSING)
        control_enabled = resolve_control_enabled(
            config.get("control_enabled", MISSING) if _live is MISSING else _live,
            layer="ha_write",
        )

        # ── Hardware commands (HP flow/mode + TRV setpoints) ──
        if outputs.hardware_changed:
            logging.debug("HADriver: dispatching hardware commands")

        # ── 228A: per-source heat source commands ─────────────────────────
        # No fallback to outputs.heat_source_command. HardwareController
        # synthesises the per-source dict every cycle from
        # ctx.active_source + outputs.heat_source_command (single-source
        # installs produce a single-key dict).
        if outputs.source_changed and outputs.source_command is not None:
            from .hardware_dispatch import apply_source_command

            if control_enabled:
                logging.info(
                    "HADriver: per-source dispatch → %s",
                    outputs.source_command,
                )
                apply_source_command(
                    config,
                    outputs.source_command,
                    dfan_control=True,
                )
            else:
                for src, cmd in outputs.source_command.items():
                    logging.debug(
                        "SHADOW MODE: suppressed source command %s -> %s",
                        src, cmd,
                    )

        # ── Valve commands ──
        if outputs.valves_changed:
            from .valve_dispatch import update_type2_external_temperatures

            if outputs.type2_external_temps:
                # INSTRUCTION-205 V3 — combine dissipation/hybrid TRV setpoints
                # with forecast attenuation offset (per-room, non-positive).
                # Single-writer discipline: type2_external_temps owned by
                # dissipation/hybrid; type2_external_temps_forecast_offset
                # owned by ValveController._apply_forecast_attenuation. The
                # combination happens at dispatch time only.
                # INSTRUCTION-669C — the offset of a room is added at the key
                # of the room's reading, by the rule that the MQTT driver
                # also reads (valve_control.type2_external_readings).
                from ...valve_control import type2_external_readings

                combined_temps = type2_external_readings(
                    config,
                    outputs.type2_external_temps,
                    getattr(outputs, "type2_external_temps_forecast_offset", None) or {},
                )
                update_type2_external_temperatures(
                    config,
                    combined_temps,
                    dfan_control=control_enabled,
                )

        # ── Auxiliary boolean outputs (per-room aux actuators, INSTRUCTION-131B) ──
        if outputs.auxiliary_outputs_changed and outputs.auxiliary_outputs:
            from .hardware_dispatch import set_auxiliary_output

            aux_cfg = config.get("auxiliary_outputs", {})
            for room, state in outputs.auxiliary_outputs.items():
                room_aux = aux_cfg.get(room, {})
                if not room_aux.get("enabled"):
                    continue
                entity = room_aux.get("ha_entity")
                if not entity:
                    outputs.auxiliary_dispatch_failures.add(room)
                    continue
                if control_enabled:
                    ok = set_auxiliary_output(config, entity, state)
                    if not ok:
                        outputs.auxiliary_dispatch_failures.add(room)
                else:
                    logging.debug(
                        "SHADOW MODE: suppressed aux %s=%s → %s", room, state, entity
                    )

        # ── Apoptosis dormancy supervisory release (INSTRUCTION-322A) ──────
        # Side-channel write, same shadow gate as the source/Type-2/aux writes
        # above: in shadow mode the release is recorded locally for audit
        # (dispatched=False) but NEVER dispatched. The 225A manual-TRV carve-out is
        # NOT extended — the release honours control_enabled without exception. The
        # senescent packet was already sent at arm; this is the post-ack hand-back.
        if outputs.supervisory_release_requested and outputs.supervisory_release:
            from .hardware_dispatch import release_supervisory_surface

            released_iso = clock.now_dt(timezone.utc).isoformat()
            for record in outputs.supervisory_release:
                surface = record.get("surface")
                if control_enabled:
                    try:
                        release_supervisory_surface(config, surface, record)
                    except Exception as e:
                        logging.warning(
                            "HADriver: supervisory release failed for %s: %s",
                            surface, e,
                        )
                else:
                    logging.debug(
                        "SHADOW MODE: suppressed supervisory release → %s", surface
                    )
                # Unit-local audit fields (NOT on the already-sent wire packet).
                record["dispatched"] = control_enabled
                record["released_at"] = released_iso

        # ── Notifications ──
        if outputs.notifications:
            from .integration import set_ha_service

            for notif in outputs.notifications:
                try:
                    notif_id = notif.get(
                        "notification_id",
                        f"qsh_{notif.get('title', 'info').lower().replace(' ', '_')}",
                    )
                    set_ha_service(
                        "persistent_notification",
                        "create",
                        {
                            "title": notif.get("title", "QSH"),
                            "message": notif.get("message", ""),
                            "notification_id": notif_id,
                        },
                    )
                except Exception as e:
                    logging.warning(f"HADriver: notification dispatch failed: {e}")

        # ── Telemetry entities (INSTRUCTION-494) ───────────────────────────
        # sensor.qsh_operating_state / sensor.qsh_heat_demand. Mirrors the
        # MQTT driver's shadow-topic precedent (drivers/mqtt/driver.py:2318)
        # — telemetry publishes state, commands nothing, and is deliberately
        # NOT gated on control_enabled. See CLAUDE.md §"Shadow Mode — Critical
        # Rule for `write_outputs`" for the documented exemption; the
        # exemption is positively asserted by
        # tests/test_shadow_write_suppression_types.py.
        if config.get("publish_ha_entities", True):
            from .integration import set_ha_state

            set_ha_state(
                "sensor.qsh_operating_state",
                outputs.operating_state_code or "unknown",
                {
                    "friendly_name": "QSH Operating State",
                    "display_state": outputs.operating_state,
                    "control_mode": "live" if control_enabled else "shadow",
                    "icon": "mdi:heat-pump-outline",
                },
            )
            set_ha_state(
                "sensor.qsh_heat_demand",
                f"{outputs.heat_demand_kw:.2f}",
                {
                    "friendly_name": "QSH Heat Demand",
                    "unit_of_measurement": "kW",
                    "state_class": "measurement",
                    "icon": "mdi:radiator",
                },
            )

    # ── Helpers ────────────────────────────────────────────────────────

    def _fetch_hw_state(self, config, sensor_data):
        """Fetch HW-aware state if HW config is enabled."""
        hw_cfg = config.get("hw_aware", {})
        if not hw_cfg.get("enabled", False):
            return None
        try:
            from ...hw_aware import HWAwareController
            from .integration import fetch_ha_entity
            from .hw_fetcher import fetch_tank_data

            if not hasattr(self, "_hw_controller"):
                self._hw_controller = HWAwareController(
                    config,
                    fetch_ha_entity_fn=fetch_ha_entity,
                    fetch_tank_data_fn=fetch_tank_data,
                )
            return self._hw_controller.get_state()
        except Exception as e:
            logging.debug(f"HADriver: HW state fetch failed: {e}")
            return None

    # ── Manual override (INSTRUCTION-225A) ─────────────────────────────

    def apply_manual_position(self, room: str, position_pct: int, config: Dict) -> bool:
        """Dispatch a MANUAL position write directly to the room's direct TRV.

        Bypasses cycle scheduling and shadow mode (dfan_control=True). The
        terminal dispatcher applies hardware-protection slew + debounce.
        Returns False (without raising) when the room is not direct-controlled
        or its hardware type is unknown.
        """
        from ... import valve_control as _vc
        from . import valve_dispatch as _vd

        hardware_type = config.get("room_valve_hardware", {}).get(room)
        if hardware_type not in (
            _vc.VALVE_HARDWARE_DIRECT_TYPE1,
            _vc.VALVE_HARDWARE_DIRECT_TYPE2,
            _vc.VALVE_HARDWARE_GENERIC,
        ):
            logging.info(
                "%s not a direct TRV — manual position not dispatched", room
            )
            return False

        if hardware_type == _vc.VALVE_HARDWARE_DIRECT_TYPE1:
            return _vd.apply_direct_valve_control_type1(
                room, position_pct, config, dfan_control=True, control_state=None
            )
        if hardware_type == _vc.VALVE_HARDWARE_DIRECT_TYPE2:
            return _vd.apply_direct_valve_control_type2(
                room, position_pct, config, dfan_control=True, control_state=None
            )
        return _vd.apply_direct_valve_control_generic(
            room, position_pct, config, dfan_control=True, control_state=None
        )

    def manual_state_snapshot(self, config: Dict) -> Dict[str, Any]:
        """Return MANUAL/AUTO state for every configured direct TRV."""
        from ... import manual_state
        rooms = manual_state.configured_direct_rooms(config)
        return {r: manual_state.get(r) for r in rooms}
