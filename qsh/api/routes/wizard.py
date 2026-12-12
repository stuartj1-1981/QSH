"""Setup wizard endpoints — config building, entity scanning, deployment."""

import logging
import os
import copy
import yaml
import requests
from datetime import timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import time as _time

from ... import clock
from ... import paths
from ...heat_source_limits import is_heat_pump_family
from ...paths import YAML_PATH
from qsh.api.routes.config import REDACTED_SENTINEL, _load_raw_yaml, read_modify_write
from qsh.config import validate_auxiliary_output_block
from qsh.valve_control import mqtt_room_missing_control_topic

try:
    import paho.mqtt.client as _paho_mqtt
except ImportError:
    _paho_mqtt = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/wizard", tags=["wizard"])

# Aligned with qsh/api/routes/entities.py:HA_TIMEOUT = 10. Five seconds is too
# tight for HA installs with large entity registries — observed on user reports
# where /api/states returned within 6-9s, causing the wizard to silently fall
# back to an empty candidates list. Fifteen seconds gives headroom for the
# largest registries observed in the field while still bounding the wizard's
# perceived hang.
HA_TIMEOUT = 15

# ── INSTRUCTION-324: wizard config-truth gate ────────────────────────────────
#
# Structural truths are hard ERRORS; plausibility flags are acknowledged
# WARNINGS (owner disposition 11 June 2026 — mixed + acknowledge). Each
# acknowledged-class warning carries a stable, instance-qualified rule_id;
# deploy refuses (409) while any fired rule_id is unacknowledged, and the
# accepted set is stamped into the deployed YAML as
# `wizard_acknowledgements: {rule_id: ISO-timestamp}`.

# Validity band for the property.total_floor_area_m2 declaration. The
# declaration ANCHORS the area-reconciliation rule below — a garbage
# declaration (5 m² or 50000 m²) voids the very check it exists to enable, so
# declaration validity is a structural precondition (hard error), not a
# plausibility flag.
PROPERTY_AREA_MIN_M2 = 30.0
PROPERTY_AREA_MAX_M2 = 1000.0

# Σ room area vs declared total tolerance. Hallways, stairwells and unheated
# spaces legitimately go uncounted in the room list, so a sizeable shortfall
# is normal. The Vaillant beta install was 0.46 under (9 rooms / 102 m²
# configured against a real 13 / 189 m²) — caught by 0.25 with margin.
AREA_RECONCILIATION_TOLERANCE = 0.25

# Mirrors qsh/config.py EMITTER_TAU_DEFAULTS — the per-room τ-derivation
# table that makes emitter_type a control-quality input, not metadata.
# "none" (INSTRUCTION-333) is a first-class value meaning "no emitter":
# τ → global (silent), emitter_kw forced to 0 at load.
VALID_EMITTER_TYPES = ("radiator", "ufh", "fan_coil", "none")

# Optional bedrooms declaration — a soft archetype key that anchors no
# reconciliation rule, so out-of-band is an acknowledged warning, not an
# error (INSTRUCTION-324 decision 4a).
BEDROOMS_MIN = 0
BEDROOMS_MAX = 12

# Plausibility ceilings for template-inheritance carriers (decision 4). The
# solar ceiling is the Vaillant P3 catch: a 27.78 kW "observed" solar block
# inherited from a template on a domestic install.
SOLAR_DOMESTIC_CAPACITY_MAX_KW = 15.0
BATTERY_RATE_MAX_KW = 20.0
BATTERY_CAPACITY_MAX_KWH = 50.0
TANK_VOLUME_PLAUSIBLE_MIN_L = 80
TANK_VOLUME_PLAUSIBLE_MAX_L = 500

# INSTRUCTION-577E: a tariff rate above this bound is flagged for
# acknowledgement, not refused (owner ruling of 12 October 2026). The YAML
# holds £/kWh; a rate this high is most often a slip of the unit or of a digit.
TARIFF_RATE_PLAUSIBLE_MAX_GBP_PER_KWH = 2.0


def _get_ha_headers():
    """Lazily resolve HA Supervisor credentials. Only called when an HA endpoint runs."""
    token = os.getenv("SUPERVISOR_TOKEN")
    if not token:
        return None, None, None
    url = "http://supervisor/core"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    return url, token, headers


# ── Pydantic models ──


class WizardValidateRequest(BaseModel):
    """Partial or complete config dict for validation."""

    config: Dict[str, Any]
    step: Optional[str] = None  # Which wizard step to validate (or None for full)


class WizardDeployRequest(BaseModel):
    """Complete config dict for deployment."""

    config: Dict[str, Any]
    force: bool = False
    # INSTRUCTION-324: instance-qualified rule ids the user has explicitly
    # acknowledged (e.g. "emitter_kw_defaulted:lounge",
    # "solar_block_no_entity"). Deploy 409s while any fired
    # acknowledged-class warning is missing from this list.
    acknowledged_rule_ids: List[str] = Field(default_factory=list)


class OctopusTestRequest(BaseModel):
    api_key: str
    account_number: str


class TestEdfRegionRequest(BaseModel):
    region: str


class TestEdfRegionResponse(BaseModel):
    success: bool
    message: str


class EntityScanRequest(BaseModel):
    """Optional filters for entity scanning."""

    domain_filter: Optional[List[str]] = None
    keyword: Optional[str] = None


# ── Entity Scanner ──


