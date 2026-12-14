# Changelog

## [1.6.36] — 2026-12-14

### Fixed
- A heat pump defrost and oil-recovery pause could hold for hours. When the
  heat pump stopped with a very low COP reading, QSH paused its control loop,
  commanded no heat source and waited for a reading that could not come, also
  across a restart. The pause has been removed. It affected MQTT installs, and
  Home Assistant installs with a configured efficiency below 0.5. The optional
  defrost detector is unchanged.

## [1.6.35] — 2026-12-12

### Changed
- Balancing and the recovery forecast now use the same radiator and underfloor
  output law as the flow control. Stored balancing observations are cleared
  once, at the first start on this version.
- With defrost margin control enabled and a coil-air sensor mapped, the margin
  model now learns from the air at the coil. With no coil-air reading it does
  not act. Installs without the sensor are unchanged.

### Fixed
- On an Octopus API install, a zone entity that reads "heat" while the heat
  pump is off no longer stops the mode command while a mode readback fault is
  held.
- Balancing probes now re-check the open valve reading and discard a probe that
  drifted. Earlier probes are no longer used, so a maximum opening that rested
  on one is lifted until the rooms are probed again. Your own overrides are
  kept.
- The balancing probe no longer starts when the system flow is already close to
  its abort level.
- The Balancing page no longer shows a deviation or lockshield suggestion for a
  room that the last analysis did not compare. A direct room shows "Automatic"
  only once its maximum opening rests on a measurement or your override.
- Radiators smaller or larger than declared are now measured from the heat
  pump's response when a room's valve moves on its own, and radiator output is
  learned more accurately. Corrections learned before this release are
  discarded once. With data sharing on, the shared emitter correction is this
  new measurement.
- The savings measurement now holds the reference heat pump to its flow limits
  and on/off behaviour. Days saved by earlier versions are kept but claim no
  savings.
- Predictive occupancy now counts an arrival only when the room sensor reads
  occupied. Its hit-rate counters are reset once; the learned pattern is kept.
- Installs with two or more heat sources now read each source's limits and
  sensors correctly. On such installs the learned control model is trained
  afresh.

## [1.6.34] — 2026-12-08

### Added
- MQTT rooms can now have a TRV temperature topic. QSH learns the offset
  between the TRV's own reading and the room reading and corrects the
  setpoint it sends, as it already does on Home Assistant.
- MQTT Type 2 rooms can now have a valve closing degree topic and a TRV
  external temperature topic, and any MQTT room can set the setpoint limits
  of its TRV. The wizard and Room Settings have fields for all of these.

### Changed
- On MQTT, an indirect room whose valve stays mostly closed now gets a small
  setpoint offset so the valve opens, as on Home Assistant.

### Fixed
- Comfort is now tracked from the actual room readings. The savings
  measurement only counts a day when QSH gave at least the comfort of the
  baseline, and the persistent comfort-breach alarm can now fire. Savings
  days recorded before this release are kept but claim nothing.
- When QSH hands control back to the heating system's own controls, the heat
  source, valves and auxiliary outputs are now returned correctly on both
  Home Assistant and MQTT.
- A Type 2 TRV (such as the Sonoff TRVZB) that accepts a maximum setpoint
  below 35 °C is now sent that maximum. Before, the write was refused and the
  TRV kept its old setpoint.
- On Home Assistant, the forecast offset is now applied to the external
  temperature sent to Type 2 TRVs.
- Trend chart Y-axis labels with decimals are no longer cut off.
- On a two-rate tariff with a short off-peak window and a low peak rate, the
  optimiser now finds the peak, so pre-heating is planned around it.
- Shadow learning now shares heat between rooms and fits cooling curves the
  same way as live learning.

## [1.6.33] — 2026-12-05

### Added
- A **Forecast Acts** switch on the Forecast page, off by default. While it
  is off, forecasts are recorded and checked but change no decision that
  scales with forecast confidence.

### Changed
- With the defrost margin control enabled, QSH now learns a clean-coil limit
  from steady running. In the optimise and aggressive modes it can also limit
  heat output outside planned warm-ups.

### Fixed
- Forecast predictions are now checked against measurements, and the cutover
  gates are timed over 7 days instead of counting visits to the Forecast
  page.
- The savings measurement counted each 30-second cycle as 5 minutes, so
  energy and money read about ten times too high. Days recorded before this
  release are kept but no longer claim savings.
- The same error in the daily energy that an alarm compares is fixed.
- The passive-cooling prediction now waits for a learned thermal mass and
  uses a solar output learned for each hour.

## [1.6.32] — 2026-12-03

### Added
- With data sharing on, QSH now sends the daily savings measurement for the
  whole home: energy, cost and comfort figures for QSH and for a reference
  control. This includes days kept from before data sharing was turned on.
  The privacy policy has changed to say so.

### Changed
- Directly controlled valves now open fully while a room is below target, and
  the winter flow correction acts faster.
- Ground source heat pumps now get the Winter Hold, as air source heat pumps
  do.
- New or reset rooms start from a thermal mass based on floor area, so the
  flow setpoint may be higher while rooms warm up.

### Fixed
- Hot-water cycles are now recorded when the hot water ends, so pre-charge is
  no longer inflated by overlong records.
- A heat pump start no longer breaks the house heat-balance check when a
  valid COP reading follows shortly after.

## [1.6.31] — 2026-11-30

### Added
- On hybrid installs, an optional heat-pump warm-up time: 15 minutes at
  10 °C and above, 50 minutes at −3 °C and below. It is off by default and
  is set in Settings → Source Selection, or from Home Assistant or MQTT.
- The historian records the terms of the winter flow law.

### Changed
- The daily source-switch limit can be set up to 48, which is now the
  default.
- During the warm-up time the heat pump is scored at its standby price.
- In winter mode, a room up to 1.5 °C below its target can now stall, so
  that it no longer holds the heat pump on.

### Fixed
- No repeated heat writes when the heat pump stops its compressor by itself
  (thermo-off).
- PV output is no longer subtracted from the heat demand.
- Live or shadow now comes from one source on each driver.
- A room with no valve control gives its valve reading to learning.
- An install with two or more heat sources starts again on Home Assistant.
- The house heat-balance check uses the measured heat output.
- The Heat Pump Efficiency card no longer learns from cycles whose flow is
  away from its setpoint.

## [1.6.30] — 2026-11-27

### Added
- Radiator balancing now limits how far each direct-controlled valve opens,
  from the learned flow of each radiator or from a limit you set, and the
  Balancing page shows the maximum opening, the learned flow against the
  design flow, and the last flow test.
- The balancing learns each radiator's share of the system from the
  flow-rate sensor or from heat output and radiator temperatures.
- An optional live flow probe measures one radiator at a time; it is off by
  default.
- Each heat source has an off-power threshold setting (0.05–1.0 kW), shown
  in Settings and the setup wizard.
- `GET /api/sysid` reports the state of the house heat-balance window.

### Changed
- Away now counts its days down, recovers each room in time for the end,
  and holds rooms that have occupancy sensors.

### Fixed
- A heat pump whose circulation pump runs on after stopping is no longer
  read as running and sent repeated off commands.
- A room in persistent mode keeps its last TRV setpoint when the TRV goes
  offline.

## [1.6.29] — 2026-11-22

### Changed
- At the end of an Optimum Start pre-heat, a room's heat-up demand now comes
  in over 30 minutes instead of in one step, and the heat-up part of the
  demand is limited to the output of the heat source. Before, on an install
  whose learned thermal mass was too high, the demand at the occupancy time
  could go far above the heat source's output and fill the log with
  "SANITY CHECK FAILED" lines.
- Swarm: a unit now sends a disturbance packet only for a cold or warm front.
  Heat pump starts and stops, setpoint changes, control toggles and cleared
  alarms stay on the unit; before, each was sent, up to tens of thousands of
  packets per unit. When data sharing is agreed, the packet carries the
  unit's region at region level only.
- Learning: the thermal-mass and heat-balance checks now take the heat from
  the measured heat output where the heat source has a heat meter, and from
  the input power x the filtered COP where it has none. The house-wide
  heat-balance check does the same. Before, a COP sample that the filter
  rejected, or a COP sensor that reads high or low, could skew the learned
  heat loss and thermal mass. With no heat meter nothing changes.

### Fixed
- Source selection: on an install with two or more heat sources, the
  cost/carbon slider in Settings and in the setup wizard had its end labels
  the wrong way round. The labels now match the Home page: carbon (Eco) at
  the left, cost at the right. The stored value and the source choice do not
  change. If you set the slider in Settings or the wizard, check it on the
  Home page.
- Learning: a room that starts from its configured values (a new room, or a
  room after a reset) no longer keeps a thermal-mass starting value that is
  far too low, which made its heat loss read several times too low. After its
  first accepted cooling fit the room restarts from a corrected starting
  value. A room that already has a cooling fit is unchanged until it is
  reset. After the correction, a room below its target may ask for a larger
  heat-up, capped at the heat source's output.
- Learning: the heat-balance check of a room now corrects a room whose heat
  loss confidence is 0.8 or more (before, 0.9), so rooms that have learned
  their heat loss are no longer left at a wrong scale.
- Swarm: a restart after 00:30 UTC no longer sends a second parameter packet
  for the same day. Each state packet now carries the result of the last
  parameter push (accepted, rejected with the server's rule, or not sent
  with the reason), and a failing packet build is one event, not a log line
  every cycle.
- Swarm: a unit whose learning resets a room no longer has its daily
  parameter packet rejected by the server for weeks. A learned thermal mass
  down to 0.01 kWh/°C is now sent; before, a value below 1.0 was sent as
  empty.

## [1.6.28] — 2026-11-16

### Added
- MQTT: a power topic can declare its unit, `unit: W` or `unit: kW`. QSH
  divides watts by 1000; with no unit the topic is in kW, as before. The
  setup wizard has a W/kW choice on each power topic.
- MQTT: QSH can read the refrigerant-circuit and defrost inputs that it reads
  on Home Assistant: evaporator outlet temperature, suction pressure,
  compressor frequency, defrost valve, the unit's defrost state, and the air
  temperature at the unit. Readings are held for up to one day with no new
  message, so map an availability topic for them.

### Fixed
- MQTT: a boiler's power reading now reaches the energy and cost meters.
  Before, a boiler with no `hp_power` topic was metered at zero energy and
  zero cost. If both `mqtt.inputs.hp_power` and
  `mqtt.inputs.boiler_power_input` are set, the meters now read
  `boiler_power_input`.
- MQTT: changing the topic of a heat source sensor in Settings no longer
  drops its format, JSON path and unit.
- MQTT: the configuration checker no longer gives false warnings for rooms,
  outdoor temperature, battery and solar, and no longer reports no tariff
  for a per-fuel tariff. The setup wizard no longer asks you to confirm a
  solar or battery block that already has its topic, and both refuse a power
  unit that is not W or kW.
- A unit no longer sends a false weather front to the swarm after a start.
  Before, a start with no outdoor reading yet compared the first real
  reading with a stand-in of 5 °C.
- Home Assistant: an outdoor sensor that is stale at start is now reported
  once, not on every cycle.

## [1.6.27] — 2026-11-14

### Added
- The Engineering page has a Heat Pump Efficiency card showing the learned
  efficiency envelope: the samples, the learned bins, and the best COP,
  ceiling and COP by flow band for each outdoor band. It has a reset button.
  The card only reports and commands nothing.
- MQTT: a new optional room topic, `trv_setpoint_readback`, lets QSH see the
  setpoint a TRV reports, so it can flag a valve that does not take its
  setpoint.

### Changed
- In winter mode, the flow temperature is now set by the rooms that need
  heat. Rooms already well above target, and rooms that are stalled, no
  longer hold the flow down while other rooms are below target. How far
  above the whole-house equilibrium the flow may go follows your tariff
  aggression mode.
