/** TypeScript types for QSH configuration shapes. */

export type Driver = 'ha' | 'mqtt'

export interface MqttTopicInput {
  topic: string
  format?: 'plain' | 'json'
  json_path?: string
  scale?: number
  offset?: number
  // INSTRUCTION-629D — the unit of a power topic. QSH reads a power topic in
  // kW unless its entry declares 'W' (INSTRUCTION-629B).
  unit?: 'W' | 'kW'
}

export interface MqttConfig {
  broker: string
  port: number
  username?: string
  password?: string
  client_id?: string
  tls?: boolean
  topic_prefix?: string
  inputs: Record<string, MqttTopicInput>
  outputs?: {
    flow_temp?: string
    mode?: string
  }
}

export type RoomMqttTopicValue = string | MqttTopicInput

/** INSTRUCTION-604B — the MQTT window contact (INSTRUCTION-604A): a topic,
 *  or a mapping; `invert` is true for a sensor that reads true when closed. */
export type RoomMqttWindowTopicValue = string | (MqttTopicInput & { invert?: boolean })

/** INSTRUCTION-627B — the TRV setpoint readback: a topic, a mapping, or a
 *  list of these (one for each TRV of the room). */
export type RoomMqttTrvReadbackValue = RoomMqttTopicValue | RoomMqttTopicValue[]

export interface RoomMqttTopics {
  room_temp?: RoomMqttTopicValue
  // INSTRUCTION-224C/E — valve_position accepts a list of topic strings for
  // multi-emitter zones (mirrors the 222B valve_setpoint/trv_setpoint
  // backend precedent). Each list entry maps to one emitter stem at the
  // driver layer.
  valve_position?: RoomMqttTopicValue | string[]
  // INSTRUCTION-581 — output topics accept a list of topic strings. The driver
  // publishes the same value to every topic in the list (INSTRUCTION-222B).
  valve_setpoint?: string | string[]
  trv_setpoint?: string | string[]
  // INSTRUCTION-669D — the Type 2 output topics of INSTRUCTION-669C: the
  // closing degree and the external-temperature input of the TRV.
  valve_closing_degree?: string | string[]
  trv_external_temperature?: string | string[]
  // INSTRUCTION-627B — the topic on which the TRV reports its setpoint.
  trv_setpoint_readback?: RoomMqttTrvReadbackValue
  // INSTRUCTION-668C — the topic on which the TRV reports the temperature at
  // its own head (INSTRUCTION-668B). The same forms as the readback.
  trv_temperature?: RoomMqttTrvReadbackValue
  occupancy_sensor?: string
  window_sensor?: RoomMqttWindowTopicValue
}

/** Boundary referencing another room (INSTRUCTION-106A/B).
 *  `floor_ceiling` is auto-set when a floor or ceiling face references a room;
 *  the UI does not offer it as a user-selectable option on wall faces. */
export interface RoomBoundaryYaml {
  room: string
  type?: 'wall' | 'open' | 'party' | 'floor_ceiling'
}

/** Face value — a reserved literal (per-face) or a RoomBoundaryYaml (scalar or array). */
export type FaceValue = 'external' | 'ground' | 'roof' | 'unheated' | RoomBoundaryYaml | RoomBoundaryYaml[]

/** Normalise a face value to an array of room refs. String literals and null return []. */
export function normaliseFaceRefs(face: FaceValue | null | undefined): RoomBoundaryYaml[] {
  if (face == null || typeof face === 'string') return []
  if (Array.isArray(face)) return face
  return [face]
}

/** True when a face value contains at least one room reference.
 *  NOTE: Empty arrays should not exist (backend validates against them),
 *  but the check is defensive for intermediate editing states. */
export function hasRoomRefs(face: FaceValue | null | undefined): boolean {
  if (face == null || typeof face === 'string') return false
  if (Array.isArray(face)) return face.length > 0
  return 'room' in face
}

/** True when a face value is a single RoomBoundaryYaml (not array, not string). */
export function isSingleRoomRef(face: FaceValue | null | undefined): face is RoomBoundaryYaml {
  return !!face && typeof face === 'object' && !Array.isArray(face) && 'room' in face
}

export interface RoomEnvelopeYaml {
  north_wall?: FaceValue | null
  east_wall?: FaceValue | null
  south_wall?: FaceValue | null
  west_wall?: FaceValue | null
  floor?: FaceValue | null
  ceiling?: FaceValue | null
}