def _fetch_entity_attributes(entity_id: str) -> Optional[Dict[str, Any]]:
    """Fetch a single HA entity's attributes dict via REST. Returns None on
    any failure (no token, timeout, HTTP error, malformed JSON). Used by the
    deploy path to read manufacturer/model for vendor-specific config tweaks.
    """
    ha_url, _, ha_headers = _get_ha_headers()
    if not ha_headers:
        return None
    try:
        resp = requests.get(
            f"{ha_url}/api/states/{entity_id}",
            headers=ha_headers,
            timeout=HA_TIMEOUT,
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        data = resp.json()
        return data.get("attributes", {}) or {}
    except (requests.RequestException, ValueError):
        return None


def _mqtt_input_mapped(cfg: dict, key: str, old_form=None) -> bool:
    """INSTRUCTION-629C — True when mqtt.inputs.<key> has a topic, or when the
    old form of the key (for example solar.production_topic), which the
    loader moves to mqtt.inputs at start, has one."""
    from qsh.config import _topic_of

    inputs = (cfg.get("mqtt") or {}).get("inputs") or {}
    return bool(_topic_of(inputs.get(key)) or _topic_of(old_form))


def _ha_entity_exists(entity_id: str) -> bool:
    """True iff the named entity is present on the HA instance. Returns
    False on any error (treats unreachable HA as 'absent' so the wizard
    degrades gracefully).
    """
    ha_url, _, ha_headers = _get_ha_headers()
    if not ha_headers:
        return False
    try:
        resp = requests.get(
            f"{ha_url}/api/states/{entity_id}",
            headers=ha_headers,
            timeout=HA_TIMEOUT,
        )
        return resp.status_code == 200
    except requests.RequestException:
        return False


def _apply_daikin_step_override(config: Dict[str, Any]) -> None:
    """Inspect heat_source.flow_control.entity_id and, if it points at a
    Daikin EDLA082 family LWT entity, set flow_control.step_override = 1.0.
    For other Daikin manufacturers, log a WARNING recommending the user
    verify and add the override manually. Silent for non-Daikin or when
    attributes are unreadable.

    See INSTRUCTION-152 Task 5 — empirical evidence of integer-only
    retention is for the EDLA082 family specifically; some other Altherma
    models do retain 0.5 °C steps, so auto-applying the override broadly
    would degrade flow precision for those users.
    """
    hs = config.get("heat_source", {}) or {}
    flow_ctrl = hs.get("flow_control", {}) or {}
    entity_id = flow_ctrl.get("entity_id")
    if not entity_id:
        return

    attrs = _fetch_entity_attributes(entity_id)
    if attrs is None:
        return  # HA unreachable or entity missing — silent

    manufacturer = (attrs.get("manufacturer") or "").lower()
    model = (attrs.get("model") or "").lower()

    if "edla082" in model:
        flow_ctrl["step_override"] = 1.0
        # Persist back into the config dict (in case flow_ctrl was a fresh dict)
        hs["flow_control"] = flow_ctrl
        config["heat_source"] = hs
        logger.info(
            "Wizard: applied flow step override 1.0 °C for Daikin EDLA082 family "
            "(entity=%s, model=%s)",
            entity_id,
            attrs.get("model") or "<unknown>",
        )
    elif "daikin" in manufacturer:
        logger.warning(
            "Wizard: Daikin HP detected (entity=%s, model=%s) but step_override "
            "not auto-applied — verify your unit accepts 0.5 °C flow steps; if it "
            "only retains integers, add 'flow_control.step_override: 1.0' to qsh.yaml manually.",
            entity_id,
            attrs.get("model") or "<unknown>",
        )
    # else: silent (non-Daikin or missing attrs).


def _gate_optional_flow_helpers(config: Dict[str, Any]) -> None:
    """Probe input_number.flow_min_temperature and
    input_number.flow_max_temperature independently. Each entity name is
    written into the wizard-generated YAML only if it exists on the HA
    instance; if absent, the wizard writes an empty string for that field so
    the runtime config loader's default does not silently re-introduce the
    same name and trigger a 404 fetch on every boot.

    See INSTRUCTION-152 Task 6 — the runtime fallbacks (flow_min_internal /
    flow_min) make partial helper coverage strictly better than no coverage,
    so each helper is probed independently.
    """
    hs = config.get("heat_source", {}) or {}
    if not hs:
        return

    # Map of (YAML key, default entity name the runtime would otherwise use)
    candidates = [
        ("flow_min_entity", "input_number.flow_min_temperature"),
        ("flow_max_entity", "input_number.flow_max_temperature"),
    ]

    for cfg_key, default_entity in candidates:
        # User-set value wins over default. Empty string means "suppress the
        # runtime default" — leave it alone.
        if cfg_key in hs:
            entity_id = hs[cfg_key]
            if not entity_id:
                continue  # Already suppressed by user; nothing to probe.
        else:
            entity_id = default_entity

        if _ha_entity_exists(entity_id):
            hs[cfg_key] = entity_id
        else:
            # Suppress the runtime default by writing an explicit empty
            # string. Without this, qsh/config.py:1195 would re-default to
            # the absent name and the runtime would fetch (and 404) every
            # boot.
            hs[cfg_key] = ""
            logger.info(
                "Wizard: skipped %s reference — entity not present on HA instance",
                entity_id,
            )

    config["heat_source"] = hs


def _strip_empty_entity_list_entries(config: Dict[str, Any]) -> None:
    """Remove empty-string entries from list-typed entity fields under each
    room's config. The frontend wizard's `addTrvSlot()` appends empty
    placeholders when the user clicks "+ TRV"; an unfilled slot survives to
    the deploy payload (frontend/StepRooms.tsx:99-111).

    The runtime guard in fetch_ha_entity (INSTRUCTION-153A Task 1) catches
    these defensively, but stripping at deploy time keeps the on-disk YAML
    clean, reduces user confusion when reading the config, and reduces the
    surface area for future regressions.

    Scope: trv_entity for now. Generalises to any future room field that
    accepts a list of entities — extend the FIELDS tuple as those are added.

    Normalisation matches the frontend's StepRooms.tsx:88 behaviour:
      - All empty entries → field removed (treat as if never set)
      - Single non-empty entry → scalar string (collapse list-of-1)
      - Multiple non-empty entries → cleaned list
    """
    rooms = config.get("rooms")
    if not isinstance(rooms, dict):
        return

    FIELDS = ("trv_entity",)

    for room_name, room_cfg in rooms.items():
        if not isinstance(room_cfg, dict):
            continue
        for field in FIELDS:
            value = room_cfg.get(field)
            if not isinstance(value, list):
                continue  # Scalar or absent — nothing to strip
            cleaned = [e for e in value if isinstance(e, str) and e.strip()]
            if cleaned == value:
                continue  # No-op
            if not cleaned:
                room_cfg.pop(field, None)
                logger.info(
                    "Wizard: room '%s' had only empty %s entries — field removed",
                    room_name, field,
                )
            elif len(cleaned) == 1:
                room_cfg[field] = cleaned[0]
                logger.info(
                    "Wizard: room '%s' %s reduced to scalar after stripping empties",
                    room_name, field,
                )
            else:
                room_cfg[field] = cleaned
                logger.info(
                    "Wizard: room '%s' %s had %d empty entries stripped",
                    room_name, field, len(value) - len(cleaned),
                )


def _fetch_all_entities() -> List[Dict]:
    """Fetch all HA entity states via REST API.

    Always returns a list and never raises. Logs a single structured line
    per call with an `outcome` field so the add-on log can distinguish a
    successful empty scan (registry empty, permissions issue) from a failed
    call (timeout, auth, 5xx, malformed JSON). Without this distinction,
    an empty candidates list at the wizard is ambiguous from the operator's
    perspective. INSTRUCTION-151 V5 Task 1.

    Outcome labels:
      success     — HA returned valid JSON; entities count logged.
      timeout     — request hit HA_TIMEOUT.
      http_error  — non-2xx status, connection error, OR malformed JSON
                    (JSONDecodeError is a RequestException subclass since
                    requests 2.27, caught here).
      no_token    — SUPERVISOR_TOKEN absent; no request attempted.
    """
    started = _time.monotonic()  # clock: real — start of this computer's own HA request, for a log line
    ha_url, _, ha_headers = _get_ha_headers()
    if not ha_headers:
        logger.warning(
            "wizard/scan-entities: outcome=no_token elapsed=%.2fs entities=0",
            _time.monotonic() - started,  # clock: real — elapsed time of this computer's own HA request, for a log line
        )
        return []
    try:
        resp = requests.get(
            f"{ha_url}/api/states",
            headers=ha_headers,
            timeout=HA_TIMEOUT,
        )
        resp.raise_for_status()
        entities = resp.json()
        logger.info(
            "wizard/scan-entities: outcome=success elapsed=%.2fs entities=%d",
            _time.monotonic() - started,  # clock: real — elapsed time of this computer's own HA request, for a log line
            len(entities),
        )
        return entities
    except requests.Timeout:
        logger.error(
            "wizard/scan-entities: outcome=timeout elapsed=%.2fs entities=0",
            _time.monotonic() - started,  # clock: real — elapsed time of this computer's own HA request, for a log line
        )
        return []
    except requests.RequestException as e:
        logger.error(
            "wizard/scan-entities: outcome=http_error elapsed=%.2fs entities=0 error=%s",
            _time.monotonic() - started,  # clock: real — elapsed time of this computer's own HA request, for a log line
            e,
        )
        return []


# INSTRUCTION-569E — the window_sensor slot. A binary_sensor that carries a
# valve word or a flag phrase is the radiator valve's own entity or its
# open-window flag, and is not offered (owner ruling R5). The match is on
# names, so it is a heuristic in both directions: a flag with a neutral name
# is offered, and a contact with a valve word in its name is not. The help
# text that INSTRUCTION-569F adds to the field is the control.
_WINDOW_VALVE_WORDS = frozenset({"rad", "etrv", "windowopen", "openwindow"})
# A word that starts with one of these is a valve word: trvzb, thermostatic.
_WINDOW_VALVE_PREFIXES = ("trv", "radiator", "valve", "thermostat", "climate")
# Adjacent words. "window opening" is a contact (the ZHA name) and is not here.
_WINDOW_FLAG_PHRASES = (
    ("open", "window"), ("window", "open"), ("window", "detection"), ("window", "detect"),
)
_WINDOW_CONTACT_CLASSES = ("window", "door", "opening", "garage_door")
_WINDOW_CONTACT_WORDS = frozenset({"window", "contact", "door"})
# With no device class, these words name another entity of a contact device.
_WINDOW_OTHER_ENTITY_WORDS = frozenset({
    "battery", "tamper", "tampered", "lock", "motion", "vibration", "update",
    "online", "linkquality", "signal", "temperature", "humidity", "blind",
    "cover", "connectivity", "problem", "moisture", "occupancy", "presence",
    "light", "status", "firmware",
})


def _window_name_tokens(text: str) -> List[str]:
    """Lower-case alphanumeric tokens of an entity id or a name."""
    out: List[str] = []
    token = ""
    for ch in text.lower():
        if ch.isalnum():
            token += ch
        elif token:
            out.append(token)
            token = ""
    if token:
        out.append(token)
    return out


def _window_singular(token: str) -> str:
    """`windows` reads as `window`, `trvs` as `trv`."""
    return token[:-1] if len(token) > 3 and token.endswith("s") else token


def _score_entity(entity: Dict, slot: str, room: str = "") -> int:
    """Heuristic score for how well an entity matches a config slot.

    Higher score = better match. 0 = no match.
    """
    eid = entity.get("entity_id", "")
    attrs = entity.get("attributes", {})
    name = attrs.get("friendly_name", eid).lower()
    eid_lower = eid.lower()
    device_class = attrs.get("device_class", "")
    room_lower = room.lower().replace("_", " ")
    score = 0

    if slot == "trv_entity":
        if not eid.startswith("climate."):
            return 0
        score += 10
        if room_lower and room_lower in eid_lower:
            score += 20
        if room_lower and room_lower in name:
            score += 15
        if "trv" in eid_lower or "trv" in name:
            score += 10
        if "radiator" in name or "valve" in name:
            score += 5

    elif slot == "independent_sensor":
        if not eid.startswith("sensor."):
            return 0
        if device_class != "temperature":
            unit = attrs.get("unit_of_measurement", "")
            if "\u00b0C" not in unit and "\u00b0F" not in unit:
                return 0
        score += 10
        if room_lower and room_lower in eid_lower:
            score += 20
        if room_lower and room_lower in name:
            score += 15
        if "independent" in eid_lower or "room" in eid_lower:
            score += 5
        if "trv" in eid_lower or "valve" in eid_lower:
            score -= 5

    elif slot == "heating_entity":
        # INSTRUCTION-231C — broaden prefix set to match validate_yaml.py:380
        # canonical list. Pre-fix the gate accepted only binary_sensor./
        # input_boolean. which rejected every actual heating_entity shape
        # the codebase consumes (sensor.X_heating per the Tado template
        # pattern; number.X_valve_position per the Sonoff direct_type1
        # pattern; number.X_valve_opening_degree per direct_type2). The
        # scoring heuristic now reflects the actual heating_entity
        # semantic: a 0-100 valve-open percentage value.
        _HE_PREFIXES = (
            "sensor.", "number.", "binary_sensor.",
            "input_boolean.", "switch.", "input_number.",
        )
        if not eid.startswith(_HE_PREFIXES):
            return 0
        score += 5
        # Strong signals: entity_id contains "_heating" (the canonical
        # template-sensor naming convention sensor.<room>_heating used by
        # the majority of fleet installations) OR contains
        # "valve_position" / "valve_opening_degree" (the canonical Sonoff
        # number-entity naming).
        if "_heating" in eid_lower:
            score += 15
        elif "valve_position" in eid_lower:
            score += 12
        elif "valve_opening_degree" in eid_lower:
            score += 10
        elif "valve_closing_degree" in eid_lower:
            # Closing-degree is operationally valid but inverted-polarity;
            # score lower than opening-degree so the wizard's top
            # suggestion is the non-inverted shape.
            score += 5
        # Friendly-name fallback heuristic (lower weight; entity_id is
        # more reliable in HA than friendly_name).
        if "heating" in name or "heat" in name:
            score += 5
        # Room-name match boost (preserved from pre-231C heuristic).
        if room_lower and room_lower in eid_lower:
            score += 20

    elif slot == "occupancy_sensor":
        # Gate: HA convention is binary_sensor.* for occupancy/presence.
        # Known limitation: some ESPHome mmWave integrations expose occupancy
        # as a sensor.* entity with a binary attribute rather than a standalone
        # binary_sensor. Those won't be discovered here — user must enter manually.
        if not eid.startswith("binary_sensor."):
            return 0
        score += 5
        if "occupancy" in eid_lower or "presence" in eid_lower:
            score += 15
        if room_lower and room_lower in eid_lower:
            score += 20
        if room_lower and room_lower in name:
            score += 15
        if "motion" in eid_lower or "movement" in eid_lower:
            score += 5
        if "pir" in eid_lower or "mmwave" in eid_lower or "radar" in eid_lower:
            score += 5
        if "detector" in eid_lower or "sensor" in eid_lower:
            score += 2

    elif slot == "window_sensor":
        # INSTRUCTION-569E — a window or door contact.
        if not eid.startswith("binary_sensor."):
            return 0
        room_tokens = _window_name_tokens(room)
        n = len(room_tokens)
        words: set = set()
        in_room = room_first = flagged = False
        for text in (eid.split(".", 1)[-1], name):
            tokens = _window_name_tokens(text)
            rest: List[str] = []
            i = 0
            while i < len(tokens):
                # The room's own name is not evidence: a room can be named
                # for a valve. It is matched as whole words.
                if n and tokens[i:i + n] == room_tokens:
                    in_room = True
                    room_first = room_first or i == 0
                    i += n
                else:
                    words.add(tokens[i])
                    rest.append(_window_singular(tokens[i]))
                    i += 1
            words.update(rest)
            flagged = flagged or any(pair in _WINDOW_FLAG_PHRASES for pair in zip(rest, rest[1:]))
        if flagged or words & _WINDOW_VALVE_WORDS:
            return 0
        if any(w.startswith(_WINDOW_VALVE_PREFIXES) for w in words):
            return 0
        if device_class:
            if device_class not in _WINDOW_CONTACT_CLASSES:
                return 0  # the battery, tamper, lock or motion entity of a device
        elif not (words & _WINDOW_CONTACT_WORDS) or words & _WINDOW_OTHER_ENTITY_WORDS:
            return 0
        score += 5
        if device_class == "window":
            score += 10
        if "window" in words:
            score += 5
        if "contact" in words:
            score += 3
        if room_first:
            score += 15      # the name starts with the room: "Recommended" is reachable
        else:
            if in_room:
                score += 4   # the room is a later word: "master bedroom" for "bedroom"
            score = min(score, 24)   # below "Recommended"

    elif slot == "hp_flow_temp":
        if not eid.startswith("sensor."):
            return 0
        if "flow" in eid_lower and ("temp" in eid_lower or device_class == "temperature"):
            score += 25
        elif "leaving" in eid_lower and "water" in eid_lower:
            score += 20
        if "heat_pump" in eid_lower or "hp" in eid_lower or "ashp" in eid_lower:
            score += 10

    elif slot == "hp_power":
        if not eid.startswith("sensor."):
            return 0
        if device_class in ("power", "energy"):
            score += 10
        if "power" in eid_lower or "consumption" in eid_lower:
            score += 15
        if "heat_pump" in eid_lower or "hp" in eid_lower or "ashp" in eid_lower:
            score += 10

    elif slot == "hp_cop":
        if not eid.startswith("sensor."):
            return 0
        if "cop" in eid_lower:
            score += 30
        if "heat_pump" in eid_lower or "hp" in eid_lower:
            score += 10

    elif slot == "hp_heat_output":
        if not eid.startswith("sensor."):
            return 0
        if "heat_output" in eid_lower or "thermal_output" in eid_lower or "live_heat" in eid_lower:
            score += 25
        if device_class == "power":
            score += 5
        if "heat_pump" in eid_lower or "hp" in eid_lower or "ashp" in eid_lower:
            score += 10

    elif slot == "hp_total_energy":
        if not eid.startswith("sensor."):
            return 0
        if device_class == "energy":
            score += 10
        if "energy" in eid_lower and "total" in eid_lower:
            score += 20
        elif "energy" in eid_lower:
            score += 10
        if "heat_pump" in eid_lower or "hp" in eid_lower or "ashp" in eid_lower:
            score += 10

    elif slot == "hp_water_heater":
        if not eid.startswith("water_heater."):
            return 0
        score += 15
        if "heat_pump" in eid_lower or "octopus" in eid_lower:
            score += 10

    elif slot == "hp_return_temp":
        if not eid.startswith("sensor."):
            return 0
        if device_class == "temperature":
            score += 5
        if "return" in eid_lower or "secondary" in eid_lower:
            score += 20
        if "temp" in eid_lower:
            score += 5
        if "heat_pump" in eid_lower or "hp" in eid_lower or "ashp" in eid_lower:
            score += 10

    elif slot == "hp_flow_rate":
        if not eid.startswith("sensor."):
            return 0
        if "flow_rate" in eid_lower or "volumetric" in eid_lower:
            score += 25
        if "heat_pump" in eid_lower or "hp" in eid_lower or "ashp" in eid_lower:
            score += 10

    elif slot == "outdoor_temp":
        if eid.startswith("sensor."):
            if device_class == "temperature" or "\u00b0C" in attrs.get("unit_of_measurement", ""):
                score += 5
            if "outdoor" in eid_lower or "outside" in eid_lower or "external" in eid_lower:
                score += 25
        elif eid.startswith("weather."):
            score += 10
            if "home" in eid_lower:
                score += 5

    elif slot == "weather_forecast":
        if not eid.startswith("weather."):
            return 0
        score += 15
        if "home" in eid_lower:
            score += 10

    elif slot == "solar_production":
        if not eid.startswith("sensor."):
            return 0
        if "solar" in eid_lower or "pv" in eid_lower:
            score += 20
        if "production" in eid_lower or "power" in eid_lower:
            score += 10

    elif slot == "battery_soc":
        if not eid.startswith("sensor."):
            return 0
        if device_class == "battery":
            score += 10
        if "soc" in eid_lower or "state_of_charge" in eid_lower:
            score += 20
        elif "battery" in eid_lower:
            score += 10

    elif slot == "grid_power":
        if not eid.startswith("sensor."):
            return 0
        if device_class == "power":
            score += 10
        if "grid" in eid_lower:
            score += 20
        if "grid_power" in eid_lower or "import" in eid_lower:
            score += 10

    elif slot == "battery_power":
        if not eid.startswith("sensor."):
            return 0
        if device_class == "power":
            score += 10
        if "battery" in eid_lower:
            score += 20
        if "power" in eid_lower or "discharge" in eid_lower:
            score += 10

    elif slot == "water_heater":
        if not eid.startswith("water_heater."):
            return 0
        score += 15
        if "heat_pump" in eid_lower or "cylinder" in eid_lower or "dhw" in eid_lower:
            score += 10

    elif slot == "hot_water_boolean":
        if not (eid.startswith("binary_sensor.")
                or eid.startswith("input_boolean.")
                or eid.startswith("switch.")
                or eid.startswith("climate.")):
            return 0
        score += 15
        if "hot_water" in eid_lower or "dhw" in eid_lower \
                or "tank" in eid_lower or "cylinder" in eid_lower:
            score += 10
        if "demand" in eid_lower or "boost" in eid_lower or "call" in eid_lower:
            score += 5

    elif slot == "hw_tank_top":
        if not eid.startswith("sensor."):
            return 0
        if device_class == "temperature":
            score += 5
        if "hot_water" in eid_lower or "tank" in eid_lower or "cylinder" in eid_lower:
            score += 15
        if "top" in eid_lower:
            score += 15

    elif slot == "hw_tank_bottom":
        if not eid.startswith("sensor."):
            return 0
        if device_class == "temperature":
            score += 5
        if "hot_water" in eid_lower or "tank" in eid_lower or "cylinder" in eid_lower:
            score += 15
        if "bottom" in eid_lower or "adc" in eid_lower:
            score += 15

    elif slot == "hw_schedule_entity":
        if not eid.startswith("binary_sensor."):
            return 0
        score += 5
        if "timeframe" in eid_lower or "hw" in eid_lower:
            score += 15
        if "hot_water" in eid_lower or "schedule" in eid_lower:
            score += 10

    # INSTRUCTION-373A Task 2: per-device battery candidate slot. Mirrors the
    # battery_soc heuristic but room-agnostic — a battery entity is identified by
    # device-class/name, not by a room token. Placed at the end of the elif chain
    # (outside the battery_soc :592-602 range) so the per-device slot is distinct
    # from the system/home battery slot.
    elif slot == "battery_entity":
        if not eid.startswith("sensor."):
            return 0
        if device_class == "battery":
            score += 20
        elif "battery" in eid_lower:
            score += 10

    return score


def _score_to_confidence(score: int) -> str:
    """Translate raw score to operator-facing confidence label.

    Thresholds are tied to _score_entity weighting (see lines 91-323 of this file).
    Expected score range per slot (empirically, as of 2026-04-14):
      - Perfect match (entity_id + friendly_name + device_class + unit all align): 30-55
      - Strong match (3 of 4 signals): 20-28
      - Weak match (1-2 signals): 8-15
      - Below threshold: 0 (filtered out in _scan_for_slot)
    If _score_entity scoring weights change, re-validate these thresholds
    against the new maximum possible score.
    """
    if score >= 25:
        return "high"
    if score >= 15:
        return "medium"
    return "low"


def _scan_for_slot(
    entities: List[Dict],
    slot: str,
    room: str = "",
    top_n: int = 100,
) -> List[Dict]:
    """Return top-N entity candidates for a config slot, ranked by score."""
    scored = []
    for entity in entities:
        s = _score_entity(entity, slot, room)
        if s > 0:
            eid = entity["entity_id"]
            attrs = entity.get("attributes", {})
            scored.append(
                {
                    "entity_id": eid,
                    "friendly_name": attrs.get("friendly_name", eid),
                    "score": s,
                    "confidence": _score_to_confidence(s),
                    "state": entity.get("state", "unknown"),
                    "device_class": attrs.get("device_class", ""),
                    "unit": attrs.get("unit_of_measurement", ""),
                }
            )
    # Deterministic ordering: primary by score DESC, secondary by entity_id ASC.
    # Secondary key breaks score ties stably across HA registry iteration order.
    scored.sort(key=lambda x: (-x["score"], x["entity_id"]))
    return scored[:top_n]


@router.post("/scan-entities")
def scan_entities(req: EntityScanRequest = EntityScanRequest()):
    """Scan HA for entity candidates matching QSH config slots."""
    from ..state import shared_state

    if not shared_state.is_ha_driver():
        raise HTTPException(status_code=501, detail="Entity scan requires HA driver")

    all_entities = _fetch_all_entities()
    if not all_entities:
        raise HTTPException(
            status_code=503,
            detail="Cannot reach HA API — check SUPERVISOR_TOKEN",
        )

    if req.domain_filter:
        allowed = set(req.domain_filter)
        all_entities = [
            e
            for e in all_entities
            if e.get("entity_id", "").split(".")[0] in allowed
        ]

    results = {
        "hp_flow_temp": _scan_for_slot(all_entities, "hp_flow_temp"),
        "hp_power": _scan_for_slot(all_entities, "hp_power"),
        "hp_cop": _scan_for_slot(all_entities, "hp_cop"),
        "hp_heat_output": _scan_for_slot(all_entities, "hp_heat_output"),
        "hp_total_energy": _scan_for_slot(all_entities, "hp_total_energy"),
        "hp_water_heater": _scan_for_slot(all_entities, "hp_water_heater"),
        "hp_return_temp": _scan_for_slot(all_entities, "hp_return_temp"),
        "hp_flow_rate": _scan_for_slot(all_entities, "hp_flow_rate"),
        "outdoor_temp": _scan_for_slot(all_entities, "outdoor_temp"),
        "weather_forecast": _scan_for_slot(all_entities, "weather_forecast"),
        "solar_production": _scan_for_slot(all_entities, "solar_production"),
        "battery_soc": _scan_for_slot(all_entities, "battery_soc"),
        "grid_power": _scan_for_slot(all_entities, "grid_power"),
        "battery_power": _scan_for_slot(all_entities, "battery_power"),
        "water_heater": _scan_for_slot(all_entities, "water_heater"),
        "hot_water_boolean": _scan_for_slot(all_entities, "hot_water_boolean"),
        "hw_tank_top": _scan_for_slot(all_entities, "hw_tank_top"),
        "hw_tank_bottom": _scan_for_slot(all_entities, "hw_tank_bottom"),
        "hw_schedule_entity": _scan_for_slot(all_entities, "hw_schedule_entity"),
    }

    return {"candidates": results, "total_entities": len(all_entities)}


@router.post("/scan-entities/{room}")
def scan_entities_for_room(room: str):
    """Scan HA entities for a specific room's config slots."""
    from ..state import shared_state

    if not shared_state.is_ha_driver():
        raise HTTPException(status_code=501, detail="Entity scan requires HA driver")

    all_entities = _fetch_all_entities()
    if not all_entities:
        raise HTTPException(status_code=503, detail="Cannot reach HA API")

    return {
        "room": room,
        "candidates": {
            "trv_entity": _scan_for_slot(all_entities, "trv_entity", room),
            "independent_sensor": _scan_for_slot(all_entities, "independent_sensor", room),
            "heating_entity": _scan_for_slot(all_entities, "heating_entity", room),
            "occupancy_sensor": _scan_for_slot(all_entities, "occupancy_sensor", room),
            # INSTRUCTION-569E: the window contact slot.
            "window_sensor": _scan_for_slot(all_entities, "window_sensor", room),
            # INSTRUCTION-373A Task 2: per-device battery candidate slot.
            "battery_entity": _scan_for_slot(all_entities, "battery_entity", room),
        },
    }


def _rate_above_bound(value: Any) -> Optional[float]:
    """INSTRUCTION-577E: the rate as a float when it is above
    TARIFF_RATE_PLAUSIBLE_MAX_GBP_PER_KWH, else None. A value that float()
    cannot read, or that overflows, gives None: the rule is a plausibility
    warning on numbers, and never raises."""
    try:
        rate = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return rate if rate > TARIFF_RATE_PLAUSIBLE_MAX_GBP_PER_KWH else None


def _rate_phrase(what: str, rate: float) -> str:
    """INSTRUCTION-577E: a rate in £/kWh and in p/kWh, for the warning."""
    return f"{what} £{rate:.10g}/kWh ({rate * 100:.10g}p/kWh)"


def _tariff_rates_above_bound(energy_cfg: Any) -> Dict[str, List[str]]:
    """INSTRUCTION-577E: for each fuel section of ``energy``, the rates that
    its provider uses and that are above the bound, as phrases for the
    warning message. The fixed rate counts under the provider ``fixed`` and,
    for LPG and oil, under an explicit ``provider: null`` too, as the factory
    reads it (``_normalise_legacy_config`` takes the section only when the
    key ``provider`` is present). The band rates count under the electricity
    provider ``time_of_use``. A fuel with no such rate is not a key."""
    found: Dict[str, List[str]] = {}
    if not isinstance(energy_cfg, dict):
        return found
    for fuel in ("electricity", "gas", "lpg", "oil"):
        section = energy_cfg.get(fuel)
        if not isinstance(section, dict):
            continue
        provider = section.get("provider")
        phrases: List[str] = []
        if provider == "fixed" or (
            fuel in ("lpg", "oil") and "provider" in section and provider is None
        ):
            rate = _rate_above_bound(section.get("fixed_rate"))
            if rate is not None:
                phrases.append(_rate_phrase("fixed_rate", rate))
        if fuel == "electricity" and provider == "time_of_use":
            bands = section.get("bands")
            for band in bands if isinstance(bands, list) else []:
                if isinstance(band, dict):
                    rate = _rate_above_bound(band.get("rate"))
                    if rate is not None:
                        phrases.append(_rate_phrase(f"the band at {band.get('start')}", rate))
        if phrases:
            found[fuel] = phrases
    return found


@router.post("/validate")
def validate_config(req: WizardValidateRequest):
    """Validate a partial or complete wizard config."""
    cfg = req.config
    errors = []
    warnings = []

    if req.step == "heat_source" or req.step is None:
        # INSTRUCTION-237A: plural-first read. The wizard now writes only
        # heat_sources; the singular heat_source key only exists on legacy
        # configs or as the server-authoritative mirror after deploy. Both
        # the validation gate and downstream checks operate against the
        # first source, mirroring the plural-first hydration the frontend
        # uses.
        hs_list = cfg.get("heat_sources")
        if isinstance(hs_list, list) and hs_list and isinstance(hs_list[0], dict):
            hs = hs_list[0]
        else:
            hs = cfg.get("heat_source", {})
        if not hs.get("type"):
            errors.append("heat_source.type is required")
        elif hs["type"] not in ("heat_pump", "gshp", "gas_boiler", "oil_boiler"):
            errors.append(f"Invalid heat_source.type: {hs['type']}")

        # Efficiency bounds — warn rather than error so genuine outliers can
        # ship. Bounds chosen to catch obvious wizard typos (Mark Duncombe's
        # 1.2.13 deploy had efficiency: 34 for a heat pump) while admitting
        # unusual but plausible values. Heat pumps: COP 1.5–6.0 covers
        # ASHP-winter to GSHP-summer. Boilers: 0.7–0.98 covers old
        # non-condensing through modern condensing.
        eff = hs.get("efficiency")
        if eff is not None:
            try:
                eff_f = float(eff)
            except (TypeError, ValueError):
                errors.append(
                    f"heat_source.efficiency must be numeric, got '{eff}'"
                )
            else:
                hs_type = hs.get("type")
                if is_heat_pump_family(hs_type) and (eff_f < 1.5 or eff_f > 6.0):
                    warnings.append(
                        f"heat_source.efficiency {eff_f} outside typical "
                        f"heat-pump COP range 1.5–6.0 — check this "
                        f"value reflects measured COP, not a percentage or "
                        f"arbitrary number"
                    )
                elif hs_type in ("gas_boiler", "oil_boiler") and (
                    eff_f < 0.7 or eff_f > 0.98
                ):
                    warnings.append(
                        f"heat_source.efficiency {eff_f} outside typical "
                        f"boiler efficiency range 0.7–0.98 — if you "
                        f"entered a percentage like '90', divide by 100"
                    )

        # INSTRUCTION-154C: capacity_kw capture for fleet telemetry.
        # Warn-not-error when unset so existing installs that pre-date the
        # field can still complete the wizard; telemetry simply continues to
        # report null until the value is filled in.
        capacity = hs.get("capacity_kw")
        if capacity is None:
            warnings.append(
                "heat_source.capacity_kw not set — fleet telemetry will report null. "
                "Enter the rated output (electrical input for heat pumps, fuel input "
                "for boilers) to enable cross-fleet performance comparison."
            )
        else:
            try:
                capacity_f = float(capacity)
            except (TypeError, ValueError):
                errors.append(
                    f"heat_source.capacity_kw must be a number, got: {capacity!r}"
                )
            else:
                if capacity_f < 1.0 or capacity_f > 100.0:
                    warnings.append(
                        f"heat_source.capacity_kw = {capacity_f} is outside the typical "
                        f"residential range (1-100 kW). Verify nameplate value."
                    )

    if req.step == "rooms" or req.step is None:
        rooms = cfg.get("rooms", {})
        if not rooms:
            errors.append("At least one room is required")

        # INSTRUCTION-572A \u2014 the open-window inference mode, checked at the
        # rooms step. The rule is qsh.window_inference's; an absent section
        # is not checked.
        _wd = cfg.get("window_detection")
        if _wd is not None:
            from qsh.window_inference import check_inference_section

            _wd_err = check_inference_section(_wd)
            if _wd_err is not None:
                errors.append(_wd_err)

        # \u2500\u2500 INSTRUCTION-324: property ground-truth declaration \u2500\u2500
        # The declaration is required and band-checked BEFORE it anchors the
        # area-reconciliation rule below; a voided declaration reconciles
        # nothing (total_area_f stays None).
        prop = cfg.get("property")
        prop = prop if isinstance(prop, dict) else {}
        total_area_raw = prop.get("total_floor_area_m2")
        total_area_f: Optional[float] = None
        if total_area_raw is None:
            errors.append(
                "property.total_floor_area_m2 is required \u2014 declare the "
                "building's total floor area (m\u00b2) so the room list can be "
                "reconciled against ground truth"
            )
        else:
            try:
                total_area_f = float(total_area_raw)
            except (TypeError, ValueError):
                errors.append(
                    f"property.total_floor_area_m2 must be a number, "
                    f"got {total_area_raw!r}"
                )
            else:
                if not (PROPERTY_AREA_MIN_M2 <= total_area_f <= PROPERTY_AREA_MAX_M2):
                    errors.append(
                        f"property.total_floor_area_m2 = {total_area_f:g} is "
                        f"outside the validity band "
                        f"[{PROPERTY_AREA_MIN_M2:g}, {PROPERTY_AREA_MAX_M2:g}] m\u00b2 "
                        f"\u2014 a declaration outside this band cannot anchor the "
                        f"room-area reconciliation check"
                    )
                    total_area_f = None

        bedrooms_raw = prop.get("bedrooms")
        if bedrooms_raw is not None:
            try:
                bedrooms_i = int(bedrooms_raw)
            except (TypeError, ValueError):
                errors.append(
                    f"property.bedrooms must be an integer, got {bedrooms_raw!r}"
                )
            else:
                if not (BEDROOMS_MIN <= bedrooms_i <= BEDROOMS_MAX):
                    warnings.append({
                        "rule_id": "bedrooms_out_of_band",
                        "message": (
                            f"property.bedrooms = {bedrooms_i} is outside the "
                            f"typical band [{BEDROOMS_MIN}, {BEDROOMS_MAX}] \u2014 "
                            f"confirm this is correct for this building"
                        ),
                    })

        for name, rc in rooms.items():
            if not rc.get("area_m2"):
                errors.append(f"Room '{name}' missing area_m2")
            area = rc.get("area_m2", 0)
            if area and (area < 1 or area > 200):
                warnings.append(f"Room '{name}' area {area}m\u00b2 seems unusual")

            # INSTRUCTION-324: emitter_type is a hard requirement. The
            # runtime branches per-room \u03c4 derivation on it
            # (qsh/config.py EMITTER_TAU_DEFAULTS) \u2014 it is a control-quality
            # input, not metadata, and a silent None degrades every room to
            # the global tau.
            etype = rc.get("emitter_type")
            if not etype:
                errors.append(
                    f"Room '{name}' missing emitter_type. "
                    f"Valid: {', '.join(VALID_EMITTER_TYPES)}"
                )
            elif etype not in VALID_EMITTER_TYPES:
                errors.append(
                    f"Room '{name}' has invalid emitter_type '{etype}'. "
                    f"Valid: {', '.join(VALID_EMITTER_TYPES)}"
                )

            # INSTRUCTION-324: emitter_kw keeps its area \u00d7 0.1 runtime
            # default (qsh/config.py:1030), but a silent default becomes a
            # visible, acknowledged one \u2014 instance-qualified per room so
            # four defaulted rooms need four acknowledgements.
            # INSTRUCTION-333: a 'none' emitter room has emitter_kw forced to 0
            # at load, so there is no defaulted value to acknowledge \u2014 skip.
            if rc.get("emitter_type") != "none" and rc.get("emitter_kw") in (None, ""):
                try:
                    _default_kw = round(float(area or 0.0) * 0.1, 2)
                except (TypeError, ValueError):
                    _default_kw = 0.0
                warnings.append({
                    "rule_id": f"emitter_kw_defaulted:{name}",
                    "message": (
                        f"Room '{name}' emitter_kw not set \u2014 will default to "
                        f"{_default_kw:g} kW (area \u00d7 0.1). Defaulted, not "
                        f"measured: confirm or enter the emitter's rated output"
                    ),
                })

        # \u2500\u2500 INSTRUCTION-324: declared-vs-\u03a3-room-area reconciliation \u2500\u2500
        # Hard error \u2014 the Vaillant failure (9 rooms / 102 m\u00b2 configured vs
        # real 13 / 189 m\u00b2) was structurally undetectable without a declared
        # total to reconcile against. Skipped when the declaration is absent/
        # voided (already an error above) or no rooms exist (already an error).
        if total_area_f is not None and rooms:
            declared_sum = 0.0
            for rc in rooms.values():
                try:
                    declared_sum += float(rc.get("area_m2") or 0.0)
                except (TypeError, ValueError):
                    pass
            gap = abs(declared_sum - total_area_f)
            if gap / total_area_f > AREA_RECONCILIATION_TOLERANCE:
                errors.append(
                    f"Room areas do not reconcile with the declared property: "
                    f"\u03a3 room area_m2 = {declared_sum:g} m\u00b2 vs declared "
                    f"property.total_floor_area_m2 = {total_area_f:g} m\u00b2 "
                    f"(gap {gap:g} m\u00b2 = {gap / total_area_f:.0%}, tolerance "
                    f"{AREA_RECONCILIATION_TOLERANCE:.0%}). Add the missing "
                    f"rooms or correct the declaration"
                )

        for name, rc in rooms.items():
            if cfg.get("driver") == "mqtt":
                mqtt_topics = rc.get("mqtt_topics", {})
                if not mqtt_topics.get("room_temp"):
                    errors.append(f"Room '{name}' missing mqtt_topics.room_temp")

            # control_mode / trv_entity / valve_hardware consistency.
            # Rule mirrors qsh/config.py:_validate_rooms (post-INSTRUCTION-147 Task 2).
            # Default mode mirrors runtime: 'indirect' if a TRV is configured, else 'none'.
            # Truthy checks (not key-existence) so empty-string slots from partially
            # filled wizard forms are caught here rather than slipping to runtime.
            has_trv = bool(rc.get("trv_entity"))
            has_valve = bool(rc.get("valve_hardware"))
            mode = rc.get("control_mode")
            if mode is None:
                # INSTRUCTION-627B — on MQTT a room with no stored mode is
                # monitor-only; trv_entity is a Home Assistant field.
                mode = "none" if cfg.get("driver") == "mqtt" else ("indirect" if has_trv else "none")

            # Independent rules \u2014 every violation surfaces in one validate cycle so the
            # user is not forced into a redeploy-roundtrip per error.
            if mode not in ("indirect", "direct", "none"):
                errors.append(
                    f"Room '{name}' has invalid control_mode '{mode}'. "
                    f"Valid: indirect, direct, none"
                )
            if cfg.get("driver") == "mqtt":
                # INSTRUCTION-627B — an MQTT room is admitted by its topics,
                # by the test that the boot finding reads (qsh/valve_control.py).
                missing_topic = mqtt_room_missing_control_topic(rc, mode)
                if missing_topic is not None:
                    errors.append(
                        f"Room '{name}' has control_mode '{mode}' but no "
                        f"mqtt_topics.{missing_topic}. "
                        f"Add the topic or set this room to monitor-only."
                    )
            elif mode in ("indirect", "direct") and not has_trv:
                errors.append(
                    f"Room '{name}' has control_mode '{mode}' but no trv_entity. "
                    f"Add a TRV entity or set this room to monitor-only."
                )
            if mode == "direct" and not has_valve:
                errors.append(
                    f"Room '{name}' has control_mode 'direct' but no valve_hardware. "
                    f"Use 'direct_type1', 'direct_type2', or 'generic'."
                )

    if req.step == "aux_outputs" or req.step is None:
        # INSTRUCTION-162B: per-room auxiliary_output validation. Delegates to
        # the shared `validate_auxiliary_output_block` validator from 162A so
        # the wizard preview matches what /api/rooms/{name} would accept.
        # control_mode default mirrors qsh/config.py runtime behaviour:
        # 'indirect' if a TRV is configured, else 'none'.
        rooms = cfg.get("rooms", {})
        driver = cfg.get("driver", "ha")
        for name, rc in rooms.items():
            aux_raw = rc.get("auxiliary_output")
            if aux_raw is None:
                continue
            cm = rc.get("control_mode")
            if cm is None:
                # INSTRUCTION-627B — none on the MQTT driver, as qsh/config.py.
                cm = "none" if driver == "mqtt" else ("indirect" if rc.get("trv_entity") else "none")
            e, w = validate_auxiliary_output_block(
                aux_raw, driver=driver, control_mode=cm
            )
            errors.extend(f"Room '{name}': {msg}" for msg in e)
            warnings.extend(f"Room '{name}': {msg}" for msg in w)

    if req.step == "mqtt_broker" or (req.step is None and cfg.get("driver") == "mqtt"):
        mqtt_cfg = cfg.get("mqtt", {})
        broker = mqtt_cfg.get("broker", "")
        if not broker or not broker.strip():
            errors.append("MQTT broker address is required")
        port = mqtt_cfg.get("port", 1883)
        if port < 1 or port > 65535:
            errors.append(f"MQTT port must be in range [1, 65535], got {port}")

    if req.step == "sensors" or req.step is None:
        if cfg.get("driver") == "mqtt":
            mqtt_cfg = cfg.get("mqtt", {})
            inputs = mqtt_cfg.get("inputs", {})
            if not inputs.get("outdoor_temp"):
                warnings.append("No outdoor temperature topic — OAT will default to 5°C")
            if not inputs.get("hp_power"):
                warnings.append("No power sensor topic — observed_mode unavailable")
            if cfg.get("forecast_extension_master_enable", False):
                forecast_topic = (
                    mqtt_cfg.get("inputs", {}).get("forecast", {}).get("topic", "")
                )
                if not forecast_topic or not str(forecast_topic).strip():
                    warnings.append(
                        "forecast_extension_master_enable is True but no MQTT forecast "
                        "topic is configured. Set the Weather Forecast Topic field "
                        "below (writes to mqtt.inputs.forecast.topic), or disable the "
                        "master enable. See docs/mqtt-forecast-publisher.md for "
                        "publisher requirements."
                    )
            # INSTRUCTION-629C — a power topic that declares a unit declares
            # W or kW, on the topic that the driver reads. Errors (422 at
            # deploy); the check is shared with the offline validator.
            from qsh.config_sections import power_unit_errors

            errors.extend(power_unit_errors(cfg))
        else:
            hs = cfg.get("heat_source", {})
            sensors = hs.get("sensors", {})
            if not sensors.get("flow_temp"):
                warnings.append("No HP flow temp sensor — accuracy will be reduced")
            if not sensors.get("power_input"):
                warnings.append("No HP power sensor — COP monitoring unavailable")

    # ── INSTRUCTION-575I: hydraulic protection rules (primary source) ──
    # Errors (422 at deploy). The checks live in qsh.api.heat_source_validation,
    # shared with the settings PATCH guard. The flow-rate rule runs at the
    # sensors step, where the flow-rate sensor and min_flow_rate are entered;
    # the bypass rule runs at the rooms step, when the rooms exist. Primary
    # source read plural-first, as the heat_source step above reads it.
    if req.step in ("sensors", "rooms") or req.step is None:
        from qsh.api.heat_source_validation import (
            bypass_rooms_error,
            min_flow_rate_error,
        )

        _hs_list = cfg.get("heat_sources")
        if isinstance(_hs_list, list) and _hs_list and isinstance(_hs_list[0], dict):
            _primary = _hs_list[0]
            _label = f"heat_sources[0] ('{_primary.get('name', _primary.get('type'))}')"
        else:
            _single = cfg.get("heat_source")
            _primary = _single if isinstance(_single, dict) else {}
            _label = "heat_source"
        if req.step in ("sensors", None):
            _flow_err = min_flow_rate_error(_primary, _label)
            if _flow_err is not None:
                errors.append(_flow_err)
        if req.step in ("rooms", None):
            _rooms = cfg.get("rooms")
            _bypass_err = bypass_rooms_error(
                _primary, _rooms.keys() if isinstance(_rooms, dict) else (), _label
            )
            if _bypass_err is not None:
                errors.append(_bypass_err)

    if req.step == "thermal" or req.step is None:
        thermal = cfg.get("thermal", {})
        peak = thermal.get("peak_loss_kw")
        if peak is not None:
            if peak < 0.5 or peak > 50:
                errors.append(f"peak_loss_kw={peak} outside valid range [0.5, 50.0]")

    if req.step == "energy" or req.step is None:
        # INSTRUCTION-188 Task 3: provider-aware energy.electricity validation.
        # Replaces the V1 warning-only check that accepted any malformed
        # shape and produced wizard YAMLs the runtime tariff factory then
        # refused to load (Connor's 6 May 2026 22:21-22:41 outage).
        energy_cfg = cfg.get("energy", {})
        electricity_cfg = energy_cfg.get("electricity") or {}
        legacy_octopus = energy_cfg.get("octopus") or {}
        fixed_rates = energy_cfg.get("fixed_rates") or {}

        provider = electricity_cfg.get("provider")

        if provider == "octopus":
            # Both credentials required. New-schema location preferred;
            # legacy block accepted as fallback to match the resolver's
            # behaviour (Task 1 above + 185 V2.2 Task 1).
            api_key = (
                (electricity_cfg.get("octopus_api_key") or "").strip()
                or (legacy_octopus.get("api_key") or "").strip()
            )
            account_number = (
                (electricity_cfg.get("octopus_account_number") or "").strip()
                or (legacy_octopus.get("account_number") or "").strip()
            )
            if not api_key:
                errors.append(
                    "energy.electricity.provider='octopus' requires "
                    "energy.electricity.octopus_api_key (or legacy "
                    "energy.octopus.api_key) to be set"
                )
            if not account_number:
                errors.append(
                    "energy.electricity.provider='octopus' requires "
                    "energy.electricity.octopus_account_number (or legacy "
                    "energy.octopus.account_number) to be set"
                )

            # INSTRUCTION-190 Task 4b: diagnose hp_euid derivation failure at
            # wizard time so multi-zone Cosy users see the issue before deploy,
            # not at first cycle. The wizard validator owns its own warnings
            # list -- this is a parallel addition to Task 4a's `result.warn()`
            # call in validate_yaml.validate_energy(), but message construction
            # is shared via the Task 4 helper.
            from qsh.octopus_identifiers import (
                _derive_octopus_identifiers,
                _resolve_heat_source,
                diagnose_hp_euid_derive_failure,
            )
            resolved_oct = _derive_octopus_identifiers(
                _resolve_heat_source(cfg),
                legacy_octopus,
                energy_cfg,
            )
            if not resolved_oct.get("hp_euid"):
                flow_entity = (
                    _resolve_heat_source(cfg).get("flow_control", {}).get("entity_id") or ""
                )
                warnings.append(diagnose_hp_euid_derive_failure(flow_entity))

        elif provider == "ha_entity":
            # rates_entity required. This is the malformed shape Connor's
            # wizard run produced 22:21-22:41 on 6 May 2026 -- without this
            # gate, the wizard would re-emit the same YAML on next run.
            rates_entity = (electricity_cfg.get("rates_entity") or "").strip()
            if not rates_entity:
                errors.append(
                    "energy.electricity.provider='ha_entity' requires "
                    "energy.electricity.rates_entity to be set "
                    "(e.g. event.octopus_energy_electricity_..._current_day_rates)"
                )

        elif provider == "edf_freephase":
            # V2 L-5 closure -- asymmetry vs octopus / ha_entity branches
            # ACCEPTED EXPLICITLY. Rationale: EDF Freephase has lower fleet
            # coverage than the bedrock providers (octopus / ha_entity) and
            # its credential schema is more likely to evolve; tightening
            # here would couple the wizard validator to EDF-specific schema
            # changes that don't warrant invalidating in-flight wizard
            # sessions. Runtime EDFFreephaseProvider.__init__ raises on
            # missing credentials -- observable (the addon won't start, log
            # surfaces the cause). If a field event surfaces a real
            # EDF-shape gap, raise a separate instruction at that point
            # rather than pre-engineering for hypotheticals.
            warnings.append(
                "energy.electricity.provider='edf_freephase' — credentials "
                "not validated at wizard step; verify at deploy"
            )

        elif provider == "fixed":
            # INSTRUCTION-305: fixed-rate presence (electricity AND gas) is
            # validated by the shared validate_energy_fixed_rate call after
            # this dispatch chain — see below. This branch remains so 'fixed'
            # is a recognised electricity provider (not caught by the
            # unrecognised-provider else). The electricity error string is
            # byte-identical to the inline V2 M-2 check it replaces.
            pass

        elif provider == "time_of_use":
            # INSTRUCTION-577B: the band list is validated by the shared
            # validate_energy_time_of_use call after this dispatch chain. This
            # branch makes 'time_of_use' a recognised electricity provider.
            pass

        elif provider is None:
            # No new-schema provider declared. Fall back to the legacy
            # paths. The existing behaviour (warn if no tariff sources at
            # all) is preserved for backward compatibility with pre-150C
            # installs that have never touched the wizard.
            if not legacy_octopus and not fixed_rates:
                warnings.append("No tariff configured — using fallback rates")

        else:
            # V2 M-1 closure -- VALID_ELECTRICITY_PROVIDERS imported from
            # qsh.tariff (Sub-step 3.0). Single source of truth shared
            # with the runtime factory at qsh/tariff/__init__.py:
            # _build_provider; adding a new provider registers it in the
            # constant and the factory's branch in lockstep, so wizard
            # validator and runtime stay aligned without ongoing
            # coordination overhead.
            from qsh.tariff import VALID_ELECTRICITY_PROVIDERS

            valid_list = ", ".join(VALID_ELECTRICITY_PROVIDERS)
            errors.append(
                f"energy.electricity.provider='{provider}' is unrecognised. "
                f"Valid: {valid_list}, or omit to use legacy "
                f"energy.octopus / energy.fixed_rates."
            )

        # INSTRUCTION-305: shared fixed-rate presence validation for BOTH
        # electricity and gas, called once regardless of the electricity
        # provider above. This closes the gas gap — a gas-fixed-without-rate
        # config is now rejected even when electricity is octopus/ha_entity,
        # which the per-provider electricity chain never covered. The
        # electricity coverage is byte-identical to the inline V2 M-2 check
        # (same canonical string); gas coverage is new. Single source of
        # truth: qsh.tariff.validate_energy_fixed_rate.
        from qsh.tariff import validate_energy_fixed_rate, validate_energy_time_of_use

        errors.extend(validate_energy_fixed_rate(energy_cfg))
        # INSTRUCTION-577B: the time-of-use band list, one predicate shared
        # with the Settings energy save and the provider.
        errors.extend(validate_energy_time_of_use(energy_cfg))

        # INSTRUCTION-577E: a rate above the bound is an acknowledged
        # warning, one id per fuel section. The message gives each rate in
        # £/kWh and in p/kWh, so it reads true for a rate typed in either
        # unit. The Settings save and the boot loader do not apply it.
        for fuel, phrases in _tariff_rates_above_bound(energy_cfg).items():
            bound = TARIFF_RATE_PLAUSIBLE_MAX_GBP_PER_KWH
            warnings.append({
                "rule_id": f"tariff_rate_implausible:{fuel}",
                "message": (
                    f"energy.{fuel}: a rate above £{bound:g}/kWh "
                    f"({bound * 100:g}p/kWh) — {'; '.join(phrases)}. A rate "
                    f"this high is most often a slip of the unit or of a "
                    f"digit: confirm each value, or correct it"
                ),
            })

    if req.step == "hot_water" or req.step is None:
        hw_plan = cfg.get("hw_plan")
        if hw_plan and hw_plan not in ("W", "Y", "S", "S+", "C", "Combi"):
            errors.append(f"Invalid hw_plan: {hw_plan}")
        hw_tank = cfg.get("hw_tank", {})
        vol = hw_tank.get("volume_litres")
        if vol is not None and (vol < 10 or vol > 500):
            errors.append(f"hw_tank.volume_litres={vol} outside range [10, 500]")
        elif vol is not None and (
            vol < TANK_VOLUME_PLAUSIBLE_MIN_L or vol > TANK_VOLUME_PLAUSIBLE_MAX_L
        ):
            # INSTRUCTION-324: within the hard validity range but outside the
            # plausible domestic band — template-inherited or mistyped value.
            warnings.append({
                "rule_id": "tank_volume_band",
                "message": (
                    f"hw_tank.volume_litres = {vol} is outside the plausible "
                    f"domestic band [{TANK_VOLUME_PLAUSIBLE_MIN_L}, "
                    f"{TANK_VOLUME_PLAUSIBLE_MAX_L}] L — confirm this is the "
                    f"actual cylinder volume for this building"
                ),
            })
        hw_pre = cfg.get("hw_precharge", {})
        factor = hw_pre.get("factor")
        if factor is not None and (factor < 0.0 or factor > 1.0):
            errors.append(f"hw_precharge.factor={factor} must be 0.0\u20131.0")

    if req.step == "telemetry_agreement" or req.step is None:
        telemetry = cfg.get("telemetry", {})
        agreed = telemetry.get("agreed")
        region = str(telemetry.get("region", "")).strip()
        if req.step == "telemetry_agreement":
            # Step-specific: user must have made an explicit choice
            if agreed is None:
                errors.append("Please make a selection for fleet data sharing")
            elif agreed and not region:
                errors.append("Please select or enter your region")
        elif req.step is None and agreed:
            # Full validation: if agreed, region must be present
            if not region:
                errors.append("Telemetry agreed but no region specified")
        # INSTRUCTION-570A — the location level, on the step arm and the full
        # arm. The rule is qsh.telemetry_location's; this route holds no copy.
        if agreed is True:
            from qsh.telemetry_location import check_location

            _loc_err = check_location(
                telemetry.get("location_level"), telemetry.get("location_code")
            )
            if _loc_err is not None:
                errors.append(_loc_err)

    if req.step == "disclaimer" or req.step is None:
        if req.step == "disclaimer":
            if not cfg.get("disclaimer_accepted"):
                errors.append("You must accept the disclaimer to proceed")
        elif req.step is None:
            # Full validation: disclaimer must be accepted
            if not cfg.get("disclaimer_accepted"):
                errors.append("Beta disclaimer must be accepted")

    if req.step is None:
        # Full validation — check cross-references
        rooms = cfg.get("rooms", {})
        persistent = cfg.get("thermal", {}).get("persistent_zones", [])
        for pz in persistent:
            if pz not in rooms:
                errors.append(f"Persistent zone '{pz}' is not a defined room")

        # Cross-reference checks for DHW
        hw_plan = cfg.get("hw_plan")
        hw_tank = cfg.get("hw_tank")
        if hw_plan in ("W", "Y", "S", "S+") and not hw_tank:
            warnings.append("Plumbing plan suggests a cylinder but hw_tank not configured")

        battery = cfg.get("battery", {})
        grid = cfg.get("grid", {})
        if battery.get("soc_entity") and not grid.get("power_entity"):
            warnings.append("Battery configured without grid power entity — grid-aware charging disabled")
        # INSTRUCTION-606A — the battery power input (HA keys or MQTT topics)
        # and the price of battery energy (key of INSTRUCTION-606B).
        _mi = (cfg.get("mqtt") or {}).get("inputs") or {}
        _has_soc = bool(battery.get("soc_entity") or _mi.get("battery_soc"))
        _has_grid = bool(grid.get("power_entity") or _mi.get("grid_power"))
        _has_power = bool(battery.get("power_entity") or _mi.get("battery_power"))
        if _has_soc and _has_grid and not _has_power:
            warnings.append(
                "Battery configured without a battery power input — the effective "
                "electricity price reads battery discharge as solar surplus"
            )
        _rate = battery.get("stored_energy_rate_gbp_per_kwh")
        if (
            isinstance(_rate, (int, float)) and not isinstance(_rate, bool)
            and _rate > TARIFF_RATE_PLAUSIBLE_MAX_GBP_PER_KWH
        ):
            warnings.append(
                f"Battery energy price {_rate} £/kWh is above "
                f"£{TARIFF_RATE_PLAUSIBLE_MAX_GBP_PER_KWH:.2f}/kWh — QSH prices battery "
                "energy at the import rate instead; check the unit (pounds, not pence)"
            )

        # ── INSTRUCTION-324: template-inheritance + plausibility detectors ──
        # The Vaillant P3 case: a solar block with 27.78 kW capacity and no
        # matching live entity, inherited wholesale from someone else's
        # template. Both detector classes are acknowledged warnings — the
        # user can keep the config, but must say so explicitly.
        solar_cfg = cfg.get("solar")
        if isinstance(solar_cfg, dict) and solar_cfg:
            solar_cap = solar_cfg.get("capacity_kw", solar_cfg.get("capacity_kwp"))
            if solar_cap is not None:
                try:
                    solar_cap_f = float(solar_cap)
                except (TypeError, ValueError):
                    solar_cap_f = None
                if solar_cap_f is not None and solar_cap_f > SOLAR_DOMESTIC_CAPACITY_MAX_KW:
                    warnings.append({
                        "rule_id": "solar_capacity_gt_domestic",
                        "message": (
                            f"Solar capacity {solar_cap_f:g} kW exceeds the "
                            f"domestic ceiling of "
                            f"{SOLAR_DOMESTIC_CAPACITY_MAX_KW:g} kW — confirm "
                            f"this is a real array, not a template-inherited "
                            f"value"
                        ),
                    })
            # Decision 4b: solar.production_entity is the key fed to
            # _ha_entity_exists. Block present with the key absent OR
            # present-but-non-existent in HA fires the warning — the direct
            # "inherited, not his" detector.
            production_entity = solar_cfg.get("production_entity")
            if cfg.get("driver") == "mqtt":
                # INSTRUCTION-629C — on the MQTT driver the rule reads the
                # mapped topic. It does not test that the topic is alive.
                if not _mqtt_input_mapped(cfg, "solar_production", solar_cfg.get("production_topic")):
                    warnings.append({
                        "rule_id": "solar_block_no_entity",
                        "message": (
                            "A solar block is configured but no solar production "
                            "topic is mapped (mqtt.inputs.solar_production) — "
                            "confirm this building actually has solar, or "
                            "remove the block"
                        ),
                    })
            elif not production_entity or not _ha_entity_exists(production_entity):
                warnings.append({
                    "rule_id": "solar_block_no_entity",
                    "message": (
                        "A solar block is configured but no live matching "
                        "entity was found (solar.production_entity "
                        f"{production_entity!r}) — confirm this building "
                        "actually has solar, or remove the block"
                    ),
                })

        battery_cfg = cfg.get("battery")
        if isinstance(battery_cfg, dict) and battery_cfg:
            implausible_bits = []
            max_rate = battery_cfg.get("max_rate_kw")
            if max_rate is not None:
                try:
                    if float(max_rate) > BATTERY_RATE_MAX_KW:
                        implausible_bits.append(
                            f"max_rate_kw {float(max_rate):g} kW > "
                            f"{BATTERY_RATE_MAX_KW:g} kW"
                        )
                except (TypeError, ValueError):
                    pass
            capacity_kwh = battery_cfg.get("capacity_kwh")
            if capacity_kwh is not None:
                try:
                    if float(capacity_kwh) > BATTERY_CAPACITY_MAX_KWH:
                        implausible_bits.append(
                            f"capacity_kwh {float(capacity_kwh):g} kWh > "
                            f"{BATTERY_CAPACITY_MAX_KWH:g} kWh"
                        )
                except (TypeError, ValueError):
                    pass
            if implausible_bits:
                warnings.append({
                    "rule_id": "battery_rate_implausible",
                    "message": (
                        f"Battery configuration is implausible for a domestic "
                        f"install ({'; '.join(implausible_bits)}) — confirm "
                        f"these values, or correct a template-inherited block"
                    ),
                })
            soc_entity = battery_cfg.get("soc_entity")
            if cfg.get("driver") == "mqtt":
                # INSTRUCTION-629C — on the MQTT driver the rule reads the
                # mapped topic. It does not test that the topic is alive.
                if not _mqtt_input_mapped(cfg, "battery_soc", battery_cfg.get("soc_topic")):
                    warnings.append({
                        "rule_id": "battery_block_no_entity",
                        "message": (
                            "A battery block is configured but no battery state "
                            "of charge topic is mapped (mqtt.inputs.battery_soc) "
                            "— confirm this building actually has a battery, or "
                            "remove the block"
                        ),
                    })
            elif not soc_entity or not _ha_entity_exists(soc_entity):
                warnings.append({
                    "rule_id": "battery_block_no_entity",
                    "message": (
                        "A battery block is configured but no live matching "
                        f"entity was found (battery.soc_entity {soc_entity!r}) "
                        "— confirm this building actually has a battery, or "
                        "remove the block"
                    ),
                })

    # INSTRUCTION-324: structured warning envelope. Acknowledged-class rules
    # append {rule_id, message}; legacy informational warnings are plain
    # strings — normalised here to the envelope with rule_id=None (no
    # acknowledgement required, never deploy-blocking).
    structured_warnings = [
        w if isinstance(w, dict) else {"rule_id": None, "message": w}
        for w in warnings
    ]

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": structured_warnings,
    }


