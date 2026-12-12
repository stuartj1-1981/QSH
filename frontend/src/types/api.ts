export interface RoomState {
  temp: number | null
  target: number | null
  valve: number
  occupancy: string
  occupancy_source?: string
  temperature_source?: string  // 'independent' | 'trv' | 'trv_stale' | 'unavailable' | 'none_configured' | 'unknown'
  // INSTRUCTION-569F — the window state QSH acts on for the room (569E):
  // 'contact', 'inferred', or null when no window is treated as open.
  window_source?: 'contact' | 'inferred' | null
  // INSTRUCTION-569F — true when the room's window contact cannot be read (569E).
  window_sensor_fault?: boolean
  status: string
  facing: number | string
  area_m2: number
  ceiling_m: number
  // INSTRUCTION-526A — optional operator-set label. null when the room
  // declares none; the room's configured name remains its identity.
  display_name?: string | null
  // Aux output (INSTRUCTION-131C V6 — tri-state per V4/C5)
  aux_state?: boolean | null         // null = not configured
  aux_dispatched?: boolean | null    // null = not configured OR shadow OR no live attempt yet
                                     // true  = last live attempt succeeded
                                     // false = last live attempt failed (alarm)
  aux_rated_kw?: number              // 0 or absent = no thermal contribution asserted (e.g. MVHR)
  aux_min_on_s?: number | null
  aux_min_off_s?: number | null
  aux_max_cycles_per_hour?: number | null
  // INSTRUCTION-224E — per-emitter valve positions flattened onto the room
  // view-model at the page-level call site (Rooms.tsx) from the top-level
  // CycleMessage.valve_positions_per_emitter[name] field. Undefined or
  // empty for single-emitter rooms.
  valve_positions_per_emitter?: Record<string, number>
}

export interface HpState {
  power_kw: number
  // INSTRUCTION-120B: null when HP is off or performance is in sensor-loss
  // fallback. Render sites must treat null as '—'. Matches the backend
  // `_resolve_snapshot_hp_cop` gate — never a positive fallback baseline.
  cop: number | null
  flow_temp: number
  return_temp: number
  delta_t: number
  flow_rate: number
}

// INSTRUCTION-117E Task 3a: flat HeatSourceState with closed Literal `type`
// enum. `performance.source` carries provenance ("live" = measured ratio
// this cycle or within the 5-cycle HP hold window; "config" = fallback to
// caps.performance_baseline). Rendering label ("COP" vs "η") is derived at
// the UI layer from `type` alone — 1:1 derivable, so a `performance.kind`
// discriminator is information redundancy per parent 117 V5.
export interface HeatSourceState {
  type: 'heat_pump' | 'gshp' | 'gas_boiler' | 'lpg_boiler' | 'oil_boiler'
  input_power_kw: number
  thermal_output_kw: number | null
  thermal_output_source: 'measured' | 'computed' | 'unknown'
  // INSTRUCTION-246 Task 8 Step 8a — provenance for input_power_kw.
  // Optional on the frontend (forward-compat against old servers that have
  // not yet shipped V3); the backend pydantic model declares it REQUIRED so
  // a backend bug emitting a value outside this Literal set fails at
  // serialisation. The asymmetry (backend strict + frontend forgiving) is
  // intentional and matches the existing performance.source shape.
  input_power_source?: 'live' | 'legacy' | 'nameplate' | 'unknown'
  performance: { value: number; source: 'live' | 'config' }
  flow_temp: number
  return_temp: number
  delta_t: number
  flow_rate: number
  // INSTRUCTION-646B — the active source's resolved off-power threshold (kW),
  // or null before the first cycle. Optional for servers that predate 646A.
  off_power_threshold_kw?: number | null
}

export interface EnergyState {
  current_rate: number
  export_rate?: number
  cost_today_pence: number
  energy_today_kwh: number
  predicted_saving?: number
  // INSTRUCTION-191B/D: mode-resolved SCOP today-rolling values from
  // CostController.get_daily_summary(). Null when bucket has no input.
  daily_cop_combined: number | null
  daily_cop_ch: number | null
  daily_cop_hw: number | null
  energy_today_kwh_ch: number
  energy_today_kwh_hw: number
  thermal_kwh_today_ch: number
  thermal_kwh_today_hw: number
}

// INSTRUCTION-191C/D: SCOP windowed-aggregation response.
export type ScopWindow = 'today' | '7d' | '30d' | '90d' | 'season'
export type ScopMode = 'combined' | 'ch' | 'hw'

export interface ScopResponse {
  available: boolean
  message?: string
  window: ScopWindow
  mode: ScopMode
  window_start?: string
  window_end?: string
  scop?: number | null
  thermal_kwh?: number
  electrical_kwh?: number
}

// INSTRUCTION-150E: Tariff Provider Abstraction (frontend types).
// V2 E-H1: tariff_providers_status is a Partial<Record<Fuel, ProviderStatus>> —
// the backend populates only fuels in the install. Component code uses
// optional chaining; the type system distinguishes "fuel present in install
// but provider failed" from "fuel not present in install at all".
export type Fuel = 'electricity' | 'gas' | 'lpg' | 'oil'

export type ProviderKind =
  | 'octopus_electricity'
  | 'octopus_gas'
  | 'edf_freephase'
  | 'fixed'
  | 'fallback'
  | 'ha_entity'  // 158C: mirrors backend qsh/tariff/__init__.py
  | 'time_of_use'  // 577A: accepted before the backend lists it

export interface ProviderStatus {
  fuel: Fuel
  provider_kind: ProviderKind
  last_refresh_at: number | null
  stale: boolean
  last_price: number
  source_url: string | null
  last_error: string | null
  // V5 C-2: human-readable label authored by the backend ("Octopus Agile",
  // "EDF FreePhase Green Band", "Fixed £0.0712/kWh"). The frontend renders
  // it directly — never combines provider_kind + tariff_code itself.
  tariff_label: string | null
}