- MQTT: a room set to `control_mode: indirect` now receives its TRV setpoint
  in live mode (when any room target changes by 0.3 °C or more, at most once a
  minute). Nothing is published in shadow mode. Check any MQTT room with this
  setting and a `trv_setpoint` topic before updating.
- MQTT: a room with no `control_mode` is now monitor-only, even if it has a
  `trv_entity`. To control it, set `control_mode: indirect` and give it a
  `trv_setpoint` topic. The wizard and validator now accept MQTT rooms by
  their topics.

### Fixed
- MQTT: changing between live and shadow through the API no longer reports an
  error after saving. The Home page live/shadow and away switches now publish
  to the topics the MQTT driver actually reads, including with no topic prefix
  or a custom topic.

## [1.6.26] — 2026-11-10

### Added
- The heat pump's efficiency envelope is now learned on each install: how
  its efficiency varies with flow temperature, load and outdoor
  temperature. It is viewable through the API and can be reset. It
  observes only and commands nothing.

### Fixed
- In winter mode, a room that the running flow temperature cannot heat
  (for example an under-sized radiator) no longer keeps the heat pump
  running at the flow floor all night while the rest of the house is
  above target.

## [1.6.25] — 2026-11-09

### Changed
- System identification now checks the heat balance of the whole house.
  Over 12 hours with no sun, open window or stale room, it compares the
  heat the heat pump delivers (less hot water and defrost), the auxiliary
  heat and any internal gains you declare with the heat loss and stored
  heat that the learned room values imply. When three windows in a row
  agree the learned scale is wrong, the room heat-loss values are corrected
  together and each room keeps its time constant. Rooms still on their
  design values are left alone. A learned house heat loss that was about
  four times too high now comes back to the measured heat.

### Fixed
- The SCOP page now counts heat-pump cycles only. On an install with a
  second heat source, the page added that source's heat but not its fuel,
  so SCOP read too high. The daily COP used in the status, fleet telemetry
  and parameter data had the same fault. The SCOP Combined, CH and HW cards
  change; past SCOP windows are re-read and nothing is rewritten. On the
  first day after the upgrade, the daily COP covers the heat-pump cycles
  since the restart.

## [1.6.24] — 2026-11-08

### Added
- Engineering page: a House Heat Loss card. It shows the heat loss
  coefficient of the house that QSH has learned against the one from your
  configured design heat loss, their ratio, and the heat loss at the design
  outdoor temperature with each. A table compares each room's learned value
  with its design value, highest ratio first. Readings may look inflated;
  further improvements to system identification are in development.

### Changed
- The design heat loss is now split over the rooms by area and by the
  external walls, roof and ground floor each room declares, not by area and
  facing. A north room with three external walls now carries more of the
  loss than a south room with one. A room's prior moves after a reset of
  the room.
- The design indoor temperature is now the comfort setpoint, not the
  overtemp protection temperature. On an install with overtemp protection
  23 and comfort 19, every room heat-loss prior rises by about 18 %.
- Hydraulic balancing no longer writes its summary lines to the log every
  20 minutes; a completed window, and the start and end of a room's
  imbalance, are each logged once.
- The two hot-water quantities the log called "droop" are now named
  peak_deficit (the hot-water learner) and fall (the recovery). No value
  or decision changes.

### Fixed
- In winter mode, a house that sat a fraction of a degree under target all
  day now reaches its targets: the flow ceiling slowly lifts while the
  rooms stay under target and the heat pump is running.
- At the end of a hot-water cycle the heat pump now follows the heating
  demand, instead of being turned off by a test that read the hot-water
  coil return.
- The hydraulic guards no longer let one room's valve stand for the whole
  circuit: valve openings are used only when the rooms reporting one carry
  at least half of the house's declared emitter output.
- On Home Assistant, a setpoint written to a TRV is now held inside the
  minimum and maximum the TRV reports, so the hydraulic bypass can open a
  TRV whose maximum is 25 °C.
- In shoulder mode the heat source now also restarts when the rooms' total
  shortfall beyond the deadband is more than 1.5 °C.
- System identification now shares the heat source's output between rooms
  by valve opening and each room's declared emitter output, so the
  emitter_kw of each room now matters to the learned values.
- A flow or return reading outside 0 to 90 °C (such as the 999.9
  placeholder some heat pumps send in hot-water mode) is no longer read as
  a temperature, so it can no longer trip the hydraulic protection.

## [1.6.23] — 2026-10-28

### Fixed
- A directly controlled room (Home Assistant or MQTT valve) chosen by the
  hydraulic bypass is now opened by its valve, and its target no longer shows
  the bypass setpoint.
- The hydraulic bypass no longer chooses a room that QSH cannot open: one with
  no controllable valve, no auxiliary output and no TRV setpoint that QSH
  writes, or one in manual or degraded. When no room can be used, a single
  warning is logged and the flow limit for nearly closed valves stays in force.

## [1.6.22] — 2026-10-27

### Added
- MQTT installs can use a window contact per room (topic, JSON key, an option
  for sensors that read true when closed, and the open delay), in the setup
  wizard and Settings.
- Home battery power input (Home Assistant or MQTT), with a sign option and a
  price for battery energy, in Settings › Solar & Battery and the setup
  wizard.

### Changed
- The privacy policy has changed: room names are now never sent, including in
  the health messages of the swarm self-suspension function.
- Running cost is priced with the solar-aware electricity price, and battery
  discharge is no longer read as solar surplus. On a hybrid install with no
  battery price set, a heat pump fed by the battery can now lose to the
  boiler. Set a battery price below the import rate to change this.

### Fixed
- Time to comfort now shares heat between cold rooms by emitter size, ignores
  rooms whose valve is closed, names the rooms that cannot reach their target,
  and shows "Heating hot water" or "Heating off" instead of "Insufficient
  capacity" when that is the cause.
- The Home cooling banner no longer shows during a hot-water cycle, and these
  cycles are no longer learned as cooling.
- With data sharing off, unsent daily data files are deleted at start.
- The daily swarm figures now cover the completed day, and swarm
  self-suspension messages now match the server's format.

## [1.6.21] — 2026-10-25

### Added
- Data sharing location level: the setup wizard and Settings > Data Sharing
  now offer a location level — region only (the default), postcode district
  or postcode sector — and explains what each level lets your home use. An
  install that turned data sharing on before this release keeps it on and
  shares the region only, as before. Nothing more is shared unless you choose
  a higher location level in Settings > Data Sharing.
- The wizard's list of what is collected now covers ten categories of data,
  and Settings > Data Sharing shows your swarm unit ID, to quote in a request
  for a copy of your data or for its deletion.

### Changed
- The privacy policy has changed. It now lists every category of data QSH
  sends when data sharing is on, describes the three location levels.
- A new install now starts with data sharing off. It stays off unless you turn
  it on. Existing installs keep the choice they made.
- QSH no longer sends each room's occupancy state to the swarm. Room
  temperatures, setpoints and valve positions are sent as before.
- When the swarm server refuses a registration, QSH now waits 24 hours before
  trying again, where before it retried at every start. The log says why the
  server refused.

### Fixed
- With data sharing off, or not yet answered, QSH now sends nothing to the
  swarm and deletes any swarm data still waiting to be sent. Before, a unit
  that had registered could keep sending after data sharing was turned off.
  Heating control is unchanged.
- The swarm event for a change of room target temperature now identifies the
  room by its position rather than by its configured name.
- Rooms whose thermal-mass starting estimate was too low now take a corrected
  value from their passive-cooling measurements, without waiting for further
  learning.

## [1.6.20] — 2026-10-22

### Fixed
- QSH no longer replaces its Home Assistant inputs with fallbacks during a
  short loss of connection. It now holds the last valid values for up to 30
  minutes, and the connection breaker pauses for longer on repeated trips.
- Ground-source heat pumps now start correctly and display as heat pumps in
  the interface. Only shadow mode is currently supported.
- Type 2 valves in direct mode now move to the degrees QSH commands, by
  forcing the setpoint to 35 degrees.

## [1.6.19] — 2026-10-21

### Changed
- System identification now reports when most of a room's heat-loss readings
  fall below the minimum allowed value, which leaves the room's heat-loss
  figure at its starting estimate. A room raises the event
  SYSID.u_floor_locked when 80 % or more of its readings over 3 days (at
  least 20) are below the minimum, and clears it below 50 %. The rejection
  class u_event_rejected_outlier is split into u_event_rejected_floor (below
  the minimum) and u_event_rejected_cap (above the maximum). The Engineering
  page shows floor and cap in place of outlier, and GET /api/sysid/{room}
  returns the window under floor_window. Learned values, starting estimates
  and every control output are unchanged.

### Fixed
- On Home Assistant, direct valves (TRVs under direct position control) no
  longer move up and down by 10 % about every 10 minutes while the heat pump
  runs and the rooms are warm. Two parts of QSH wrote the same valve: the
  direct law closed it and the dissipation opened it again. Now each valve
  has one writer. The dissipation gives a room a valve setpoint for the whole
  dissipation episode, and the direct law sends that setpoint in place of its
  own target. An episode starts when the average valve opening is below 60 %.
  It ends when the targets of the direct law (for other rooms, their valve
  openings) average 70 % or more and the valves are open 60 % or more on
  average. A room that becomes 1 °C or more warmer than its target is
  released to the direct law during the episode.
- On Home Assistant, a cycle with a degraded room zone and a dissipation call
  at the same time raised a TypeError in the valve controller. The dissipation
  now takes and forwards the degraded zones.
- With the Octopus API control method (Octopus Cosy), a flow temperature
  write that the Octopus API did not accept, for example during a network or
  DNS fault, was recorded as sent. QSH then showed the new flow and did not
  send it again until the calculated flow moved by more than the minimum
  step; on one install the heat pump ran at 30 °C for two hours against a
  command of 39.4 °C. Now the flow is recorded as sent only when the Octopus
  API accepts it. A write that is not accepted is sent again at the earliest
  after the flow debounce time (10 minutes by default), and the event
  HA.flow_write_unconfirmed is raised until a write is accepted.

## [1.6.18] — 2026-10-20

### Fixed
- In winter mode (antifrost override active), the flow setpoint is now the flow
  at which the radiators give the house's heat loss at the room targets, based
  on each room's radiator output. Previously it came from a straight line
  between minimum and maximum flow, plus 2 °C on every cycle, which could drive
  flow to 42–44 °C at mild outdoor temperatures. The fixed 2 °C offset is gone.
  While rooms are below target, the flow also carries the power needed to
  recover them, based on each room's thermal mass. The flow falls by 2 °C for
  each °C the rooms are above target (by at most 5 °C), never below minimum
  flow, and rises by at most 2 °C when rooms are below target. Rooms without a
  set radiator output are not counted. The winter flow now depends on the
  radiator output set for each room, so a value set higher than the real output
  gives too little heat in cold weather.
- Direct valves (TRVs under direct position control) moved up to once a minute
  per room after 1.6.17. For Type 1 and Type 2 valves, the automatic law now
  moves a room's valve at most once every 10 minutes on Home Assistant and MQTT.
  Generic valves and valves without a hardware type are unchanged. Manual
  positions and dissipation valve openings are not delayed. After a manual
  position, a dissipation opening or a park, the automatic law waits up to
  10 minutes on Home Assistant.

## [1.6.17] — 2026-10-19

### Fixed
- Direct valve control on Home Assistant and MQTT installs. On Home Assistant, direct valves were never driven by room temperature (they always saw zero deficit); they now respond to the actual room reading. On MQTT, automatic direct valve positions are now calculated and published, which they were not before. If a direct room has no fresh temperature reading, QSH falls back to a safe default position and raises a visible alert instead of failing silently. In shadow mode nothing is sent.

## [1.6.16] — 2026-10-18

