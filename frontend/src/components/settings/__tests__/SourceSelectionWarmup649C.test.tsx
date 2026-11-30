/**
 * INSTRUCTION-649C — the heat-pump warm-up fields of Source Selection, and
 * the dwell bounds and the daily cap of the Settings panel. The warm-up
 * entity and topic of External Setpoints are in ExternalSetpointSettings.test.tsx.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

const patch = vi.fn()

vi.mock('../../../hooks/useConfig', () => ({
  usePatchConfig: () => ({ patch, saving: false, error: null }),
}))

import { SourceSelectionSettings } from '../SourceSelectionSettings'
import type { SourceSelectionYaml } from '../../../types/config'

const baseConfig: SourceSelectionYaml = {
  mode: 'auto',
  preference: 0.7,
  min_dwell_minutes: 30,
  score_deadband_pct: 10.0,
  max_switches_per_day: 48,
}
const TWO_SOURCES = ['heat_pump', 'gas_boiler']
const noop = () => {}

beforeEach(() => {
  patch.mockReset()
  patch.mockResolvedValue({ updated: 'source_selection' })
  localStorage.setItem('qsh-engineering', 'true')
})

afterEach(() => {
  try { localStorage.removeItem('qsh-engineering') } catch { /* jsdom */ }
})

async function saveAndGetBody(): Promise<SourceSelectionYaml> {
  fireEvent.click(screen.getByRole('button', { name: /Save/ }))
  await waitFor(() => expect(patch).toHaveBeenCalled())
  return patch.mock.calls[0][1] as SourceSelectionYaml
}

describe('SourceSelectionSettings — heat-pump warm-up (649C)', () => {
  it('shows the warm-up fields in engineering mode only', () => {
    localStorage.removeItem('qsh-engineering')
    const { unmount } = render(<SourceSelectionSettings config={baseConfig} sourceNames={TWO_SOURCES} onRefetch={noop} />)
    expect(screen.queryByTestId('source-selection-warmup')).toBeNull()
    unmount()
    localStorage.setItem('qsh-engineering', 'true')
    render(<SourceSelectionSettings config={baseConfig} sourceNames={TWO_SOURCES} onRefetch={noop} />)
    expect(screen.getByTestId('source-selection-warmup')).toBeDefined()
  })

  it('is off by default and shows the default minutes, disabled', () => {
    render(<SourceSelectionSettings config={baseConfig} sourceNames={TWO_SOURCES} onRefetch={noop} />)
    const enabled = screen.getByTestId('source-selection-warmup-enabled') as HTMLInputElement
    const mild = screen.getByTestId('source-selection-warmup-mild') as HTMLInputElement
    const cold = screen.getByTestId('source-selection-warmup-cold') as HTMLInputElement
    expect(enabled.checked).toBe(false)
    expect(mild.value).toBe('15')
    expect(cold.value).toBe('50')
    expect(mild.disabled).toBe(true)
    expect(cold.disabled).toBe(true)
  })

  it('a save that does not touch the warm-up writes no warm-up minute key', async () => {
    render(<SourceSelectionSettings config={baseConfig} sourceNames={TWO_SOURCES} onRefetch={noop} />)
    const body = await saveAndGetBody()
    expect(body.hp_warmup_minutes_mild).toBeUndefined()
    expect(body.hp_warmup_minutes_cold).toBeUndefined()
    expect(body.hp_warmup_enabled).toBeUndefined()
  })

  it('a warm-up value can be typed digit by digit', () => {
    render(<SourceSelectionSettings
      config={{ ...baseConfig, hp_warmup_enabled: true }}
      sourceNames={TWO_SOURCES} onRefetch={noop} />)
    const cold = screen.getByTestId('source-selection-warmup-cold') as HTMLInputElement
    fireEvent.change(cold, { target: { value: '4' } })
    fireEvent.change(cold, { target: { value: '45' } })
    expect(cold.value).toBe('45')
  })

  it('enabling and setting the minutes saves them, clamped to 0..60', async () => {
    render(<SourceSelectionSettings config={baseConfig} sourceNames={TWO_SOURCES} onRefetch={noop} />)
    fireEvent.click(screen.getByTestId('source-selection-warmup-enabled'))
    fireEvent.change(screen.getByTestId('source-selection-warmup-mild'), { target: { value: '20' } })
    fireEvent.change(screen.getByTestId('source-selection-warmup-cold'), { target: { value: '90' } })
    const body = await saveAndGetBody()
    expect(body.hp_warmup_enabled).toBe(true)
    expect(body.hp_warmup_minutes_mild).toBe(20)
    expect(body.hp_warmup_minutes_cold).toBe(60)
  })

  it('a negative minute value is clamped to 0', async () => {
    render(<SourceSelectionSettings
      config={{ ...baseConfig, hp_warmup_enabled: true }}
      sourceNames={TWO_SOURCES} onRefetch={noop} />)
    fireEvent.change(screen.getByTestId('source-selection-warmup-mild'), { target: { value: '-5' } })
    const body = await saveAndGetBody()
    expect(body.hp_warmup_minutes_mild).toBe(0)
  })

  it('keeps stored warm-up values on a save', async () => {
    render(<SourceSelectionSettings
      config={{ ...baseConfig, hp_warmup_enabled: true, hp_warmup_minutes_mild: 12, hp_warmup_minutes_cold: 44 }}
      sourceNames={TWO_SOURCES} onRefetch={noop} />)
    const body = await saveAndGetBody()
    expect(body.hp_warmup_enabled).toBe(true)
    expect(body.hp_warmup_minutes_mild).toBe(12)
    expect(body.hp_warmup_minutes_cold).toBe(44)
  })
})