export interface EngineeringState {
  det_flow: number
  rl_flow: number | null
  rl_blend: number
  rl_reward: number
  rl_loss?: number
  shoulder_monitoring: boolean
  summer_monitoring: boolean
  cooling_active?: boolean  // INSTRUCTION-364 — drives the Home cooling banner
  antifrost_override_active?: boolean
  winter_equilibrium?: boolean
  antifrost_threshold?: number
  cascade_active?: boolean
  frost_cap_active?: boolean
  // INSTRUCTION-372C — the ENFORCED flow envelope (arbiter's effective_min /
  // flow_max), the read-only authority for the Home flow-limit display.
  flow_floor_c?: number | null
  flow_ceiling_c?: number | null
  signal_quality?: Record<string, string>
}

export interface SourceState {
  name: string
  type: string
  status: 'active' | 'standby' | 'offline'
  efficiency: number
  fuel_cost_per_kwh: number
  cost_per_kwh_thermal: number
  carbon_per_kwh_thermal: number
  score: number
  signal_quality: string
  // INSTRUCTION-385B — backend (385A) flags a STORED efficiency that is
  // implausible for its source type (warn-only, never overwritten). Additive
  // optional; undefined is treated as no-warning by consumers.
  efficiency_warning?: boolean
  // INSTRUCTION-391 — per-source pricing basis. export_priced: an HP whose
  // effective (solar-aware) price is below the actual tariff. parasitic_per_kwh:
  // the boiler's circulator adder in £/kWh-heat (0 for HP / unwired). Additive
  // optional; undefined (older payloads) renders nothing extra.
  export_priced?: boolean
  parasitic_per_kwh?: number
}

// 228B Task 1: Literal-constrained reason vocabulary mirroring the
// backend SourceSelectionReason at qsh/pipeline/controllers/source_selection.py.
// Adding a new branch in the backend requires extending this Literal AND
// the chip-text map in StatusBanner.tsx.
export type SourceSelectionReasonKind =
  | 'cost'
  | 'carbon'
  | 'manual_lock'
  | 'failover'
  | 'dwell_hold'
  | 'deadband_hold'
  | 'daily_cap_hold'
  | 'single_source'
  | 'warmup_hold'

// 228B Task 1: per-cycle blocked-switch entry. `failover` is NOT a
// member here per parent Decision 4 — failover displaces, it does not
// block. The displaced source's name flows through
// SourceSelectionPayload.detail.
export interface BlockedSwitch {
  to: string                                  // candidate source name
  reason: 'dwell' | 'deadband' | 'daily_cap' | 'warmup'
}

// 228B Task 1: narrow runtime payload surfaced on /ws/live and
// /api/status under `source_selection`. Strict subset of
// SourceSelectionState; consumed by StatusBanner for the badge.
export interface SourceSelectionPayload {
  active_source: string
  reason: SourceSelectionReasonKind
  detail: string                  // free-form, displayed in tooltip
  blocked_switches: BlockedSwitch[]
  failover_active: boolean
}

// SourceSelectionState extends SourceSelectionPayload so existing
// consumers (SourceSelector, useSourceSelection) keep working while
// new consumers can read the narrow SourceSelectionPayload shape.
// `last_switch_reason` is the back-compat alias for `reason` retained
// during the frontend rollout (228A backend writes both keys).
export interface SourceSelectionState extends SourceSelectionPayload {
  mode: string
  preference: number
  sources: SourceState[]
  switch_count_today: number
  max_switches_per_day: number
  last_switch_reason: string
  // INSTRUCTION-391 — effective (solar-aware) vs actual electricity price for the
  // "effective vs actual" contrast on the Heat Source card. Additive optional;
  // backend always populates them, undefined keeps older payloads compiling.
  effective_electricity_price?: number
  tariff_electricity?: number
}

export interface DriverStatus {
  status: 'pending' | 'connected' | 'error'
  error: string | null
}

// INSTRUCTION-186: read-only diagnostic surface for the active control
// routing path. Mirrors qsh/config.py:1879-1897 resolution + the "pending"
// sentinel from line 1686 + the "unknown" defensive default in
// qsh/api/routes/status.py. Used only for display; not a wire-format
// constraint on any input path.
export type ControlMethod =
  | 'octopus_api'
  | 'ha_service'
  | 'mqtt'
  | 'entity'
  | 'trvs_only'
  | 'monitor_only'
  | 'pending'
  | 'unknown'

export interface HealthResponse {
  status: 'ok' | 'degraded' | 'error'
  pipeline_age_seconds: number
  cycle_number: number
  api_version: string
  addon_version: string
  // INSTRUCTION-252 backend fields, typed under INSTRUCTION-327 for the
  // Schedule page caption. local_timezone is the resolved IANA name; source
  // names which step of the precedence chain won. Optional so the caption
  // degrades gracefully against older backends / partial mocks.
  local_timezone?: string
  local_timezone_source?: 'supervisor' | 'config' | 'env' | 'default'
  driver: { status: string; [key: string]: unknown }
}

/**
 * What the time-to-comfort figure means (INSTRUCTION-582). The backend sets
 * it in classify_recovery_state. `recovery_time_hours` is a time only when the
 * state is `recovering`.
 */
export type RecoveryState =
  | 'no_demand'
  | 'below_minimum'
  | 'insufficient_capacity'
  | 'recovering'
  | 'at_comfort'
  | 'waiting'
  | 'hot_water'
  | 'no_heat'

