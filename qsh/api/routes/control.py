"""Control settings API — comfort temperature, shadow/live mode, shoulder threshold, boost.

Read endpoints use SharedState (driver-agnostic).
All write endpoints are config-based and work on all drivers.
"""

import os
import logging
from typing import Callable, Optional

import requests
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ... import clock
from ..state import shared_state, PendingWriteback
from .config import read_modify_write
from qsh.occupancy.comfort_schedule import get_comfort_schedule_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/control", tags=["control"])

HA_TIMEOUT = 5

# INSTRUCTION-268 — writeback round-trip verification constants.
WRITEBACK_TOLERANCE_C: float = 0.05
WRITEBACK_DEADLINE_S: float = 60.0


def _get_ha_headers():
    """Lazily resolve HA Supervisor credentials."""
    token = os.getenv("SUPERVISOR_TOKEN")
    if not token:
        return None, None, None
    url = "http://supervisor/core"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    return url, token, headers


def _set_entity(entity_id: str, value):
    """Set an HA entity via service call."""
    ha_url, _, ha_headers = _get_ha_headers()
    if not ha_headers:
        raise HTTPException(status_code=503, detail="No SUPERVISOR_TOKEN")

    if entity_id.startswith("input_boolean."):
        service = "turn_on" if value else "turn_off"
        payload = {"entity_id": entity_id}
        svc_domain = "input_boolean"
    elif entity_id.startswith("input_number."):
        service = "set_value"
        payload = {"entity_id": entity_id, "value": float(value)}
        svc_domain = "input_number"
    else:
        raise HTTPException(status_code=400, detail=f"Unsupported entity: {entity_id}")

    try:
        resp = requests.post(
            f"{ha_url}/api/services/{svc_domain}/{service}",
            headers=ha_headers,
            json=payload,
            timeout=HA_TIMEOUT,
        )
        resp.raise_for_status()
    except requests.RequestException as e:
        raise HTTPException(status_code=502, detail=f"HA service call failed: {e}")


def _get_entity(entity_id: str, default=None):
    """Read an HA entity's current state."""
    ha_url, _, ha_headers = _get_ha_headers()
    if not ha_headers:
        return default
    try:
        resp = requests.get(
            f"{ha_url}/api/states/{entity_id}",
            headers=ha_headers,
            timeout=HA_TIMEOUT,
        )
        if resp.status_code == 200:
            return resp.json().get("state", default)
    except requests.RequestException:
        pass
    return default


def _update_config_key(key_path: str, value) -> Callable[[dict], dict]:
    """Build a transform that sets a single config key.

    key_path supports dot notation for nested keys:
    - "comfort_temp" -> raw["comfort_temp"] = value
    - "antifrost.oat_threshold" -> raw["antifrost"]["oat_threshold"] = value

    Raises HTTPException(503) on template/empty configs — callers MUST
    NOT succeed silently when the write cannot land. See INSTRUCTION-125
    review finding M1.
    """
    def transform(raw: dict) -> dict:
        if not raw.get("rooms"):
            raise HTTPException(
                status_code=503,
                detail=(
                    f"Cannot persist {key_path}: config is template/empty. "
                    "Complete initial setup before writing."
                ),
            )
        parts = key_path.split(".")
        target = raw
        for part in parts[:-1]:
            target = target.setdefault(part, {})
        target[parts[-1]] = value
        return raw
    return transform


@router.get("")
def get_control_settings():
    """Return current comfort temperature and control mode.

    Reads from SharedState (driver-agnostic). comfort_temp is populated
    by the pipeline each cycle from the driver's InputBlock.
    """
    config = shared_state.get_config()
    snap = shared_state.get_snapshot()

    if not config:
        return {
            "comfort_temp": snap.comfort_temp,
            "control_enabled": snap.control_enabled,
        }

    # Antifrost OAT threshold
    antifrost_cfg = config.get("antifrost", {}) if config else {}
    antifrost_threshold = antifrost_cfg.get("oat_threshold", 7.0)

    # Resolve current comfort target from schedule (if active)
    cs = get_comfort_schedule_store()
    active_comfort = cs.resolve()

    _ct = config.get("comfort_temp")
    _comfort = _ct if _ct is not None else 20.0
    return {
        "comfort_temp": _comfort,
        "comfort_temp_active": active_comfort or _comfort,
        "comfort_schedule_active": active_comfort is not None,
        "control_enabled": snap.control_enabled,
        "antifrost_threshold": antifrost_threshold,
    }


# ── Antifrost OAT threshold ────────────────────────────────────────


class AntifrostThresholdBody(BaseModel):
    value: float


