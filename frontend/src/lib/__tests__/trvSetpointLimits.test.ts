// INSTRUCTION-669D — the setpoint-limit helpers. Cases L1 to L3.
import { describe, it, expect } from 'vitest'
import { limitFromInput, limitsNotice, limitToInput } from '../trvSetpointLimits'

describe('trvSetpointLimits (INSTRUCTION-669D)', () => {
  it('L1: limitFromInput gives a finite number, or undefined for an empty or unreadable field', () => {
    expect(limitFromInput('30')).toBe(30)
    expect(limitFromInput(' 7.5 ')).toBe(7.5)
    expect(limitFromInput('-2')).toBe(-2)
    expect(limitFromInput('')).toBeUndefined()
    expect(limitFromInput('   ')).toBeUndefined()
    expect(limitFromInput('abc')).toBeUndefined()
    expect(limitFromInput('Infinity')).toBeUndefined()
  })

  it('L2: limitToInput shows a finite number and nothing else', () => {
    expect(limitToInput(30)).toBe('30')
    expect(limitToInput(7.5)).toBe('7.5')
    expect(limitToInput(undefined)).toBe('')
    expect(limitToInput('30')).toBe('')
    expect(limitToInput(Number.NaN)).toBe('')
    expect(limitToInput(true)).toBe('')
  })

  it('L3: limitsNotice reports a pair that the backend does not use', () => {
    expect(limitsNotice(undefined, undefined)).toBeNull()
    expect(limitsNotice(5, 30)).toBeNull()
    expect(limitsNotice(20, 20)).toBeNull()
    expect(limitsNotice(5, undefined)).toMatch(/Set both limits/)
    expect(limitsNotice(undefined, 30)).toMatch(/Set both limits/)
    expect(limitsNotice(31, 30)).toMatch(/minimum is above the maximum/)
  })
})