@router.post("/test-octopus")
def test_octopus(req: OctopusTestRequest):
    """Delegate to OctopusElectricityProvider.test_credentials and
    OctopusGasProvider.test_credentials per T-27. Both providers share ONE
    Octopus account-walk per request (V2 C-M2) — halves wizard latency and
    avoids duplicate API hits.

    Preserves pre-150B electricity response shape for frontend compatibility
    (V2 C-3) and adds `gas_tariff_code` for the gas-tariff radio (150C
    Task 6b).
    """
    from qsh.tariff.octopus_account import (
        OctopusAccountError,
        _walk_octopus_account,
    )
    from qsh.tariff.octopus_electricity import OctopusElectricityProvider
    from qsh.tariff.octopus_gas import OctopusGasProvider

    api_key = req.api_key.strip()
    account = req.account_number.strip()

    # 159A V2: Resolve a REDACTED sentinel via the per-fuel YAML path. Reads
    # the 150C-migrated shape first; falls back to the gas-side credential
    # mirror (Octopus API keys are per-account, valid across both fuels); falls
    # back finally to a direct read of the legacy energy.octopus.api_key path
    # for unmigrated installs. The previous implementation (155) read only the
    # legacy path and broke every Test press after a fresh Save (150C's
    # _migrate_on_save_strip_legacy deletes energy.octopus on the first
    # per-fuel save).
    #
    # V1 review HIGH#2: an earlier draft delegated the legacy read to
    # qsh.api.routes.config._resolve_sentinel_with_legacy_bridge. That helper
    # currently reads the legacy path unconditionally (see config.py:186-202),
    # so the delegation worked, but the helper's name and docstring imply
    # sentinel-only semantics. A future tightening would silently break this
    # wizard endpoint. V2 reads the legacy path directly to avoid the coupling.
    # The mirror logic in restore_redacted_energy / _restore_with_legacy
    # remains the canonical save-path migration; this resolver is the read-side
    # parallel for the test-credentials endpoint only.
    if api_key == REDACTED_SENTINEL:
        raw = _load_raw_yaml() or {}
        energy = raw.get("energy", {}) if isinstance(raw.get("energy"), dict) else {}
        elec_section = energy.get("electricity", {}) if isinstance(energy.get("electricity"), dict) else {}
        gas_section = energy.get("gas", {}) if isinstance(energy.get("gas"), dict) else {}
        legacy_section = energy.get("octopus", {}) if isinstance(energy.get("octopus"), dict) else {}

        resolved = elec_section.get("octopus_api_key", "") or ""
        source = "per_fuel_electricity"
        if not resolved or resolved == REDACTED_SENTINEL:
            # Octopus API keys are issued per Octopus account and authenticate
            # against both fuels — gas-only-credential-saved installs benefit
            # from the cross-fuel resolve.
            resolved = gas_section.get("octopus_api_key", "") or ""
            source = "per_fuel_gas"
        if not resolved or resolved == REDACTED_SENTINEL:
            # Direct read of legacy energy.octopus.api_key. Equivalent to the
            # legacy_bridge logic in config.py but inlined here per V1 HIGH#2
            # review to remove the semantic coupling to a helper whose name
            # implies sentinel-only semantics.
            resolved = legacy_section.get("api_key", "") or ""
            source = "legacy_octopus_root"
        if not resolved or resolved == REDACTED_SENTINEL:
            resolved = ""
            source = "unresolved"
        api_key = resolved
        logger.debug("test_octopus: resolved redacted api_key from %s (len=%d)", source, len(api_key))

    # V2 C-M2: one shared account walk; both providers consume the result.
    try:
        account_info = _walk_octopus_account(api_key, account)
    except OctopusAccountError as e:
        return {"success": False, "message": str(e)}
    except Exception as e:
        return {"success": False, "message": f"Connection failed: {e}"}

    elec_cfg = {"electricity": {
        "provider": "octopus",
        "octopus_api_key": api_key,
        "octopus_account_number": account,
    }}
    elec = OctopusElectricityProvider(elec_cfg)
    try:
        elec_result = elec.test_credentials_from_account_info(account_info)
    except Exception as e:
        return {"success": False, "message": f"Connection failed: {e}"}

    gas_tariff_code = None
    gas_cfg = {"gas": {
        "provider": "octopus",
        "octopus_api_key": api_key,
        "octopus_account_number": account,
    }}
    gas = OctopusGasProvider(gas_cfg)
    try:
        gas_result = gas.test_credentials_from_account_info(account_info)
        if gas_result.success:
            gas_tariff_code = gas_result.tariff_code
    except Exception as e:
        # V2 C-M5: surface the suppressed error in logs so debug investigation
        # of "why is the gas tariff missing?" doesn't require a code change.
        # Absent gas meter is not a wizard-blocking failure.
        logger.warning("Octopus gas test_credentials failed: %s", e)

    return {
        "success": elec_result.success,
        "message": elec_result.message,
        "tariff_code": elec_result.tariff_code,
        "additional_import_tariffs": elec_result.additional_tariffs or [],
        "export_tariff": elec_result.export_tariff,
        "gas_tariff_code": gas_tariff_code,
        "account_number": account,
    }