@router.post("/antifrost-threshold")
def set_antifrost_threshold(body: AntifrostThresholdBody):
    """Set the antifrost OAT threshold (live — takes effect next cycle)."""
    if body.value < 0.0 or body.value > 15.0:
        raise HTTPException(
            status_code=400,
            detail="Threshold must be between 0 and 15°C",
        )

    # 1. Update in-memory config (live effect, no restart). The operator
    # key is the resolver's fallback (drivers/ha/sensor_fetcher.py); the
    # consumer key is written too, in memory only, for immediate effect on
    # drivers that do not run the resolver (INSTRUCTION-544A).
    config = shared_state.get_config()
    if config is not None:
        config["antifrost_oat_threshold_internal"] = body.value
        config.setdefault("antifrost", {})["oat_threshold"] = body.value

    # 2. Persist the operator key to YAML (survives restart)
    try:
        read_modify_write(_update_config_key("antifrost_oat_threshold_internal", body.value))
    except HTTPException:
        raise  # safety-critical — caller must see 503
    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail=f"Failed to persist antifrost_oat_threshold_internal: {e}",
        )

    return {"antifrost_threshold": body.value}


class ComfortTempBody(BaseModel):
    value: float


@router.post("/comfort-temp")
def set_comfort_temp(body: ComfortTempBody):
    """Set the global comfort target temperature.

    Updates in-memory config (takes effect next cycle) and persists to
    qsh.yaml (survives restart). Works on all drivers.

    This is the default/fallback comfort temp. If a comfort schedule is
    active, scheduled periods override this value during their windows.
    """
    if body.value < 15.0 or body.value > 25.0:
        raise HTTPException(status_code=400, detail="Temperature must be between 15 and 25°C")

    # 1. Update in-memory config (live effect, no restart). comfort_temp's
    # operator key is pid_target_internal (owner ruling 1, INSTRUCTION-544A)
    # — the MQTT driver's _resolve_mqtt_control() already falls back to it
    # (INSTRUCTION-105). The consumer key is written too, in memory only,
    # for immediate effect on drivers that do not run the resolver.
    config = shared_state.get_config()
    if config is not None:
        config["comfort_temp"] = body.value
        config["pid_target_internal"] = body.value

    # 2. Persist the operator key to YAML (survives restart). This is now
    # the route's one persisted write — comfort_temp is memory-only.
    try:
        read_modify_write(_update_config_key("pid_target_internal", body.value))
    except HTTPException:
        raise  # safety-critical — caller must see 503
    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail=f"Failed to persist pid_target_internal: {e}",
        )

    # Write the retained MQTT topic the driver actually reads.  Note the key
    # must be "comfort_temp" — the topic suffix the MQTT driver subscribes to
    # (control/comfort_temp).  Publishing to control/pid_target achieves
    # nothing because the driver does not read that topic. Wrapped in its
    # own try — the persisted write above has already landed, so a failure
    # here must not cost the caller its success response (the mechanism
    # behind the §1.1 defect: a statement placed after an unguarded call
    # that raises never runs). Closes on the complement, not a named type,
    # for the same reason T6(b)'s handler does.
    try:
        _mqtt_writeback("comfort_temp", str(body.value))
    except BaseException as e:
        logger.warning("comfort_temp MQTT writeback failed: %s", e)

    return {"comfort_temp": body.value}


class ControlModeBody(BaseModel):
    enabled: bool