export interface StatusResponse {
  timestamp: number
  cycle_number: number
  operating_state: string
  control_enabled: boolean
  comfort_temp: number
  comfort_schedule_active?: boolean
  comfort_temp_active?: number
  // INSTRUCTION-257 — mean of post-override per-room targets and count of
  // rooms diverging from comfort_temp_active by >= COMFORT_DIVERGENCE_THRESHOLD_C
  // (0.3°C, single-sourced backend-side). Optional during the rollout window;
  // pre-257 snapshots will not carry these fields, so the Home page tolerates
  // their absence by treating the count as 0 (no divergence sub-line shown).
  comfort_temp_effective?: number
  rooms_overridden_count?: number
  // INSTRUCTION-267 — True when the pipeline's fallback at sensor_controller.py:174 fired this cycle (no inputs.target_temp from driver). Drives the "no comfort temperature set" sub-line branch.
  target_temp_fallback_active?: boolean
  // INSTRUCTION-268 — True when the most recent MQTT comfort-temp writeback did not match the next-cycle readback within WRITEBACK_DEADLINE_S (60s) AND a broker-sourced readback never matched. Drives the ComfortControl "writeback unverified" pill. Source=internal matches (INSTRUCTION-105 disk fallback) emit an OCCURRED event but do not set this field.
  comfort_temp_writeback_unverified?: boolean
  optimal_flow: number
  applied_flow: number
  optimal_mode: string
  applied_mode: string
  readback_mismatch_count?: number
  readback_mismatch_threshold?: number
  last_readback_mismatch_alarm_time?: number
  total_demand: number
  outdoor_temp: number
  recovery_time_hours: number
  recovery_state?: RecoveryState
  ttc_unreachable_rooms?: string[]
  capacity_pct: number
  hp_capacity_kw: number
  min_load_pct: number
  heat_source: HeatSourceState
  // INSTRUCTION-438 D8 (36C Task 4) — resolved-control provenance; [] when
  // the driver offers no resolution (HA, mock). Optional for rollout
  // tolerance against pre-438 backends.
  control_sources?: ControlSource[]
  // INSTRUCTION-117E Task 3b: legacy shim; populated only when
  // a heat-pump-class source (`heat_pump` or `gshp`).
  hp: HpState | null
  rooms_total: number
  rooms_below_target: number
  comfort_pct: number
  energy: EnergyState
  away: { active: boolean; days: number }
  engineering: EngineeringState
  source_selection?: SourceSelectionState
  migration_pending?: boolean
  driver?: DriverStatus
  // INSTRUCTION-135: true when qsh.config.CONFIG_IS_TEMPLATE is set
  // (placeholder qsh.yaml — wizard incomplete). Optional during the rollout
  // window only; once 134 + 135 ship through one release cycle this should
  // be flipped to required (V1 Finding 7 follow-up).
  setup_mode?: boolean
  // INSTRUCTION-150E: tariff provider abstraction (mirror of CycleMessage
  // fields for REST consumers). Optional during phase 7 rollout.
  tariff_providers_status?: Partial<Record<Fuel, ProviderStatus>>
  available_provider_kinds?: ProviderKind[]
  // INSTRUCTION-186: active control routing path — display-only.
  control_method?: ControlMethod
  // INSTRUCTION-208B V5 — DFAN forecast extension. Optional because
  // mid-rollout pre-208A backends may emit pre-extension payloads; frontend
  // null-coalesces gracefully.
  forecast_state_snapshot?: ForecastStateSnapshot
  passive_recovery?: Record<string, PassiveRecoveryState>
  forecast_predicted_decisions?: Record<string, Record<string, PredictionRecord>>
  twin_calibration_drift?: Record<string, boolean>
  active_alarms?: AlarmEvent[]
  // INSTRUCTION-255: most recent permanent telemetry-push failure for the
  // Settings → Data Sharing diagnostic block. `null` when no failure has
  // been recorded (or has been cleared by a subsequent successful push).
  telemetry_last_permanent_failure?: {
    timestamp: number
    status_code: number
    detail: string
    date: string | null
  } | null
}

export interface RoomsResponse {
  timestamp: number
  rooms: Record<string, RoomState>
}

export interface BoostRoom {
  target: number
  remaining_s: number
  original_target: number
}

export interface CycleMessage {
  type: 'cycle' | 'keepalive'
  timestamp?: number
  cycle_number?: number
  status?: {
    operating_state: string
    control_enabled: boolean
    comfort_temp: number
    comfort_schedule_active?: boolean
    comfort_temp_active?: number
    comfort_temp_effective?: number
    rooms_overridden_count?: number
    target_temp_fallback_active?: boolean
    comfort_temp_writeback_unverified?: boolean
    optimal_flow: number
    applied_flow: number
    optimal_mode: string
    applied_mode: string
    readback_mismatch_count?: number
    readback_mismatch_threshold?: number
    last_readback_mismatch_alarm_time?: number
    total_demand: number
    outdoor_temp: number
    recovery_time_hours: number
    recovery_state?: RecoveryState
    ttc_unreachable_rooms?: string[]
    per_room_ttc?: Record<string, number>
    capacity_pct: number
    hp_capacity_kw: number
    min_load_pct: number
    heat_source: HeatSourceState
    comfort_pct: number
  }
  // INSTRUCTION-117E Task 3b: legacy shim; null on non-HP installs.
  hp?: HpState | null
  rooms?: Record<string, RoomState>
  energy?: {
    current_rate: number
    cost_today_pence: number
    cost_yesterday_pence: number
    energy_today_kwh: number
    predicted_saving: number
    predicted_energy_saving: number
    export_rate: number
  }
  engineering?: {
    det_flow: number
    rl_flow: number | null
    rl_blend: number
    rl_reward: number
    rl_loss: number
    shoulder_monitoring: boolean
    summer_monitoring: boolean
    cooling_active?: boolean  // INSTRUCTION-364
    antifrost_override_active?: boolean
    winter_equilibrium?: boolean
    antifrost_threshold?: number
    cascade_active: boolean
    frost_cap_active: boolean
    // INSTRUCTION-372C — the ENFORCED flow envelope (arbiter's effective_min /
    // flow_max), the read-only authority for the Home flow-limit display.
    flow_floor_c?: number | null
    flow_ceiling_c?: number | null
    signal_quality: Record<string, string>
  }
  boost?: {
    active: boolean
    rooms: Record<string, BoostRoom>
  }
  source_selection?: SourceSelectionState
  // INSTRUCTION-150E V2 E-H1: Partial map. Backend populates only fuels in
  // the install. Use optional-chaining or hasOwn() guards; do NOT assume
  // every fuel has a status entry.
  tariff_providers_status?: Partial<Record<Fuel, ProviderStatus>>
  // V5 E-M1: backend capability flag — which provider kinds is this build
  // of QSH able to construct? Frontend gates radio options on this, NOT
  // on whether a given provider is currently configured.
  available_provider_kinds?: ProviderKind[]
  // INSTRUCTION-208B V5 — DFAN forecast extension. Optional because
  // mid-rollout pre-208A backends may emit pre-extension payloads; frontend
  // null-coalesces gracefully.
  forecast_state_snapshot?: ForecastStateSnapshot
  passive_recovery?: Record<string, PassiveRecoveryState>
  forecast_predicted_decisions?: Record<string, Record<string, PredictionRecord>>
  twin_calibration_drift?: Record<string, boolean>
  active_alarms?: AlarmEvent[]
  // INSTRUCTION-224D — per-emitter valve readings. Outer key: room.
  // Inner key: emitter stem. Empty dict for rooms without declared
  // per-emitter actuators. 224E renders this on RoomDetail's per-emitter
  // section. Optional because pre-224D backends do not emit the field;
  // frontend null-coalesces gracefully.
  valve_positions_per_emitter?: Record<string, Record<string, number>>
  // INSTRUCTION-225D — operator MANUAL/AUTO override map for direct TRVs.
  // Outer key: room. Inner: per-room ManualEntry minus the redundant `room`
  // field. Optional because backends predating the 225 family do not emit
  // the key; consumers (RoomCard badge, RoomDetail strip, Valves page)
  // must null-coalesce.
  manual_state?: Record<string, Omit<ManualEntry, 'room'>>
}