### Fixed
- In winter mode, the heat pump is no longer stopped on a single satisfied reading. The building must stay satisfied for a configurable dwell (900 s by default, at most 3600 s) before a mid-run stop or off decision takes effect. The heat pump also restarts when the building falls behind by a margin, without the one-hour restart wait. The operating state reads Winter (Monitoring) while the heat pump is off, so the live view no longer draws it as running.
- The flow setpoint lowers by at most 2 °C per write from the last flow sent. Before, one write could carry the whole change of a flow window, which on a beta install swung the flow between 28.0 and 34.6 °C over about 90 minutes. Rises are not limited. A fall of 15 °C now takes about 80 minutes at the default write budget.
- The tariff optimiser keeps its classification and commitment between cycles, and sizes each peak drop from a single base flow instead of compounding drops.
- While the heat pump is held off, QSH sends the user's minimum flow temperature rather than the calculated flow. A heat pump that starts by itself for its own frost protection no longer heats to the last calculated flow.

## [1.6.15] — 2026-10-17

### Changed
- The Time to comfort card on the Home page now says why the heat pump gives
  no heat. It shows "No Demand" when the demand is below 1 % of the heat pump
  capacity, and "Demand below minimum" when the demand is below the minimum
  load of the heat pump. It showed "Insufficient capacity" in both cases, and
  "At comfort" when every room was at target. "At comfort" now shows only
  while the heat pump runs. The card shows "Insufficient capacity" only when
  the heat pump runs and a room cannot reach its target. The status has a new
  field, `recovery_state`.
- In Settings, the TRV Setpoint Topic and Valve Setpoint Topic fields of a
  room on an MQTT install take a list of topics, as the Valve Position Topic
  field does. The `+` button adds a topic, and QSH publishes the same value
  to every topic of the list. The wizard shows a list of two or more setpoint
  topics as text and does not change it.
- On the MQTT driver each room now reports whether it has a configured
  temperature source, as rooms on the Home Assistant driver already do: a
  room with a `room_temp` topic is `independent`, a room with none is
  `none_configured`. The class comes from the configuration and does not
  say whether the topic is reading. Before, every room on the MQTT driver
  reported `unknown`. The class is shown in the live view and read by no
  control path.
- The Forecast page shows the three installation load values (4 h, 12 h
  and 24 h) as `Unavailable`, with one tooltip that names the zones, when
  a zone has no temperature sensor. The load forecast needs a learned heat
  loss in every zone, and a zone with no sensor never learns one, so on
  such an install the values were a dash with no reason given. A dash
  still shows while the zones are learning.

### Fixed
- The flow arbiter no longer lets its trims build up through the ramp limit.
  The recovery boost and the RL trim were added to a base that the ramp limit
  had moved to one ramp step from the previous output, so each trim went into
  the next cycle's limit and the flow target moved on, cycle by cycle. When
  the recovery boost was larger than one ramp-down step, the target rose to
  1 °C below the maximum flow temperature. The trims are now added to the
  base flow (the deterministic flow with its boosts and bias) held between the
  minimum and maximum flow temperatures, and the ramp limit then binds the
  sum. During a recovery the target is that base plus at most 2 °C of boost,
  times one less the RL blend; with RL active, the RL trim moves it by at most
  3 °C times the blend. On a beta install, when the boost ended, the old target
  fell at the full ramp-down rate, and a flow write during that fall was
  followed by a compressor stop. An add-on that restarts during a recovery
  takes the same fall one time, so update the add-on when the rooms are at
  their setpoints.
- Hydraulic protection no longer reads a flow-rate sensor that does not
  report as a flow of 0.0 L/min. When the flow-rate entity is unavailable or
  stale, an install with a flow-rate sensor runs the protection tier that it
  has without one (the independent delta-T probes, the delta-T of the heat
  pump, or short-cycle detection), and the warning event
  `HYDRAULIC.tier_degraded` says so. Before, the heat pump stopped 10 minutes
  after each start and started again 10 minutes later, for as long as the
  sensor was down. A hydraulic trip now holds the restart inhibit for a
  cooldown after the heat pump stops, for all four tiers: 15 minutes after
  the first trip, then 22.5 and 34 minutes, up to 60 minutes (30 minutes
  when the outdoor temperature is below the antifrost threshold; the hold
  also applies there, and it outranks the antifrost guard). A trip is a stop
  of the heat pump with the restart inhibit set on its last cycle. Only time
  releases the hold. The count of trips stays until twice the cooldown has
  passed with no new trip, also on Tier 4, where the count was cleared at the
  release: a heat pump that trips again at once waits longer each time. The
  warning event `HYDRAULIC.lockout` shows the hold. The operating state
  `tier1_hydraulic_inhibit` of `sensor.qsh_operating_state` shows for the
  whole hold, on every tier. Tier 1 and Tier 2 wait 120 s before they set the
  restart inhibit. The 120 s start when the heat pump starts to draw power,
  and again at the first heating cycle after hot water or shoulder mode. The
  log lines "Tier 1 restart inhibit:", "Tier 2 restart inhibit:", "Tier 3
  restart inhibit:" and "Tier 4 cooldown elapsed" are removed. The "restart
  inhibit cleared" lines of Tier 2 and Tier 3 stay.

## [1.6.14] — 2026-10-13

### Added
- A manual time-of-use electricity tariff, for an install with no Octopus
  account and no Home Assistant rate entity: set
  `energy.electricity.provider: time_of_use` with a list of `bands`, each
  a `start` time on the half-hour and a `rate` in £/kWh above 0. A band
  ends where the next one starts, so the bands always cover the 24 hours
  of the day. Times are UK clock time, also on the days the clocks change.
  In a hand-edited `qsh.yaml`, put each start in quotes (`"23:00"`).
- A band editor for the time-of-use tariff, in the setup wizard's tariff
  step and on the Settings tariff page. Each row shows a band's start,
  end, rate and length. The end of a band is the start of the next, so the
  total stays at 24 hours. A band can be split or removed.
- The setup wizard warns when a tariff rate is above £2/kWh (200p/kWh),
  which is most often a slip of the unit or of a digit. The review step
  lists the warning and the deploy waits until you confirm it.

### Changed
- The rate inputs of the tariff pages take pence per kWh: the fixed rate
  of electricity, gas, LPG and oil, and the rate of each time-of-use band.
  `qsh.yaml` still holds £/kWh: 24.5 typed in an input is saved as 0.245.
  The fallback rates and the fuel cost of a heat source stay in £/kWh.
- The setup wizard and the Settings energy save refuse a fixed rate that is
  not a valid number. At start, the same value for a fuel in use now stops
  the add-on with a clear message.

## [1.6.13] — 2026-10-11

### Added
- Hydraulic protection fields (minimum flow rate, bypass room setpoint,
  bypass rooms) in the setup wizard's sensors step and in Settings for the
  heat source. With a flow-rate sensor, the minimum flow rate is required.
- A warning when a TRV does not hold the setpoint QSH sent it for 10
  minutes. Annunciation only; control is unchanged.

### Changed
- **Hydraulic protection no longer learns a trip flow.** It uses the
  declared `min_flow_rate`, or 8.0 L/min when none is declared. An install
  with a flow-rate sensor and no `min_flow_rate` will now stop the heat
  pump when flow is below 8.0 L/min. The sensor must report in L/min — a
  sensor in m³/h or L/h will make the low-flow stop act always or never.
  Set `min_flow_rate` in Settings or in the wizard.
- The wizard and Settings refuse a flow-rate sensor without a minimum flow
  rate above 0, and refuse bypass rooms that are not configured rooms. A
  running install is not affected until it next saves.
- Shoulder-mode run/stop decisions limit an implausibly high learned heat
  loss, so it no longer keeps the heat pump running on its own.

### Fixed
- Indirect TRVs now hold their nudge on every cycle, not for one write only.
- Hydraulic protection settings on the first heat source now take effect
  on installs with more than one heat source.
- The valve average ignores rooms with no fresh valve reading.
- Valve, shoulder and historian controllers share room state from start-up;
  saved nudge state survives a restart.

## [1.6.12] — 2026-10-10

### Changed
- System identification now learns heat loss and thermal mass from each
  sensor-step interval rather than every cycle, with a new heat-balance
  cross-check.
- Engineering page sysid view updated.

## [1.6.11] — 2026-10-08

### Added
- Open-window detection without a sensor can now be set to Off, Observe or
  Act in Settings and in the setup wizard — no `qsh.yaml` edit needed.
- Rooms with a window sensor gain a Window Open Delay setting (0–600 s) in
  their room settings (Home Assistant installs).

## [1.6.10] — 2026-10-06

### Added
- Window sensors: each room can now name a window contact sensor, set in
  the room's settings or in the setup wizard (Home Assistant installs). Use
  a door/window contact sensor, not the radiator valve's own open-window
  function. QSH sends one notification when a window has been open for 30
  minutes, and the room card shows when QSH is treating a window as open.
- Open-window setback: while a window sensor reports open, that room's
  target drops to 14 °C and it won't call for heat above that; the normal
  target returns when the window shuts. Rooms in a boost, or already set
  below 14 °C, are left alone.
- Open-window detection without a sensor (off by default): QSH can infer an
  open window from unusually high heat loss while the heat source is off.
  Set `window_detection: {inference: observe}` to record it only, or `act`
  to also notify and hold off heating that room until it is 1.5 °C below
  its target.
- The live room data and the historian now report window state, a
  sensor that can't be read, and the room's heat-loss ratio.

### Changed
- While a room's window is open, QSH pauses learning for that room (heat
  loss, thermal mass, solar gain, emitter output and balancing) so an open
  window doesn't distort its building model. Other rooms are unaffected.
- Frontend dependency updates.

## [1.6.9] — 2026-10-03

### Added
- Historian event records: alarm and forecast-reconciliation records can
  now be read back from the historian through a new events endpoint.

### Changed
- Octopus API host migration: QSH now uses Octopus's new public API host
  (`api.oegb-kraken.energy`). Update before Octopus retires the old host.
- Heat-pump mode readback fault: the UI banner and the log now agree on
  timing, so the banner appears at the same moment as the log line.
- Minor code cleanup. No behaviour changes.

### Fixed
- Octopus gas rate: the Variable gas rate is now refreshed daily, so a
  price change under the same tariff is picked up without a restart. A
  failing rate fetch now raises one alarm when it starts and one when it
  clears, instead of a warning every minute.
- Forecast page: alarm history, the reconciliation dashboard and the
  prediction-error cutover gate now show real data.
- Alarm B now loads its energy history at boot on InfluxDB installs.
- Static export rate: consistent handling on HA and MQTT installs; an
  invalid value is priced as no export and flagged once.

### Removed
- The unused Home Assistant Lovelace dashboard generator.

## [1.6.8] — 2026-09-28

### Fixed
- The forecast cutover-gate prediction-error check could silently report a
  pass when it had no data to evaluate. It now correctly reports "no data",
  and the dashboard shows a distinct "no data" indicator instead of a false
  green tick.
- The comfort gate used for cutover evaluation was filtering on data that
  never matched, so it silently evaluated nothing for a given room.

### Changed
- Clarified the Engineering dashboard's flow-temperature labels and
  tooltips (deterministic, RL, and applied flow), and relabelled the HA
  flow-comparison chart's "Actual" trace to "Applied" for accuracy.
- The heat-pump mode-readback mismatch alarm now fires once per fault
  episode instead of repeating, with a matching recovery notice when it
  clears. Routine per-cycle diagnostics were moved out of the operator log.

## [1.6.7] — 2026-09-25

### Changed
- Swarm HTTP calls now use keep-alive connections, cutting connection and DNS
  overhead. Registry status is now checked every 5 minutes instead of every
  minute (the safety kill-switch check remains every 60 seconds, unchanged).

### Fixed
- A fallback outdoor temperature value could be written into history as if
  it were a real sensor reading; invalid (non-numeric) MQTT sensor values
  are now rejected instead of being used or stored.
- Room emitter type (underfloor heating, fan coil, radiator) is now
  correctly reported to the fleet — previously every room was reported as
  "radiator" regardless of its actual configuration.

