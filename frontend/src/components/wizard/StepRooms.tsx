import { useState } from 'react'
import { Plus, Trash2, Search, Loader2 } from 'lucide-react'
import { EntityPicker } from './EntityPicker'
import { TopicPicker } from './TopicPicker'
import { TopicDiscoveryPanel } from './TopicDiscoveryPanel'
import { OccupancyFields } from '../OccupancyFields'
import { TRV_LIMITS, WINDOW, WINDOW_MQTT } from '../../lib/helpText'
import { limitFromInput, limitsNotice, limitToInput } from '../../lib/trvSetpointLimits'
import { HelpTip } from '../HelpTip'
import { windowInvert, windowJsonPath, windowTopic, writeWindowTopic } from '../../lib/mqttWindowTopic'
import { readbackJsonPath, readbackTopic, readbackTopics } from '../../lib/mqttTrvReadback'
import { WindowInferenceChooser } from '../WindowInferenceChooser'
import { selectedInferenceMode, writeInferenceMode } from '../../lib/windowSettings'
import { useRoomEntityScan } from '../../hooks/useEntityScan'
import { topicsOf } from '../../lib/topicList'
import { FACING_OPTIONS, type PropertyYaml, type RoomConfigYaml, type RoomMqttTopicValue, type MqttConfig, type MqttTopicCandidate, type QshConfigYaml, type BatteryDeviceYaml } from '../../types/config'

/** Mirrors AREA_RECONCILIATION_TOLERANCE in qsh/api/routes/wizard.py — used
 *  only to colour the live readout; the backend rule is authoritative. */
const AREA_TOLERANCE = 0.25

// INSTRUCTION-373B — battery-eligible device entities of a rooms map as
// (device, room) pairs: each TRV-per-emitter, the temperature sensor, and the
// occupancy sensor. heating_entity is excluded (wired/mains). De-duped by
// device so the rebuild visits each device once (uniqueness guarantee).
function batteryDeviceRoomPairs(
  rooms: Record<string, RoomConfigYaml>,
): { device: string; room: string }[] {
  const out: { device: string; room: string }[] = []
  const seen = new Set<string>()
  const push = (device: string | undefined, room: string) => {
    if (!device || seen.has(device)) return
    seen.add(device)
    out.push({ device, room })
  }
  for (const [name, room] of Object.entries(rooms)) {
    const trvs = Array.isArray(room.trv_entity)
      ? room.trv_entity
      : room.trv_entity
        ? [room.trv_entity]
        : []
    for (const t of trvs) push(t, name)
    push(room.independent_sensor, name)
    push(room.occupancy_sensor, name)
  }
  return out
}

// INSTRUCTION-373B — the single normative write-discipline algorithm (see
// §"Declared structure"): rebuild battery_devices as the union, over all rooms,
// of {device, battery_entity, room} for every CURRENT device entity that has a
// non-empty battery assigned. Unique by device; orphaned entries (from device
// renames/removals) excluded — the prune is this rebuild's effect.
function rebuildBatteryDevices(
  rooms: Record<string, RoomConfigYaml>,
  working: BatteryDeviceYaml[],
): BatteryDeviceYaml[] {
  const byDevice = new Map(working.map((b) => [b.device, b]))
  const out: BatteryDeviceYaml[] = []
  for (const { device, room } of batteryDeviceRoomPairs(rooms)) {
    const entry = byDevice.get(device)
    if (entry && entry.battery_entity && entry.battery_entity.trim()) {
      out.push({ device, battery_entity: entry.battery_entity, room })
    }
  }
  return out
}

interface StepRoomsProps {
  config: Partial<QshConfigYaml>
  onUpdate: (section: string, data: unknown) => void
}

/** INSTRUCTION-581 — a setpoint list of two or more topics is edited in
 *  Settings. The wizard shows the list read-only so that an edit here cannot
 *  collapse it to one topic. */
function MultiTopicNote({ label, topics, testId }: { label: string; topics: string[]; testId: string }) {
  return (
    <div data-testid={testId}>
      <label className="block text-sm font-medium text-[var(--text)] mb-1">{label}</label>
      <p className="px-3 py-2 rounded-lg border border-[var(--border)] bg-[var(--bg)] text-xs text-[var(--text-muted)]">
        Topics set: {topics.join(', ')}. Change this list in Settings.
      </p>
    </div>
  )
}

