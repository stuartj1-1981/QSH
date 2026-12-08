import { useState, useMemo, useCallback } from 'react'
import { Plus, Trash2, Save, Loader2, X } from 'lucide-react'
import { usePatchConfig } from '../../hooks/useConfig'
import { useEntityResolve } from '../../hooks/useEntityResolve'
import { FACING_OPTIONS, type RoomConfigYaml, type RoomMqttTopicValue, type Driver, type AuxiliaryOutputYaml, type PropertyYaml, type FabricClass, type BatteryDeviceYaml, type WindowInferenceMode } from '../../types/config'
import { stripFixedSetpointForControlMode } from '../../lib/roomConfig'
import { dropEmptyTopics, SETPOINT_TOPIC_KEYS, type SetpointTopicKey } from '../../lib/topicList'
import { EntityField } from './EntityField'
import { TopicField } from './TopicField'
import { TopicListField } from './TopicListField'
import { AuxOutputEditor } from './AuxOutputEditor'
import { OccupancyFields } from '../OccupancyFields'
import { WindowInferenceChooser } from '../WindowInferenceChooser'
import { selectedInferenceMode, writeInferenceMode } from '../../lib/windowSettings'
import { HelpTip } from '../HelpTip'
import { TRV_LIMITS, TRV_READBACK, TRV_TEMPERATURE, WINDOW, WINDOW_DELAY, WINDOW_MQTT } from '../../lib/helpText'
import { limitFromInput, limitsNotice, limitToInput } from '../../lib/trvSetpointLimits'
import { readbackJsonPath, readbackTopic, readbackTopics, writeReadback } from '../../lib/mqttTrvReadback'
import { windowInvert, windowJsonPath, windowTopic, writeWindowTopic } from '../../lib/mqttWindowTopic'
import { parseWindowOpenDelay, WINDOW_OPEN_DELAY_MAX_S, WINDOW_OPEN_DELAY_MIN_S } from '../../lib/windowDelay'

// INSTRUCTION-335 — the wizard property band (qsh/api/routes/wizard.py:51-52,
// 58, 69-70). Area band is a dirty-scoped client save-gate; bedrooms band and
// the Σ-area reconciliation are soft, non-blocking warnings.
const PROPERTY_AREA_MIN_M2 = 30
const PROPERTY_AREA_MAX_M2 = 1000
const BEDROOMS_MIN = 0
const BEDROOMS_MAX = 12
const AREA_RECONCILIATION_TOLERANCE = 0.25
// INSTRUCTION-526B T4 — the server bound is qsh/api/routes/rooms.py's
// ROOM_DISPLAY_NAME_MAX (INSTRUCTION-526A T1); TypeScript cannot import it,
// so it is restated here. This client value must never exceed the server's.
const ROOM_DISPLAY_NAME_MAX = 64

// INSTRUCTION-369 — build-year soft band (mirrors the backend 368 loader
// _resolve_building_class [1700, current_year]). Soft on both layers: the
// frontend shows a non-blocking warning, the root PATCH accepts (no 4xx), and
// the 368 loader warn-and-unsets an out-of-band value on adoption.
const CONSTRUCTION_YEAR_MIN = 1700

// INSTRUCTION-369 — Taxonomy-V1 §3.5 fabric-class enum MINUS the literal
// `unknown`. Absent already derives uk_unclassified downstream (QS-085 §4.1 /
// 085B §3); offering both an empty "Not set" default AND a literal `unknown`
// option would be two labels for indistinguishable states. The empty option is
// the single absent-path.
const FABRIC_CLASS_OPTIONS: { value: Exclude<FabricClass, 'unknown'>; label: string }[] = [
  { value: 'solid_wall', label: 'Solid wall' },
  { value: 'cavity_unfilled', label: 'Cavity — unfilled' },
  { value: 'cavity_filled', label: 'Cavity — filled' },
  { value: 'timber_frame', label: 'Timber frame' },
  { value: 'sip', label: 'SIP (structural insulated panel)' },
  { value: 'mixed', label: 'Mixed' },
]

/** Building-class edit state (INSTRUCTION-369). null = cleared/absent — sent as
 *  null in the root PATCH so the backend pops the key (a cleared field unsets
 *  rather than merge-preserving the prior value). A stored literal `unknown`
 *  fabric_class is seeded verbatim and rides through the payload unchanged
 *  (benign: `unknown` ≡ absent downstream). */
interface BuildingState {
  construction_year: number | null
  fabric_class: string | null
}

interface RoomSettingsProps {
  rooms: Record<string, RoomConfigYaml>
  // INSTRUCTION-335 (P-5): the owner-declared building ground truth, surfaced
  // for edit-after-setup. Optional so existing callers/tests that pre-date
  // this change still type-check; absent ⇒ {} (a pre-324 install).
  property?: PropertyYaml
  // INSTRUCTION-369 — top-level building-class scalars (368), surfaced for
  // post-setup edit in the Property box. Optional; absent ⇒ unset. Edited as
  // root keys via PATCH /api/config/root, NOT as `property` members.
  construction_year?: number
  fabric_class?: FabricClass
  // INSTRUCTION-373B — existing per-device battery SoC assignments (top-level
  // flat list, device-keyed). Optional so the ~60 existing RoomSettings.test.tsx
  // render sites still compile; absent ⇒ [] (no batteries configured yet).
  batteryDevices?: BatteryDeviceYaml[]
  // INSTRUCTION-572B — the stored `window_detection` section, as the raw
  // config gives it. Optional; absent ⇒ the mode reads Off.
  windowDetection?: unknown
  driver: Driver
  onRefetch: () => void
}

// INSTRUCTION-373B — enumerate the battery-eligible device entities of a rooms
// map as (device, room) pairs: each TRV-per-emitter, the temperature sensor,
// and the occupancy sensor. heating_entity is excluded (wired/mains). De-dupes
// by device so the rebuild visits each device once (uniqueness guarantee).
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

// INSTRUCTION-373B — the single normative write-discipline algorithm. Rebuild
// the persisted battery_devices list as the union, over all rooms, of
// {device, battery_entity, room} for every CURRENT device entity that has a
// non-empty battery assigned. Each device is visited once (uniqueness), and
// entries orphaned by device renames/removals are excluded (member-set
// correctness) — the "prune" is this rebuild's effect, not a separate step.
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

/** Drop `display_name` when blank — an emptied field is removed from the
 *  saved room object, not written as `""` (INSTRUCTION-526B T4). Also
 *  handles the case where the field was explicitly cleared to `undefined`
 *  in local state (still an own key until stripped here). */
function stripEmptyDisplayName(room: RoomConfigYaml): RoomConfigYaml {
  if (room.display_name && room.display_name.trim()) return room
  if (!('display_name' in room)) return room
  const copy = { ...room }
  delete copy.display_name
  return copy
}

/** Apply the on-save room transforms to a whole rooms map. Used both for the
 *  PATCH payload and — applied to BOTH sides — for the dirty compare, so the
 *  gate is like-with-like (INSTRUCTION-335 §8 handoff-1) rather than reading
 *  perpetually dirty because the payload is transformed and the baseline isn't. */
function cleanRoomsMap(
  m: Record<string, RoomConfigYaml>,
): Record<string, RoomConfigYaml> {
  return Object.fromEntries(
    Object.entries(m).map(([n, r]) => [
      n,
      stripEmptyDisplayName(stripFixedSetpointForControlMode(stripEmptyMqttTopics(r))),
    ]),
  )
}

/** Extract the topic string from a RoomMqttTopicValue (string or MqttTopicInput object). */
function getTopicString(v: RoomMqttTopicValue | undefined): string {
  if (!v) return ''
  if (typeof v === 'string') return v
  return v.topic ?? ''
}

/** Set the topic string, preserving MqttTopicInput metadata if the previous value was an object. */
function setTopicString(prev: RoomMqttTopicValue | undefined, topic: string): RoomMqttTopicValue | undefined {
  if (!topic) return undefined
  if (prev && typeof prev === 'object') {
    return { ...prev, topic }
  }
  return topic
}

/** Multi-emitter test — true when trv_entity is a list of two or more entries.
 *  Pure: no closures over component state. Module-scope per §Helper placement. */
function isMultiEmitter(trv: RoomConfigYaml['trv_entity']): boolean {
  return Array.isArray(trv) && trv.length >= 2
}