## [1.6.6] — 2026-09-23

### Fixed
- On MQTT installs, the Home comfort panel now names the topic driving the
  setpoint instead of reporting "No entity configured". A configured topic
  with nothing published yet shows as unavailable rather than unbound.
- Antifrost, the shoulder shutdown threshold and overtemp protection are now
  reported correctly on MQTT installs instead of showing a misleading "no
  entity configured".

## [1.6.5] — 2026-09-21

### Fixed
- Setpoint edits now stick. Comfort, the antifrost and shoulder thresholds,
  and overtemp protection take effect immediately and survive a restart, on
  every driver. Previously a restart soon after an edit could revert it to
  the old value until the next cycle re-applied it.
- The four setpoint controls now show the new value within the round trip
  instead of holding the pre-edit number until the next cycle. A write the
  backend refuses is reverted on screen and flagged as an error rather than
  appearing to succeed.
- Where an external entity is bound, or the install has more than one heat
  source, these controls render read-only and name the source rather than
  offering an edit that something else would immediately overwrite.

## [1.6.4] — 2026-09-19

### Changed
- A setback is now only as deep as the flow temperature allows. A set-back
  room whose temperature shows heat bleeding in from a warmer occupied
  neighbour that is running saturated below its target has its setback
  reduced to one step above the room's temperature, then in 0.5 °C steps, at
  most one step per 30 minutes, while that neighbour stays saturated and
  warmer, and restored in 0.5 °C steps, at most one per hour, once it is
  satisfied; a cap ends with the setback period. No room is set back deeper
  than its measured heat-up rate can recover in half the unoccupied time,
  judged once at the start of the period and never from an assumed rate. A
  room recovering under optimum start no longer raises the flow setpoint —
  its recovery is paced by the schedule at the weather-compensated flow —
  and the slow-heat-up boost now judges the occupied rooms alone. Caps
  survive a restart.
- Historian page: text and boolean fields are labelled in the field picker,
  and a note under the chart names any field whose aggregation the backend
  substituted, with the value shown and the value asked for.

### Added
- Every optimum start is now scored. When a room reaches the target it was
  pre-heated for, QSH records how many minutes early (negative) or late
  (positive) it arrived, the lead time used and the heat-up rate the plan
  assumed. On the Historian page choose the measurement
  `qsh_recovery_arrival`, the field `arrival_offset_min`, a room and the
  30-day range to watch the start converge. A start that has not arrived two
  hours after the transition is recorded as not reached.
- Historian: the fields endpoint reports each field's type class
  (numeric / text / boolean).

### Fixed
- Historian: trends for non-numeric fields (`fabric_loss_basis`,
  `payload_json`, `saturation_active` and others) returned a binder error at
  the default `mean` aggregation, and were silently empty at `max`/`min`.
  The local store now derives the aggregation guard from the column type; on
  InfluxDB, a refused aggregation is retried once against the field types the
  server reports.
- Historian page: CSV export now quotes values, so a field containing a comma
  no longer shifts the remaining columns.

## [1.6.3] — 2026-09-16

### Changed
- Octopus electricity rates are now fetched once per half-hour settlement
  slot instead of once a minute. The one-minute floor is retained as the
  retry bound when a fetch fails, so a failing upstream is still retried
  promptly. The tariff panel's *stale* indicator can now appear during a
  sustained upstream outage, where previously it effectively could not —
  the flag is working, not newly broken.
- The default sans-serif font stack changes with Tailwind CSS 4.3.3, from
  `ui-sans-serif, system-ui, sans-serif, …` to `-apple-system,
  BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", "Noto Sans",
  Arial, sans-serif, …`. Text can render in a different face on some
  platforms. This is an upstream change: it stops CJK text ignoring the
  page's `lang` attribute on Windows.
- The web interface's build dependencies were updated. No user-visible
  behaviour changes beyond the font stack noted above.

### Fixed
- Octopus import, export and gas tariff codes are now re-resolved from the
  account's in-force agreement at each half-hour settlement slot, so a
  supplier switch is picked up without pressing Test Connection and without
  a restart; agreement selection now filters on the agreement window, so a
  future-dated agreement is no longer adopted early, and the change is
  annunciated. The resolved code is held in memory — `qsh.yaml` is not
  written, so the configured and running tariff can differ until the next
  Test Connection or restart.
- Saving the Tariff settings, or re-deploying from the setup wizard, without
  changing the Octopus API key no longer removes it from the configuration
  on installs that have already migrated to the per-fuel tariff blocks.
  Previously, a save that left the key untouched — because the web interface
  omits a field still carrying the redaction placeholder rather than
  re-submitting it — silently dropped that key from `qsh.yaml` on the second
  such save. On a Cosy heat pump the loss also switched heat-pump control
  from the Octopus API to the Home Assistant service path until the key was
  re-entered. No key that was typed in was ever lost — the drop applied only
  to a key left untouched.
- Intelligent Octopus Go tariffs re-issued by Octopus under `IOG-SMB` product
  codes are now priced. Those products publish a flat day rate and night rate
  instead of timed half-hourly rows, which QSH could not read at all: the
  tariff showed the configured fallback rate. QSH now builds the half-hour
  schedule itself from the pair and the tariff's 23:30-05:30 off-peak window.
  **Limit:** the smart-charge slots Octopus schedules outside that window are
  not visible on the direct API path and are priced at the day rate, so a
  charge that lands outside 23:30-05:30 is costed high; installs that need
  them should use the Home Assistant Octopus integration's rate entity, as
  before.
- When the account's in-force Octopus tariff moves to a product that
  publishes no standard unit rates — as Intelligent Octopus Go did on
  5 July 2026 under its `IOG-SMB` codes — the running tariff code is no
  longer replaced with one QSH cannot price, and Test Connection no longer
  persists one. The held code is kept, and the tariff panel raises an alarm
  naming both codes. `IOG-SMB` itself is priced from this release by the
  day/night change above, so the alarm now applies to a product QSH can read
  no rates from at all.
- The web interface's Tailwind CSS toolchain is now on a single version. The
  stylesheet was being built from a 4.3.3 source against a 4.2.2 compiler —
  an output matching neither version.

## [1.6.2] — 2026-09-14

### Added
- Rooms accept an optional display name, a label shown on the room pages;
  the room's configured name remains its identity and is unchanged by it.
  No existing configuration needs changing — the field is optional.
- Room pages now show a room's display name where one is set, and it can be
  set from Settings → Rooms. Engineering pages, the setup wizard and the
  historian's own records continue to show the configured room name.

### Changed
- Room settings saved from the web interface are now validated by the
  server before they are written, on the same rules as the room API.
- The web interface's build and test dependencies were updated. No
  user-visible behaviour changes.

### Fixed
- On an install whose history is kept in the built-in store, the start-up
  log no longer prints an InfluxDB address as though history were going
  there — it now says which backend is configured and labels the address
  as configuration, and the Historian line a few seconds later still names
  the sink that is actually recording.
- The shutdown line now says which backend was in use and reports how many
  rows the built-in store wrote, alongside the InfluxDB and mirror figures,
  each labelled; previously it reported one unlabelled total that counted
  InfluxDB writes only, so an install using the built-in store always read
  zero. Nothing needs changing on any install, and no data was ever
  missing — the rows were being written, the log was describing them
  wrongly.
- A measurement the built-in store has never written — for example the
  Forecast page's RL blend chart before it has ever run — now loads as an
  empty chart instead of a catalog-error banner, matching how it behaved
  under InfluxDB.
- The built-in store's read path now matches its sealed history to the live
  table by column name rather than by position, so adding a field no longer
  breaks reads of that measurement until the day seals, and a rebuilt or
  restored store can no longer silently swap two fields' values in a read.

## [1.6.1] — 2026-09-12

### Added
- The setup wizard has a Historian step, on Home Assistant and MQTT installs,
  that turns on the built-in store. It is off unless you turn it on, and on a
  re-run it keeps the historian settings you already have.
- The local store prints the memory limit and temporary directory it actually
  applied, plus the DuckDB version, once when it opens, so a configured value
  can be confirmed rather than assumed.
- The store status at `GET /api/historian/store` now reports the memory
  DuckDB's buffer manager is using and its limit, on every install and at any
  time; each history-migration pass also records the same figures once in the
  log.
- The SQL page can list the history migration's per-day comparisons as
  `qsdb_reconcile`, so a migration that is not finishing can be inspected
  directly.

### Changed
- Settings → Historian now turns the built-in store on or off and no longer
  asks for InfluxDB. On a system InfluxDB still records for, it offers one
  action: move the history to the built-in store. On a system whose move is
  paused it offers to resume it, and says how to finish a move whose InfluxDB
  is gone. A cut-over system that is recording nothing can be repaired with
  one button.
- The Historian and Statistics pages now send you to Settings → Historian when
  the historian is off, instead of to `qsh.yaml`.
- With `historian.backend: qsdb`, QSH no longer contacts InfluxDB by default
  unless `historian.store.shadow: true` is set. An install that set
  `backend: qsdb` by hand while a migration from InfluxDB was still running
  must also set `historian.store.shadow: true`, or it records nothing — the
  start-up line says so. The start-up line now says whether history is going
  to the built-in store or to InfluxDB, and why when nothing is recorded,
  including how to finish a move whose InfluxDB is gone.

### Fixed
- While the local store is copying history across from InfluxDB, the control
  loop no longer waits for it. A migration pass held the store for minutes at
  a time, and because the control cycle wrote its own readings through the
  same store, the cycle stretched with it — up to five minutes against a
  normal thirty seconds — and the Store page hung on "Loading" for the same
  period. The cycle now hands its readings over and carries on, so it keeps
  its normal interval and the Store page keeps answering throughout. If the
  store ever falls so far behind that its queue fills, the newest writes to
  the local copy are dropped rather than delaying the loop; they are counted
  and announced once, and until the local store takes over from InfluxDB,
  InfluxDB still receives everything.
- The history migration no longer stalls short of 100% on an install where a
  measurement has gone quiet — a DHW measurement retired by an earlier
  upgrade, or an alarm measurement on a system that has not raised an alarm
  for a while. A day was only treated as finished once that particular
  measurement wrote a row past midnight, so a measurement that had stopped
  writing left its last day unfinished for ever and the migration never
  completed. A day is now treated as finished when the store as a whole has a
  row past midnight. Installs that had stopped short of 100% will complete the
  migration on their own, and with `cutover: auto` — the shipped default —
  they will then switch over to the local store without intervention.
- The local store's memory budget now defaults to 2048 MiB rather than 512.
  512 was headroom rather than a measurement, and in the field it ran out:
  writes failed with the pool full. The budget stays configurable as
  `historian.store.memory_limit_mb` within [256, 4096], and an install on a
  memory-constrained box can set it lower.

## [1.6.0] — 2026-09-11

### Added
- **QSH now keeps its own copy of your history, alongside InfluxDB.** On the
  first start after this upgrade, an install with the historian enabled begins
  keeping a local copy of its history under `/data/qsdb`, pulls its existing
  history across from InfluxDB in the background, and switches its own reads
  to the local copy once every day has been checked against InfluxDB. Nothing
  is written to InfluxDB any differently until then, and nothing is lost at
  any point — InfluxDB has had everything all along. Disk growth is on the
  order of 285 MB a year.

  To stay on InfluxDB only, set `historian.store.shadow: false`. On an install
  that has not started copying, nothing is created. On one part-way through,
  the copying pauses where it is and picks up again if you remove the setting.

  Sealed days can optionally be copied out to a Home Assistant `/share/` or
  `/media/` mount, verified on arrival, with the local copy kept for a
  configurable window. An unreachable mount never blocks the control loop or a
  read — it is reported and worked around.
