export const TARIFF = {
  hpEuid: 'The unique identifier for your heat pump on the Octopus network. Found on the heat pump sticker or in Octopus account settings.',
  importRate: 'The price you pay per kWh of electricity imported from the grid.',
  exportRate: 'The price you receive per kWh of electricity exported to the grid.',
  ratePence: 'The value must be in pence per kWh: 24.5 for 24.5p/kWh. QSH saves it in £/kWh (0.245).',
  rateBelowOnePenny: 'Below 1p/kWh: is this a rate in pounds? Enter it in pence, for example 24.5 for 24.5p/kWh.',
  fallbackRates: 'Backup rates used when live tariff data is temporarily unavailable. Set these to your typical rates. Export blank = no export credit assumed; solar surplus is priced at the import rate and solar-adjusted pricing stays off. (Advanced: set energy.electricity.octopus_export_tariff_code in YAML to decode a live export rate instead — requires your Octopus API key and export tariff code.)',
  weatherComp: 'Adjusts flow temperature based on outdoor temperature. Improves efficiency in milder weather by lowering the flow temp automatically.',
  fixedFlowTemp: 'The constant flow temperature used when weather compensation is turned off. Higher values heat faster but use more energy.',
} as const

export const HEAT_SOURCE = {
  hpModel: 'Select your heat pump model so QSH can use the correct performance curves and limits.',
  maxFlowTemp: 'The highest water temperature this source runs to in normal operation. Must sit inside the appliance flow capability below.',
  minFlowTemp: 'The lowest water temperature this source runs to. Lower values improve efficiency but may slow heating. Must sit inside the appliance flow capability.',
  capabilityMin: 'The lowest flow temperature your appliance can physically produce. Leave blank to use the type default. A modern condensing gas boiler often runs 30–40 °C weather-compensated flow — assert that here to unlock it.',
  capabilityMax: 'The highest flow temperature your appliance can physically produce (its rated maximum). Leave blank to use the type default. Many condensing gas boilers top out around 82–85 °C.',
} as const

export const HOT_WATER = {
  hwSensor: 'The Home Assistant sensor that reads your hot water cylinder temperature.',
  preCharge: 'Warms the cylinder ahead of scheduled hot water times using cheap-rate electricity, saving money.',
  plumbingPlan: 'How your heating and hot water pipework is arranged. Affects when the system can heat water vs rooms.',
  signalsGroup: 'How QSH detects that the heat pump has diverted to hot water. Either signal alone is enough; if both are set, ON from either marks DHW active (logical OR).',
  signalsPrimary: 'The primary DHW active indicator. For HA, a water_heater entity whose state goes off/eco/electric/heat_pump/gas/performance/idle when not heating water and on/high_demand/heat when heating. For MQTT, a topic publishing the same payload set.',
  signalsBoolean: "Optional second indicator OR'd with the primary. Accepts on, true, 1, heat, high_demand as ON. Use when your installation exposes a clean boolean alongside (or instead of) the water_heater entity.",
  scheduleOctopus: 'For Octopus heat pumps, QSH reads DHW activity live from the Octopus API (WATER-zone heat demand) instead of imposing a fixed time. The Cosy’s own schedule and boost drive the cylinder; QSH reacts to demand and does not read a forward schedule (the Octopus schedule is write-only). The water-heater entity is then used for tank temperature only.',
} as const

export const SOLAR = {
  solarEntity: 'The Home Assistant sensor that reports your solar panel generation in watts or kilowatts.',
  batteryEntity: 'The Home Assistant sensor that reports your home battery state of charge as a percentage.',
  batteryPowerEntity: 'The sensor that reports your home battery power, in watts or kilowatts. QSH reads it as positive while the battery discharges. It stops battery energy being counted as solar surplus in the running cost and M&V.',
  batteryPowerInvert: 'Set this when your sensor reads positive while the battery charges.',
  batteryStoredEnergyRate: 'The price of energy that the battery supplies, in £/kWh. Leave it empty to use the import rate (no saving is claimed from the battery).',
  diversionThreshold: 'The minimum surplus solar power (in watts) before QSH diverts energy to heating instead of exporting.',
} as const