@router.post("/mode")
def set_control_mode(body: ControlModeBody):
    """Toggle between shadow mode (false) and active/live control (true).

    Updates in-memory config (takes effect next cycle) and persists to
    qsh.yaml (survives restart). Works on all drivers.

    Sync behaviour:
      - HA driver with dfan entity configured: writes
        `entities.dfan_control_toggle` (typically input_boolean.dfan_control)
        so the HA helper stays in lock-step with the yaml intent. If the
        service call fails, the yaml write is kept and the sync is queued
        in pending_ha_syncs; the ShadowController retries on the next cycle.
      - HA driver without dfan entity configured: no external write. The
        pipeline's read_inputs() uses resolve_value() with internal key
        `control_enabled` (INSTRUCTION-125), which this endpoint also
        writes. The next cycle picks up the new internal value.
      - MQTT driver: publishes the new value, retained, on the driver's own
        client to the Active-Control topic that the driver subscribes to
        (configured_control_topic; the default suffix is
        control/dfan_control), whatever the control method
        (INSTRUCTION-627A).
      - HA driver with control_method == "mqtt": publishes to the same
        topic through the HA mqtt.publish service.

    The yaml write is the source of truth regardless of driver. A failed
    HA or MQTT sync never rolls back the yaml write; the pipeline
    reconciles on the next cycle via the resolver.

    Config prerequisites:
      - On the HA driver the retained publish runs only with
        `control_method: mqtt` in qsh.yaml. Without it, `set_control_mode`
        writes yaml and in-memory config only, and the driver reads
        `control_enabled` directly (INSTRUCTION-125) on the next cycle.
      - On the MQTT driver the pipeline reads the topic first (cache-first,
        "external wins") and the write gate reads `control_enabled`. This
        route writes both. Another publisher on the topic still wins at
        the next read.
    """
    # 1. Update in-memory config (live effect, no restart)
    config = shared_state.get_config()
    if config is not None:
        config["control_enabled"] = body.enabled

    # 2. Persist to YAML (survives restart)
    try:
        read_modify_write(_update_config_key("control_enabled", body.enabled))
    except HTTPException:
        raise  # Task 6: safety-critical — caller must see 503
    except Exception as e:
        logger.warning("Failed to persist control_enabled: %s", e)

    # 3. Sync to HA helper entity (HA driver only; skip MQTT-only installs).
    # yaml is the source of truth — do NOT roll back the yaml write on HA
    # service failure.  The failure is recorded in pending_ha_syncs and the
    # ShadowController retries every cycle until it succeeds (see
    # qsh/pipeline/controllers/shadow_controller.py:61-83).
    driver = config.get("driver", "ha") if config is not None else "ha"
    if driver == "ha":
        from ...drivers.resolve import deep_get
        dfan_entity = deep_get(config or {}, "entities.dfan_control_toggle")
        if dfan_entity:
            try:
                _set_entity(dfan_entity, body.enabled)
            except HTTPException as e:
                # _set_entity raises HTTPException for HA service failures.
                # Treat as transient — record for retry.
                from ...drivers.ha.sync_queue import pending_ha_syncs
                pending_ha_syncs["dfan_control"] = body.enabled
                logger.warning(
                    "dfan_control HA sync failed (%s); queued for retry next cycle",
                    e.detail,
                )
            except Exception:
                # Defensive — unexpected error path. Use logger.exception so
                # the stack trace is captured; the HTTPException branch above
                # uses logger.warning because its `detail` is already a clean
                # summary and the exception type is expected.
                from ...drivers.ha.sync_queue import pending_ha_syncs
                pending_ha_syncs["dfan_control"] = body.enabled
                logger.exception(
                    "dfan_control HA sync failed (unexpected); queued for retry next cycle"
                )

    # 4. Sync to MQTT. INSTRUCTION-627A — the shared write-back publishes
    # the new value, retained, to the topic that the MQTT driver subscribes
    # to for this control (configured_control_topic, with the driver's
    # prefix rule): through the driver's own client on the MQTT driver, and
    # through the HA mqtt.publish service on the HA driver with the mqtt
    # control method. "mqtt_sync" is unconditional and five-valued
    # (INSTRUCTION-442): the outcome of the publish when the install has an
    # MQTT leg, and the route-level literal for no leg when it has none —
    # consumers never infer from absence. A failure of the leg never fails
    # the request: the config write above has landed.
    try:
        mqtt_sync = _mqtt_writeback("dfan_control", str(body.enabled).lower())
        if mqtt_sync not in ("sent", "not_applicable"):
            logger.warning(
                "dfan_control MQTT publish NOT sent (outcome=%s)", mqtt_sync
            )
    except Exception as e:
        mqtt_sync = "failed"
        logger.warning("dfan_control MQTT publish failed: %s", e)

    return {"control_enabled": body.enabled, "mqtt_sync": mqtt_sync}


# ── Forecast extension master enable (INSTRUCTION-200 V3) ───────────


class ForecastMasterEnableBody(BaseModel):
    enabled: bool


@router.get("/forecast-master-enable")
def get_forecast_master_enable():
    """Return the current DFAN forecast-extension master-enable flag.

    Reads in-memory config. Defaults to False when the key is absent
    (opt-in per installation, design §6.4)."""
    config = shared_state.get_config()
    value = bool(config.get("forecast_extension_master_enable", False)) if config else False
    return {"forecast_extension_master_enable": value}