class PersistOctopusTariffCodesRequest(BaseModel):
    electricity_tariff_code: Optional[str] = None
    gas_tariff_code: Optional[str] = None
    # INSTRUCTION-410 — outgoing/export tariff code discovered by test-octopus,
    # persisted to energy.electricity.octopus_export_tariff_code (electricity
    # only). Read by create_export_provider to decode the live export rate.
    electricity_export_tariff_code: Optional[str] = None


@router.post("/persist-octopus-tariff-codes")
def persist_octopus_tariff_codes(req: PersistOctopusTariffCodesRequest):
    """INSTRUCTION-174: Persist Octopus tariff codes discovered by
    POST /test-octopus directly to YAML, bypassing the form-state Save
    Changes path. Surgical write — touches only
    energy.<fuel>.octopus_tariff_code on the supplied fuel(s) AND only
    when energy.<fuel>.provider == "octopus". Triggers the standard
    pipeline restart so the new OctopusGasProvider /
    OctopusElectricityProvider instance is built with the persisted
    tariff_code.

    Reads on-disk YAML, not frontend form state, so no other edit is
    pushed. Failure on a single fuel (missing block, non-Octopus
    provider, write error) is logged and reported but does not block
    the other fuel.

    Cross-provider safety: test-octopus performs a single account walk
    and returns BOTH electricity and gas tariff codes when present.
    Mixed-provider users (Octopus electricity + fixed/HA-entity gas)
    must NOT have an Octopus gas tariff code persisted into a
    non-Octopus gas block — the value would be stranded (never read by
    the active provider) but pollute YAML on subsequent form loads.
    The provider gate inside _apply() enforces this; the frontend
    gates symmetrically as defence-in-depth.

    Second writer to energy.<fuel>.octopus_tariff_code (also mutated by
    PATCH /api/config/energy); ordering is serialised by
    read_modify_write so the dual-writer arrangement is race-safe.

    Wizard-owned write path to a config-owned field — co-located with
    test-octopus for caller convenience; the config.py PATCH path
    remains the canonical surface for all other tariff edits.
    """
    # Validation: reject oversize OR empty / whitespace-only codes.
    # Empty codes persisted to YAML behave identically to None for the
    # provider but mask misconfiguration in the form (shows as "saved")
    # and silence the existing "tariff_code not configured" warning.
    for label, code in (
        ("electricity_tariff_code", req.electricity_tariff_code),
        ("gas_tariff_code", req.gas_tariff_code),
        # INSTRUCTION-410 — same non-empty / ≤64-char discipline for the export code.
        ("electricity_export_tariff_code", req.electricity_export_tariff_code),
    ):
        if code is not None and (len(code) > 64 or not code.strip()):
            raise HTTPException(
                status_code=400,
                detail=f"{label} invalid (must be non-empty and ≤64 chars)",
            )

    if (
        req.electricity_tariff_code is None
        and req.gas_tariff_code is None
        and req.electricity_export_tariff_code is None
    ):
        return {
            "persisted": {"electricity": False, "gas": False},
            "restart_required": False,
            "message": "No tariff codes supplied — nothing to persist",
        }

    persisted = {"electricity": False, "gas": False}

    def _apply(raw: dict) -> dict:
        energy = raw.get("energy")
        if not isinstance(energy, dict):
            logger.warning(
                "persist-octopus-tariff-codes: energy block missing or "
                "non-dict — cannot persist"
            )
            return raw
        for fuel, code in (
            ("electricity", req.electricity_tariff_code),
            ("gas", req.gas_tariff_code),
        ):
            if code is None:
                continue
            block = energy.get(fuel)
            if not isinstance(block, dict):
                logger.warning(
                    "persist-octopus-tariff-codes: energy.%s block "
                    "missing or non-dict — skipping",
                    fuel,
                )
                continue
            # V2 DESIGN gate: do not persist into a non-Octopus fuel block.
            # Caller obtained this code via test-octopus account walk; if
            # the active provider for this fuel is fixed/ha_entity/edf,
            # the code is informational only and must not pollute YAML.
            # V3 MEDIUM: fail-closed when `provider:` is absent — explicit
            # provider has been canonical since INSTRUCTION-150C V5 E-M5.
            # An absent key indicates malformed or pre-migration YAML;
            # writing into it would compound the problem.
            if block.get("provider") != "octopus":
                logger.debug(
                    "persist-octopus-tariff-codes: energy.%s.provider=%r "
                    "(not 'octopus') — skipping persist for this fuel",
                    fuel,
                    block.get("provider"),
                )
                continue
            block["octopus_tariff_code"] = code
            persisted[fuel] = True
        # INSTRUCTION-410 — export tariff code (electricity only), written
        # independently of the import code so an export-only persist still lands.
        # Same non-Octopus provider gate; fail-closed when provider is absent.
        if req.electricity_export_tariff_code is not None:
            elec_block = energy.get("electricity")
            if isinstance(elec_block, dict) and elec_block.get("provider") == "octopus":
                elec_block["octopus_export_tariff_code"] = req.electricity_export_tariff_code
                persisted["electricity"] = True
            else:
                logger.debug(
                    "persist-octopus-tariff-codes: energy.electricity block "
                    "missing/non-Octopus — skipping export code persist"
                )
        return raw

    read_modify_write(_apply)

    any_persisted = persisted["electricity"] or persisted["gas"]
    restart_required = False
    flag_write_failed = False
    if any_persisted:
        try:
            with open(paths.RESTART_FLAG, "w") as f:
                f.write("1")
            restart_required = True
        except OSError as e:
            logger.error(
                "persist-octopus-tariff-codes: persisted tariff code(s) "
                "but failed to write restart flag at "
                "%s: %s — user must restart "
                "manually for changes to take effect",
                paths.RESTART_FLAG,
                e,
            )
            flag_write_failed = True

    fuels = [k for k, v in persisted.items() if v]
    if not any_persisted:
        msg = "No persistence performed (energy blocks missing or non-Octopus provider)"
    elif flag_write_failed:
        msg = (
            f"Persisted tariff code(s) for {', '.join(fuels)} but "
            "restart flag could not be written — restart manually for "
            "changes to take effect"
        )
    else:
        msg = f"Persisted tariff code(s) for {', '.join(fuels)} — pipeline restarting"

    return {
        "persisted": persisted,
        "restart_required": restart_required,
        "message": msg,
    }