// INSTRUCTION-225D — operator MANUAL/AUTO override for direct-TRV positions.
export type ManualMode = 'AUTO' | 'MANUAL'

export interface ManualEntry {
  room: string
  mode: ManualMode
  position_pct: number | null
  set_by: string
  set_at: number
  // hardware_type kept as plain string for forward-compat (new direct-control
  // hardware types added without lock-step type updates).
  hardware_type: string
}

/** INSTRUCTION-420 — per-room sensor reporting step/cadence classification.
 *  `class` values: "ok" | "coarse" | "blocked" | "insufficient" (match on
 *  the API value, not the display label). Advisory only — never gates
 *  deploy or control. */
export interface SensorCadence {
  class: string
  median_step_c: number | null
  median_interval_s: number | null
  admissible_fraction: number | null
  event_count: number
  window_span_s: number | null
}

export interface SysidRoom {
  u_kw_per_c: number
  c_kwh_per_c: number
  u_observations: number
  c_observations: number
  c_source: string
  pc_fits: number
  solar_gain: number
  confidence: string
  /** INSTRUCTION-172 — per-room absolute target override (°C) when set in YAML.
   *  Null/undefined when the room follows global comfort. Surfaced for the
   *  RoomDetail "(fixed)" target annotation and any diagnostic readouts. */
  fixed_setpoint?: number | null
  /** INSTRUCTION-420 — optional because backends pre-dating 420 omit it. */
  sensor_cadence?: SensorCadence | null
  /** INSTRUCTION-614 — the design U of the room (its prior, kW/°C) and the
   *  ratio of the effective U to it. Null when sysid holds no valid prior;
   *  optional because backends pre-dating 614 omit them. */
  u_prior_kw_per_c?: number | null
  u_vs_design?: number | null
}

/** INSTRUCTION-614 — the whole-house heat loss coefficient from
 *  `/api/sysid`. The learned value is the sum of the effective U of the
 *  rooms; the design value is peak_loss ÷ (overtemp_protection − peak_ext)
 *  from the config now. The ratio and the loss at design are null unless
 *  every room has a learned U. */
export interface InstallationHeatLoss {
  u_learned_kw_per_c: number | null
  u_design_kw_per_c: number | null
  ratio: number | null
  design_loss_kw: number | null
  design_delta_c: number | null
  learned_loss_at_design_kw: number | null
  rooms_total: number
  rooms_learned: number
  rooms_above_cap: number
  cap_mult: number
}

/** INSTRUCTION-415 — detailed per-room SysID state from `/api/sysid/{room}`.
 *  `gate_stats` carries the process-scope counters plus the per-room U
 *  ledger under `room_`-prefixed keys. INSTRUCTION-573B — the ledger is the
 *  INSTRUCTION-419 event ledger (room_u_event_candidates,
 *  room_u_event_qualified, room_u_event_rejected_window,
 *  room_u_event_rejected_sign, room_u_event_rejected_rate,
 *  room_u_event_rejected_no_c, room_u_event_rejected_floor,
 *  room_u_event_rejected_cap), counted since
 *  the last start. The seven classes sum to room_u_event_candidates. */
export interface SysidRoomDetail extends SysidRoom {
  room: string
  gate_stats: Record<string, number>
}

/** INSTRUCTION-422 — response of POST /api/sysid/{room}/reset: the
 *  discarded state (`was`) and freshly-derived priors (`now`).
 *  `persisted` is false when the estimator's config/state-mismatch guard
 *  is suppressing saves — the in-memory reset stands but will not survive
 *  a restart (optional: absent on pre-fix backends, treat as true). */
export interface SysidResetResult {
  room: string
  was: {
    u_observations: number
    c_observations: number
    solar_observations: number
    pc_fits: number
    u: number
    c: number
  }
  now: {
    u_prior: number
    c_prior: number
  }
  persisted?: boolean
}