@router.post("/forecast-master-enable")
def set_forecast_master_enable(body: ForecastMasterEnableBody):
    """Toggle the DFAN forecast-extension master-enable flag.

    Updates in-memory config (takes effect next cycle) and persists to
    qsh.yaml (survives restart). Single-point operator authority — when
    False, every forecast-aware controller treats the extension as
    inactive (defence-in-depth per design §6.4).

    YAML write is the audit trail (mirror of set_control_mode pattern).
    No HA / MQTT sync — the flag is QSH-internal."""
    # 1. Update in-memory config (live effect, no restart)
    config = shared_state.get_config()
    if config is not None:
        config["forecast_extension_master_enable"] = body.enabled

    # 2. Persist to YAML (survives restart)
    try:
        read_modify_write(_update_config_key("forecast_extension_master_enable", body.enabled))
    except HTTPException:
        raise  # Safety-critical — caller must see 503 on template/empty config.
    except Exception as e:
        logger.warning("Failed to persist forecast_extension_master_enable: %s", e)

    return {"forecast_extension_master_enable": body.enabled}


# ── Forecast extension act enable (INSTRUCTION-664G, 664-R1) ─────────


class ForecastActEnableBody(BaseModel):
    enabled: bool


@router.get("/forecast-act-enable")
def get_forecast_act_enable():
    """The act key of the forecast extension (INSTRUCTION-664A). True only
    when the in-memory value is the boolean True."""
    config = shared_state.get_config()
    value = bool(config.get("forecast_extension_act_enable", False) is True) if config else False
    return {"forecast_extension_act_enable": value}


@router.post("/forecast-act-enable")
def set_forecast_act_enable(body: ForecastActEnableBody):
    """Sets the act key: in memory (next cycle) and in qsh.yaml (restart).
    While it is False, no forecast-aware controller acts on its composite
    confidence (664A, 664B). Setting it is an owner act for the whole
    installation; the cutover gate does not set it."""
    config = shared_state.get_config()
    if config is not None:
        config["forecast_extension_act_enable"] = body.enabled
    try:
        read_modify_write(_update_config_key("forecast_extension_act_enable", body.enabled))
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("Failed to persist forecast_extension_act_enable: %s", e)
    logger.info("forecast_extension_act_enable set to %s via the API", body.enabled)
    return {"forecast_extension_act_enable": body.enabled}


# ── Internal value endpoints ──────────────────────────────────────────


class FlowMinBody(BaseModel):
    value: float


@router.patch("/flow-min")
def set_flow_min_internal(body: FlowMinBody):
    """Set the internal flow minimum temperature.

    Updates in-memory config and persists to qsh.yaml.
    Cross-validates against flow_max_internal.
    """
    if body.value < 20.0 or body.value > 45.0:
        raise HTTPException(status_code=422, detail="flow_min_internal must be between 20.0 and 45.0")

    # Step validation
    if round(body.value * 2) != body.value * 2:
        raise HTTPException(status_code=422, detail="flow_min_internal must be a multiple of 0.5")

    config = shared_state.get_config()
    if config is not None:
        flow_max = config.get("flow_max_internal", 50.0)
        if body.value >= flow_max:
            raise HTTPException(
                status_code=422,
                detail=f"flow_min_internal ({body.value}) must be less than flow_max_internal ({flow_max})",
            )
        config["flow_min_internal"] = body.value

    # Persist to YAML
    try:
        read_modify_write(_update_config_key("flow_min_internal", body.value))
    except Exception as e:
        logger.warning("Failed to persist flow_min_internal: %s", e)

    # MQTT write-back if MQTT driver active
    _mqtt_writeback("flow_min", str(body.value))

    return {"flow_min_internal": body.value}


class FlowMaxBody(BaseModel):
    value: float


@router.patch("/flow-max")
def set_flow_max_internal(body: FlowMaxBody):
    """Set the internal flow maximum temperature.

    Updates in-memory config and persists to qsh.yaml.
    Cross-validates against flow_min_internal.
    """
    if body.value < 30.0 or body.value > 60.0:
        raise HTTPException(status_code=422, detail="flow_max_internal must be between 30.0 and 60.0")

    if round(body.value * 2) != body.value * 2:
        raise HTTPException(status_code=422, detail="flow_max_internal must be a multiple of 0.5")

    config = shared_state.get_config()
    if config is not None:
        flow_min = config.get("flow_min_internal", 25.0)
        if body.value <= flow_min:
            raise HTTPException(
                status_code=422,
                detail=f"flow_max_internal ({body.value}) must be greater than flow_min_internal ({flow_min})",
            )
        config["flow_max_internal"] = body.value

    # Persist to YAML
    try:
        read_modify_write(_update_config_key("flow_max_internal", body.value))
    except Exception as e:
        logger.warning("Failed to persist flow_max_internal: %s", e)

    _mqtt_writeback("flow_max", str(body.value))

    return {"flow_max_internal": body.value}


