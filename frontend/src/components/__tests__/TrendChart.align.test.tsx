import { describe, it, expect, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'

// INSTRUCTION-670 — an aligned chart reports the width its own Y axis needs
// and adds the difference to its group's width as left margin. jsdom lays out
// no text, so the measurement is stubbed at 44 px; alignMarginLeft is the
// real one.
const measure = vi.hoisted(() => vi.fn(() => 44))
vi.mock('../../lib/chartAxis', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/chartAxis')>()
  return { ...actual, measureYAxisNeed: measure }
})

vi.mock('recharts', () => ({
  ResponsiveContainer: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  LineChart: ({ margin, children }: { margin: { left: number }; children: ReactNode }) => (
    <div data-testid="line-chart" data-margin-left={margin.left}>{children}</div>
  ),
  Line: () => null,
  XAxis: () => null,
  YAxis: () => null,
  Tooltip: () => null,
  CartesianGrid: () => null,
}))

import { TrendChart } from '../TrendChart'

const DATA = [
  { t: 1000, value: 10 },
  { t: 2000, value: 12 },
]
const LINES = [{ key: 'value', label: 'Value', color: 'var(--accent)' }]

describe('TrendChart Y-axis alignment', () => {
  it('reports the width that its own Y axis needs', async () => {
    const onYAxisNeed = vi.fn()
    render(<TrendChart title="T" data={DATA} lines={LINES} onYAxisNeed={onYAxisNeed} />)
    await waitFor(() => expect(onYAxisNeed).toHaveBeenCalledWith(44))
  })

  it('adds the difference to the group width as left margin', async () => {
    render(<TrendChart title="T" data={DATA} lines={LINES} alignYAxisTo={60} onYAxisNeed={vi.fn()} />)
    await waitFor(() =>
      expect(screen.getByTestId('line-chart').getAttribute('data-margin-left')).toBe('16'),
    )
  })

  it('adds no margin with no group width', async () => {
    const onYAxisNeed = vi.fn()
    render(<TrendChart title="T" data={DATA} lines={LINES} onYAxisNeed={onYAxisNeed} />)
    await waitFor(() => expect(onYAxisNeed).toHaveBeenCalled())
    expect(screen.getByTestId('line-chart').getAttribute('data-margin-left')).toBe('0')
  })

  it('does not measure when no page aligns it', async () => {
    measure.mockClear()
    render(<TrendChart title="T" data={DATA} lines={LINES} />)
    await Promise.resolve()
    await Promise.resolve()
    expect(measure).not.toHaveBeenCalled()
    expect(screen.getByTestId('line-chart').getAttribute('data-margin-left')).toBe('0')
  })
})
