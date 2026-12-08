// INSTRUCTION-669D — the wizard fields of the Type 2 output topics
// (INSTRUCTION-669C) and of the TRV setpoint limits (INSTRUCTION-669B).
// Cases W1 to W6.
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { StepRooms } from '../StepRooms'
import type { RoomConfigYaml } from '../../../types/config'

const BATH: RoomConfigYaml = { area_m2: 6, facing: 'N', ceiling_m: 2.4, control_mode: 'direct' }

function renderStep(driver: 'mqtt' | 'ha', room: RoomConfigYaml = BATH) {
  const onUpdate = vi.fn()
  render(<StepRooms config={{ driver, rooms: { bath: room } }} onUpdate={onUpdate} />)
  fireEvent.click(screen.getByText('bath'))
  return onUpdate
}

function lastBath(onUpdate: ReturnType<typeof vi.fn>): RoomConfigYaml {
  const lastCall = onUpdate.mock.calls.at(-1)
  expect(lastCall).toBeDefined()
  expect(lastCall![0]).toBe('rooms')
  return (lastCall![1] as Record<string, RoomConfigYaml>).bath
}

const pickerInput = (label: string) =>
  screen.getByText(label).closest('div')!.querySelector('input[type="text"]') as HTMLInputElement

describe('StepRooms Type 2 topics and TRV limits (INSTRUCTION-669D)', () => {
  it('W1: the MQTT driver shows the four fields', () => {
    renderStep('mqtt')
    expect(screen.getByText('Valve Closing Degree (optional)')).toBeInTheDocument()
    expect(screen.getByText('TRV External Temperature (optional)')).toBeInTheDocument()
    expect(screen.getByLabelText('TRV Setpoint Minimum (°C, optional)')).toBeInTheDocument()
    expect(screen.getByLabelText('TRV Setpoint Maximum (°C, optional)')).toBeInTheDocument()
  })

  it('W2: the Home Assistant driver shows none of them', () => {
    renderStep('ha')
    expect(screen.queryByText('Valve Closing Degree (optional)')).toBeNull()
    expect(screen.queryByText('TRV External Temperature (optional)')).toBeNull()
    expect(screen.queryByTestId('bath-wizard-trv-limits')).toBeNull()
  })

  it('W3: a typed closing-degree topic is saved under its key', () => {
    const onUpdate = renderStep('mqtt')
    fireEvent.change(pickerInput('Valve Closing Degree (optional)'), { target: { value: 'z2m/bath/set/valve_closing_degree' } })
    expect(lastBath(onUpdate).mqtt_topics?.valve_closing_degree).toBe('z2m/bath/set/valve_closing_degree')
  })

  it('W4: a typed external-temperature topic is saved under its key', () => {
    const onUpdate = renderStep('mqtt')
    fireEvent.change(pickerInput('TRV External Temperature (optional)'), {
      target: { value: 'z2m/bath/set/external_temperature_input' },
    })
    expect(lastBath(onUpdate).mqtt_topics?.trv_external_temperature).toBe('z2m/bath/set/external_temperature_input')
  })

  it('W5: a stored list is shown read-only, with every topic', () => {
    renderStep('mqtt', { ...BATH, mqtt_topics: { trv_external_temperature: ['e/a', 'e/b'] } })
    const note = screen.getByTestId('bath-wizard-trv-external-list')
    expect(note.textContent).toContain('e/a, e/b')
    expect(screen.queryByDisplayValue('e/a')).toBeNull()
  })

  it('W6: typed limits are numbers, and an emptied limit is undefined', () => {
    const onUpdate = renderStep('mqtt', { ...BATH, trv_setpoint_max_c: 30 })
    fireEvent.change(screen.getByLabelText('TRV Setpoint Minimum (°C, optional)'), { target: { value: '5' } })
    expect(lastBath(onUpdate).trv_setpoint_min_c).toBe(5)
    fireEvent.change(screen.getByLabelText('TRV Setpoint Maximum (°C, optional)'), { target: { value: '' } })
    expect(lastBath(onUpdate).trv_setpoint_max_c).toBeUndefined()
  })
})