class WritesPerHourBody(BaseModel):
    value: int


@router.patch("/flow-writes-per-hour")
def set_flow_writes_per_hour(body: WritesPerHourBody):
    """Set the per-hour LWT-flow write cap (3–6 writes/hr).

    Hot-applied via ControlDebouncer.set_flow_debounce_time(seconds).
    No pipeline restart required.
    """
    if not isinstance(body.value, int) or body.value < 3 or body.value > 6:
        raise HTTPException(
            status_code=422,
            detail="flow_writes_per_hour must be an integer in [3, 6]",
        )
    config = shared_state.get_config()
    if config is not None:
        config["flow_writes_per_hour"] = body.value
    try:
        read_modify_write(_update_config_key("flow_writes_per_hour", body.value))
    except Exception as e:
        logger.warning("Failed to persist flow_writes_per_hour: %s", e)
    debouncer = shared_state.get_debouncer()
    if debouncer is not None:
        debouncer.set_flow_debounce_time(3600.0 / body.value)
    return {"flow_writes_per_hour": body.value, "restart_required": False}


@router.patch("/mode-writes-per-hour")
def set_mode_writes_per_hour(body: WritesPerHourBody):
    """Set the per-hour HP mode-change write cap (3–6 writes/hr).

    Hot-applied via ControlDebouncer.set_mode_debounce_time(seconds).
    No pipeline restart required.
    """
    if not isinstance(body.value, int) or body.value < 3 or body.value > 6:
        raise HTTPException(
            status_code=422,
            detail="mode_writes_per_hour must be an integer in [3, 6]",
        )
    config = shared_state.get_config()
    if config is not None:
        config["mode_writes_per_hour"] = body.value
    try:
        read_modify_write(_update_config_key("mode_writes_per_hour", body.value))
    except Exception as e:
        logger.warning("Failed to persist mode_writes_per_hour: %s", e)
    debouncer = shared_state.get_debouncer()
    if debouncer is not None:
        debouncer.set_mode_debounce_time(3600.0 / body.value)
    return {"mode_writes_per_hour": body.value, "restart_required": False}


class PidTargetBody(BaseModel):
    value: float


@router.patch("/pid-target")
def set_pid_target_internal(body: PidTargetBody):
    """Set the internal PID target temperature.

    Updates in-memory config and persists to qsh.yaml.
    """
    if body.value < 15.0 or body.value > 25.0:
        raise HTTPException(status_code=422, detail="pid_target_internal must be between 15.0 and 25.0")

    if round(body.value * 2) != body.value * 2:
        raise HTTPException(status_code=422, detail="pid_target_internal must be a multiple of 0.5")

    # comfort's operator key, pid_target_internal, is the route's own
    # setpoint (owner ruling 1). The consumer key is written too, in
    # memory only, so the mock driver — which reads the consumer key and
    # runs no resolver — sees the edit immediately (INSTRUCTION-544A).
    config = shared_state.get_config()
    if config is not None:
        config["pid_target_internal"] = body.value
        config["comfort_temp"] = body.value

    # Persist to YAML
    try:
        read_modify_write(_update_config_key("pid_target_internal", body.value))
    except HTTPException:
        raise  # safety-critical — caller must see 503
    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail=f"Failed to persist pid_target_internal: {e}",
        )

    # INSTRUCTION-401 Task 3.3: key must be "comfort_temp" — the driver's
    # pending-writeback lookup is a literal-string match on that key
    # (driver.py:592), and comfort_temp resolves to the configured pid_target
    # topic. The previous "pid_target" key was never looked up and published to
    # a topic nothing reads (see the explanatory note at set_comfort_temp).
    _mqtt_writeback("comfort_temp", str(body.value))

    return {"pid_target_internal": body.value}


class DfanControlBody(BaseModel):
    enabled: bool


@router.patch("/dfan-control")
def set_dfan_control_internal(body: DfanControlBody):
    """Set the shadow/live toggle via PATCH.

    Functionally identical to POST /api/control/mode — retained as a
    separate endpoint for clients that prefer the PATCH pattern and for
    the MQTT write-back side-effect below. Returns
    {"control_enabled": bool}.
    """
    config = shared_state.get_config()
    if config is not None:
        config["control_enabled"] = body.enabled

    try:
        read_modify_write(_update_config_key("control_enabled", body.enabled))
    except HTTPException:
        raise  # Task 6: safety-critical — caller must see 503
    except Exception as e:
        logger.warning("Failed to persist control_enabled: %s", e)

    _mqtt_writeback("dfan_control", str(body.enabled).lower())

    return {"control_enabled": body.enabled}