/** Per-room boolean output (INSTRUCTION-131A schema, exposed via 162A).
 *  Validation rules live in qsh.config.validate_auxiliary_output_block on
 *  the backend; the frontend mirrors them client-side via AuxOutputEditor. */
export interface AuxiliaryOutputYaml {
  enabled?: boolean
  ha_entity?: string | null
  mqtt_topic?: string | null
  rated_kw?: number
  min_on_time_s?: number
  min_off_time_s?: number
  max_cycles_per_hour?: number
}

export interface RoomConfigYaml {
  area_m2: number
  facing?: string
  ceiling_m?: number
  /** Storey index (−1 basement, 0 ground, 1 first, ...). */
  floor?: number
  /** 6-face room envelope. */
  envelope?: RoomEnvelopeYaml
  emitter_kw?: number
  emitter_type?: 'radiator' | 'ufh' | 'fan_coil' | 'none'
  trv_entity?: string | string[]
  independent_sensor?: string
  // INSTRUCTION-231C — list-form for multi-emitter rooms (open_plan
  // pattern). Parallels trv_entity which was widened to string | string[]
  // in a pre-231 instruction; 231C closes the schema-asymmetry gap.
  heating_entity?: string | string[]
  control_mode?: 'indirect' | 'direct' | 'none'
  valve_hardware?: 'direct_type1' | 'direct_type2' | 'generic'
  valve_scale?: number
  trv_name?: string
  // INSTRUCTION-669D — the setpoint limits of an MQTT room's TRV (INSTRUCTION-669B).
  trv_setpoint_min_c?: number
  trv_setpoint_max_c?: number
  /** INSTRUCTION-526A — optional operator-set label. The YAML mapping key
   *  remains the room's identity; this is only a label. */
  display_name?: string
  mqtt_topics?: RoomMqttTopics
  occupancy_sensor?: string
  occupancy_debounce?: number
  occupancy_fallback?: 'schedule' | 'occupied' | 'last_known'
  last_known_timeout_s?: number
  /** INSTRUCTION-569F — the room's window contact entity (Home Assistant). */
  window_sensor?: string
  /** INSTRUCTION-569F — seconds a contact must read open before QSH treats the
   *  window as open. INSTRUCTION-572D: set in the room's settings. */
  window_open_delay_s?: number
  /** INSTRUCTION-478A/478B — predictive-occupancy learner enable + sensor
   *  class, round-tripped via the `rooms` section PATCH (qsh/config.py:1390-1391). */
  predictive_occupancy?: boolean
  occupancy_class?: 'motion' | 'presence'
  /** Per-room auxiliary boolean output (INSTRUCTION-131A schema). */
  auxiliary_output?: AuxiliaryOutputYaml | null

  /** INSTRUCTION-172 — per-room absolute target override for monitor-only
   *  zones with manual TRVs. Range [10.0, 25.0] °C. Backend rejects unless
   *  `control_mode === 'none'`. */
  fixed_setpoint?: number

  // Per-zone away internal values (36C — N3)
  away_active_internal?: boolean
  away_days_internal?: number
}

/** Response from PATCH /api/rooms/envelope (INSTRUCTION-106A). */
export interface EnvelopePatchResponse {
  updated: string[]
  warnings: string[]
  restart_required: boolean
}

/** Response from POST/PUT /api/rooms/{name} (INSTRUCTION-162A).
 *  `created` is set on POST, `updated` on PUT. `warnings` always present
 *  (empty list when nothing fired). */
export interface RoomCrudResponse {
  created?: string
  updated?: string
  restart_required: boolean
  warnings: string[]
}

/** 422 detail shape when auxiliary_output validation fails (INSTRUCTION-162A).
 *  Other 422 paths still return `detail: string` per the existing convention;
 *  discriminate via `typeof detail === 'object' && detail.kind === 'aux'`. */
export interface AuxValidationErrorDetail {
  errors: string[]
  warnings: string[]
  kind: 'aux'
}