@router.post("/test-edf-region")
async def test_edf_region(req: TestEdfRegionRequest) -> TestEdfRegionResponse:
    """V3 absorbed from 150E. Single-fetch validation — does the user's
    selected region letter resolve to an upstream tariff that returns
    parseable rate data?"""
    from qsh.tariff import ConfigurationError
    from qsh.tariff.edf_freephase import EDFFreephaseProvider

    try:
        provider = EDFFreephaseProvider(energy_config={
            "electricity": {
                "provider": "edf_freephase",
                "edf_region": req.region,
            }
        })
    except ConfigurationError as e:
        # Invalid region letter (not in A-P table) — surface immediately.
        return TestEdfRegionResponse(success=False, message=str(e))

    provider.refresh()                        # M7: never raises
    err = provider.status().last_error
    if err:
        return TestEdfRegionResponse(success=False, message=err)
    return TestEdfRegionResponse(success=True, message="Region available")


# ── MQTT broker test and topic discovery ──────────────────────────────


class MqttTestRequest(BaseModel):
    broker: str
    port: int = 1883
    username: str = ""
    password: str = ""
    tls: bool = False
    client_id: str = "qsh-wizard"
    topic_prefix: str = ""


class MqttScanRequest(BaseModel):
    broker: str
    port: int = 1883
    username: str = ""
    password: str = ""
    tls: bool = False
    client_id: str = "qsh-wizard-scan"
    topic_prefix: str = ""
    filter_room: Optional[str] = None

    # New in INSTRUCTION-93B: bounded-window aggregation. Anything shorter than
    # 5 s reproduces the pre-93B pathology of missing delta publishers;
    # anything longer than 120 s blocks the wizard UI unacceptably.
    window_seconds: float = Field(default=30.0, ge=5.0, le=120.0)
    aggregate_json_fields: bool = True
    prefer_retained: bool = True