// INSTRUCTION-227C Task 8 — observed solar production envelope from
// `/api/sysid`. Four-state contract from 227B (sole source of truth):
//   1. sysid is None              → top-level `installation_solar_capacity_kw` is null
//   2. sysid present, obs == 0    → value: null, observations: 0, mature: false
//   3. sysid present, immature    → value: <max>, observations: N, mature: false
//   4. sysid present, mature      → value: <max>, observations: N, mature: true
// Consumers MUST handle the top-level-null state.
export interface InstallationSolarCapacity {
  value: number | null
  observations: number
  mature: boolean
  last_updated_ts: number | null
}

export interface SysidResponse {
  rooms: Record<string, SysidRoom>
  // Optional because backends pre-dating 227B do not emit the key.
  installation_solar_capacity_kw?: InstallationSolarCapacity | null
  // INSTRUCTION-614 — optional because backends pre-dating 614 omit it.
  installation_heat_loss?: InstallationHeatLoss | null
}

// INSTRUCTION-620B — the heat source efficiency envelope from
// `GET /api/envelope` (INSTRUCTION-620A, `EfficiencyEnvelope.report()`).
// The backend decides every maturity; the frontend reads the `mature`
// fields and calculates only the count of mature S1 bins, the outdoor band
// shown first, the sort and the axis ticks.

/** `metered`: heat from a heat-output entity ÷ the input power.
 *  `reported`: the conditioned live COP. `none`: no heat measure; the
 *  learner refuses every cycle. */
export type EnvelopeInstallClass = 'metered' | 'reported' | 'none'

/** One published S1 bin: the fraction of Carnot against the input
 *  fraction `x` (the lower edge of the bin) of the reference input. */
export interface EnvelopeS1Bin {
  x: number
  input_kw: number
  fraction_of_carnot: number
  n: number
  mature: boolean
}

/** One S2 bin: COP in a flow band × outdoor band, keyed by the lower
 *  edges of the bands. */
export interface EnvelopeS2Bin {
  flow_c: number
  outdoor_c: number
  cop: number
  n: number
  mature: boolean
}

/** The floor. Every value except `mature` is null until S1 is mature. */
export interface EnvelopeFloor {
  mature: boolean
  floor_fraction: number | null
  floor_kw_el: number | null
  floor_penalty: boolean | null
}

/** The ceiling of one outdoor band. `ceiling_flow_c` is null until a
 *  mature flow band above the best one has a COP more than the tolerance
 *  below the best COP. */
export interface EnvelopeCeilingBand {
  outdoor_c: number
  best_flow_c: number
  best_cop: number
  ceiling_flow_c: number | null
  mature: boolean
}

export interface EfficiencyEnvelopeResponse {
  schema_version: number
  install_class: EnvelopeInstallClass
  /** The configured entity ids; an empty string when not configured. */
  power_entity: string
  heat_entity: string
  cop_entity: string
  samples: number
  /** Refused cycles by the name of the first clause that refused them. */
  refused: Record<string, number>
  reference_input_kw: number | null
  s1: EnvelopeS1Bin[]
  s1_mature: boolean
  s2: EnvelopeS2Bin[]
  s2_mature: boolean
  floor: EnvelopeFloor
  ceiling: EnvelopeCeilingBand[]
  /** Epoch seconds of the last admitted sample or of the last reset;
   *  0 when neither has occurred. */
  updated_at: number
}

/** INSTRUCTION-620B — response of `POST /api/envelope/reset`: the surfaces
 *  are discarded; the install class and the power entity are kept. */
export interface EnvelopeResetResult {
  status: 'reset'
  install_class: EnvelopeInstallClass
  power_entity: string
}

// Trend persistence types
export interface TrendPoint {
  t: number
  v: number
}

export interface TrendResponse {
  metric: string
  room: string | null
  points: TrendPoint[]
}

// Historian types
export interface HistorianMeasurement {
  name: string
  fields: string[]
}

export interface HistorianMeasurementsResponse {
  available: boolean
  message?: string
  measurements: HistorianMeasurement[]
}

// INSTRUCTION-541 — a field's type class, as /api/historian/fields reports it.
// `text` and `boolean` columns a numeric aggregator cannot bind are rewritten
// to `last` by the backend, which says so on `coerced_fields`. Not every `text`
// column: a temporal one is badged `text` because a chart cannot draw it, and
// `avg()` binds on it, so it is neither rewritten nor noted (541A D11).
export type HistorianFieldClass = 'numeric' | 'text' | 'boolean'

export interface HistorianQueryPoint {
  t: number
  // Widened at INSTRUCTION-541B. A coerced text field returns a string here
  // and a boolean field a boolean; the previous declaration was wrong before
  // 541A and is reachable in normal use after it.
  [field: string]: number | string | boolean | null
}

export interface HistorianQueryResponse {
  measurement?: string
  fields?: string[]
  tags?: Record<string, string | null>
  points: HistorianQueryPoint[]
  aggregation?: string
  interval?: string
  error?: string
  // Present only when the backend rewrote an aggregation (INSTRUCTION-505B).
  coerced_fields?: Record<string, { requested: string; applied: string }>
}

// INSTRUCTION-565D — the event-record read: raw records, newest first, each
// with its tag values. `t` is the row time (the write instant), not the
// event time, which is a field of the row.
export interface HistorianEventRow {
  t: number
  [key: string]: number | string | boolean | null
}

export interface HistorianEventsResponse {
  measurement?: string
  rows: HistorianEventRow[]
  truncated?: boolean
  error?: string
}

export interface HistorianTagsResponse {
  available: boolean
  tags: Record<string, string[]>
}

export interface HistorianFieldsResponse {
  available: boolean
  fields: string[]
  // Absent on a backend older than INSTRUCTION-541A (D1).
  field_types?: Record<string, HistorianFieldClass>
}