- **A new Store page**, in the sidebar next to Historian when engineering mode
  is on. It shows the migration's progress, what the store holds day by day,
  and a daily comparison against InfluxDB. It also carries storage and
  retention settings, a cutover control that names the current backend, the
  target and the unreconciled-day count before it sends anything, and a
  read-only SQL console for querying the store directly — capped, interrupted
  at 30 seconds, and unable to reach anything outside the store's own data.
- **Three new read-only historian endpoints** — `GET /api/historian/store`,
  `GET /api/historian/days` and `GET /api/historian/parity` — reporting store
  health and migration progress, the sealed-day list, and the daily parity
  reports. All three answer on an install with no store rather than failing.
- **An optional mirror to a second InfluxDB.** Once an install has switched to
  its local copy, `historian.mirror.influxdb` can feed a secondary InfluxDB so
  anything you have built on the first keeps working. Off by default, with its
  own counters, and it never affects the primary.

### Changed
- **The historian no longer stalls the control loop when InfluxDB is slow or
  unreachable.** Each request is now tried once instead of three times: an
  unreachable InfluxDB used to hold the loop for about ninety seconds every
  time the historian flushed — more than once a minute, and longer than the
  loop's own interval — and now holds it for thirty, with the loop recovering
  between flushes. Points lost to a failed write are counted and logged rather
  than retried. A configured mirror waits five seconds rather than ninety.
- **A much quieter operator log.** Four per-cycle log lines on the Home
  Assistant driver layer — request timings, valve stale-value fallbacks, mode
  readback mismatches and a missing supervisor token — no longer repeat every
  cycle. Each is now reported once when the condition starts and stays silent
  until it clears. On one reported install these accounted for the large
  majority of the operator log.

### Fixed
- **InfluxDB 2 is now supported.** The historian issued a database-create call
  unconditionally at start-up; against InfluxDB 2's compatibility API that call
  fails, and the failure silently disabled the historian even though the server
  had already answered successfully. It now confirms the database exists
  instead, while still failing safely if it genuinely does not. InfluxDB 1.x
  installs are unaffected. A server that accepts writes but offers no query API
  is now reported by name rather than as an opaque connection failure.
- **Optimum Start now works on installs running a Comfort Schedule night
  setback.** Recovery was being measured against the target in force at the
  time of the check rather than the one that would apply when occupancy
  resumed, so the shortfall never came out positive and recovery never
  started. Installs without a Comfort Schedule were not affected.
- **The local store's memory budget is now configurable and defaults higher**
  (`historian.store.memory_limit_mb`, default 512 MiB, accepted between 256 and
  4096). The old fixed budget was being used up by the store's own housekeeping
  before a night's copying could even start. The store also now records what
  was holding its memory at the start and end of every pass.
- **One failed write no longer stops a whole night's copying.** A single
  failing day used to abort the entire pass, turning one recoverable failure
  into a stall that never cleared on its own. The failing day is now skipped
  and the pass carries on; three failures in a row still stop it. A stalled
  install catches up by itself on the next pass, with no manual step.
- **A part-written day is no longer recorded as complete.** A write that ran
  out of memory partway through used to be treated as a success, leaving that
  day's progress permanently stuck and silently retried in full every night.
  Days are now written in bounded batches, a write that still falls short is
  raised and reported, and a day that wrote but has not yet matched its source
  row count is tracked rather than dropped.
- **A measurement that could not be read is no longer treated as empty.** A
  slow or unreachable InfluxDB could make the daily progress check conclude
  there was nothing left to copy and move the install onto its local store
  permanently, before that measurement had ever been copied. A failed read now
  counts as no progress, the switch-over waits for a read that actually
  succeeds, and a warning appears while a measurement cannot be read.
- **Empty days are no longer sealed.** A measurement that recorded nothing on a
  given day had that day written as an empty sealed day, which then latched a
  historian warning that could never clear. Such days are now left unsealed,
  and any already written are cleaned up automatically on the next start.
## [1.5.37] — 2026-08-31

### Added
- **Two new Home Assistant sensors, with nothing to set up.**
  `sensor.qsh_operating_state` reports what the system is doing right now and
  `sensor.qsh_heat_demand` reports how much heat the house is asking for, so
  you can build notifications and automations on them ahead of the heating
  season. Both appear on their own: on a Home Assistant install they are
  posted every cycle, and on an MQTT install they arrive as properly
  discovered entities alongside the topics you already have. The operating
  state is one of a fixed set of twelve values that will not change under
  your automations, with the readable description and whether the system is
  live or in shadow mode carried as attributes. Systems running in shadow
  mode publish these too, so an install that is only observing still tells
  you what it would be doing. All of it is on by default and can be turned
  off if you would rather not have it.

## [1.5.36] — 2026-08-30

### Changed
- **Temperature charts now scale to fit your data.** Previously every
  temperature chart started its axis at 0 degrees, so a house whose rooms all
  sit between 19 and 22 degrees rendered as an unreadable band squashed into
  the top of the plot. The all-room and per-room temperature charts, the Home
  flow-temperature chart and the engineering flow comparison now fit the axis
  to the readings on screen. The RL Reward chart also scales both ends, so
  negative rewards are no longer clipped off the bottom. Valve position,
  demand, RL loss and blend factor keep their zero baseline, because zero is
  the meaningful reference for those.

## [1.5.35] — 2026-08-29

### Added
- **Hand heat-source control to an automation.** A new MQTT topic lets a Demand
  Flexibility Service or Octopus Saving-Session automation lock the system to
  your boiler or your heat pump for the session, then hand it back to automatic
  on its own. Commands expire after a set time (four hours by default) so a
  stuck automation can never leave a source locked indefinitely, and a locked
  switch still respects your minimum run time.

### Fixed
- **Dual-source flapping under swinging export prices.** The choice between
  boiler and heat pump no longer flips back and forth when export prices swing
  in and out during a single period — for example, broken cloud over solar
  against a high Agile window. The system now decides on the cost it expects
  over the period rather than the price at that instant, and only switches when
  a saving has genuinely persisted.

## [1.5.34] — 2026-08-20

### Added
- **Predictive occupancy.** Rooms can now learn when you actually use them, and
  pull scheduled warm-up forward when a zone is likely to be occupied. The
  learner watches every zone that has an occupancy sensor from first boot and
  scores itself, but only acts on zones you opt in to, per room. It can only
  bring comfort forward — it never cuts it short. Each room shows its sensor
  type, whether prediction is licensed there, the hit / false-preheat /
  missed-arrival counters, and the next predicted window; a clock icon marks a
  room being held warm on a prediction.
- **Occupancy settings are now editable from the interface on both drivers.**
  Sensor type, predictive occupancy, debounce, fallback behaviour and watchdog
  timeout now appear identically on the Settings page and in the Wizard, on
  both Home Assistant and MQTT installs. Sensor type and predictive occupancy
  previously required hand-editing `qsh.yaml`; fallback behaviour and watchdog
  timeout were available on Home Assistant only, and none of the five appeared
  in the Wizard. Where a sensor class has not been set explicitly, the
  interface suggests one from the entity — as a text hint only, never applied
  automatically.

### Fixed
- **Scheduled pre-heat was being cancelled in rooms that have an occupancy
  sensor.** The schedule would promote a room to recovering, the sensor
  reading would evict it in the same cycle, and the re-setback pass undid the
  pre-heat — so scheduled optimum-start recovery worked only while the sensor
  was broken. This affected all four sensor modes. A room now stays in
  recovery against a validly-off sensor, while an occupied reading still
  confirms it.
- **Room settings could be silently discarded when saved through the rooms
  API.** Saving a room replaced its stored settings wholesale, dropping up to
  eleven settings that the endpoint did not itself declare. On MQTT installs
  this could clear a room's entire actuation wiring; it also dropped the
  per-zone occupancy settings, the per-zone away overrides and the TRV name.
- Entity lookups now report each entity's device class, so the Settings page
  can suggest an occupancy sensor type for an already-configured entity
  without running a fresh scan.

### Security
- Frontend build-tooling dependency updates: `undici` 7.28.0 to 7.29.0, and
  `js-yaml` 4.3.0 to 4.3.1. Both are development-only dependencies of the
  frontend toolchain — no shipped runtime code is affected.

## [1.5.32] — 2026-08-16

### Fixed
- The configured export rate was ignored. `Settings → Tariff → Fallback Rates →
  Export` had no effect, so exported solar surplus was priced at the import
  rate. Affects both Home Assistant and MQTT installs. The export rate is now
  read from the tariff settings as documented.
- Standalone (non-add-on) hand-authored configs: a top-level `export_rate:` key
  is no longer read — move the value to `fallback_rates.export`.

## [1.5.31] — 2026-08-13

### Added
- Away-mode recovery planning now uses daily forecast low temperatures on both
  Home Assistant and MQTT installs. MQTT installs gain forecast-aware away
  recovery for the first time, via an optional retained topic
  `<topic_prefix>/weather/forecast_daily` (see the MQTT forecast publisher
  guide). Forecast lows are matched to the actual arrival date; days beyond
  the forecast fall back to the current outdoor temperature.
- When away-depth optimisation runs without any forecast data, this is now
  reported once in the log rather than silently falling back.

### Fixed
- Away-recovery forecasts were fetched from a hardcoded `weather.home` entity,
  ignoring the configured forecast weather entity. Installs whose weather
  entity had a different name silently fell back to the current outdoor
  temperature when planning away recovery depth.

## [1.5.30] — 2026-07-28

### Changed
- **Breaking:** `control_enabled` must now be set to `true` as a YAML boolean to
  allow QSH to control your heating. Values like `1` or `"true"`, or a missing
  setting, now leave the add-on in shadow mode instead of being treated as
  enabled. If your configuration omits `control_enabled` or sets it to anything
  other than `true`/`false`, set it explicitly after upgrading. Toggles via Home
  Assistant, MQTT and the web UI are unaffected.
- MQTT dispatch and manual-override log messages are now reported once when a
  condition starts and once when it clears, rather than repeating every
  30 seconds. No control decisions change.

## [1.5.29] — 2026-07-25

### Added
- Optimum-start recovery planning now records a physical per-source shadow
  plan and a start/arrival census, including per-source heat-up observations
  on dual-source installs. No control behaviour changes.
- Hot-water recovery is now instrumented: per-room temperature droop is
  measured across each hot-water cycle, and recovery start/completion is
  reported with the affected rooms, measured droop, and exit reason.
- Write-suppression windows are now announced in the log: an event latches on
  the first dropped write and clears when the breaker closes, reporting how
  many writes were suppressed.

### Changed
- Hot-water recovery now targets rooms by measured droop with a capped boost,
  and exits when rooms recover, at the duration cap, or immediately when no
  deficit exists — replacing the fixed room list and the flow-temperature
  exit proxy.

### Fixed
- Summer mode no longer enters when the 12-hour forecast minimum already fails
  the exit threshold, suppressing an enter/exit churn cycle. An optional
  entry-margin setting widens the no-enter band.
- Control endpoints no longer report success for writes the circuit breaker
  suppressed: responses now carry the actual write outcome.

## [1.5.28] — 2026-07-22

### Added
- **Optimum start**: rooms scheduled to become occupied can now begin
  recovering ahead of the transition, pre-warming to the target instead of
  reacting after the schedule flips. A suppression threshold setting controls
  how close to target a room must be to skip the early start.
- MQTT installs now show whether min/max flow-temperature values are being
  supplied by an external controller, including a clear indicator when the
  external source is unavailable. Home Assistant installs are unchanged.
- MQTT installs now run the same room and heat-source configuration validation
  as Home Assistant installs, in warn-only mode: misconfigured topics, missing
  room temperature feeds, implausible efficiencies, and silent value coercions
  are reported at startup. No previously working configuration is rejected.
- Room learning now handles auxiliary heaters more robustly: an enabled
  auxiliary heater with no rated power no longer skews heat-loss learning, and
  a continuously running one resets that room to design priors rather than
  freezing a wrong estimate.
