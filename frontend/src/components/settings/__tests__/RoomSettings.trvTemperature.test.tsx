// INSTRUCTION-668C — the Settings TRV temperature field (INSTRUCTION-668B),
// its JSON key and the list note. Cases R1 to R6.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { RoomSettings } from '../RoomSettings'

// Mock the hooks, in the shape of RoomSettings.trvReadback.test.tsx.
const patchMock = vi.fn()
vi.mock('../../../hooks/useConfig', () => ({
  usePatchConfig: () => ({ patch: patchMock, saving: false }),
}))
vi.mock('../../../hooks/useEntityResolve', () => ({
  useEntityResolve: () => ({ resolved: {} }),
}))

const TOPIC_PLACEHOLDER = 'rooms/lounge/trv/temperature'
const KEY_LABEL = 'TRV Temperature JSON Key'
const LABEL = 'TRV Temperature Topic'

const room = (extra: Record<string, unknown> = {}) => ({
  lounge: { area_m2: 20, facing: 'S', ceiling_m: 2.4, ...extra },
})

function renderForm(roomExtra: Record<string, unknown> = {}, driver: 'ha' | 'mqtt' = 'mqtt') {
  render(<RoomSettings rooms={room(roomExtra)} driver={driver} onRefetch={() => {}} />)
}

const saveBtn = () => screen.getByRole('button', { name: /save changes/i })
const topicInput = () => screen.getByPlaceholderText(TOPIC_PLACEHOLDER) as HTMLInputElement

async function savedRooms() {
  await waitFor(() => expect(patchMock).toHaveBeenCalled())
  const [section, payload] = patchMock.mock.calls[0]
  expect(section).toBe('rooms')
  return payload
}

beforeEach(() => {
  patchMock.mockReset()
  patchMock.mockResolvedValue({ ok: true })
})

describe('RoomSettings TRV temperature (INSTRUCTION-668C)', () => {
  it('(R1) a room with no TRV temperature topic shows the topic field only', () => {
    renderForm()
    expect(topicInput()).toBeInTheDocument()
    expect(screen.queryByLabelText(KEY_LABEL)).toBeNull()
  })

  it('(R2) a stored mapping is shown', () => {
    renderForm({
      mqtt_topics: { trv_temperature: { topic: 'z/trv', format: 'json', json_path: 'local_temperature' } },
    })
    expect(topicInput().value).toBe('z/trv')
    expect((screen.getByLabelText(KEY_LABEL) as HTMLInputElement).value).toBe('local_temperature')
  })

  it('(R3) a typed topic and JSON key are saved as the json mapping, and the readback is not touched', async () => {
    const user = userEvent.setup()
    renderForm({ mqtt_topics: { trv_setpoint_readback: 'z/rb' } })
    fireEvent.change(topicInput(), { target: { value: 'z/trv' } })
    fireEvent.change(screen.getByLabelText(KEY_LABEL), { target: { value: 'local_temperature' } })
    await user.click(saveBtn())
    const payload = await savedRooms()
    expect(payload.lounge.mqtt_topics.trv_temperature).toEqual({
      topic: 'z/trv', format: 'json', json_path: 'local_temperature',
    })
    expect(payload.lounge.mqtt_topics.trv_setpoint_readback).toBe('z/rb')
  })

  it('(R4) a cleared topic saves no TRV temperature key', async () => {
    const user = userEvent.setup()
    renderForm({ mqtt_topics: { room_temp: 'z/temp', trv_temperature: 'z/trv' } })
    fireEvent.change(topicInput(), { target: { value: '' } })
    await user.click(saveBtn())
    const payload = await savedRooms()
    expect('trv_temperature' in payload.lounge.mqtt_topics).toBe(false)
    expect(payload.lounge.mqtt_topics.room_temp).toBe('z/temp')
  })

  it('(R5) a list of two is shown and is saved unchanged', async () => {
    const user = userEvent.setup()
    const list = [
      { topic: 'z/trv1', format: 'json', json_path: 'local_temperature' },
      { topic: 'z/trv2', format: 'json', json_path: 'local_temperature' },
    ]
    renderForm({ mqtt_topics: { trv_temperature: list } })
    const note = screen.getByTestId('lounge-trv-temperature-list')
    expect(note).toHaveTextContent('z/trv1')
    expect(note).toHaveTextContent('z/trv2')
    expect(screen.queryByPlaceholderText(TOPIC_PLACEHOLDER)).toBeNull()
    fireEvent.change(screen.getByPlaceholderText('rooms/lounge/window'), { target: { value: 'z/win' } })
    await user.click(saveBtn())
    const payload = await savedRooms()
    expect(payload.lounge.mqtt_topics.trv_temperature).toEqual(list)
    expect(payload.lounge.mqtt_topics.window_sensor).toBe('z/win')
  })

  it('(R6) the HA driver shows no TRV temperature topic', () => {
    renderForm({}, 'ha')
    expect(screen.queryByText(LABEL)).toBeNull()
    expect(screen.queryByPlaceholderText(TOPIC_PLACEHOLDER)).toBeNull()
  })
})