// Control source (external value visibility — 36C Task 4)
export interface ControlSource {
  key: string
  value: number | boolean | string
  source: 'external' | 'internal'
  external_id: string
  external_raw: string
}

// Control response types
export interface ControlResponse {
  comfort_temp: number
  comfort_temp_active: number
  comfort_schedule_active: boolean
  control_enabled: boolean
  antifrost_threshold: number
}

// Balancing types
export interface BalancingRoom {
  normalised_rate: number | null
  imbalance_ratio: number
  consecutive_imbalanced: number
  observations: number
  stability: number | null
  recommendation_pending: boolean
  recommendation_text: string
  recommendations_given: number
  // INSTRUCTION-648A
  balance_rate?: number | null
  rate_spread?: number | null
  flow_basis?: 'measured_return' | 'nominal_delta' | 'rated' | null
  excluded?: 'bypass' | null
  // INSTRUCTION-677B: false when the last analysis did not compare the room
  compared?: boolean
  advice_off?: 'ufh' | null
  // INSTRUCTION-648D
  max_opening_pct?: number | null
  max_opening_source?: 'override' | 'probe' | null
  max_opening_lifted?: boolean
  control_mode: 'direct' | 'indirect' | 'none'
  balance_status: 'automatic' | 'balanced' | 'monitoring'
  notification_disabled: boolean
}

// INSTRUCTION-648B / 648C — the branch flow model and the step probe.
export interface BalancingFlowRoom {
  full_open: number
  design: number | null
  index: number | null
  balance_index: number | null
  mature: boolean
  active_samples: number
  rel_sd: number | null
}

export interface BalancingFlowBasis {
  samples: number
  constant: number
  unit: 'l_min' | 'kw_per_k_n'
  rooms: Record<string, BalancingFlowRoom>
}

export interface BalancingProbeResult {
  time: number
  result: 'done' | 'invalid' | 'aborted'
  reason: string
  return_check: 'pass' | 'fail' | 'not_run' | null
  valve_before: number | null
  baseline_lpm: number | null
  flow_open_lpm: number | null
  flow_closed_lpm: number | null
  drop_lpm: number | null
  full_open_lpm: number | null
}

export interface BalancingProbe {
  state: 'idle' | 'opening' | 'reading_open' | 'closing' | 'reading_closed' | 'returning'
  room: string | null
  full_open_lpm: Record<string, number | null>
  results: Record<string, BalancingProbeResult[]>
}

export interface BalancingFlowModel {
  basis: 'hydraulic' | 'thermal' | 'none'
  probe?: BalancingProbe
  hydraulic: BalancingFlowBasis
  thermal: BalancingFlowBasis
}

export interface BalancingResponse {
  reference_rate: number | null
  rooms: Record<string, BalancingRoom>
  imbalanced_count: number
  total_observations: number
  flow_model?: BalancingFlowModel
  error?: string
}

// Predictive occupancy types (INSTRUCTION-478A/478B). The nine counter keys
// mirror qsh/occupancy/predictive.py::_COUNTER_KEYS exactly — used both per-room
// (PredictiveRoom.counters) and summed fleet-wide (PredictiveResponse.gate_stats).
export interface PredictiveCounters {
  pred_obs_total: number
  pred_obs_skipped_away: number
  pred_obs_skipped_fallback: number
  pred_obs_skipped_partial: number
  pred_slots_mature: number
  pred_windows_licensed: number
  hits: number
  false_preheats: number
  missed_arrivals: number
}

export interface PredictiveWindow {
  start_ts: number
  end_ts: number
  confidence: number
}

export interface PredictiveRoom {
  predictive_enabled: boolean
  sensor_class: 'motion' | 'presence'
  licensed: boolean
  counters: PredictiveCounters
  next_window: PredictiveWindow | null
  active_hold: boolean
}

export interface PredictiveResponse {
  rooms: Record<string, PredictiveRoom>
  gate_stats: PredictiveCounters
  error?: string
}

// INSTRUCTION-371B — per-device battery health (FI-11). The `status` literal
// union is mirrored from INSTRUCTION-371A Task 7's pinned domain (its
// authoritative source: pinned to the latched SENSOR.battery_low state), not
// declared independently here.
export interface DeviceHealth {
  room: string
  soc: number
  status: 'ok' | 'low'
  weeks_remaining: string
}

export interface DeviceHealthResponse {
  devices: Record<string, DeviceHealth>
  low_count: number
}

// INSTRUCTION-288B: quarantine read surface over the swarm publisher's
// latest_quarantine() accessor (QS-INSTRUCTION-007 unit-reader half).
export interface QuarantineStatus {
  quarantined: boolean
  reason: string | null
  contact: string | null
}

// INSTRUCTION-321B: apoptosis detector read surface over the publisher's
// apoptosis_status() + is_self_suspended() (GET /api/swarm/apoptosis).
// `suspended` reflects the swarm-lifecycle FSM; `hormesis` is the soft 2-of-3
// warning; the three trigger flags are diagnostic (engineering view).
export interface ApoptosisStatus {
  known: boolean
  hormesis: boolean
  armed: boolean
  suspended: boolean
  enabled: boolean
  trigger_a: boolean
  trigger_b: boolean
  trigger_c: boolean
  // INSTRUCTION-322B: dormancy + recovery fields for the banner/countdown.
  // `dormant` = supervisory control released (SENESCENT_DORMANT);
  // `pre_shutdown_active` = inside the 24 h countdown (or armed-and-waiting);
  // `recommissioning` = post-dormancy RECOMMISSIONING_SOAK; `swarm_state` is the
  // QS-061 wire value (null for COMPLIANT/OUTDATED). Optional so older payloads
  // (pre-322B) still parse.
  dormant?: boolean
  pre_shutdown_active?: boolean
  pre_shutdown_remaining_hours?: number | null
  recommissioning?: boolean
  swarm_state?: string | null
}