def _writeback_topic_suffix(config: dict, control_key: str) -> str:
    """Resolve the write-back publish suffix through the SAME resolution the
    MQTT driver uses for its subscriptions (topic_map.configured_control_topic),
    so INSTRUCTION-268 round-trips survive operator-configured custom topics.
    Fixed-suffix write-back controls keep control/{key}: flow_min and
    flow_max, and the away keys that api/routes/away.py passes (away,
    away_days, {room}/away, {room}/away_days — INSTRUCTION-627A)."""
    from ...drivers.mqtt.topic_map import configured_control_topic
    if control_key == "comfort_temp":
        return configured_control_topic(config, "pid_target")
    if control_key == "dfan_control":
        return configured_control_topic(config, "dfan")
    return f"control/{control_key}"


def _mqtt_writeback(control_key: str, payload: str) -> str:
    """Publish a value to the MQTT control topic if MQTT driver is active.

    This ensures Web UX changes are reflected on the MQTT bus for
    external subscribers (Task 5 — E4).

    INSTRUCTION-268: after a successful or attempted publish, records a
    PendingWriteback on shared_state so the MQTT driver's next read_inputs
    cycle can verify the round-trip.

    INSTRUCTION-401: the publish topic is resolved through the same
    configured_control_topic() the driver subscribes with, then prefixed with
    driver `_prefixed` parity (bare suffix when the prefix is empty), so custom
    control topics do not desync the write-and-readback round-trip.

    INSTRUCTION-627A: returns the outcome of the publish leg, in the values
    of the mqtt_sync field of POST /api/control/mode — "not_applicable" when
    the install has no MQTT leg, else "sent", "suppressed", "failed" or
    "no_token". A payload that float() does not read (a boolean "true" or
    "false") is published and no PendingWriteback is recorded for it.
    """
    config = shared_state.get_config()
    if config is None:
        return "not_applicable"

    driver = config.get("driver", "ha")
    written_at = clock.now()
    client_unavailable = False
    topic = None
    suffix = _writeback_topic_suffix(config, control_key)
    outcome = "failed"

    if driver == "mqtt":
        # Direct MQTT driver — publish to control topic via shared client ref
        prefix = config.get("mqtt", {}).get("topic_prefix", "")
        topic = f"{prefix}/{suffix}" if prefix else suffix
        try:
            client = shared_state.get_mqtt_client()
            if client:
                client.publish(topic, payload, retain=True, qos=1)
                outcome = "sent"
                logger.info(
                    "MQTT write-back: topic=%s payload=%s retain=True qos=1 written_at=%.3f",
                    topic, payload, written_at,
                )
            else:
                client_unavailable = True
                logger.warning(
                    "MQTT write-back skipped for %s: MQTT client not yet available",
                    control_key,
                )
        except Exception as e:
            logger.warning("MQTT write-back failed for %s: %s", control_key, e)
    elif driver == "ha" and config.get("control_method") == "mqtt":
        # HA driver with MQTT flow control — publish via HA MQTT service
        prefix = config.get("mqtt", {}).get("topic_prefix", "")
        topic = f"{prefix}/{suffix}" if prefix else suffix
        try:
            from ...drivers.ha.integration import WriteOutcome, set_ha_service
            result = set_ha_service(
                "mqtt",
                "publish",
                {"topic": topic, "payload": payload, "retain": True},
            )
            outcome = result.value
            # INSTRUCTION-442 — the success INFO only asserts publishes that
            # were actually sent; the PendingWriteback below is recorded in
            # every branch ("attempted publish", INSTRUCTION-268) and remains
            # the functional non-arrival detector.
            if result is WriteOutcome.SENT:
                logger.info(
                    "MQTT write-back (via HA): topic=%s payload=%s retain=True written_at=%.3f",
                    topic, payload, written_at,
                )
            else:
                logger.warning(
                    "MQTT write-back (via HA) NOT sent (outcome=%s) for %s: topic=%s payload=%s",
                    result.value, control_key, topic, payload,
                )
        except Exception as e:
            logger.warning("MQTT write-back (via HA) failed for %s: %s", control_key, e)
    else:
        # Neither MQTT driver nor HA+MQTT control method — no MQTT involved.
        return "not_applicable"

    # INSTRUCTION-627A — a payload that is not a number (the "true" or
    # "false" of dfan_control) has no numeric round-trip, and the MQTT
    # driver verifies comfort_temp only. No record.
    try:
        value = float(payload)
    except (TypeError, ValueError):
        return outcome
    shared_state.set_pending_writeback(PendingWriteback(
        key=control_key,
        value=value,
        written_at=written_at,
        deadline=written_at + WRITEBACK_DEADLINE_S,
        client_unavailable=client_unavailable,
    ))
    return outcome


