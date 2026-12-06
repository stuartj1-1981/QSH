import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, waitFor, act } from '@testing-library/react'
import { useForecastActEnable } from '../useForecastActEnable'

describe('useForecastActEnable', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('returns the value of the key', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
      ok: true,
      json: async () => ({ forecast_extension_act_enable: true }),
    } as Response)
    const { result } = renderHook(() => useForecastActEnable())
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.value).toBe(true)
    expect(result.current.error).toBeNull()
    expect(String(fetchSpy.mock.calls[0][0])).toMatch(/\/api\/control\/forecast-act-enable$/)
  })

  it('reads false for anything but true', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
      ok: true,
      json: async () => ({ forecast_extension_act_enable: 'true' }),
    } as Response)
    const { result } = renderHook(() => useForecastActEnable())
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.value).toBe(false)
  })

  it('returns an error on a failed fetch', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
      ok: false, status: 503, json: async () => ({}),
    } as Response)
    const { result } = renderHook(() => useForecastActEnable())
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.error).toContain('503')
    expect(result.current.value).toBe(false)
  })

  it('starts loading', () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(() => new Promise(() => {}))
    const { result } = renderHook(() => useForecastActEnable())
    expect(result.current.loading).toBe(true)
  })

  it('refetch reads again', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: true,
      json: async () => ({ forecast_extension_act_enable: false }),
    } as Response)
    const { result } = renderHook(() => useForecastActEnable())
    await waitFor(() => expect(result.current.loading).toBe(false))
    act(() => result.current.refetch())
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(2))
  })
})