export interface HeatSourceYaml {
  name?: string
  type: 'heat_pump' | 'gshp' | 'gas_boiler' | 'oil_boiler' | 'lpg_boiler'
  efficiency?: number
  min_output_kw?: number
  // INSTRUCTION-154C: nameplate rated capacity (kW). Heat pumps:
  // electrical input. Boilers: fuel input. Powers fleet telemetry's
  // heat_pump.declared_output_kw column.
  capacity_kw?: number
  // INSTRUCTION-339B/C: per-source command-to-fire response timeout (s).
  // Times the dead-time gate's operator readback alarm. Validity [30, 900] s.
  // Unset → resolves to the per-source-type default (HP/GSHP 180, boilers 300).
  response_timeout_s?: number
  // INSTRUCTION-646B: per-source off-power threshold (kW). Input power below
  // it reads as off. Validity [0.05, 1.0] kW (INSTRUCTION-646A). Unset → the
  // type value (heat pump 0.1 kW, boiler 0.5 kW).
  off_power_threshold_kw?: number
  flow_min?: number
  flow_max?: number
  // INSTRUCTION-412: operator-asserted appliance flow-temperature capability (°C).
  // Per-axis optional; each axis defaults to the type's registry envelope when
  // unset. Bounded to the absolute guard band [20, 90] and coherence-checked as a
  // resolved pair at the PATCH/deploy boundary and at config load.
  capability_flow_min?: number
  capability_flow_max?: number
  flow_min_entity?: string
  flow_max_entity?: string
  // INSTRUCTION-575H: hydraulic protection. Read from the primary source
  // (heat_sources[0]) at config load (INSTRUCTION-575E).
  // min_flow_rate: Tier 1 trip flow (L/min); required when sensors.flow_rate is set.
  // bypass_rooms: rooms forced open when flow starves; absent or empty = automatic.
  // bypass_setpoint: setpoint (°C) applied to a bypass room; absent = 25.
  min_flow_rate?: number
  bypass_rooms?: string[]
  bypass_setpoint?: number
  fuel_cost_per_kwh?: number
  // Widened under INSTRUCTION-245 to mirror the per-source `sensors` slot
  // shape (INSTRUCTION-241B): HA driver stores a string entity_id; MQTT
  // driver stores a MqttTopicInput object with topic/format/json_path.
  fuel_cost_entity?: string | MqttTopicInput
  carbon_factor?: number
  // Same widening; see comment above.
  carbon_factor_entity?: string | MqttTopicInput
  flow_control?: {
    method?: 'ha_service' | 'mqtt' | 'entity'
    domain?: string
    service?: string
    entity_id?: string
    topic?: string
    mode_topic?: string
    flow_entity?: string
    mode_entity?: string
    base_data?: Record<string, unknown>
  }
  on_off_control?: {
    domain?: string
    service?: string
    entity_id?: string
    device_id?: string
  }
  pump_control?: {
    method?: 'mqtt' | 'ha_service'
    topic?: string
    entity_id?: string
    max_speed_pct?: number
  }
  // For HA driver: each slot stores a string entity_id.
  // For MQTT driver: each slot stores a MqttTopicInput object (INSTRUCTION-241B).
  sensors?: {
    flow_temp?: string | MqttTopicInput
    power_input?: string | MqttTopicInput
    heat_output?: string | MqttTopicInput
    total_energy?: string | MqttTopicInput
    cop?: string | MqttTopicInput
    delta_t?: string | MqttTopicInput
    return_temp?: string | MqttTopicInput
    flow_rate?: string | MqttTopicInput
    water_heater?: string | MqttTopicInput
    hot_water_boolean?: string | MqttTopicInput
    pump_power?: string | MqttTopicInput
    // INSTRUCTION-364 — optional cooling-status sensor (HA: heat_sources[i].
    // sensors.cooling_active). MQTT maps it system-level via mqtt.inputs.
    cooling_active?: string | MqttTopicInput
  }
}

export interface SourceSelectionYaml {
  mode: 'auto' | string
  preference: number
  min_dwell_minutes: number
  score_deadband_pct: number
  max_switches_per_day: number
  // INSTRUCTION-649C — the heat-pump warm-up hold (backend INSTRUCTION-649A).
  // Optional: an install that never set them reads the backend defaults
  // (off, 15 min at 10 °C, 50 min at −3 °C).
  hp_warmup_enabled?: boolean
  hp_warmup_minutes_mild?: number
  hp_warmup_minutes_cold?: number
}

// 228B Task 1: frontend-internal representation of source-selection
// settings. The `lock:<name>` mode form is the component-state shape;
// it is stripped to the bare `<name>` at the save boundary because the
// backend's _find_source_by_mode at source_selection.py expects raw
// names (no prefix). Unit conventions stay in line with the existing
// YAML wire shape: dwell is stored in minutes, deadband as percentage,
// cap as an integer count. 228B-internal `SourceSelectionConfig` is a
// thin alias that adds the lock-form mode type for clarity at the call
// sites; the persisted format remains `SourceSelectionYaml`.
export interface SourceSelectionConfig {
  mode: 'auto' | `lock:${string}`
  preference: number               // 0.0..1.0, the weight of cost (0=pure carbon, 1=pure cost)
  min_dwell_minutes: number        // backend YAML key; integer minutes
  score_deadband_pct: number       // backend YAML key; percentage 0..100
  max_switches_per_day: number     // 1..48 (UI clamp, INSTRUCTION-649C; backend has no upper bound)
}