/** Drop keys whose value is an empty string or empty MqttTopicInput; drop the
 *  whole mqtt_topics object if nothing non-empty remains. Returns a new room.
 *  INSTRUCTION-224E: also handles list-form valve_position — kept as-is when
 *  at least one entry is non-empty, dropped entirely otherwise. Single-element
 *  lists are not re-collapsed here; the in-component setters already normalise
 *  shape (single → scalar) so a list reaching this helper is always length >= 2
 *  or has an empty placeholder slot.
 *  INSTRUCTION-581: valve_setpoint and trv_setpoint are cleaned with
 *  dropEmptyTopics — blank entries are removed and the result collapses
 *  (none -> dropped, one -> string, two or more -> list). */
function stripEmptyMqttTopics(room: RoomConfigYaml): RoomConfigYaml {
  if (!room.mqtt_topics) return room
  const cleaned: Record<string, RoomMqttTopicValue | string[]> = {}
  for (const [k, v] of Object.entries(room.mqtt_topics)) {
    if ((SETPOINT_TOPIC_KEYS as readonly string[]).includes(k)) {
      const kept = dropEmptyTopics(v as string | string[] | undefined)
      if (kept !== undefined) cleaned[k] = kept
      continue
    }
    if (Array.isArray(v)) {
      // Keep the list verbatim if any entry is non-empty. An entry is a
      // topic string or, for trv_setpoint_readback (INSTRUCTION-627B), a
      // mapping with a topic.
      if (v.some((t) => (typeof t === 'string' ? t.trim() : getTopicString(t).trim()))) {
        cleaned[k] = v as string[]
      }
      continue
    }
    const s = getTopicString(v)
    if (s) cleaned[k] = v as RoomMqttTopicValue
  }
  if (Object.keys(cleaned).length === 0) {
    const copy = { ...room }
    delete copy.mqtt_topics
    return copy
  }
  return { ...room, mqtt_topics: cleaned as RoomConfigYaml['mqtt_topics'] }
}