def _mqtt_connect_test(req: MqttTestRequest) -> dict:
    """Run MQTT connection test in a thread (blocking I/O)."""
    import threading
    paho = _paho_mqtt

    connected = threading.Event()
    result = {"success": False, "message": "Timeout"}

    def on_connect(client, userdata, flags, rc, properties=None):
        if rc == 0 or (hasattr(rc, 'value') and rc.value == 0):
            result["success"] = True
            result["message"] = "Connected successfully"
        else:
            result["success"] = False
            result["message"] = f"Connection refused (rc={rc})"
        connected.set()

    try:
        client = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id=req.client_id)
        if req.username:
            client.username_pw_set(req.username, req.password)
        if req.tls:
            client.tls_set()
        client.on_connect = on_connect
        client.connect(req.broker, req.port, keepalive=10)
        client.loop_start()
        connected.wait(timeout=5.0)
        client.disconnect()
        client.loop_stop()
    except Exception as e:
        result = {"success": False, "message": str(e)}

    return result


# Keyword → QSH field mapping used by the wizard's broker-scan suggestion
# engine. Applied against both the topic path and per-JSON-key in the
# aggregated payload (INSTRUCTION-93B).
#
# Ordering matters: iteration stops at the first substring match, so the more
# specific compound keywords (flow_temp, outdoor, outside, …) must come before
# the generic ones (temp, temperature) to avoid "flow_temperature" being
# mis-mapped to outdoor_temp via the bare "temp" substring.
KEYWORD_SCORES = {
    "flow_temp": "hp_flow_temp", "flow": "hp_flow_temp",
    "return": "hp_return_temp",
    "cop": "hp_cop",
    "power": "hp_power", "watt": "hp_power",
    "valve": "valve_position",
    "outdoor": "outdoor_temp", "outside": "outdoor_temp",
    "temperature": "outdoor_temp", "temp": "outdoor_temp",
}