export interface OutdoorYaml {
  temperature?: string
  weather_forecast?: string
}

export interface OctopusYaml {
  api_key?: string
  account_number?: string
  hp_euid?: string
  zone_entity_id?: string
  rates?: {
    current_day?: string
    next_day?: string
    current_day_export?: string
    next_day_export?: string
  }
}

// INSTRUCTION-150E: Per-fuel tariff config types. Wizard / Settings build
// these and PATCH /api/config; backend's migrate-on-save (150C) strips
// any legacy keys.
// INSTRUCTION-158C: + 'ha_entity' for HA-brokered rates (Octopus HACS
// integration et al). The matching ElectricityTariffConfig.rates_entity
// holds the HA entity ID; no API key required.
// INSTRUCTION-577C: + 'time_of_use' — a manual tariff of bands (TouBand).
export type ElectricityProviderKind = 'octopus' | 'edf_freephase' | 'fixed' | 'ha_entity' | 'time_of_use'
export type GasProviderKind = 'octopus' | 'fixed'

// INSTRUCTION-577C: one band of a manual time-of-use day. `start` is "HH:MM"
// on the half-hour (Europe/London clock time); the band ends where the next
// band starts. lib/touBands.ts holds the arithmetic; the backend refuses a
// list that breaks these rules (qsh/tariff/time_of_use.py::band_errors).
export interface TouBand {
  start: string
  rate: number
}

export interface ElectricityTariffConfig {
  provider: ElectricityProviderKind
  octopus_api_key?: string
  octopus_account_number?: string
  octopus_tariff_code?: string
  // INSTRUCTION-410 — outgoing/export tariff code; decoded live by the
  // dedicated export provider. Persisted to energy.electricity via wizard deploy.
  octopus_export_tariff_code?: string
  edf_region?: string     // A-P
  fixed_rate?: number
  rates_entity?: string        // 158C: HA-brokered rates path (current day)
  rates_entity_next?: string   // 159C: HA-brokered rates path (next day, optional). Concatenated with rates_entity by the HA driver per 159B Task 5.
  bands?: TouBand[]            // 577C: provider 'time_of_use' only
}

export interface GasTariffConfig {
  provider: GasProviderKind
  octopus_api_key?: string
  octopus_account_number?: string
  octopus_tariff_code?: string
  fixed_rate?: number
}

export interface FixedOnlyTariffConfig {
  provider: 'fixed'
  fixed_rate: number
}

// INSTRUCTION-136A Task 6: tariff aggression mode + thresholds.
export type TariffAggressionMode = 'comfort' | 'optimise' | 'aggressive'

export interface TariffAggressionConfig {
  comfort_threshold?: number
  optimise_threshold?: number
  aggressive_threshold?: number
  preheat_lookahead_hours?: number
  overshoot_guard_c?: number
  sysid_immaturity_fallback_fraction?: number
  u_maturity_observations?: number
  c_maturity_observations?: number
}

export interface EnergyYaml {
  octopus?: OctopusYaml
  fixed_rates?: {
    import_rate?: number
    export_rate?: number
  }
  fallback_rates?: {
    cheap?: number
    standard?: number
    peak?: number
    export?: number
  }
  // INSTRUCTION-150E: per-fuel provider configs. Optional during the
  // 150C migrate-on-save rollout window.
  electricity?: ElectricityTariffConfig
  gas?: GasTariffConfig
  lpg?: FixedOnlyTariffConfig
  oil?: FixedOnlyTariffConfig
  // INSTRUCTION-136A Task 6: aggression slider state.
  tariff_aggression_mode?: TariffAggressionMode
  tariff_aggression?: TariffAggressionConfig
}

export interface ThermalYaml {
  peak_loss_kw?: number
  peak_external_temp?: number
  thermal_mass_per_m2?: number
  heat_up_tau_h?: number
  overtemp_protection?: number
  persistent_zones?: string[]
}

export interface OccupancyScheduleYaml {
  schedule?: string | { weekday?: string; weekend?: string }
}

export interface ControlYaml {
  dfan_control_entity?: string
  pid_target_entity?: string
  dfan_control_topic?: string
  pid_target_topic?: string
  dfan_control_json_path?: string   // optional JSON dot-path for the Active-Control payload
  pid_target_json_path?: string     // optional JSON dot-path for the PID-Target payload
  nudge_budget?: number
}