# ── Shoulder threshold (hp_min_output_kw) ────────────────────────────

@router.get("/shoulder-threshold")
def get_shoulder_threshold():
    """Return the current shoulder shutdown threshold (kW)."""
    config = shared_state.get_config()
    value = config.get("hp_min_output_kw", 2.0) if config else 2.0
    return {"hp_min_output_kw": value}


class ShoulderThresholdBody(BaseModel):
    value: float


@router.patch("/shoulder-threshold")
def set_shoulder_threshold(body: ShoulderThresholdBody):
    """Set the shoulder shutdown threshold (kW).

    Updates in-memory config (takes effect next cycle) and persists to
    qsh.yaml (survives restart). No pipeline restart required.
    """
    if body.value < 0.5 or body.value > 10.0:
        raise HTTPException(
            status_code=400,
            detail="Threshold must be between 0.5 and 10.0 kW",
        )

    # Update in-memory config for immediate effect. The operator key is the
    # resolver's fallback; the consumer key is written too, in memory only
    # (INSTRUCTION-544A). This is the boot/edit value only — on a
    # multi-source install INSTRUCTION-330's SSC re-stamps hp_min_output_kw
    # from the active source every cycle unless entities.shoulder_threshold
    # is configured (OB-04), unchanged here.
    config = shared_state.get_config()
    if config is not None:
        config["hp_min_output_kw_internal"] = body.value
        config["hp_min_output_kw"] = body.value

    # Persist the operator key to qsh.yaml
    try:
        read_modify_write(_update_config_key("hp_min_output_kw_internal", body.value))
    except HTTPException:
        raise  # safety-critical — caller must see 503
    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail=f"Failed to persist hp_min_output_kw_internal: {e}",
        )

    return {"hp_min_output_kw": body.value}


# ── Overtemp protection (INSTRUCTION-42A) ──────────────────────────


@router.get("/overtemp-protection")
def get_overtemp_protection():
    """Return the current overtemp protection threshold (C)."""
    config = shared_state.get_config()
    value = config.get("overtemp_protection", 23.0) if config else 23.0
    return {"overtemp_protection": value}


class OvertempProtectionBody(BaseModel):
    value: float


@router.patch("/overtemp-protection")
def set_overtemp_protection(body: OvertempProtectionBody):
    """Set the overtemp protection threshold (C).

    Updates in-memory config and persists to qsh.yaml.
    No pipeline restart required — takes effect next cycle.
    """
    if body.value < 18.0 or body.value > 30.0:
        raise HTTPException(
            status_code=400,
            detail="Overtemp protection must be between 18.0 and 30.0 C",
        )

    # Update in-memory config for immediate effect. The operator key is the
    # resolver's fallback; the consumer key is written too, in memory only
    # (INSTRUCTION-544A).
    config = shared_state.get_config()
    if config is not None:
        config["overtemp_protection_internal"] = body.value
        config["overtemp_protection"] = body.value

    # Persist the operator key to qsh.yaml
    try:
        read_modify_write(_update_config_key("overtemp_protection_internal", body.value))
    except HTTPException:
        raise  # safety-critical — caller must see 503
    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail=f"Failed to persist overtemp_protection_internal: {e}",
        )

    return {"overtemp_protection": body.value}


# ── External setpoints config (INSTRUCTION-42A) ───────────────────


@router.get("/external-setpoints")
def get_external_setpoints():
    """Return current external setpoint entity ID configuration."""
    config = shared_state.get_config()
    entities = config.get("entities", {}) if config else {}
    return {
        "comfort_temp": entities.get("comfort_temp", ""),
        "flow_min_temp": entities.get("flow_min_temp", ""),
        "flow_max_temp": entities.get("flow_max_temp", ""),
        "antifrost_oat_threshold": entities.get("antifrost_oat_threshold", ""),
        "shoulder_threshold": entities.get("shoulder_threshold", ""),
        "overtemp_protection": entities.get("overtemp_protection", ""),
        # INSTRUCTION-649B — the heat-pump warm-up time entity.
        "hp_warmup_minutes": entities.get("hp_warmup_minutes", ""),
    }


class ExternalSetpointsBody(BaseModel):
    comfort_temp: Optional[str] = None
    flow_min_temp: Optional[str] = None
    flow_max_temp: Optional[str] = None
    antifrost_oat_threshold: Optional[str] = None
    shoulder_threshold: Optional[str] = None
    overtemp_protection: Optional[str] = None
    hp_warmup_minutes: Optional[str] = None  # INSTRUCTION-649B


