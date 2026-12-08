import { useCallback, useState } from 'react'

/**
 * INSTRUCTION-670 — the Y-axis width of a group of stacked charts.
 *
 * Each chart reports the width that its own Y axis needs under an id. The
 * group width is the largest report above 0, or undefined before any. A chart
 * adds the difference as left margin (alignMarginLeft), so the plot areas of
 * the group start at the same x and their time axes line up.
 */
export interface SharedYAxisWidth {
  width: number | undefined
  report: (id: string, px: number) => void
}

export function useSharedYAxisWidth(): SharedYAxisWidth {
  const [needs, setNeeds] = useState<Record<string, number>>({})
  const report = useCallback((id: string, px: number) => {
    setNeeds((prev) => (prev[id] === px ? prev : { ...prev, [id]: px }))
  }, [])
  const values = Object.values(needs).filter((v) => v > 0)
  const width = values.length > 0 ? Math.max(...values) : undefined
  return { width, report }
}
