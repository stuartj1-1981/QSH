// INSTRUCTION-669D — the Settings fields of the Type 2 output topics
// (INSTRUCTION-669C) and of the TRV setpoint limits (INSTRUCTION-669B).
// Cases R1 to R7.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { RoomSettings } from '../RoomSettings'

const patchMock = vi.fn().mockResolvedValue({ ok: true })
vi.mock('../../../hooks/useConfig', () => ({
  usePatchConfig: () => ({ patch: patchMock, saving: false }),
}))
vi.mock('../../../hooks/useEntityResolve', () => ({
  useEntityResolve: () => ({ resolved: {} }),
}))

const room = (extra: Record<string, unknown> = {}) => ({
  bath: { area_m2: 6, facing: 'N', ceiling_m: 2.4, ...extra },
})

function renderForm(extra: Record<string, unknown> = {}, driver: 'ha' | 'mqtt' = 'mqtt') {
  render(<RoomSettings rooms={room(extra)} driver={driver} onRefetch={() => {}} />)
}

async function saved() {
  fireEvent.click(screen.getByRole('button', { name: /save changes/i }))
  await waitFor(() => expect(patchMock).toHaveBeenCalled())
  const [section, payload] = patchMock.mock.calls.at(-1)!
  expect(section).toBe('rooms')
  return payload.bath
}

const minInput = () => screen.getByLabelText('TRV Setpoint Minimum (°C)') as HTMLInputElement
const maxInput = () => screen.getByLabelText('TRV Setpoint Maximum (°C)') as HTMLInputElement

beforeEach(() => {
  patchMock.mockClear()
})

describe('RoomSettings Type 2 topics and TRV limits (INSTRUCTION-669D)', () => {
  it('R1: the MQTT driver shows both topic fields and both limit fields', () => {
    renderForm()
    expect(screen.getByText('Valve Closing Degree Topic')).toBeInTheDocument()
    expect(screen.getByText('TRV External Temperature Topic')).toBeInTheDocument()
    expect(minInput().value).toBe('')
    expect(maxInput().value).toBe('')
  })

  it('R2: the Home Assistant driver shows none of them', () => {
    renderForm({}, 'ha')
    expect(screen.queryByText('Valve Closing Degree Topic')).toBeNull()
    expect(screen.queryByText('TRV External Temperature Topic')).toBeNull()
    expect(screen.queryByTestId('bath-trv-limits')).toBeNull()
  })

  it('R3: typed topics are saved under the two keys', async () => {
    renderForm()
    fireEvent.change(screen.getByPlaceholderText('rooms/bath/closing/set'), { target: { value: 'z2m/bath/set/valve_closing_degree' } })
    fireEvent.change(screen.getByPlaceholderText('rooms/bath/external_temperature/set'), {
      target: { value: 'z2m/bath/set/external_temperature_input' },
    })
    const bath = await saved()
    expect(bath.mqtt_topics.valve_closing_degree).toBe('z2m/bath/set/valve_closing_degree')
    expect(bath.mqtt_topics.trv_external_temperature).toBe('z2m/bath/set/external_temperature_input')
  })

  it('R4: a stored list is shown with every topic and saved as it is', async () => {
    renderForm({ mqtt_topics: { valve_closing_degree: ['c/a', 'c/b'] } })
    expect(screen.getByText('Valve Closing Degree Topics')).toBeInTheDocument()
    expect(screen.getByDisplayValue('c/a')).toBeInTheDocument()
    expect(screen.getByDisplayValue('c/b')).toBeInTheDocument()
    // An edit elsewhere in the room, so that the form saves.
    fireEvent.change(minInput(), { target: { value: '5' } })
    const bath = await saved()
    expect(bath.mqtt_topics.valve_closing_degree).toEqual(['c/a', 'c/b'])
  })

  it('R5: typed limits are saved as numbers', async () => {
    renderForm()
    fireEvent.change(minInput(), { target: { value: '5' } })
    fireEvent.change(maxInput(), { target: { value: '30' } })
    const bath = await saved()
    expect(bath.trv_setpoint_min_c).toBe(5)
    expect(bath.trv_setpoint_max_c).toBe(30)
  })

  it('R6: emptied limits leave the keys out', async () => {
    renderForm({ trv_setpoint_min_c: 5, trv_setpoint_max_c: 30 })
    expect(minInput().value).toBe('5')
    expect(maxInput().value).toBe('30')
    fireEvent.change(minInput(), { target: { value: '' } })
    fireEvent.change(maxInput(), { target: { value: '' } })
    // The request body is JSON, which leaves out a key whose value is undefined.
    const bath = JSON.parse(JSON.stringify(await saved()))
    expect(bath).not.toHaveProperty('trv_setpoint_min_c')
    expect(bath).not.toHaveProperty('trv_setpoint_max_c')
  })

  it('R7: a minimum above the maximum shows the notice', () => {
    renderForm({ trv_setpoint_min_c: 31, trv_setpoint_max_c: 30 })
    expect(screen.getByText(/minimum is above the maximum/)).toBeInTheDocument()
  })
})