export function RoomSettings({ rooms, property, construction_year, fabric_class, batteryDevices = [], windowDetection, driver, onRefetch }: RoomSettingsProps) {
  const [editedRooms, setEditedRooms] = useState<Record<string, RoomConfigYaml>>(rooms)
  // INSTRUCTION-373B — working battery list, seeded from the prop. Maintained
  // upsert-by-device (clearing a battery removes the entry); the persisted list
  // is rebuilt from this + the current rooms map on save.
  const [batteryWorking, setBatteryWorking] = useState<BatteryDeviceYaml[]>(batteryDevices)
  const [propertyState, setPropertyState] = useState<PropertyYaml>(property ?? {})
  // INSTRUCTION-369 — building-class edit state, seeded verbatim from the
  // top-level root keys (a stored `unknown` is held as-is, not normalised).
  const [buildingState, setBuildingState] = useState<BuildingState>({
    construction_year: construction_year ?? null,
    fabric_class: fabric_class ?? null,
  })
  // INSTRUCTION-572B — the open-window inference mode, seeded from the stored
  // section. Null is a stored value that is not a mode: no mode is selected.
  const storedInferenceMode = selectedInferenceMode(windowDetection)
  const [inferenceMode, setInferenceMode] = useState<WindowInferenceMode | null>(storedInferenceMode)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [newName, setNewName] = useState('')
  const { patch, saving } = usePatchConfig()
  // INSTRUCTION-162A: per-room aux validity. False means the AuxOutputEditor
  // has reported an invalid state (e.g. enabled with empty target field) and
  // the parent Save button must be disabled to avoid a guaranteed 422.
  // Default-valid: rooms not present in the map are assumed valid.
  const [auxValidByRoom, setAuxValidByRoom] = useState<Record<string, boolean>>({})
  const allValid = Object.values(auxValidByRoom).every((v) => v !== false)

  const allEntityIds = useMemo(
    () => {
      if (driver === 'mqtt') return []
      const roomEntities = Object.values(editedRooms).flatMap((room) => {
        const trvs = Array.isArray(room.trv_entity) ? room.trv_entity : room.trv_entity ? [room.trv_entity] : []
        return [
          ...trvs,
          room.independent_sensor,
          room.heating_entity,
          room.occupancy_sensor,
          room.window_sensor,
        ]
      })
      // INSTRUCTION-373B — resolve the per-device battery entities too so their
      // friendly name / state render in the battery fields.
      const batteryEntities = batteryWorking.map((b) => b.battery_entity)
      return [...roomEntities, ...batteryEntities].filter(Boolean) as string[]
    },
    [editedRooms, batteryWorking, driver]
  )
  const { resolved } = useEntityResolve(allEntityIds, driver)

  const updateRoom = useCallback((name: string, changes: Partial<RoomConfigYaml>) => {
    setEditedRooms((prev) => ({
      ...prev,
      [name]: { ...prev[name], ...changes },
    }))
  }, [])

  // INSTRUCTION-373B — display projection: the battery entity for a given device
  // in a given room, or '' if none assigned. Matched on device AND room.
  const batteryFor = useCallback(
    (device: string, room: string): string => {
      const entry = batteryWorking.find((b) => b.device === device && b.room === room)
      return entry?.battery_entity ?? ''
    },
    [batteryWorking],
  )

  // INSTRUCTION-373B — upsert-by-device write-discipline: remove any entry with
  // this device, then re-add iff a non-empty battery is chosen (clearing the
  // field removes the entry). Keeps the working list unique by device.
  const setBatteryFor = useCallback(
    (device: string, room: string, value: string) => {
      setBatteryWorking((prev) => {
        const next = prev.filter((b) => b.device !== device)
        if (value && value.trim()) {
          next.push({ device, battery_entity: value, room })
        }
        return next
      })
    },
    [],
  )

  /** Get the primary TRV entity (first element if array). */
  const getPrimaryTrv = useCallback((room: RoomConfigYaml): string => {
    const trv = room.trv_entity
    if (!trv) return ''
    return Array.isArray(trv) ? trv[0] || '' : trv
  }, [])

  /** Get additional TRV entities (2nd+ elements). */
  const getExtraTrvs = useCallback((room: RoomConfigYaml): string[] => {
    const trv = room.trv_entity
    if (!trv || !Array.isArray(trv)) return []
    return trv.slice(1)
  }, [])

  /** Update TRV entity at a specific index. */
  const updateTrvAt = useCallback((roomName: string, index: number, value: string) => {
    const room = editedRooms[roomName]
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
    updateRoom(roomName, { trv_entity: normalised })
  }, [editedRooms, updateRoom])

  /** Add an additional TRV slot. */
  const addTrvSlot = useCallback((roomName: string) => {
    const room = editedRooms[roomName]
    const current = room.trv_entity
    let arr: string[]
    if (!current) {
      arr = ['', '']
    } else if (Array.isArray(current)) {
      arr = [...current, '']
    } else {
      arr = [current, '']
    }
    updateRoom(roomName, { trv_entity: arr })
  }, [editedRooms, updateRoom])

  // INSTRUCTION-231D — heating_entity multi-emitter helpers. Mirror the
  // 224A trv_entity helpers above but with the V2 MEDIUM-1 unified pad-
  // and-set pattern in updateHeatingAt (eliminates the scalar+index>=2
  // value-drop bug). Same normalisation: single-element array → scalar,
  // empty → undefined.

  /** Get the primary heating entity (first element if array). */
  const getPrimaryHeating = useCallback((room: RoomConfigYaml): string => {
    const he = room.heating_entity
    if (!he) return ''
    return Array.isArray(he) ? he[0] || '' : he
  }, [])

  /** Get additional heating entities (2nd+ elements). */
  const getExtraHeatings = useCallback((room: RoomConfigYaml): string[] => {
    const he = room.heating_entity
    if (!he || !Array.isArray(he)) return []
    return he.slice(1)
  }, [])

  /** Update one heating_entity slot at the given index.
   *  V2 MEDIUM-1 fix: unified pad-and-set pattern handles scalar, array,
   *  and undefined input shapes uniformly. Pre-V2 the scalar branch only
   *  handled index 0/1, silently dropping typing at index >= 2. */
  const updateHeatingAt = useCallback(
    (roomName: string, index: number, value: string) => {
      const room = editedRooms[roomName]
      const current = room.heating_entity
      // Normalise to array upfront — eliminates special-case branches.
      let arr: string[]
      if (!current) arr = []
      else if (Array.isArray(current)) arr = [...current]
      else arr = [current] // scalar → length-1 array
      // Pad with empties up to the index, then set.
      while (arr.length <= index) arr.push('')
      arr[index] = value
      // Trim trailing empty strings before normalising.
      while (arr.length > 0 && arr[arr.length - 1] === '') arr.pop()
      const normalised =
        arr.length === 0 ? undefined : arr.length === 1 ? arr[0] : arr
      updateRoom(roomName, { heating_entity: normalised })
    },
    [editedRooms, updateRoom],
  )

  /** Append a new heating_entity slot. */
  const addHeatingSlot = useCallback(
    (roomName: string) => {
      const room = editedRooms[roomName]
      const current = room.heating_entity
      let arr: string[]
      if (!current) arr = ['']
      else if (Array.isArray(current)) arr = [...current, '']
      else arr = [current, '']
      updateRoom(roomName, { heating_entity: arr })
    },
    [editedRooms, updateRoom],
  )

  /** Remove the emitter row at the given index (paired removal of both
   *  trv and heating slots simultaneously). The backend's independent-list
   *  contract is preserved — if either list is shorter than the row
   *  index, only the longer side is trimmed. */
  const removeEmitterSlot = useCallback(
    (roomName: string, index: number) => {
      const room = editedRooms[roomName]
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
    },
    [editedRooms, updateRoom],
  )

  // INSTRUCTION-224E — MQTT valve_position list-form helpers. Mirror the
  // HA-side getPrimaryTrv / getExtraTrvs / updateTrvAt / addTrvSlot cluster
  // above; same normalisation rules (single-element list → scalar, empty
  // list → undefined). The valve_position value may be a string, a
  // RoomMqttTopicValue object (legacy with format/json_path), or a list
  // of strings. List-form is the only multi-emitter shape; lists of
  // MqttTopicInput objects are not supported (operator drops to scalar
  // edit for JSON-payload single-topic case).

  /** True when valve_position is a list of length >= 2 (multi-emitter MQTT). */
  const isMultiPositionTopic = useCallback((room: RoomConfigYaml): boolean => {
    const vp = room.mqtt_topics?.valve_position
    return Array.isArray(vp) && vp.length >= 2
  }, [])

  /** Primary valve_position topic — first list element, or the scalar itself. */
  const getPrimaryValvePositionTopic = useCallback((room: RoomConfigYaml): string => {
    const vp = room.mqtt_topics?.valve_position
    if (!vp) return ''
    if (Array.isArray(vp)) return vp[0] ?? ''
    if (typeof vp === 'string') return vp
    return vp.topic ?? ''
  }, [])

  /** Additional valve_position topics (2nd+ list elements). */
  const getExtraValvePositionTopics = useCallback((room: RoomConfigYaml): string[] => {
    const vp = room.mqtt_topics?.valve_position
    if (!Array.isArray(vp)) return []
    return vp.slice(1)
  }, [])

  /** Update valve_position topic at a specific index. Normalises shape:
   *  empty list → undefined, single-element list → scalar string. */
  const updateValvePositionAt = useCallback((roomName: string, index: number, value: string) => {
    const room = editedRooms[roomName]
    const current = room.mqtt_topics?.valve_position
    let arr: string[]
    if (!current) {
      arr = []
    } else if (Array.isArray(current)) {
      arr = [...current]
    } else if (typeof current === 'string') {
      arr = [current]
    } else {
      arr = [current.topic ?? '']
    }

    if (value) {
      arr[index] = value
    } else {
      arr.splice(index, 1)
    }

    const normalised: string | string[] | undefined =
      arr.length === 0 ? undefined : arr.length === 1 ? arr[0] : arr
    updateRoom(roomName, {
      mqtt_topics: { ...(room.mqtt_topics ?? {}), valve_position: normalised },
    })
  }, [editedRooms, updateRoom])

  /** Add an additional valve_position topic slot. */
  const addValvePositionSlot = useCallback((roomName: string) => {
    const room = editedRooms[roomName]
    const current = room.mqtt_topics?.valve_position
    let arr: string[]
    if (!current) {
      arr = ['', '']
    } else if (Array.isArray(current)) {
      arr = [...current, '']
    } else if (typeof current === 'string') {
      arr = [current, '']
    } else {
      arr = [current.topic ?? '', '']
    }
    updateRoom(roomName, {
      mqtt_topics: { ...(room.mqtt_topics ?? {}), valve_position: arr },
    })
  }, [editedRooms, updateRoom])

  /** Remove the valve_position topic at the given index. Re-normalises shape. */
  const removeValvePositionAt = useCallback((roomName: string, index: number) => {
    const room = editedRooms[roomName]
    const current = room.mqtt_topics?.valve_position
    if (!Array.isArray(current)) return
    const arr = [...current]
    arr.splice(index, 1)
    const normalised: string | string[] | undefined =
      arr.length === 0 ? undefined : arr.length === 1 ? arr[0] : arr
    updateRoom(roomName, {
      mqtt_topics: { ...(room.mqtt_topics ?? {}), valve_position: normalised },
    })
  }, [editedRooms, updateRoom])

  /** INSTRUCTION-581 — set a valve_setpoint or trv_setpoint value (string, list
   *  or undefined). Blank entries stay in local state until save. */
  const updateSetpointTopics = useCallback(
    (roomName: string, key: SetpointTopicKey, next: string | string[] | undefined) => {
      const room = editedRooms[roomName]
      updateRoom(roomName, { mqtt_topics: { ...(room.mqtt_topics ?? {}), [key]: next } })
    },
    [editedRooms, updateRoom],
  )

  /** Clear legacy HA fields for a room (on MQTT driver). */
  const clearLegacyHaFields = useCallback((name: string) => {
    updateRoom(name, {
      trv_entity: undefined,
      independent_sensor: undefined,
      heating_entity: undefined,
      occupancy_sensor: undefined,
      window_sensor: undefined,
    })
  }, [updateRoom])

  const addRoom = () => {
    const name = newName.trim().toLowerCase().replace(/\s+/g, '_')
    if (!name || editedRooms[name]) return
    setEditedRooms({
      ...editedRooms,
      [name]: { area_m2: 15, facing: 'interior', ceiling_m: 2.4 },
    })
    setNewName('')
  }

  const deleteRoom = (name: string) => {
    setEditedRooms((prev) => {
      const next = { ...prev }
      delete next[name]
      return next
    })
  }

  // ── Property dirty-gate + soft warnings (INSTRUCTION-335) ──
  const initialProperty = property ?? {}
  const propertyDirty =
    JSON.stringify(propertyState) !== JSON.stringify(initialProperty)
  const area = propertyState.total_floor_area_m2
  const areaInBand =
    typeof area === 'number' &&
    Number.isFinite(area) &&
    area >= PROPERTY_AREA_MIN_M2 &&
    area <= PROPERTY_AREA_MAX_M2
  // Dirty-scoped (M-2): an untouched/absent declaration never blocks Save; an
  // *edited* declaration must carry a valid in-band area.
  const areaGateBlocks = propertyDirty && !areaInBand
  const bedrooms = propertyState.bedrooms
  const bedroomsWarn =
    typeof bedrooms === 'number' &&
    (bedrooms < BEDROOMS_MIN || bedrooms > BEDROOMS_MAX)
  // Σ-area reconciliation — soft, non-blocking, ÷0-guarded.
  const sumRoomArea = Object.values(editedRooms).reduce(
    (s, r) => s + (typeof r.area_m2 === 'number' ? r.area_m2 : 0),
    0,
  )
  const reconcileWarn =
    typeof area === 'number' &&
    area > 0 &&
    Math.abs(sumRoomArea - area) / area > AREA_RECONCILIATION_TOLERANCE

  // ── Building-class dirty-gate + soft year warning (INSTRUCTION-369) ──
  const initialBuilding: BuildingState = {
    construction_year: construction_year ?? null,
    fabric_class: fabric_class ?? null,
  }
  const buildingDirty =
    JSON.stringify(buildingState) !== JSON.stringify(initialBuilding)
  const currentYear = new Date().getFullYear()
  const buildYear = buildingState.construction_year
  const buildYearWarn =
    typeof buildYear === 'number' &&
    Number.isFinite(buildYear) &&
    (buildYear < CONSTRUCTION_YEAR_MIN || buildYear > currentYear)
  // Controlled-select fidelity: render "Not set" for a stored value not in the
  // offered set (e.g. a literal `unknown`) WITHOUT writing the empty value back
  // into buildingState — only an active operator change mutates state. The
  // computed value always matches an existing <option> (a real fabric or the
  // empty "Not set"), so the controlled select never has an unmatched value.
  const fabricSelectValue =
    buildingState.fabric_class &&
    FABRIC_CLASS_OPTIONS.some((o) => o.value === buildingState.fabric_class)
      ? buildingState.fabric_class
      : ''

  // Rooms dirty-gate — clean BOTH sides (handoff-1).
  const cleanedRooms = cleanRoomsMap(editedRooms)
  const roomsDirty =
    JSON.stringify(cleanedRooms) !== JSON.stringify(cleanRoomsMap(rooms))

  // INSTRUCTION-373B — battery dirty-gate. Compare the rebuilt list (current
  // rooms + working batteries) against the rebuilt baseline (original rooms +
  // seeded batteries). Both sides go through the same rebuild so the gate is
  // like-with-like; a TRV rename that orphans an entry shows as dirty too.
  const rebuiltBatteryDevices = rebuildBatteryDevices(editedRooms, batteryWorking)
  const batteryDirty =
    JSON.stringify(rebuiltBatteryDevices) !==
    JSON.stringify(rebuildBatteryDevices(rooms, batteryDevices))

  // INSTRUCTION-572B — inference-mode dirty-gate.
  const inferenceDirty = inferenceMode !== storedInferenceMode

  const save = async () => {
    setSaveError(null)
    // §1.1: dirty-gated, whole-section, serialized awaits, order rooms →
    // property, abort on first failure (no later PATCH, no onRefetch).
    if (roomsDirty) {
      let ok = false
      try {
        ok = Boolean(await patch('rooms', cleanedRooms))
      } catch {
        ok = false
      }
      if (!ok) {
        setSaveError('Failed to save rooms. Your changes have not been applied.')
        return
      }
    }
    if (propertyDirty) {
      let ok = false
      try {
        ok = Boolean(await patch('property', propertyState))
      } catch {
        ok = false
      }
      if (!ok) {
        setSaveError('Failed to save property declaration. Your changes have not been applied.')
        return
      }
    }
    // INSTRUCTION-369 — third step: top-level building-class keys via the
    // `root` PATCH (merge — siblings survive). Same abort-on-first-failure
    // contract; fires only when dirty. Sends both keys (null = clear/pop); a
    // seeded `unknown` rides through unchanged (benign, `unknown` ≡ absent).
    if (buildingDirty) {
      let ok = false
      try {
        ok = Boolean(await patch('root', buildingState))
      } catch {
        ok = false
      }
      if (!ok) {
        setSaveError('Failed to save building details. Your changes have not been applied.')
        return
      }
    }
    // INSTRUCTION-373B — fourth step: per-device battery SoC list. Rebuild the
    // persisted list (union over all rooms of current device→battery
    // assignments; orphan-free, unique by device) and PATCH it. Same
    // abort-on-first-failure contract as the sibling sections; fires only when
    // dirty. Because the component holds ALL rooms (rooms prop) and is seeded
    // with ALL existing assignments (batteryDevices prop), the rebuild
    // reconstructs the full list — no cross-room clobber.
    if (batteryDirty) {
      let ok = false
      try {
        ok = Boolean(await patch('battery_devices', rebuiltBatteryDevices))
      } catch {
        ok = false
      }
      if (!ok) {
        setSaveError('Failed to save battery devices. Your changes have not been applied.')
        return
      }
    }
    // INSTRUCTION-572B — fifth step: the open-window inference mode. Same
    // abort-on-first-failure contract; fires only when dirty. The save
    // replaces the section, so the stored keys go with the mode.
    if (inferenceDirty && inferenceMode !== null) {
      let ok = false
      try {
        ok = Boolean(await patch('window_detection', writeInferenceMode(windowDetection, inferenceMode)))
      } catch {
        ok = false
      }
      if (!ok) {
        setSaveError('Failed to save open-window detection. The mode has not been changed.')
        return
      }
    }
    onRefetch()
  }

  /** Check if a room has any legacy HA entity fields set. */
  const hasLegacyHaFields = (room: RoomConfigYaml): boolean =>
    !!(room.trv_entity || room.independent_sensor || room.heating_entity || room.occupancy_sensor || room.window_sensor)

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-bold text-[var(--text)]">Rooms</h2>
        <button
          onClick={save}
          disabled={saving || !allValid || areaGateBlocks}
          className="flex items-center gap-2 px-4 py-2 rounded-lg bg-[var(--accent)] text-white text-sm font-medium hover:opacity-90 disabled:opacity-50"
        >
          {saving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />}
          Save Changes
        </button>
      </div>

      {saveError && (
        <div
          role="alert"
          className="px-4 py-3 rounded-lg border border-[var(--red)]/40 bg-[var(--red)]/10 text-sm text-[var(--text)]"
        >
          <div className="flex items-start gap-2">
            <span className="flex-1">{saveError}</span>
            <button
              type="button"
              onClick={() => setSaveError(null)}
              aria-label="Dismiss error"
              className="text-[var(--text-muted)] hover:text-[var(--text)] shrink-0"
            >
              <X size={14} />
            </button>
          </div>
        </div>
      )}

      {/* INSTRUCTION-335 — Property declaration (parity with StepRooms). The
          area band is a dirty-scoped client save-gate; the bedrooms band and
          the Σ-area reconciliation are soft, non-blocking warnings. The wizard
          remains the hard reconciliation gate at deploy. */}
      <div className="p-4 rounded-lg border border-[var(--border)] bg-[var(--bg-card)] space-y-3">
        <h3 className="text-sm font-medium text-[var(--text)]">Property</h3>
        <div className="grid grid-cols-2 gap-4">
          <div>
            <label
              htmlFor="property-total-area"
              className="block text-xs font-medium text-[var(--text)] mb-1"
            >
              Total Floor Area (m²)
            </label>
            <input
              id="property-total-area"
              type="number"
              step="1"
              min={PROPERTY_AREA_MIN_M2}
              max={PROPERTY_AREA_MAX_M2}
              value={propertyState.total_floor_area_m2 ?? ''}
              onChange={(e) =>
                setPropertyState((prev) => ({
                  ...prev,
                  total_floor_area_m2: e.target.value
                    ? parseFloat(e.target.value)
                    : undefined,
                }))
              }
              placeholder="e.g. 189"
              className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)] placeholder:text-[var(--text-muted)]"
            />
            {areaGateBlocks && (
              <p className="mt-1 text-xs text-[var(--red)]">
                Enter a total floor area between {PROPERTY_AREA_MIN_M2} and{' '}
                {PROPERTY_AREA_MAX_M2} m² to save the declaration.
              </p>
            )}
          </div>
          <div>
            <label
              htmlFor="property-bedrooms"
              className="block text-xs font-medium text-[var(--text)] mb-1"
            >
              Bedrooms — optional
            </label>
            <input
              id="property-bedrooms"
              type="number"
              step="1"
              min={BEDROOMS_MIN}
              max={BEDROOMS_MAX}
              value={propertyState.bedrooms ?? ''}
              onChange={(e) =>
                setPropertyState((prev) => ({
                  ...prev,
                  bedrooms: e.target.value
                    ? parseInt(e.target.value, 10)
                    : undefined,
                }))
              }
              className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
            />
            {bedroomsWarn && (
              <p className="mt-1 text-xs text-[var(--amber)]">
                Outside the typical range {BEDROOMS_MIN}–{BEDROOMS_MAX} — saved anyway.
              </p>
            )}
          </div>
        </div>
        {/* INSTRUCTION-369 — top-level building-class scalars (368), editable
            post-setup. Build year is a soft band (non-blocking warning, mirrors
            the bedrooms soft-band — NOT the area hard-gate); material is the
            §3.5 enum minus the literal `unknown`, with an empty "Not set". */}
        <div className="grid grid-cols-2 gap-4">
          <div>
            <label
              htmlFor="building-construction-year"
              className="block text-xs font-medium text-[var(--text)] mb-1"
            >
              Build Year — optional
            </label>
            <input
              id="building-construction-year"
              type="number"
              step="1"
              min={CONSTRUCTION_YEAR_MIN}
              max={currentYear}
              value={buildingState.construction_year ?? ''}
              onChange={(e) =>
                setBuildingState((prev) => ({
                  ...prev,
                  construction_year: e.target.value
                    ? parseInt(e.target.value, 10)
                    : null,
                }))
              }
              placeholder="e.g. 2016"
              className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)] placeholder:text-[var(--text-muted)]"
            />
            {buildYearWarn && (
              <p className="mt-1 text-xs text-[var(--amber)]">
                Outside the typical range {CONSTRUCTION_YEAR_MIN}–{currentYear} — saved anyway.
              </p>
            )}
          </div>
          <div>
            <label
              htmlFor="building-fabric-class"
              className="block text-xs font-medium text-[var(--text)] mb-1"
            >
              Material — optional
            </label>
            <select
              id="building-fabric-class"
              value={fabricSelectValue}
              onChange={(e) =>
                setBuildingState((prev) => ({
                  ...prev,
                  fabric_class: e.target.value || null,
                }))
              }
              className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
            >
              <option value="">Not set</option>
              {FABRIC_CLASS_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </div>
        </div>
        {reconcileWarn && (
          <p className="text-xs text-[var(--amber)]">
            Declared floor area differs from the sum of room areas by more than{' '}
            {Math.round(AREA_RECONCILIATION_TOLERANCE * 100)}%. Check the room
            areas or the declared total.
          </p>
        )}
      </div>

      {/* Add room */}
      <div className="flex gap-2">
        <input
          type="text"
          value={newName}
          onChange={(e) => setNewName(e.target.value)}
          placeholder="New room name"
          className="flex-1 px-3 py-2 rounded-lg border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)] placeholder:text-[var(--text-muted)]"
          onKeyDown={(e) => e.key === 'Enter' && addRoom()}
        />
        <button
          onClick={addRoom}
          disabled={!newName.trim()}
          className="flex items-center gap-2 px-3 py-2 rounded-lg border border-[var(--border)] text-sm hover:bg-[var(--bg)] disabled:opacity-50"
        >
          <Plus size={14} />
          Add
        </button>
      </div>

      {/* Room list */}
      <div className="space-y-3">
        {Object.entries(editedRooms).map(([name, room]) => (
          <div
            key={name}
            className="p-4 rounded-lg border border-[var(--border)] bg-[var(--bg-card)] space-y-3"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-medium text-[var(--text)]">
                {name.replace(/_/g, ' ')}
              </h3>
              <button
                onClick={() => deleteRoom(name)}
                className="text-[var(--text-muted)] hover:text-[var(--red)]"
              >
                <Trash2 size={14} />
              </button>
            </div>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                Display name
              </label>
              <input
                type="text"
                value={room.display_name ?? ''}
                maxLength={ROOM_DISPLAY_NAME_MAX}
                onChange={(e) =>
                  updateRoom(name, { display_name: e.target.value || undefined })
                }
                className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
              />
              <p className="mt-1 text-xs text-[var(--text-muted)]">
                Shown on the room pages. The room's configured name is unchanged and is what the system uses.
                {' '}({(room.display_name ?? '').length}/{ROOM_DISPLAY_NAME_MAX})
              </p>
            </div>
            <div className="grid grid-cols-4 gap-3">
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">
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
                <label className="block text-xs text-[var(--text-muted)] mb-1">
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
                <label className="block text-xs text-[var(--text-muted)] mb-1">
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
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">
                  Emitter (kW)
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
                  placeholder="Auto"
                  className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)] placeholder:text-[var(--text-muted)] disabled:opacity-50"
                />
              </div>
              {/* Emitter type — INSTRUCTION-333 parity: the sole per-room τ
                  lever, editable after setup (StepRooms↔RoomSettings parity).
                  'None' couples identically to the wizard: forces emitter_kw 0;
                  switching away clears it (undefined dropped by JSON.stringify,
                  full-section overwrite by restore_redacted, area×0.1 re-applies
                  at load) so a no-emitter room never persists a 0-output rad. */}
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">
                  Emitter Type
                </label>
                <select
                  value={room.emitter_type || ''}
                  onChange={(e) => {
                    const val = e.target.value as 'radiator' | 'ufh' | 'fan_coil' | 'none'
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
            </div>
            {/* Control mode — driver-agnostic */}
            <div className="grid grid-cols-4 gap-3">
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">
                  Control Mode
                </label>
                <select
                  value={room.control_mode || (driver === 'mqtt' ? 'none' : 'indirect')}
                  onChange={(e) => {
                    const mode = e.target.value as 'indirect' | 'direct' | 'none'
                    const changes: Partial<RoomConfigYaml> = { control_mode: mode }
                    if (mode !== 'direct') {
                      changes.valve_hardware = undefined
                      changes.valve_scale = undefined
                      changes.trv_name = undefined
                    } else {
                      changes.valve_hardware = room.valve_hardware || 'generic'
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
              {room.control_mode === 'direct' && driver !== 'mqtt' && (
                <>
                  <div>
                    <label className="block text-xs text-[var(--text-muted)] mb-1">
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
                  {!isMultiEmitter(room.trv_entity) && (
                    <div>
                      <label className="block text-xs text-[var(--text-muted)] mb-1">
                        TRV Name
                      </label>
                      <input
                        type="text"
                        value={room.trv_name ?? ''}
                        onChange={(e) => updateRoom(name, { trv_name: e.target.value })}
                        className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                      />
                    </div>
                  )}
                  {room.valve_hardware === 'direct_type1' && (
                    <div>
                      <label className="block text-xs text-[var(--text-muted)] mb-1">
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
                </>
              )}
              {room.control_mode === 'none' && (
                <div data-testid={`fixed-setpoint-${name}`}>
                  <label className="block text-xs text-[var(--text-muted)] mb-1">
                    Fixed Setpoint (°C)
                  </label>
                  <input
                    type="number"
                    min={10}
                    max={25}
                    step={0.5}
                    value={room.fixed_setpoint ?? ''}
                    placeholder="Uses global comfort"
                    onChange={(e) => {
                      const raw = e.target.value
                      if (raw === '') {
                        updateRoom(name, { fixed_setpoint: undefined })
                        return
                      }
                      const val = parseFloat(raw)
                      if (isNaN(val) || val < 10 || val > 25) return
                      updateRoom(name, { fixed_setpoint: val })
                    }}
                    className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)] placeholder:text-[var(--text-muted)]"
                  />
                  <p className="text-xs text-[var(--text-muted)] mt-1">
                    Use when the room has a manual TRV that caps below comfort temp.
                  </p>
                </div>
              )}
            </div>

            {/* Driver-branched entity/topic fields */}
            {driver === 'mqtt' ? (
              <div className="space-y-3">
                {!getTopicString(room.mqtt_topics?.room_temp) && (
                  <div
                    role="alert"
                    className="rounded-md border border-[var(--amber)]/40 bg-[var(--amber)]/10 px-3 py-2 text-xs text-[var(--amber)]"
                  >
                    No Room Temp Topic set — this room will display &quot;--&quot; until a topic is
                    provided and a publisher sends a numeric value.
                  </div>
                )}
                <TopicField
                  label="Room Temp Topic"
                  value={getTopicString(room.mqtt_topics?.room_temp)}
                  onChange={(v) =>
                    updateRoom(name, {
                      mqtt_topics: {
                        ...room.mqtt_topics,
                        room_temp: setTopicString(room.mqtt_topics?.room_temp, v),
                      },
                    })
                  }
                  placeholder={`rooms/${name}/temp`}
                />
                {/* INSTRUCTION-224E — list-form valve_position editor for MQTT
                    multi-emitter zones. Mirrors the HA-side trv_entity editor.
                    Primary input + `+` adds slots; extra inputs each have a
                    remove button. Single-emitter operators see one input + `+`. */}
                <div>
                  <label className="block text-xs text-[var(--text-muted)] mb-1">
                    {isMultiPositionTopic(room) ? 'Valve Position Topics' : 'Valve Position Topic'}
                  </label>
                  <div className="space-y-1.5">
                    <div className="flex items-end gap-2">
                      <div className="flex-1">
                        <TopicField
                          label=""
                          value={getPrimaryValvePositionTopic(room)}
                          onChange={(v) => updateValvePositionAt(name, 0, v)}
                          placeholder={`rooms/${name}/valve`}
                        />
                      </div>
                      <button
                        onClick={() => addValvePositionSlot(name)}
                        className="mb-0.5 px-2 py-1.5 rounded border border-[var(--border)] text-xs font-medium text-[var(--text-muted)] hover:bg-[var(--bg)] hover:text-[var(--text)]"
                        title="Add additional valve position topic (multi-emitter)"
                      >
                        <Plus size={14} />
                      </button>
                    </div>
                    {getExtraValvePositionTopics(room).map((topic, i) => (
                      <div key={`vp-${i + 1}`} className="flex items-end gap-2">
                        <div className="flex-1">
                          <TopicField
                            label={`Valve Position Topic ${i + 2}`}
                            value={topic}
                            onChange={(v) => updateValvePositionAt(name, i + 1, v)}
                            placeholder={`rooms/${name}/valve/emitter${i + 2}`}
                          />
                        </div>
                        <button
                          onClick={() => removeValvePositionAt(name, i + 1)}
                          className="mb-0.5 px-2 py-1.5 rounded border border-[var(--border)] text-xs text-[var(--text-muted)] hover:text-[var(--red)]"
                          title="Remove this topic"
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
                {/* INSTRUCTION-581 — list-form output topics. A list publishes
                    the same value to every topic (backend: INSTRUCTION-222B). */}
                <TopicListField
                  label="Valve Setpoint Topic"
                  labelPlural="Valve Setpoint Topics"
                  value={room.mqtt_topics?.valve_setpoint}
                  onChange={(next) => updateSetpointTopics(name, 'valve_setpoint', next)}
                  placeholder={`rooms/${name}/valve/set`}
                  extraPlaceholder={(n) => `rooms/${name}/valve/set/emitter${n}`}
                  addTitle="Add additional valve setpoint topic (multi-emitter)"
                />
                <TopicListField
                  label="TRV Setpoint Topic"
                  labelPlural="TRV Setpoint Topics"
                  value={room.mqtt_topics?.trv_setpoint}
                  onChange={(next) => updateSetpointTopics(name, 'trv_setpoint', next)}
                  placeholder={`rooms/${name}/setpoint`}
                  extraPlaceholder={(n) => `rooms/${name}/setpoint/emitter${n}`}
                  addTitle="Add additional TRV setpoint topic (multi-emitter)"
                />
                {/* INSTRUCTION-669D — the Type 2 output topics (INSTRUCTION-669C). */}
                <TopicListField
                  label="Valve Closing Degree Topic"
                  labelPlural="Valve Closing Degree Topics"
                  value={room.mqtt_topics?.valve_closing_degree}
                  onChange={(next) => updateSetpointTopics(name, 'valve_closing_degree', next)}
                  placeholder={`rooms/${name}/closing/set`}
                  extraPlaceholder={(n) => `rooms/${name}/closing/set/emitter${n}`}
                  addTitle="Add additional valve closing degree topic (multi-emitter)"
                />
                <TopicListField
                  label="TRV External Temperature Topic"
                  labelPlural="TRV External Temperature Topics"
                  value={room.mqtt_topics?.trv_external_temperature}
                  onChange={(next) => updateSetpointTopics(name, 'trv_external_temperature', next)}
                  placeholder={`rooms/${name}/external_temperature/set`}
                  extraPlaceholder={(n) => `rooms/${name}/external_temperature/set/emitter${n}`}
                  addTitle="Add additional TRV external temperature topic (multi-emitter)"
                />
                {/* INSTRUCTION-627B — the topic on which the TRV reports its
                    setpoint, and its JSON key. A list of two or more is set
                    in the configuration file and is shown, not changed. */}
                {readbackTopics(room.mqtt_topics?.trv_setpoint_readback).length >= 2 ? (
                  <div data-testid={`${name}-trv-readback-list`}>
                    <label className="block text-xs text-[var(--text-muted)] mb-1">
                      TRV Setpoint Readback Topics
                    </label>
                    <p className="px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-xs text-[var(--text-muted)]">
                      Topics set: {readbackTopics(room.mqtt_topics?.trv_setpoint_readback).join(', ')}.
                      Change this list in the configuration file.
                    </p>
                  </div>
                ) : (
                  <div className="grid grid-cols-2 gap-3">
                    <TopicField
                      label="TRV Setpoint Readback Topic"
                      value={readbackTopic(room.mqtt_topics?.trv_setpoint_readback)}
                      onChange={(v) =>
                        updateRoom(name, {
                          mqtt_topics: {
                            ...room.mqtt_topics,
                            trv_setpoint_readback: writeReadback(room.mqtt_topics?.trv_setpoint_readback, {
                              topic: v,
                              jsonPath: readbackJsonPath(room.mqtt_topics?.trv_setpoint_readback),
                            }),
                          },
                        })
                      }
                      placeholder={`rooms/${name}/setpoint/state`}
                      helpText={TRV_READBACK.topic}
                    />
                    {readbackTopic(room.mqtt_topics?.trv_setpoint_readback) && (
                      <div>
                        <label
                          htmlFor={`${name}-trv-readback-json-key`}
                          className="text-xs text-[var(--text-muted)] mb-1 block"
                        >
                          TRV Setpoint Readback JSON Key
                        </label>
                        <input
                          id={`${name}-trv-readback-json-key`}
                          type="text"
                          value={readbackJsonPath(room.mqtt_topics?.trv_setpoint_readback)}
                          placeholder="occupied_heating_setpoint"
                          onChange={(e) =>
                            updateRoom(name, {
                              mqtt_topics: {
                                ...room.mqtt_topics,
                                trv_setpoint_readback: writeReadback(room.mqtt_topics?.trv_setpoint_readback, {
                                  topic: readbackTopic(room.mqtt_topics?.trv_setpoint_readback),
                                  jsonPath: e.target.value,
                                }),
                              },
                            })
                          }
                          className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                        />
                      </div>
                    )}
                  </div>
                )}
                {/* INSTRUCTION-668C — the topic on which the TRV reports the
                    temperature at its own head (INSTRUCTION-668B), and its
                    JSON key. A list of two or more is set in the configuration
                    file and is shown, not changed. */}
                {readbackTopics(room.mqtt_topics?.trv_temperature).length >= 2 ? (
                  <div data-testid={`${name}-trv-temperature-list`}>
                    <label className="block text-xs text-[var(--text-muted)] mb-1">
                      TRV Temperature Topics
                    </label>
                    <p className="px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-xs text-[var(--text-muted)]">
                      Topics set: {readbackTopics(room.mqtt_topics?.trv_temperature).join(', ')}.
                      Change this list in the configuration file.
                    </p>
                  </div>
                ) : (
                  <div className="grid grid-cols-2 gap-3">
                    <TopicField
                      label="TRV Temperature Topic"
                      value={readbackTopic(room.mqtt_topics?.trv_temperature)}
                      onChange={(v) =>
                        updateRoom(name, {
                          mqtt_topics: {
                            ...room.mqtt_topics,
                            trv_temperature: writeReadback(room.mqtt_topics?.trv_temperature, {
                              topic: v,
                              jsonPath: readbackJsonPath(room.mqtt_topics?.trv_temperature),
                            }),
                          },
                        })
                      }
                      placeholder={`rooms/${name}/trv/temperature`}
                      helpText={TRV_TEMPERATURE.topic}
                    />
                    {readbackTopic(room.mqtt_topics?.trv_temperature) && (
                      <div>
                        <label
                          htmlFor={`${name}-trv-temperature-json-key`}
                          className="text-xs text-[var(--text-muted)] mb-1 block"
                        >
                          TRV Temperature JSON Key
                        </label>
                        <input
                          id={`${name}-trv-temperature-json-key`}
                          type="text"
                          value={readbackJsonPath(room.mqtt_topics?.trv_temperature)}
                          placeholder="local_temperature"
                          onChange={(e) =>
                            updateRoom(name, {
                              mqtt_topics: {
                                ...room.mqtt_topics,
                                trv_temperature: writeReadback(room.mqtt_topics?.trv_temperature, {
                                  topic: readbackTopic(room.mqtt_topics?.trv_temperature),
                                  jsonPath: e.target.value,
                                }),
                              },
                            })
                          }
                          className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                        />
                      </div>
                    )}
                  </div>
                )}
                {/* INSTRUCTION-669D — the setpoint limits of the room's TRV
                    (INSTRUCTION-669B). Empty leaves the key out. */}
                <div data-testid={`${name}-trv-limits`}>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label htmlFor={`${name}-trv-min`} className="block text-xs text-[var(--text-muted)] mb-1">
                        TRV Setpoint Minimum (°C)
                      </label>
                      <input
                        id={`${name}-trv-min`}
                        type="number"
                        step="0.5"
                        value={limitToInput(room.trv_setpoint_min_c)}
                        onChange={(e) => updateRoom(name, { trv_setpoint_min_c: limitFromInput(e.target.value) })}
                        className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
                      />
                    </div>
                    <div>
                      <label htmlFor={`${name}-trv-max`} className="block text-xs text-[var(--text-muted)] mb-1">
                        TRV Setpoint Maximum (°C)
                      </label>
                      <input
                        id={`${name}-trv-max`}
                        type="number"
                        step="0.5"
                        value={limitToInput(room.trv_setpoint_max_c)}
                        onChange={(e) => updateRoom(name, { trv_setpoint_max_c: limitFromInput(e.target.value) })}
                        className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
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
                    <TopicField
                      label="Occupancy Topic"
                      value={room.mqtt_topics?.occupancy_sensor || ''}
                      onChange={(v) =>
                        updateRoom(name, {
                          mqtt_topics: {
                            ...room.mqtt_topics,
                            occupancy_sensor: v || undefined,
                          },
                        })
                      }
                      placeholder={`rooms/${name}/occupancy`}
                    />
                  }
                  sensorConfigured={!!room.mqtt_topics?.occupancy_sensor}
                  idPrefix={`${name}-mqtt`}
                />
                {/* INSTRUCTION-604B — the MQTT window contact, its JSON key, the invert
                    option and the contact delay (the 572D field, MQTT limb). */}
                <div className="grid grid-cols-2 gap-3">
                  <TopicField
                    label="Window Sensor Topic"
                    value={windowTopic(room.mqtt_topics?.window_sensor)}
                    onChange={(v) =>
                      updateRoom(name, {
                        mqtt_topics: {
                          ...room.mqtt_topics,
                          window_sensor: writeWindowTopic(room.mqtt_topics?.window_sensor, {
                            topic: v,
                            jsonPath: windowJsonPath(room.mqtt_topics?.window_sensor),
                            invert: windowInvert(room.mqtt_topics?.window_sensor),
                          }),
                        },
                      })
                    }
                    placeholder={`rooms/${name}/window`}
                    helpText={WINDOW.sensor}
                  />
                  {windowTopic(room.mqtt_topics?.window_sensor) && (
                    <div>
                      <label
                        htmlFor={`${name}-window-json-key`}
                        className="text-xs text-[var(--text-muted)] mb-1 block"
                      >
                        Window Sensor JSON Key
                      </label>
                      <input
                        id={`${name}-window-json-key`}
                        type="text"
                        value={windowJsonPath(room.mqtt_topics?.window_sensor)}
                        placeholder="contact"
                        onChange={(e) =>
                          updateRoom(name, {
                            mqtt_topics: {
                              ...room.mqtt_topics,
                              window_sensor: writeWindowTopic(room.mqtt_topics?.window_sensor, {
                                topic: windowTopic(room.mqtt_topics?.window_sensor),
                                jsonPath: e.target.value,
                                invert: windowInvert(room.mqtt_topics?.window_sensor),
                              }),
                            },
                          })
                        }
                        className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-xs text-[var(--text)] placeholder:text-[var(--text-muted)]"
                      />
                    </div>
                  )}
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
                  {windowTopic(room.mqtt_topics?.window_sensor) && (
                    <div>
                      <label
                        htmlFor={`${name}-window-open-delay`}
                        className="text-xs text-[var(--text-muted)] mb-1 flex items-center gap-1"
                      >
                        Window Open Delay (s)
                        <HelpTip text={WINDOW_DELAY.help} size={12} />
                      </label>
                      <input
                        id={`${name}-window-open-delay`}
                        type="number"
                        min={WINDOW_OPEN_DELAY_MIN_S}
                        max={WINDOW_OPEN_DELAY_MAX_S}
                        step={1}
                        value={room.window_open_delay_s ?? ''}
                        placeholder="60"
                        aria-label={`Window open delay in seconds, ${name}`}
                        onChange={(e) =>
                          updateRoom(name, { window_open_delay_s: parseWindowOpenDelay(e.target.value) })
                        }
                        className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-xs text-[var(--text)] placeholder:text-[var(--text-muted)]"
                      />
                    </div>
                  )}
                </div>

                {/* Legacy HA config — render read-only muted if present */}
                {hasLegacyHaFields(room) && (
                  <div className="mt-4 pt-3 border-t border-[var(--border)] space-y-2">
                    <h4 className="text-xs font-medium text-[var(--text-muted)] uppercase tracking-wider">
                      Legacy HA config — not active on MQTT driver
                    </h4>
                    {room.trv_entity && (
                      <p className="text-xs text-[var(--text-muted)]">
                        TRV Entity: {Array.isArray(room.trv_entity) ? room.trv_entity.join(', ') : room.trv_entity}
                      </p>
                    )}
                    {room.independent_sensor && (
                      <p className="text-xs text-[var(--text-muted)]">
                        Temp Sensor: {room.independent_sensor}
                      </p>
                    )}
                    {room.heating_entity && (
                      <p className="text-xs text-[var(--text-muted)]">
                        Heating Entity: {room.heating_entity}
                      </p>
                    )}
                    {room.occupancy_sensor && (
                      <p className="text-xs text-[var(--text-muted)]">
                        Occupancy Sensor: {room.occupancy_sensor}
                      </p>
                    )}
                    {room.window_sensor && (
                      <p className="text-xs text-[var(--text-muted)]">
                        Window Sensor: {room.window_sensor}
                      </p>
                    )}
                    <button
                      onClick={() => clearLegacyHaFields(name)}
                      className="text-xs px-2 py-1 rounded border border-[var(--border)] text-[var(--text-muted)] hover:text-[var(--red)] hover:border-[var(--red)] transition-colors"
                    >
                      Clear legacy HA fields
                    </button>
                  </div>
                )}
              </div>
            ) : (
              <div className="space-y-3">
                {/* INSTRUCTION-231D — paired per-emitter rows. rowCount =
                    max(trvLen, heLen, 1); each row pairs a TRV input with a
                    Heating input and a remove button (when rowCount > 1).
                    The "Add emitter" button extends both lists simultaneously. */}
                {(() => {
                  const trv = room.trv_entity
                  const he = room.heating_entity
                  const trvLen = !trv ? 0 : Array.isArray(trv) ? trv.length : 1
                  const heLen = !he ? 0 : Array.isArray(he) ? he.length : 1
                  const rowCount = Math.max(trvLen, heLen, 1)
                  return Array.from({ length: rowCount }, (_, i) => {
                    const trvValue =
                      i === 0 ? getPrimaryTrv(room) : getExtraTrvs(room)[i - 1] || ''
                    const heValue =
                      i === 0
                        ? getPrimaryHeating(room)
                        : getExtraHeatings(room)[i - 1] || ''
                    const trvLabel = i === 0 ? 'TRV Entity' : `TRV Entity ${i + 1}`
                    const heLabel =
                      i === 0 ? 'Heating Entity' : `Heating Entity ${i + 1}`
                    const trvBatteryLabel =
                      i === 0 ? 'TRV Battery' : `TRV Battery ${i + 1}`
                    return (
                      <div key={`emitter-row-${i}`} className="space-y-2">
                        <div className="flex items-end gap-2">
                          <div className="flex-1 grid grid-cols-2 gap-3">
                            <EntityField
                              label={trvLabel}
                              value={trvValue}
                              friendlyName={resolved[trvValue]?.friendly_name}
                              state={resolved[trvValue]?.state}
                              unit={resolved[trvValue]?.unit}
                              placeholder="climate.room_trv"
                              onChange={(v) => updateTrvAt(name, i, v)}
                            />
                            <EntityField
                              label={heLabel}
                              value={heValue}
                              friendlyName={resolved[heValue]?.friendly_name}
                              state={resolved[heValue]?.state}
                              unit={resolved[heValue]?.unit}
                              placeholder="sensor.<room>_heating or number.<room>_valve_position"
                              onChange={(v) => updateHeatingAt(name, i, v)}
                            />
                          </div>
                          {rowCount > 1 && (
                            <button
                              onClick={() => removeEmitterSlot(name, i)}
                              className="mb-0.5 px-2 py-1.5 rounded border border-[var(--border)] text-xs text-[var(--text-muted)] hover:text-[var(--red)]"
                              title={`Remove emitter ${i + 1}`}
                              aria-label={`Remove emitter ${i + 1}`}
                            >
                              <Trash2 size={14} />
                            </button>
                          )}
                        </div>
                        {/* INSTRUCTION-373B — per-TRV battery entity. Keyed to
                            this row's TRV (the device); only rendered when the
                            TRV is set. heating_entity gets no battery field. */}
                        {trvValue && (
                          <div className="grid grid-cols-2 gap-3">
                            <EntityField
                              label={trvBatteryLabel}
                              value={batteryFor(trvValue, name)}
                              friendlyName={resolved[batteryFor(trvValue, name)]?.friendly_name}
                              state={resolved[batteryFor(trvValue, name)]?.state}
                              unit={resolved[batteryFor(trvValue, name)]?.unit}
                              placeholder="sensor.room_trv_battery"
                              onChange={(v) => setBatteryFor(trvValue, name, v)}
                            />
                          </div>
                        )}
                      </div>
                    )
                  })
                })()}
                <button
                  onClick={() => {
                    addTrvSlot(name)
                    addHeatingSlot(name)
                  }}
                  className="flex items-center gap-1 px-2 py-1.5 rounded border border-[var(--border)] text-xs font-medium text-[var(--text-muted)] hover:bg-[var(--bg)] hover:text-[var(--text)]"
                  title="Add emitter"
                  aria-label="Add emitter"
                >
                  <Plus size={14} /> Add emitter
                </button>
                <div className="grid grid-cols-2 gap-3">
                  <EntityField
                    label="Temp Sensor"
                    value={room.independent_sensor || ''}
                    friendlyName={resolved[room.independent_sensor || '']?.friendly_name}
                    state={resolved[room.independent_sensor || '']?.state}
                    unit={resolved[room.independent_sensor || '']?.unit}
                    placeholder="sensor.room_temp"
                    onChange={(v) => updateRoom(name, { independent_sensor: v || undefined })}
                  />
                  {/* INSTRUCTION-373B — temp-sensor battery; device =
                      independent_sensor, only when that sensor is set. */}
                  {room.independent_sensor && (
                    <EntityField
                      label="Temp Sensor Battery"
                      value={batteryFor(room.independent_sensor, name)}
                      friendlyName={resolved[batteryFor(room.independent_sensor, name)]?.friendly_name}
                      state={resolved[batteryFor(room.independent_sensor, name)]?.state}
                      unit={resolved[batteryFor(room.independent_sensor, name)]?.unit}
                      placeholder="sensor.room_temp_battery"
                      onChange={(v) => setBatteryFor(room.independent_sensor!, name, v)}
                    />
                  )}
                </div>
                <OccupancyFields
                  room={room}
                  onChange={(changes) => updateRoom(name, changes)}
                  sensorSlot={
                    <EntityField
                      label="Occupancy Sensor"
                      value={room.occupancy_sensor || ''}
                      friendlyName={resolved[room.occupancy_sensor || '']?.friendly_name}
                      state={resolved[room.occupancy_sensor || '']?.state}
                      unit={resolved[room.occupancy_sensor || '']?.unit}
                      placeholder="binary_sensor.room_presence"
                      onChange={(v) => updateRoom(name, { occupancy_sensor: v || undefined })}
                    />
                  }
                  sensorConfigured={!!room.occupancy_sensor}
                  deviceClass={resolved[room.occupancy_sensor || '']?.device_class}
                  idPrefix={`${name}-ha`}
                />
                {/* INSTRUCTION-373B — occupancy-sensor battery; device =
                    occupancy_sensor, only when that sensor is set. */}
                {room.occupancy_sensor && (
                  <div className="grid grid-cols-2 gap-3">
                    <EntityField
                      label="Occupancy Battery"
                      value={batteryFor(room.occupancy_sensor, name)}
                      friendlyName={resolved[batteryFor(room.occupancy_sensor, name)]?.friendly_name}
                      state={resolved[batteryFor(room.occupancy_sensor, name)]?.state}
                      unit={resolved[batteryFor(room.occupancy_sensor, name)]?.unit}
                      placeholder="sensor.room_occupancy_battery"
                      onChange={(v) => setBatteryFor(room.occupancy_sensor!, name, v)}
                    />
                  </div>
                )}
                {/* INSTRUCTION-569F — the window contact, with the owner-ruling R5 help text. */}
                <div className="grid grid-cols-2 gap-3">
                  <EntityField
                    label="Window Sensor"
                    value={room.window_sensor || ''}
                    friendlyName={resolved[room.window_sensor || '']?.friendly_name}
                    state={resolved[room.window_sensor || '']?.state}
                    unit={resolved[room.window_sensor || '']?.unit}
                    placeholder="binary_sensor.room_window_contact"
                    onChange={(v) => updateRoom(name, { window_sensor: v || undefined })}
                    helpText={WINDOW.sensor}
                  />
                  {/* INSTRUCTION-572D — the contact delay, only when the room has a contact. */}
                  {room.window_sensor && (
                    <div>
                      <label
                        htmlFor={`${name}-window-open-delay`}
                        className="text-xs text-[var(--text-muted)] mb-1 flex items-center gap-1"
                      >
                        Window Open Delay (s)
                        <HelpTip text={WINDOW_DELAY.help} size={12} />
                      </label>
                      <input
                        id={`${name}-window-open-delay`}
                        type="number"
                        min={WINDOW_OPEN_DELAY_MIN_S}
                        max={WINDOW_OPEN_DELAY_MAX_S}
                        step={1}
                        value={room.window_open_delay_s ?? ''}
                        placeholder="60"
                        aria-label={`Window open delay in seconds, ${name}`}
                        onChange={(e) =>
                          updateRoom(name, { window_open_delay_s: parseWindowOpenDelay(e.target.value) })
                        }
                        className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-xs text-[var(--text)] placeholder:text-[var(--text-muted)]"
                      />
                    </div>
                  )}
                </div>
              </div>
            )}

            {/* INSTRUCTION-162A: Per-room auxiliary boolean output editor.
                Driver-aware (HA entity vs MQTT topic). Toggling off sets
                auxiliary_output to null which strips the YAML key on save. */}
            <div className="pt-3 border-t border-[var(--border)] space-y-2">
              <div>
                <h4 className="text-sm font-medium text-[var(--text)]">
                  Auxiliary output
                </h4>
                <p className="text-xs text-[var(--text-muted)]">
                  Per-room boolean output for direct electric heaters, panel heaters, etc.
                </p>
              </div>
              <AuxOutputEditor
                value={room.auxiliary_output}
                onChange={(next: AuxiliaryOutputYaml | null) =>
                  updateRoom(name, { auxiliary_output: next })
                }
                onValidityChange={(valid) =>
                  setAuxValidByRoom((prev) =>
                    prev[name] === valid ? prev : { ...prev, [name]: valid }
                  )
                }
                driver={driver}
                controlMode={room.control_mode}
                resolved={resolved}
              />
            </div>
          </div>
        ))}
      </div>

      {/* INSTRUCTION-572B — the open-window inference mode, for both drivers.
          Save Changes stores it with the rooms. */}
      <div
        className="p-4 rounded-lg border border-[var(--border)] bg-[var(--bg-card)]"
        data-testid="window-inference-settings"
      >
        <WindowInferenceChooser
          name="settings-window-inference"
          value={inferenceMode}
          onChange={setInferenceMode}
        />
      </div>
    </div>
  )
}