export function StepRooms({ config, onUpdate }: StepRoomsProps) {
  const rooms = config.rooms ?? ({} as Record<string, RoomConfigYaml>)
  const [newName, setNewName] = useState('')
  const [editingRoom, setEditingRoom] = useState<string | null>(null)
  const {
    roomCandidates,
    loading: scanLoading,
    scanRoom,
    lastScanByRoom,
    loadingByRoom,
    errorByRoom,
  } = useRoomEntityScan()
  const isMqtt = config.driver === 'mqtt'
  const mqtt: MqttConfig = (config.mqtt as MqttConfig) || { broker: '', port: 1883, inputs: {} }
  const [mqttScanResults, setMqttScanResults] = useState<MqttTopicCandidate[]>([])

  // INSTRUCTION-324 — property ground truth, captured before the rooms.
  const property: PropertyYaml = (config.property as PropertyYaml) ?? {}
  const sumRoomArea = Object.values(rooms).reduce(
    (total, room) => total + (room.area_m2 || 0),
    0
  )
  const declaredArea = property.total_floor_area_m2
  const areaGapPct =
    declaredArea && declaredArea > 0
      ? Math.abs(sumRoomArea - declaredArea) / declaredArea
      : null

  const updateProperty = (changes: Partial<PropertyYaml>) => {
    onUpdate('property', { ...property, ...changes })
  }

  // INSTRUCTION-373B — per-device battery SoC entry (top-level flat list).
  const batteryDevices = config.battery_devices ?? []

  /** Display projection: the battery entity for a device in a room, or ''. */
  const batteryFor = (device: string, room: string): string =>
    batteryDevices.find((b) => b.device === device && b.room === room)
      ?.battery_entity ?? ''

  /** Upsert-by-device, then rebuild over the current rooms so the stored list
   *  is unique and orphan-free at write time (§"Declared structure"). Clearing
   *  the battery removes the entry. */
  const setBatteryFor = (device: string, room: string, value: string) => {
    const working = batteryDevices.filter((b) => b.device !== device)
    if (value && value.trim()) {
      working.push({ device, battery_entity: value, room })
    }
    onUpdate('battery_devices', rebuildBatteryDevices(rooms, working))
  }

  const addRoom = () => {
    const name = newName.trim().toLowerCase().replace(/\s+/g, '_')
    if (!name || rooms[name]) return
    const newRooms = {
      ...rooms,
      // emitter_type seeded explicitly (INSTRUCTION-324): the truth gate
      // requires it per room, and the select below displays exactly what
      // will be deployed — a visible default, never a silent one.
      [name]: { area_m2: 15, facing: 'interior', ceiling_m: 2.4, emitter_type: 'radiator' as const },
    }
    onUpdate('rooms', newRooms)
    setNewName('')
    setEditingRoom(name)
  }

  const updateRoom = (roomName: string, changes: Partial<RoomConfigYaml>) => {
    const updated = { ...rooms[roomName], ...changes }
    onUpdate('rooms', { ...rooms, [roomName]: updated })
  }

  const deleteRoom = (roomName: string) => {
    const rest = { ...rooms }
    delete rest[roomName]
    onUpdate('rooms', rest)
    if (editingRoom === roomName) setEditingRoom(null)
  }

  /** Get the primary TRV entity (first element if array). */
  const getPrimaryTrv = (room: RoomConfigYaml): string => {
    const trv = room.trv_entity
    if (!trv) return ''
    return Array.isArray(trv) ? trv[0] || '' : trv
  }

  /** Get additional TRV entities (2nd+ elements). */
  const getExtraTrvs = (room: RoomConfigYaml): string[] => {
    const trv = room.trv_entity
    if (!trv || !Array.isArray(trv)) return []
    return trv.slice(1)
  }

  /** Update TRV entity at a specific index. */
  const updateTrvAt = (roomName: string, index: number, value: string) => {
    const room = rooms[roomName]
    const current = room.trv_entity
    let arr: string[]
    if (!current) {
      arr = []
    } else if (Array.isArray(current)) {
      arr = [...current]
    } else {
      arr = [current]
    }

    if (value) {
      arr[index] = value
    } else {
      arr.splice(index, 1)
    }

    // Normalise: single-element array → string, empty → undefined
    const normalised = arr.length === 0 ? undefined : arr.length === 1 ? arr[0] : arr

    const changes: Partial<RoomConfigYaml> = { trv_entity: normalised }
    if (normalised) {
      changes.control_mode = room.control_mode || 'indirect'
    } else {
      changes.control_mode = 'none'
    }
    updateRoom(roomName, changes)
  }

  // INSTRUCTION-231D — heating_entity multi-emitter helpers. Mirror the
  // trv_entity helpers above with the V2 MEDIUM-1 unified pad-and-set
  // pattern. The wizard's updateTrvAt sets control_mode = 'indirect' on
  // first TRV addition; the heating helpers do NOT replicate this — a
  // heating entity declaration is informational and does not imply a
  // control-mode change.

  /** Get the primary heating entity (first element if array). */
  const getPrimaryHeating = (room: RoomConfigYaml): string => {
    const he = room.heating_entity
    if (!he) return ''
    return Array.isArray(he) ? he[0] || '' : he
  }

  /** Get additional heating entities (2nd+ elements). */
  const getExtraHeatings = (room: RoomConfigYaml): string[] => {
    const he = room.heating_entity
    if (!he || !Array.isArray(he)) return []
    return he.slice(1)
  }

  /** Update one heating_entity slot at the given index.
   *  V2 MEDIUM-1 fix: unified pad-and-set pattern handles scalar, array,
   *  and undefined input shapes uniformly. */
  const updateHeatingAt = (roomName: string, index: number, value: string) => {
    const room = rooms[roomName]
    const current = room.heating_entity
    let arr: string[]
    if (!current) arr = []
    else if (Array.isArray(current)) arr = [...current]
    else arr = [current]
    while (arr.length <= index) arr.push('')
    arr[index] = value
    while (arr.length > 0 && arr[arr.length - 1] === '') arr.pop()
    const normalised =
      arr.length === 0 ? undefined : arr.length === 1 ? arr[0] : arr
    updateRoom(roomName, { heating_entity: normalised })
  }

  /** Atomic paired add — single updateRoom call that extends both
   *  trv_entity and heating_entity lists. The wizard reads `rooms` from
   *  the parent prop; calling separate trv-add + heating-add back-to-back
   *  would each see the stale parent-prop state (parent component
   *  doesn't re-render synchronously between calls). Combining into a
   *  single updateRoom avoids the race entirely. */
  const addEmitterSlot = (roomName: string) => {
    const room = rooms[roomName]
    const trvCurrent = room.trv_entity
    const heCurrent = room.heating_entity
    const trvArr = !trvCurrent
      ? ['', '']
      : Array.isArray(trvCurrent)
        ? [...trvCurrent, '']
        : [trvCurrent, '']
    const heArr = !heCurrent
      ? ['', '']
      : Array.isArray(heCurrent)
        ? [...heCurrent, '']
        : [heCurrent, '']
    updateRoom(roomName, { trv_entity: trvArr, heating_entity: heArr })
  }

  /** Remove the emitter row at the given index (paired removal of both
   *  trv and heating slots simultaneously). */
  const removeEmitterSlot = (roomName: string, index: number) => {
    const room = rooms[roomName]
    const trvCurrent = room.trv_entity
    const heCurrent = room.heating_entity

    const trvArr = !trvCurrent
      ? []
      : Array.isArray(trvCurrent)
        ? [...trvCurrent]
        : [trvCurrent]
    const heArr = !heCurrent
      ? []
      : Array.isArray(heCurrent)
        ? [...heCurrent]
        : [heCurrent]

    if (index < trvArr.length) trvArr.splice(index, 1)
    if (index < heArr.length) heArr.splice(index, 1)

    while (trvArr.length > 0 && trvArr[trvArr.length - 1] === '') trvArr.pop()
    while (heArr.length > 0 && heArr[heArr.length - 1] === '') heArr.pop()

    const trvNormalised =
      trvArr.length === 0 ? undefined : trvArr.length === 1 ? trvArr[0] : trvArr
    const heNormalised =
      heArr.length === 0 ? undefined : heArr.length === 1 ? heArr[0] : heArr

    updateRoom(roomName, {
      trv_entity: trvNormalised,
      heating_entity: heNormalised,
    })
  }

  /** Extract the topic string from a RoomMqttTopicValue (string or object).
   *  INSTRUCTION-224E: also handle list-form valve_position (post-224C). The
   *  wizard surface is single-topic only; for list-form configs (declared via
   *  Settings or YAML) the wizard displays the first topic and lets the operator
   *  edit it. Multi-emitter editing flows through Settings. */
  const getRoomTopicStr = (val: RoomMqttTopicValue | string[] | undefined): string => {
    if (!val) return ''
    if (Array.isArray(val)) return val[0] ?? ''
    return typeof val === 'string' ? val : val.topic || ''
  }
  const getRoomTopicFormat = (val: RoomMqttTopicValue | string[] | undefined): 'plain' | 'json' | undefined => {
    if (!val || Array.isArray(val)) return undefined
    return typeof val === 'object' ? val.format : undefined
  }
  const getRoomTopicJsonPath = (val: RoomMqttTopicValue | string[] | undefined): string | undefined => {
    if (!val || Array.isArray(val)) return undefined
    return typeof val === 'object' ? val.json_path : undefined
  }

  const updateRoomMqttTopic = (roomName: string, key: string, value: string, format?: string, jsonPath?: string) => {
    const room = rooms[roomName]
    const topics = room.mqtt_topics || {}
    let topicValue: RoomMqttTopicValue | undefined
    if (value) {
      if (format === 'json') {
        topicValue = { topic: value, format: 'json', ...(jsonPath ? { json_path: jsonPath } : {}) }
      } else {
        topicValue = value
      }
    }
    updateRoom(roomName, { mqtt_topics: { ...topics, [key]: topicValue } })
  }

  const roomNames = Object.keys(rooms)

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-xl font-bold text-[var(--text)] mb-2">Rooms</h2>
        <p className="text-sm text-[var(--text-muted)]">
          Define your rooms and map TRV/sensor entities. QSH needs at least one room.
        </p>
        <p className="text-xs text-[var(--text-muted)] mt-1">
          <span className="text-[var(--red)]">*</span> <span>Mandatory</span>
        </p>
      </div>

      {/* INSTRUCTION-324 — property ground truth: the building first, then
          its rooms. The declared total anchors the Σ-room-area
          reconciliation; deploy refuses configs that don't reconcile. */}
      <div className="rounded-lg border border-[var(--border)] bg-[var(--bg-card)] p-4 space-y-3">
        <div>
          <h3 className="text-sm font-medium text-[var(--text)]">Property</h3>
          <p className="text-xs text-[var(--text-muted)] mt-1">
            Declare the building before its rooms — room areas are checked
            against the total at deploy.
          </p>
        </div>
        <div className="grid grid-cols-2 gap-4">
          <div>
            <label className="block text-xs font-medium text-[var(--text)] mb-1">
              Total Floor Area (m²) <span className="text-[var(--red)]">*</span>
            </label>
            <input
              type="number"
              step="1"
              min="30"
              max="1000"
              value={property.total_floor_area_m2 ?? ''}
              onChange={(e) =>
                updateProperty({
                  total_floor_area_m2: e.target.value
                    ? parseFloat(e.target.value)
                    : undefined,
                })
              }
              placeholder="e.g. 189"
              className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)] placeholder:text-[var(--text-muted)]"
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-[var(--text)] mb-1">
              Bedrooms — optional
            </label>
            <input
              type="number"
              step="1"
              min="0"
              max="12"
              value={property.bedrooms ?? ''}
              onChange={(e) =>
                updateProperty({
                  bedrooms: e.target.value
                    ? parseInt(e.target.value, 10)
                    : undefined,
                })
              }
              className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
            />
          </div>
        </div>
        {declaredArea != null && declaredArea > 0 && (
          <p
            data-testid="area-reconciliation-readout"
            className={`text-xs ${
              areaGapPct !== null && areaGapPct > AREA_TOLERANCE
                ? 'text-[var(--red)]'
                : 'text-[var(--text-muted)]'
            }`}
          >
            Rooms add up to {Math.round(sumRoomArea * 10) / 10} m² of{' '}
            {declaredArea} m² declared
            {areaGapPct !== null && (
              <> ({Math.round(areaGapPct * 100)}% gap{areaGapPct > AREA_TOLERANCE ? ' — exceeds the 25% tolerance, deploy will refuse' : ''})</>
            )}
          </p>
        )}
      </div>

      {/* Add room */}
      <div className="flex gap-2">
        <input
          type="text"
          value={newName}
          onChange={(e) => setNewName(e.target.value)}
          placeholder="Room name (e.g. living_room)"
          className="flex-1 px-3 py-2 rounded-lg border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)] placeholder:text-[var(--text-muted)]"
          onKeyDown={(e) => e.key === 'Enter' && addRoom()}
        />
        <button
          onClick={addRoom}
          disabled={!newName.trim()}
          className="flex items-center gap-2 px-4 py-2 rounded-lg bg-[var(--accent)] text-white text-sm font-medium hover:opacity-90 disabled:opacity-50"
        >
          <Plus size={16} />
          Add Room
        </button>
      </div>

      {/* Room cards */}
      <div className="space-y-3">
        {roomNames.map((name) => {
          const room = rooms[name]
          const isEditing = editingRoom === name
          const candidates = roomCandidates[name] || {}
          const hasTrv = !!room.trv_entity

          return (
            <div
              key={name}
              className="rounded-lg border border-[var(--border)] bg-[var(--bg-card)] overflow-hidden"
            >
              {/* Room header */}
              <button
                onClick={() => setEditingRoom(isEditing ? null : name)}
                className="w-full flex items-center justify-between px-4 py-3 hover:bg-[var(--bg)] transition-colors"
              >
                <div className="flex items-center gap-3">
                  <span className="font-medium text-sm text-[var(--text)]">
                    {name.replace(/_/g, ' ')}
                  </span>
                  <span className="text-xs text-[var(--text-muted)]">
                    {room.area_m2}m² | {room.facing || 'interior'}
                  </span>
                  {hasTrv && (
                    <span className="text-xs px-1.5 py-0.5 rounded bg-[var(--accent)]/10 text-[var(--accent)]">
                      TRV
                    </span>
                  )}
                  {room.control_mode === 'direct' && (
                    <span className="text-xs px-1.5 py-0.5 rounded bg-[var(--amber)]/10 text-[var(--amber)]">
                      Direct
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <Trash2
                    size={14}
                    className="text-[var(--text-muted)] hover:text-[var(--red)]"
                    onClick={(e) => {
                      e.stopPropagation()
                      deleteRoom(name)
                    }}
                  />
                </div>
              </button>

              {/* Room details (expanded) */}
              {isEditing && (
                <div className="px-4 pb-4 pt-2 border-t border-[var(--border)] space-y-4">
                  <div className="grid grid-cols-3 gap-4">
                    <div>
                      <label className="block text-xs font-medium text-[var(--text)] mb-1">
                        Area (m²)
                      </label>
                      <input
                        type="number"
                        step="0.5"
                        value={room.area_m2}
                        onChange={(e) =>
                          updateRoom(name, { area_m2: parseFloat(e.target.value) || 0 })
                        }
                        className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-[var(--text)] mb-1">
                        Ceiling (m)
                      </label>
                      <input
                        type="number"
                        step="0.1"
                        value={room.ceiling_m ?? 2.4}
                        onChange={(e) =>
                          updateRoom(name, { ceiling_m: parseFloat(e.target.value) || 2.4 })
                        }
                        className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-[var(--text)] mb-1">
                        Facing
                      </label>
                      <select
                        value={room.facing || 'interior'}
                        onChange={(e) => updateRoom(name, { facing: e.target.value })}
                        className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                      >
                        {FACING_OPTIONS.map((f) => (
                          <option key={f} value={f}>
                            {f}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <div>
                    <label className="block text-xs font-medium text-[var(--text)] mb-1">
                      Emitter Output (kW) — optional
                    </label>
                    <input
                      type="number"
                      step="0.1"
                      value={room.emitter_kw ?? ''}
                      disabled={room.emitter_type === 'none'}
                      onChange={(e) =>
                        updateRoom(name, {
                          emitter_kw: e.target.value ? parseFloat(e.target.value) : undefined,
                        })
                      }
                      placeholder="Auto-estimated from area"
                      className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)] placeholder:text-[var(--text-muted)] disabled:opacity-50"
                    />
                  </div>

                  {/* Emitter type — required (INSTRUCTION-324). A room
                      without the key shows the placeholder instead of a
                      phantom "Radiator" that was never in the config; the
                      deploy gate errors until a real selection is made. */}
                  <div>
                    <label className="block text-xs font-medium text-[var(--text)] mb-1">
                      Emitter Type <span className="text-[var(--red)]">*</span>
                    </label>
                    <select
                      value={room.emitter_type || ''}
                      onChange={(e) => {
                        const val = e.target.value as 'radiator' | 'ufh' | 'fan_coil' | 'none'
                        // INSTRUCTION-333: 'none' forces emitter_kw to 0;
                        // switching away from 'none' clears it (undefined is
                        // omitted from the deploy payload, so area×0.1 re-applies
                        // at load) so a no-emitter room never persists a silent
                        // 0-output radiator.
                        const changes: Partial<RoomConfigYaml> = { emitter_type: val }
                        if (val === 'none') {
                          changes.emitter_kw = 0
                        } else if (room.emitter_type === 'none') {
                          changes.emitter_kw = undefined
                        }
                        updateRoom(name, changes)
                      }}
                      className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                    >
                      <option value="" disabled>
                        Select emitter type…
                      </option>
                      <option value="radiator">Radiator</option>
                      <option value="ufh">Underfloor Heating</option>
                      <option value="fan_coil">Fan Coil</option>
                      <option value="none">None (no emitter)</option>
                    </select>
                  </div>

                  {/* Control mode */}
                  <div>
                    <label className="block text-xs font-medium text-[var(--text)] mb-1">
                      Control Mode
                    </label>
                    <select
                      value={room.control_mode || (isMqtt ? 'none' : 'indirect')}
                      onChange={(e) => {
                        const mode = e.target.value as 'indirect' | 'direct' | 'none'
                        const changes: Partial<RoomConfigYaml> = { control_mode: mode }
                        if (mode !== 'direct') {
                          changes.valve_hardware = undefined
                          changes.trv_name = undefined
                        } else {
                          changes.valve_hardware = room.valve_hardware || 'generic'
                          changes.trv_name = room.trv_name || `${name}_trv`
                        }
                        updateRoom(name, changes)
                      }}
                      className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                    >
                      <option value="indirect">Indirect (TRV setpoint)</option>
                      <option value="direct">Direct (valve control)</option>
                      <option value="none">None</option>
                    </select>
                  </div>

                  {/* Direct mode fields */}
                  {room.control_mode === 'direct' && (
                    <div className="grid grid-cols-2 gap-4">
                      <div>
                        <label className="block text-xs font-medium text-[var(--text)] mb-1">
                          Valve Hardware
                        </label>
                        <select
                          value={room.valve_hardware || 'generic'}
                          onChange={(e) => {
                            const hw = e.target.value as RoomConfigYaml['valve_hardware']
                            const changes: Partial<RoomConfigYaml> = { valve_hardware: hw }
                            if (hw !== 'direct_type1') changes.valve_scale = undefined
                            updateRoom(name, changes)
                          }}
                          className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                        >
                          <option value="direct_type1">Direct Type 1</option>
                          <option value="direct_type2">Direct Type 2</option>
                          <option value="generic">Generic</option>
                        </select>
                      </div>
                      <div>
                        <label className="block text-xs font-medium text-[var(--text)] mb-1">
                          TRV Name
                        </label>
                        <input
                          type="text"
                          value={room.trv_name || `${name}_trv`}
                          onChange={(e) => updateRoom(name, { trv_name: e.target.value })}
                          className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                        />
                      </div>
                      {room.valve_hardware === 'direct_type1' && (
                        <div>
                          <label className="block text-xs font-medium text-[var(--text)] mb-1">
                            Valve Range
                          </label>
                          <select
                            value={room.valve_scale ?? 255}
                            onChange={(e) =>
                              updateRoom(name, { valve_scale: parseInt(e.target.value, 10) })
                            }
                            className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                          >
                            <option value={255}>0–255</option>
                            <option value={100}>0–100%</option>
                          </select>
                        </div>
                      )}
                    </div>
                  )}

                  {/* MQTT topics or HA entity pickers */}
                  {isMqtt ? (
                    <div className="space-y-3">
                      <TopicDiscoveryPanel
                        mqtt={mqtt}
                        onResults={setMqttScanResults}
                      />
                      {!getRoomTopicStr(room.mqtt_topics?.room_temp) && (
                        <div
                          role="alert"
                          className="rounded-md border border-[var(--amber)]/40 bg-[var(--amber)]/10 px-3 py-2 text-xs text-[var(--amber)]"
                        >
                          No Room Temp Topic set — this room will display &quot;--&quot; until a topic is
                          provided and a publisher sends a numeric value.
                        </div>
                      )}
                      <TopicPicker
                        label="Room Temperature"
                        value={getRoomTopicStr(room.mqtt_topics?.room_temp)}
                        format={getRoomTopicFormat(room.mqtt_topics?.room_temp)}
                        jsonPath={getRoomTopicJsonPath(room.mqtt_topics?.room_temp)}
                        onChange={(v, fmt, jp) => updateRoomMqttTopic(name, 'room_temp', v, fmt, jp)}
                        scanResults={mqttScanResults}
                        required
                      />
                      <TopicPicker
                        label="Valve Position (optional)"
                        value={getRoomTopicStr(room.mqtt_topics?.valve_position)}
                        format={getRoomTopicFormat(room.mqtt_topics?.valve_position)}
                        jsonPath={getRoomTopicJsonPath(room.mqtt_topics?.valve_position)}
                        onChange={(v, fmt, jp) => updateRoomMqttTopic(name, 'valve_position', v, fmt, jp)}
                        scanResults={mqttScanResults}
                      />
                      {topicsOf(room.mqtt_topics?.valve_setpoint).length >= 2 ? (
                        <MultiTopicNote
                          label="Valve Setpoint (optional)"
                          topics={topicsOf(room.mqtt_topics?.valve_setpoint)}
                          testId={`${name}-wizard-valve-setpoint-list`}
                        />
                      ) : (
                        <TopicPicker
                          label="Valve Setpoint (optional)"
                          value={topicsOf(room.mqtt_topics?.valve_setpoint)[0] ?? ''}
                          onChange={(v) => updateRoomMqttTopic(name, 'valve_setpoint', v)}
                          scanResults={mqttScanResults}
                        />
                      )}
                      {topicsOf(room.mqtt_topics?.trv_setpoint).length >= 2 ? (
                        <MultiTopicNote
                          label="TRV Setpoint (optional)"
                          topics={topicsOf(room.mqtt_topics?.trv_setpoint)}
                          testId={`${name}-wizard-trv-setpoint-list`}
                        />
                      ) : (
                        <TopicPicker
                          label="TRV Setpoint (optional)"
                          value={topicsOf(room.mqtt_topics?.trv_setpoint)[0] ?? ''}
                          onChange={(v) => updateRoomMqttTopic(name, 'trv_setpoint', v)}
                          scanResults={mqttScanResults}
                        />
                      )}
                      {/* INSTRUCTION-669D — the Type 2 output topics
                          (INSTRUCTION-669C). A list of two or more is shown, not changed. */}
                      {topicsOf(room.mqtt_topics?.valve_closing_degree).length >= 2 ? (
                        <MultiTopicNote
                          label="Valve Closing Degree (optional)"
                          topics={topicsOf(room.mqtt_topics?.valve_closing_degree)}
                          testId={`${name}-wizard-valve-closing-list`}
                        />
                      ) : (
                        <TopicPicker
                          label="Valve Closing Degree (optional)"
                          value={topicsOf(room.mqtt_topics?.valve_closing_degree)[0] ?? ''}
                          onChange={(v) => updateRoomMqttTopic(name, 'valve_closing_degree', v)}
                          scanResults={mqttScanResults}
                        />
                      )}
                      {topicsOf(room.mqtt_topics?.trv_external_temperature).length >= 2 ? (
                        <MultiTopicNote
                          label="TRV External Temperature (optional)"
                          topics={topicsOf(room.mqtt_topics?.trv_external_temperature)}
                          testId={`${name}-wizard-trv-external-list`}
                        />
                      ) : (
                        <TopicPicker
                          label="TRV External Temperature (optional)"
                          value={topicsOf(room.mqtt_topics?.trv_external_temperature)[0] ?? ''}
                          onChange={(v) => updateRoomMqttTopic(name, 'trv_external_temperature', v)}
                          scanResults={mqttScanResults}
                        />
                      )}
                      {/* INSTRUCTION-627B — the topic on which the TRV reports
                          its setpoint. A list of two or more is shown, not changed. */}
                      {readbackTopics(room.mqtt_topics?.trv_setpoint_readback).length >= 2 ? (
                        <div data-testid={`${name}-wizard-trv-readback-list`}>
                          <label className="block text-sm font-medium text-[var(--text)] mb-1">
                            TRV Setpoint Readback (optional)
                          </label>
                          <p className="px-3 py-2 rounded-lg border border-[var(--border)] bg-[var(--bg)] text-xs text-[var(--text-muted)]">
                            Topics set: {readbackTopics(room.mqtt_topics?.trv_setpoint_readback).join(', ')}.
                            Change this list in the configuration file.
                          </p>
                        </div>
                      ) : (
                        <TopicPicker
                          label="TRV Setpoint Readback (optional)"
                          value={readbackTopic(room.mqtt_topics?.trv_setpoint_readback)}
                          format={readbackJsonPath(room.mqtt_topics?.trv_setpoint_readback) ? 'json' : undefined}
                          jsonPath={readbackJsonPath(room.mqtt_topics?.trv_setpoint_readback) || undefined}
                          onChange={(v, fmt, jp) => updateRoomMqttTopic(name, 'trv_setpoint_readback', v, fmt, jp)}
                          scanResults={mqttScanResults}
                        />
                      )}
                      {/* INSTRUCTION-668C — the topic on which the TRV reports
                          the temperature at its own head (INSTRUCTION-668B).
                          A list of two or more is shown, not changed. */}
                      {readbackTopics(room.mqtt_topics?.trv_temperature).length >= 2 ? (
                        <div data-testid={`${name}-wizard-trv-temperature-list`}>
                          <label className="block text-sm font-medium text-[var(--text)] mb-1">
                            TRV Temperature (optional)
                          </label>
                          <p className="px-3 py-2 rounded-lg border border-[var(--border)] bg-[var(--bg)] text-xs text-[var(--text-muted)]">
                            Topics set: {readbackTopics(room.mqtt_topics?.trv_temperature).join(', ')}.
                            Change this list in the configuration file.
                          </p>
                        </div>
                      ) : (
                        <TopicPicker
                          label="TRV Temperature (optional)"
                          value={readbackTopic(room.mqtt_topics?.trv_temperature)}
                          format={readbackJsonPath(room.mqtt_topics?.trv_temperature) ? 'json' : undefined}
                          jsonPath={readbackJsonPath(room.mqtt_topics?.trv_temperature) || undefined}
                          onChange={(v, fmt, jp) => updateRoomMqttTopic(name, 'trv_temperature', v, fmt, jp)}
                          scanResults={mqttScanResults}
                        />
                      )}
                      {/* INSTRUCTION-669D — the setpoint limits of the room's TRV
                          (INSTRUCTION-669B). Empty leaves the key out. */}
                      <div data-testid={`${name}-wizard-trv-limits`}>
                        <div className="grid grid-cols-2 gap-4">
                          <div>
                            <label htmlFor={`${name}-wizard-trv-min`} className="block text-sm font-medium text-[var(--text)] mb-1">
                              TRV Setpoint Minimum (°C, optional)
                            </label>
                            <input
                              id={`${name}-wizard-trv-min`}
                              type="number"
                              step="0.5"
                              value={limitToInput(room.trv_setpoint_min_c)}
                              onChange={(e) => updateRoom(name, { trv_setpoint_min_c: limitFromInput(e.target.value) })}
                              className="w-full px-3 py-2 rounded-lg border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                            />
                          </div>
                          <div>
                            <label htmlFor={`${name}-wizard-trv-max`} className="block text-sm font-medium text-[var(--text)] mb-1">
                              TRV Setpoint Maximum (°C, optional)
                            </label>
                            <input
                              id={`${name}-wizard-trv-max`}
                              type="number"
                              step="0.5"
                              value={limitToInput(room.trv_setpoint_max_c)}
                              onChange={(e) => updateRoom(name, { trv_setpoint_max_c: limitFromInput(e.target.value) })}
                              className="w-full px-3 py-2 rounded-lg border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                            />
                          </div>
                        </div>
                        <p className="mt-1 text-xs text-[var(--text-muted)]">{TRV_LIMITS.text}</p>
                        {limitsNotice(room.trv_setpoint_min_c, room.trv_setpoint_max_c) && (
                          <p role="alert" className="mt-1 text-xs text-[var(--amber)]">
                            {limitsNotice(room.trv_setpoint_min_c, room.trv_setpoint_max_c)}
                          </p>
                        )}
                      </div>
                      <OccupancyFields
                        room={room}
                        onChange={(changes) => updateRoom(name, changes)}
                        sensorSlot={
                          <TopicPicker
                            label="Occupancy Sensor (optional)"
                            value={room.mqtt_topics?.occupancy_sensor || ''}
                            onChange={(v) => updateRoomMqttTopic(name, 'occupancy_sensor', v)}
                            scanResults={mqttScanResults}
                          />
                        }
                        sensorConfigured={!!room.mqtt_topics?.occupancy_sensor}
                        idPrefix={`${name}-wizard-mqtt`}
                      />
                      {/* INSTRUCTION-604B — the MQTT window contact, with the R5 help text.
                          No scanResults: the scan offers numeric keys only, and a contact key is a boolean. */}
                      <div className="space-y-1.5">
                        <TopicPicker
                          label="Window Sensor Topic (optional)"
                          placeholder={`rooms/${name}/window`}
                          value={windowTopic(room.mqtt_topics?.window_sensor)}
                          format={windowJsonPath(room.mqtt_topics?.window_sensor) ? 'json' : undefined}
                          jsonPath={windowJsonPath(room.mqtt_topics?.window_sensor) || undefined}
                          onChange={(v, fmt, jp) =>
                            updateRoom(name, {
                              mqtt_topics: {
                                ...room.mqtt_topics,
                                window_sensor: writeWindowTopic(room.mqtt_topics?.window_sensor, {
                                  topic: v,
                                  jsonPath: fmt === 'json' ? jp ?? '' : '',
                                  invert: windowInvert(room.mqtt_topics?.window_sensor),
                                }),
                              },
                            })
                          }
                        />
                        <p className="flex items-center gap-1 text-xs text-[var(--text-muted)]">
                          Use a contact sensor on a window or an external door.
                          <HelpTip text={WINDOW.sensor} size={12} />
                        </p>
                        {windowTopic(room.mqtt_topics?.window_sensor) && (
                          <label className="flex items-center gap-2 text-xs text-[var(--text)]">
                            <input
                              type="checkbox"
                              aria-label={`Window sensor reads true when closed, ${name}`}
                              checked={windowInvert(room.mqtt_topics?.window_sensor)}
                              onChange={(e) =>
                                updateRoom(name, {
                                  mqtt_topics: {
                                    ...room.mqtt_topics,
                                    window_sensor: writeWindowTopic(room.mqtt_topics?.window_sensor, {
                                      topic: windowTopic(room.mqtt_topics?.window_sensor),
                                      jsonPath: windowJsonPath(room.mqtt_topics?.window_sensor),
                                      invert: e.target.checked,
                                    }),
                                  },
                                })
                              }
                            />
                            Sensor reads true when the window is closed
                            <HelpTip text={WINDOW_MQTT.invert} size={12} />
                          </label>
                        )}
                      </div>
                    </div>
                  ) : (
                    <>
                      {/* Scan button */}
                      {(() => {
                        const roomCandidateCount = Object.values(
                          roomCandidates[name] ?? {},
                        ).reduce((n, arr) => n + arr.length, 0)
                        return (
                          <div className="flex items-center gap-3">
                            <button
                              onClick={() => scanRoom(name)}
                              disabled={scanLoading}
                              className="flex items-center gap-2 px-3 py-1.5 rounded border border-[var(--border)] text-xs font-medium text-[var(--text)] hover:bg-[var(--bg)] disabled:opacity-50"
                            >
                              {scanLoading ? (
                                <Loader2 size={12} className="animate-spin" />
                              ) : (
                                <Search size={12} />
                              )}
                              Scan for this room
                            </button>
                            {lastScanByRoom[name] && !loadingByRoom[name] && !errorByRoom[name] && (
                              <span className="text-xs text-[var(--green)]">
                                Scanned — {roomCandidateCount} candidate{roomCandidateCount === 1 ? '' : 's'} found
                              </span>
                            )}
                            {errorByRoom[name] && (
                              <span className="text-xs text-[var(--red)]">
                                {errorByRoom[name]}
                              </span>
                            )}
                          </div>
                        )
                      })()}

                      {/* INSTRUCTION-231D — paired per-emitter rows
                          (TRV + Heating) in declaration order. rowCount =
                          max(trvLen, heLen, 1); each row pairs a TRV
                          EntityPicker with a Heating EntityPicker plus a
                          remove button (only when rowCount > 1). */}
                      <div className="space-y-3">
                        {(() => {
                          const trv = room.trv_entity
                          const he = room.heating_entity
                          const trvLen = !trv ? 0 : Array.isArray(trv) ? trv.length : 1
                          const heLen = !he ? 0 : Array.isArray(he) ? he.length : 1
                          const rowCount = Math.max(trvLen, heLen, 1)
                          return Array.from({ length: rowCount }, (_, i) => {
                            const trvValue =
                              i === 0
                                ? getPrimaryTrv(room)
                                : getExtraTrvs(room)[i - 1] || ''
                            const heValue =
                              i === 0
                                ? getPrimaryHeating(room)
                                : getExtraHeatings(room)[i - 1] || ''
                            const trvLabel =
                              i === 0
                                ? room.control_mode === 'direct'
                                  ? 'Valve Position Entity'
                                  : 'TRV Entity'
                                : `TRV Entity ${i + 1}`
                            const heLabel =
                              i === 0
                                ? 'Heating Feedback Entity'
                                : `Heating Feedback Entity ${i + 1}`
                            const trvBatteryLabel =
                              i === 0 ? 'TRV Battery' : `TRV Battery ${i + 1}`
                            return (
                              <div key={`emitter-row-${i}`} className="space-y-2">
                                <div className="flex items-end gap-2">
                                  <div className="flex-1 grid grid-cols-2 gap-3">
                                    <EntityPicker
                                      slot="trv_entity"
                                      room={name}
                                      label={trvLabel}
                                      value={trvValue}
                                      onChange={(v) => updateTrvAt(name, i, v)}
                                      candidates={candidates.trv_entity || []}
                                      required={i === 0}
                                    />
                                    <EntityPicker
                                      slot="heating_entity"
                                      room={name}
                                      label={heLabel}
                                      value={heValue}
                                      onChange={(v) => updateHeatingAt(name, i, v)}
                                      candidates={candidates.heating_entity || []}
                                      required={i === 0}
                                    />
                                  </div>
                                  {rowCount > 1 && (
                                    <button
                                      onClick={() => removeEmitterSlot(name, i)}
                                      className="mt-5 px-2 py-1.5 rounded border border-[var(--border)] text-xs text-[var(--text-muted)] hover:text-[var(--red)]"
                                      title={`Remove emitter ${i + 1}`}
                                      aria-label={`Remove emitter ${i + 1}`}
                                    >
                                      <Trash2 size={14} />
                                    </button>
                                  )}
                                </div>
                                {/* INSTRUCTION-373B — per-TRV battery; keyed to
                                    this row's TRV. heating_entity gets none. */}
                                {trvValue && (
                                  <div className="grid grid-cols-2 gap-3">
                                    <EntityPicker
                                      slot="battery_entity"
                                      room={name}
                                      label={trvBatteryLabel}
                                      value={batteryFor(trvValue, name)}
                                      onChange={(v) => setBatteryFor(trvValue, name, v)}
                                      candidates={candidates.battery_entity || []}
                                    />
                                  </div>
                                )}
                              </div>
                            )
                          })
                        })()}
                        <button
                          onClick={() => addEmitterSlot(name)}
                          className="flex items-center gap-1 px-2 py-1.5 rounded border border-[var(--border)] text-xs font-medium text-[var(--text-muted)] hover:bg-[var(--bg)] hover:text-[var(--text)]"
                          title="Add emitter"
                          aria-label="Add emitter"
                        >
                          <Plus size={14} /> Add emitter
                        </button>
                      </div>

                      <EntityPicker
                        slot="independent_sensor"
                        room={name}
                        label="Independent Temperature Sensor"
                        value={room.independent_sensor || ''}
                        onChange={(v) =>
                          updateRoom(name, { independent_sensor: v || undefined })
                        }
                        candidates={candidates.independent_sensor || []}
                        required
                      />
                      {/* INSTRUCTION-373B — temp-sensor battery; device =
                          independent_sensor, only when that sensor is set. */}
                      {room.independent_sensor && (
                        <EntityPicker
                          slot="battery_entity"
                          room={name}
                          label="Temperature Sensor Battery"
                          value={batteryFor(room.independent_sensor, name)}
                          onChange={(v) =>
                            setBatteryFor(room.independent_sensor!, name, v)
                          }
                          candidates={candidates.battery_entity || []}
                        />
                      )}
                      <OccupancyFields
                        room={room}
                        onChange={(changes) => updateRoom(name, changes)}
                        sensorSlot={
                          <EntityPicker
                            slot="occupancy_sensor"
                            room={name}
                            label="Occupancy Sensor (optional)"
                            value={room.occupancy_sensor || ''}
                            onChange={(v) =>
                              updateRoom(name, { occupancy_sensor: v || undefined })
                            }
                            candidates={candidates.occupancy_sensor || []}
                          />
                        }
                        sensorConfigured={!!room.occupancy_sensor}
                        deviceClass={
                          (candidates.occupancy_sensor || []).find(
                            (c) => c.entity_id === room.occupancy_sensor,
                          )?.device_class
                        }
                        idPrefix={`${name}-wizard-ha`}
                      />
                      {/* INSTRUCTION-373B — occupancy-sensor battery; device =
                          occupancy_sensor, only when that sensor is set. */}
                      {room.occupancy_sensor && (
                        <EntityPicker
                          slot="battery_entity"
                          room={name}
                          label="Occupancy Sensor Battery"
                          value={batteryFor(room.occupancy_sensor, name)}
                          onChange={(v) =>
                            setBatteryFor(room.occupancy_sensor!, name, v)
                          }
                          candidates={candidates.battery_entity || []}
                        />
                      )}
                      {/* INSTRUCTION-569F — the window contact, with the owner-ruling R5 help text. */}
                      <EntityPicker
                        slot="window_sensor"
                        room={name}
                        label="Window Sensor (optional)"
                        helpText={WINDOW.sensor}
                        value={room.window_sensor || ''}
                        onChange={(v) =>
                          updateRoom(name, { window_sensor: v || undefined })
                        }
                        candidates={candidates.window_sensor || []}
                      />
                    </>
                  )}
                </div>
              )}
            </div>
          )
        })}
      </div>

      {roomNames.length === 0 && (
        <div className="text-center py-8 text-sm text-[var(--text-muted)]">
          No rooms defined yet. Add your first room above.
        </div>
      )}

      {/* INSTRUCTION-572C — the open-window inference mode, for both drivers.
          The section is written only when the operator selects a mode. */}
      <div className="rounded-lg border border-[var(--border)] bg-[var(--bg-card)] p-4">
        <WindowInferenceChooser
          name="wizard-window-inference"
          value={selectedInferenceMode(config.window_detection)}
          onChange={(mode) =>
            onUpdate('window_detection', writeInferenceMode(config.window_detection, mode))
          }
        />
      </div>
    </div>
  )
}