// INSTRUCTION-289B: swarm unit read surface — shapes mirror 289A's four GET
// routes (qsh/api/routes/swarm.py) exactly; every field is the contract.
export interface SwarmStatus {
  enabled: boolean
  unit_id: string | null
  cohort_id: string | null
  subscribe_enabled: boolean
  endpoint: string | null
  queue: Record<string, number>
  pending: number
}

// Provenance dict per received-prior family — permissive but typed (not `any`).
export type SwarmPriorEntry = Record<string, unknown>

export interface SwarmPriors {
  families: Record<string, SwarmPriorEntry>
  family_names: string[]
  last_etag: string | null
  count: number
}

export interface SwarmDivergenceRow {
  room: string
  u_shadow: number | null
  u_live: number | null
  u_delta: number | null
  c_shadow: number | null
  c_live: number | null
  c_delta: number | null
  solar_shadow: number | null
  solar_live: number | null
  solar_delta: number | null
}

export interface SwarmDivergence {
  rooms: SwarmDivergenceRow[]
  counterfactual_summary: string | null
}

export type SwarmGateState = 'UNKNOWN' | 'CLOSED' | 'OPEN'

export interface SwarmGates {
  gates: Record<string, SwarmGateState>
}

// INSTRUCTION-294A/294B: freshness-checked GLOBAL gate + master live-enable.
// Mirrors GET /api/swarm/global (qsh/api/routes/swarm.py). global_gate is the
// FRESH state — a read aged past max_age collapses to UNKNOWN server-side.
export interface SwarmGlobal {
  global_gate: SwarmGateState // OPEN | CLOSED | UNKNOWN (fresh; stale → UNKNOWN)
  live_enabled: boolean // operator intent
  live_active: boolean // intent ∧ fresh-OPEN — actual consumption state
  can_enable: boolean // backend = (fresh global_gate === 'OPEN')
}

// INSTRUCTION-296A/296B: per-channel swarm consumption status. Mirrors
// GET /api/swarm/channels (qsh/api/routes/swarm.py::get_channels). The frontend
// derives the traffic-light tile colour from gate × data × wired × live_active.
export type SwarmChannelData = 'fresh' | 'stale' | 'none'

export interface SwarmChannel {
  gate: SwarmGateState
  family: string | null
  data: SwarmChannelData
  wired: boolean
}

export interface SwarmChannels {
  channels: Record<string, SwarmChannel>
}

// INSTRUCTION-192: pre-write configuration snapshot mechanism.
export interface Snapshot {
  snapshot_id: string
  captured_at: number
  size_bytes: number
  trigger_path: string
}

export interface DiffEntry {
  path: string
  old: unknown
  new: unknown
  is_secret: boolean
  added?: boolean
  removed?: boolean
  type_change?: boolean
}

export interface SnapshotsResponse {
  retention_count: number
  snapshots: Snapshot[]
}

export interface DiffResponse {
  snapshot_id: string
  entries: DiffEntry[]
}

export interface RevertResponse {
  reverted_to: Snapshot
  pre_revert_snapshot: Snapshot
  restart_required: boolean
  message: string
}

// =====================================================================
// INSTRUCTION-208B V5 — DFAN Forecast Extension types.
// Consumed by frontend/src/hooks/use{FeatureFlags,CutoverGates,
// FallbackCounts,Alarms,Reconciliation}.ts and by CycleMessage /
// StatusResponse extensions below.
// =====================================================================

export interface ForecastStateSnapshot {
  oat_rise_next_6h_c: number | null
  solar_kwh_12h: number | null
  forecast_load_kwh_4h: number | null
  forecast_load_kwh_12h: number | null
  forecast_load_kwh_24h: number | null
  forecast_load_per_room_kwh: Record<string, number>
  forecast_solar_per_room_kwh: Record<string, number>
  hourly_temps_first_6: number[]
  hourly_solar_first_6: number[]
  cold_snap_active: boolean
  wind_active: boolean
}

/**
 * V208B V5 — upstream-provenance citation.
 *
 * Schema source: `qsh.forecast_confidence.PassiveRecoveryState` — a frozen
 * dataclass declared in INSTRUCTION-200 V3 Task 3 (predicted_t_indoor,
 * composite_confidence, weather_class, bias_correction_c,
 * prediction_target_ts).
 *
 * Population: `qsh.api.state.SharedState.update()` unpacks the 5 fields
 * into a JSON-serialisable dict per INSTRUCTION-208A V2 Task 2.
 *
 * Live-payload field-presence is established by the 208A V2 pytest gate
 * (exercises `dataclasses.asdict` population), NOT by the curl-based
 * reachability check (which only covers feature-flags / cutover-gates /
 * fallback-counts endpoints). Do not collapse the two chains.
 */
export interface PassiveRecoveryState {
  predicted_t_indoor: number
  composite_confidence: number
  weather_class: [string, string, string] | null
  bias_correction_c: number
  prediction_target_ts: number | null
}

export interface PredictionRecord {
  predicted_value: number
  predicted_metric: string
  prediction_target_ts: number
  decision_basis: Record<string, unknown>
  decision_taken: string
}

export interface AlarmEvent {
  alarm_id: 'A' | 'B'
  timestamp: number
  room: string | null
  payload: Record<string, unknown>
  severity: 'notification'
}

export interface FeatureFlagsResponse {
  master_enable: boolean
  flags: Record<string, Record<string, boolean>>
  rooms: string[]
  deferred_enforcement_note: string
}

export interface CutoverGateResult {
  prediction_error_p95_c: number | null
  prediction_error_p95_threshold_c: number
  prediction_error_gate_pass: boolean
  // INSTRUCTION-664G — null while the act path is held (not measured).
  comfort_excursions_attributable: number | null
  comfort_gate_pass: boolean | null
  comfort_gate_measured: boolean
  c_maturity: number | null
  c_maturity_threshold: number
  c_historical_min_observed: number | null
  c_historical_threshold: number
  composite_confidence_gate_pass: boolean
  twin_drift_flagged: boolean
  twin_gate_pass: boolean
  all_gates_pass: boolean
  // INSTRUCTION-664G — the hold is a duration (s).
  hold_s: number
  hold_required_s: number
  pipeline_fresh: boolean
  cutover_eligible: boolean
  rationale: string
}