/** Settings -> Historian, one text per mode and variant (INSTRUCTION-524B
 *  T5). The UI offers the built-in store only; no text asks for InfluxDB.
 *  `HistorianChoice` picks the variant from the mode, `setup.active`,
 *  `section.enabled` and `isParked(section)`. */
export const HISTORIAN = {
  unknown: {
    noSetup: 'QSH cannot read the historian state.',
    unread:
      'QSH has not read the built-in store yet. It reads it when heating control starts; during first setup, that is after the setup is deployed. If this does not change after a restart, read the add-on log.',
    noState: 'QSH reports a built-in store but not its state. Try again.',
  },
  unavailable: 'The built-in store cannot run on this system.',
  unreadable:
    'This system has a built-in store that QSH cannot read. Read the add-on log.',
  migratingParked: {
    active:
      'InfluxDB still records your history, but the move to the built-in store is paused by historian.store.shadow.',
    inactive:
      'Nothing is recorded: the move of your history to the built-in store is paused by historian.store.shadow.',
    // Review finding R1, carried by DISPATCH-NOTE-524A-524B-2026-09-12.md.
    // The cleared text keyed the parked branch on `active` alone, so a
    // disabled historian was told the key was the reason nothing is
    // recorded when the first cause is that the historian is off. RESUME
    // writes `enabled: true` with `store.shadow: true`, so one press does
    // fix both, and this text says so.
    notEnabled:
      'The historian is off, and the move of your history to the built-in store is also paused by historian.store.shadow. Resume the move turns the historian on and continues the move.',
    advice:
      'If InfluxDB still runs, resume the move. If InfluxDB is gone, resume the move, then set historian.store.cutover_force: true in qsh.yaml and use Cut over on the Store page (Engineering mode). History not yet copied is lost.',
  },
  migrating: {
    active:
      'QSH is moving your history from InfluxDB to the built-in store. When the move is complete, QSH uses the built-in store.',
    enabledNotActive:
      'History is being moved from InfluxDB, but nothing is recorded: InfluxDB did not answer when QSH last started. If InfluxDB is gone, set historian.store.cutover_force: true in qsh.yaml and use Cut over on the Store page (Engineering mode). History not yet copied is lost.',
    notEnabled:
      'A move of history from InfluxDB to the built-in store is not finished. Turn the historian on to continue it.',
  },
  builtin: {
    recording: 'The historian records to the built-in store.',
    enabledNotActive:
      'The built-in store holds your history, but nothing is recorded now. Use the built-in store only to fix this.',
    notEnabled:
      'The built-in store holds your history. Turn the historian on to record to it.',
  },
  legacy: {
    lead:
      'This system records history to InfluxDB (InfluxDB answered when QSH last started). QSH no longer supports InfluxDB.',
    move: 'Move the history to the built-in store.',
    noStore: 'The built-in store did not start. Read the add-on log.',
  },
  fresh: {
    lead:
      'QSH keeps its history in its own store on this system. You do not need InfluxDB.',
    oldInflux: 'History in an old InfluxDB is not copied.',
    // `active` alone cannot say this: an InfluxDB that answered makes it
    // true. No write fixes a store that fails to open.
    storeDidNotStart:
      'The built-in store did not start, so nothing is recorded. Read the add-on log.',
  },
} as const

