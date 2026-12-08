import { describe, it, expect } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useSharedYAxisWidth } from '../useSharedYAxisWidth'

describe('useSharedYAxisWidth', () => {
  it('has no width before any chart reports', () => {
    const { result } = renderHook(() => useSharedYAxisWidth())
    expect(result.current.width).toBeUndefined()
  })

  it('takes the largest width that the charts report', () => {
    const { result } = renderHook(() => useSharedYAxisWidth())
    act(() => {
      result.current.report('flow', 40)
      result.current.report('demand', 52)
    })
    expect(result.current.width).toBe(52)
  })

  it('follows a chart whose need falls', () => {
    const { result } = renderHook(() => useSharedYAxisWidth())
    act(() => {
      result.current.report('flow', 40)
      result.current.report('demand', 52)
    })
    act(() => {
      result.current.report('demand', 30)
    })
    expect(result.current.width).toBe(40)
  })

  it('ignores a report of 0', () => {
    const { result } = renderHook(() => useSharedYAxisWidth())
    act(() => {
      result.current.report('flow', 0)
    })
    expect(result.current.width).toBeUndefined()
  })

  it('keeps the same report function between renders', () => {
    const { result, rerender } = renderHook(() => useSharedYAxisWidth())
    const first = result.current.report
    rerender()
    expect(result.current.report).toBe(first)
  })
})
