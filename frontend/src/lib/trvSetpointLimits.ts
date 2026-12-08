/**
 * INSTRUCTION-669D — the setpoint limits of an MQTT room's TRV
 * (`trv_setpoint_min_c`, `trv_setpoint_max_c`, INSTRUCTION-669B).
 *
 * The backend reads the two keys only when both are finite numbers with the
 * minimum not above the maximum; any other value gives no limits and one
 * warning at start, so the room's TRV setpoint is not clamped.
 */

/** The stored value of a limit field: a finite number, or undefined for an
 *  empty or unreadable field (the key is then left out). */
export function limitFromInput(text: string): number | undefined {
  if (text.trim() === '') return undefined
  const v = Number(text)
  return Number.isFinite(v) ? v : undefined
}

/** The text shown in a limit field: the stored number, or empty. A stored
 *  value that is not a finite number (a hand-edited file) shows as empty. */
export function limitToInput(v: unknown): string {
  return typeof v === 'number' && Number.isFinite(v) ? String(v) : ''
}

/** A notice for a pair that the backend does not use, or null. */
export function limitsNotice(min: unknown, max: unknown): string | null {
  const hasMin = typeof min === 'number' && Number.isFinite(min)
  const hasMax = typeof max === 'number' && Number.isFinite(max)
  if (!hasMin && !hasMax) return null
  if (hasMin !== hasMax) return 'Set both limits. With one only, QSH does not clamp this room.'
  if ((min as number) > (max as number)) {
    return 'The minimum is above the maximum. QSH does not clamp this room.'
  }
  return null
}