export interface BatteryYaml {
  soc_entity?: string
  soc_topic?: string
  min_soc_reserve?: number
  efficiency?: number
  voltage?: number
  max_rate_kw?: number
  // INSTRUCTION-606A/606B — battery power input and the price of its energy.
  power_entity?: string
  power_invert?: boolean
  stored_energy_rate_gbp_per_kwh?: number
}

export interface GridYaml {
  power_entity?: string
  power_topic?: string
  nominal_voltage?: number
  min_voltage?: number
  max_voltage?: number
}

export interface InverterYaml {
  fallback_efficiency?: number
}

export interface SolarYaml {
  production_entity?: string
  production_topic?: string
}

export interface HwScheduleYaml {
  source?: 'entity' | 'fixed' | 'octopus'
  entity_id?: string
  attribute_name?: string
  fixed_start_time?: string
}

export interface HwTankYaml {
  volume_litres?: number
  target_temperature?: number
  water_heater_entity?: string
  sensor_top?: string
  sensor_bottom?: string
}

export interface HwPrechargeYaml {
  enabled?: boolean
  factor?: number
  lead_minutes?: number
  min_cycle_minutes?: number
}

/** The seven `historian.store` keys, exactly (INSTRUCTION-510C P1, read at
 *  `qsh/config.py:3329-3340`). `cutover` is the `manual`/`auto` policy key;
 *  `cutover_force` is a standing config flag, distinct from the one-shot
 *  `force` a cutover request can carry. */
export interface StoreYaml {
  shadow?: boolean
  cutover?: 'manual' | 'auto'
  cutover_force?: boolean
  retention_days?: number
  local_cache_days?: number
  external_path?: string | null
  parity_report?: boolean
}

export interface HistorianYaml {
  enabled?: boolean
  /** The UI writes only `'qsdb'` (INSTRUCTION-524B); `'influxdb'` appears
   *  only on a section a hand edit or an older release left behind. */
  backend?: 'influxdb' | 'qsdb'
  /** The builder's shape is `mirror.influxdb.{...}` (`config.py:3375-3390`).
   *  Declared so a loaded section round-trips through the panel's
   *  full-section PATCH without losing it (INSTRUCTION-524B T1, P1 row 10). */
  mirror?: {
    influxdb?: {
      enabled?: boolean
      host?: string
      port?: number
      database?: string
      username?: string
      password?: string
    }
  }
  host?: string
  port?: number
  database?: string
  username?: string
  password?: string
  batch_size?: number
  flush_interval_s?: number
  store?: StoreYaml
}

export interface ShoulderYaml {
  forecast_horizon_hours?: number
}

export interface SummerYaml {
  demand_threshold_kw?: number
}

export type HwPlanType = 'W' | 'Y' | 'S' | 'S+' | 'C' | 'Combi'

export type LocationLevel = 'region' | 'district' | 'sector'

export interface TelemetryYaml {
  agreed?: boolean
  install_id?: string
  api_token?: string | null
  region?: string
  location_level?: LocationLevel
  location_code?: string | null
  endpoint?: string
}

/** INSTRUCTION-324 — owner-declared building ground truth. Captured at the
 *  top of StepRooms; total_floor_area_m2 is required by the wizard truth
 *  gate (validity band 30–1000 m²) and anchors the Σ-room-area
 *  reconciliation error. bedrooms is an optional soft archetype key. */
export interface PropertyYaml {
  total_floor_area_m2?: number
  bedrooms?: number
}

/** INSTRUCTION-368 — Taxonomy-V1 §3.5 fabric-class enum (D5 dimension). */
export type FabricClass =
  | 'solid_wall'
  | 'cavity_unfilled'
  | 'cavity_filled'
  | 'timber_frame'
  | 'sip'
  | 'mixed'
  | 'unknown'

// INSTRUCTION-373B — per-device battery SoC entry. Top-level flat list
// (device-keyed, room recorded), parsed by 371A at qsh/config.py:1823-1838.
export interface BatteryDeviceYaml {
  device: string
  battery_entity: string
  room: string
}

/** INSTRUCTION-572B — the three names of the open-window inference mode
 *  (qsh/window_inference.py). */
export type WindowInferenceMode = 'disabled' | 'observe' | 'act'

/** INSTRUCTION-572B — the top-level section that holds the mode. A key that
 *  this interface does not name is kept when the section is stored. */
export interface WindowDetectionYaml {
  inference?: WindowInferenceMode
  [key: string]: unknown
}