def _mqtt_scan_topics(req: MqttScanRequest) -> dict:
    """Subscribe to broker and aggregate per-topic state over a bounded window.

    Returns the result envelope directly ({"topics": [...], "scan_meta": {...}})
    so the route handler can forward it unchanged.
    """
    import threading
    paho = _paho_mqtt

    PAYLOAD_CAP = 20  # Sliding window: retain the latest N payloads per topic
                      # for field discovery. Finding #3: keep latest, not first,
                      # because late-arriving heartbeats carry full-state.
    state: Dict[str, Dict[str, Any]] = {}  # topic -> aggregation state
    connected = threading.Event()
    lock = threading.Lock()

    def on_connect(client, userdata, flags, rc, properties=None):
        prefix = req.topic_prefix
        sub_topic = f"{prefix}/#" if prefix else "#"
        client.subscribe(sub_topic, qos=0)
        connected.set()

    def on_message(client, userdata, msg):
        try:
            payload = msg.payload.decode("utf-8", errors="replace")
        except Exception:
            return
        is_retained = bool(getattr(msg, "retain", False))
        topic = msg.topic
        now = clock.now()
        with lock:
            entry = state.setdefault(topic, {
                "payloads": [],
                "retained_payload": None,
                "first_seen_ts": now,
                "last_seen_ts": now,
                "message_count": 0,
            })
            entry["payloads"].append(payload)
            # Finding #3: sliding window — keep the latest PAYLOAD_CAP payloads.
            # Field discovery benefits from late-arriving heartbeats, so we must
            # not discard them in favour of the earliest deltas.
            if len(entry["payloads"]) > PAYLOAD_CAP:
                entry["payloads"] = entry["payloads"][-PAYLOAD_CAP:]
            if is_retained and entry["retained_payload"] is None:
                entry["retained_payload"] = payload
            entry["last_seen_ts"] = now
            entry["message_count"] += 1

    started_at = clock.now()
    scan_t0 = _time.time()  # clock: real — start of this computer's own MQTT scan, for duration_s
    try:
        client = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id=req.client_id)
        if req.username:
            client.username_pw_set(req.username, req.password)
        if req.tls:
            client.tls_set()
        client.on_connect = on_connect
        client.on_message = on_message
        client.connect(req.broker, req.port, keepalive=10)
        client.loop_start()
        if not connected.wait(timeout=5.0):
            client.loop_stop()
            return {"topics": [], "scan_meta": _scan_meta(started_at, scan_t0, 0, 0, req.window_seconds)}
        _time.sleep(req.window_seconds)
        client.disconnect()
        client.loop_stop()
    except Exception as exc:
        logger.warning("MQTT scan failed: %s", exc)
        return {"topics": [], "scan_meta": _scan_meta(started_at, scan_t0, 0, 0, req.window_seconds)}

    topics_out = _fold_scan_state(state, req)
    partial = sum(1 for t in topics_out if t["scan_completeness"] == "partial")
    return {
        "topics": topics_out,
        "scan_meta": _scan_meta(started_at, scan_t0, len(topics_out), partial, req.window_seconds),
    }


def _scan_meta(started_at: float, scan_t0: float, total: int, partial: int,
               window: float = 0.0) -> dict:
    """Build the scan_meta envelope returned alongside the topics list."""
    return {
        "started_at": started_at,
        "duration_s": _time.time() - scan_t0,  # clock: real — elapsed time of this computer's own MQTT scan
        "window_seconds": window,
        "total_topics": total,
        "partial_topics": partial,
    }


def _fold_scan_state(state: Dict[str, Dict[str, Any]], req: MqttScanRequest) -> List[dict]:
    """Fold per-topic aggregation state into the result rows."""
    import json

    results: List[dict] = []
    for topic, entry in state.items():
        if req.filter_room and req.filter_room.lower() not in topic.lower():
            continue
        if topic.startswith("$SYS"):
            continue

        payloads: List[str] = entry["payloads"]
        retained: Optional[str] = entry["retained_payload"]
        representative = retained if (req.prefer_retained and retained is not None) else payloads[-1]

        # JSON union across all captured payloads.
        # Finding #4: first-write-wins is correct for *field discovery* — the
        # union is illustrative of which keys the publisher emits, not
        # authoritative for the value on any given key. Consumers using the
        # aggregated payload for mapping purposes should look at the key set,
        # not the values.
        union_dict: Dict[str, Any] = {}
        any_json = False
        for p in payloads:
            try:
                parsed = json.loads(p)
            except (ValueError, TypeError):
                continue
            if not isinstance(parsed, dict):
                continue
            any_json = True
            for k, v in parsed.items():
                # Union semantics: first non-None wins. Later payloads do not
                # overwrite earlier keys, because we care about presence, not
                # the latest value (which is what `representative` already carries).
                if k not in union_dict and v is not None:
                    union_dict[k] = v
        aggregated_payload = json.dumps(union_dict) if (req.aggregate_json_fields and any_json) else None

        completeness = _classify_completeness(entry, payloads, any_json)

        is_numeric = False
        try:
            float(representative)
            is_numeric = True
        except (ValueError, TypeError):
            pass

        lower_topic = topic.lower()
        suggested = next((field for kw, field in KEYWORD_SCORES.items() if kw in lower_topic), None)

        suggested_fields_per_key: Optional[Dict[str, str]] = None
        if union_dict:
            suggested_fields_per_key = {}
            for key in union_dict.keys():
                for kw, field in KEYWORD_SCORES.items():
                    if kw in key.lower():
                        suggested_fields_per_key[key] = field
                        break
            if not suggested_fields_per_key:
                suggested_fields_per_key = None

        results.append({
            "topic": topic,
            "payload": representative[:200],
            "payloads_seen": entry["message_count"],
            "aggregated_payload": aggregated_payload,
            "retained": retained is not None,
            "scan_completeness": completeness,
            "is_numeric": is_numeric,
            "suggested_field": suggested,
            "suggested_fields_per_key": suggested_fields_per_key,
            "suggested_room": req.filter_room,
        })
    return results


def _classify_completeness(entry: Dict[str, Any], payloads: List[str], any_json: bool) -> str:
    """Classify a topic's scan result as retained | heartbeat | partial.

    - 'retained': publisher set retain=true on a full-state payload; we have a
      known-good snapshot regardless of window length.
    - 'heartbeat': no retained payload, but across captured messages we saw at
      least one payload whose JSON key set equals the union of all seen keys —
      i.e. a full-state heartbeat arrived inside the window.
    - 'partial': neither — operator may need to rescan with a longer window.
    """
    import json
    if entry["retained_payload"] is not None:
        return "retained"
    if not any_json:
        # Non-JSON (or single-message) topics are classified as 'heartbeat' when
        # at least one message was seen; there are no deltas to be partial over.
        return "heartbeat" if entry["message_count"] >= 1 else "partial"

    # Compute union key set.
    union_keys: set = set()
    per_message_keys: List[set] = []
    for p in payloads:
        try:
            parsed = json.loads(p)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict):
            keys = set(parsed.keys())
            union_keys |= keys
            per_message_keys.append(keys)

    if not union_keys:
        return "partial"
    # Heartbeat iff any single message's key set equals the union.
    if any(mk == union_keys for mk in per_message_keys):
        return "heartbeat"
    return "partial"


@router.post("/test-mqtt")
async def test_mqtt_connection(req: MqttTestRequest):
    """Test MQTT broker connectivity."""
    import asyncio
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, _mqtt_connect_test, req)
    return result


@router.post("/scan-mqtt-topics")
async def scan_mqtt_topics(req: MqttScanRequest):
    """Discover MQTT topics on broker with bounded-window field aggregation."""
    import asyncio
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, _mqtt_scan_topics, req)
    return result  # {"topics": [...], "scan_meta": {...}}