describe('SourceSelectionSettings — dwell bounds and daily cap (649C)', () => {
  it('a dwell can be typed digit by digit, and the save keeps it', async () => {
    render(<SourceSelectionSettings config={baseConfig} sourceNames={TWO_SOURCES} onRefetch={noop} />)
    const dwell = screen.getByTestId('source-selection-dwell') as HTMLInputElement
    fireEvent.change(dwell, { target: { value: '4' } })
    expect(dwell.value).toBe('4')
    fireEvent.change(dwell, { target: { value: '45' } })
    expect(dwell.value).toBe('45')
    const body = await saveAndGetBody()
    expect(body.min_dwell_minutes).toBe(45)
  })

  it('a cleared dwell field stays empty, and a new value can be typed (review L1)', async () => {
    render(<SourceSelectionSettings config={baseConfig} sourceNames={TWO_SOURCES} onRefetch={noop} />)
    const dwell = screen.getByTestId('source-selection-dwell') as HTMLInputElement
    fireEvent.change(dwell, { target: { value: '3' } })
    fireEvent.change(dwell, { target: { value: '' } })
    expect(dwell.value).toBe('')
    fireEvent.change(dwell, { target: { value: '4' } })
    fireEvent.change(dwell, { target: { value: '45' } })
    expect(dwell.value).toBe('45')
    const body = await saveAndGetBody()
    expect(body.min_dwell_minutes).toBe(45)
  })

  it('a warm-up field saved empty takes its default (review L1)', async () => {
    render(<SourceSelectionSettings config={{ ...baseConfig, hp_warmup_enabled: true, hp_warmup_minutes_cold: 40 }} sourceNames={TWO_SOURCES} onRefetch={noop} />)
    const cold = screen.getByTestId('source-selection-warmup-cold') as HTMLInputElement
    fireEvent.change(cold, { target: { value: '' } })
    expect(cold.value).toBe('')
    const body = await saveAndGetBody()
    expect(body.hp_warmup_minutes_cold).toBe(50)
  })

  it('dwell is clamped to 5..240 at save, the bounds of the setup wizard', async () => {
    render(<SourceSelectionSettings config={baseConfig} sourceNames={TWO_SOURCES} onRefetch={noop} />)
    fireEvent.change(screen.getByTestId('source-selection-dwell'), { target: { value: '0' } })
    let body = await saveAndGetBody()
    expect(body.min_dwell_minutes).toBe(5)
    patch.mockClear()
    fireEvent.change(screen.getByTestId('source-selection-dwell'), { target: { value: '999' } })
    fireEvent.click(screen.getByRole('button', { name: /Save/ }))
    await waitFor(() => expect(patch).toHaveBeenCalled())
    body = patch.mock.calls[0][1] as SourceSelectionYaml
    expect(body.min_dwell_minutes).toBe(240)
  })

  it('the daily cap default is 48 when no config is given', async () => {
    render(<SourceSelectionSettings sourceNames={TWO_SOURCES} onRefetch={noop} />)
    const cap = screen.getByTestId('source-selection-daily-cap') as HTMLInputElement
    expect(cap.value).toBe('48')
  })

  it('a daily cap of 48 saves as 48', async () => {
    render(<SourceSelectionSettings config={baseConfig} sourceNames={TWO_SOURCES} onRefetch={noop} />)
    const body = await saveAndGetBody()
    expect(body.max_switches_per_day).toBe(48)
  })
})