export interface QshConfigYaml {
  driver?: 'ha' | 'mqtt'
  rooms?: Record<string, RoomConfigYaml>
  battery_devices?: BatteryDeviceYaml[]
  mqtt?: MqttConfig
  heat_source?: HeatSourceYaml
  heat_sources?: HeatSourceYaml[]
  source_selection?: SourceSelectionYaml
  outdoor?: OutdoorYaml
  energy?: EnergyYaml
  thermal?: ThermalYaml
  control?: ControlYaml
  occupancy?: Record<string, OccupancyScheduleYaml> & {
    sensor_debounce_s?: number
    sensor_mode?: 'sensor_priority' | 'schedule_priority' | 'either' | 'sensor_only'
  }
  shoulder?: ShoulderYaml
  summer?: SummerYaml
  solar?: SolarYaml
  battery?: BatteryYaml
  grid?: GridYaml
  inverter?: InverterYaml
  cascade?: Record<string, unknown>
  historian?: HistorianYaml
  hw_plan?: HwPlanType
  hw_schedule?: HwScheduleYaml
  hw_tank?: HwTankYaml
  hw_precharge?: HwPrechargeYaml
  telemetry?: TelemetryYaml
  disclaimer_accepted?: boolean
  /** INSTRUCTION-572B — open-window detection for a room with no contact. */
  window_detection?: WindowDetectionYaml

  /** INSTRUCTION-327 — IANA zone for comfort + occupancy schedule evaluation
   *  on installs without an HA Supervisor (e.g. plain Docker). Blank/absent =
   *  automatic (Supervisor → TZ env → UTC). Validated authoritatively at
   *  backend config load; written via PATCH /api/config/root. */
  schedule_timezone?: string

  // INSTRUCTION-368 — building-class metadata (D2 era / D5 fabric). Optional
  // top-level scalars captured by the wizard building step; emitted in the
  // parameter-packet building block for archetype derivation. Absent = unset.
  construction_year?: number
  fabric_class?: FabricClass

  // INSTRUCTION-324 — wizard config-truth gate.
  property?: PropertyYaml
  /** Audit trail stamped server-side at deploy: instance-qualified rule id
   *  (e.g. "emitter_kw_defaulted:lounge") → ISO timestamp. */
  wizard_acknowledgements?: Record<string, string>

  // Internal value overrides (36C — HA helper decoupling)
  flow_min_internal?: number
  flow_max_internal?: number
  pid_target_internal?: number
  // INSTRUCTION-544A operator keys (T9(e)) — the three setpoints besides
  // comfort that the setpoint routes write, resolvable from the processed
  // config once 544A has landed. Absent on a pre-544A backend.
  antifrost_oat_threshold_internal?: number
  hp_min_output_kw_internal?: number
  overtemp_protection_internal?: number
  publish_mqtt_shadow?: boolean

  // Vendor write-budget knobs (216A/B). Integers in [3, 6]; default 6.
  flow_writes_per_hour?: number
  mode_writes_per_hour?: number

  /** INSTRUCTION-351A — derived, read-only runtime flag served on the PROCESSED
   *  GET /api/config (NOT /api/config/raw, NOT a persisted YAML key). True iff
   *  the Octopus direct API can read live WATER-zone DHW activity
   *  (dhw_activity_available()). Gates the Hot Water → Schedule Source "Octopus"
   *  radio. Never written back on PATCH. */
  octopus_dhw_signal_available?: boolean
}

/** Entity candidate returned by the wizard scan endpoint. */
export interface EntityCandidate {
  entity_id: string
  friendly_name: string
  score: number
  /** Operator-facing confidence label derived from `score` in the backend.
   * high    — near-perfect match (score >= 25), auto-highlighted in the UI.
   * medium  — likely match (score 15-24).
   * low     — possible match (score < 15), present but not suggested. */
  confidence: 'high' | 'medium' | 'low'
  state: string
  device_class: string
  unit: string
}

/** Response from POST /api/wizard/scan-entities */
export interface ScanEntitiesResponse {
  candidates: Record<string, EntityCandidate[]>
  total_entities: number
}

/** Response from POST /api/wizard/scan-entities/{room} */
export interface ScanRoomResponse {
  room: string
  candidates: Record<string, EntityCandidate[]>
}

/** INSTRUCTION-324 — structured warning envelope from /api/wizard/validate.
 *  rule_id is non-null for acknowledged-class warnings (instance-qualified,
 *  e.g. "emitter_kw_defaulted:lounge"); deploy 409s while any fired rule_id
 *  is unacknowledged. rule_id null = legacy informational warning, never
 *  deploy-blocking. */