export const SOURCE_SELECTION = {
  mode: 'Choose which heat source QSH uses. Auto mode picks the cheapest or greenest option each cycle based on your preference slider. Manual modes lock to a single source.',
  preference: 'Slide towards Eco to favour lower carbon emissions, or towards Cost to favour lower running costs. At 70% (default), cost is the primary factor with some weight given to carbon.',
  dwell: 'Minimum time before switching sources. Protects the compressor and avoids thermal shock. Default 30 minutes.',
  deadband: 'The alternative source must score this much better (%) before QSH switches. Prevents switching on marginal differences. Default 10%.',
  maxSwitches: 'Maximum source switches per day. Prevents excessive cycling in marginal weather. Default 48.',
  warmupEnabled: 'Gives the heat pump time to warm up after it starts. During this time QSH does not change the source because of the low COP of a start from cold. Needs a live power reading of the heat pump: without one the hold cannot start, and the log shows a warning. While it is on, a heat pump that is off is priced from its stored efficiency and the outdoor temperature. Off by default.',
  warmupMild: 'Warm-up time in minutes when it is 10 °C or warmer outside. Between 10 °C and −3 °C the time is a straight line between the two values. 0 to 60. Default 15.',
  warmupCold: 'Warm-up time in minutes when it is −3 °C or colder outside, and when there is no outdoor reading. 0 to 60. Default 50.',
  warmupExternal: 'An automation can set the warm-up time from outside QSH: see Settings → External Setpoints. That value takes the place of the two values here while the warm-up is enabled.',
  sourceStatus: 'Shows each heat source\'s current state, efficiency, and cost per kWh of heat delivered. The active source is highlighted.',
  fuelCostEntity: 'An HA sensor or MQTT topic providing the current fuel cost in £/kWh. For advanced users who calculate their own costs including standing charges and PV offset.',
  carbonFactor: 'Carbon emissions per kWh of fuel input. Electricity varies with the grid mix; gas and LPG are fixed values from BEIS conversion factors.',
  pumpMaxSpeed: 'Maximum pump speed as a percentage. Reduce below 100% if high speeds cause turbulent flow noise in the pipework.',
} as const

export const BALANCING = {
  maxOpening: 'The furthest QSH opens this radiator valve. Set by you, or learned from the flow test: a radiator that gets much more than its share of the flow is limited. A limit is lifted while the room is more than 1 °C cold.',
  flowModel: 'What QSH has learned about each radiator: its flow at full opening against the flow its rated output needs. Hydraulic uses the flow-rate sensor; thermal uses the heat output when there is no flow sensor.',
  suggestion: 'A recommended lockshield valve adjustment to improve flow balance across your zones.',
  severity: 'How far the zone flow deviates from the ideal. Higher deviation means the zone is more out of balance.',
} as const

export const OCCUPANCY = {
  sensorClass: 'Presence sensors (mmWave/radar) report continuously while PIRs report movement only. The choice sets the default debounce when no explicit value is given below — 10s for presence, 60s for motion.',
  predictive: 'Learns your occupancy patterns to preheat ahead of arrival. The learner needs observation time before it predicts anything — this is not an immediate-effect switch.',
  debounce: 'How long an occupancy reading must hold before QSH acts on it. Filters out brief sensor flicker.',
  fallback: 'What QSH assumes about occupancy when the sensor stops reporting.',
  watchdog: 'How long to hold the last known occupancy state before degrading to \'Assume Occupied\'.',
} as const

// INSTRUCTION-569F — owner ruling R5: the radiator valve's own open-window
// function is not a source, and the operator is told so where the sensor is set.
export const WINDOW = {
  sensor:
    'Use a contact sensor on a window or on an external door. While the contact is open, this room does not start the heat source above 14°C, and QSH does not learn the heat loss of the room. A boost has priority. Do not use the open-window function of the radiator valve: set it to off on the valve. QSH does not read it, and a valve that closes itself is not visible to QSH.',
  open: 'The window contact is open. This room does not start the heat source above 14°C. A boost has priority.',
  inferred:
    'This room loses heat faster than usual, and QSH treats a window as open. The room can fall up to 1.5°C below its target before it starts the heat source. A boost has priority.',
  fault: 'The window sensor is not available. QSH reads the window as closed.',
} as const

// INSTRUCTION-604B — the invert option of an MQTT window contact.
export const WINDOW_MQTT = {
  invert:
    'Set this when the sensor sends true while the window is closed. A Zigbee2MQTT contact sensor does this: its contact value is true when the window is closed.',
} as const