- Learning diagnostics extended: per-room rejection counters now cover the
  thermal-mass, solar, and emitter learning paths, and survive a restart.
- Extensive internal instrumentation added across sensor ingestion, tariff
  optimisation, and the learning system — signal freshness tracking,
  heat-attribution provenance (including discriminating hot-water reheat from
  space heating), and stale-data observability. All of it is record-only: no
  heating behaviour, learned parameters, or comfort outcomes change.

### Changed
- Internal cleanup: removed dead code across the codebase, shrinking the
  shipped image slightly. No functional impact.

## [1.5.27] — 2026-07-18

### Added
- Per-room learning diagnostics on the Engineering page: a room that is not
  learning now shows why, with per-room rejection counters covering every
  heat-loss observation candidate.
- Sensor cadence check: QSH measures each room sensor's reporting step and
  update rate, and tells you at setup (and continuously on the Engineering
  page) if a sensor cannot feed room learning as configured. Advisory only —
  it never blocks a deploy.
- Per-room learning reset on the Engineering page: re-seed a single room's
  learned parameters from its configured priors — after fixing a sensor or
  correcting room geometry — without touching any other room.
- Learned parameters in telemetry now carry a provenance marker
  distinguishing config-derived priors from genuinely learned values.
- Groundwork for event-driven room heat-loss learning (observe-only in this
  release; no behaviour change).

### Changed
- Per-room confidence badges now reflect that room's own accepted
  observations. Rooms that had never produced an observation previously
  showed Medium confidence; they now correctly show Low.

### Fixed
- Temperature steps of exactly 0.1 °C were rejected roughly half the time due
  to floating-point representation; rooms with 0.1 °C-resolution sensors now
  learn about twice as fast.
- Engineering-page confidence tooltips described a formula removed in an
  earlier release; they now describe the current model.

## [1.5.26] — 2026-07-16

### Changed
- The setup wizard now has a single Deploy button, and every reason a deploy can't go ahead — validation errors, config-safety checks, outstanding acknowledgements, or a network failure — is shown right at the button instead of being silently swallowed. Previously the button only reported success.

## [1.5.25] — 2026-07-15

### Added
- Heat source flow-temperature capability is now assertable per heat source
  rather than fixed per appliance type. Every heat source card gains capability
  inputs, so an appliance whose real flow range differs from its type default
  can be described accurately.

### Changed
- Flow limits outside a heat source's capability are now rejected when you save,
  in both Settings and the setup wizard, instead of being silently clamped or
  reverted at runtime. The wizard now shows the reason a deploy was rejected
  rather than failing without explanation.

### Fixed
- A momentary live COP reading can no longer re-price a heat source for a single
  cycle. Live COP is admitted only when the source is confirmed firing and the
  reading holds across a short quorum window; rejected readings are annunciated.
- A boolean MQTT payload no longer produces a false COP or power reading.
- Export surplus priced at import rates — because no live or operator-set export
  price was available — is now annunciated instead of passing silently.

## [1.5.24] — 2026-07-12

### Added
- Octopus export (outgoing) tariff support: QSH now reads and decodes your
  Octopus outgoing/export unit rates the same way it already handles import
  rates, over both Home Assistant and MQTT. If the Octopus API credentials are
  missing or rejected, an alarm is raised so the problem is visible rather than
  silent.

### Changed
- Faster thermal learning: the system now identifies heat-loss (U) and
  solar-gain characteristics during active heating periods as well as passive
  cooling, so the learned building model converges more quickly.
- MQTT control-topic diagnostics now distinguish an absent payload from an
  invalid one, making a misconfigured or unpublished control topic easier to
  identify.

### Fixed
- Home Assistant writes that fail are now tracked and managed by a write-outcome
  breaker with clear visibility, instead of being silently dropped; degradation
  handling is aware of which channel failed.
- Octopus API credentials now persist correctly across configuration saves. A
  save-time migration could previously strip stored credentials.

## [1.5.23] — 2026-07-05

### Added
- Measurement & Verification (M&V): QSH now continuously simulates what your
  system's original weather-compensation setup would have used and tracks the
  running energy, cost and comfort difference against what QSH actually
  delivered, giving an auditable savings figure per install. Available via new
  /api/mv and /api/mv/report endpoints (JSON or CSV), with an M&V plan template.
- Flow-control decisions are now recorded every cycle — which control priority
  won and what limited the flow — visible on the status API and in the
  historian, for clearer diagnostics and support.

### Changed
- Custom MQTT control topics (setpoint and control-enable) are now read from
  your actual configuration end-to-end, so writes and read-backs work correctly
  on installs using non-default topic names.

### Fixed
- Slow-publishing per-source price feeds over MQTT no longer expire between
  updates and fall back to a fixed default price — the cause of the system
  oscillating between heat sources in the evenings. Stale prices now hold their
  last valid value and are flagged.
- Fixed repeating historian write failures that could drop room data points when
  a room's target temperature landed on a whole number.

## [1.5.22] — 2026-07-04

### Fixed
- On dual-source systems, a standby heat pump's efficiency is now taken from
  your configured per-source efficiency rather than a generic estimate, so its
  running-cost score is no longer flattered while another source is active.
- A zero or negative fuel price on a combustion source (gas, LPG, oil) is now
  treated as implausible: the system holds the last valid price instead of
  switching to that source on a phantom "free heat" reading. Electricity sources
  still honour genuine zero/negative pricing (e.g. Octopus Agile).
- Boiler input-power readings on MQTT installs now briefly hold their last valid
  value and fall back to rated output when a reading drops out, eliminating the
  frequent "boiler input power absent" flapping and the short zero-energy /
  zero-cost metering gaps it caused.

### Changed
- The External Setpoints settings page on MQTT installs now shows the configured
  setpoint input topics and their status, with clearer copy, instead of a
  placeholder that looked like it was waiting for a binding UI.

## [1.5.21] — 2026-07-03

### Added
- Solar, battery and grid sensors are now supported over MQTT, with correct
  import/export sign handling for grid power and energy.
- Stored heat-pump efficiency (COP) is now honoured on MQTT installs, so the
  configured efficiency is preserved end-to-end rather than being re-derived.

### Changed
- Grid and battery settings in the UI are now decoupled, giving clearer,
  independent configuration of each.
- Improved TRV valve-offset learning using a settle time derived from the
  learned building thermal parameters, plus richer source-capability reporting.

## [1.5.20] — 2026-07-02

### Fixed
- Automatic heat-source selection no longer stays on the more expensive source
  when the cheaper source's saving sits just inside the switching dead-band.
  Sustained small savings now accumulate and trigger a switch, while the
  compressor minimum-run guard is preserved.

### Changed
- On multi-source systems, the heat pump's running cost now reflects the solar
  export you give up by running it, and boiler running costs include a
  circulator-pump penalty — so source selection reflects true marginal cost.
- The heat-source panel now shows the effective electricity price behind each
  decision and why it differs from your tariff (export-adjusted, boiler pump
  overhead).
- Total cost per heat source — running cost plus an amortised share of the
  standing charge — is now recorded to the historian to help answer whether a
  connection is worth keeping. Standing charges come from the Octopus API, or a
  configuration field for non-gas boilers (e.g. LPG tank rental).

## [1.5.19] — 2026-07-01

### Changed
- The learning heating controller can now train candidate policies that aim to
  beat the built-in baseline rather than just reproduce it. A new offline step
  requires each candidate to outperform the baseline across simulated seasons
  before it is ever given live control. The policy now also perceives the time
  of year and penalises summer and shoulder-season overshoot.
- The heat-source settings panel now shows the basis for each source's
  efficiency figure and warns when a configured efficiency value looks
  implausible.

## [1.5.18] — 2026-06-30

### Changed
- On multi-source systems, the heat pump now uses your electricity tariff as the
  authoritative source for its running cost and carbon intensity, and the
  source-selection panel shows matching cost and carbon figures.

### Fixed
- Hot-water (DHW) sensor assignments are no longer lost when a heat source is
  saved.

## [1.5.17] — 2026-06-29

### Added
- New Device Health page showing live data freshness per field, so you can see
  at a glance whether each sensor and source is reporting up-to-date values.
- Per-device battery state-of-charge entity setup in the wizard, so each battery
  can be assigned its own state-of-charge sensor.

### Changed
- Per-source flow temperature limits. On multi-source systems the heat pump and
  boiler flow-temperature caps are now enforced independently, and the operating
  flow setpoint is editable directly from the Home and Settings screens.

### Fixed
- Public image NumPy ABI coherence.
- Boot-crash fixes: battery-devices configuration and an optional-torch import
  path no longer prevent startup.

## [1.5.16] — 2026-06-28

### Added
- Swarm units now report a baseline learning-coverage status — whether the
  thermal model is qualified, still qualifying, has a measurement gap, or is in
  fault — to the coordinator, derived from how mature the heat-loss and
  passive-cooling learning is. This is the unit-side signal the coordinator's
  maturity gate consumes.
- Units now report building metadata — construction year, fabric class, and
  storey count — to the swarm, so the platform can derive the building's
  archetype from its configuration. A new wizard step captures construction
  year and fabric class.  Please update in settings under rooms or run the wizard.

## [1.5.15] — 2026-06-26

### Added
- The system now reads and displays its swarm admission status — whether it is
  registered, assigned to a coordinator, and which cohorts it belongs to — for
  operator and UI visibility. This is display-only and does not change how the
  unit publishes telemetry or joins the swarm.

## [1.5.14] — 2026-06-24

### Changed
- More accurate thermal-mass (C) confidence. Passive-cooling thermal-mass
  estimates are now judged against their own natural measurement scatter
  rather than the tighter heat-loss (U) reference, so a room's thermal-mass
  confidence is no longer under-reported.

## [1.5.13] — 2026-06-24

### Added
- Cooling awareness. An optional cooling-status sensor lets the system detect
  when air conditioning is active, suppressing thermal-model learning during
  cooling so summer A/C no longer corrupts the heating model, and surfacing an
  active-cooling banner on the Home screen.

## [1.5.12] — 2026-06-21

### Added
- Faster thermal-mass learning. The system now identifies each room's thermal
  mass from away-mode deep setbacks, recovery heat-up ramps, and active setback
  periods, in addition to passive cooling. On installs where passive cooling
  alone was slow to converge, this sharpens control accuracy sooner.
- Home Assistant installs can now drive live comfort setpoints from a
  PID-target entity, matching the parity MQTT installs already had.

### Changed
- MQTT shared-topic sensors now track freshness per field, distinguishing an
  absent value from a parse failure — a stale or missing key no longer masks a
  good reading on the same topic.
- Per-source fuel-cost resolution now behaves consistently across source types.

### Security
- Updated frontend dependencies to clear security advisories.

## [1.5.11] — 2026-06-20

### Added
- Multi-source installs can now feed live per-source running-cost and
  carbon-intensity signals into the economic source selector — via either MQTT
  topics or Home Assistant entities — so the system picks the cheapest or
  lowest-carbon heat source dynamically.
- MQTT control topics are now individually configurable, with per-topic JSON
  dot-path extraction for brokers that publish nested JSON payloads rather than
  a bare scalar value.

## [1.5.10] — 2026-06-19

### Fixed
- Fixed the Octopus hot-water demand signal on Octopus heat-pump installs. The
  heat-pump status query was being rejected by Octopus's API because of an
  incorrect field type, so scheduled hot-water cycles weren't detected. The
  query is now accepted and the live demand signal works as intended.

## [1.5.9] — 2026-06-18

### Added
- Octopus heat-pump installs can now take hot-water demand directly from the
  live Octopus signal. On a fully-configured Octopus install, scheduled DHW
  cycles are detected from the heat pump's own demand telemetry instead of the
  water-heater entity's operation mode, which never surfaced scheduled cycles.
  Enable it on Settings → Hot Water with the new "Octopus (reactive — live
  demand)" source; the water-heater entity is then used for tank temperature
  only.