export interface WizardWarning {
  rule_id: string | null
  message: string
}

/** Response from POST /api/wizard/validate */
export interface ValidationResponse {
  valid: boolean
  errors: string[]
  warnings: WizardWarning[]
}

/** Response from POST /api/wizard/deploy */
export interface DeployResponse {
  deployed: boolean
  yaml_path: string
  message: string
  warnings: WizardWarning[]
}

/** INSTRUCTION-414 (D7) — the network-failure outcome. Before 414 `_post`'s
 *  catch returned `null` and BOTH deploy affordances swallowed it silently; now
 *  a request that never completes joins the typed outcome union and renders as
 *  an amber banner (the config may be fine and the deploy may even have landed —
 *  the copy says so). */
export interface DeployNetworkError {
  kind: 'network'
  detail: string
}

export function isDeployNetworkError(
  v: DeployOutcome | null
): v is DeployNetworkError {
  return !!v && (v as DeployNetworkError).kind === 'network'
}

/** 409 destructive-deploy refusal — wizard config would remove top-level
 *  sections from the on-disk YAML. Surface a Force Deploy affordance.
 *  See INSTRUCTION-137 Task 3. */
export interface DestructiveDeployError {
  kind: 'destructive'
  removed_sections: string[]
  existing_sections: string[]
  incoming_sections: string[]
}

export function isDestructiveDeployError(
  v: DeployOutcome | null
): v is DestructiveDeployError {
  return !!v && (v as DestructiveDeployError).kind === 'destructive'
}

/** 409 acknowledgement refusal (INSTRUCTION-324) — fired acknowledged-class
 *  warnings missing from acknowledged_rule_ids. Lists the outstanding
 *  instance-qualified rule ids. */
export interface AckOutstandingError {
  kind: 'ack_outstanding'
  outstanding: string[]
}

export function isAckOutstandingError(
  v: DeployOutcome | null
): v is AckOutstandingError {
  return !!v && (v as AckOutstandingError).kind === 'ack_outstanding'
}

/** INSTRUCTION-412 (R5) — a non-409 deploy error (e.g. the 422 the heat_sources
 *  boundary guard raises, or validate_config's 422). Before 412 the wizard cast
 *  every non-409 body to DeployResponse uninspected, so a failed deploy's detail
 *  was silently swallowed. `detail` carries the backend prose verbatim so
 *  StepReview can render it — the wizard-surface counterpart of the panel's
 *  241C saveError banner. */
export interface DeployValidationError {
  kind: 'validation'
  status: number
  detail: string
}

export function isDeployValidationError(
  v: DeployOutcome | null
): v is DeployValidationError {
  return !!v && (v as DeployValidationError).kind === 'validation'
}

/** INSTRUCTION-414 (D3/T1) — the closed, `null`-free deploy-outcome union.
 *  Single-homed here (formerly declared locally in StepReview). `null` lives
 *  only in `WizardState.deployOutcome`, meaning "no attempt outstanding"; every
 *  actual outcome is one of these five members and every member has a rendered
 *  branch in StepReview, enforced at compile time by the `assertNever` floor. */
export type DeployOutcome =
  | DeployResponse
  | DestructiveDeployError
  | AckOutstandingError
  | DeployValidationError
  | DeployNetworkError

/** Success-shape guard (INSTRUCTION-414 M2). The wire shapes carry no shared
 *  discriminant — DeployResponse is keyed by `deployed`, the errors by `kind` —
 *  so a literal switch cannot type-check the union; this guard is the first link
 *  in the guard-chain that narrows to the `assertNever` floor. */
export function isDeployResponse(v: DeployOutcome | null): v is DeployResponse {
  return !!v && typeof (v as DeployResponse).deployed === 'boolean'
}

/** Compile-time totality floor (INSTRUCTION-414 M2). Reaching it means the
 *  guard-chain narrowed the outcome to `never`; a future sixth variant added
 *  without a render branch fails type-check HERE rather than falling silently
 *  into whichever guard its shape happens to satisfy. */
export function assertNever(x: never): never {
  throw new Error(`Unhandled deploy outcome variant: ${JSON.stringify(x)}`)
}