// INSTRUCTION-627B — the TRV setpoint readback topic of an MQTT room.
export const TRV_READBACK = {
  topic:
    'The topic on which the radiator valve reports its setpoint. With it, QSH reports a valve that does not take the setpoint that QSH sent, and a room in which you set the valve by hand takes its target from the valve. For a Zigbee2MQTT valve, use the device topic and the JSON key of its setpoint, for example occupied_heating_setpoint.',
} as const

// INSTRUCTION-668C — the TRV temperature topic of an MQTT room (INSTRUCTION-668B).
export const TRV_TEMPERATURE = {
  topic:
    'The topic on which the radiator valve reports the temperature at its own head. With it, QSH learns how much the valve reading differs from the room reading while the heat source is off, and adds that offset to the setpoint that it sends, so that the valve holds the room at its target. For a Zigbee2MQTT valve, use the device topic and the JSON key of its temperature, for example local_temperature.',
} as const

// INSTRUCTION-669D — the TRV setpoint limits of an MQTT room (INSTRUCTION-669B).
export const TRV_LIMITS = {
  text:
    'Optional. The setpoint range of the radiator valve. QSH holds each TRV setpoint that it publishes for this room inside it, and reports a clamp. Leave both empty for no limits.',
} as const

// INSTRUCTION-572B — the open-window inference mode (569B), where the
// operator sets it. The texts state what 569B, 569C and 569D do.
export const WINDOW_INFERENCE = {
  title: 'Open-Window Detection Without a Sensor',
  intro:
    'QSH can infer an open window in a room that has no window sensor. It measures only in long periods with the heat source off, and it compares the heat loss of the room with the normal value for that room. QSH first learns the normal value of each room, which needs many hours of such periods. The function needs a power measurement of the heat source and an outdoor temperature.',
  disabled: 'QSH does not infer an open window.',
  observe:
    'QSH measures only. It writes the heat-loss ratio and the inferred window state to the historian, and the inferred state to the log. It does not change the heating, and it sends no notification.',
  act: 'QSH also acts on a room that it infers open. It sends one notification and takes no learning sample from that room. The room can fall up to 1.5°C below its target before it starts the heat source. A boost has priority. A room with a window sensor that reads closed is not changed. If the detection is incorrect, the room calls for heat up to 1.5°C lower than its target for as long as the state lasts.',
  invalid: 'The stored value is not a mode, and QSH reads it as Off. To correct it, select a mode and store the configuration.',
} as const

export const WINDOW_INFERENCE_LABEL = {
  disabled: 'Off',
  observe: 'Observe',
  act: 'Act',
} as const

// INSTRUCTION-572D — the contact delay (569A), where the operator sets it.
export const WINDOW_DELAY = {
  help: 'The time that the contact must stay open before QSH treats the window as open. The range is 0 to 600 seconds. An empty field gives 60 seconds.',
} as const

export const SWARM = {
  inputs:
    'Each swarm input this unit can consume. The light shows whether the unit is using that data on live control — green: in use; amber: observing (received but not applied live); red: no data; grey: reserved (channel not yet active).',
  thermal_envelope:
    'Cohort-learned heat-loss (U) and thermal-mass (C) priors. When in use, the swarm’s U/C estimates blend into this unit’s live model.',
  solar_capture:
    'Cohort-learned solar-gain priors that bootstrap this unit’s solar capture before it has enough sunny-day observations of its own.',
  disturbance_relay:
    'Disturbance events corroborated across nearby cohort units (e.g. a cold snap) and relayed to this unit. Reserved — not yet active.',
  rl_benchmarking:
    'Cohort benchmark data for the reinforcement-learning policy. Reserved — not yet active.',
  global_no_signal:
    'No fresh reading of the fleet GLOBAL gate — the coordinator is unreachable or the last read has aged out. Live consumption is held (Watchdog).',
  local_standby:
    'No authorisation issued for this channel yet — the coordinator has not set a local gate. Default pre-coordinator state, not a fault.',
} as const