@router.post("/deploy")
def deploy_config(req: WizardDeployRequest):
    """Write validated config to qsh.yaml and trigger pipeline restart."""
    # INSTRUCTION-237A V2 G-N1: reject an empty heat_sources list as a
    # structurally malformed config BEFORE validation. Surfaces 400 with a
    # clear detail rather than the validator's generic 422 "heat_source.type
    # is required" which would obscure the actual cause.
    _hs_pre = req.config.get("heat_sources")
    if isinstance(_hs_pre, list) and len(_hs_pre) == 0:
        raise HTTPException(
            status_code=400,
            detail="heat_sources must contain at least one entry (empty list is malformed)",
        )

    # INSTRUCTION-537C T2(b) — the wizard's tariff step omits an untouched
    # secret exactly as Settings does; carry it forward from disk BEFORE
    # validation. A declared provider="octopus" block with an omitted
    # (untouched) credential is otherwise rejected by the credential-
    # completeness check below even though the value is recoverable from disk.
    from .config import _load_raw_yaml, preserve_absent_credentials
    existing = _load_raw_yaml() or {}
    if isinstance(req.config.get("energy"), dict) and isinstance(existing.get("energy"), dict):
        req.config["energy"] = preserve_absent_credentials(existing["energy"], req.config["energy"])

    # 1. Final validation
    validation = validate_config(
        WizardValidateRequest(config=req.config, step=None)
    )
    if not validation["valid"]:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Config validation failed",
                "errors": validation["errors"],
            },
        )

    # ── INSTRUCTION-324: acknowledgement gate ──
    # Every fired acknowledged-class warning (rule_id non-null) must be
    # explicitly acknowledged by its instance-qualified id before ANY YAML
    # write. Precedes the section-preservation guard. The restore-backup
    # flow (/api/backup/restore) is exempt by construction — it redeploys a
    # previously-running config and never enters this route.
    required_acks = [
        w["rule_id"]
        for w in validation["warnings"]
        if isinstance(w, dict) and w.get("rule_id")
    ]
    acked = set(req.acknowledged_rule_ids or [])
    outstanding = [r for r in required_acks if r not in acked]
    if outstanding:
        raise HTTPException(
            status_code=409,
            detail={
                "message": (
                    "Deploy blocked — configuration warnings require "
                    "explicit acknowledgement"
                ),
                "outstanding": outstanding,
            },
        )

    # Hydrate redacted secrets and run the section-preservation guard against
    # the on-disk YAML BEFORE any write. The 409 path must short-circuit before
    # yaml.dump, the file write, and the restart-flag write. `existing` was
    # already loaded above (INSTRUCTION-537C T2(b), ahead of validation).
    from .config import (
        _same_name_source,
        carry_dhw_sensors_to_sources,
        preserve_singular_dhw_sensors,
        restore_redacted,
    )

    # Sentinel restore — secrets that the wizard read via /api/config/raw
    # arrive as ***REDACTED*** and would clobber the real value on write.
    req.config = restore_redacted(existing, req.config)

    # INSTRUCTION-237A Task 1c: server-authoritative singular/plural
    # reconciliation. Mirror to singular when only one source; strip the
    # stale singular when 2+; strip source_selection on N→1 (V2 G-N5).
    #
    # Ordering rationale (V2 G-N2): runs AFTER restore_redacted intentionally.
    # Any secrets that restore_redacted merged back into req.config["heat_source"]
    # are duplicates of those already in heat_sources[0] (or are stale singulars
    # from a prior install), and are correctly discarded along with the stale
    # singular block. Running this BEFORE restore_redacted would risk losing
    # real secrets that the user redacted then re-submitted.
    #
    # Runs BEFORE the section-preservation guard so the guard sees the
    # post-reconciliation key set and doesn't 409 on a legitimate 1→N transition.
    # Empty-list rejection (V2 G-N1) is handled earlier at deploy-entry to
    # surface a clear 400 before validation can mis-report it as 422.
    heat_sources = req.config.get("heat_sources")
    if isinstance(heat_sources, list) and len(heat_sources) >= 1:
        if len(heat_sources) == 1:
            # INSTRUCTION-378: re-merge the DHW signal-source keys the plural
            # payload strips (236). Two-call precedence: the wizard-submitted
            # singular (StepHotWater authors heat_source.sensors.hot_water_boolean
            # into req.config — a legitimate full-config author, distinct from the
            # 236 Settings-surface contract) wins; the on-disk singular gap-fills.
            # setdefault ordering: first call seeds from submitted, second seeds
            # only the keys still absent. deepcopy keeps heat_sources[0] stripped.
            mirrored = copy.deepcopy(heat_sources[0])
            preserve_singular_dhw_sensors(req.config.get("heat_source") or {}, mirrored)
            preserve_singular_dhw_sensors(existing.get("heat_source") or {}, mirrored)
            # INSTRUCTION-674 — and the keys of the on-disk source of the same name (674-R3).
            preserve_singular_dhw_sensors(
                _same_name_source(existing.get("heat_sources"), mirrored.get("name")), mirrored
            )
            req.config["heat_source"] = mirrored
            # V2 G-N5: N→1 transition. If the prior on-disk config had
            # source_selection (multi-source install reducing to single),
            # drop it from the outgoing config so it doesn't survive.
            req.config.pop("source_selection", None)
        else:
            # INSTRUCTION-674 (674-R3) — the hot-water keys go to the sources
            # first: the submitted singular block wins, the on-disk one gap-fills.
            carry_dhw_sensors_to_sources(
                heat_sources,
                existing.get("heat_sources"),
                [req.config.get("heat_source"), existing.get("heat_source")],
            )
            req.config.pop("heat_source", None)

    # Section-preservation guard — refuse a deploy that would drop any
    # top-level section present in the on-disk YAML, unless force=True.
    if existing:
        removed_sections = set(existing.keys()) - set(req.config.keys())
        # INSTRUCTION-324: wizard_acknowledgements is stamped server-side
        # AFTER this guard on every deploy — its absence from the incoming
        # payload is never destructive.
        removed_sections.discard("wizard_acknowledgements")
        # INSTRUCTION-237A Task 1c: exempt legitimate 1→N / N→1 transitions
        # from the destructive-drop check. Reconciliation above already
        # stripped the relevant key from req.config in each direction.
        hs_list = req.config.get("heat_sources")
        if isinstance(hs_list, list):
            if "heat_source" in removed_sections and len(hs_list) >= 2:
                removed_sections.discard("heat_source")
            if "source_selection" in removed_sections and len(hs_list) == 1:
                removed_sections.discard("source_selection")
        if removed_sections and not req.force:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": (
                        "Refusing destructive deploy — existing top-level "
                        "sections would be removed"
                    ),
                    "existing_sections": sorted(existing.keys()),
                    "incoming_sections": sorted(req.config.keys()),
                    "removed_sections": sorted(removed_sections),
                    "hint": (
                        "Re-enter the wizard via Welcome → Edit Existing to "
                        "hydrate from the existing config, or POST /deploy "
                        "with {force: true} to override."
                    ),
                },
            )
        if removed_sections and req.force:
            logger.info(
                "wizard/deploy: force=True override accepted — "
                "existing_sections=%d, incoming_sections=%d, removed_sections=%s",
                len(existing), len(req.config), sorted(removed_sections),
            )

    # ── INSTRUCTION-324: stamp the acknowledgement audit trail ──
    # One key per acknowledged instance (instance-qualified rule ids), value
    # is the deploy timestamp. Re-stamped on every deploy: a rule that no
    # longer fires needs no acknowledgement, so its old entry drops out.
    # PyYAML round-trips colon-bearing keys (emitter_kw_defaulted:lounge)
    # cleanly — plain scalars only break on colon-followed-by-space, and the
    # room-name suffix is the config key (no spaces). Pinned by
    # test_config_property_carrythrough.py.
    _ack_ts = clock.now_dt(timezone.utc).isoformat(timespec="seconds")
    req.config["wizard_acknowledgements"] = {rid: _ack_ts for rid in required_acks}

    # ── INSTRUCTION-570A: the stored form of the location level ──
    # validate_config has refused an inadmissible pair above (422).
    if isinstance(req.config.get("telemetry"), dict):
        from qsh.telemetry_location import canonicalise_location

        canonicalise_location(req.config["telemetry"])

    # ── Telemetry: generate install_id before writing YAML (H1/H2 resolution) ──
    telemetry_cfg = req.config.get("telemetry", {})
    if telemetry_cfg.get("agreed") and not telemetry_cfg.get("install_id"):
        import uuid as _uuid
        telemetry_cfg["install_id"] = str(_uuid.uuid4())
        req.config["telemetry"] = telemetry_cfg
        logger.info("Wizard: generated install_id %s", telemetry_cfg["install_id"])

    # ── INSTRUCTION-152 Task 5: Daikin EDLA082 step override ──
    # Vendor-specific quantum: if the configured flow entity is on a Daikin
    # EDLA082 family unit, set flow_control.step_override = 1.0 so the
    # dispatcher rounds to the integer values the unit actually retains.
    # Other Daikin manufacturers get a WARNING log only — empirical evidence
    # of integer-only retention is for the EDLA082 family specifically.
    _apply_daikin_step_override(req.config)

    # ── INSTRUCTION-152 Task 6: gate optional flow helper entities ──
    # Probe input_number.flow_min_temperature / flow_max_temperature
    # independently. Each name is written into YAML only if it exists; if
    # absent, an empty string is written to suppress the runtime default
    # that would otherwise generate a 404 on every boot.
    _gate_optional_flow_helpers(req.config)

    # ── INSTRUCTION-153B Task 1: strip empty entries from list-typed entity fields ──
    # Frontend StepRooms.tsx:99-111 `addTrvSlot()` appends empty placeholders
    # when the user clicks "+ TRV"; unfilled slots survive to the deploy payload.
    # Strip them here so the on-disk YAML stays clean.
    _strip_empty_entity_list_entries(req.config)

    # ── INSTRUCTION-412 D7/R2: shared heat_sources boundary guard ──
    # The SAME per-entry validator the settings PATCH surface calls (element shape,
    # duplicate topics, response-timeout band, capability band + resolved-pair
    # coherence, operating-vs-effective-capability, operating-pair inversion). Pinned
    # HERE — after _strip_empty_entity_list_entries (the last transform that mutates
    # req.config) and before the 192 pre-write snapshot below — so the validated
    # array is byte-identical to the written array by position (R2). Newly enforces
    # the duplicate-topic and response-timeout checks on the wizard surface, closing
    # the pre-existing sibling bypass (D7). Structural shape → 400, value → 422:
    # a save the runtime would clamp/revert/ignore is rejected here, visibly (R5).
    _hs_guard = req.config.get("heat_sources")
    if isinstance(_hs_guard, list):
        from qsh.api.heat_source_validation import validate_heat_sources_list

        _hs_err = validate_heat_sources_list(_hs_guard)
        if _hs_err is not None:
            raise HTTPException(status_code=_hs_err[0], detail=_hs_err[1])

    # INSTRUCTION-192: pre-write snapshot. First-boot deploys (no
    # pre-existing qsh.yaml) raise SourceMissingError, which is caught
    # and logged but does not abort — there is nothing to snapshot.
    # Other failures abort the deploy so the operator's recovery path
    # is preserved.
    from qsh.api.snapshots import (
        snapshot_capture,
        SnapshotCaptureError,
        SourceMissingError,
    )
    try:
        # Pass YAML_PATH explicitly so the snapshot captures the same
        # file the wizard is about to overwrite, even when the test
        # fixture monkeypatches wiz_mod.YAML_PATH only.
        snapshot_capture(trigger_path="wizard_deploy", source_path=YAML_PATH)
    except SourceMissingError:
        logger.info(
            "module=config_snapshot event=skipped_first_boot trigger_path=wizard_deploy"
        )
    except SnapshotCaptureError as exc:
        logger.error(
            "module=config_snapshot event=capture_failed trigger_path=wizard_deploy error=%r",
            exc,
        )
        raise HTTPException(
            status_code=500,
            detail="Configuration snapshot failed; deploy aborted to preserve recoverability.",
        ) from exc

    # 2. Write YAML
    yaml_content = yaml.dump(
        req.config,
        default_flow_style=False,
        allow_unicode=True,
        sort_keys=False,
    )

    header = (
        "# QSH Configuration — generated by Setup Wizard\n"
        "# Managed by QSH Web UI — manual edits will be overwritten on next save.\n\n"
    )

    try:
        os.makedirs(os.path.dirname(YAML_PATH), exist_ok=True)
        with open(YAML_PATH, "w") as f:
            f.write(header + yaml_content)
        logger.info("Wizard: wrote config to %s", YAML_PATH)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to write config: {e}")

    # Telemetry registration is intentionally NOT triggered here.
    # TelemetryService is the sole owner of the api_token lifecycle (set on
    # successful /register inside _push_worker, cleared on AUTH_FAILED). Calling
    # register() from the wizard before the pipeline runs creates "probe"
    # installs that hit the backend but never produce a real payload — see
    # INSTRUCTION-130 Cohort 1 for the failure mode this delete eliminates.

    # 3. Force process exit to trigger HA supervisor restart with new config.
    #    In setup mode the main thread is blocked on api_thread.join() with no
    #    cycle loop, so the standard /config/qsh_restart_requested flag mechanism
    #    cannot fire. The flag is intentionally NOT written here — the supervisor
    #    restart picks up the new YAML on next boot. The short delay before
    #    os._exit(0) ensures the HTTP response reaches the client before the
    #    process dies.
    def _deferred_exit():
        import time
        time.sleep(1)  # Let the HTTP 200 response flush to the client
        logger.info("Wizard deploy: forcing process exit for restart")
        os._exit(0)

    import threading
    threading.Thread(target=_deferred_exit, name="wizard-restart", daemon=True).start()

    return {
        "deployed": True,
        "yaml_path": YAML_PATH,
        "message": "Configuration saved. Pipeline restarting...",
        "warnings": validation.get("warnings", []),
    }


# ---------------------------------------------------------------------------
# INSTRUCTION-154C: capacity backfill for the existing fleet
# ---------------------------------------------------------------------------


class CapacityBackfillRequest(BaseModel):
    capacity_kw: float = Field(
        ...,
        ge=1.0,
        le=100.0,
        description="Rated capacity in kW (1-100 inclusive)",
    )


@router.post("/backfill_capacity", response_model=Dict[str, Any])
def backfill_capacity(req: CapacityBackfillRequest) -> Dict[str, Any]:
    """One-shot endpoint for the existing fleet to populate
    heat_source.capacity_kw without a full wizard re-run.

    Writes to the canonical schema slot. If the install uses the singular dict
    schema (heat_source: {...}), updates that. If it uses the flat schema
    (heat_source_type at top level), updates hp_capacity_kw or
    boiler_capacity_kw. Either way the telemetry sender's
    _resolve_heat_source_metadata() picks up the value on the next push cycle.

    Returns the resolved (schema, key, value) so the operator can verify the
    write landed in the right place.
    """
    from qsh.config_io import read_modify_write

    written: Dict[str, Any] = {"schema": None, "key": None, "value": req.capacity_kw}

    def _apply(raw: dict) -> dict:
        # Singular dict schema first.
        hs = raw.get("heat_source")
        if isinstance(hs, dict):
            hs["capacity_kw"] = req.capacity_kw
            written["schema"] = "heat_source.dict"
            written["key"] = "heat_source.capacity_kw"
            return raw
        # Flat schema fallback.
        flat_type = raw.get("heat_source_type")
        if is_heat_pump_family(flat_type):
            raw["hp_capacity_kw"] = req.capacity_kw
            written["schema"] = "flat"
            written["key"] = "hp_capacity_kw"
            return raw
        if flat_type in ("gas_boiler", "oil_boiler", "lpg_boiler"):
            raw["boiler_capacity_kw"] = req.capacity_kw
            written["schema"] = "flat"
            written["key"] = "boiler_capacity_kw"
            return raw
        # Neither schema present — write to singular dict (the modern shape).
        raw.setdefault("heat_source", {})["capacity_kw"] = req.capacity_kw
        written["schema"] = "heat_source.dict (created)"
        written["key"] = "heat_source.capacity_kw"
        return raw

    read_modify_write(_apply)
    return {"success": True, "written": written}