export interface CutoverGatesResponse {
  // INSTRUCTION-664G — the last background evaluation (epoch s), or null
  // before the first; the window and the hold are durations (s).
  evaluated_at: number | null
  window_s: number
  hold_required_s: number
  act_held: boolean
  pipeline_fresh: boolean
  gates: Record<string, Record<string, CutoverGateResult>>
  reconciliation_counts: Record<string, number>
}

// INSTRUCTION-664H — GET /api/control/forecast-act-enable.
export interface ForecastActEnableResponse {
  forecast_extension_act_enable: boolean
}

export interface FallbackCountsResponse {
  fallback_counts: Record<string, number>
}

// Store page types (INSTRUCTION-510B T1). All three response interfaces
// carry both `historian` and `store` booleans on every branch — 510A V3's
// two-boolean degradation (R1). `StoreStats` mirrors Historian.get_stats()'s
// keys; every one is optional-and-nullable because a no-store install still
// answers with the historian-level keys populated and the store-level keys
// null.
export interface StoreStats {
  enabled?: boolean | null
  connected?: boolean | null
  server_version?: string | null
  total_written?: number | null
  total_errors?: number | null
  total_points_lost?: number | null
  cop_suppressed_heat_cycles?: number | null
  buffer_size?: number | null
  backend_config?: string | null
  store_shadow?: boolean | null
  mirror_enabled?: boolean | null
  mirror_written?: number | null
  mirror_errors?: number | null
  mirror_points_lost?: number | null
  backend_effective?: string | null
  store_rows_written?: number | null
  store_errors?: number | null
  store_type_conflicts?: number | null
  store_read_missing_files?: number | null
  open_rows?: number | null
  sealed_days?: number | null
  local_bytes?: number | null
  migration_state?: string | null
  sql_snapshot_age_s?: number | null
  external_ok?: boolean | null
  external_days?: number | null
  external_bytes?: number | null
  cache_days?: number | null
  external_last_error?: string | null
  backfill_state?: string | null
  population_days?: number | null
  reconciled_days?: number | null
  unreconciled_days?: number | null
  source_ok?: boolean | null
  source_last_error?: string | null
  last_pulled_day?: string | null
}

export interface StoreStatsResponse {
  historian: boolean
  store: boolean
  stats: StoreStats | null
}

export interface SealedDayRow {
  measurement: string
  day: string
  location: 'local' | 'external'
  path: string | null
  cache_path: string | null
  rows: number
  sha256: string | null
  // Not returned by the current `/days` route (the manifest's `bytes`
  // column exists but `sealed_days()` does not select it) — optional so a
  // future backend addition is picked up without a type change.
  bytes?: number | null
}

export interface SealedDaysResponse {
  historian: boolean
  store: boolean
  days: SealedDayRow[]
  total: number
  truncated: boolean
}

export interface ParityIndexResponse {
  historian: boolean
  store: boolean
  days: string[]
}

// The persisted report file's own shape (qsdb/parity.py::_write_report) —
// `comparisons` / `edge_comparisons` are the only populations recorded;
// case count and mismatch count are derived from them client-side, never
// stored pre-computed. `skipped` reports carry neither array.
export interface ParityComparison {
  method: string
  args: Record<string, unknown>
  day: string | null
  match: boolean
  diff?: unknown
  near_window_open?: boolean
}

export interface ParityReport {
  generated_at?: string
  skipped?: boolean
  comparisons?: ParityComparison[]
  edge_comparisons?: ParityComparison[]
  [key: string]: unknown
}

// Store page control types (INSTRUCTION-510C T1). The request/response
// shapes below are read from source rather than cited from a cleared
// text — two of the three diverged from what the instruction assumed,
// and the deviation is recorded in this arc's PR description:
//
// - The SQL body field is `q`, not `sql` (`routes/historian.py:249-250`,
//   `SqlBody`). `StoreSqlRequest` follows the route, not 505E's prose.
// - `POST /api/config/test-store` does not return `{success, message}`.
//   It returns the shape below (`routes/config.py:1018-1088`).
export interface StoreSqlRequest {
  q: string
}

// Mirrors qsh/qsdb/sql.py:268-276 as read at source — wider than 505E's
// cleared text, which named only `columns` and `rows`.
export interface StoreSqlResponse {
  columns: string[]
  rows: unknown[][]
  row_count: number
  truncated: boolean
  elapsed_ms: number
  snapshot_age_s?: number | null
  sealed_days?: number
}

export interface TestStoreResponse {
  duckdb: {
    available: boolean
    version: string | null
  }
  root: {
    path: string
    exists: boolean
    writable: boolean
    free_bytes: number | null
  }
  migration: {
    state?: string
    backend?: string
    backend_effective?: string
    cutover_setting?: string
    [key: string]: unknown
  }
  external_path: {
    form_ok: boolean
    reachable: boolean | null
  } | null
}

/** `GET /api/historian/setup` — INSTRUCTION-524A T1's nine keys, exactly.
 *  Answers in every state, including with the historian off, which is what
 *  lets the Settings panel and the wizard offer a safe choice before the
 *  historian is enabled (INSTRUCTION-524B T1). */
export interface HistorianSetupResponse {
  store_available: boolean
  store_record: boolean
  record_state:
    | 'none'
    | 'shadow'
    | 'backfill'
    | 'reconciled'
    | 'cutover'
    | 'unreadable'
    | 'unread'
    | null
  historian: boolean
  store_open: boolean
  active: boolean
  backend_config: string
  backend_effective: string | null
  enabled: boolean
}