/** Response from POST /api/wizard/test-octopus (INSTRUCTION-90E direction filter). */
export interface OctopusTestResponse {
  success: boolean
  message: string
  /** Primary import tariff — null when the account has no import meter point. */
  tariff_code?: string | null
  /** Extra import tariffs beyond the primary (Economy 7 day/night, dual-MPAN).
   *  Empty array when the account has a single import meter point. */
  additional_import_tariffs?: string[]
  /** Outgoing / export tariff code, informational. null when none. */
  export_tariff?: string | null
  account_number?: string
  /** INSTRUCTION-150C: gas tariff code discovered alongside electricity
   *  on the same Octopus account. null when no gas meter is registered. */
  gas_tariff_code?: string | null
}

/** Response from POST /api/wizard/persist-octopus-tariff-codes
 *  (INSTRUCTION-174). Auto-persists tariff codes discovered by
 *  POST /test-octopus directly to YAML. */
export interface PersistOctopusTariffCodesResponse {
  persisted: { electricity: boolean; gas: boolean }
  restart_required: boolean
  message: string
}

/** Response from POST /api/wizard/test-edf-region (INSTRUCTION-150D Task 5
 *  — backend route owned by 150D; 150E is the frontend consumer). */
export interface TestEdfRegionResponse {
  success: boolean
  message: string
}

/** Response from POST /api/config/test-influxdb */
export interface InfluxTestResponse {
  success: boolean
  message: string
}

/** Response from POST /api/wizard/test-mqtt */
export interface MqttTestResponse {
  success: boolean
  message: string
  broker_version?: string
}

/** Envelope-level metadata returned by POST /api/wizard/scan-mqtt-topics (INSTRUCTION-93B). */
export interface MqttScanMeta {
  started_at: number
  duration_s: number
  window_seconds: number
  total_topics: number
  partial_topics: number
}

/** Topic discovered by POST /api/wizard/scan-mqtt-topics */
export interface MqttTopicCandidate {
  topic: string
  payload: string
  is_numeric: boolean
  suggested_field?: string | null
  suggested_room?: string | null
  // INSTRUCTION-93B — optional so legacy backends still type-check:
  payloads_seen?: number
  aggregated_payload?: string | null
  retained?: boolean
  scan_completeness?: 'retained' | 'heartbeat' | 'partial'
  suggested_fields_per_key?: Record<string, string> | null
}

/** Response from POST /api/wizard/scan-mqtt-topics */
export interface MqttScanResponse {
  topics: MqttTopicCandidate[]
  scan_meta?: MqttScanMeta // INSTRUCTION-93B — optional for legacy-shape compatibility
}

/** FACING options */
export const FACING_OPTIONS = [
  'N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW', 'interior',
] as const

export type Facing = (typeof FACING_OPTIONS)[number]

/** Entity IDs for external setpoint overrides. Empty string = use internal value. */
export interface ExternalSetpoints {
  comfort_temp: string
  flow_min_temp: string
  flow_max_temp: string
  antifrost_oat_threshold: string
  shoulder_threshold: string
  overtemp_protection: string
  // INSTRUCTION-649C — the heat-pump warm-up time entity (backend 649B).
  // Optional: a backend before 649B does not return it.
  hp_warmup_minutes?: string
}

/**
 * Valid ranges for setpoints that this component manages.
 * Used for amber out-of-range warnings on resolved entity values.
 * Enforcement is NOT done here — this is display-only.
 */
export const SETPOINT_RANGES: Record<string, { min: number; max: number; unit: string; label: string; placeholder: string }> = {
  comfort_temp:            { min: 15,  max: 25,  unit: '°C', label: 'Comfort Temperature',              placeholder: 'input_number.comfort_temp' },
  flow_min_temp:           { min: 20,  max: 45,  unit: '°C', label: 'Flow Minimum Temperature Entity',  placeholder: 'input_number.flow_min_temp' },
  flow_max_temp:           { min: 30,  max: 60,  unit: '°C', label: 'Flow Maximum Temperature Entity',  placeholder: 'input_number.flow_max_temp' },
  antifrost_oat_threshold: { min: 0,   max: 15,  unit: '°C', label: 'Winter Hold (Shoulder Mode Disable)',          placeholder: 'input_number.antifrost_oat_threshold' },
  shoulder_threshold:      { min: 0.5, max: 10,  unit: 'kW', label: 'Shoulder Shutdown Threshold',      placeholder: 'input_number.shoulder_threshold' },
  overtemp_protection:     { min: 18,  max: 30,  unit: '°C', label: 'Overtemp Protection',              placeholder: 'input_number.overtemp_protection' },
  hp_warmup_minutes:       { min: 0,   max: 60,  unit: 'min', label: 'Heat-Pump Warm-Up Time',          placeholder: 'input_number.qsh_hp_warmup' },
} as const