### Fixed
- On Home Assistant installs with two heat sources, the failsafe now forces
  every non-active heat source off, preventing both sources from firing
  together during a safety action. This matches the protection the MQTT driver
  already had.

### Changed
- MQTT subscribe-only inputs (e.g. forecast) are now handled cleanly and kept
  out of the signal-quality monitor. Unrecognised input keys are logged once
  and skipped rather than being silently tracked as phantom fields.

## [1.5.8] — 2026-06-17

### Fixed
- On dual-source installs (e.g. heat pump alongside a boiler), the source
  selector no longer picks a source that is drivable but cannot be confirmed
  via power feedback. Each source is now checked for both a command path and
  a power-feedback slot before it can be selected.
- If the active heat source is commanded on but fails to respond within its
  readback window, the system now switches to the next available source
  rather than waiting out the full error interval with no heat.
- On MQTT installs, the actuation-mode topic was publishing the observed
  state rather than the commanded mode. This caused a self-fulfilling
  stuck-off loop where an idle heat pump would see itself commanded off,
  never fire, and stay off indefinitely. The correct command is now
  published.

## [1.5.6] — 2026-06-15

### Fixed
- On installs that pair a boiler with a heat pump, the low-flow safety
  lock no longer misreads a boiler's normal burner cycling as a fault. It
  previously could block the heat call; it now applies only while a heat
  pump is the active source. Boilers keep their dead-head bypass
  protection.
- Fixed a historian logging conflict on shadow-mode installs that was
  silently dropping data points on each write.

### Changed
- MQTT installs now log when the outdoor temperature falls back to a
  last-known or default value. Previously a missing outdoor-temperature
  mapping could pin the reading at 5°C and quietly push the system into
  winter-hold.

## [1.5.5] — 2026-06-15

### Changed
- On mixed-source installs (for example a boiler alongside a heat pump), the
  system now records the measured data — power and flow/return temperatures —
  from whichever heat source is actually running. System identification and the
  historian now reflect the active source rather than a fixed one.
- The unit self-suspension safety check (sensor–actuator coupling) is now
  source-agnostic: it evaluates the heat source currently in use, so it behaves
  correctly on installs that switch between sources.

## [1.5.4] — 2026-06-14

### Added
- Swarm units can now recognise when their own data has become
  unreliable — a sensor that no longer tracks its actuator, readings
  that collide with the learned model, or values outside physical
  limits — and voluntarily withdraw from the shared learning network so
  they don't pollute it for everyone else. This self-suspension is off
  by default. A status banner shows when a unit has suspended itself,
  and a unit is brought back into service automatically once it
  recovers.
- MQTT heat-source installs now read back the heat-source mode, bringing
  them to parity with direct installs.
- A heat source that stops responding to commands is now detected via a
  per-source response timeout with a dead-time gate, surfaced in
  Settings.

### Changed
- Short-cycle detection is now boost-aware and resets its cooldown
  correctly, reducing false short-cycle trips during a boost.

## [1.5.3] — 2026-06-12

### Added
- Property details — total floor area and number of bedrooms — can now
  be edited in Room Settings after the initial wizard, not just during
  first-time setup.
- The shoulder-season forecast horizon and the summer demand threshold
  are now editable in Thermal Settings.
- A room's emitter type is now editable in Room Settings, including a new
  "None" option for rooms that have no emitter. A no-emitter room
  correctly contributes zero heat output instead of a hidden default.

## [1.5.2] — 2026-06-11

### Added
- The active heat source is now published on a retained MQTT status
  topic, and a deselected source is explicitly switched off so no stale
  command lingers on its topic.

### ⚠️ Breaking
- Default per-source MQTT command topics now honour the configured topic
  prefix. Prefixed installs that relied on the old unprefixed default must
  re-point their subscriptions (qsh/heat_source/<slug>/command →
  <prefix>/heat_source/<slug>/command). Explicit command-topic overrides
  and unprefixed installs are unaffected.
- A primary heat source configured with both a flow-control topic and a
  mode topic now dispatches flow and mode to those per-source topics
  instead of the shared output topics. Re-point if you integrated against
  the shared topics.

### Changed
- On boiler + heat-pump installs, shoulder cycling now tracks the active
  source's minimum output — when the boiler is active it cycles against
  the boiler's floor instead of the heat pump's, preventing short-cycling.

## [1.5.1] — 2026-06-10

### Added
- Fixed-rate tariffs can now be set up directly in the wizard tariff
  step and the Settings tariff editor, with seeded defaults and
  consistent validation across both.
- Swarm telemetry carries additional unit-side heat-source fields
  (shadow mode).

### Changed
- Smarter heat-pump wind-down: when demand is satisfied and the
  commanded flow falls below return, the system coasts and intends
  off rather than holding heat.

### Fixed
- Boiler installs: per-source power is now routed correctly to cost
  tracking, with a clear notice when no boiler power sensor is
  configured.
- MQTT flow-control method persists for non-primary heat sources.
- No more false heat-pump trip learning or readback escalation during
  demand-satisfied wind-down.
- Timezone-naive MQTT weather forecasts are accepted, and forecasts
  received but unusable are surfaced instead of silently ignored.

## [1.5.0] — 2026-06-07

### ⚠️ Breaking change — qsh.yaml is strictly validated at startup
- QSH now refuses to start if `qsh.yaml` contains an unrecognised
  top-level section. On boot, any unknown top-level key is reported by
  name and the add-on stops:
  "Unrecognised top-level section(s) in qsh.yaml: [...]. Configure via
  the setup wizard / settings page."
  Action is required only if you hand-edit `qsh.yaml`: remove or correct
  any stray, renamed, or mistyped top-level section. Configurations
  produced by the Setup Wizard or Settings page are unaffected — every
  key they write is recognised — and legacy keys (`away`, `schedule`,
  `disclaimer_accepted`, …) remain tolerated. You can check a config
  without restarting using the built-in YAML validator, which reports
  the same issue non-fatally.

### Added
- Quantum Swarm fleet coordination (shadow mode): installs can
  contribute and receive learned thermal parameters through the swarm
  coordinator, with quarantine safeguards, per-channel consumption
  visibility, a master live-enable control, and a Swarm engineering page.
- Multi-source heating: flow and mode are routed dynamically to the
  active heat source (heat pump or boiler); capacity and minimum output
  are taken from the active source.

### Changed
- SCOP heating/hot-water split now uses the hot-water-active tag filter
  for cleaner attribution (retires the legacy `qsh_dhw` measurement).

### Fixed
- Hot-water active state is held through brief heat-source comms loss
  instead of dropping out.
- SCOP numerator/denominator point-set asymmetry corrected.
- Forecast hourly-grid guard and tariff fallback-rate log hygiene.

## [1.4.10] — 2026-05-25

### Fixed
- Summer mode exit predicate decoupled from pre-charge
  `upcoming_cold` flag, which was tripping on routine UK diurnal
  forecast swings and exiting summer mode within minutes of every
  entry on warm days. Exit condition 3 now uses an absolute-minimum
  predicate on the 12-hour forecast minimum against a new
  configurable threshold `summer.exit_forecast_min_c` (default 8°C).

## [1.4.9] — 2026-05-24

### Added
- Comfort-temperature writeback round-trip verification: after a
  setpoint write the value is read back from the bus and a mismatch
  raises an operator-surface event rather than failing silently.
- Comfort-schedule diagnostic surface on the Home page: shows the
  cause of the current setpoint (schedule slot, default fallback,
  manual override, away mode) with tooltip explanations and glossary.

### Changed
- Forecast commissioning interlock startup WARNING reformatted from
  dot-notation to inline YAML blocks for readability when operators
  paste it into their configuration.

### Fixed
- Octopus public gas-rate endpoints no longer send Basic-Auth. The
  public endpoints reject Basic-Auth and were occasionally returning
  401, breaking gas-rate refresh on installs without an Octopus
  account configured.

## [1.4.8] — 2026-05-23

### Added
- Weather Forecast Topic field in the MQTT wizard sensors
  step, so installs using an external MQTT-based forecast
  publisher can configure the topic in the wizard rather than
  hand-editing YAML.
- One-shot first-payload confirmation event for the MQTT
  forecast provider — when the first valid forecast payload
  arrives, an operator-visible event records the summary, so
  commissioning is observable.

### Fixed
- Forecast commissioning interlock: the system now warns at
  startup if the weather-forecast feature is enabled but no
  provider is configured, instead of silently doing nothing.
  Catches a silent-failure mode on MQTT installs where the
  forecast feature was switched on but the source topic was
  never set. The CLI validator and the wizard validation now
  surface the same warning so the problem is caught at
  config-write time as well as runtime.

## [1.4.7] — 2026-05-22

### Added
- New fleet telemetry pipeline: a persistent local queue and HTTP
  publisher that emit regular state snapshots (every 15 minutes)
  and event-driven disturbance reports. When enabled, the previous
  daily-batch telemetry path is gated off so an install runs
  exactly one of the two.
- Daily parameter outbound and inbound prior cache wired in as
  foundation for cross-install learning. Inbound values surface
  with explicit freshness state so consumers can distinguish
  fresh data from cached fallbacks.
- Composite confidence indicator computed every cycle, combining
  how well the system has learned this building's thermal
  characteristics (per-room maturity) with how many sensors are
  currently reporting fresh readings. Included in outbound
  telemetry.

### Changed
- Home page schedule status display rewritten. The sub-line now
  always renders when a comfort schedule is active and clearly
  distinguishes four states: schedule active and converged,
  schedule active with rooms diverging from target, schedule
  inactive, and schedule active with every room individually
  overridden. Replaces the previous divergence-only sub-line,
  which could be mistaken for the schedule not firing at all when
  every room had a manual override.

## [1.4.6] — 2026-05-22

### Added
- Allostatic load surface: cumulative thermal-stress indicator
  tracking how hard the heating system is working over time.
  Visible in the historian and surfaced via the API; raises an
  alarm when sustained load exceeds threshold.
- Source selection now consults a per-fuel rate map when scoring
  configured heat sources — pricing for each fuel type is
  considered independently rather than via a single composite
  rate.
- Hot water configuration values defined in your YAML config now
  flow through to runtime, so HW behaviour is configurable
  end-to-end without code changes.

### Changed
- Energy controller updated to consume the per-fuel rate map for
  source scoring decisions.
- Cascade and flow controllers now consider sustained allostatic
  load when choosing setpoints, behaving more conservatively under
  prolonged stress.

## [1.4.5] — 2026-05-20

### Added
- Home page: "Effective X.X°C — N of M rooms overridden" sub-line
  appears beneath the "At Comfort" badge during comfort-schedule
  windows, when one or more rooms have diverged from the commanded
  comfort target.
- Settings page surfaces the last permanent telemetry-push failure
  with the server's rejection reason, instead of only showing that
  a push failed.
- Source selection now considers the active tariff window when
  choosing between configured heat sources.

### Changed
- Hot water source detection unified across heating modes for more
  consistent behaviour on Home Assistant installs.
- Live page updates render faster — eliminated a per-cycle render
  cascade across the Live subtree.
- Schedule resolvers now treat times as explicit timezone-aware
  values, eliminating DST-transition ambiguity.

### Fixed
- Comfort schedules now propagate correctly to all rooms on MQTT
  installs, even when individual rooms have persisted thermostat
  targets. Rooms with a deliberate per-room override continue to
  be respected.
- Tooltips no longer clip at the right or bottom screen edges.

## [1.4.4] — 2026-05-18

### Added
- Boiler input power readings flow through Home Assistant and MQTT
  drivers for per-source energy tracking on gas boiler installs

### Changed
- Counterfactual recommendations engine now active in production
  (Docker image grows ~30–40 MB on both arches to bundle scipy)

### Fixed
- Mode arbiter no longer forces continuous HP run when demand is
  below the heat pump's minimum modulation point — eliminates
  night-time overshoot of comfort targets
