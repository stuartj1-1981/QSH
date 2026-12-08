/**
 * INSTRUCTION-668C — the wizard's TRV Temperature field (INSTRUCTION-668B):
 * cases (W1) to (W5).
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { StepRooms } from '../StepRooms'
import type { RoomConfigYaml } from '../../../types/config'

const LABEL = 'TRV Temperature (optional)'

const ENSUITE: RoomConfigYaml = {
  area_m2: 6,
  facing: 'N',
  ceiling_m: 2.4,
  control_mode: 'indirect',
}

function renderStep(driver: 'mqtt' | 'ha', room: RoomConfigYaml = ENSUITE) {
  const onUpdate = vi.fn()
  render(<StepRooms config={{ driver, rooms: { ensuite: room } }} onUpdate={onUpdate} />)
  fireEvent.click(screen.getByText('ensuite'))
  return onUpdate
}

function lastEnsuite(onUpdate: ReturnType<typeof vi.fn>): RoomConfigYaml {
  const lastCall = onUpdate.mock.calls.at(-1)
  expect(lastCall).toBeDefined()
  expect(lastCall![0]).toBe('rooms')
  return (lastCall![1] as Record<string, RoomConfigYaml>).ensuite
}

const temperatureInput = () =>
  screen.getByText(LABEL).closest('div')!.querySelector('input[type="text"]') as HTMLInputElement

describe('StepRooms TRV temperature (INSTRUCTION-668C)', () => {
  it('(W1) the MQTT driver shows the field', () => {
    renderStep('mqtt')
    expect(screen.getByText(LABEL)).toBeInTheDocument()
  })

  it('(W2) a typed topic writes the topic string and keeps the readback', () => {
    const onUpdate = renderStep('mqtt', { ...ENSUITE, mqtt_topics: { trv_setpoint_readback: 'z/rb' } })
    fireEvent.change(temperatureInput(), { target: { value: 'z/trv' } })
    const topics = lastEnsuite(onUpdate).mqtt_topics
    expect(topics?.trv_temperature).toBe('z/trv')
    expect(topics?.trv_setpoint_readback).toBe('z/rb')
  })

  it('(W3) a stored json mapping shows its topic', () => {
    renderStep('mqtt', {
      ...ENSUITE,
      mqtt_topics: { trv_temperature: { topic: 'z/trv', format: 'json', json_path: 'local_temperature' } },
    })
    expect(temperatureInput().value).toBe('z/trv')
  })

  it('(W4) a list of two is shown and has no input', () => {
    renderStep('mqtt', {
      ...ENSUITE,
      mqtt_topics: { trv_temperature: ['z/trv1', { topic: 'z/trv2', format: 'json', json_path: 'k' }] },
    })
    const note = screen.getByTestId('ensuite-wizard-trv-temperature-list')
    expect(note).toHaveTextContent('z/trv1')
    expect(note).toHaveTextContent('z/trv2')
    expect(note.querySelector('input')).toBeNull()
  })

  it('(W5) the HA driver shows no TRV temperature field', () => {
    renderStep('ha')
    expect(screen.queryByText(LABEL)).toBeNull()
  })
})