@router.patch("/external-setpoints")
def set_external_setpoints(body: ExternalSetpointsBody):
    """Update external setpoint entity IDs.

    Partial update — only provided fields are changed. Empty string
    clears the entity (reverts to internal value). Null/missing fields
    are left unchanged.

    Updates in-memory config entities dict and persists to qsh.yaml.
    """
    config = shared_state.get_config()
    updates = body.model_dump(exclude_none=True)

    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    # Update in-memory entities dict
    if config is not None:
        entities = config.setdefault("entities", {})
        for key, value in updates.items():
            entities[key] = value

    # Persist to YAML
    # NOTE: flow_min/flow_max entity IDs persist to heat_source.flow_min_entity /
    # flow_max_entity (legacy location from before external_setpoints existed).
    # The other 4 persist to the new external_setpoints section. This split exists
    # because flow_min/max entity registration in config.py reads from heat_source,
    # and changing that would break existing installations.
    try:
        def _apply_external_setpoints(raw: dict) -> dict:
            if not raw.get("rooms"):
                return raw
            ext_sp = raw.setdefault("external_setpoints", {})
            for key, value in updates.items():
                if key == "flow_min_temp":
                    raw.setdefault("heat_source", {})["flow_min_entity"] = value
                elif key == "flow_max_temp":
                    raw.setdefault("heat_source", {})["flow_max_entity"] = value
                else:
                    ext_sp[key] = value
            return raw
        read_modify_write(_apply_external_setpoints)
    except Exception as e:
        logger.warning("Failed to persist external setpoints: %s", e)

    return {"updated": list(updates.keys())}


# ── Per-room boost ──────────────────────────────────────────────────


class BoostStartBody(BaseModel):
    target: float       # Boost target temperature (°C)
    duration_m: int     # Duration in minutes


@router.post("/rooms/{room}/boost")
def start_boost(room: str, body: BoostStartBody):
    """Start a per-room boost.

    Forces HP on if in shoulder monitoring. Self-cancels on duration
    expiry or when room reaches boost target.
    """
    if body.target < 15.0 or body.target > 30.0:
        raise HTTPException(
            status_code=400,
            detail="Boost target must be between 15 and 30°C",
        )

    if body.duration_m < 15 or body.duration_m > 120:
        raise HTTPException(
            status_code=400,
            detail="Duration must be between 15 and 120 minutes",
        )

    config = shared_state.get_config()
    if config and room not in config.get("rooms", {}):
        raise HTTPException(status_code=404, detail=f"Room '{room}' not found")

    snap = shared_state.get_snapshot()
    current_target = snap.rooms.get(room, {}).get("target", snap.comfort_temp) if snap else 21.0

    if body.target <= current_target:
        raise HTTPException(
            status_code=400,
            detail=f"Boost target ({body.target}°C) must be above current target ({current_target}°C)",
        )

    boost_ctrl = shared_state.get_boost_controller()
    if boost_ctrl is None:
        raise HTTPException(status_code=503, detail="Pipeline not initialised")

    boost, replaced = boost_ctrl.start_boost(
        room=room,
        target=body.target,
        duration_s=body.duration_m * 60,
        current_target=current_target,
    )

    return {
        "room": room,
        "boost_target": boost.target,
        "duration_m": body.duration_m,
        "expires_at": boost.expires_at,
        "replaced_existing": replaced,
    }


@router.delete("/rooms/{room}/boost")
def cancel_boost(room: str):
    """Cancel an active boost for a room."""
    boost_ctrl = shared_state.get_boost_controller()
    if boost_ctrl is None:
        raise HTTPException(status_code=503, detail="Pipeline not initialised")

    if not boost_ctrl.cancel_boost(room):
        raise HTTPException(status_code=404, detail=f"No active boost for '{room}'")

    return {"room": room, "boost_cancelled": True}


@router.get("/boost")
def get_active_boosts():
    """Return all active boosts."""
    boost_ctrl = shared_state.get_boost_controller()
    if boost_ctrl is None:
        return {"boosts": {}}

    boosts = boost_ctrl.get_active_boosts()
    now = clock.now()
    return {
        "boosts": {
            room: {
                "target": b.target,
                "original_target": b.original_target,
                "duration_m": b.duration_s // 60,
                "remaining_s": b.remaining_s(now),
                "started_at": b.started_at,
            }
            for room, b in boosts.items()
        }
    }