- Mode write readback alarm threshold now scales with the configured
  debounce window instead of firing prematurely on tight write
  budgets

## [1.4.3] — 2026-05-17

### Added
- GSHP (ground-source heat pump) as a heat source type, with full
  wizard, settings, and telemetry support
- Per-source energy and cost bucketing for multi-source installs
- TopicPicker now supports fuel/carbon entity fields with JSON
  payload extraction

### Changed
- Mobile-optimised forecast page (375px portrait)

## [1.4.2] — 2026-05-16

### Fixed
- Dual heat source acquisition pipeline: per-source sensor selector,
  MQTT placeholder differentiation, duplicate-topic PATCH guard
- Wizard per-source sensor tab routing for multi-heat-source configs

## [1.4.1] — 2026-05-16

### Added
- Multi-heat-source wizard + Settings editor — plural `heat_sources`
  array with per-source carbon factor (BEIS defaults as placeholders
  for gas/LPG/oil), max source count enforced via `MAX_HEAT_SOURCES`,
  plural-first hydration through validate/deploy/scan-MQTT
- HTTP 400 short-circuit in `/api/wizard/deploy` when `heat_sources`
  list is empty

### Changed
- Mobile sidebar scrollable with pinned header/footer —
  `flex-1 min-h-0 overflow-y-auto overscroll-contain` on nav,
  `shrink-0` on logo and section footer
- History seed window widened from 24 h to 168 h
  (`SEED_WINDOW_HOURS = (MAX_ENTRIES * 30) // 3600`),
  derived from deque capacity × cycle period to fail loudly on drift
- Engineering RL chart titles drop "(48h)" suffix that misrepresented
  the actual rolling window

### Fixed
- First-cycle seed ordering: historian seed completes before the first
  cycle history append, preventing the seeded cycle from being evicted
  from the buffer
- Wizard setup-mode redirect tightened — `App.setup-mode-routing.test`
  covers the case where config retains placeholder markers on restart

## [1.4.0] — 2026-05-15

Major feature release. 132 commits since 1.3.7. Headline work is the
DFAN (Dynamic Forecast-Aware Network) forecast tranche, the forecast
subsystem refactor, multi-emitter direct-TRV zone support, manual
override at the dispatch layer, and hybrid HP+boiler heat-source
handover.

### Added — DFAN forecast-aware control
- Forecast context, master-enable, confidence primitives
- Forecast scalars + per-room dicts
- Forecast predictor + drift detector, relocated to `qsh/projection/` to
  satisfy the production-code import-graph constraint
- Forecast history + reconciliation
- Counterfactual + RL evaluation infrastructure
- DFAN alarms A + B as notifications (not protective trips)
- RecoveryScheduler forecast-aware short-circuit
- ShoulderController forecast-aware shutdown bias
- TariffOptimiser forecast-load qualifier detection
  + qualifier→sweep wiring
- ValveController solar attenuation, post-dissipation, TRV-setpoint-only
- FlowController forecast-aware setpoint relaxation
- RL observation vector + state-dim coupled reset
- RL single-writer migration + composition unification
- DFAN forecast WebUX backend foundation
- DFAN forecast frontend types + 5 hooks
- DFAN forecast frontend components
- DFAN forecast page composition + routing
- DFAN forecast shared helpers
- ShoulderController forecast-aware restart bias
- API: DFAN forecast carriers in WebSocket envelope

### Added — Forecast subsystem refactor
- ForecastProvider Protocol seam
- HAForecastProvider + FailureTracker
- MQTTForecastProvider + topic schema + config wiring
- ForecastController migration + pure parse/compute/state +
  MockForecastProvider
- Defect 1 persistence fix + legacy WeatherForecaster deletion
- Public-beta UX cleanup
- Section renumber + tooltips + HelpTip + t_indoor guard
- Sysid+forecast: solar capacity observer + API exposure
- Projection: kWp + time-base unit fix at three rate functions

### Added — Multi-emitter direct TRV zones
- HA driver fan-out
- MQTT driver fan-out
- Per-emitter valve-position read-side fan-out — HA and MQTT
- CycleSnapshot per-emitter field + `qsh_emitter` historian measurement
- UI: per-emitter display in RoomDetail + MQTT list editor + Historian
  emitter filter

### Added — Manual override (PCS7 AUTO/MANUAL parity)
- Manual-state foundation + HA driver intercept at the direct-TRV
  dispatch layer
- MQTT driver MANUAL override parity
- `/api/manual` REST + `CycleSnapshot.manual_state`
- Engineering Valves page + MANUAL badge/strip

### Added — Hybrid HP+boiler heat source
- Per-source heat-source dispatch on HA and MQTT
- Source-selection surfaced in Settings and Home banner
- Hybrid HP+boiler handover integration tests + owner smoke harness

### Added — EventAnnunciator migration
- EventAnnunciator service and Controller shims
- Pipeline migration
- Drivers migration
- Utility modules migration
- Remove deprecated primitives + final measurement

### Added — Other
- Vendor write-budget knob — backend, frontend + wizard UI
- DHW signal inputs consolidated under Settings → Hot Water
- Engineering page section and column tooltips
- SCOP CH sparkline via `hw_active` tag filter
- Building 3D layout: lift 2-floor cap
- Live View canvas COP gated on `performance.source`

### Fixed
- Octopus tariff: gas prefix gate strips rate-class + accepts current
  SILVER family
- Octopus tariff: gate routing on `hp_euid`, not tariff key
- HA driver: `heating_entity` / `trv_entity` list-form contract
- HA driver: type-guard `heating_entity` at three layers
- HA driver: restore legacy heating-entity fallback for declared-stems
  case
- MQTT driver: first-fresh valve aggregation with last-winner recovery
- Frontend: DFAN Master Enable toggle URL
- Settings: TRV Name field clearable; hidden for multi-emitter zones
- None-mode: inject inferred-open valve fraction at call sites
- Guard scipy import + flip `from_dict` `step_source` default
- Historian COP write — live-source gate
- Forecast logging — unavailable edge-detect (HA + MQTT parity)

### Release-pipeline
- Ship `qsh.forecast` and `qsh.forecast.providers` as packages (operational
  hotfix during 1.4.0 release execution — submodule-compile-list,
  release-sync, check_import_integrity, Dockerfile.public smoke test
  all updated to mirror the existing pattern for occupancy / pipeline /
  projection / tariff package shipping)

## [1.3.6] — 2026-05-08

### Fixed
- Octopus tariff: open-ended slot handling for fixed-rate tariffs and
  indefinite `valid_to`. Resolves "empty tariff" symptom on
  installs where slots return without a bounded end timestamp.
- Cost controller midnight rollover: defensive cap and UTC-explicit
  gate. Catches `cycles_total_today` overruns observed in fleet
  telemetry where the date-change gate failed to fire on some installs.
  **Operator note (TZ migration):** on first cycle after upgrade, BST
  installs whose service was last running between 23:00 and 00:00 BST
  will see a single spurious "midnight rollover (date-change)" log and
  a partial-day `cost_yesterday_p`. One-shot, self-corrects within 24 h.
- Cost-per-degree-hour now nulled below 0.05 deg-h denominator instead of
  emitting noise-dominated values.
- Daily COP now nulled when integrated performance is config-sourced
  (boiler always; HP in persistent fallback). Gas-boiler installs no longer
  echo η_config back as if it were a learned COP.

### Added
- Telemetry recognises server-side revocation (`PushOutcome.REVOKED`) and
  stops pushing once flagged. Cleared automatically on successful
  re-registration (e.g. wizard re-run). Exposed via
  `/api/status.telemetry_revoked` for UI surfacing. Forwards-compatible
  with current fleet collector (no behavioural change until Worker
  companion ships).

## [1.3.5] — 2026-05-07

### Added
- SCOP page with mode-resolved CoP/SCOP tracking (separate hot water and central heating efficiency)
- Config snapshots with manual revert from Settings

### Fixed
- HelpTip: portal-rendered and viewport-clamped (no more clipping at panel edges)

## [1.3.4] — 2026-05-07

### Changed
- Octopus Cosy: multi-zone HP entity regex coverage and init-failure visibility

## [1.3.3] — 2026-05-07

### Changed
- Octopus Cosy: account-number resolver fallback and wizard provider validation
- Octopus Cosy: electricity REST fallback cascade and refresh-path resilience

## [1.3.2] — 2026-05-06

### Changed
- Octopus Cosy: HP API communication hardening (flow-temperature clamp, new-schema api_key)

### Added
- Diagnostics: read-only control-method status badge

## [1.3.1] — 2026-05-06

### Added
- Zones: auxiliary output (per-zone)
- Zones: fixed setpoint available for no-control zones
- Tariff: optimiser

### Changed
- Tariff: improvements

## [1.3.0] — 2026-05-03

### Changed
- Tariff: rework with support for EDF and Gas dynamic tariffs
- Config: zones with no temperature sensor are now supported

### Fixed
- Telemetry: retry improvements

## [1.2.15] — 2026-05-01

### Fixed
- App restart hardening
- Wizard improvements

## [1.2.14] — 2026-04-30

### Fixed
- Wizard: restart issue and improved entity scan

## [1.2.13] — 2026-04-29

### Fixed
- HW active fixes
- Empty default + whitespace fix

## [1.2.12] — 2026-04-28

### Fixed
- MQTT: sensor config backfill
- Wizard: scan feedback, mandatory-point marker, and progress-bar fix
- Crash: incompatible-config fix

## [1.2.11] — 2026-04-28

### Fixed
- Setup Mode: white-screen crash on first boot resolved.

### Changed
- UX: heating indication is suppressed when the heat source is not on.

## [1.2.10] — 2026-04-27

### Fixed
- MQTT driver now correctly parses heat-source telemetry from string-typed JSON payloads.

## [1.2.9] — 2026-04-27

### Fixed
- Wizard: stop config being erased on deploy
- Data Sharing: link to policy corrected

### Changed
- Web UX: assorted UI improvements

## [1.2.8.1] — 2026-04-27

### Fixed
- Complete fix for the cold crash caused in v1.2.7.

## [1.2.8] — 26 April 2026

### Fixed
- Restore `qsh.config_io` module to the public Docker image. v1.2.7 lifted
  YAML atomic-write helpers into a new shared module
  but did not add the module to `scripts/release/submodule-compile-list.txt`,
  so it shipped as neither source nor compiled `.so`. Three import sites
  (`qsh/api/routes/config.py:19`, `qsh/main.py:328`, `qsh/telemetry.py:475`)
  failed at first-boot with `ModuleNotFoundError`. Public issue #38.

<!-- v1.2.0 through v1.2.7 were tagged but their CHANGELOG entries were not maintained; backfill tracked under Governance Ledger Entry 017 open item 3. -->

## [1.1.4] — 2026-04-12

### Fixed
- Align all state persistence paths to use `/config/` as primary location with `/data/`
  as fallback. Previously, state loaders were hardcoded to `/data/` while backup/restore
  wrote to `/config/` on fresh installs, causing restored state to be ignored and
  overwritten with empty priors. This broke alpha-to-beta migration and caused loss of
  accumulated sysid learning (U, C, solar parameters), RL model weights, schedules,
  and pipeline state on every add-on reinstall.
- Add `qsh/paths.py` utility module centralising the `/config/`-first, `/data/`-fallback
  search pattern already used by `schedule_store.py`.
- Affected files: `sysid.py`, `main.py`, `rl_model.py`, `balancing.py`, `telemetry.py`,
  `api/routes/away.py`, `hw_aware.py`, `pipeline/__init__.py`.
- Back-port `__main__.py` entrypoint shim, `image` field in `config.json`, and `run.sh`
  fix from public repo to private repo (source of truth). These originated on
  the public repo and were regressed by the v1.1.4 release sync.
- Add a guard to `release-sync.sh` to hard-fail if `config.json` is missing the
  `image` field after copy.
